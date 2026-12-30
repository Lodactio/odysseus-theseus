# routes/personal_routes.py
"""Routes for personal documents management."""
import asyncio
import contextlib
import os
import logging
import uuid
from typing import List, Tuple
from fastapi import APIRouter, HTTPException, Query, Request, UploadFile, File, Depends
from fastapi.concurrency import run_in_threadpool
from src.request_models import DirectoryRequest
from core.account_operations import AccountBusy, account_write, admitted_account_operation, current_account_generation
from core.constants import PERSONAL_DIR
from src import library_folders
from src.rag_singleton import get_rag_manager
from src.agent_runtime.authority import person_only
from src.auth_helpers import request_account_id, require_privilege, require_user
from core.middleware import require_admin
from src.path_confinement import confine
from src.upload_handler import secure_filename
from src.upload_limits import PERSONAL_UPLOAD_MAX_BYTES

logger = logging.getLogger(__name__)


_RAG_CHUNK_SIZE = 500

ACCOUNT_CHANGING_MESSAGE = "This account is being deleted or renamed"


def _unique_personal_upload_path(upload_dir: str, original_name: str | None) -> Tuple[str, str, str]:
    """Build a collision-resistant upload path while preserving a display name."""
    safe_name = secure_filename(os.path.basename(original_name or "upload"))
    if not safe_name or safe_name.startswith("."):
        safe_name = "upload"

    stem, ext = os.path.splitext(safe_name)
    stem = (stem or "upload")[:80]
    filename = f"{stem}-{uuid.uuid4().hex[:10]}{ext.lower()}"
    file_path = confine(upload_dir, filename, allow_root=False)
    return file_path, filename, safe_name


def setup_personal_routes(personal_docs_manager, rag_manager, rag_available):
    """
    Setup personal documents related routes.

    Args:
        personal_docs_manager: PersonalDocsManager instance
        rag_manager: RAG manager instance (may be None)
        rag_available: Boolean indicating if RAG is available

    Returns:
        APIRouter instance with personal docs routes
    """
    router = APIRouter(prefix="/api/personal")

    # Serializes directory index jobs across requests. Indexing runs in the
    # threadpool (#5558), so concurrent requests would otherwise run in parallel
    # and race PersonalDocsManager's unsynchronized list mutations and file
    # writes; before the threadpool move they serialized on the blocked event
    # loop, so one-at-a-time is behavior parity.
    #
    # An asyncio.Lock acquired in the async handler BEFORE offloading: a waiting
    # request parks on the event loop instead of pinning a threadpool worker (an
    # earlier threading.Lock taken INSIDE the worker meant queued jobs held pool
    # tokens while blocked, starving every other run_in_threadpool caller).
    # add/remove/reload all take this lock, so their mutations never interleave.
    # Per-router (not module-global) so each app binds it to its own event loop.
    # Scope is the single process: multi-worker deployments would need a shared
    # lock (out of scope for #5558).
    _index_job_lock = asyncio.Lock()

    def _rag():
        """Get the current RAG manager, retrying init if needed."""
        return get_rag_manager()

    def _resolve_allowed_personal_dir(directory: str) -> str:
        """Resolve a user-supplied personal-docs path under the allowed root."""
        if not directory:
            raise HTTPException(400, "Directory path is required")

        try:
            return confine(PERSONAL_DIR, directory)
        except (ValueError, OSError):
            raise HTTPException(403, "Directory must be inside personal documents")
    
    def _accounts(request: Request):
        auth_manager = getattr(request.app.state, "auth_manager", None)
        return auth_manager.accounts() if auth_manager is not None else ()

    @router.get("")
    def api_personal_list(request: Request, owner: str = Depends(require_user), _admin: None = Depends(require_admin)):
        """Enhanced version that includes directories"""
        shown = library_folders.shown_names(
            [f["path"] for f in personal_docs_manager.index if f.get("path")], _accounts(request))
        files = [{"name": shown.get(f.get("path"), f["name"]), "size": f["size"], "path": f.get("path", "")} for f in personal_docs_manager.index]
        directories = personal_docs_manager.get_indexed_directories() if hasattr(personal_docs_manager, "get_indexed_directories") else []
        return {"files": files, "directories": directories}
    
    @router.post("/reload")
    async def api_personal_reload(owner: str = Depends(require_user), _admin: None = Depends(require_admin)):
        # refresh_index() re-extracts text across every tracked directory —
        # blocking work. Take the shared job lock (so it cannot race an add /
        # remove) and run it off the event loop.
        async with _index_job_lock:
            await run_in_threadpool(personal_docs_manager.refresh_index)
        return {"ok": True, "count": len(personal_docs_manager.index)}
    
    @router.post("/add_directory", dependencies=[Depends(person_only)])
    async def add_directory_to_rag(
        request: Request,
        directory_request: DirectoryRequest,
        owner: str = Depends(require_user), _admin: None = Depends(require_admin),
    ):
        """
        Add a directory and all its subdirectories/files to the RAG index.
        
        Args:
            directory_request: Directory request model containing the directory path
            
        Returns:
            JSON response with indexing results
        """
        directory = directory_request.directory
        try:
            directory = _resolve_allowed_personal_dir(directory)
            
            # Security check - ensure directory exists and is accessible
            if not os.path.exists(directory):
                raise HTTPException(404, f"Directory not found: {directory}")
            
            if not os.path.isdir(directory):
                raise HTTPException(400, f"Path is not a directory: {directory}")
            
            logger.info(f"Adding directory to RAG: {directory}")
            
            # Use the RAGManager to index the directory
            rag = _rag()
            if rag:
                def _index_directory():
                    result = rag.index_personal_documents(directory, owner=owner)
                    if result["success"]:
                        # Also update the personal_docs_manager to track this
                        # directory. Kept inside the offloaded call: it triggers
                        # refresh_index(), which re-extracts text across tracked
                        # directories.
                        personal_docs_manager.add_directory(directory, index=False)
                    return result

                # Indexing walks, embeds, and stores the whole tree — minutes
                # on a real directory. The handler is async, so calling it
                # inline runs it on the event loop and every other request
                # queues behind it until it finishes (#5558). Serialize on the
                # async job lock BEFORE offloading so a queued request parks on
                # the loop instead of pinning a threadpool worker.
                generation = current_account_generation(owner)
                async with _index_job_lock:
                    try:
                        with account_write(owner, generation):
                            result = await run_in_threadpool(_index_directory)
                    except AccountBusy:
                        raise HTTPException(409, ACCOUNT_CHANGING_MESSAGE)

                if result["success"]:
                    return {
                        "success": True,
                        "message": f"Successfully indexed {result['indexed_count']} chunks from {directory}",
                        "indexed_count": result["indexed_count"],
                        "failed_count": result.get("failed_count", 0),
                        "incomplete_count": result.get("incomplete_count", 0),
                        "directory": directory
                    }
                else:
                    raise HTTPException(500, result.get("message", "Failed to index directory"))
            else:
                raise HTTPException(503, "RAG system is not available")
                
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error adding directory to RAG: {e}")
            raise HTTPException(500, f"Failed to add directory: {str(e)}")
    
    @router.delete("/remove_directory")
    async def remove_directory_from_rag(directory: str = Query(...), owner: str = Depends(require_user), _admin: None = Depends(require_admin)):
        """
        Remove a directory from the RAG index.

        Args:
            directory: Path to the directory to remove

        Returns:
            JSON response confirming removal
        """
        try:
            # Confine to PERSONAL_DIR — parity with add_directory_to_rag (which
            # resolves the path the same way). Without this, an arbitrary or
            # `..`-escaping path is passed straight to
            # personal_docs_manager.remove_directory / rag.remove_directory.
            directory = _resolve_allowed_personal_dir(directory)

            logger.info(f"Removing directory from RAG: {directory}")

            rag = _rag()

            def _remove_directory():
                # Always remove from personal_docs_manager tracking. This
                # mutates the same unsynchronized list/index an add job touches
                # and re-extracts text (refresh_index), so it is blocking work.
                if hasattr(personal_docs_manager, 'remove_directory'):
                    personal_docs_manager.remove_directory(directory)
                # Remove from RAG vector store (best-effort).
                if rag:
                    try:
                        rag.remove_directory(directory)
                    except Exception as e:
                        logger.warning(f"RAG removal failed for directory {directory}: {e}")

            # Same job lock as add/reload so remove cannot interleave with an
            # in-flight add; offloaded off the event loop.
            async with _index_job_lock:
                await run_in_threadpool(_remove_directory)

            return {
                "success": True,
                "message": f"Successfully removed {directory} from RAG index",
                "directory": directory
            }

        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error removing directory from RAG: {e}")
            raise HTTPException(500, f"Failed to remove directory: {str(e)}")
    
    def _settle_library(request: Request) -> None:
        from src.chroma_client import get_chroma_client

        try:
            accounts = _accounts(request)
            if not library_folders.unsettled(accounts):
                return
            # No account may be renamed or deleted between reading the names
            # and comparing them with the names in the index.
            with contextlib.ExitStack() as admitted:
                for account in accounts:
                    admitted.enter_context(admitted_account_operation(account.username))
                library_folders.settle(get_chroma_client(), _accounts(request), personal_docs_manager)
        except Exception:
            # Nothing is lost by waiting: the files stay, and search still finds them.
            logger.exception("Library files could not be moved to the folders of their accounts")

    @router.post("/upload")
    async def upload_files_to_rag(request: Request, files: List[UploadFile] = File(...)):
        """Upload files directly into RAG. Supports text and PDF."""
        user = require_privilege(request, "can_use_documents")
        account_id = request_account_id(request)
        rag = _rag()
        if not rag:
            raise HTTPException(503, "RAG system is not available — is the embedding service running?")

        # A deletion waits for a file that is being indexed, and refuses the
        # files after it, so nothing is stored once the account is purged.
        generation = current_account_generation(user)
        upload_dir = library_folders.library_folder(account_id, user)

        total_indexed = 0
        total_failed = 0
        uploaded_files = []

        # Chunking, embedding and the tracking update are blocking work over the
        # same vector/tracking state add_directory mutates (#5634). Take the
        # shared job lock BEFORE offloading so a queued request parks on the loop
        # instead of pinning a threadpool worker, matching add_directory.
        # Read and process one capped payload at a time so a multi-file request
        # cannot retain len(files) * PERSONAL_UPLOAD_MAX_BYTES in memory.
        async with _index_job_lock:
            # The index could have been out of reach at startup.
            await run_in_threadpool(_settle_library, request)
            for upload in files:
                try:
                    file_path, stored_name, safe_name = _unique_personal_upload_path(
                        upload_dir, upload.filename
                    )
                    content_bytes = await upload.read(PERSONAL_UPLOAD_MAX_BYTES + 1)
                    if len(content_bytes) > PERSONAL_UPLOAD_MAX_BYTES:
                        logger.warning(f"Rejected oversized personal upload: {upload.filename!r}")
                        total_failed += 1
                        continue

                    def _index_upload():
                        os.makedirs(upload_dir, exist_ok=True)
                        with open(file_path, "wb") as f:
                            f.write(content_bytes)

                        ext = os.path.splitext(safe_name)[1].lower()
                        if ext == ".pdf":
                            from src.personal_docs import extract_pdf_text
                            text = extract_pdf_text(file_path)
                        else:
                            text = content_bytes.decode("utf-8", errors="replace")

                        if not text or not text.strip():
                            return 0, 1, None

                        passages = []
                        chunks = rag._split_into_chunks(text, chunk_size=_RAG_CHUNK_SIZE)
                        for i, chunk in enumerate(chunks):
                            metadata = {
                                "source": file_path,
                                "filename": safe_name,
                                "stored_filename": stored_name,
                                "directory": upload_dir,
                                "type": ext,
                                "chunk_id": i,
                            }
                            if user:
                                metadata["owner"] = user
                            passages.append((chunk, metadata))
                        # One batch per file, so the index is asked once what
                        # it already holds.
                        indexed = rag.add_documents_batch(passages).get("stored_count", 0)
                        return indexed, len(passages) - indexed, safe_name

                    with account_write(user, generation):
                        indexed, failed, uploaded_name = await run_in_threadpool(_index_upload)
                    total_indexed += indexed
                    total_failed += failed
                    if uploaded_name:
                        uploaded_files.append(uploaded_name)
                except AccountBusy:
                    raise HTTPException(409, ACCOUNT_CHANGING_MESSAGE)
                except Exception as e:
                    logger.error(f"Failed to upload/index {upload.filename}: {e}")
                    total_failed += 1

            # Same transition, same lock: the tracking update must not land
            # while another job is mid-write over the same state.
            if uploaded_files and hasattr(personal_docs_manager, "add_directory"):
                try:
                    with account_write(user, generation):
                        await run_in_threadpool(
                            personal_docs_manager.add_directory, upload_dir, index=False
                        )
                except AccountBusy:
                    raise HTTPException(409, ACCOUNT_CHANGING_MESSAGE)

        return {
            "success": True,
            "uploaded": uploaded_files,
            "indexed_count": total_indexed,
            "failed_count": total_failed,
        }

    @router.delete("/file")
    async def delete_file_from_rag(filepath: str = Query(...), owner: str = Depends(require_user), account_id: str = Depends(request_account_id), _admin: None = Depends(require_admin)):
        """Delete a specific file from RAG index and optionally from disk."""
        try:
            def _delete_file():
                # Remove chunks from RAG vector store (best-effort)
                removed = 0
                rag = _rag()
                if rag:
                    try:
                        removed = rag.delete_by_source(filepath)
                    except Exception as e:
                        logger.warning(f"RAG removal failed for {filepath}: {e}")

                # Delete file from disk if it's in the caller's own uploads dir.
                # Scope to the account's folder, not the uploads root, so one
                # admin can't delete another user's personal files by path.
                deleted_from_disk = False
                # allow_root=False: the account's upload directory itself is
                # never a deletion target, only files under it.
                try:
                    abs_target = confine(
                        library_folders.library_folder(account_id, owner),
                        filepath,
                        allow_root=False,
                    )
                except (ValueError, OSError):
                    abs_target = ""
                if abs_target:
                    try:
                        os.remove(abs_target)
                        deleted_from_disk = True
                    except FileNotFoundError:
                        pass  # already gone — race with another request or cleanup

                # Exclude the file from the listing (persists across restarts)
                personal_docs_manager.exclude_file(filepath)
                return removed, deleted_from_disk

            # Vector removal, the disk unlink and the exclusion write are one
            # transition over the same state add_directory mutates (#5634), and
            # all three block. Take the shared job lock BEFORE offloading, as
            # add_directory does.
            async with _index_job_lock:
                removed, deleted_from_disk = await run_in_threadpool(_delete_file)

            return {
                "success": True,
                "removed_chunks": removed,
                "deleted_from_disk": deleted_from_disk,
            }
        except Exception as e:
            logger.error(f"Failed to delete file {filepath}: {e}")
            raise HTTPException(500, f"Failed to delete file: {str(e)}")

    return router

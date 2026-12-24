# routes/memory_routes.py
from fastapi import APIRouter, Form, HTTPException, Request, UploadFile, File
from fastapi.routing import APIRoute
from typing import Dict, Any, Optional, List
import json
import os
import re
import tempfile
from datetime import datetime
import logging

# Leading list-marker like "1.", "12)", or "3:" plus surrounding whitespace.
# Strips one prefix per call so import-from-LLM-output doesn't leave the
# numbering inside the saved memory text. Bullet markers (-, *, •) are
# also peeled here for the same reason.
_LIST_PREFIX_RE = re.compile(r"^\s*(?:\d{1,3}[.):]\s+|[-*•]\s+)")


# Memory relevance search: score threshold and result cap.
_RELEVANCE_THRESHOLD = 0.05
_RELEVANT_MAX_ITEMS = 20
# LLM calls: memory summary and bulk import.
_LLM_TEMPERATURE = 0.2
_SUMMARY_MAX_TOKENS = 500
_IMPORT_MAX_TOKENS = 2000
# Document text sent for memory extraction at a 128,000-token window; scales
# with the extraction model's window (src/context_share.py).
_IMPORT_MAX_CHARS = 15000
_MIN_IMPORT_LINE_CHARS = 5


def _strip_list_prefix(text: str) -> str:
    if not text:
        return text
    return _LIST_PREFIX_RE.sub("", text, count=1).strip()

from services.memory import MemoryManager
from core.session_manager import SessionManager
from src.llm_timeouts import background_llm_timeout
from src.request_models import MemoryAddRequest
from core.database import SessionLocal
from src.llm_core import llm_call_async
from src.information.change import HistoryKind
from src.memory import MemoryOwnerUnknown, MemoryStoreUnreadable
from src.memory_action_prompts import extract_messages, import_messages
from src.provider_wait import provider_wait
from services.memory.memory_extractor import audit_memories
from src.auth_helpers import get_current_user, require_user
from src.endpoint_resolver import resolve_endpoint
from src.task_endpoint import resolve_task_endpoint
from src.upload_limits import read_upload_limited, MEMORY_IMPORT_MAX_BYTES

logger = logging.getLogger(__name__)


_IMPORT_LINE_LIMIT = 20


def _suggestions(raw: str, *, document: bool = False) -> list[dict]:
    """Accept legacy string lists and plain lines for review, never broken JSON fragments."""
    if not isinstance(raw, str):
        return []
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    try:
        rows = json.loads(raw)
    except json.JSONDecodeError:
        if raw.startswith(("[", "{")):
            return []
        rows = [line.strip() for line in raw.splitlines() if line.strip()]
        if document:
            rows = [line for line in rows if len(line) > _MIN_IMPORT_LINE_CHARS][:_IMPORT_LINE_LIMIT]
    if not isinstance(rows, list):
        return []
    suggestions = []
    for row in rows:
        text = row.get("text") if isinstance(row, dict) else row
        if not isinstance(text, str):
            continue
        text = _strip_list_prefix(text) if document else text.strip()
        if text:
            category = row.get("category") if isinstance(row, dict) else None
            suggestions.append({"text": text, "category": category if isinstance(category, str) and category else "fact"})
    return suggestions


class _MemoryRoute(APIRoute):
    """Says when the store cannot be used, instead of an empty list or a bare 500."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def answer(request: Request):
            try:
                return await handler(request)
            except MemoryStoreUnreadable as e:
                logger.error("Memory store unavailable: %s", e)
                raise HTTPException(503, "The memory store is not available. No changes were made.") from e
            except MemoryOwnerUnknown as e:
                raise HTTPException(409, str(e)) from e

        return answer


def setup_memory_routes(memory_manager: MemoryManager, session_manager: SessionManager):
    """Set up memory-related routes."""
    router = APIRouter(prefix="/api/memory", tags=["memory"], route_class=_MemoryRoute)

    def _owner(request: Request) -> Optional[str]:
        return get_current_user(request)

    def _assert_session_owner(session_obj, user):
        """SECURITY: 404 if the caller does not own this session.

        SessionManager.get_session is NOT owner-scoped — it returns any
        session by id. These routes accept a caller-supplied session id, so
        without this gate a user could target another tenant's session and
        leak their chat history, their session-scoped LLM credentials, or the
        session title. Mirrors session_routes / webhook_routes ownership.
        """
        if user is not None and getattr(session_obj, "owner", None) != user:
            raise HTTPException(404, "Session not found")

    @router.post("/debug")
    def debug_memory_relevance(request: Request, query: str = Form(...)):
        """Debug which memories would be triggered for a query"""
        user = _owner(request)
        memories = memory_manager.load(owner=user)
        # Same count as a chat turn would recall for this user.
        from src.chat_processor import memory_recall_count
        relevant = memory_manager.get_relevant_memories(
            query, memories, threshold=_RELEVANCE_THRESHOLD, max_items=memory_recall_count(user),
        )

        return {
            "query": query,
            "total_memories": len(memories),
            "relevant_count": len(relevant),
            "relevant_memories": [{"text": m["text"], "category": m.get("category", "unknown")}
                                 for m in relevant]
        }

    @router.post("/add", response_model=Dict[str, Any])
    async def api_add_memory(
        request: Request,
        memory_data: Optional[MemoryAddRequest] = None
    ):
        """Add a new memory entry with optional category, source, and session reference."""
        from src.auth_helpers import require_privilege
        require_privilege(request, "can_manage_memory")
        if memory_data is None:
            form = await request.form()
            memory_data = MemoryAddRequest(
                text=form.get("text"),
                category=form.get("category", "fact"),
                source=form.get("source", "user"),
                session_id=form.get("session_id")
            )

        user = _owner(request)
        text = (memory_data.text or "").strip()
        if not text:
            raise HTTPException(400, "empty memory")
        user_mem = memory_manager.load(owner=user)
        if memory_manager.find_duplicates(text, user_mem):
            return {"ok": True, "count": len(user_mem), "message": "Memory already exists"}

        if memory_data.session_id:
            try:
                session_obj = session_manager.get_session(memory_data.session_id)
            except KeyError:
                raise HTTPException(404, "Session not found")
            _assert_session_owner(session_obj, user)

        memory_manager.add(
            text, owner=user, source=memory_data.source, category=memory_data.category,
            session_id=memory_data.session_id,
        )
        try:
            from src.event_bus import fire_event
            fire_event("memory_added", user)
        except Exception:
            logger.debug("memory_added event dispatch failed", exc_info=True)
        return {"ok": True, "count": len(memory_manager.load(owner=user))}

    @router.get("")
    def api_get_memory(request: Request):
        """Return all memory entries with their metadata."""
        user = _owner(request)
        return {"memory": memory_manager.load(owner=user)}

    @router.post("/search")
    def search_memories(request: Request, query: str = Form(...), session_id: str = Form(None), category: str = Form(None)):
        """Search across all memories with optional filters."""
        user = _owner(request)
        memories = memory_manager.load(owner=user)

        if session_id:
            memories = [m for m in memories if m.get("session_id") == session_id]

        if category:
            memories = [m for m in memories if category in m.get("categories", [m.get("category", "")])]

        relevant = memory_manager.get_relevant_memories(query, memories, threshold=_RELEVANCE_THRESHOLD, max_items=_RELEVANT_MAX_ITEMS)

        return {"memories": relevant, "total": len(relevant), "query": query}

    @router.get("/timeline")
    def memory_timeline(request: Request):
        """Get memories in chronological order with source session information."""
        user = _owner(request)
        memories = memory_manager.load(owner=user)
        sorted_memories = sorted(memories, key=lambda x: x.get("timestamp", 0), reverse=True)

        results = []
        for memory in sorted_memories:
            if "timestamp" in memory:
                try:
                    dt = datetime.fromtimestamp(memory["timestamp"])
                    memory["timestamp_str"] = dt.strftime("%Y-%m-%d %H:%M:%S")
                except (ValueError, OSError, OverflowError):
                    memory["timestamp_str"] = "Unknown"
            else:
                memory["timestamp_str"] = "Unknown"

            session_id = memory.get("session_id")
            if session_id and session_id in session_manager.sessions:
                try:
                    session = session_manager.get_session(session_id)
                    if session:
                        _assert_session_owner(session, user)
                    memory["session_name"] = session.name if session else f"Session {session_id[:6]}"
                except KeyError:
                    memory["session_name"] = "Unknown"
                except HTTPException as exc:
                    if exc.status_code != 404:
                        raise
                    memory["session_name"] = "Unknown"
            else:
                memory["session_name"] = "Unknown"

            results.append(memory)

        return {"timeline": results, "total": len(results)}

    @router.get("/by-session/{session_id}")
    def get_memory_by_session(request: Request, session_id: str):
        """Get all memories associated with a specific session."""
        user = _owner(request)
        try:
            _session_obj = session_manager.get_session(session_id)
        except KeyError:
            raise HTTPException(404, f"Session {session_id} not found")
        _assert_session_owner(_session_obj, user)
        memories = memory_manager.load(owner=user)
        session_memories = [m for m in memories if m.get("session_id") == session_id]

        session_memories.sort(key=lambda x: x.get("timestamp", 0), reverse=True)

        try:
            session = session_manager.get_session(session_id)
            session_name = session.name if session else f"Session {session_id[:6]}"
        except KeyError:
            session_name = f"Session {session_id[:6]}"

        for memory in session_memories:
            memory["session_name"] = session_name

        return {
            "session_id": session_id,
            "session_name": session_name,
            "memory_count": len(session_memories),
            "memories": session_memories
        }

    @router.post("/extract")
    async def extract_memory(request: Request, session: str = Form(...)) -> Dict[str, List[str]]:
        """Analyze a session's chat history and return memory suggestions."""
        require_user(request)
        try:
            sess = session_manager.get_session(session)
        except KeyError:
            raise HTTPException(404, "Session not found")
        _assert_session_owner(sess, _owner(request))

        t_url, t_model, t_headers = resolve_task_endpoint(
            sess.endpoint_url, sess.model, sess.headers, owner=_owner(request)
        )

        from src.utility_effort import effort_for_call

        try:
            suggestion_text = await llm_call_async(
                t_url,
                t_model,
                extract_messages(sess.get_context_messages()),
                temperature=_LLM_TEMPERATURE,
                max_tokens=_SUMMARY_MAX_TOKENS,
                headers=t_headers,
                reasoning_effort=effort_for_call(t_url, t_model, _owner(request), sess),
            )
            return {"suggestions": [item["text"] for item in _suggestions(suggestion_text)]}
        except Exception as e:
            logger.error(f"LLM memory extraction failed (session {session}): {e}")
            fallback = memory_manager.extract_memory_from_chat(sess.history, session)
            return {"suggestions": [item["text"] for item in fallback]}

    @router.post("/audit")
    async def api_audit_memories(request: Request, session: str = Form(None)):
        """Deduplicate and consolidate memories via LLM.

        Uses task/utility/default settings through the shared resolver, with
        the active session as fallback when no task or utility model is set.
        Returns before and after memory counts. What it puts away or rewrites
        is listed by ``/past`` and can be brought back.
        """
        user = _owner(request)
        fallback_url = fallback_model = None
        fallback_headers = None
        if session:
            try:
                sess = session_manager.get_session(session)
                _assert_session_owner(sess, user)
                fallback_url = sess.endpoint_url
                fallback_model = sess.model
                fallback_headers = sess.headers
            except KeyError:
                pass

        endpoint_url, model, headers = resolve_task_endpoint(
            fallback_url, fallback_model, fallback_headers, owner=user
        )

        if not endpoint_url or not model:
            raise HTTPException(400, "No default model configured — set one in Settings")

        result = await audit_memories(
            memory_manager,
            endpoint_url,
            model,
            headers,
            owner=user,
        )

        if "error" in result and "before" not in result:
            raise HTTPException(502, f"Audit failed: {result['error']}")

        return {
            "ok": "error" not in result,
            "before": result.get("before", 0),
            "after": result.get("after", 0),
            "removed": result.get("before", 0) - result.get("after", 0),
            # True when the audit skipped the LLM because nothing changed
            # since the last tidy. Frontend already says "Already clean"
            # for removed==0, so this is here for future use / debugging.
            "already_tidy": bool(result.get("already_tidy")),
        }

    @router.post("/import")
    async def import_memories_from_file(
        request: Request,
        session: str | None = Form(None),
        file: UploadFile = File(...)
    ):
        """Extract memory suggestions from an uploaded file (PDF, TXT, MD, etc.)."""
        from src.auth_helpers import require_privilege
        require_privilege(request, "can_manage_memory")

        endpoint_url = None
        model = None
        headers = {}
        sess = None

        user = _owner(request)

        if session:
            try:
                sess = session_manager.get_session(session)
                _assert_session_owner(sess, user)
            except KeyError:
                sess = None
            except HTTPException as exc:
                if exc.status_code != 404:
                    raise
                sess = None

            if sess is None:
                logger.warning("Session %s not found or inaccessible, falling back to utility endpoint", session)
                endpoint_url, model, headers = resolve_endpoint("utility", owner=user)
            else:
                endpoint_url, model, headers = resolve_task_endpoint(
                    sess.endpoint_url, sess.model, sess.headers, owner=user
                )
        else:
            endpoint_url, model, headers = resolve_task_endpoint(owner=user)
    
        if not endpoint_url or not model:
            raise HTTPException(400, "No LLM model configured. Set a default model in Settings.")

        content = await read_upload_limited(file, MEMORY_IMPORT_MAX_BYTES, "Memory import")
        filename = file.filename or "upload"
        _, ext = os.path.splitext(filename.lower())

        allowed = {".txt", ".md", ".pdf", ".csv", ".log", ".json", ".py", ".js", ".html"}
        if ext not in allowed:
            raise HTTPException(400, f"Unsupported file type: {ext}")

        # Extract text based on file type
        if ext == ".pdf":
            from src.document_processor import _process_pdf
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
                tmp.write(content)
                tmp_path = tmp.name
            try:
                # Pages without text are read by the vision model.
                text = await provider_wait(_process_pdf, tmp_path, owner=_owner(request))
            finally:
                os.unlink(tmp_path)
        else:
            try:
                text = content.decode("utf-8")
            except UnicodeDecodeError:
                from charset_normalizer import detect
                encoding = (detect(content) or {}).get("encoding") or "utf-8"
                text = content.decode(encoding, errors="replace")

        if not text.strip():
            return {"suggestions": [], "message": "No readable content found"}

        # Fast path: a .json upload that already looks like a memories export
        # (list of {text, category, ...} dicts, or list of strings) round-trips
        # directly without spending an LLM call to re-extract its own output.
        # Without this, re-importing a memories.json from another account
        # ran the file through the extractor, which often re-emitted the
        # entries as a numbered list (and the numbering leaked into the
        # `text` field).
        if ext == ".json":
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, list) and parsed:
                direct = []
                for item in parsed:
                    if isinstance(item, dict) and item.get("text"):
                        direct.append({
                            "text": _strip_list_prefix(str(item["text"])),
                            "category": item.get("category") or "fact",
                        })
                    elif isinstance(item, str) and item.strip():
                        direct.append({
                            "text": _strip_list_prefix(item.strip()),
                            "category": "fact",
                        })
                if direct:
                    return {"suggestions": direct, "filename": filename}

        # Truncate very long documents
        from src.context_share import model_context_tokens, scaled_chars

        context_tokens = await provider_wait(model_context_tokens, endpoint_url, model)
        import_max_chars = scaled_chars(context_tokens, _IMPORT_MAX_CHARS)
        if len(text) > import_max_chars:
            text = text[:import_max_chars] + "\n[Truncated]"

        from src.utility_effort import effort_for_call

        try:
            raw = await llm_call_async(
                endpoint_url,
                model,
                import_messages(filename, text),
                temperature=_LLM_TEMPERATURE,
                max_tokens=_IMPORT_MAX_TOKENS,
                headers=headers,
                timeout=background_llm_timeout(url=endpoint_url),
                reasoning_effort=effort_for_call(endpoint_url, model, user, sess),
            )

            return {"suggestions": _suggestions(raw, document=True), "filename": filename}
        except Exception as e:
            logger.error(f"Memory import extraction failed: {e}")
            raise HTTPException(502, f"LLM extraction failed: {str(e)}")

    @router.post("/{memory_id}/pin")
    def pin_memory(request: Request, memory_id: str, pinned: bool = Form(True)):
        """Pin or unpin a memory. Pinned memories are always included in context."""
        user = _owner(request)
        if not memory_manager.set_pinned(memory_id, pinned, owner=user):
            raise HTTPException(404, f"Memory item {memory_id} not found")
        return {"ok": True, "pinned": pinned}

    @router.get("/past")
    def past_memories(request: Request):
        """What tidying put away, and what edited memories said before, newest first."""
        return {"past": memory_manager.past(owner=_owner(request))}

    @router.post("/{memory_id}/bring-back")
    def bring_back_memory(request: Request, memory_id: str, revision: Optional[int] = Form(None)):
        """Return a memory that was put away, or the words it had at ``revision``."""
        memory = memory_manager.bring_back(memory_id, owner=_owner(request), revision=revision)
        if memory is None:
            raise HTTPException(404, "There is nothing to bring back")
        return {"ok": True, "memory": memory}

    # Wildcard routes MUST come last — otherwise they swallow /import, /search, etc.
    @router.get("/{memory_id}")
    def get_memory_item(request: Request, memory_id: str):
        """Get a specific memory item by ID."""
        user = _owner(request)
        memories = memory_manager.load(owner=user)
        for memory in memories:
            if memory["id"] == memory_id:
                return {"memory": memory}

        raise HTTPException(404, "Memory not found")

    @router.put("/{memory_id}")
    def update_memory(
        request: Request, memory_id: str, text: str = Form(...), category: str = Form(None),
        kind: HistoryKind = Form(HistoryKind.REVISION), since: str = Form(None),
    ):
        """Update a memory and keep what it said before.

        ``kind`` is ``transition`` when the world changed, from ``since`` (a year
        or an ISO date) if known, and ``correction`` when the old text was wrong.
        """
        try:
            memory = memory_manager.edit(
                memory_id, owner=_owner(request), text=text, category=category, kind=kind, since=since or None)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        if memory is None:
            raise HTTPException(404, f"Memory item {memory_id} not found")
        return {"ok": True, "message": "Memory updated successfully"}

    @router.delete("/{memory_id}")
    def delete_memory(request: Request, memory_id: str):
        """Delete a memory for good, with its history."""
        if memory_manager.delete(memory_id, owner=_owner(request)) is None:
            raise HTTPException(404, f"Memory item {memory_id} not found")
        return {"ok": True, "message": "Memory deleted successfully"}

    return router

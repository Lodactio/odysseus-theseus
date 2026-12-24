"""Remove a deleted account's entries from the vector indexes.

The indexes are derived data in a separate service, so they can be out of
reach while an account is deleted. Three cases:

- Reachable: the entries are deleted now. An error is raised to the caller,
  which keeps the username reserved until a retry succeeds.
- Lost: this process has used the index before and cannot reach it now. The
  error is raised too, because the open handles would keep serving the entries.
- Never reached by this process (an install without ChromaDB, or one whose
  ChromaDB is stopped): a library purge is recorded in ``PENDING_FILE``, and
  ``VectorRAG`` applies it before it serves or accepts any passage. The memory
  index needs no record: startup removes every entry whose memory is gone.
"""
from __future__ import annotations

import json
import logging
import os
from typing import Any, Dict, Iterable, List, Optional, Set

from core.atomic_io import atomic_write_json, store_transaction
from src.constants import DATA_DIR
from src.embedding_lanes import LANE_CUSTOM, LANE_FASTEMBED, collection_name
from src.path_confinement import confine

logger = logging.getLogger(__name__)

PENDING_FILE = os.path.join(DATA_DIR, "library_index_purges.json")

# Rows per call; ChromaDB rejects very large batches.
_BATCH = 500


def collections_of(client, base_name: str) -> List[Any]:
    """Every collection of ``base_name``, including lanes that are not active.

    Listed rather than fetched by name, so that an unreachable service raises
    instead of looking like a collection that does not exist.
    """
    wanted = {base_name, *(collection_name(base_name, lane) for lane in (LANE_CUSTOM, LANE_FASTEMBED))}
    present = {getattr(c, "name", c) for c in client.list_collections()}
    return [client.get_collection(name) for name in sorted(wanted & present)]


def _delete_ids(collection, ids: List[str]) -> None:
    for start in range(0, len(ids), _BATCH):
        collection.delete(ids=ids[start:start + _BATCH])


def update_metadata(collection, ids: List[str], changes: List[Dict[str, Any]]) -> None:
    """Set the given metadata keys of each row and keep its other keys."""
    for start in range(0, len(ids), _BATCH):
        collection.update(ids=ids[start:start + _BATCH], metadatas=changes[start:start + _BATCH])


def _under(path: Any, directory: Optional[str]) -> bool:
    if not directory or not isinstance(path, str) or not path:
        return False
    path = os.path.abspath(path)
    return path == directory or path.startswith(directory + os.sep)


# ---- Library passages ----

def _delete_passages(client, owner: str, directory: Optional[str]) -> Set[str]:
    """Delete the owner's passages, and any passage of a file in ``directory``.

    Returns the source paths of the deleted passages.
    """
    from src.rag_vector import COLLECTION_NAME

    directory = os.path.abspath(directory) if directory else None
    sources: Set[str] = set()
    for collection in collections_of(client, COLLECTION_NAME):
        rows = collection.get(include=["metadatas"])
        ids = []
        for row_id, meta in zip(rows.get("ids") or [], rows.get("metadatas") or []):
            meta = meta or {}
            source = meta.get("source")
            if str(meta.get("owner") or "").strip().lower() == owner or _under(source, directory):
                ids.append(row_id)
                if isinstance(source, str) and source:
                    sources.add(os.path.abspath(source))
        _delete_ids(collection, ids)
    return sources


def unlink_sources(sources: Iterable[str], upload_dir: str) -> List[str]:
    """Delete the given files that lie under ``upload_dir``; return those paths."""
    removed = []
    for source in sources:
        try:
            path = str(confine(upload_dir, source, allow_root=False))
        except (ValueError, OSError):
            continue
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        removed.append(source)
    return removed


def _read_pending() -> List[Dict[str, Any]]:
    try:
        with open(PENDING_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return []
    if not isinstance(data, list):
        raise ValueError("library_index_purges.json must hold a list")
    return data


@store_transaction(lambda: PENDING_FILE)
def _record_pending(entry: Dict[str, Any]) -> None:
    pending = _read_pending()
    if entry not in pending:
        atomic_write_json(PENDING_FILE, [*pending, entry], indent=2)


def purge_library_index(
    owner: str, upload_dir: str, *, directory_is_shared: bool, ever_used: bool = True,
) -> Set[str]:
    """Remove the owner's library passages; return the files they came from.

    ``upload_dir`` is the owner's upload directory. When another account maps
    to the same directory, only passages stamped with this owner are removed.
    ``ever_used`` False skips the record for an index that is out of reach.
    """
    from src.chroma_client import get_client_for_deletion

    client = get_client_for_deletion()
    if client is None:
        if not ever_used:
            return set()
        _record_pending({
            "owner": owner, "upload_dir": upload_dir, "shared": bool(directory_is_shared),
        })
        logger.warning("Library index not reachable; its purge will run before the index is next used")
        return set()
    return _delete_passages(client, owner, None if directory_is_shared else upload_dir)


def apply_pending_library_purges(client=None) -> int:
    """Apply recorded purges. Raises, and keeps the record, when one fails."""
    if not os.path.exists(PENDING_FILE):
        return 0
    if client is None:
        from src.chroma_client import get_chroma_client
        client = get_chroma_client()
    return _apply_pending(client)


@store_transaction(lambda: PENDING_FILE)
def _apply_pending(client) -> int:
    pending = _read_pending()
    # An account can have an entry for each of several folders. The first one
    # deletes all its passages, so their files are remembered for the others.
    sources: Dict[str, Set[str]] = {}
    for entry in pending:
        found = _delete_passages(client, entry["owner"], None if entry["shared"] else entry["upload_dir"])
        sources.setdefault(entry["owner"], set()).update(found)
    for entry in pending:
        unlink_sources(sources[entry["owner"]], entry["upload_dir"])
    if pending:
        os.remove(PENDING_FILE)
        logger.info("Applied %d recorded library index purge(s)", len(pending))
    return len(pending)


# ---- Memory vectors ----

def delete_memory_vectors(memory_ids: Iterable[str]) -> None:
    """Remove the given memories from every memory collection."""
    from src.chroma_client import get_client_for_deletion
    from src.memory_vector import MemoryVectorStore

    ids = [i for i in memory_ids if isinstance(i, str) and i]
    if not ids:
        return
    client = get_client_for_deletion()
    if client is None:
        logger.warning("Memory index not reachable; startup will remove the stale entries")
        return
    for collection in collections_of(client, MemoryVectorStore.COLLECTION_NAME):
        _delete_ids(collection, ids)


def remove_orphaned_memory_vectors(load_memories) -> int:
    """Delete memory vectors whose memory no longer exists.

    ``load_memories`` returns the authoritative entries and must raise when it
    cannot read them. It is called after the index is listed: memories are
    stored before they are indexed, so a new one is never taken for an orphan.
    """
    from src.chroma_client import get_chroma_client
    from src.memory_vector import MemoryVectorStore

    listed = [
        (collection, collection.get(include=[]).get("ids") or [])
        for collection in collections_of(get_chroma_client(), MemoryVectorStore.COLLECTION_NAME)
    ]
    known = {entry.get("id") for entry in load_memories()}
    orphans: Set[str] = set()
    for collection, ids in listed:
        stale = [i for i in ids if i not in known]
        _delete_ids(collection, stale)
        orphans.update(stale)
    return len(orphans)

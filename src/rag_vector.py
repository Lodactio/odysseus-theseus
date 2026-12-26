"""
rag_vector.py

Vector-based RAG using ChromaDB for storage and API-based embeddings.
Features: persistent storage, hybrid search (vector + keyword), sentence-aware chunking,
configurable embedding endpoint via EMBEDDING_URL env var.
"""

import os
import hashlib
import re
import logging
import numpy as np
from typing import List, Dict, Any, Optional, Set, Tuple

from src.constants import CHROMA_DIR
from src.index_walk import prune_index_dirs, is_indexable_file
from pathlib import Path

from src.embedding_lanes import (
    LANE_CUSTOM,
    LANE_FASTEMBED,
    build_embedding_lanes,
    collection_name,
    dedupe_results,
    lane_count,
    migrate_legacy_collection,
    query_lanes,
)

logger = logging.getLogger(__name__)

DEFAULT_FILE_EXTENSIONS: Set[str] = {
    '.txt', '.md', '.py', '.json', '.yaml', '.yml',
    '.csv', '.html', '.css', '.js', '.pdf'
}

# Tool-internal directories that match DEFAULT_FILE_EXTENSIONS but are never
# Directory-walk pruning is single-sourced in src.index_walk so the vector and
# keyword indexers apply the same hidden/junk policy and cannot drift (#5559).

VECTOR_WEIGHT = 0.7
KEYWORD_WEIGHT = 0.3

COLLECTION_NAME = "odysseus_rag"


_DEFAULT_TOP_K = 5
_DEFAULT_CHUNK_SIZE = 1000
_DEFAULT_CHUNK_OVERLAP = 200
# Rows per index request.
_PASSAGE_BATCH = 100
# A lane that refuses this many passages one after another is not reachable.
_MAX_FAILURES_IN_A_ROW = 3


def _file_version(path: str) -> Optional[Tuple[int, int]]:
    """Changes when the file is written to; None when it cannot be looked at."""
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return stat.st_mtime_ns, stat.st_size


def _file_is_gone(path: str) -> bool:
    """True only when nothing is at ``path``. A file that cannot be looked at
    (no permission, I/O error) is not known to be gone."""
    try:
        os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False
    return False


def _passage_key(text: str, metadata: Optional[Dict[str, Any]]) -> Tuple[str, str, str]:
    """What makes two rows the same passage: owner, file and text.

    Read from the row's metadata and never from its ID. Moving a file or
    renaming an account rewrites the metadata and keeps the ID.
    """
    metadata = metadata or {}
    return (metadata.get("owner") or "", metadata.get("source") or "", text)


def _missing_passages(
    collection, passages: Dict[Tuple[str, str, str], str]
) -> Dict[Tuple[str, str, str], str]:
    """The passages ``collection`` lacks, each with a free ID to store it at.

    ``passages`` maps a passage key to the ID made from that key.
    """
    held: Set[Tuple[str, str, str]] = set()
    taken: Set[str] = set()

    def look(**query) -> None:
        rows = collection.get(include=["documents", "metadatas"], **query)
        for row_id, text, meta in zip(rows["ids"], rows["documents"], rows["metadatas"]):
            taken.add(row_id)
            held.add(_passage_key(text, meta))

    sources = sorted({source for _owner, source, _text in passages if source})
    for start in range(0, len(sources), _PASSAGE_BATCH):
        look(where={"source": {"$in": sources[start:start + _PASSAGE_BATCH]}})
    ids = list(dict.fromkeys(passages.values()))
    for start in range(0, len(ids), _PASSAGE_BATCH):
        look(ids=ids[start:start + _PASSAGE_BATCH])

    missing = {}
    for key, doc_id in passages.items():
        if key in held:
            continue
        # A moved or renamed row keeps the ID made from its old file or owner.
        while doc_id in taken:
            doc_id = _generate_doc_id(doc_id, key[0], key[1])
            look(ids=[doc_id])
        if key not in held:
            taken.add(doc_id)
            missing[key] = doc_id
    return missing


def _unique_passages(rows: List[Dict[str, Any]], limit: int) -> List[Dict[str, Any]]:
    """The best ``limit`` rows, without the copies that identical files leave."""
    seen: Set[Tuple[str, str]] = set()
    unique = []
    for row in dedupe_results(rows):
        key = ((row.get("metadata") or {}).get("owner") or "", row.get("document") or "")
        if key in seen:
            continue
        seen.add(key)
        unique.append(row)
        if len(unique) >= limit:
            break
    return unique


def _generate_doc_id(text: str, owner: str = "", source: str = "") -> str:
    # Each owner's file keeps its own passages: two files (or two owners) with
    # byte-identical text must not share a row, or deleting one removes it for
    # the other. Without owner and source this is the text-only id.
    key = f"{owner}\x00{text}" if owner else text
    if source:
        key = f"source\x00{owner}\x00{source}\x00{text}"
    return f"doc_{hashlib.sha256(key.encode('utf-8')).hexdigest()[:16]}"


class VectorRAG:
    """RAG system using ChromaDB vector storage with hybrid search."""

    def __init__(self, persist_directory: str = CHROMA_DIR):
        self.persist_directory = persist_directory
        self._collection = None
        self._model = None
        self._lanes = []
        self._healthy = False

        Path(self.persist_directory).mkdir(parents=True, exist_ok=True)
        self._initialize_system()

    # ------------------------------------------------------------------
    # Initialization
    # ------------------------------------------------------------------

    def _initialize_system(self) -> bool:
        try:
            # Passages of accounts deleted while the index was out of reach go
            # before anything can be searched, copied to a lane or added.
            from src.index_purge import apply_pending_library_purges
            apply_pending_library_purges()
            self._lanes = build_embedding_lanes(COLLECTION_NAME)
            if not self._lanes:
                raise RuntimeError("No embedding lanes available")
            self._collection = next(
                (lane.collection for lane in self._lanes if lane.name == LANE_FASTEMBED),
                self._lanes[0].collection,
            )
            self._model = self._lanes[0].client
            migrate_legacy_collection(COLLECTION_NAME, self._lanes)
            logger.info(
                "VectorRAG ready (lanes=%s docs=%s)",
                [lane.name for lane in self._lanes],
                lane_count(self._lanes),
            )
            self._healthy = True
            return True

        except Exception as e:
            logger.error(f"VectorRAG init failed: {e}")
            self._healthy = False
            return False

    def _embed(self, texts: List[str]) -> List[List[float]]:
        if not self._lanes:
            return []
        return np.array(self._lanes[0].encode(texts), dtype=np.float32).tolist()

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def healthy(self) -> bool:
        if getattr(self, "_lanes", None):
            return self._healthy and bool(self._lanes)
        return self._healthy and getattr(self, "_collection", None) is not None

    @property
    def collection(self):
        """Expose the ChromaDB collection for direct access by personal_routes etc."""
        return self._collection

    def _active_collections(self):
        lanes = getattr(self, "_lanes", None)
        if lanes:
            return [(lane.name, lane.collection) for lane in lanes]
        collection = getattr(self, "_collection", None)
        return [("legacy", collection)] if collection is not None else []

    def _collections_for_delete(self):
        collections = []
        seen = set()

        def add(lane_name: str, collection) -> None:
            if collection is None:
                return
            key = getattr(collection, "name", None) or id(collection)
            if key in seen:
                return
            seen.add(key)
            collections.append((lane_name, collection))

        for lane_name, collection in self._active_collections():
            add(lane_name, collection)

        if getattr(self, "_lanes", None):
            try:
                from src.chroma_client import get_chroma_client

                client = get_chroma_client()
                try:
                    add("legacy", client.get_collection(COLLECTION_NAME))
                except Exception:
                    pass
                for lane_name in (LANE_CUSTOM, LANE_FASTEMBED):
                    try:
                        add(lane_name, client.get_collection(collection_name(COLLECTION_NAME, lane_name)))
                    except Exception:
                        pass
            except Exception:
                pass

        return collections

    # ------------------------------------------------------------------
    # Document operations
    # ------------------------------------------------------------------

    def add_document(self, text: str, metadata: Dict[str, Any]) -> bool:
        if not self.healthy:
            logger.error("Collection not initialized")
            return False
        if not text or not isinstance(text, str):
            return False
        if not metadata or not isinstance(metadata, dict):
            return False

        return any(self._store_passages([(text, metadata)]).values())

    def _store_passages(
        self, docs: List[tuple], added: Optional[set] = None
    ) -> Dict[str, Set[int]]:
        """Put each ``(text, metadata)`` into every lane that lacks it.

        Returns, for each lane, the positions in ``docs`` that the lane holds
        afterwards. One lane can fail while another stores everything.
        ``added`` collects the passages that were new to some lane.
        """
        positions: Dict[Tuple[str, str, str], List[int]] = {}
        passages: Dict[Tuple[str, str, str], str] = {}
        metadatas: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
        for i, (text, meta) in enumerate(docs):
            key = _passage_key(text, meta)
            positions.setdefault(key, []).append(i)
            passages[key] = _generate_doc_id(text, key[0], key[1])
            metadatas.setdefault(key, meta)

        def write(lane, keys, ids) -> None:
            texts = [key[2] for key in keys]
            lane.collection.add(
                ids=ids,
                embeddings=lane.encode(texts),
                documents=texts,
                metadatas=[metadatas[key] for key in keys],
            )

        held: Dict[str, Set[int]] = {}
        added = set() if added is None else added
        for lane in self._lanes:
            stored = held[lane.name] = set()
            try:
                missing = _missing_passages(lane.collection, passages)
            except Exception as e:
                logger.warning("index lookup failed in %s lane: %s", lane.name, e)
                continue
            for key in passages:
                if key not in missing:
                    stored.update(positions[key])

            new = list(missing)
            failures = 0
            for start in range(0, len(new), _PASSAGE_BATCH):
                if failures >= _MAX_FAILURES_IN_A_ROW:
                    break
                batch = new[start:start + _PASSAGE_BATCH]
                try:
                    write(lane, batch, [missing[key] for key in batch])
                    failures = 0
                    added.update(batch)
                    for key in batch:
                        stored.update(positions[key])
                    continue
                except Exception as e:
                    logger.warning("indexing %d passages failed in %s lane: %s", len(batch), lane.name, e)
                # One passage the model refuses must not take the others along.
                for key in batch:
                    if failures >= _MAX_FAILURES_IN_A_ROW or len(batch) == 1:
                        break
                    try:
                        write(lane, [key], [missing[key]])
                        failures = 0
                        added.add(key)
                        stored.update(positions[key])
                    except Exception as e:
                        failures += 1
                        logger.warning("indexing a passage failed in %s lane: %s", lane.name, e)
        return held

    def add_documents_batch(self, docs: List[tuple]) -> Dict[str, Any]:
        if not self.healthy:
            return {"success": False, "message": "Collection not initialized"}
        if not docs:
            return {"success": False, "message": "Empty document list"}

        valid = [
            (t, m) for t, m in docs
            if t and isinstance(t, str) and m and isinstance(m, dict)
        ]
        if not valid:
            return {"success": False, "message": "No valid documents"}

        added: set = set()
        stored = set().union(*self._store_passages(valid, added).values())
        if not stored:
            return {"success": False, "message": "No embedding lane accepted the batch"}

        return {
            "success": True,
            "added_count": len(added),
            "stored_count": len(stored),
            "total_count": len(docs),
            "failed_count": len(docs) - len(stored),
        }

    def rename_owner(
        self,
        old_owner: str,
        new_owner: str,
    ) -> Dict[str, Any]:
        """Rewrite existing RAG metadata after an auth username rename."""
        if not self.healthy:
            return {"success": False, "updated_count": 0, "message": "Collection not initialized"}

        old_owner = (old_owner or "").strip().lower()
        new_owner = (new_owner or "").strip().lower()
        if not old_owner or not new_owner or old_owner == new_owner:
            return {"success": True, "updated_count": 0, "message": "No owner rename needed"}

        updated_ids = set()
        failed_count = 0

        for lane_name, collection in self._collections_for_delete():
            try:
                results = collection.get(
                    where={"owner": old_owner},
                    include=["metadatas"],
                )
            except Exception as e:
                logger.warning("rename_owner metadata scan failed in %s lane: %s", lane_name, e)
                failed_count += 1
                continue

            ids = results.get("ids") or []
            metadatas = results.get("metadatas") or []
            if not ids:
                continue

            new_metas = []
            selected_ids = []
            for doc_id, meta in zip(ids, metadatas):
                if not isinstance(meta, dict):
                    continue
                next_meta = dict(meta)
                if str(next_meta.get("owner", "")).strip().lower() == old_owner:
                    next_meta["owner"] = new_owner
                selected_ids.append(doc_id)
                new_metas.append(next_meta)

            if not selected_ids:
                continue

            try:
                collection.update(ids=selected_ids, metadatas=new_metas)
                updated_ids.update(selected_ids)
            except Exception as e:
                logger.warning("rename_owner metadata update failed in %s lane: %s", lane_name, e)
                failed_count += len(selected_ids)

        success = failed_count == 0
        return {
            "success": success,
            "updated_count": len(updated_ids),
            "failed_count": failed_count,
            "message": f"Updated {len(updated_ids)} RAG chunk(s)",
        }

    # ------------------------------------------------------------------
    # Search — hybrid: vector similarity + keyword overlap
    # ------------------------------------------------------------------

    def search(self, query: str, k: int = _DEFAULT_TOP_K, owner: Optional[str] = None) -> List[Dict[str, Any]]:
        if not self.healthy:
            return []
        if not query or not isinstance(query, str):
            return []
        if lane_count(self._lanes) == 0:
            return []

        try:
            where_filter = {"owner": owner} if owner else None
            query_words = set(query.lower().split())
            pool = min(k * 6 if owner else k * 3, max(k, 20))

            # Copies of one passage can use up the pool. Look deeper once.
            for pool in (pool, pool * 4):
                candidates = []
                more = False
                for lane, results in query_lanes(
                    self._lanes,
                    query,
                    n_results=lambda lane: min(pool, lane.count()),
                    where=where_filter,
                    include=["documents", "metadatas", "distances"],
                    raise_if_all_failed=True,
                ):
                    more = more or len(results["ids"][0]) == pool
                    for idx in range(len(results["ids"][0])):
                        doc_id = results["ids"][0][idx]
                        distance = results["distances"][0][idx]
                        doc_text = results["documents"][0][idx]
                        meta = results["metadatas"][0][idx]

                        vector_sim = 1.0 - distance
                        doc_words = set(doc_text.lower().split())
                        overlap = len(query_words & doc_words)
                        keyword_score = overlap / len(query_words) if query_words else 0.0
                        hybrid_score = (VECTOR_WEIGHT * vector_sim) + (KEYWORD_WEIGHT * keyword_score)

                        candidates.append({
                            "id": doc_id,
                            "document": doc_text,
                            "metadata": meta,
                            "distance": round(distance, 4),
                            "similarity": round(hybrid_score, 4),
                            "vector_similarity": round(vector_sim, 4),
                            "keyword_score": round(keyword_score, 4),
                            "embedding_lane": lane.name,
                        })

                candidates.sort(key=lambda c: c["similarity"], reverse=True)
                top = _unique_passages(candidates, k)
                if len(top) >= k or not more:
                    break

            logger.info(f"Hybrid search for '{query[:60]}': {len(top)} results")
            return top

        except Exception as e:
            logger.error(f"search failed: {e}")
            return self._keyword_search_fallback(query, k, owner=owner)

    def _keyword_search_fallback(self, query: str, k: int = _DEFAULT_TOP_K, owner: Optional[str] = None) -> List[Dict[str, Any]]:
        try:
            if not self._active_collections():
                return []

            query_words = query.lower().split()
            scored = []
            for lane_name, collection in self._active_collections():
                if collection.count() == 0:
                    continue
                all_docs = collection.get(include=["documents", "metadatas"])
                if not all_docs["ids"]:
                    continue
                for i, doc in enumerate(all_docs["documents"]):
                    meta = all_docs["metadatas"][i]
                    if owner and meta.get("owner") != owner:
                        continue
                    doc_lower = doc.lower()
                    score = sum(1 for w in query_words if w in doc_lower)
                    if score > 0:
                        scored.append({
                            "id": all_docs["ids"][i],
                            "document": doc,
                            "metadata": meta,
                            "distance": 0,
                            "similarity": score,
                            "search_type": "keyword_fallback",
                            "embedding_lane": lane_name,
                        })

            scored.sort(key=lambda x: x["similarity"], reverse=True)
            return _unique_passages(scored, k)
        except Exception as e:
            logger.error(f"keyword fallback failed: {e}")
            return []

    # ------------------------------------------------------------------
    # Index management
    # ------------------------------------------------------------------

    def rebuild_index(self) -> bool:
        try:
            from src.chroma_client import get_chroma_client
            client = get_chroma_client()
            try:
                client.delete_collection(COLLECTION_NAME)
            except Exception:
                pass
            for name in (
                collection_name(COLLECTION_NAME, LANE_CUSTOM),
                collection_name(COLLECTION_NAME, LANE_FASTEMBED),
            ):
                try:
                    client.delete_collection(name)
                except Exception:
                    pass
            # Rebuild means empty current lanes. Clear the legacy unsuffixed
            # collection too so startup migration cannot resurrect stale docs.
            self._lanes = build_embedding_lanes(COLLECTION_NAME)
            self._collection = next(
                (lane.collection for lane in self._lanes if lane.name == LANE_FASTEMBED),
                self._lanes[0].collection if self._lanes else None,
            )
            self._healthy = True
            return True
        except Exception as e:
            logger.error(f"rebuild_index failed: {e}")
            self._healthy = False
            return False

    def get_stats(self) -> Dict[str, Any]:
        if not self.healthy:
            return {"error": "Collection not initialized"}
        try:
            return {
                "document_count": lane_count(self._lanes),
                "embedding_model": f"{self._lanes[0].model} @ {self._lanes[0].url}" if self._lanes else "N/A",
                "persist_directory": self.persist_directory,
                "collection_name": COLLECTION_NAME,
                "embedding_lanes": [lane.stats() for lane in self._lanes],
                "healthy": True,
            }
        except Exception as e:
            logger.error(f"get_stats failed: {e}")
            return {"error": str(e), "healthy": False}

    # ------------------------------------------------------------------
    # Directory indexing
    # ------------------------------------------------------------------

    def index_personal_documents(
        self, directory: str, file_extensions: Optional[set] = None, owner: Optional[str] = None
    ) -> Dict[str, Any]:
        if file_extensions is None:
            file_extensions = DEFAULT_FILE_EXTENSIONS

        indexed = 0
        failed = 0
        # What each file that could be read holds now, and its size and
        # modification time from just before it was read.
        current: Dict[str, tuple] = {}

        try:
            for root, dirs, files in os.walk(directory):
                # Prune in place so os.walk never descends into hidden or junk
                # directories (#5559), via the shared index_walk policy. The
                # passed-in root is exempt: a user who deliberately targets a
                # hidden directory gets it.
                prune_index_dirs(dirs)
                for fname in files:
                    if not is_indexable_file(fname):
                        continue
                    fpath = os.path.join(root, fname)
                    ext = Path(fname).suffix.lower()
                    if ext not in file_extensions:
                        continue

                    try:
                        seen = _file_version(fpath)
                        if ext == '.pdf':
                            from src.personal_docs import extract_pdf_text
                            content = extract_pdf_text(fpath)
                        else:
                            with open(fpath, 'r', encoding='utf-8') as f:
                                content = f.read()

                        if not content or not content.strip():
                            # An emptied file has no passages left. For a PDF,
                            # no text can also mean extraction failed.
                            if ext != '.pdf':
                                current[os.path.abspath(fpath)] = (set(), seen)
                            continue

                        meta = {
                            'source': fpath,
                            'filename': fname,
                            'directory': root,
                            'type': ext,
                        }
                        if owner:
                            meta['owner'] = owner

                        chunks = self._split_into_chunks(content)
                        current[os.path.abspath(fpath)] = (set(chunks), seen)
                        docs = [(chunk, {**meta, 'chunk_id': i}) for i, chunk in enumerate(chunks)]
                        stored = set().union(*self._store_passages(docs).values())
                        indexed += len(stored)
                        failed += len(chunks) - len(stored)
                    except Exception as e:
                        logger.error(f"index {fpath}: {e}")
                        failed += 1

            removed, incomplete = self._remove_outdated(directory, current, owner)

            return {
                'success': True,
                'indexed_count': indexed,
                'failed_count': failed,
                'removed_count': removed,
                'incomplete_count': incomplete,
                'message': f'Indexed {indexed} chunks from {directory}',
            }
        except Exception as e:
            logger.error(f"index_personal_documents {directory}: {e}")
            return {'success': False, 'indexed_count': indexed, 'failed_count': failed, 'message': str(e)}

    def _remove_outdated(
        self, directory: str, current: Dict[str, tuple], owner: Optional[str]
    ) -> Tuple[int, int]:
        """Remove the passages under ``directory`` that its files no longer hold.

        Only the passages of ``owner`` and ownerless ones are touched, or only
        ownerless ones when there is no owner. A collection loses the old
        passages of a file only once it holds every new one for ``owner``. The
        unsuffixed collection of old installs is never searched, only copied
        into empty lanes, so it follows the active lanes.

        Returns how many passages were removed, and how many current ones are
        missing from at least one active lane.
        """
        directory = os.path.abspath(directory)
        # A folder that is missing as a whole may only be out of reach.
        if not os.path.isdir(directory):
            return 0, 0
        prefix = os.path.join(directory, "")
        run_owner = owner or ""
        active = {lane.collection.name for lane in getattr(self, "_lanes", None) or []}
        behind: set = set()  # files an active lane does not fully hold
        missing: set = set()
        unchecked = False
        removed_ids = set()

        for lane_name, collection in self._collections_for_delete():
            is_active = collection.name in active
            try:
                results = collection.get(include=["metadatas"])
                rows: Dict[str, list] = {}
                for doc_id, meta in zip(results["ids"], results["metadatas"]):
                    if not isinstance(meta, dict) or not isinstance(meta.get("source"), str):
                        continue
                    row_owner = meta.get("owner") or ""
                    if row_owner not in ("", run_owner):
                        continue
                    source = os.path.abspath(meta["source"])
                    if source.startswith(prefix):
                        rows.setdefault(source, []).append((doc_id, row_owner))

                wanted = [doc_id for source in rows if source in current for doc_id, _ in rows[source]]
                texts: Dict[str, str] = {}
                for i in range(0, len(wanted), _PASSAGE_BATCH):
                    found = collection.get(ids=wanted[i:i + _PASSAGE_BATCH], include=["documents"])
                    texts.update(zip(found["ids"], found["documents"]))

                stale = []
                for source, (chunks, seen) in current.items():
                    held = rows.get(source, [])
                    lacking = chunks - {texts.get(i) for i, o in held if o == run_owner}
                    if is_active:
                        if lacking:
                            behind.add(source)
                            missing.update((source, text) for text in lacking)
                    if lane_name == "legacy":
                        if unchecked or source in behind:
                            continue
                    elif lacking:
                        continue
                    # A file that changed while this run was at work may have
                    # newer passages from another run.
                    if _file_version(source) != seen:
                        continue
                    stale += [i for i, _ in held if texts.get(i) not in chunks]
                for source, held in rows.items():
                    if source not in current and _file_is_gone(source):
                        stale += [i for i, _ in held]

                for i in range(0, len(stale), _PASSAGE_BATCH):
                    collection.delete(ids=stale[i:i + _PASSAGE_BATCH])
                    removed_ids.update(stale[i:i + _PASSAGE_BATCH])
            except Exception as e:
                unchecked = unchecked or is_active
                logger.warning("removing outdated passages failed in %s lane: %s", lane_name, e)
        if removed_ids:
            logger.info(f"Removed {len(removed_ids)} outdated chunks from {directory}")
        if missing:
            logger.warning(
                f"{len(missing)} passages under {directory} are not in every embedding lane; "
                "their files keep older passages there until indexed again"
            )
        return len(removed_ids), len(missing)

    def remove_directory(self, directory: str) -> Dict[str, Any]:
        """Remove all chunks under ``directory`` (recursively), and nothing else.

        Selection is a Python-side path-boundary match on each chunk's stored
        ``source`` full path, NOT a Chroma metadata ``where`` filter. No Chroma
        metadata operator selects a scalar string by path prefix (``$contains``
        targets document content / list membership, not a ``source`` substring),
        and a plain substring would over-delete siblings — removing ``/docs``
        must not touch ``/docs2`` or ``/docs_personal``. We therefore match
        ``source == directory`` or ``source`` startswith ``directory + os.sep``,
        the same boundary rule add_directory uses for exclusions. ``directory``
        is abspath-normalized so it matches the absolute ``source`` that indexing
        always stores, regardless of how the caller passed it in.
        """
        if not self.healthy:
            return {"success": False, "message": "Collection not initialized"}
        directory = os.path.abspath(directory)
        try:
            removed_ids = set()
            for _lane_name, collection in self._collections_for_delete():
                results = collection.get(include=["metadatas"])
                ids = [
                    results["ids"][i]
                    for i, m in enumerate(results["metadatas"])
                    if isinstance(m, dict)
                    and isinstance(m.get("source"), str)
                    and (m["source"] == directory or m["source"].startswith(directory + os.sep))
                ]
                if ids:
                    collection.delete(ids=ids)
                    removed_ids.update(ids)
            if not removed_ids:
                return {"success": True, "removed_count": 0, "message": "No docs found"}

            n = len(removed_ids)
            logger.info(f"Removed {n} chunks from {directory}")
            return {"success": True, "removed_count": n, "message": f"Removed {n} chunks"}
        except Exception as e:
            logger.error(f"remove_directory {directory}: {e}")
            return {"success": False, "message": str(e)}

    def reindex_directory(
        self, directory: str, file_extensions: Optional[set] = None
    ) -> Dict[str, Any]:
        remove_result = self.remove_directory(directory)
        if not remove_result.get("success"):
            return remove_result
        index_result = self.index_personal_documents(directory, file_extensions)
        return {
            "success": index_result.get("success", False),
            "message": (
                f"Re-index for {directory}: removed {remove_result.get('removed_count', 0)}, "
                f"{index_result.get('message', '')}"
            ),
            "removed_count": remove_result.get("removed_count", 0),
            "indexed_count": index_result.get("indexed_count", 0),
            "failed_count": index_result.get("failed_count", 0),
        }

    # ------------------------------------------------------------------
    # Sentence-boundary-aware chunking
    # ------------------------------------------------------------------

    def _split_into_chunks(
        self, text: str, chunk_size: int = _DEFAULT_CHUNK_SIZE, overlap: int = _DEFAULT_CHUNK_OVERLAP
    ) -> List[str]:
        if not text:
            return []
        if len(text) <= chunk_size:
            return [text]

        # Split into sentences first
        sentences = re.split(r'(?<=[.!?])\s+|\n{2,}', text)
        sentences = [s.strip() for s in sentences if s.strip()]

        chunks: List[str] = []
        current_chunk: List[str] = []
        current_len = 0

        for sentence in sentences:
            sent_len = len(sentence)

            # If a single sentence exceeds chunk_size, split it by character
            if sent_len > chunk_size:
                # Flush current chunk first
                if current_chunk:
                    chunks.append(' '.join(current_chunk))
                    current_chunk = []
                    current_len = 0

                # Hard-split the long sentence
                for start in range(0, sent_len, chunk_size - overlap):
                    chunks.append(sentence[start:start + chunk_size])
                continue

            if current_len + sent_len + 1 > chunk_size and current_chunk:
                chunks.append(' '.join(current_chunk))
                # Keep last few sentences for overlap
                overlap_sentences: List[str] = []
                overlap_len = 0
                for s in reversed(current_chunk):
                    if overlap_len + len(s) > overlap:
                        break
                    overlap_sentences.insert(0, s)
                    overlap_len += len(s) + 1
                current_chunk = overlap_sentences
                current_len = sum(len(s) for s in current_chunk) + max(0, len(current_chunk) - 1)

            current_chunk.append(sentence)
            current_len += sent_len + (1 if current_len > 0 else 0)

        if current_chunk:
            chunks.append(' '.join(current_chunk))

        return chunks if chunks else [text]

    # ------------------------------------------------------------------
    # Delete by metadata
    # ------------------------------------------------------------------

    def delete_by_source(self, source: str) -> int:
        """Remove all chunks whose metadata['source'] matches *source*.
        Returns the number of removed chunks."""
        if not self.healthy:
            return 0
        try:
            removed_ids = set()
            for _lane_name, collection in self._collections_for_delete():
                results = collection.get(
                    where={"source": source},
                    include=[],
                )
                ids = results.get("ids", [])
                if ids:
                    collection.delete(ids=ids)
                    removed_ids.update(ids)
            logger.info(f"Deleted {len(removed_ids)} chunks for source={source}")
            return len(removed_ids)
        except Exception as e:
            logger.error(f"delete_by_source failed: {e}")
            return 0

    # ------------------------------------------------------------------
    # Convenience
    # ------------------------------------------------------------------

    def retrieve(self, query: str, k: int = _DEFAULT_TOP_K) -> List[str]:
        return [r['document'] for r in self.search(query, k)]

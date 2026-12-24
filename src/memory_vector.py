"""The search index over memories, in ChromaDB.

It is derived from the store in src/memory.py and follows the change log there,
so nobody has to tell it about an edit. An entry holds no text. Its key names
the memory, the text it was made from and the embedding model, so late work
never overwrites newer work, and every search result is checked against the
store before it is returned. See docs/theseus/decisions/0006-information-contract.md.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Collection, Dict, Iterable, List, Optional, Sequence

import numpy as np
from sqlalchemy import func, select

from core.database import InformationChange, MemoryItem
from src import index_state
from src.constants import MEMORY_RECALL_COUNT
from src.embedding_lanes import (
    LANE_CUSTOM,
    LANE_FASTEMBED,
    EmbeddingLane,
    build_embedding_lanes,
    collection_name,
    dedupe_results,
    embedding_generation,
    lane_count,
)
from src.index_purge import collections_of
from src.information.access import Origin
from src.information.ref import ItemRef, content_version
from src.information.representation import Modality, Representation, RepresentationConfig
from src.memory import MemoryManager, Owner, memories_changed, memory_version

logger = logging.getLogger(__name__)

KIND = "memory"
_DEFAULT_TOP_K = MEMORY_RECALL_COUNT
_DUPLICATE_SIMILARITY_THRESHOLD = 0.92
# Memories per round of embedding and writing.
_BATCH = 100
# Entries per request when many are read.
_PAGE = 1000
# Up to this many memories, a search asks for all of them, so that it can tell
# when the index left one out.
_COMPLETE_UP_TO = 200
# How soon an edit made by another process is seen; this process is told at once.
_POLL_SECONDS = 5
# Waits after a failure: the first, doubling up to the last.
_RETRY_SECONDS = (5, 300)
_PRUNE_SECONDS = 3600
_LANE_PRIORITY = {LANE_CUSTOM: 0, LANE_FASTEMBED: 1}


class MemoryIndexUnavailable(RuntimeError):
    """The index cannot answer now. Never treat it as "no memories"."""


def _config(lane: EmbeddingLane) -> str:
    return RepresentationConfig(
        form="embedding", modality=Modality.TEXT, producer=lane.model or lane.name,
        settings={"lane": lane.name, "url": lane.url, "dimension": lane.dimension},
    ).fingerprint


class MemoryVectorStore:
    """Semantic search over memories. Calls block; use a thread from async code."""

    COLLECTION_NAME = "odysseus_memories"

    def __init__(self, manager: MemoryManager):
        self._manager = manager
        self._lanes: List[EmbeddingLane] = []
        self._configs: Dict[str, str] = {}
        self._to_compare: set[str] = set()
        self._waiting: List[Any] = []       # collections whose endpoint is out of reach
        self._compared_at = 0.0
        self._generation = -1
        self._healthy = False
        self._following = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        try:
            self._connect()
        except Exception as e:
            logger.warning("The memory index is not available: %s", e)

    # ── Connection ──

    def _connect(self) -> None:
        generation = embedding_generation()
        self._healthy = False
        try:
            lanes = build_embedding_lanes(self.COLLECTION_NAME, keep_rows=False)
        except Exception as e:
            raise MemoryIndexUnavailable(str(e)) from e
        if not lanes:
            raise MemoryIndexUnavailable("no embedding model is available")
        self._configs = {lane.name: _config(lane) for lane in lanes}
        self._to_compare = {lane.name for lane in lanes}
        self._lanes, self._generation, self._healthy = lanes, generation, True
        self._compared_at = time.monotonic()

    def _state_name(self, lane: EmbeddingLane) -> str:
        return f"{KIND}:{self._configs[lane.name]}"

    @property
    def healthy(self) -> bool:
        return self._healthy

    def count(self) -> int:
        return lane_count(self._lanes) if self._healthy else 0

    def get_stats(self) -> Dict:
        return {"healthy": self.healthy, "count": self.count(), "lanes": [lane.stats() for lane in self._lanes]}

    # ── Following the change log ──

    def start(self) -> None:
        """Follow the log in a thread until :meth:`stop`."""
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="memory-index", daemon=True)
            self._thread.start()

    def stop(self, timeout: float = 10) -> None:
        self._stop.set()
        memories_changed.set()
        if self._thread is not None:
            self._thread.join(timeout)

    def _run(self) -> None:
        failures = 0
        pruned_at = float("-inf")
        while not self._stop.is_set():
            memories_changed.clear()
            try:
                self.catch_up()
                failures = 0
            except Exception as e:
                level = logging.WARNING if not failures else logging.DEBUG
                logger.log(level, "The memory index could not be brought up to date and will be tried again: %s", e)
                failures += 1
            if time.monotonic() - pruned_at >= _PRUNE_SECONDS:
                pruned_at = time.monotonic()
                try:
                    self._manager.prune_history()
                except Exception as e:
                    logger.warning("Old memory history was not removed: %s", e)
            if failures:
                # Edits must not shorten this wait, or each would retry a dead service.
                first, last = _RETRY_SECONDS
                self._stop.wait(min(first * 2 ** min(failures - 1, 10), last))
            else:
                memories_changed.wait(_POLL_SECONDS)

    def _comparison_due(self) -> bool:
        from src.settings import DEFAULT_SETTINGS, get_setting

        key = "memory_index_compare_hours"
        try:
            hours = float(get_setting(key, DEFAULT_SETTINGS[key]))
        except (TypeError, ValueError):
            hours = DEFAULT_SETTINGS[key]
        return hours > 0 and time.monotonic() - self._compared_at >= hours * 3600

    def catch_up(self) -> None:
        """Bring every lane up to date. Raises when one of them cannot be."""
        with self._following:
            if not self._healthy or self._generation != embedding_generation() or self._comparison_due():
                self._connect()
            errors = []
            for lane in self._lanes:
                try:
                    self._follow(lane)
                except index_state.ClaimTaken:
                    logger.debug("Another worker follows the memory log for %s", lane.name)
                except Exception as e:
                    logger.debug("Memory index lane %s failed", lane.name, exc_info=True)
                    errors.append(f"{lane.name}: {e}")
            if errors:
                if len(errors) == len(self._lanes):
                    self._healthy = False
                raise MemoryIndexUnavailable("; ".join(errors))

    def _follow(self, lane: EmbeddingLane) -> None:
        name, collection = self._state_name(lane), str(lane.collection.id)
        with self._manager.session() as db:
            position = index_state.followed(db, name, collection)
            newest = index_state.last_change(db, KIND)
        compare = lane.name in self._to_compare or position is None or position > newest
        if not compare and position == newest:
            return
        with self._manager.session(write=True) as db:
            held = index_state.claim(db, name)
        try:
            if compare:
                self._compare(lane, held, collection)
                self._to_compare.discard(lane.name)
                with self._manager.session(write=True) as db:
                    index_state.forget_followed(db, KIND, [self._state_name(each) for each in self._lanes])
                self._tidy_unused_collections()
            else:
                self._apply_changes(lane, held)
        finally:
            with self._manager.session(write=True) as db:
                index_state.release(db, held)

    def _apply_changes(self, lane: EmbeddingLane, held: index_state.IndexClaim) -> None:
        position = held.position
        while not self._stop.is_set():
            with self._manager.session() as db:
                changes = db.execute(
                    select(InformationChange.number, InformationChange.item_id)
                    .where(InformationChange.kind == KIND, InformationChange.number > position)
                    .order_by(InformationChange.number).limit(_BATCH)).all()
            if not changes:
                return
            ids = sorted({change.item_id for change in changes})
            found = lane.collection.get(where={"item_id": {"$in": ids}}, include=["metadatas"])
            wanted = self._wanted(lane, ids)
            self._bring_in_line(lane, held, _rows(found), wanted)
            gone = sorted(set(ids) - {meta["item_id"] for meta, _ in wanted.values()})
            for collection in self._waiting if gone else ():
                collection.delete(where={"item_id": {"$in": gone}})
            position = changes[-1].number
            with self._manager.session(write=True) as db:
                index_state.advance(db, held, position)

    def _compare(self, lane: EmbeddingLane, held: index_state.IndexClaim, collection: str) -> None:
        """Compare all entries with all memories.

        The order matters. What happens after the position is read is still to
        come in the log, and a memory is stored before it is indexed, so an
        entry that is listed without a memory is really old.
        """
        with self._manager.session() as db:
            position = index_state.last_change(db, KIND)
        present: Dict[str, dict] = {}
        while True:
            page = _rows(lane.collection.get(include=["metadatas"], limit=_PAGE, offset=len(present)))
            if not page:
                break
            present.update(page)
        self._bring_in_line(lane, held, present, self._wanted(lane, None))
        if self._stop.is_set():
            return
        with self._manager.session(write=True) as db:
            index_state.compared(db, held, position, collection)

    def _wanted(self, lane: EmbeddingLane, ids: Optional[Sequence[str]]) -> Dict[str, tuple[dict, str]]:
        """The entries the store calls for now: key to metadata and text."""
        query = select(MemoryItem).where(MemoryItem.replaced_at.is_(None))
        if ids is not None:
            query = query.where(MemoryItem.id.in_(ids))
        wanted = {}
        with self._manager.session() as db:
            for row in db.scalars(query):
                version = memory_version(row.text, row.category)
                text_version = content_version(row.text)
                key = Representation(ItemRef(KIND, row.id, version), text_version, self._configs[lane.name]).id
                wanted[key] = ({
                    "kind": KIND, "item_id": row.id, "account_id": row.account_id,
                    "version": version, "input": text_version, "origin": row.origin,
                    "untrusted": row.origin == Origin.OUTSIDE.value, "project": "",
                }, row.text)
        return wanted

    def _bring_in_line(self, lane: EmbeddingLane, held: index_state.IndexClaim,
                       present: Dict[str, dict], wanted: Dict[str, tuple[dict, str]]) -> None:
        """New entries first, so that an edited memory can be found throughout."""
        missing = [key for key in wanted if key not in present]
        for batch in _batches(missing):
            if self._stop.is_set():
                return
            vectors = _embed_each(lane, {key: wanted[key][1] for key in batch})
            # Embedding can take long. Write only what is still wanted.
            still = self._wanted(lane, sorted({wanted[key][0]["item_id"] for key in batch}))
            keys = [key for key in batch if key in vectors and key in still]
            self._renew(held)
            if keys:
                lane.collection.upsert(ids=keys, embeddings=[vectors[key] for key in keys],
                                       metadatas=[still[key][0] for key in keys])
        moved = [key for key in wanted if key in present and present[key] != wanted[key][0]]
        for batch in _batches(moved):
            self._renew(held)
            lane.collection.update(ids=batch, metadatas=[wanted[key][0] for key in batch])
        for batch in _batches([key for key in present if key not in wanted]):
            self._renew(held)
            lane.collection.delete(ids=batch)

    def _renew(self, held: index_state.IndexClaim) -> None:
        with self._manager.session(write=True) as db:
            index_state.renew(db, held)

    def _tidy_unused_collections(self) -> None:
        """Older versions kept texts in the index, and a removed embedding
        endpoint leaves its collection behind. A collection that nothing follows
        only stays while its endpoint is configured but out of reach."""
        from src.chroma_client import get_chroma_client
        from src.embeddings import configured_embedding_endpoint

        client = get_chroma_client()
        used = {lane.collection_name for lane in self._lanes}
        may_return = {collection_name(self.COLLECTION_NAME, LANE_FASTEMBED)}
        if configured_embedding_endpoint()["url"]:
            may_return.add(collection_name(self.COLLECTION_NAME, LANE_CUSTOM))
        waiting = []
        for collection in collections_of(client, self.COLLECTION_NAME):
            if collection.name in used:
                continue
            rows = _rows(collection.get(include=["metadatas"], limit=1))
            if collection.name in may_return and all("item_id" in meta for meta in rows.values()):
                waiting.append(collection)
            else:
                client.delete_collection(collection.name)
        self._waiting = waiting

    # ── Searching ──

    def search(self, query: str, k: int = _DEFAULT_TOP_K, owner: Owner = None,
               only: Optional[Collection[str]] = None) -> List[Dict]:
        """The ``k`` memories of ``owner`` closest to ``query``, best first, as
        ``{"memory_id", "score", "embedding_lane"}``.

        ``only`` limits the search to these IDs. Raises MemoryIndexUnavailable
        when no lane can answer.
        """
        scope = self._manager.scope(owner)
        if scope.nothing or k <= 0 or not query.strip():
            return []
        if not self._healthy:
            raise MemoryIndexUnavailable("The memory index is not available")
        found, errors, answered = [], [], False
        for lane in list(self._lanes):
            try:
                with self._manager.session() as db:
                    ready = index_state.followed(db, self._state_name(lane), str(lane.collection.id))
                if ready is None:
                    raise MemoryIndexUnavailable("the index is still being built")
                found += self._search_lane(lane, query, k, scope, only)
                answered = True
            except Exception as e:
                errors.append(f"{lane.name}: {e}")
        if not answered:
            raise MemoryIndexUnavailable("; ".join(errors) or "The memory index is not available")
        if errors:
            logger.warning("Memory search ran without %s", "; ".join(errors))
        found.sort(key=lambda hit: (-hit["score"], _LANE_PRIORITY.get(hit["embedding_lane"], 99)))
        return dedupe_results(found, id_key="memory_id", limit=k)

    def _search_lane(self, lane, query, k, scope, only) -> List[Dict]:
        """The closest memories in one lane.

        ChromaDB's search is approximate. Among many nearly equal texts of
        others, it can miss all of a person's own even with a filter, and
        reports no error. So a small set is asked for completely, and when
        something is missing from the answer, everything is compared here.
        """
        total, expected = int(lane.collection.count()), self._count(scope, only)
        if not total or not expected:
            return []
        vector = lane.encode([query])[0]
        small = expected <= _COMPLETE_UP_TO
        where = None if scope.everyone else {"account_id": scope.account_id}
        if small and only is not None:
            where = {"item_id": {"$in": sorted(only)}} if len(only) <= _COMPLETE_UP_TO else where
        wanted = max(k, expected) if small else k
        needed = expected if small else min(k, expected)
        while True:
            answer = lane.collection.query(
                query_embeddings=[vector], n_results=min(wanted, total), where=where,
                include=["distances", "metadatas"])
            metadatas = answer["metadatas"][0]
            hits = self._hits(lane, metadatas, answer["distances"][0], scope, only)
            if len(hits) >= needed:
                return hits[:k]
            if wanted >= total or len(metadatas) < wanted:
                return self._compare_all(lane, vector, where, scope, only)[:k]
            # Some entries were old or not asked for: look further down the list.
            wanted *= 4

    def _compare_all(self, lane, vector, where, scope, only) -> List[Dict]:
        """An exact search, for when the index left something out."""
        metadatas: List[dict] = []
        distances: List[float] = []
        while True:
            page = lane.collection.get(where=where, include=["embeddings", "metadatas"],
                                       limit=_PAGE, offset=len(metadatas))
            if not page["ids"]:
                break
            stored = np.asarray(page["embeddings"], dtype=float)
            query = np.asarray(vector, dtype=float)
            length = np.linalg.norm(stored, axis=1) * np.linalg.norm(query)
            distances += (1.0 - (stored @ query) / np.where(length == 0, 1.0, length)).tolist()
            metadatas += page["metadatas"]
        order = sorted(range(len(metadatas)), key=distances.__getitem__)
        return self._hits(lane, [metadatas[i] for i in order], [distances[i] for i in order], scope, only)

    def _hits(self, lane, metadatas, distances, scope, only) -> List[Dict]:
        """Those that are asked for and still say what the store says."""
        current = self._current([m["item_id"] for m in metadatas], scope)
        return [
            # Cosine distance is 1 - similarity.
            {"memory_id": meta["item_id"], "score": round(1.0 - distance, 4), "embedding_lane": lane.name}
            for meta, distance in zip(metadatas, distances)
            if current.get(meta["item_id"]) == meta["input"] and (only is None or meta["item_id"] in only)
        ]

    def _count(self, scope, only) -> int:
        """How many memories the search is about."""
        query = select(func.count()).select_from(MemoryItem).where(scope.visible(), MemoryItem.replaced_at.is_(None))
        with self._manager.session() as db:
            if only is None:
                return db.scalar(query)
            return sum(db.scalar(query.where(MemoryItem.id.in_(batch))) for batch in _batches(sorted(only)))

    def _current(self, ids: List[str], scope) -> Dict[str, str]:
        """The fingerprints of these memories' texts, as the store has them now."""
        out: Dict[str, str] = {}
        with self._manager.session() as db:
            for batch in _batches(sorted(set(ids))):
                for row in db.execute(select(MemoryItem.id, MemoryItem.text).where(
                        MemoryItem.id.in_(batch), scope.visible(), MemoryItem.replaced_at.is_(None))):
                    out[row.id] = content_version(row.text)
        return out

    def find_similar(self, text: str, threshold: float = _DUPLICATE_SIMILARITY_THRESHOLD,
                     owner: Owner = None) -> Optional[str]:
        """The ID of a memory of ``owner`` that says nearly the same, if any."""
        best = self.search(text, 1, owner)
        return best[0]["memory_id"] if best and best[0]["score"] >= threshold else None


def _batches(items: Sequence[Any]) -> Iterable[List[Any]]:
    for start in range(0, len(items), _BATCH):
        yield list(items[start:start + _BATCH])


def _rows(answer: Dict[str, Any]) -> Dict[str, dict]:
    return dict(zip(answer["ids"], (dict(meta or {}) for meta in answer["metadatas"] or [])))


def _embed_each(lane: EmbeddingLane, texts: Dict[str, str]) -> Dict[str, List[float]]:
    """Embed the texts. When a model refuses one of them, the others still are:
    one memory must not hold up the index. It is tried again at the next
    complete comparison. Raises when the model does not answer at all."""
    keys = list(texts)
    try:
        return dict(zip(keys, lane.encode([texts[key] for key in keys])))
    except Exception:
        lane.encode(["memory"])     # raises when it is not about these texts
    out, error = {}, None
    for key in keys:
        try:
            out[key] = lane.encode([texts[key]])[0]
        except Exception as e:
            error = e
    if error:
        logger.warning("%d memories could not be embedded by %s and are only found by words: %s",
                       len(keys) - len(out), lane.name, error)
    return out

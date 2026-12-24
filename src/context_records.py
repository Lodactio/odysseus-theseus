"""Where records of model requests are kept, and who may read them.

``src/context/`` works out what each request held. This module saves it in
its own SQLite file, ``data/context_records.db``, so that a busy agent run
never waits for, or holds up, the main database. A record holds references,
sizes and hashes. The text itself is saved only when
``context_record_full_text`` is on, with secrets and image data removed.

Every read names an owner. Deleting a chat or an account deletes its records,
also when a request is still running and would save one afterwards.
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
from typing import Any, Iterable, Mapping, Optional
import zlib

from core.log_safety import sanitize_log_text
from src.constants import DATA_DIR
from src.context.recorder import ContextRun, Recorder, SavedRecord
from src.context.types import ContextRequest, ItemRef, Purpose
from src.execution.caller import Caller, CallerKind

logger = logging.getLogger(__name__)

STORE_PATH = os.path.join(DATA_DIR, "context_records.db")

ENABLED_KEY = "context_record_enabled"
FULL_TEXT_KEY = "context_record_full_text"
DAYS_KEY = "context_record_days"
TRACE_DAYS_KEY = "context_record_trace_days"
MAX_MB_KEY = "context_record_max_mb"
# Setting -> (lowest, highest). The defaults are in src/settings.py.
RANGES = {DAYS_KEY: (1, 3650), TRACE_DAYS_KEY: (1, 3650), MAX_MB_KEY: (1, 102_400)}

_DAY_SECONDS = 86_400
_BUSY_TIMEOUT_SECONDS = 10
_LIST_LIMIT = 200
_DELETE_BATCH = 500

_SCHEMA = """
CREATE TABLE IF NOT EXISTS context_records (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    chat_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    sent_at REAL NOT NULL,
    size INTEGER NOT NULL,
    manifest BLOB NOT NULL,
    trace BLOB,
    result TEXT,
    full_text BLOB
);
CREATE INDEX IF NOT EXISTS context_records_chat ON context_records (owner, chat_id, sent_at);
CREATE INDEX IF NOT EXISTS context_records_age ON context_records (sent_at, size);
"""


def _setting(key: str) -> Any:
    from src.settings import DEFAULT_SETTINGS, get_setting

    value = get_setting(key, DEFAULT_SETTINGS[key])
    if key not in RANGES:
        return value is True or str(value).lower() == "true"
    low, high = RANGES[key]
    try:
        return max(low, min(int(value), high))
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_SETTINGS[key]


def _owner(name: Optional[str]) -> str:
    return str(name or "").strip().lower()


def _pack(data: Any) -> bytes:
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return zlib.compress(text.encode("utf-8", errors="surrogatepass"))


def _unpack(blob: Optional[bytes]) -> Any:
    return json.loads(zlib.decompress(blob).decode("utf-8", errors="surrogatepass")) if blob else None


class RecordStore:
    """Safe to call from any thread."""

    def __init__(self, path: str) -> None:
        self.path = path
        self._lock = threading.RLock()
        self._db: Optional[sqlite3.Connection] = None
        self._deleted_chats: set[str] = set()
        # (name, new name or None when deleted, when), oldest first, for runs
        # that began before the change.
        self._owner_changes: list[tuple[str, Optional[str], float]] = []

    def _open(self) -> sqlite3.Connection:
        if self._db is None:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            os.close(os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600))
            db = sqlite3.connect(self.path, timeout=_BUSY_TIMEOUT_SECONDS, check_same_thread=False)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA auto_vacuum=INCREMENTAL")
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            db.execute("PRAGMA secure_delete=ON")
            db.executescript(_SCHEMA)
            self._db = db
        return self._db

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    # ── Writing, from the recorder's thread ──

    def save(self, record: SavedRecord) -> None:
        manifest, trace = _pack(record.manifest), _pack(record.trace)
        text = _pack(json.dumps(record.text)) if record.text is not None else None
        size = len(manifest) + len(trace) + len(text or b"")
        with self._lock:
            if record.chat_id in self._deleted_chats:
                return
            owner = _owner(record.owner)
            for name, new_name, when in self._owner_changes:
                if owner == name and record.run_started_at < when:
                    if new_name is None:
                        return
                    owner = new_name
            with self._open() as db:
                db.execute(
                    "INSERT INTO context_records (id, owner, chat_id, run_id, sent_at, size,"
                    " manifest, trace, full_text) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (record.id, owner, record.chat_id, record.run_id, record.sent_at, size,
                     manifest, trace, text),
                )
            self.prune()

    def finish(self, record_id: str, result: Mapping[str, Any]) -> None:
        with self._lock, self._open() as db:
            db.execute("UPDATE context_records SET result = ? WHERE id = ?",
                       (json.dumps(result), record_id))

    def prune(self, now: Optional[float] = None) -> None:
        """Remove old records, then the oldest ones until the rest fit."""
        now = time.time() if now is None else now
        max_bytes = _setting(MAX_MB_KEY) * 1024 * 1024
        with self._lock:
            with self._open() as db:
                db.execute("DELETE FROM context_records WHERE sent_at < ?",
                           (now - _setting(DAYS_KEY) * _DAY_SECONDS,))
                db.execute(
                    "UPDATE context_records SET size = size - length(trace), trace = NULL"
                    " WHERE sent_at < ? AND trace IS NOT NULL",
                    (now - _setting(TRACE_DAYS_KEY) * _DAY_SECONDS,))
                total = db.execute("SELECT COALESCE(SUM(size), 0) FROM context_records").fetchone()[0]
                if total > max_bytes:
                    doomed = []
                    for row in db.execute("SELECT id, size FROM context_records ORDER BY sent_at"):
                        if total <= max_bytes:
                            break
                        doomed.append((row["id"],))
                        total -= row["size"]
                    db.executemany("DELETE FROM context_records WHERE id = ?", doomed)
            self._give_back_space()

    def _give_back_space(self) -> None:
        # Each fetched row frees one page.
        self._open().execute("PRAGMA incremental_vacuum").fetchall()

    # ── Following chats and accounts ──

    def forget_chats(self, chat_ids: Iterable[str]) -> None:
        ids = [str(chat_id) for chat_id in chat_ids if chat_id]
        with self._lock:
            self._deleted_chats.update(ids)
            if not self._exists():
                return
            with self._open() as db:
                for start in range(0, len(ids), _DELETE_BATCH):
                    batch = ids[start:start + _DELETE_BATCH]
                    marks = ",".join("?" * len(batch))
                    db.execute(f"DELETE FROM context_records WHERE chat_id IN ({marks})", batch)
            self._give_back_space()

    def forget_owner(self, owner: str) -> None:
        if not _owner(owner):
            return
        with self._lock:
            self._owner_changes.append((_owner(owner), None, time.time()))
            if not self._exists():
                return
            with self._open() as db:
                db.execute("DELETE FROM context_records WHERE owner = ?", (_owner(owner),))
            self._give_back_space()

    def rename_owner(self, old: str, new: str) -> None:
        old, new = _owner(old), _owner(new)
        if not old or not new:
            return
        with self._lock:
            self._owner_changes.append((old, new, time.time()))
            if self._exists():
                with self._open() as db:
                    db.execute("UPDATE context_records SET owner = ? WHERE owner = ?", (new, old))

    def _exists(self) -> bool:
        return self._db is not None or os.path.exists(self.path)

    # ── Reading ──

    def list(self, owner: Optional[str], chat_id: str, *, limit: int = _LIST_LIMIT,
             before: Optional[float] = None) -> list[dict[str, Any]]:
        """A short entry for each request of one chat, newest first."""
        with self._lock:
            if not self._exists():
                return []
            rows = self._open().execute(
                "SELECT * FROM context_records WHERE owner = ? AND chat_id = ? AND sent_at > ?"
                " AND sent_at < ? ORDER BY sent_at DESC LIMIT ?",
                (_owner(owner), chat_id, time.time() - _setting(DAYS_KEY) * _DAY_SECONDS,
                 before if before is not None else float("inf"), max(1, min(limit, _LIST_LIMIT))),
            ).fetchall()
        entries = []
        for row in rows:
            manifest = _unpack(row["manifest"])
            result = json.loads(row["result"]) if row["result"] else {}
            entries.append({
                "id": row["id"], "run_id": row["run_id"], "sent_at": row["sent_at"],
                "path": manifest.get("path", ""), "round": manifest["round"],
                "sequence": manifest["sequence"],
                "model": manifest["request"].get("target", {}).get("model", ""),
                "body_bytes": manifest["body_bytes"],
                "items": len(manifest.get("items", ())),
                "left_out": len(manifest.get("left_out", ())),
                "fit": result.get("fit", manifest["fit"]), "coverage": manifest["coverage"],
                "status": result.get("status"), "usage": result.get("usage"),
            })
        return entries

    def load(self, owner: Optional[str], record_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            if not self._exists():
                return None
            row = self._open().execute(
                "SELECT * FROM context_records WHERE id = ? AND owner = ? AND sent_at > ?",
                (record_id, _owner(owner), time.time() - _setting(DAYS_KEY) * _DAY_SECONDS),
            ).fetchone()
        if row is None:
            return None
        return {
            "manifest": _unpack(row["manifest"]),
            "trace": _unpack(row["trace"]),
            "result": json.loads(row["result"]) if row["result"] else None,
            "full_text": _unpack(row["full_text"]),
        }


store = RecordStore(STORE_PATH)
recorder = Recorder(
    store, redact=lambda text: sanitize_log_text(text, preserve_newlines=True))


# For a caller that wants a run opened for it. None means "do not record".
NEW_RUN: Any = object()


def start_run(
    *, owner: Optional[str], chat_id: Optional[str], purpose: Purpose,
    kind: CallerKind, step_id: str = "",
) -> Optional[ContextRun]:
    """Begin recording one chat turn or agent run, or None when that is off."""
    try:
        if not _setting(ENABLED_KEY):
            return None
        request = ContextRequest(
            purpose=purpose,
            caller=Caller(user=_owner(owner), kind=kind, chat_id=str(chat_id) if chat_id else None),
            step=ItemRef("message", step_id) if step_id else None,
        )
        return recorder.run(request, save_text=_setting(FULL_TEXT_KEY))
    except Exception as error:
        logger.warning("[context-record] could not start: %s", type(error).__name__)
        return None


def forget_chats(chat_ids: Iterable[str]) -> None:
    """Delete the records of deleted chats. A failure is logged, not raised."""
    try:
        store.forget_chats(chat_ids)
    except Exception as error:
        logger.error("[context-record] records of deleted chats remain: %s", type(error).__name__)

"""The one-time move of memories from ``memory.json`` into the main database.

The file stays where it is, as a backup. Nothing reads it afterwards. A memory
that is deleted is also taken out of it, so that no copy of its text remains.
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import time
from typing import Any, Iterable, Optional
import uuid

from sqlalchemy import inspect, text

from core.atomic_io import atomic_write_json, store_transaction
from src import constants
from src.information.access import Origin
from src.owner_identity import is_default_local_owner, owner_key

logger = logging.getLogger(__name__)

# Everything else in an entry is kept in the `extra` column.
FIELDS = frozenset({
    "id", "text", "timestamp", "source", "category", "uses", "owner", "session_id", "pinned",
})
_ORIGINS = {
    "user": Origin.PERSON, "cli": Origin.PERSON,
    "auto": Origin.MODEL, "ai_agent": Origin.MODEL,
    "import": Origin.IMPORT,
}


def origin_of(source: Any) -> str:
    return _ORIGINS.get(str(source or "").strip().lower(), Origin.UNKNOWN).value


def storable(value: Any) -> str:
    """Text every database accepts: half of a surrogate pair is replaced, and
    NUL, which PostgreSQL refuses, is left out."""
    return str(value).replace("\0", "").encode("utf-8", errors="replace").decode("utf-8")


def _path() -> str:
    return constants.MEMORY_FILE


def _integer(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _read(path: str) -> list:
    try:
        with open(path, encoding="utf-8") as f:
            entries = json.load(f)
    except (OSError, ValueError) as e:
        raise RuntimeError(
            f"{path} could not be read, so no memory was moved into the database: {e}. "
            "Repair the file or restore it from a backup and start again. To start "
            "without the memories in it, give the file another name first."
        ) from e
    if not isinstance(entries, list):
        raise RuntimeError(
            f"{path} does not hold a list, so no memory was moved into the database. "
            "Repair the file or give it another name, and start again."
        )
    return entries


def _has_text(entry: Any) -> bool:
    return isinstance(entry, dict) and isinstance(entry.get("text"), str) and bool(entry["text"].strip())


@store_transaction(_path)
def _entries_with_ids(path: str) -> list[dict]:
    """The usable entries, each with an ID of its own.

    IDs that are missing or used twice are replaced in the file as well, so that
    an interrupted move gives the same ones when it is repeated, and so that the
    entry can be found in the backup when the memory is deleted.
    """
    entries = _read(path)
    seen: set[str] = set()
    changed = 0
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if not isinstance(entry.get("id"), str) or not entry["id"].strip() or entry["id"] in seen:
            entry["id"] = str(uuid.uuid4())
            changed += 1
        seen.add(entry["id"])
    if changed:
        atomic_write_json(path, entries, indent=2)
        logger.info("Gave %d entries in memory.json an ID of their own", changed)
    return [entry for entry in entries if _has_text(entry)]


def _first_admin(auth) -> Optional[str]:
    """The ID of the account that data without an owner goes to."""
    users = auth.users
    name = next((n for n, record in users.items() if record.get("is_admin") is True), next(iter(users), None))
    account = auth.account_for_username(name) if name else None
    return account.id if account else None


def row_values(entry: dict, *, account_id: str, unclaimed_name: Optional[str],
               now: float, learned: bool = False) -> dict:
    """The columns of a memory for an entry in the old form."""
    source = storable(entry.get("source") or "unknown")
    session_id = entry.get("session_id")
    timestamp = _integer(entry.get("timestamp"), int(now))
    extra = {key: value for key, value in entry.items() if key not in FIELDS}
    return dict(
        id=entry["id"], account_id=account_id, unclaimed_name=unclaimed_name,
        text=storable(entry["text"]), category=storable(entry.get("category") or "fact"),
        source=source, origin=origin_of(source), revision=1,
        timestamp=timestamp, added_at=now,
        # An edit used to overwrite the date, so an old one doesn't say when
        # the memory was learned.
        learned_at=int(now) if learned else None,
        pinned=bool(entry.get("pinned")), uses=max(0, _integer(entry.get("uses"), 0)), keep=False,
        session_id=storable(session_id) if session_id else None, extra=extra or None,
    )


def _drop_old_table(conn) -> None:
    """Remove the ``memories`` table, which the app never filled or showed."""
    if not inspect(conn).has_table("memories"):
        return
    rows = conn.execute(text("SELECT COUNT(*) FROM memories")).scalar()
    if rows:
        logger.warning(
            "Removed the unused table 'memories' with %d rows written by scripts. "
            "They were never part of the app's memories. The database backup made "
            "before this migration still has them.", rows)
    conn.execute(text("DROP TABLE memories"))


def move_memories(conn) -> None:
    """Migration: copy every entry of ``memory.json``. Safe to repeat.

    Raises when the file or the accounts cannot be read. The start then stops,
    and an empty table is never taken for "no memories".
    """
    from core.auth import get_auth_manager
    from core.database import MemoryItem

    _drop_old_table(conn)
    # Fingerprints of what was last tidied; memory_tidy_marks has them now.
    with contextlib.suppress(OSError):
        os.remove(os.path.join(os.path.dirname(_path()), "memory_tidy_state.json"))
    path = _path()
    if not os.path.exists(path):
        return
    entries = _entries_with_ids(path)
    if not entries:
        return
    auth = get_auth_manager(constants.AUTH_FILE)
    accounts = {account.username: account.id for account in auth.accounts()}
    without_owner = _first_admin(auth) or ""

    present = set(conn.execute(MemoryItem.__table__.select().with_only_columns(MemoryItem.id)).scalars())
    now = time.time()
    rows, unclaimed = [], 0
    for number, entry in enumerate(entries):
        if entry["id"] in present:
            continue
        name = owner_key(entry.get("owner"))
        if is_default_local_owner(name):
            name = None
        account_id = accounts.get(name, "") if name else without_owner
        unclaimed_name = name if name and not account_id else None
        unclaimed += bool(unclaimed_name)
        rows.append(row_values(
            entry, account_id=account_id, unclaimed_name=unclaimed_name,
            # A microsecond apart, to keep the order of the file.
            now=now + number / 1_000_000,
        ))
    if rows:
        conn.execute(MemoryItem.__table__.insert(), rows)
    logger.info("Moved %d memories from memory.json into the database", len(rows))
    if unclaimed:
        logger.warning(
            "%d memories belong to names that no account has. They are hidden while sign-in "
            "is on. To give them to an account, see docs/memory-store.md", unclaimed)


def give_ownerless_to(username: str) -> int:
    """Assign the memories that never had an owner. For core/database.py, which
    is still being imported when it needs this; others use MemoryManager."""
    from core.auth import get_auth_manager
    from core.database import MemoryItem, SessionLocal

    account = get_auth_manager().account_for_username(username)
    if account is None or not account.active:
        return 0
    with SessionLocal.begin() as db:
        return db.query(MemoryItem).filter_by(account_id="", unclaimed_name=None).update(
            {"account_id": account.id}, synchronize_session=False)


@store_transaction(_path)
def forget_in_backup(ids: Iterable[str]) -> None:
    """Take deleted memories out of the old file. Raises when that fails."""
    path = _path()
    ids = {i for i in ids if i}
    if not ids or not os.path.exists(path):
        return
    entries = _read(path)
    kept = [e for e in entries if not (isinstance(e, dict) and e.get("id") in ids)]
    if len(kept) != len(entries):
        atomic_write_json(path, kept, indent=2)


@store_transaction(_path)
def forget_backup() -> None:
    """Delete the old file, when every memory is deleted."""
    if os.path.exists(_path()):
        os.remove(_path())

"""The rows of mail that Theseus keeps: one per message it has listed.

They paint a list at once, spare the mail server a second download of the
same headers, and stand in for it when it cannot be reached. They are never
the truth: a list that asks the mail server corrects them.

Rows belong to a :class:`Box`, the owner and id from the accounts table, so
the web app, the agent, a task and the command line all share them. Failing
to read or write them never fails a request; it only costs the shortcut.
"""
from __future__ import annotations

import functools
import json
import logging
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from typing import Iterable, Mapping, NamedTuple, Optional, Sequence

from src import email_threading as threads
from src.email_folder_sync import FolderState, decode_uid_set, encode_uid_set
from src.email_mime import is_signature_image
from src.mail.contract import FROM_SAVED, NO_SUBJECT, Attachment, ListRequest, Message, OpenedMessage, UnreadSummary
from src.mail.server import accounts, stand_in

logger = logging.getLogger(__name__)

DatabaseError = sqlite3.Error

# The one account that has no row, and so no id, in the accounts table.
_NO_ID = "legacy"
_BUSY_SECONDS = 30
_SQL_CHUNK = 400
_WINDOW_DAYS = 30  # the pending_30d and stale_30d filters

# Tables whose rows are named by a UID. A UID names a message only together
# with the folder's UIDVALIDITY (RFC 3501 §2.3.1.1).
_UID_TABLES = ("email_message_index", "email_body_preview_cache", "email_attachment_metadata_cache")
_ACCOUNT_TABLES = (*_UID_TABLES, "email_folder_state", threads.THREAD_REF_TABLE)

_FIELDS = (
    "account_key, folder, uid, message_id, subject, from_name, from_address, to_text, cc_text, date_iso, "
    "date_display, date_epoch, size, flags, has_attachments, attachment_names"
)
_SEARCHED = ("subject", "from_name", "from_address", "to_text", "cc_text", "attachment_names")
_UNREAD = "instr(COALESCE(flags, ''), '\\Seen') = 0"
_NOT_ANSWERED = "instr(COALESCE(flags, ''), '\\Answered') = 0"


class Box(NamedTuple):
    """Whose rows: an account's owner and id."""

    owner: str
    account: str

    @property
    def account_id(self) -> str:
        return "" if self.account == _NO_ID else self.account


def box_for(owner: str, account_id: Optional[str]) -> Box:
    """The box of an account ``owner`` may use, or of their default. Refuses
    like :func:`accounts.config_for`."""
    find = stand_in.account_row if stand_in.answers(owner) else accounts.row_for
    return box_for_row(find(owner, account_id))


def box_for_row(row: Optional[Mapping]) -> Box:
    return Box(str(row.get("owner") or ""), str(row["id"])) if row else Box("", _NO_ID)


# ── The database ──

_prepared: set[str] = set()


def prepare(db: sqlite3.Connection) -> None:
    """Create the tables, and delete rows saved without an account's id.
    Those were a second, older copy of the default account's mail."""
    db.execute("""
        CREATE TABLE IF NOT EXISTS email_message_index (
            owner TEXT NOT NULL DEFAULT '',
            account_key TEXT NOT NULL DEFAULT '',
            folder TEXT NOT NULL,
            uid TEXT NOT NULL,
            message_id TEXT,
            subject TEXT,
            from_name TEXT,
            from_address TEXT,
            to_text TEXT,
            cc_text TEXT,
            date_iso TEXT,
            date_display TEXT,
            date_epoch REAL DEFAULT 0,
            size INTEGER DEFAULT 0,
            flags TEXT DEFAULT '',
            has_attachments INTEGER DEFAULT 0,
            attachment_names TEXT DEFAULT '',
            updated_at TEXT NOT NULL,
            PRIMARY KEY (owner, account_key, folder, uid)
        )
    """)
    # What the folder looked like when it was last synchronized; see
    # src/email_folder_sync.py. NULL means that it has not been yet.
    db.execute("""
        CREATE TABLE IF NOT EXISTS email_folder_state (
            owner TEXT NOT NULL DEFAULT '',
            account_key TEXT NOT NULL DEFAULT '',
            folder TEXT NOT NULL,
            uidvalidity TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (owner, account_key, folder)
        )
    """)
    # Messages that were opened, without their attachments' content.
    db.execute("""
        CREATE TABLE IF NOT EXISTS email_body_preview_cache (
            owner TEXT NOT NULL DEFAULT '',
            account_key TEXT NOT NULL DEFAULT '',
            folder TEXT NOT NULL,
            uid TEXT NOT NULL,
            message_id TEXT,
            payload_json TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (owner, account_key, folder, uid)
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS ix_email_body_preview_message_id "
               "ON email_body_preview_cache(owner, account_key, message_id)")
    db.execute("""
        CREATE TABLE IF NOT EXISTS email_attachment_metadata_cache (
            owner TEXT NOT NULL DEFAULT '',
            account_key TEXT NOT NULL DEFAULT '',
            folder TEXT NOT NULL,
            uid TEXT NOT NULL,
            message_id TEXT,
            attachments_json TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (owner, account_key, folder, uid)
        )
    """)
    for table, columns in (
        ("email_message_index", {"attachment_names": "TEXT DEFAULT ''"}),
        ("email_folder_state", {"uidnext": "INTEGER", "highestmodseq": "INTEGER", "exists_count": "INTEGER",
                                "uid_set": "TEXT"}),
    ):
        present = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        for column, kind in columns.items():
            if column not in present:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
    db.execute("CREATE INDEX IF NOT EXISTS ix_email_message_index_folder_date "
               "ON email_message_index(owner, account_key, folder, date_epoch DESC)")
    db.execute("CREATE INDEX IF NOT EXISTS ix_email_message_index_message_id "
               "ON email_message_index(owner, account_key, message_id)")
    threads.ensure_thread_ref_table(db)
    for table in _existing(db, _ACCOUNT_TABLES):
        db.execute(f"DELETE FROM {table} WHERE account_key IN ('', 'default') OR account_key LIKE 'default:%'")


def _existing(db, tables: Sequence[str]) -> list[str]:
    present = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    return [table for table in tables if table in present]


@contextmanager
def _database():
    from src import constants

    path = str(constants.SCHEDULED_EMAILS_DB)
    db = sqlite3.connect(path, timeout=_BUSY_SECONDS)
    try:
        if path not in _prepared:
            with db:
                prepare(db)
            _prepared.add(path)
        with db:
            yield db
    finally:
        db.close()


def _shortcut(otherwise):
    """Answer ``otherwise()`` when the rows cannot be read or written."""
    def wrap(work):
        @functools.wraps(work)
        def run(*args, **kwargs):
            try:
                return work(*args, **kwargs)
            except sqlite3.Error as exc:
                logger.warning("Saved mail rows: %s skipped (%s)", work.__name__, exc)
                return otherwise()
        return run
    return wrap


def _now() -> str:
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat() + "Z"


def _chunks(items: Sequence) -> Iterable[Sequence]:
    return (items[start:start + _SQL_CHUNK] for start in range(0, len(items), _SQL_CHUNK))


def _marks(items: Sequence) -> str:
    return ",".join("?" * len(items))


# ── Reading rows ──


def _message(row) -> Message:
    (account, folder, uid, message_id, subject, from_name, from_address, to, cc, date_iso, date_display,
     date_epoch, size, flags, has_attachments, names) = row
    return Message(
        uid=str(uid), folder=folder, account_id=Box("", account).account_id,
        message_id=(message_id or "").strip(), subject=subject or NO_SUBJECT,
        from_name=from_name or from_address or "", from_address=from_address or "", to=to or "", cc=cc or "",
        date=date_iso or "", date_display=date_display or "", date_epoch=float(date_epoch or 0),
        size=int(size or 0), flags=flags or "", has_attachments=bool(has_attachments),
        attachment_names=tuple(name.strip() for name in (names or "").split("\n") if name.strip()),
    )


@_shortcut(dict)
def by_uid(box: Box, folder: str, uids: Sequence[str]) -> dict[str, Message]:
    """The saved rows of ``uids``. Rows from before conversations existed are
    left out, so that their headers are read again and linked."""
    found = {}
    with _database() as db:
        for part in _chunks(list(uids)):
            rows = db.execute(
                f"SELECT {_FIELDS} FROM email_message_index "
                f"WHERE owner=? AND account_key=? AND folder=? AND uid IN ({_marks(part)})",
                [*box, folder, *part]).fetchall()
            messages = [_message(row) for row in rows]
            linked = threads.linked_message_ids(db, *box, [m.message_id for m in messages if m.message_id])
            found.update((m.uid, m) for m in messages if not m.message_id or m.message_id in linked)
    return found


def _list_clauses(box: Box, request: ListRequest) -> Optional[tuple[str, list]]:
    """The WHERE of a list, or None for one that saved rows cannot answer."""
    if request.received_from or request.received_to:
        return None  # The arrival date is not saved.
    clauses, values = ["owner=?", "account_key=?", "folder=?"], [*box, request.folder]
    edge = (datetime.now(timezone.utc) - timedelta(days=_WINDOW_DAYS)).timestamp()
    filters = {
        "all": [], "unread": [_UNREAD], "favorites": ["instr(COALESCE(flags, ''), '\\Flagged') > 0"],
        "undone": [_NOT_ANSWERED], "unanswered": [_UNREAD, _NOT_ANSWERED],
        "pending_30d": [_NOT_ANSWERED, f"date_epoch >= {edge}"],
        "stale_30d": [_NOT_ANSWERED, f"date_epoch < {edge}"],
    }
    if request.filter not in filters:
        return None  # Reminders are marked in a header that is not saved.
    clauses += filters[request.filter]
    if request.sender:
        clauses.append("(from_address LIKE ? ESCAPE '\\' OR from_name LIKE ? ESCAPE '\\')")
        values += [_like(request.sender)] * 2
    if request.with_attachments:
        clauses.append("has_attachments=1")
    _add_sent_bounds(clauses, values, request)
    if request.only is not None:
        ids = [ref.message_id for ref in request.only if ref.message_id]
        uids = [ref.uid for ref in request.only if ref.uid and not ref.message_id]
        clauses.append(f"(message_id IN ({_marks(ids)}) OR uid IN ({_marks(uids)}))")
        values += ids + uids
    return " AND ".join(clauses), values


def _add_sent_bounds(clauses: list, values: list, request) -> None:
    for bound, clause in ((request.sent_from, "date_epoch >= ?"), (request.sent_before, "date_epoch < ?")):
        if bound is not None:
            clauses.append(clause)
            values.append(bound.timestamp())


@_shortcut(lambda: ([], 0))
def page(box: Box, request: ListRequest) -> tuple[list[Message], int]:
    """A page of saved rows, newest first, and how many there are in all."""
    where = _list_clauses(box, request)
    if where is None:
        return [], 0
    clauses, values = where
    with _database() as db:
        total = db.execute(f"SELECT COUNT(*) FROM email_message_index WHERE {clauses}", values).fetchone()[0]
        rows = db.execute(
            f"SELECT {_FIELDS} FROM email_message_index WHERE {clauses} ORDER BY date_epoch DESC LIMIT ? OFFSET ?",
            [*values, request.limit, request.offset]).fetchall() if total else []
        return _with_threads(db, box, [_message(row) for row in rows]), total


def _like(term: str) -> str:
    return "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


@_shortcut(lambda: ([], 0))
def search(box: Box, terms: Sequence[str], folders: Sequence[str], request) -> tuple[list[Message], int]:
    """Saved rows that match every term, from ``folders`` or from all."""
    if not terms:
        return [], 0
    clauses, values = ["owner=?", "account_key=?"], [*box]
    if folders:
        clauses.append(f"folder IN ({_marks(folders)})")
        values += folders
    for term in terms:
        clauses.append("(" + " OR ".join(f"{field} LIKE ? ESCAPE '\\'" for field in _SEARCHED) + ")")
        values += [_like(term)] * len(_SEARCHED)
    _add_sent_bounds(clauses, values, request)
    where = " AND ".join(clauses)
    with _database() as db:
        total = db.execute(f"SELECT COUNT(*) FROM email_message_index WHERE {where}", values).fetchone()[0]
        rows = db.execute(
            f"SELECT {_FIELDS} FROM email_message_index WHERE {where} ORDER BY date_epoch DESC LIMIT ?",
            [*values, request.limit]).fetchall() if total else []
        return _with_threads(db, box, [_message(row) for row in rows]), total


@_shortcut(str)
def checked_at(box: Box, folders: Sequence[str]) -> str:
    """When the mail server last confirmed these folders, the longest ago of
    them, or "" when nothing is saved."""
    times = []
    with _database() as db:
        for folder in folders:
            row = db.execute(
                "SELECT updated_at FROM email_folder_state "
                "WHERE owner=? AND account_key=? AND folder=? AND uid_set IS NOT NULL", [*box, folder]).fetchone()
            row = row or db.execute(
                "SELECT MAX(updated_at) FROM email_message_index WHERE owner=? AND account_key=? AND folder=?",
                [*box, folder]).fetchone()
            if row and row[0]:
                times.append(row[0])
    return min(times, default="")


@_shortcut(list)
def uids(box: Box, folder: str) -> list[int]:
    with _database() as db:
        rows = db.execute("SELECT uid FROM email_message_index WHERE owner=? AND account_key=? AND folder=?",
                          [*box, folder]).fetchall()
    return [int(uid) for (uid,) in rows if str(uid or "").isdigit()]


@_shortcut(lambda: None)
def newest_first(box: Box, folder: str, wanted: Sequence[str]) -> Optional[list[str]]:
    """``wanted`` by message date, or None until every one of them is saved.
    The caller then keeps the order in which they arrived."""
    with _database() as db:
        rows = db.execute("SELECT uid, date_epoch FROM email_message_index WHERE owner=? AND account_key=? AND folder=?",
                          [*box, folder]).fetchall()
    dates = {str(uid): float(epoch or 0) for uid, epoch in rows}
    if any(uid not in dates for uid in wanted):
        return None
    return sorted(wanted, key=lambda uid: (dates[uid], int(uid) if uid.isdigit() else 0), reverse=True)


@_shortcut(dict)
def uids_of(box: Box, folder: str, message_ids: Sequence[str]) -> dict[str, list[str]]:
    """``{Message-ID: UIDs}`` of the messages saved for this folder."""
    found: dict[str, list[str]] = {}
    with _database() as db:
        for part in _chunks(list(message_ids)):
            for message_id, uid in db.execute(
                    f"SELECT message_id, uid FROM email_message_index "
                    f"WHERE owner=? AND account_key=? AND folder=? AND message_id IN ({_marks(part)})",
                    [*box, folder, *part]):
                found.setdefault(message_id, []).append(str(uid))
    return found


@_shortcut(lambda: None)
def unread(box: Box, folder: str) -> Optional[UnreadSummary]:
    """None when nothing of the folder is saved yet."""
    with _database() as db:
        total, count, newest = db.execute(
            f"SELECT COUNT(*), SUM({_UNREAD}), MAX(CASE WHEN {_UNREAD} THEN CAST(uid AS INTEGER) ELSE 0 END) "
            "FROM email_message_index WHERE owner=? AND account_key=? AND folder=?", [*box, folder]).fetchone()
    if not total:
        return None
    return UnreadSummary(int(count or 0), int(newest or 0), total, checked_at(box, [folder]))


@_shortcut(lambda: False)
def answered(boxes: Sequence[Box], message_id: str, folder: str, uid: str) -> bool:
    """Whether a saved row says that the message was answered."""
    where, values = ("message_id=?", [message_id]) if message_id else ("folder=? AND uid=?", [folder, uid])
    with _database() as db:
        return any(
            db.execute(f"SELECT 1 FROM email_message_index WHERE owner=? AND account_key=? AND {where} "
                       "AND instr(COALESCE(flags, ''), '\\Answered') > 0", [*box, *values]).fetchone()
            for box in boxes)


# ── Conversations ──


def _with_threads(db, box: Box, messages: list[Message]) -> list[Message]:
    found = threads.thread_info(db, *box, [m.message_id for m in messages if m.message_id])
    out = []
    for message in messages:
        thread_id, size = found.get(message.message_id, (None, 1))
        out.append(replace(message, thread_id=thread_id, thread_size=size))
    return out


def with_threads(box: Box, messages: list[Message]) -> list[Message]:
    """The messages with their conversation's id and size."""
    try:
        with _database() as db:
            return _with_threads(db, box, messages)
    except sqlite3.Error as exc:
        logger.warning("Saved mail rows: conversations skipped (%s)", exc)
        return messages


@_shortcut(lambda: ("", []))
def conversation(box: Box, thread_id: str, message_id: str, limit: int) -> tuple[str, list[Message]]:
    """A conversation's id and its saved messages in every folder, the oldest
    first. Named by its id or by one of its messages."""
    with _database() as db:
        thread_id = thread_id or threads.thread_id_for(db, *box, message_id) or ""
        rows = threads.thread_member_rows(db, *box, thread_id, limit) if thread_id else []
    messages = []
    for *fields, has_attachments, folder, in_reply_to in rows:
        message = _message((box.account, folder, *fields, has_attachments, ""))
        messages.append(replace(message, in_reply_to=in_reply_to or "", thread_id=thread_id, thread_size=len(rows)))
    return thread_id, messages


def _thread_settings() -> tuple[int, float]:
    from src.settings import get_setting

    try:
        return (max(1, int(get_setting(threads.MAX_REFERENCES_SETTING, threads.DEFAULT_MAX_REFERENCES))),
                max(0.0, float(get_setting(threads.SUBJECT_WINDOW_DAYS_SETTING,
                                           threads.DEFAULT_SUBJECT_WINDOW_DAYS))))
    except Exception:
        return threads.DEFAULT_MAX_REFERENCES, float(threads.DEFAULT_SUBJECT_WINDOW_DAYS)


# ── Writing rows ──


@_shortcut(lambda: None)
def save(box: Box, messages: Sequence[Message]) -> None:
    """Save rows read from the mail server and link their conversations."""
    now = _now()
    rows = [(*box, m.folder, m.uid, m.message_id, m.subject, m.from_name, m.from_address, m.to, m.cc, m.date,
             m.date_display, m.date_epoch, m.size, m.flags, int(m.has_attachments), now) for m in messages if m.uid]
    if not rows:
        return
    columns = ("message_id", "subject", "from_name", "from_address", "to_text", "cc_text", "date_iso",
               "date_display", "date_epoch", "size", "flags", "has_attachments", "updated_at")
    with _database() as db:
        db.executemany(
            f"INSERT INTO email_message_index (owner, account_key, folder, uid, {', '.join(columns)}) "
            f"VALUES ({_marks(rows[0])}) ON CONFLICT(owner, account_key, folder, uid) DO UPDATE SET "
            + ", ".join(f"{column}=excluded.{column}" for column in columns), rows)
        db.commit()  # Kept even when linking fails.
        max_refs, window = _thread_settings()
        threads.link_messages(db, *box, [_threading_fields(m) for m in messages],
                              max_refs=max_refs, subject_window_days=window)


def _threading_fields(message: Message) -> dict:
    return {"message_id": message.message_id, "subject": message.subject, "in_reply_to": message.in_reply_to,
            "references": message.references, "date_epoch": message.date_epoch}


@_shortcut(lambda: None)
def set_flag(box: Box, folder: str, changed: Iterable, flag: str, add: bool) -> None:
    with _database() as db:
        for uid in changed:
            key = [*box, folder, str(uid)]
            row = db.execute("SELECT flags FROM email_message_index "
                             "WHERE owner=? AND account_key=? AND folder=? AND uid=?", key).fetchone()
            if row:
                flags = set((row[0] or "").split())
                (flags.add if add else flags.discard)(flag)
                db.execute("UPDATE email_message_index SET flags=?, updated_at=? "
                           "WHERE owner=? AND account_key=? AND folder=? AND uid=?",
                           [" ".join(sorted(flags)), _now(), *key])


@_shortcut(lambda: None)
def remove(box: Box, folder: str, gone: Iterable) -> None:
    with _database() as db:
        db.executemany("DELETE FROM email_message_index WHERE owner=? AND account_key=? AND folder=? AND uid=?",
                       [(*box, folder, str(uid)) for uid in gone])


@_shortcut(lambda: None)
def correct(box: Box, folder: str, flags: dict, gone: Iterable) -> None:
    """Apply what a synchronization found: ``{uid: FLAGS text}`` for the rows
    that are saved, and the messages that no longer exist."""
    if not flags and not gone:
        return
    now = _now()
    with _database() as db:
        db.executemany(
            "UPDATE email_message_index SET flags=?, updated_at=? "
            "WHERE owner=? AND account_key=? AND folder=? AND uid=? AND COALESCE(flags, '')<>?",
            [(text, now, *box, folder, str(uid), text) for uid, text in flags.items()])
        db.executemany("DELETE FROM email_message_index WHERE owner=? AND account_key=? AND folder=? AND uid=?",
                       [(*box, folder, str(uid)) for uid in gone])


# ── Opened messages ──

# In every saved message. One of another version, or from before there were
# versions, is fetched again.
_OPENED_VERSION = 3


@_shortcut(lambda: None)
def opened_message(box: Box, folder: str, uid: str) -> Optional[OpenedMessage]:
    """A message as it was when it was last opened."""
    with _database() as db:
        row = db.execute("SELECT payload_json, updated_at FROM email_body_preview_cache "
                         "WHERE owner=? AND account_key=? AND folder=? AND uid=?", [*box, folder, uid]).fetchone()
        try:
            saved = json.loads(row[0]) if row else {}
            if saved.pop("version", None) != _OPENED_VERSION:
                return None
            message = Message(**{**saved.pop("message"), "attachment_names": ()})
            return OpenedMessage(message, **saved, attachments=_attachments(db, box, folder, uid),
                                 source=FROM_SAVED, updated_at=row[1])
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            logger.warning("A saved message could not be read: %s", exc)
            return None


@_shortcut(lambda: None)
def attachments(box: Box, folder: str, uid: str) -> Optional[tuple[Attachment, ...]]:
    """The message's attachments, or None when they were never listed."""
    with _database() as db:
        return _attachments(db, box, folder, uid)


def _attachments(db, box: Box, folder: str, uid: str) -> Optional[tuple[Attachment, ...]]:
    row = db.execute("SELECT attachments_json FROM email_attachment_metadata_cache "
                     "WHERE owner=? AND account_key=? AND folder=? AND uid=?", [*box, folder, uid]).fetchone()
    try:
        return tuple(Attachment(**fields) for fields in json.loads(row[0])) if row else None
    except (TypeError, ValueError):
        return None


@_shortcut(lambda: None)
def save_opened(box: Box, opened: OpenedMessage) -> None:
    message = opened.message
    payload = json.dumps({
        "version": _OPENED_VERSION, "message": asdict(message), "body": opened.body, "body_html": opened.body_html,
        "body_truncated": opened.body_truncated}, ensure_ascii=False)
    with _database() as db:
        db.execute("INSERT OR REPLACE INTO email_body_preview_cache "
                   "(owner, account_key, folder, uid, message_id, payload_json, updated_at) VALUES (?,?,?,?,?,?,?)",
                   [*box, message.folder, message.uid, message.message_id, payload, opened.updated_at])


@_shortcut(lambda: None)
def save_attachments(box: Box, message: Message, found: Sequence[Attachment]) -> None:
    """Save what opening the message showed, for the icon in its row and for
    search by file name too. A list can only guess from the message's
    outermost content type."""
    names = [item.filename for item in found if not is_signature_image(item.filename, item.size)]
    where, now = [*box, message.folder, message.uid], _now()
    with _database() as db:
        db.execute("INSERT OR REPLACE INTO email_attachment_metadata_cache "
                   "(owner, account_key, folder, uid, message_id, attachments_json, updated_at) VALUES (?,?,?,?,?,?,?)",
                   [*where, message.message_id, json.dumps([item.to_dict() for item in found], ensure_ascii=False), now])
        db.execute(
            "UPDATE email_message_index SET has_attachments=?, attachment_names=?, updated_at=? "
            "WHERE owner=? AND account_key=? AND folder=? AND uid=?",
            [int(bool(names)), "\n".join(names), now, *where])


# ── What a folder looked like ──


def renumbered(box: Box, folder: str, uidvalidity: Optional[str]) -> bool:
    """Note the folder's UIDVALIDITY. True when it was another one before:
    the saved UIDs then name other messages, and their rows are deleted."""
    value = str(uidvalidity or "").strip()
    if not value or not folder:
        return False
    with _database() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT uidvalidity FROM email_folder_state WHERE owner=? AND account_key=? AND folder=?",
                         [*box, folder]).fetchone()
        if row and row[0] == value:
            return False
        if row:
            for table in _existing(db, _UID_TABLES):
                db.execute(f"DELETE FROM {table} WHERE owner=? AND account_key=? AND folder=?", [*box, folder])
        db.execute(
            "INSERT INTO email_folder_state (owner, account_key, folder, uidvalidity, updated_at) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT(owner, account_key, folder) DO UPDATE SET "
            "uidvalidity=excluded.uidvalidity, updated_at=excluded.updated_at, "
            "uidnext=NULL, highestmodseq=NULL, exists_count=NULL, uid_set=NULL", [*box, folder, value, _now()])
        return bool(row)


def folder_state(box: Box, folder: str) -> Optional[FolderState]:
    """The folder as it was last synchronized, or None."""
    with _database() as db:
        row = db.execute("SELECT uidvalidity, uidnext, highestmodseq, exists_count, uid_set FROM email_folder_state "
                         "WHERE owner=? AND account_key=? AND folder=?", [*box, folder]).fetchone()
    if not row:
        return None
    uidvalidity = str(row[0] or "")
    uidnext, highestmodseq, exists = (value if isinstance(value, int) else None for value in row[1:4])
    return FolderState(uidvalidity=int(uidvalidity) if uidvalidity.isdigit() else None, uidnext=uidnext,
                       highestmodseq=highestmodseq, exists=exists, uids=decode_uid_set(row[4]))


def save_folder_state(box: Box, folder: str, state: FolderState) -> bool:
    """False when it was not saved: the folder has another UIDVALIDITY by
    now, or a faster request already saved a newer state."""
    if state.uidvalidity is None or state.uids is None:
        return False
    with _database() as db:
        return db.execute(
            "UPDATE email_folder_state SET uidnext=?, highestmodseq=?, exists_count=?, uid_set=?, updated_at=? "
            "WHERE owner=? AND account_key=? AND folder=? AND uidvalidity=? "
            "AND (highestmodseq IS NULL OR ? IS NULL OR highestmodseq <= ?)",
            [state.uidnext, state.highestmodseq, state.exists, encode_uid_set(state.uids), _now(), *box, folder,
             str(state.uidvalidity), state.highestmodseq, state.highestmodseq]).rowcount > 0


# ── Search words ──

_MAX_PHRASE, _MIN_TERM, _MAX_TERMS = 120, 2, 6


def search_terms(query: str) -> list[str]:
    """``honda insurance`` is two words that must both match, and ``"Yoko
    Honda" insurance`` is a phrase and a word. Capped, so that a pasted
    paragraph does not become a huge search."""
    phrase = re.compile(r'"([^"]{1,%d})"' % _MAX_PHRASE)
    parts = [found.strip() for found in phrase.findall(query)]
    parts += re.findall(r"[^\s,;]+", phrase.sub(" ", query))
    terms = {}
    for part in parts:
        part = part.strip().strip('"').strip()
        if len(part) >= _MIN_TERM:
            terms.setdefault(part.lower(), part)
    return list(terms.values())[:_MAX_TERMS]

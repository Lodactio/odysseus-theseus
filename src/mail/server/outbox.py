"""The outbox: every message is written here before it is handed to a mail
server, so that stopping Theseus at any moment neither loses one nor sends it
twice.

It is the ``scheduled_emails`` table. A row moves from ``pending`` through
``sending`` to ``sent``, ``failed`` (certainly not delivered) or ``unknown``
(may have been); see ``src/mail/contract.py`` for all states. Whoever delivers
a row claims it first, and ``claimed_at`` names that claim.
"""
from __future__ import annotations

import html
import json
import logging
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Optional, Sequence

from src.email_limits import SMTP_TIMEOUT_SECONDS
from src.mail import contract
from src.mail.contract import MessageRef, OutboxItem, OutgoingMessage, SendResult
from src.mail_attachment_paths import compose_upload_name

logger = logging.getLogger(__name__)

DatabaseError = sqlite3.Error

_BUSY_SECONDS = 30
# A claim older than this belongs to a process that ended. The mail server
# times out much sooner.
_INTERRUPTED_SECONDS = 10 * SMTP_TIMEOUT_SECONDS
# When a message goes out that waits for approval: not before that.
_NEVER = "9999-12-31T00:00:00"

_ADDED_COLUMNS = {
    "account_id": "TEXT",
    "odysseus_kind": "TEXT",
    "owner": "TEXT DEFAULT ''",
    "claimed_at": "TEXT",
    # Chosen by the sender. The same key never sends a second message.
    "send_key": "TEXT",
    # JSON: what the older columns have no place for. NULL in rows from before.
    "details": "TEXT",
    # JSON: the answer that using the send key again gets.
    "result": "TEXT",
    # 0 from delivery until the Sent copy and the rest are dealt with.
    "filed": "INTEGER",
}
_FIELDS = ("id, owner, account_id, status, error, claimed_at, to_addr, cc, bcc, subject, body, in_reply_to, "
           "references_hdr, attachments, odysseus_kind, send_at, details, result")
# In ``OutgoingMessage`` and in ``details`` under the same name.
_DETAILS = ("body_html", "ref", "answers_folder", "draft_uid", "draft_folder", "save_copy")
_FORGET_CONTENT = "body='', attachments='[]', details='{}'"


@dataclass(frozen=True)
class Entry:
    id: str
    owner: str
    account_id: Optional[str]
    status: str
    send_at: str
    message: OutgoingMessage
    error: str = ""
    claimed_at: Optional[str] = None
    written_by: str = ""  # a CallerKind value
    # Fixed before the first delivery, so that a copy filed later is the same.
    message_id: str = ""
    date: str = ""
    result: Mapping[str, Any] = field(default_factory=dict)

    def answer(self) -> SendResult:
        found = SendResult(self.id, self.status, self.error, account_id=self.account_id, message_id=self.message_id,
                           send_at=self.send_at)
        known = {name: tuple(value) if isinstance(value, list) else value for name, value in self.result.items()}
        return replace(found, **{**known, "status": self.status, "error": self.error})


# ── The table ──

_prepared: set[str] = set()


def prepare(db: sqlite3.Connection) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS scheduled_emails (
            id TEXT PRIMARY KEY,
            to_addr TEXT NOT NULL,
            cc TEXT,
            bcc TEXT,
            subject TEXT,
            body TEXT NOT NULL,
            in_reply_to TEXT,
            references_hdr TEXT,
            attachments TEXT,
            send_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            error TEXT,
            owner TEXT DEFAULT ''
        )
    """)
    present = {row[1] for row in db.execute("PRAGMA table_info(scheduled_emails)")}
    for column, kind in _ADDED_COLUMNS.items():
        if column not in present:
            db.execute(f"ALTER TABLE scheduled_emails ADD COLUMN {column} {kind}")
    db.execute("CREATE INDEX IF NOT EXISTS ix_scheduled_emails_owner_status ON scheduled_emails(owner, status)")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS ix_scheduled_emails_send_key ON scheduled_emails(owner, send_key) "
               "WHERE send_key IS NOT NULL")
    _give_old_rows_an_owner(db)


def _give_old_rows_an_owner(db: sqlite3.Connection) -> None:
    """Rows from before there was an ``owner`` belong to the account's."""
    unowned = "(owner IS NULL OR owner = '') AND account_id IS NOT NULL AND account_id != ''"
    for (account_id,) in db.execute(f"SELECT DISTINCT account_id FROM scheduled_emails WHERE {unowned}").fetchall():
        owner = account_owner(account_id)
        if owner:
            db.execute(f"UPDATE scheduled_emails SET owner=? WHERE account_id=? AND {unowned}", (owner, account_id))


def account_owner(account_id: Optional[str]) -> str:
    from core.database import EmailAccount, SessionLocal

    if not account_id:
        return ""
    try:
        with SessionLocal() as db:
            return db.query(EmailAccount.owner).filter(EmailAccount.id == account_id).scalar() or ""
    except Exception as exc:
        logger.warning("The owner of a mail account could not be looked up: %s", exc)
        return ""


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


def _now() -> str:
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat()


def _entry(row: Sequence) -> Entry:
    (entry_id, owner, account_id, status, error, claimed_at, to, cc, bcc, subject, body, in_reply_to, references,
     attachments, kind, send_at, details, result) = row
    if details is None:
        kind = kind or "scheduled"
    details = json.loads(details) if details is not None else _old_details(body or "", in_reply_to)
    answers = details.get("answers")
    message = OutgoingMessage(
        to=to or "", cc=cc or "", bcc=bcc or "", subject=subject or "", body=body or "",
        in_reply_to=in_reply_to or "", references=references or "",
        attachments=tuple(json.loads(attachments or "[]")), kind=kind or "",
        headers=tuple((name, value) for name, value in details.get("headers", ())),
        answers=MessageRef(answers[0] or "", answers[1] or "") if answers else None,
        **{name: details[name] for name in _DETAILS if name in details})
    return Entry(
        entry_id, owner or "", account_id or None, status, send_at, message, error or "", claimed_at,
        details.get("written_by", ""), details.get("message_id", ""), details.get("date", ""),
        json.loads(result or "{}"))


def _old_details(body: str, in_reply_to: Optional[str]) -> dict:
    """What a row from before ``details`` existed would have had there."""
    text = html.escape(body).replace("\n", "<br>\n")
    return {"body_html": f"<html><body>{text}</body></html>", "answers": ["", in_reply_to] if in_reply_to else None}


# ── Writing messages ──


def add(owner: str, account_id: Optional[str], message: OutgoingMessage, status: str, *, send_at: str = "",
        send_key: str = "", written_by: str = "") -> tuple[Entry, bool]:
    """Write a message, and say whether it is new. With a send key that
    ``owner`` has used before, the first message with it is the answer."""
    now = _now()
    details = {name: getattr(message, name) for name in _DETAILS}
    details.update(headers=message.headers, written_by=written_by,
                   answers=message.answers and [message.answers.uid, message.answers.message_id])
    values = {
        "id": uuid.uuid4().hex[:16], "owner": owner, "account_id": account_id, "status": status,
        "to_addr": message.to, "cc": message.cc or None, "bcc": message.bcc or None, "subject": message.subject,
        "body": message.body, "in_reply_to": message.in_reply_to or None,
        "references_hdr": message.references or None, "attachments": json.dumps(message.attachments),
        "odysseus_kind": message.kind or None, "created_at": now, "send_key": send_key or None,
        "send_at": _NEVER if status == contract.HELD else send_at or now,
        "claimed_at": now if status == contract.SENDING else None, "details": json.dumps(details),
    }
    with _database() as db:
        added = db.execute(
            f"INSERT INTO scheduled_emails ({', '.join(values)}) VALUES ({', '.join('?' * len(values))}) "
            "ON CONFLICT (owner, send_key) WHERE send_key IS NOT NULL DO NOTHING", list(values.values())).rowcount
        found = _one(db, "id=?", values["id"]) if added else _one(db, "owner=? AND send_key=?", owner, send_key)
    return found, bool(added)


def _one(db: sqlite3.Connection, where: str, *values) -> Optional[Entry]:
    row = db.execute(f"SELECT {_FIELDS} FROM scheduled_emails WHERE {where}", values).fetchone()
    return _entry(row) if row else None


def get(entry_id: str) -> Optional[Entry]:
    with _database() as db:
        return _one(db, "id=?", entry_id)


def by_key(owner: str, send_key: str) -> Optional[Entry]:
    with _database() as db:
        return _one(db, "owner=? AND send_key=?", owner, send_key)


# ── Delivering them ──


def due() -> list[Entry]:
    """Messages whose time has come, the longest waiting first."""
    return _select("status='pending' AND send_at <= ? ORDER BY send_at", _now())


def unfiled() -> list[Entry]:
    """Messages that were delivered by a process that ended before it had
    kept a copy."""
    return _select("status='sent' AND filed=0 AND claimed_at < ?", _interrupted_before())


def _select(where: str, *values) -> list[Entry]:
    with _database() as db:
        return [_entry(row) for row in
                db.execute(f"SELECT {_FIELDS} FROM scheduled_emails WHERE {where}", values).fetchall()]


def _interrupted_before() -> str:
    return (datetime.fromisoformat(_now()) - timedelta(seconds=_INTERRUPTED_SECONDS)).isoformat()


def mark_interrupted() -> list[str]:
    """Mark rows whose sender ended during delivery as ``unknown``: the mail
    server may have accepted the message. Rows claimed a moment ago may be in
    another process's hands. Those from before ``claimed_at`` have no time."""
    stale = "status='sending' AND (claimed_at IS NULL OR claimed_at < ?)"
    with _database() as db:
        db.execute("BEGIN IMMEDIATE")
        cutoff = _interrupted_before()
        marked = [entry_id for (entry_id,) in
                  db.execute(f"SELECT id FROM scheduled_emails WHERE {stale}", (cutoff,)).fetchall()]
        db.execute(f"UPDATE scheduled_emails SET status='unknown', error=? WHERE {stale}",
                   (contract.UNKNOWN_DELIVERY, cutoff))
    for entry_id in marked:
        logger.error("Sending email %s was interrupted; it may have been delivered", entry_id)
    return marked


def claim(entry: Entry, held: Optional[str] = None) -> Optional[str]:
    """Take a message for delivery, and return the claim's name. None when
    somebody else has it, or it was withdrawn or given to another user.

    ``held`` is the claim it was written with, by whoever waits for it."""
    claimed_at = _now()
    mine, values = ("claimed_at=? AND status IN ('sending', 'unknown')", [held]) if held else ("status='pending'", [])
    with _database() as db:
        taken = db.execute(
            "UPDATE scheduled_emails SET status='sending', error=NULL, claimed_at=? "
            f"WHERE id=? AND coalesce(owner, '')=? AND {mine}",
            [claimed_at, entry.id, entry.owner, *values]).rowcount
    return claimed_at if taken else None


def claim_filing(entry: Entry) -> Optional[str]:
    claimed_at = _now()
    with _database() as db:
        taken = db.execute(
            "UPDATE scheduled_emails SET claimed_at=? WHERE id=? AND coalesce(owner, '')=? AND claimed_at=? AND filed=0",
            (claimed_at, entry.id, entry.owner, entry.claimed_at)).rowcount
    return claimed_at if taken else None


def note_identity(entry: Entry, claimed_at: str, message_id: str, date: str) -> None:
    """Keep the Message-ID and Date that the message is about to go out with."""
    with _database() as db:
        db.execute("UPDATE scheduled_emails SET details=json_set(coalesce(details, ?), '$.message_id', ?, '$.date', ?) "
                   "WHERE id=? AND claimed_at=?",
                   (json.dumps(_old_details(entry.message.body, entry.message.in_reply_to)), message_id, date, entry.id, claimed_at))


def finish(entry_id: str, claimed_at: str, result: SendResult, *, filed: bool = True) -> None:
    """Record what became of one claim. A slow send may have been marked
    ``unknown`` meanwhile; a row removed or queued again since is left alone.
    The content is kept while somebody may still need it."""
    done = result.status == contract.SENT and filed
    with _database() as db:
        db.execute(
            f"UPDATE scheduled_emails SET status=?, error=?, result=?, filed=? {', ' + _FORGET_CONTENT if done else ''} "
            "WHERE id=? AND claimed_at=? AND status IN ('sending', 'unknown', 'sent')",
            (result.status, result.error or None, _saved_result(result), int(filed), entry_id, claimed_at))


def _saved_result(result: SendResult) -> str:
    return json.dumps({name: value for name, value in asdict(result).items()
                       if name not in ("id", "status", "error") and value})


def told(entry_id: str) -> None:
    """A failure that whoever sent it has been told about needs no place in
    the list of messages that need attention."""
    with _database() as db:
        db.execute(f"UPDATE scheduled_emails SET status='not_sent', {_FORGET_CONTENT} WHERE id=? AND status='failed'",
                   (entry_id,))


def give_up(entry_id: str, claimed_at: Optional[str], error: str) -> None:
    """Fail a message that nobody has begun to deliver under this claim."""
    with _database() as db:
        db.execute("UPDATE scheduled_emails SET status='failed', error=? "
                   "WHERE id=? AND claimed_at=? AND status IN ('sending', 'unknown')", (error, entry_id, claimed_at))


# ── For the user ──


def listing(owner: str, states: Sequence[str], newest_first: bool = False) -> list[OutboxItem]:
    order = "created_at DESC" if newest_first else "send_at ASC"
    with _database() as db:
        rows = db.execute(
            "SELECT id, status, to_addr, cc, bcc, subject, body, details, attachments, send_at, created_at, account_id, error "
            f"FROM scheduled_emails WHERE owner=? AND status IN ({', '.join('?' * len(states))}) ORDER BY {order}",
            [owner, *states]).fetchall()
    return [OutboxItem(entry_id, status, to, cc or "", bcc or "", subject or "", body or "",
                       json.loads(details or "{}").get("body_html"),
                       tuple(compose_upload_name(token) for token in json.loads(attachments or "[]")),
                       send_at, created_at, account_id or None, error or "")
            for (entry_id, status, to, cc, bcc, subject, body, details, attachments, send_at, created_at, account_id,
                 error) in rows]


def withdraw(owner: str, entry_id: str, states: Sequence[str]) -> Optional[Entry]:
    """Cancel a message in one of ``states``. None when it is not."""
    where = f"id=? AND owner=? AND status IN ({', '.join('?' * len(states))})"
    with _database() as db:
        db.execute("BEGIN IMMEDIATE")
        found = _one(db, where, entry_id, owner, *states)
        if found:
            db.execute(f"UPDATE scheduled_emails SET status='cancelled', {_FORGET_CONTENT} WHERE id=?", (entry_id,))
    return found


def release(owner: str, entry_id: str, states: Sequence[str]) -> bool:
    """Queue a message that is in one of ``states`` for the next pass."""
    with _database() as db:
        return bool(db.execute(
            "UPDATE scheduled_emails SET status='pending', send_at=?, error=NULL, claimed_at=NULL, result=NULL "
            f"WHERE id=? AND owner=? AND status IN ({', '.join('?' * len(states))})",
            [_now(), entry_id, owner, *states]).rowcount)

"""Email "remind me to reply", stored on the message.

The mail app owns these reminders (table ``email_reply_reminders``): each one
names the message (account, folder, uid, Message-ID) it is about, the way a
follow-up flag sits on a message in other mail apps. No note is written. The
shared reminder service delivers it once; a message already answered by then
(the ``\\Answered`` flag in the mail index) is not reminded about.

Making a task from a message is a separate, explicit action
(:func:`make_task`), for when a visible to-do is wanted.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import List, Optional

from core.database import EmailReplyReminder, utcnow_naive
from src.reminders.scheduler import Occurrence, Provider, owner_clause, register

logger = logging.getLogger(__name__)

SOURCE = "email"
_TEXT_MAX = 2000      # guard on stored free text
_FIELD_MAX = 500      # guard on subject, sender, folder, ids


def _clip(value, limit=_FIELD_MAX) -> str:
    return str(value or "").strip()[:limit]


def parse_when(value) -> Optional[datetime]:
    """UTC naive datetime from an ISO string with a zone (``Z`` or offset).

    A value without a zone is refused: the browser knows the user's zone and
    sends an instant, so the server never guesses.
    """
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc).replace(tzinfo=None)


def reminder_dict(row: EmailReplyReminder) -> dict:
    return {
        "id": row.id,
        "account_id": row.account_id,
        "folder": row.folder,
        "uid": row.uid,
        "message_id": row.message_id,
        "subject": row.subject,
        "sender": row.sender,
        "text": row.text,
        "remind_at": row.remind_at.isoformat() + "Z" if row.remind_at else None,
        "done_at": row.done_at.isoformat() + "Z" if row.done_at else None,
        "outcome": row.outcome,
    }


def create(db, owner: str, *, remind_at: datetime, account_id=None, folder="INBOX", uid=None,
           message_id=None, subject="", sender="", text=None) -> EmailReplyReminder:
    """Set (or move) the reminder on one message. One open reminder per message."""
    owner = owner or ""
    existing = None
    if message_id or uid:
        q = db.query(EmailReplyReminder).filter(EmailReplyReminder.owner == owner,
                                                EmailReplyReminder.done_at.is_(None))
        if message_id:
            q = q.filter(EmailReplyReminder.message_id == _clip(message_id))
        else:
            q = q.filter(EmailReplyReminder.uid == _clip(uid), EmailReplyReminder.folder == _clip(folder or "INBOX"),
                         EmailReplyReminder.account_id == (_clip(account_id) or None))
        existing = q.first()
    row = existing or EmailReplyReminder(id=str(uuid.uuid4()), owner=owner, created_at=utcnow_naive())
    row.account_id = _clip(account_id) or None
    row.folder = _clip(folder) or "INBOX"
    row.uid = _clip(uid) or None
    row.message_id = _clip(message_id) or None
    row.subject = _clip(subject)
    row.sender = _clip(sender)
    row.text = _clip(text, _TEXT_MAX) or None
    row.remind_at = remind_at
    if existing is None:
        db.add(row)
    db.commit()
    return row


def list_open(db, owner: str) -> List[EmailReplyReminder]:
    return (db.query(EmailReplyReminder)
            .filter(EmailReplyReminder.owner == (owner or ""), EmailReplyReminder.done_at.is_(None))
            .order_by(EmailReplyReminder.remind_at.asc())
            .all())


def get(db, owner: str, reminder_id: str) -> Optional[EmailReplyReminder]:
    return (db.query(EmailReplyReminder)
            .filter(EmailReplyReminder.id == reminder_id, EmailReplyReminder.owner == (owner or ""))
            .first())


def clear(db, owner: str, reminder_id: str) -> bool:
    row = get(db, owner, reminder_id)
    if row is None or row.done_at is not None:
        return False
    row.done_at = utcnow_naive()
    row.outcome = "cleared"
    db.commit()
    return True


def message_link(row: EmailReplyReminder, base: str = "") -> str:
    from urllib.parse import quote
    target = f"#email={quote(row.folder or 'INBOX', safe='')}:{row.uid}" if row.uid else ""
    return f"{base.rstrip('/')}/{target}" if base and target else target


def make_task(db, owner: str, *, subject="", sender="", folder="INBOX", uid=None, due_at: Optional[datetime] = None,
              text=None, base_url: str = ""):
    """Make a to-do note from a message (the explicit "make a task" action)."""
    from core.database import Note
    from core.notes_markdown import items_to_markdown
    subject = _clip(subject) or "(no subject)"
    sender = _clip(sender) or "someone"
    item = _clip(text, _TEXT_MAX) or f"Reply to {sender}: {subject}"
    probe = EmailReplyReminder(folder=_clip(folder) or "INBOX", uid=_clip(uid) or None)
    link = message_link(probe, base_url)
    content = items_to_markdown([{"text": item, "done": False}])
    if link:
        content += f"\nOpen email: {link}\n"
    note = Note(
        id=str(uuid.uuid4()), owner=owner or None, title=f"Reply: {subject}",
        content=content, note_type="todo", label="email", source="email",
        due_date=due_at.strftime("%Y-%m-%dT%H:%M") + "Z" if due_at else None,
    )
    db.add(note)
    db.commit()
    return note


def _answered(owner: str, row: EmailReplyReminder) -> bool:
    """Whether the mail index shows the message as answered (best effort)."""
    if not row.message_id and not row.uid:
        return False
    try:
        import sqlite3
        from routes.email.email_helpers import SCHEDULED_DB, _SQLITE_TIMEOUT_SECONDS
        conn = sqlite3.connect(str(SCHEDULED_DB), timeout=_SQLITE_TIMEOUT_SECONDS)
        try:
            if row.message_id:
                cur = conn.execute("SELECT flags FROM email_message_index WHERE owner=? AND message_id=?",
                                   (owner or "", row.message_id))
            else:
                cur = conn.execute("SELECT flags FROM email_message_index WHERE owner=? AND folder=? AND uid=?",
                                   (owner or "", row.folder or "INBOX", row.uid))
            return any("answered" in str(flags or "").lower() for (flags,) in cur.fetchall())
        finally:
            conn.close()
    except Exception as exc:
        logger.debug("email reply reminders: answered check failed: %s", exc)
        return False


class EmailReplyReminders(Provider):
    source = SOURCE

    def owners(self, db):
        rows = (db.query(EmailReplyReminder.owner)
                .filter(EmailReplyReminder.done_at.is_(None)).distinct().all())
        return [r[0] for r in rows if r[0]]

    def occurrences(self, db, owner: str, start: datetime, end: datetime) -> List[Occurrence]:
        lo = start.astimezone(timezone.utc).replace(tzinfo=None)
        hi = end.astimezone(timezone.utc).replace(tzinfo=None)
        q = db.query(EmailReplyReminder).filter(EmailReplyReminder.done_at.is_(None),
                                                EmailReplyReminder.remind_at >= lo,
                                                EmailReplyReminder.remind_at <= hi)
        clause = owner_clause(EmailReplyReminder.owner, owner)
        if clause is not None:
            q = q.filter(clause)
        out = []
        for row in q.all():
            out.append(Occurrence(
                source=SOURCE, source_id=row.id,
                occurrence_key=row.remind_at.strftime("%Y-%m-%dT%H:%M:%S"),
                owner=row.owner or owner or "",
                fire_at=row.remind_at.replace(tzinfo=timezone.utc),
                title=f"Reply: {row.subject or '(no subject)'}",
                link=message_link(row),
                data={"row_id": row.id},
            ))
        return out

    def render(self, db, occ: Occurrence, now: datetime):
        row = db.get(EmailReplyReminder, occ.source_id)
        if row is None:
            return occ.title, ""
        try:
            from src.settings import load_settings
            base = (load_settings().get("app_public_url") or "").strip()
        except Exception:
            base = ""
        lines = [row.text or f"Remember to reply to {row.sender or 'this email'}."]
        if row.sender:
            lines.append(f"From: {row.sender}")
        link = message_link(row, base)
        if link:
            lines.append(f"Open email: {link}")
        return occ.title, "\n".join(lines)

    def skip_reason(self, db, occ: Occurrence) -> Optional[str]:
        row = db.get(EmailReplyReminder, occ.source_id)
        if row is None or row.done_at is not None:
            return "gone"
        if _answered(row.owner, row):
            return "answered"
        return None

    def delivered(self, db, occ: Occurrence, now: datetime) -> None:
        row = db.get(EmailReplyReminder, occ.source_id)
        if row is None or row.done_at is not None:
            return
        row.done_at = now.astimezone(timezone.utc).replace(tzinfo=None)
        row.outcome = "answered" if _answered(row.owner, row) else "delivered"
        db.commit()


register(EmailReplyReminders())

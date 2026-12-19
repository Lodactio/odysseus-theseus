"""Routes for email reply reminders and "make a task from this message".

Registered on the mail router (`/api/email/...`) by setup_email_routes. The
reminder itself is stored with the message (src/email_reply_reminders.py)
and delivered by the shared reminder service; no note is written unless the
owner asks for a task.
"""

from __future__ import annotations

from typing import Optional

from fastapi import Depends, HTTPException
from pydantic import BaseModel

from core.database import SessionLocal
from routes.email.email_helpers import _assert_owns_account, require_email_browser_session_owner
from src import email_reply_reminders as reminders


class ReplyReminderIn(BaseModel):
    remind_at: str
    account_id: Optional[str] = None
    folder: Optional[str] = "INBOX"
    uid: Optional[str] = None
    message_id: Optional[str] = None
    subject: Optional[str] = ""
    sender: Optional[str] = ""
    text: Optional[str] = None


class TaskFromMessageIn(BaseModel):
    account_id: Optional[str] = None
    folder: Optional[str] = "INBOX"
    uid: Optional[str] = None
    subject: Optional[str] = ""
    sender: Optional[str] = ""
    text: Optional[str] = None
    due_at: Optional[str] = None


def register_reply_reminder_routes(router) -> None:
    @router.post("/reminders")
    def set_reply_reminder(body: ReplyReminderIn, owner: str = Depends(require_email_browser_session_owner)):
        """Remind me to reply to this message at `remind_at` (ISO with a zone)."""
        when = reminders.parse_when(body.remind_at)
        if when is None:
            raise HTTPException(422, "remind_at must be an ISO date-time with a time zone")
        if body.account_id:
            _assert_owns_account(body.account_id, owner)
        db = SessionLocal()
        try:
            row = reminders.create(
                db, owner, remind_at=when, account_id=body.account_id, folder=body.folder or "INBOX",
                uid=body.uid, message_id=body.message_id, subject=body.subject or "",
                sender=body.sender or "", text=body.text,
            )
            return {"success": True, "reminder": reminders.reminder_dict(row)}
        finally:
            db.close()

    @router.get("/reminders")
    def list_reply_reminders(owner: str = Depends(require_email_browser_session_owner)):
        db = SessionLocal()
        try:
            return {"reminders": [reminders.reminder_dict(r) for r in reminders.list_open(db, owner)]}
        finally:
            db.close()

    @router.delete("/reminders/{reminder_id}")
    def clear_reply_reminder(reminder_id: str, owner: str = Depends(require_email_browser_session_owner)):
        db = SessionLocal()
        try:
            if not reminders.clear(db, owner, reminder_id):
                raise HTTPException(404, "Reminder not found")
            return {"success": True}
        finally:
            db.close()

    @router.post("/task-from-message")
    def task_from_message(body: TaskFromMessageIn, owner: str = Depends(require_email_browser_session_owner)):
        """Make a to-do note from a message, optionally with a due time (ISO with a zone)."""
        due = None
        if body.due_at:
            due = reminders.parse_when(body.due_at)
            if due is None:
                raise HTTPException(422, "due_at must be an ISO date-time with a time zone")
        if body.account_id:
            _assert_owns_account(body.account_id, owner)
        try:
            from src.settings import load_settings
            base = (load_settings().get("app_public_url") or "").strip()
        except Exception:
            base = ""
        db = SessionLocal()
        try:
            note = reminders.make_task(db, owner, subject=body.subject or "", sender=body.sender or "",
                                       folder=body.folder or "INBOX", uid=body.uid, due_at=due,
                                       text=body.text, base_url=base)
            return {"success": True, "note_id": note.id}
        finally:
            db.close()

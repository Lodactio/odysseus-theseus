"""A user's mail data as a whole: moving it to a new user name, deleting it.

The accounts are in the main database; scheduled sends, pending calendar work
and the mail caches in ``scheduled_emails.db``; blocked senders in a file; and
extracted attachments in folders of their own.
"""
from __future__ import annotations

import logging
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

from src.mail.contract import RenameReceipt
from src.mail.server import accounts, blocked, connections
from src.mail_attachment_paths import attachment_scope_dir

logger = logging.getLogger(__name__)

_SQLITE_TIMEOUT_SECONDS = 10.0

# Every table of scheduled_emails.db whose rows carry an owner. Removing and
# renaming a user cover them together, so nothing stays behind under a user
# name that a different person could take later.
SCHEDULED_TABLES = (
    "scheduled_emails",
    "email_summaries",
    "email_ai_replies",
    "email_translations",
    "email_tags",
    "email_calendar_extractions",
    "email_urgency_alerts",
    "sender_signatures",
    "email_away_replies",
    "email_message_index",
    "email_event_seen",
    "email_body_preview_cache",
    "email_attachment_metadata_cache",
    "email_folder_state",
    # Message-ID -> conversation links. Keyed by Message-ID, not UID, so a
    # UIDVALIDITY change keeps them: re-indexed messages rejoin their thread.
    "email_thread_ref",
)


def _scheduled_db() -> Path:
    from src import constants

    return Path(constants.SCHEDULED_EMAILS_DB)


def _for_each_table(statement: str, values: tuple, db_path=None) -> int:
    """Run ``statement`` on every owned table, all or nothing."""
    path = Path(db_path) if db_path is not None else _scheduled_db()
    if not path.is_file():
        return 0
    changed = 0
    db = sqlite3.connect(path, timeout=_SQLITE_TIMEOUT_SECONDS)
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            existing = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for table in SCHEDULED_TABLES:
                if table in existing and "owner" in {row[1] for row in db.execute(f"PRAGMA table_info({table})")}:
                    changed += db.execute(statement.format(table=table), values).rowcount
    finally:
        db.close()
    return changed


def rename_scheduled(old: str, new: str, db_path=None) -> int:
    """Move the scheduled-mail rows. A row that would collide with one already
    under ``new`` stops the whole move."""
    old, new = accounts.user_key(old), accounts.user_key(new)
    if not old or not new or old == new:
        return 0
    return _for_each_table("UPDATE {table} SET owner = ? WHERE LOWER(TRIM(owner)) = ?", (new, old), db_path)


def rename(old: str, new: str) -> RenameReceipt:
    """Give ``old``'s mail data to ``new``, completely or not at all."""
    old, new = accounts.user_key(old), accounts.user_key(new)
    rename_scheduled(old, new)
    try:
        moved = _rename_accounts(old, new)
    except Exception:
        _return_scheduled(new, old)
        raise
    receipt = RenameReceipt(old, new, tuple(moved))
    try:
        blocked.rename(old, new)
    except Exception:
        _return_accounts(receipt)
        _return_scheduled(new, old)
        raise
    finally:
        connections.drop(owner=old)
        connections.drop(owner=new)
    return receipt


def _return_scheduled(new: str, old: str) -> None:
    try:
        rename_scheduled(new, old)
    except Exception as exc:
        logger.error("Scheduled mail renamed %s -> %s could not be moved back: %s", old, new, exc)


def _rename_accounts(old: str, new: str) -> list[tuple[str, str, bool]]:
    """Move the accounts and return what they were, including the new user's
    own whose default was cleared. One user keeps one default: the new name's
    own, else the oldest that moved."""
    from core.database import EmailAccount, SessionLocal
    from sqlalchemy import func

    db = SessionLocal()
    try:
        accounts.lock(db, old, new)

        def of(owner):
            return (db.query(EmailAccount).filter(func.lower(EmailAccount.owner) == owner)
                    .order_by(EmailAccount.created_at.asc(), EmailAccount.id.asc()).all())

        moving = of(old)
        defaults = [row for row in of(new) + moving if row.is_default]
        cleared = defaults[1:]
        before = [(row.id, row.owner, bool(row.is_default))
                  for row in moving + [row for row in cleared if row not in moving]]
        for row in cleared:
            row.is_default = False
        # Two defaults may not meet under one owner, not even for a moment.
        db.flush()
        for row in moving:
            row.owner = new
        db.commit()
        return before
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def undo_rename(receipt: RenameReceipt) -> None:
    """Take back a rename whose later steps failed."""
    _return_scheduled(receipt.new, receipt.old)
    try:
        blocked.rename(receipt.new, receipt.old)
    except Exception as exc:
        logger.error("Blocked senders renamed %s -> %s could not be moved back: %s", receipt.old, receipt.new, exc)
    _return_accounts(receipt)
    connections.drop(owner=receipt.old)
    connections.drop(owner=receipt.new)


def _return_accounts(receipt: RenameReceipt) -> None:
    from core.database import EmailAccount, SessionLocal

    before = {account_id: (owner, was_default) for account_id, owner, was_default in receipt.accounts}
    db = SessionLocal()
    try:
        accounts.lock(db, receipt.old, receipt.new)
        rows = db.query(EmailAccount).filter(EmailAccount.id.in_(list(before))).all() if before else []
        for row in rows:
            row.is_default = False
        db.flush()
        for row in rows:
            row.owner, row.is_default = before[row.id]
        db.commit()
    finally:
        db.close()


def remove(user: str) -> int:
    """Delete a user's accounts, scheduled mail, mail caches, extracted
    attachments and blocked senders. Safe to repeat, so a removal that failed
    halfway can be finished later."""
    from core.database import EmailAccount, EmailAccountOwnerLock, SessionLocal
    from sqlalchemy import func

    owner = accounts.user_key(user)
    if not owner:
        return 0
    _remove_attachment_files(owner)
    db = SessionLocal()
    try:
        accounts.lock(db, owner)
        removed = (db.query(EmailAccount)
                   .filter(func.lower(func.trim(EmailAccount.owner)) == owner)
                   .delete(synchronize_session=False))
        db.query(EmailAccountOwnerLock).filter(
            func.lower(func.trim(EmailAccountOwnerLock.owner_key)) == owner).delete(synchronize_session=False)
        db.commit()
    finally:
        db.close()
    connections.drop(owner=owner)
    blocked.forget(owner)
    return removed + _for_each_table("DELETE FROM {table} WHERE LOWER(TRIM(owner)) = ?", (owner,))


def _remove_attachment_files(owner: str) -> None:
    """Delete what was extracted from the user's mail. The folders are named
    by a hash of the message's place, so only the saved rows tell which are
    whose. Call this before those are deleted."""
    from src import constants

    if not _scheduled_db().is_file():
        return
    messages = set()
    with closing(sqlite3.connect(_scheduled_db(), timeout=_SQLITE_TIMEOUT_SECONDS)) as db:
        for table in ("email_message_index", "email_attachment_metadata_cache", "email_body_preview_cache"):
            columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
            if {"owner", "account_key", "folder", "uid"} <= columns:
                messages.update(db.execute(
                    f"SELECT owner, account_key, folder, uid FROM {table} WHERE LOWER(TRIM(owner)) = ?", (owner,)))
    for row_owner, account, folder, uid in messages:
        # Extraction without a selected account is stored under an empty one.
        for account_id in {account or "", ""}:
            path = attachment_scope_dir(constants.MAIL_ATTACHMENTS_DIR, folder, uid, owner=row_owner,
                                        account_id=account_id)
            if path.is_dir():
                shutil.rmtree(path)

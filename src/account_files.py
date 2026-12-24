"""Remove a deleted account's files and in-process state.

Covers the per-account stores outside the main database, the library and the
memory and skill stores, which have their own purge functions. Every function
takes the normalized (trimmed, lowercase) username, is safe to repeat, and
raises when something could not be removed.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Iterable, Optional

from core.atomic_io import atomic_write_json, store_transaction
from src import constants


def _owner_slug(owner: str) -> str:
    # The spelling used by the note reminder and urgent-mail state files.
    return "".join(c if (c.isalnum() or c in "-_.@") else "_" for c in owner)


def purge_reminder_and_mail_state(owner: str) -> None:
    """Per-owner state files, and the owner's blocked senders."""
    data_dir = Path(constants.DATA_DIR)
    slug = _owner_slug(owner)
    for name in (f"note_pings_{slug}.json", f"email_urgency_state_{slug}.json"):
        (data_dir / name).unlink(missing_ok=True)
    blocked = data_dir / "email_blocked_senders.json"
    if blocked.exists():
        _purge_blocked_senders(blocked, owner)


def _purge_blocked_senders(path: Path, owner: str) -> None:
    @store_transaction(lambda: path)
    def purge() -> None:
        payload = json.loads(path.read_text(encoding="utf-8"))
        owners = payload.get("owners") if isinstance(payload, dict) else None
        if not isinstance(owners, dict):
            return
        kept = {k: v for k, v in owners.items() if str(k).strip().lower() != owner}
        if len(kept) != len(owners):
            payload["owners"] = kept
            atomic_write_json(str(path), payload, indent=2)

    purge()


def purge_mail_attachment_files(owner: str) -> None:
    """Delete attachments extracted from the owner's mail.

    Extraction directories are named by a hash of (owner, account, folder,
    uid), so they can only be found from the cached rows for those messages.
    Call this before those rows are deleted.
    """
    from src.mail_attachment_paths import attachment_scope_dir

    if not os.path.isfile(constants.SCHEDULED_EMAILS_DB):
        return
    messages = set()
    with closing(sqlite3.connect(constants.SCHEDULED_EMAILS_DB, timeout=10.0)) as conn:
        for table in ("email_message_index", "email_attachment_metadata_cache", "email_body_preview_cache"):
            columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
            if {"owner", "account_key", "folder", "uid"} <= columns:
                messages.update(conn.execute(
                    f"SELECT owner, account_key, folder, uid FROM {table} WHERE LOWER(TRIM(owner)) = ?",
                    (owner,),
                ))
    for row_owner, account, folder, uid in messages:
        # Extraction without a selected account is stored under an empty one.
        for account_id in {account or "", ""}:
            path = attachment_scope_dir(
                constants.MAIL_ATTACHMENTS_DIR, folder, uid, owner=row_owner, account_id=account_id,
            )
            if path.is_dir():
                shutil.rmtree(path)


def purge_orphaned_urgency_caches(account_ids: Iterable[str]) -> None:
    """Delete urgent-mail caches of mailboxes that no longer exist."""
    live = set(account_ids)
    directory = Path(constants.EMAIL_URGENCY_CACHE_DIR)
    if not directory.is_dir():
        return
    for path in directory.glob("*.json"):
        if path.stem not in live:
            path.unlink(missing_ok=True)


def purge_runtime_state(owner: str, sessions: Iterable[tuple[str, Optional[str]]] = ()) -> None:
    """Forget in-process results and stored tool output of the account."""
    from src.generated_images import forget_owner_images
    from src.tool_output_store import remove_session_results

    forget_owner_images(owner)
    for session_id, session_owner in sessions:
        remove_session_results(session_owner or owner, session_id)

    from services.skills.agent_runner import _skill_test_jobs
    from services.skills.audit_workflow import _skill_audit_jobs
    for jobs in (_skill_test_jobs, _skill_audit_jobs):
        for key in [k for k in list(jobs) if str(k[0]).strip().lower() == owner]:
            jobs.pop(key, None)

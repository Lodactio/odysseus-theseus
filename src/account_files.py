"""Remove a deleted account's files and in-process state.

Covers the per-account stores outside the main database, the library and the
memory and skill stores, which have their own purge functions. Every function
takes the normalized (trimmed, lowercase) username, is safe to repeat, and
raises when something could not be removed.
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterable, Optional

from src import constants


def _owner_slug(owner: str) -> str:
    # The spelling used by the note reminder and urgent-mail state files.
    return "".join(c if (c.isalnum() or c in "-_.@") else "_" for c in owner)


def purge_reminder_and_mail_state(owner: str) -> None:
    """The owner's state files of note reminders and urgent mail."""
    data_dir = Path(constants.DATA_DIR)
    slug = _owner_slug(owner)
    for name in (f"note_pings_{slug}.json", f"email_urgency_state_{slug}.json"):
        (data_dir / name).unlink(missing_ok=True)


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

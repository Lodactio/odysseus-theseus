"""The notes Trash: delete moves a note aside, a sweep removes it later.

Deleting a note (the Notes window, `DELETE /api/notes/{id}`, `manage_notes
delete`) sets `Note.deleted_at` instead of removing the row. A trashed note is
hidden from every list, search, read, share and reminder query: the readable
queries in `core.notes_sharing` leave it out, and `note_access()` grants
nothing on it, so every route and the tool answer 404 for it. Its versions
and shares stay, so `restore_note` brings it back as it was.

`purge_expired()` removes notes trashed more than `note_trash_retention_days`
days ago (setting, default 30), with their shares and versions; the app runs
it at startup and hourly. A retention of 0 keeps today's behaviour: delete
removes the note at once.
"""

import logging
from datetime import timedelta
from typing import Optional

from core.database import Note, utcnow_naive

logger = logging.getLogger(__name__)

RETENTION_KEY = "note_trash_retention_days"
DEFAULT_RETENTION_DAYS = 30
# Values outside the range are clamped; the upper bound only stops typos.
RETENTION_RANGE = (0, 36_500)


def retention_days(settings: Optional[dict] = None) -> int:
    """Days a trashed note is kept before the sweep removes it (0 = delete at once)."""
    if settings is None:
        try:
            from src.settings import load_settings
            settings = load_settings() or {}
        except Exception:
            settings = {}
    try:
        value = int(settings.get(RETENTION_KEY, DEFAULT_RETENTION_DAYS))
    except (TypeError, ValueError):
        value = DEFAULT_RETENTION_DAYS
    return max(RETENTION_RANGE[0], min(value, RETENTION_RANGE[1]))


def live_note():
    """The filter clause for notes that are not in the Trash."""
    return Note.deleted_at.is_(None)


def is_trashed(note) -> bool:
    return getattr(note, "deleted_at", None) is not None


def purge_note(db, note) -> None:
    """Remove the note for good, with its shares and versions (caller commits)."""
    from core.note_versions import delete_note_versions
    from core.notes_sharing import delete_note_shares
    delete_note_shares(db, note.id)
    delete_note_versions(db, [note.id])
    from core.note_completions import delete_note_completions
    delete_note_completions(db, [note.id])
    db.delete(note)


def trash_note(db, note, *, settings: Optional[dict] = None) -> bool:
    """Move the note to the Trash; True if it was trashed, False if it was removed
    at once (retention 0). The caller commits. `updated_at` moves with it, so
    list ETags and stale-write tokens see the change."""
    if retention_days(settings) == 0:
        purge_note(db, note)
        return False
    note.deleted_at = utcnow_naive()
    return True


def restore_note(note) -> None:
    """Bring a trashed note back (caller commits)."""
    note.deleted_at = None


def purge_expired(db=None, *, now=None, settings: Optional[dict] = None) -> int:
    """Remove notes trashed longer than the retention allows; returns how many."""
    owns_db = db is None
    if owns_db:
        from core.database import SessionLocal
        db = SessionLocal()
    try:
        cutoff = (now or utcnow_naive()) - timedelta(days=retention_days(settings))
        notes = (db.query(Note)
                 .filter(Note.deleted_at.isnot(None), Note.deleted_at <= cutoff)
                 .all())
        for note in notes:
            purge_note(db, note)
        if notes:
            db.commit()
            logger.info("Purged %d note(s) from the Trash", len(notes))
        return len(notes)
    except Exception:
        db.rollback()
        raise
    finally:
        if owns_db:
            db.close()

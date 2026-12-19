"""Completion history of repeat-from-completion notes.

A note that repeats from completion is a checklist done again each round
(a weekly review, a monthly bill run). When its last open task is ticked,
core.note_reminders.complete_repeat moves the reminder to the next
occurrence and unticks the checklist, so the next round starts clean. What
was finished is kept here, one `NoteCompletion` row per round, apart from
the live checklist.

The row is added to the caller's session before the note's own
compare-and-swap commit (core.note_writes.commit_if_unchanged): a write that
loses its race rolls back the advance, the reset and the history row
together, and a retry records the round once.

`note_completion_history_max` (src/settings.py) bounds how many rounds one
note keeps; the oldest go first, and 0 keeps every round.
"""

from __future__ import annotations

import json
from typing import Iterable, List, Optional

from core.database import NoteCompletion

HISTORY_MAX_KEY = "note_completion_history_max"
DEFAULT_HISTORY_MAX = 100
HISTORY_MAX_RANGE = (0, 100_000)  # 0 = keep every round


def history_max(settings: Optional[dict] = None) -> int:
    if settings is None:
        from src.settings import load_settings
        settings = load_settings()
    try:
        value = int(settings.get(HISTORY_MAX_KEY, DEFAULT_HISTORY_MAX))
    except (TypeError, ValueError):
        value = DEFAULT_HISTORY_MAX
    return max(HISTORY_MAX_RANGE[0], min(value, HISTORY_MAX_RANGE[1]))


def _task_snapshot(tasks: Iterable[dict]) -> List[dict]:
    return [
        {"text": t.get("text", ""), "done": bool(t.get("done")), "indent": int(t.get("indent") or 0)}
        for t in tasks
    ]


def record_completion(db, note, *, tasks: Iterable[dict], due_date: Optional[str],
                      next_due_date: Optional[str], due_tz: Optional[str],
                      completed_by: Optional[str] = None, now=None,
                      settings: Optional[dict] = None) -> NoteCompletion:
    """Add one round to the note's history in `db` (the caller commits)."""
    from core.database import utcnow_naive
    row = NoteCompletion(
        note_id=note.id,
        owner=getattr(note, "owner", None),
        completed_at=now or utcnow_naive(),
        completed_by=completed_by,
        due_date=due_date,
        next_due_date=next_due_date,
        due_tz=due_tz,
        tasks=json.dumps(_task_snapshot(tasks), ensure_ascii=False),
    )
    db.add(row)
    keep = history_max(settings)
    if keep:
        # The new row is not flushed yet: keep `keep - 1` stored rounds.
        stale = [
            r.id for r in db.query(NoteCompletion.id)
            .filter(NoteCompletion.note_id == note.id)
            .order_by(NoteCompletion.completed_at.desc(), NoteCompletion.id.desc())
            .offset(max(0, keep - 1))
            .all()
        ]
        if stale:
            db.query(NoteCompletion).filter(NoteCompletion.id.in_(stale)).delete(synchronize_session=False)
    return row


def completion_dict(row: NoteCompletion) -> dict:
    try:
        tasks = json.loads(row.tasks or "[]")
    except (TypeError, ValueError):
        tasks = []
    return {
        "id": row.id,
        "completed_at": row.completed_at.isoformat() + "Z" if row.completed_at else None,
        "completed_by": row.completed_by,
        "due_date": row.due_date,
        "next_due_date": row.next_due_date,
        "due_tz": row.due_tz,
        "tasks": tasks,
    }


def list_completions(db, note_id: str, limit: Optional[int] = None) -> List[dict]:
    q = (db.query(NoteCompletion)
         .filter(NoteCompletion.note_id == note_id)
         .order_by(NoteCompletion.completed_at.desc(), NoteCompletion.id.desc()))
    if limit:
        q = q.limit(limit)
    return [completion_dict(r) for r in q.all()]


def delete_note_completions(db, note_ids: Iterable[str]) -> int:
    ids = [i for i in dict.fromkeys(note_ids or ()) if i]
    if not ids:
        return 0
    return db.query(NoteCompletion).filter(NoteCompletion.note_id.in_(ids)).delete(synchronize_session=False)

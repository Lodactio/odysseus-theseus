"""Note reminder time rules shared by the background scanner and the routes.

A note's ``due_date`` is the wall-clock time the browser's picker produced
(``2026-05-29T16:31``, no offset), or an ISO string with an offset when the
agent wrote it. ``due_tz`` names the IANA zone the wall-clock time was written
in. Without it the owner's configured zone (their personal assistant's
``timezone``) is used, and without that the server's own zone, which is what
every reminder used before ``due_tz`` existed.

``advance_due`` moves a repeating reminder to its next occurrence with the same
rules as the browser's ``_advanceRecurring``
(``frontend/src/features/notes/domain/recurrence.js``), so the server can
advance a reminder it delivered with no tab open.
"""

from __future__ import annotations

import calendar
import logging
import re
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Optional

from dateutil.relativedelta import relativedelta

logger = logging.getLogger(__name__)

# Same bound as the browser: a malformed or very old date stops instead of
# looping for ever.
_ADVANCE_STEP_LIMIT = 5000
_IANA_NAME_MAX = 80
_DUE_FORMAT = "%Y-%m-%dT%H:%M"


def valid_zone(name) -> Optional[str]:
    """``name`` if it is an IANA zone this server knows, else None."""
    if not name or not isinstance(name, str):
        return None
    name = name.strip()
    if not name or len(name) > _IANA_NAME_MAX or not re.fullmatch(r"[A-Za-z0-9_+\-./]+", name):
        return None
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo(name)
    except Exception:
        return None
    return name


def owner_zone(db, owner: Optional[str]) -> Optional[str]:
    """The owner's configured zone: their personal assistant's ``timezone``."""
    if not owner:
        return None
    try:
        from core.database import CrewMember
        row = (db.query(CrewMember.timezone)
               .filter(CrewMember.owner == owner,
                       CrewMember.is_default_assistant == True,  # noqa: E712
                       CrewMember.timezone.isnot(None))
               .first())
    except Exception as exc:
        logger.debug("note reminders: could not read the owner's zone: %s", exc)
        return None
    return valid_zone(row[0]) if row else None


def _zone(name: Optional[str]) -> Optional[tzinfo]:
    name = valid_zone(name)
    if not name:
        return None
    from zoneinfo import ZoneInfo
    return ZoneInfo(name)


def _localize(wall: datetime, zone: Optional[tzinfo]) -> datetime:
    """Aware datetime for a naive wall-clock time in ``zone`` (server zone if None)."""
    if zone is None:
        return wall.astimezone()
    return wall.replace(tzinfo=zone)


def parse_due(value: Optional[str], zone_name: Optional[str] = None) -> Optional[datetime]:
    """UTC instant of a due string; a naive one is read in ``zone_name``.

    Accepts '2026-05-29T16:31' (wall clock), '...Z' or an explicit offset.
    """
    if not value:
        return None
    try:
        text = value[:-1] + "+00:00" if value.endswith("Z") else value
        parsed = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = _localize(parsed, _zone(zone_name))
    return parsed.astimezone(timezone.utc)


def _js_day(d) -> int:
    """JavaScript getDay(): Sunday is 0."""
    return (d.weekday() + 1) % 7


def normalize_repeat(repeat: Optional[str], original: datetime) -> str:
    """Port of the browser's ``_normalizeRepeat`` (legacy bare values get their parameters)."""
    if not repeat or repeat == "none":
        return "none"
    if repeat in ("daily", "yearly") or re.match(r"^(weekly|monthly):", repeat):
        return repeat
    wd = _js_day(original)
    n = (original.day + 6) // 7
    if repeat == "weekly":
        return f"weekly:{wd}"
    if repeat == "monthly":
        return f"monthly:day:{original.day}"
    if repeat == "monthly_nth_weekday":
        return f"monthly:nth:{n}:{wd}"
    if repeat == "monthly_last_weekday":
        return f"monthly:last:{wd}"
    return repeat


def _nth_weekday_of_month(year: int, month: int, weekday: int, n: int) -> int:
    offset = (weekday - _js_day(datetime(year, month, 1)) + 7) % 7
    day = 1 + offset + (n - 1) * 7
    if day > calendar.monthrange(year, month)[1]:
        day -= 7
    return day


def _last_weekday_of_month(year: int, month: int, weekday: int) -> int:
    last = calendar.monthrange(year, month)[1]
    back = (_js_day(datetime(year, month, last)) - weekday + 7) % 7
    return last - back


def _step(d: datetime, norm: str, hh: int, mm: int) -> Optional[datetime]:
    if norm == "daily":
        return d + timedelta(days=1)
    if norm == "yearly":
        try:
            return d.replace(year=d.year + 1)
        except ValueError:  # 29 February: JavaScript rolls over to 1 March
            return d.replace(year=d.year + 1, month=3, day=1)
    parts = norm.split(":")
    try:
        if parts[0] == "weekly":
            delta = (int(parts[1]) - _js_day(d) + 7) % 7 or 7
            return (d + timedelta(days=delta)).replace(hour=hh, minute=mm, second=0, microsecond=0)
        if parts[0] == "monthly":
            nxt = d.replace(day=1) + relativedelta(months=1)
            y, m = nxt.year, nxt.month
            if parts[1] == "day":
                day = min(int(parts[2]), calendar.monthrange(y, m)[1])
            elif parts[1] == "nth":
                day = _nth_weekday_of_month(y, m, int(parts[3]), int(parts[2]))
            elif parts[1] == "last":
                day = _last_weekday_of_month(y, m, int(parts[2]))
            else:
                return None
            return datetime(y, m, day, hh, mm)
    except (IndexError, ValueError):
        return None
    return None


def advance_due(value: Optional[str], repeat: Optional[str], zone_name: Optional[str],
                now: datetime) -> Optional[str]:
    """Next occurrence after ``now`` of a repeating reminder, as wall-clock text.

    The result is a naive '%Y-%m-%dT%H:%M' string in ``zone_name`` (the server's
    zone when None), the format the browser writes. None when the note does not
    repeat or the date cannot be read.
    """
    if not value or not repeat or repeat == "none":
        return None
    zone = _zone(zone_name)
    try:
        text = value[:-1] + "+00:00" if value.endswith("Z") else value
        wall = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    if wall.tzinfo is not None:
        # An agent-written instant: step in the reminder's wall clock.
        wall = wall.astimezone(zone) if zone is not None else wall.astimezone()
        wall = wall.replace(tzinfo=None)
    norm = normalize_repeat(repeat, wall)
    if norm == "none":
        return None
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    hh, mm = wall.hour, wall.minute
    d = _step(wall, norm, hh, mm)
    for _ in range(_ADVANCE_STEP_LIMIT):
        if d is None:
            return None
        if _localize(d, zone) > now:
            return d.strftime(_DUE_FORMAT)
        d = _step(d, norm, hh, mm)
    return None


# ---------------------------------------------------------------------------
# Repeat from completion
# ---------------------------------------------------------------------------

# `Note.repeat_from`: `due` (or None, the default) steps a repeating reminder
# on from its due date once it is delivered; `completion` waits until the
# note's tasks are all ticked and steps on from that moment instead.
REPEAT_FROM_DUE = "due"
REPEAT_FROM_COMPLETION = "completion"
REPEAT_FROM_VALUES = (REPEAT_FROM_DUE, REPEAT_FROM_COMPLETION)


def normalize_repeat_from(value) -> Optional[str]:
    """A stored ``repeat_from``: None for empty, else one of REPEAT_FROM_VALUES.

    Raises ValueError for anything else, so a writer learns the value was
    refused instead of it being stored and ignored.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("repeat_from must be 'due' or 'completion'")
    text = value.strip().lower()
    if not text:
        return None
    if text not in REPEAT_FROM_VALUES:
        raise ValueError("repeat_from must be 'due' or 'completion'")
    return text


def repeats_from_completion(note) -> bool:
    """Whether a note's repeating reminder waits for completion."""
    repeat = getattr(note, "repeat", None)
    return (getattr(note, "repeat_from", None) == REPEAT_FROM_COMPLETION
            and bool(repeat) and repeat != "none")


def _read_wall(value: str, zone: Optional[tzinfo]) -> Optional[datetime]:
    try:
        text = value[:-1] + "+00:00" if value.endswith("Z") else value
        wall = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    if wall.tzinfo is not None:
        wall = wall.astimezone(zone) if zone is not None else wall.astimezone()
        wall = wall.replace(tzinfo=None)
    return wall


def advance_from_completion(value: Optional[str], repeat: Optional[str], zone_name: Optional[str],
                            completed: datetime) -> Optional[str]:
    """Next due date of a repeat-from-completion reminder completed at ``completed``.

    One step of the rule from the completion day (in ``zone_name``) at the
    reminder's own time of day: daily is the next day, weekly the next such
    weekday after the completion day, monthly the rule's day in the following
    month, yearly a year on. Always after ``completed``. A date-only due stays
    date-only; otherwise the result is '%Y-%m-%dT%H:%M' wall-clock text.
    """
    if not value or not repeat or repeat == "none":
        return None
    zone = _zone(zone_name)
    wall = _read_wall(value, zone)
    if wall is None:
        return None
    norm = normalize_repeat(repeat, wall)
    if norm == "none":
        return None
    if completed.tzinfo is None:
        completed = completed.replace(tzinfo=timezone.utc)
    local = completed.astimezone(zone) if zone is not None else completed.astimezone()
    hh, mm = wall.hour, wall.minute
    d = _step(datetime(local.year, local.month, local.day, hh, mm), norm, hh, mm)
    for _ in range(_ADVANCE_STEP_LIMIT):
        if d is None:
            return None
        if _localize(d, zone) > completed:
            return d.strftime("%Y-%m-%d" if "T" not in value else _DUE_FORMAT)
        d = _step(d, norm, hh, mm)
    return None


def _all_done(content: Optional[str]) -> Optional[bool]:
    """True when every task line is ticked, False with one open, None with no tasks."""
    from core.notes_markdown import parse_task_lines
    tasks = parse_task_lines(content)
    if not tasks:
        return None
    return all(t["done"] for t in tasks)


def tasks_open(note) -> bool:
    """Whether the note, as loaded, has at least one open task (legacy items folded in)."""
    from core.notes_markdown import effective_content
    content = effective_content(getattr(note, "content", None), getattr(note, "items", None),
                                getattr(note, "image_url", None))
    return _all_done(content) is False


def complete_repeat(db, note, was_open: bool, now: Optional[datetime] = None,
                    by: Optional[str] = None, settings: Optional[dict] = None) -> Optional[str]:
    """Close one round of a repeat-from-completion note whose last open task was just ticked.

    ``was_open`` is :func:`tasks_open` read before the write. On the loaded
    row this sets ``note.due_date`` (and ``due_tz``) to the next occurrence
    and unticks every task for the next round, and it adds the finished round
    (the checklist as ticked, the occurrence's due date and the next one) to
    the note's completion history (core.note_completions). All of it is
    committed by the caller's own compare-and-swap together with the tick: a
    write that lost a race re-applies everything or nothing. ``by`` is the
    account that ticked. Returns the new due date, or None when nothing moved.
    """
    if not was_open or not repeats_from_completion(note) or not note.due_date:
        return None
    if _all_done(note.content) is not True:
        return None
    zone_name = valid_zone(getattr(note, "due_tz", None)) or owner_zone(db, getattr(note, "owner", None))
    moment = now or datetime.now(timezone.utc)
    nxt = advance_from_completion(note.due_date, note.repeat, zone_name, moment)
    if not nxt:
        return None
    from core.note_completions import record_completion
    from core.notes_markdown import parse_task_lines, reset_tasks
    finished_due = note.due_date
    record_completion(
        db, note,
        tasks=parse_task_lines(note.content),
        due_date=finished_due,
        next_due_date=nxt,
        due_tz=zone_name,
        completed_by=by,
        now=moment.astimezone(timezone.utc).replace(tzinfo=None),
        settings=settings,
    )
    note.content = reset_tasks(note.content)
    note.due_date = nxt
    note.due_tz = zone_name
    return nxt

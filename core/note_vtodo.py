"""Read-only iCalendar (VTODO) view of an owner's notes that have a due date.

Each note becomes one VTODO with a stable UID, its title, its text as plain
words, ``DUE`` in the note's zone (``due_tz``, else the owner's), ``STATUS``
from its tasks, a ``VALARM`` at the due time and, where the note's repeat rule
has an exact RFC 5545 equivalent, an ``RRULE``. CalDAV-capable task apps
(Thunderbird, Tasks.org, Apple Reminders) can subscribe to it; nothing they
change comes back.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterable, Optional

from core.note_reminders import (
    _js_day,
    _read_wall,
    _zone,
    normalize_repeat,
    parse_due,
    repeats_from_completion,
    valid_zone,
)

logger = logging.getLogger(__name__)

PRODID = "-//Odysseus//Notes//EN"
UID_DOMAIN = "notes.odysseus"
# A security guard, not a format limit: an export of many long notes stays
# a reasonable size, and a note's whole body is not copied to every client.
DESCRIPTION_MAX_CHARS = 4000
SUMMARY_MAX_CHARS = 255

_BYDAY = ("SU", "MO", "TU", "WE", "TH", "FR", "SA")  # JavaScript getDay() order


def repeat_to_rrule(repeat: Optional[str], wall: datetime) -> Optional[str]:
    """The RRULE text for a note repeat rule, or None when none is exact.

    ``wall`` is the due date's wall-clock time (it gives legacy bare values
    their parameters, as the server's advance does). Every rule of
    ``core.note_reminders._step`` translates, except a yearly rule due on
    29 February, which the server moves to 1 March in common years.
    """
    norm = normalize_repeat(repeat, wall)
    if norm == "none":
        return None
    if norm == "daily":
        return "FREQ=DAILY"
    if norm == "yearly":
        return None if (wall.month, wall.day) == (2, 29) else "FREQ=YEARLY"
    parts = norm.split(":")
    try:
        if parts[0] == "weekly" and len(parts) == 2:
            return f"FREQ=WEEKLY;BYDAY={_BYDAY[int(parts[1])]}"
        if parts[0] == "monthly" and parts[1] == "day" and len(parts) == 3:
            day = int(parts[2])
            if not 1 <= day <= 31:
                return None
            if day <= 28:
                return f"FREQ=MONTHLY;BYMONTHDAY={day}"
            if day == 31:
                return "FREQ=MONTHLY;BYMONTHDAY=-1"
            # The server clamps day 29/30 to a shorter month's last day: the
            # latest of 28..day that the month has.
            days = ",".join(str(d) for d in range(28, day + 1))
            return f"FREQ=MONTHLY;BYMONTHDAY={days};BYSETPOS=-1"
        if parts[0] == "monthly" and parts[1] == "nth" and len(parts) == 4:
            n, wd = int(parts[2]), _BYDAY[int(parts[3])]
            if 1 <= n <= 4:
                return f"FREQ=MONTHLY;BYDAY={n}{wd}"
            if n == 5:
                # A month without a 5th such weekday falls back a week: the last one.
                return f"FREQ=MONTHLY;BYDAY=-1{wd}"
            return None
        if parts[0] == "monthly" and parts[1] == "last" and len(parts) == 3:
            return f"FREQ=MONTHLY;BYDAY=-1{_BYDAY[int(parts[2])]}"
    except (IndexError, ValueError):
        return None
    return None


def _tasks_done(content: Optional[str]) -> bool:
    from core.notes_markdown import parse_task_lines
    tasks = parse_task_lines(content)
    return bool(tasks) and all(t["done"] for t in tasks)


def _cap(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def note_vtodo(note, zone_name: Optional[str], now: datetime):
    """One note as a VTODO, or None when its due date cannot be read."""
    from icalendar import Alarm, Todo
    from icalendar.prop import vRecur
    from zoneinfo import ZoneInfo
    from core.notes_markdown import effective_content, reminder_text

    zone_name = valid_zone(zone_name)
    instant = parse_due(note.due_date, zone_name)
    if instant is None:
        return None
    content = effective_content(note.content, note.items, getattr(note, "image_url", None))
    date_only = "T" not in (note.due_date or "")

    todo = Todo()
    todo.add("uid", f"{note.id}@{UID_DOMAIN}")
    todo.add("dtstamp", now)
    if note.created_at:
        todo.add("created", note.created_at.replace(tzinfo=timezone.utc))
    if note.updated_at:
        todo.add("last-modified", note.updated_at.replace(tzinfo=timezone.utc))
    todo.add("summary", _cap(note.title or "", SUMMARY_MAX_CHARS) or "Reminder")
    description = _cap(reminder_text(content), DESCRIPTION_MAX_CHARS)
    if description:
        todo.add("description", description)

    if date_only:
        wall = _read_wall(note.due_date, _zone(zone_name))
        due_value = wall.date() if wall else instant.date()
    elif zone_name:
        due_value = instant.astimezone(ZoneInfo(zone_name))
    else:
        # No known zone (the server's own): an exact instant, in UTC.
        due_value = instant
    todo.add("due", due_value)

    rule = None
    # A rule is exact in wall-clock terms, so it needs the zone the server
    # steps in; repeat-from-completion has no RFC 5545 form.
    if not repeats_from_completion(note) and (zone_name or date_only):
        wall = _read_wall(note.due_date, _zone(zone_name))
        if wall is not None:
            rule = repeat_to_rrule(getattr(note, "repeat", None), wall)
    if rule:
        # RFC 5545 anchors recurrence on DTSTART; it is the first due date.
        todo.add("dtstart", due_value)
        todo.add("rrule", vRecur.from_ical(rule))

    done = _tasks_done(content)
    todo.add("status", "COMPLETED" if done else "NEEDS-ACTION")
    if done:
        todo.add("percent-complete", 100)

    alarm = Alarm()
    alarm.add("action", "DISPLAY")
    alarm.add("description", _cap(note.title or "", SUMMARY_MAX_CHARS) or "Reminder")
    alarm.add("trigger", timedelta(0), parameters={"RELATED": "END"})
    todo.add_component(alarm)
    return todo


def notes_calendar_text(notes: Iterable, zone_for: Callable[[object], Optional[str]],
                        now: Optional[datetime] = None) -> str:
    """An iCalendar document with one VTODO per note and the VTIMEZONEs they use."""
    from icalendar import Calendar
    from icalendar.prop import vText

    now = now or datetime.now(timezone.utc)
    cal = Calendar()
    cal.add("prodid", PRODID)
    cal.add("version", "2.0")
    cal.add("x-wr-calname", vText("Notes"))
    for note in notes:
        try:
            todo = note_vtodo(note, zone_for(note), now)
        except Exception:
            logger.warning("VTODO export: skipping note %s", getattr(note, "id", "?"), exc_info=True)
            continue
        if todo is not None:
            cal.add_component(todo)
    try:
        # Same as the calendar's ICS export.
        cal.add_missing_timezones()
    except Exception as exc:
        logger.warning("VTODO export: could not add VTIMEZONE: %s", exc)
    return cal.to_ical().decode("utf-8")

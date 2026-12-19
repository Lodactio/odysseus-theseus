"""VALARM ↔ ``reminder_minutes`` mapping for calendar events.

Theseus models one reminder per event: "N minutes before the start". It is
delivered as a Note reminder (``routes/calendar_routes.py``). The iCalendar
object of a pulled or imported event can carry any number of ``VALARM``
components; this module maps exactly one of them to ``reminder_minutes`` and
leaves every other alarm untouched in the stored object.

Which alarm maps (``mapped_alarm``):

* the alarm Theseus wrote, marked with ``X-ODYSSEUS-REMINDER``, when there is
  one, so a value written here reads back unchanged;
* otherwise the earliest ``DISPLAY``/``AUDIO`` alarm whose ``TRIGGER`` is a
  duration relative to the start (``RELATED=START``, the default) and not
  after it. Ties keep the first in document order.

Absolute triggers (``TRIGGER;VALUE=DATE-TIME``), ``RELATED=END`` triggers,
triggers after the start and other actions (``EMAIL``) never map, and are
never changed or removed.

Writing (``set_reminder``) updates the mapped alarm in place and marks it as
Theseus's, adds one marked alarm when none maps, and removes the mapped alarm
when the reminder is cleared. Only the series master's alarms are read or
written; overrides keep theirs.
"""

from __future__ import annotations

from datetime import timedelta

MANAGED_MARK = "X-ODYSSEUS-REMINDER"
_MAPPED_ACTIONS = {"DISPLAY", "AUDIO"}


def _alarms(comp) -> list:
    return [c for c in getattr(comp, "subcomponents", []) if getattr(c, "name", "") == "VALARM"]


def _is_managed(alarm) -> bool:
    return str(alarm.get(MANAGED_MARK, "")).strip().upper() in {"1", "TRUE", "YES"}


def alarm_minutes(alarm) -> int | None:
    """Minutes before the start that ``alarm`` fires, or None when it does
    not map (absolute, end-relative, after the start, or not DISPLAY/AUDIO)."""
    action = str(alarm.get("ACTION", "DISPLAY")).strip().upper()
    if action not in _MAPPED_ACTIONS:
        return None
    trigger = alarm.get("TRIGGER")
    if trigger is None:
        return None
    related = str(getattr(trigger, "params", {}).get("RELATED", "START")).strip().upper()
    if related != "START":
        return None
    value = getattr(trigger, "dt", None)
    if not isinstance(value, timedelta) or value > timedelta(0):
        return None
    return int(round(-value.total_seconds() / 60))


def mapped_alarm(comp):
    """``(alarm, minutes)`` for the alarm that maps to ``reminder_minutes``,
    or ``(None, None)``."""
    if comp is None:
        return None, None
    candidates = []
    for alarm in _alarms(comp):
        minutes = alarm_minutes(alarm)
        if minutes is None:
            continue
        if _is_managed(alarm):
            return alarm, minutes
        candidates.append((alarm, minutes))
    if not candidates:
        return None, None
    # Earliest alarm wins; max() keeps the first of equal values.
    return max(candidates, key=lambda pair: pair[1])


def reminder_minutes(comp) -> int | None:
    """The ``reminder_minutes`` value ``comp``'s alarms map to."""
    return mapped_alarm(comp)[1]


def raw_reminder_minutes(raw, uid: str) -> int | None:
    """``reminder_minutes`` of the series master in a stored iCalendar text."""
    from src import calendar_ical

    cal = calendar_ical.parse(raw)
    if cal is None:
        return None
    return reminder_minutes(calendar_ical.master_vevent(calendar_ical.uid_vevents(cal, uid)))


def set_reminder(comp, minutes, description: str = "") -> bool:
    """Make ``comp``'s mapped alarm fire ``minutes`` before the start, add one
    when none maps, or remove it when ``minutes`` is None. Other alarms are
    left as they are. Returns True when ``comp`` changed."""
    alarm, current = mapped_alarm(comp)
    if minutes is None:
        if alarm is None:
            return False
        comp.subcomponents.remove(alarm)
        return True
    minutes = max(0, int(minutes))
    if alarm is not None and current == minutes and _is_managed(alarm):
        return False
    if alarm is None:
        from icalendar import Alarm

        alarm = Alarm()
        alarm.add("action", "DISPLAY")
        alarm.add("description", description or "Reminder")
        comp.add_component(alarm)
    alarm.pop("TRIGGER", None)
    alarm.add("trigger", -timedelta(minutes=minutes))
    alarm.pop(MANAGED_MARK, None)
    alarm.add(MANAGED_MARK, "TRUE")
    return True

"""RFC 5545 recurrence rules for scheduled tasks (``schedule == "rrule"``).

A rule task keeps its rule text in ``ScheduledTask.cron_expression`` (the
column holds the schedule's rule text for both rule kinds, so every existing
``compute_next_run(..., cron_expression=task.cron_expression)`` call site
evaluates it without change). The text is a floating ``DTSTART`` plus one
``RRULE`` line, for example::

    DTSTART:20261221T083000
    RRULE:FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,WE;COUNT=6

``DTSTART`` is a wall clock in the task's zone (``ScheduledTask.timezone``);
it anchors ``INTERVAL`` and ``COUNT`` and gives the time of day. A rule with
no zone is read as a UTC wall clock, like the legacy daily/weekly paths.
Rules are evaluated with ``dateutil.rrule`` (already a dependency).
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone, tzinfo

# Security guards, not model or hardware limits: a stored rule is bounded so a
# client cannot make every scheduler tick parse a huge string.
MAX_RULE_CHARS = 1000
MAX_PREVIEW_RUNS = 25
# dateutil walks a rule period by period from DTSTART, so rules finer than an
# hour could hold a scheduler tick for minutes. Cron covers those schedules.
_TOO_FREQUENT = ("SECONDLY", "MINUTELY")
_MAX_MONTH_DAYS = {2: 29, 4: 30, 6: 30, 9: 30, 11: 30}
_ALLOWED_FREQ = ("HOURLY", "DAILY", "WEEKLY", "MONTHLY", "YEARLY")
_DTSTART_RE = re.compile(r"^DTSTART:(\d{8}T\d{6})$")

logger = logging.getLogger(__name__)


class RuleError(ValueError):
    """A rule the scheduler cannot run, with a message fit for the form."""


def _split(text: str) -> tuple[datetime | None, str, str | None]:
    """(DTSTART, rule, problem); the first two only count when problem is None."""
    lines = [ln.strip() for ln in str(text or "").replace("\r", "").split("\n") if ln.strip()]
    dtstart = None
    rule = None
    for line in lines:
        upper = line.upper()
        if upper.startswith("DTSTART"):
            match = _DTSTART_RE.match(upper)
            if not match:
                return None, "", "DTSTART must be a local date-time such as DTSTART:20261221T083000 (no TZID; the task's time zone applies)"
            if dtstart is not None:
                return None, "", "Only one DTSTART line is allowed"
            try:
                dtstart = datetime.strptime(match.group(1), "%Y%m%dT%H%M%S")
            except ValueError:
                return None, "", "DTSTART is not a real date and time"
        elif upper.startswith("RRULE:") or upper.startswith("FREQ="):
            if rule is not None:
                return None, "", "Only one RRULE line is allowed"
            rule = upper[6:] if upper.startswith("RRULE:") else upper
        else:
            return None, "", f"Unsupported line: {line[:40]}"
    if not rule:
        return None, "", "RRULE is required"
    return dtstart, rule, None


def _impossible_date(parts: dict) -> str | None:
    """The problem with month/day pairs no calendar has (30 February), if any.

    dateutil would search every period up to the year 9999 for one.
    """
    try:
        months = [int(v) for v in parts.get("BYMONTH", "").split(",") if v]
        days = [int(v) for v in parts.get("BYMONTHDAY", "").split(",") if v]
    except ValueError:
        return None  # not numbers: dateutil reports it
    if months and days and not any(abs(d) <= _MAX_MONTH_DAYS.get(m, 31) for m in months for d in days):
        return "That month never has that day"
    return None


def _read_rule(text: str, default_start: datetime | None = None):
    """(rrule, None), or (None, message) for a rule the scheduler cannot run.

    Messages are our own text: they reach the task form, so a library's
    exception text never becomes one.
    """
    if not text or not str(text).strip():
        return None, "Recurrence rule is required"
    if len(str(text)) > MAX_RULE_CHARS:
        return None, f"Recurrence rule is longer than {MAX_RULE_CHARS} characters"
    dtstart, rule, problem = _split(text)
    if problem:
        return None, problem
    parts = {}
    for piece in rule.split(";"):
        if not piece:
            continue
        key, _, value = piece.partition("=")
        parts[key] = value
    freq = parts.get("FREQ")
    if freq in _TOO_FREQUENT or "BYSECOND" in parts:
        return None, "Rules that repeat more often than hourly are not supported; use a cron schedule instead"
    if freq not in _ALLOWED_FREQ:
        return None, "FREQ must be one of " + ", ".join(_ALLOWED_FREQ)
    if "COUNT" in parts and "UNTIL" in parts:
        return None, "Use COUNT or UNTIL, not both"
    until = parts.get("UNTIL", "")
    if until.endswith("Z") or "TZID" in rule:
        return None, "UNTIL must be a local date or date-time (no Z); the task's time zone applies"
    if "COUNT" in parts:
        try:
            if int(parts["COUNT"]) < 1:
                raise ValueError
        except ValueError:
            return None, "COUNT must be a whole number of at least 1"
    if "INTERVAL" in parts:
        try:
            if int(parts["INTERVAL"]) < 1:
                raise ValueError
        except ValueError:
            return None, "INTERVAL must be a whole number of at least 1"
    problem = _impossible_date(parts)
    if problem:
        return None, problem
    from dateutil.rrule import rrulestr
    start = dtstart or (default_start or datetime(2000, 1, 1)).replace(second=0, microsecond=0)
    try:
        return rrulestr(rule, dtstart=start), None
    except (ValueError, TypeError):
        logger.debug("dateutil rejected a recurrence rule", exc_info=True)
        return None, "Invalid recurrence rule: check its BYDAY, BYMONTH, BYMONTHDAY, BYSETPOS and UNTIL values"


def parse_task_rrule(text: str, *, default_start: datetime | None = None):
    """Parse rule text into a ``dateutil.rrule.rrule`` with a naive DTSTART.

    Raises :class:`RuleError` with a readable message when the rule is empty,
    too long, too frequent, has a zone of its own, or dateutil rejects it.
    """
    rule, problem = _read_rule(text, default_start)
    if problem:
        raise RuleError(problem)
    return rule


def rrule_error(text: str) -> str | None:
    """The message for an invalid rule, or None when it is valid."""
    return _read_rule(text)[1]


def cron_error(expression: str) -> str | None:
    """The message for an invalid 5-field cron expression, or None."""
    fields = (expression or "").split()
    if not fields:
        return "Cron expression is required"
    if len(fields) != 5:
        return f"Cron needs 5 fields (minute hour day month weekday); got {len(fields)}"
    try:
        from croniter import croniter
        croniter(expression)
    except Exception:  # croniter raises several of its own error types
        logger.debug("croniter rejected an expression", exc_info=True)
        return "Invalid cron expression: a field is out of range or not understood"
    return None


def _localize(wall: datetime, zone: tzinfo | None) -> datetime:
    """Naive UTC for a wall clock in ``zone``.

    A wall clock that does not exist (spring-forward gap) moves forward to the
    first valid instant; an ambiguous one (fall-back) takes the earlier
    instant (``fold=0``), as APScheduler does.
    """
    if zone is None:
        return wall
    aware = wall.replace(tzinfo=zone, fold=0)
    utc = aware.astimezone(timezone.utc)
    if utc.astimezone(zone).replace(tzinfo=None) != wall:
        # Nonexistent: zoneinfo maps it using the offset before the gap, which
        # lands after the gap; snap to the first instant after the jump.
        probe = (wall - timedelta(hours=3)).replace(tzinfo=zone)
        probe_utc = probe.astimezone(timezone.utc)
        step = timedelta(minutes=1)
        while probe_utc.astimezone(zone).replace(tzinfo=None) < wall:
            probe_utc += step
        utc = probe_utc
    return utc.replace(tzinfo=None)


def _near(rule, after: datetime):
    """An hourly rule re-anchored shortly before ``after``, in phase with its
    interval, so an old task does not replay every hour since its DTSTART.
    Rules with COUNT must be walked from the start."""
    from dateutil.rrule import HOURLY
    if rule._freq != HOURLY or rule._count is not None:
        return rule
    hours = int((after - rule._dtstart).total_seconds() // 3600) - 48  # 48 h covers any zone offset
    steps = hours // rule._interval
    if steps <= 0:
        return rule
    return rule.replace(dtstart=rule._dtstart + timedelta(hours=steps * rule._interval))


def next_rrule_run(text: str, after_utc: datetime, zone: tzinfo | None) -> datetime | None:
    """First occurrence strictly after ``after_utc`` (naive UTC), as naive UTC."""
    rule = parse_task_rrule(text, default_start=after_utc)
    if after_utc.tzinfo is not None:
        after_utc = after_utc.astimezone(timezone.utc).replace(tzinfo=None)
    rule = _near(rule, after_utc)
    if zone is None:
        return rule.after(after_utc)
    after_local = after_utc.replace(tzinfo=timezone.utc).astimezone(zone).replace(tzinfo=None)
    # Step back an hour so a wall clock in a fall-back fold is not skipped,
    # then take the first occurrence whose UTC instant is after ``after_utc``.
    cursor = after_local - timedelta(hours=1)
    for _ in range(64):
        wall = rule.after(cursor)
        if wall is None:
            return None
        utc = _localize(wall, zone)
        if utc > after_utc:
            return utc
        cursor = wall
    return None

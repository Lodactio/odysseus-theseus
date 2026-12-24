"""Stored iCalendar for calendar series: expansion and occurrence overrides.

A recurring ``CalendarEvent`` row keeps the series master in its columns and,
in ``ical_raw``, the iCalendar object it came from (a CalDAV pull or an ICS
import) with its ``RECURRENCE-ID`` overrides. Overrides are not rows of their
own: that would need a second row per UID, and the UID is the primary key.

Expansion builds the master VEVENT from the columns, because local edits of
the series live there, takes ``EXDATE``/``RDATE`` and the overrides from the
stored object, and lets ``recurring-ical-events`` apply RFC 5545.

Dragging or resizing one occurrence in Theseus writes an override VEVENT into
``ical_raw``. On a CalDAV calendar the override carries ``X-ODYSSEUS-LOCAL-EDIT``
until write-back has pushed it, so the push can tell it from the server's own
overrides and the next pull does not mistake it for server data.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache

logger = logging.getLogger(__name__)

LOCAL_EDIT = "X-ODYSSEUS-LOCAL-EDIT"
PRODID = "-//Odysseus//Calendar//EN"

# Properties an override must not copy from the master.
_SERIES_ONLY = {
    "RRULE", "RDATE", "EXDATE", "EXRULE", "DTSTART", "DTEND", "DURATION",
    "RECURRENCE-ID", "DTSTAMP", LOCAL_EDIT,
}
# Master properties taken from the stored object at expansion time. The
# columns do not model them, so they only exist there.
_STORED_MASTER_PROPS = ("EXDATE", "RDATE")


def to_naive(value):
    """``(naive datetime, all_day)`` in the form the event columns store:
    UTC for zoned values, unchanged for floating ones, midnight for dates."""
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            return value.astimezone(timezone.utc).replace(tzinfo=None), False
        return value, False
    return datetime(value.year, value.month, value.day), True


def occurrence_key(value: datetime, all_day: bool) -> str:
    """The suffix of a compound occurrence uid (``{uid}::{key}``)."""
    return value.strftime("%Y-%m-%d") if all_day else value.strftime("%Y-%m-%dT%H:%M")


def row_fields(ev) -> dict:
    """The columns of a CalendarEvent row (or a test stand-in) as a dict."""
    return {
        "uid": ev.uid,
        "summary": getattr(ev, "summary", "") or "",
        "description": getattr(ev, "description", "") or "",
        "location": getattr(ev, "location", "") or "",
        "dtstart": ev.dtstart,
        "dtend": ev.dtend,
        "all_day": bool(getattr(ev, "all_day", False)),
        "is_utc": bool(getattr(ev, "is_utc", False)),
        "tzid": getattr(ev, "tzid", None),
        "rrule": getattr(ev, "rrule", "") or "",
    }


def ical_times(fields: dict):
    """DTSTART/DTEND values for ``fields`` as icalendar should write them."""
    from src.caldav_writeback import _ical_times
    return _ical_times(fields)


def parse(raw):
    if not raw:
        return None
    from icalendar import Calendar
    try:
        return Calendar.from_ical(raw)
    except Exception:
        logger.debug("Stored iCalendar could not be parsed", exc_info=True)
        return None


def uid_vevents(cal, uid: str) -> list:
    """VEVENTs of ``uid``; every VEVENT when none carries it (a stored object
    whose UID differs from the row's)."""
    comps = [c for c in cal.walk() if c.name == "VEVENT"]
    same = [c for c in comps if str(c.get("uid", "")) == uid]
    return same or comps


def master_vevent(comps):
    """The series master: the VEVENT without RECURRENCE-ID, else the last
    one. The CalDAV pull stores this component's values in the row."""
    for comp in comps:
        if comp.get("recurrence-id") is None:
            return comp
    return comps[-1] if comps else None


def row_vevents(cal) -> list:
    """One VEVENT per UID of a pulled object: the one whose values become the
    row (see ``master_vevent``). VEVENTs without a UID stand alone."""
    groups: dict = {}
    loose = []
    for comp in cal.walk():
        if comp.name != "VEVENT":
            continue
        uid = str(comp.get("uid", ""))
        if uid:
            groups.setdefault(uid, []).append(comp)
        else:
            loose.append(comp)
    return [master_vevent(comps) for comps in groups.values()] + loose


def group_vevents(cal) -> list:
    """``[(row_component, overrides)]`` for an imported file.

    A master with an RRULE takes the overrides of its UID; anything else
    (no UID, no master, a non-recurring master, a duplicate master) stays a
    component of its own, as import treated every VEVENT before."""
    order, by_uid = [], {}
    for comp in cal.walk():
        if comp.name != "VEVENT":
            continue
        uid = str(comp.get("uid", ""))
        if not uid:
            order.append(("", [comp]))
            continue
        if uid not in by_uid:
            by_uid[uid] = []
            order.append((uid, by_uid[uid]))
        by_uid[uid].append(comp)
    out = []
    for uid, comps in order:
        if not uid:
            out.append((comps[0], []))
            continue
        masters = [c for c in comps if c.get("recurrence-id") is None]
        master = masters[0] if masters else None
        if master is None or master.get("rrule") is None:
            out.extend((c, []) for c in comps)
            continue
        overrides = [c for c in comps if c.get("recurrence-id") is not None]
        out.append((master, overrides))
        out.extend((c, []) for c in masters[1:])
    return out


def series_text(uid: str, master, overrides, timezones=()) -> str | None:
    """iCalendar text to store for an imported series, or None when the
    columns already say everything (no overrides, EXDATE, RDATE or VALARM;
    alarms other than the reminder exist only here)."""
    if (
        not overrides
        and not any(master.get(p) is not None for p in _STORED_MASTER_PROPS)
        and not master.walk("VALARM")
    ):
        return None
    from icalendar import Calendar, Event
    from icalendar.prop import vText
    cal = Calendar()
    cal.add("prodid", PRODID)
    cal.add("version", "2.0")
    for tz in timezones:
        cal.add_component(tz)
    for comp in (master, *overrides):
        copy = Event.from_ical(comp.to_ical())
        copy["UID"] = vText(uid)
        cal.add_component(copy)
    return cal.to_ical().decode("utf-8")


@lru_cache(maxsize=512)
def _stored_parts(raw: str, uid: str):
    """``(master properties, overrides)`` kept in a stored object. Cached by
    text: list_events expands every recurring row on each request."""
    cal = parse(raw)
    if cal is None:
        return (), ()
    comps = uid_vevents(cal, uid)
    master = next((c for c in comps if c.get("recurrence-id") is None), None)
    props = tuple(
        (name, master[name]) for name in _STORED_MASTER_PROPS
        if master is not None and name in master
    )
    overrides = tuple(c for c in comps if c.get("recurrence-id") is not None)
    return props, overrides


def stored_overrides(raw, uid: str) -> tuple:
    return _stored_parts(raw, uid)[1] if raw else ()


def master_component(fields: dict, *, with_rrule: bool = True):
    """A VEVENT for the series master built from the columns."""
    from icalendar import Event
    from icalendar.prop import vRecur
    ve = Event()
    ve.add("uid", fields["uid"])
    start, end = ical_times(fields)
    ve.add("dtstart", start)
    ve.add("dtend", end)
    if with_rrule and fields.get("rrule"):
        ve.add("rrule", vRecur.from_ical(fields["rrule"]))
    return ve


def series_calendar(fields: dict, raw=None, *, use_stored: bool = True):
    from icalendar import Calendar
    cal = Calendar()
    cal.add("prodid", PRODID)
    cal.add("version", "2.0")
    master = master_component(fields)
    if use_stored and raw:
        props, overrides = _stored_parts(raw, fields["uid"])
        for name, value in props:
            master[name] = value
    else:
        overrides = ()
    cal.add_component(master)
    for comp in overrides:
        cal.add_component(comp)
    return cal


@dataclass
class Occurrence:
    start: datetime          # naive, as the columns store it
    end: datetime
    key: str                 # compound-uid suffix, from RECURRENCE-ID
    recurrence_id: object    # RECURRENCE-ID value as the series writes it
    aware: bool              # the occurrence's times are UTC instants
    override: object = None  # the override VEVENT, when this one is modified


def _occurrence_end(comp, start_value, default: timedelta):
    end_p = comp.get("dtend")
    if end_p is not None:
        return end_p.dt
    dur = comp.get("duration")
    if dur is not None:
        return start_value + dur.dt
    return start_value + default


def expand(fields: dict, raw, start: datetime, end: datetime, limit: int):
    """Occurrences of the series overlapping ``[start, end)`` (naive, in the
    column form) as ``(occurrences, truncated)``. Raises when the RRULE
    cannot be expanded."""
    import recurring_ical_events

    try:
        cal = series_calendar(fields, raw)
        query = recurring_ical_events.of(cal)
        return _collect(query, fields, raw, start, end, limit)
    except Exception:
        if not raw:
            raise
        # A stored EXDATE/RDATE/override the library rejects must not hide
        # the whole series: expand the columns alone.
        logger.warning("Stored overrides of %s could not be expanded; using the series rule only",
                       fields.get("uid"), exc_info=True)
        cal = series_calendar(fields, raw, use_stored=False)
        return _collect(recurring_ical_events.of(cal), fields, None, start, end, limit)


def _collect(query, fields, raw, start, end, limit):
    all_day = bool(fields.get("all_day"))
    duration = fields["dtend"] - fields["dtstart"]
    # The library reads a naive bound in each event's own zone; a day of
    # slack on both sides covers any UTC offset, and the exact window test
    # below runs on the column form.
    slack = timedelta(days=1)
    override_keys = {}
    for comp in stored_overrides(raw, fields["uid"]):
        rid, rid_all_day = to_naive(comp["RECURRENCE-ID"].dt)
        override_keys[occurrence_key(rid, rid_all_day or all_day)] = comp
    results, truncated = [], False
    for occ in query.after(start - duration - slack):
        start_value = occ["DTSTART"].dt
        occ_start, _ = to_naive(start_value)
        if occ_start >= end + slack:
            break
        occ_end, _ = to_naive(_occurrence_end(occ, start_value, duration))
        if occ_start >= end or occ_end <= start:
            continue
        if str(occ.get("status", "")).upper() == "CANCELLED":
            continue
        rid_p = occ.get("recurrence-id")
        rid_value = rid_p.dt if rid_p is not None else start_value
        rid_naive, rid_all_day = to_naive(rid_value)
        key = occurrence_key(rid_naive, rid_all_day or all_day)
        if len(results) >= limit:
            truncated = True
            break
        results.append(Occurrence(
            start=occ_start, end=occ_end, key=key, recurrence_id=rid_value,
            aware=isinstance(start_value, datetime) and start_value.tzinfo is not None,
            override=override_keys.get(key),
        ))
    return results, truncated


def find_occurrence(fields: dict, raw, key: str):
    """The occurrence whose compound-uid suffix is ``key``, or None."""
    try:
        if fields.get("all_day"):
            day = datetime.strptime(key[:10], "%Y-%m-%d")
        else:
            day = datetime.strptime(key[:16], "%Y-%m-%dT%H:%M")
    except ValueError:
        return None
    candidates = [o for o in _scan_near(fields, raw, day) if o.key == key]
    return candidates[0] if candidates else None


def _scan_near(fields, raw, day):
    # An override may have moved far from its RECURRENCE-ID, so look it up
    # directly before scanning the rule around the original start.
    props, overrides = _stored_parts(raw, fields["uid"]) if raw else ((), ())
    all_day = bool(fields.get("all_day"))
    found = []
    for comp in overrides:
        rid_value = comp["RECURRENCE-ID"].dt
        rid_naive, rid_all_day = to_naive(rid_value)
        if occurrence_key(rid_naive, rid_all_day or all_day) != occurrence_key(day, all_day):
            continue
        start_value = comp["DTSTART"].dt
        occ_start, _ = to_naive(start_value)
        occ_end, _ = to_naive(_occurrence_end(comp, start_value, fields["dtend"] - fields["dtstart"]))
        found.append(Occurrence(
            start=occ_start, end=occ_end, key=occurrence_key(rid_naive, rid_all_day or all_day),
            recurrence_id=rid_value,
            aware=isinstance(start_value, datetime) and start_value.tzinfo is not None,
            override=comp,
        ))
    if found:
        return found
    window = timedelta(days=1)
    occurrences, _ = expand(fields, raw, day - window, day + window * 2, limit=64)
    return occurrences


def _new_calendar():
    from icalendar import Calendar
    cal = Calendar()
    cal.add("prodid", PRODID)
    cal.add("version", "2.0")
    return cal


def _same_rid(comp, rid_value, all_day: bool) -> bool:
    rid_p = comp.get("recurrence-id")
    if rid_p is None:
        return False
    a, a_all_day = to_naive(rid_p.dt)
    b, b_all_day = to_naive(rid_value)
    return occurrence_key(a, a_all_day or all_day) == occurrence_key(b, b_all_day or all_day)


def upsert_override(raw, fields: dict, occurrence: Occurrence, *, dtstart: datetime,
                    dtend: datetime, is_utc: bool, text: dict, mark: bool) -> str:
    """Return ``raw`` with an override VEVENT for ``occurrence`` moved to
    ``dtstart``/``dtend`` (naive, column form; UTC when ``is_utc``).

    ``text`` holds optional summary/description/location for the
    occurrence. A new override copies the stored master's properties (so
    attendees, categories and the like stay) and the series' own text."""
    from icalendar import Event
    cal = parse(raw) or _new_calendar()
    uid = fields["uid"]
    all_day = bool(fields.get("all_day"))
    comps = [c for c in cal.walk() if c.name == "VEVENT" and str(c.get("uid", "")) == uid]
    target = next((c for c in comps if _same_rid(c, occurrence.recurrence_id, all_day)), None)
    if target is None:
        target = Event()
        stored_master = next((c for c in comps if c.get("recurrence-id") is None), None)
        if stored_master is not None:
            for name, value in stored_master.property_items(recursive=False):
                if name in ("BEGIN", "END") or name in _SERIES_ONLY:
                    continue
                target.add(name, value, encode=0)
            for sub in stored_master.subcomponents:
                target.add_component(sub)
        for name in ("UID", "SUMMARY", "DESCRIPTION", "LOCATION"):
            target.pop(name, None)
        target.add("uid", uid)
        target.add("recurrence-id", occurrence.recurrence_id)
        target.add("summary", fields.get("summary") or "")
        for name in ("description", "location"):
            if fields.get(name):
                target.add(name, fields[name])
        cal.add_component(target)
    for name, value in text.items():
        if value is None:
            continue
        target.pop(name, None)
        if value or name == "summary":
            target.add(name, value)
    times = dict(fields, dtstart=dtstart, dtend=dtend, is_utc=is_utc if not all_day else False)
    start_v, end_v = ical_times(times)
    for name in ("dtstart", "dtend", "duration", "dtstamp"):
        target.pop(name, None)
    target.add("dtstart", start_v)
    target.add("dtend", end_v)
    target.add("dtstamp", datetime.now(timezone.utc))
    target.pop(LOCAL_EDIT, None)
    if mark:
        target.add(LOCAL_EDIT, "TRUE")
    if isinstance(start_v, datetime) and start_v.tzinfo not in (None, timezone.utc):
        try:
            cal.add_missing_timezones()
        except Exception:
            logger.debug("Could not add VTIMEZONE for an override", exc_info=True)
    return cal.to_ical().decode("utf-8")


def is_local_edit(comp) -> bool:
    return str(comp.get(LOCAL_EDIT, "")).upper() == "TRUE"


def split_local_edits(raw, uid: str):
    """``(base_raw, local_overrides)``: the stored server copy without the
    overrides edited here, and those overrides as VEVENT text. ``base_raw``
    is None when nothing of the server copy is left (a row pulled before raw
    storage that only holds local overrides)."""
    cal = parse(raw)
    if cal is None:
        return raw, []
    local = [c for c in cal.subcomponents if c.name == "VEVENT" and is_local_edit(c)]
    if not local:
        return raw, []
    cal.subcomponents = [c for c in cal.subcomponents if c not in local]
    texts = []
    for comp in local:
        comp.pop(LOCAL_EDIT, None)
        texts.append(comp.to_ical().decode("utf-8"))
    has_vevent = any(c.name == "VEVENT" for c in cal.subcomponents)
    return (cal.to_ical().decode("utf-8") if has_vevent else None), texts


def apply_local_overrides(cal, uid: str, override_texts) -> bool:
    """Put each local override into ``cal``, replacing a server override for
    the same RECURRENCE-ID. Returns True when anything was applied."""
    from icalendar import Event
    applied = False
    for text in override_texts or ():
        try:
            comp = Event.from_ical(text)
        except Exception:
            logger.warning("Skipping an unreadable local occurrence override of %s", uid)
            continue
        comp.pop(LOCAL_EDIT, None)
        rid_p = comp.get("recurrence-id")
        if rid_p is None:
            continue
        all_day = not isinstance(rid_p.dt, datetime)
        cal.subcomponents = [
            c for c in cal.subcomponents
            if not (c.name == "VEVENT" and str(c.get("uid", "")) == uid
                    and _same_rid(c, rid_p.dt, all_day))
        ]
        cal.add_component(comp)
        applied = True
    if applied:
        try:
            cal.add_missing_timezones()
        except Exception:
            logger.debug("Could not add VTIMEZONE for an override", exc_info=True)
    return applied


def keep_unpushed_edits(current_raw, written_raw, pushed, uid: str):
    """After a push, the raw text to store: the written copy plus any local
    override edited while the push was in flight. Returns ``(raw, unpushed)``."""
    cal = parse(current_raw)
    if cal is None:
        return written_raw, False
    pushed_set = set(pushed or ())
    late = []
    for comp in cal.walk():
        if comp.name != "VEVENT" or not is_local_edit(comp):
            continue
        probe = comp.copy()
        probe.pop(LOCAL_EDIT, None)
        if probe.to_ical().decode("utf-8") not in pushed_set:
            late.append(comp)
    if not late:
        return written_raw, False
    target = parse(written_raw) or _new_calendar()
    for comp in late:
        rid = comp["RECURRENCE-ID"].dt
        all_day = not isinstance(rid, datetime)
        target.subcomponents = [
            c for c in target.subcomponents
            if not (c.name == "VEVENT" and str(c.get("uid", "")) == uid and _same_rid(c, rid, all_day))
        ]
        target.add_component(comp)
    return target.to_ical().decode("utf-8"), True


def strip_local_marks(comp) -> None:
    comp.pop(LOCAL_EDIT, None)


# ── Splitting a series ("this and following") ──
#
# Like Nextcloud calendar-js (createRecurrenceException with thisAndAllFuture),
# a series is split without RANGE=THISANDFUTURE, which servers and clients
# support poorly: the original rule ends with UNTIL one second before the
# chosen occurrence and a new series with its own UID starts at it.


def _rrule_parts(rrule: str) -> list:
    parts = []
    for item in (rrule or "").strip().split(";"):
        if "=" not in item:
            continue
        name, value = item.split("=", 1)
        parts.append((name.strip().upper(), value.strip()))
    return parts


def _rrule_text(parts) -> str:
    return ";".join(f"{name}={value}" for name, value in parts)


def rrule_count(rrule: str):
    """The rule's COUNT as an int, or None."""
    for name, value in _rrule_parts(rrule):
        if name == "COUNT":
            try:
                return int(value)
            except ValueError:
                return None
    return None


def until_text(rid_start: datetime, *, all_day: bool, is_utc: bool) -> str:
    """UNTIL for a rule that must end just before ``rid_start`` (naive, in
    the column form). RFC 5545 wants UNTIL in DTSTART's value type: a DATE
    for all-day series, a UTC time for zoned or UTC series, else floating."""
    if all_day:
        return (rid_start - timedelta(days=1)).strftime("%Y%m%d")
    last = rid_start - timedelta(seconds=1)
    return last.strftime("%Y%m%dT%H%M%SZ") if is_utc else last.strftime("%Y%m%dT%H%M%S")


def end_rrule(rrule: str, until: str) -> str:
    """``rrule`` ending with ``until``; any COUNT or UNTIL is replaced."""
    parts = [(n, v) for n, v in _rrule_parts(rrule) if n not in ("COUNT", "UNTIL")]
    parts.append(("UNTIL", until))
    return _rrule_text(parts)


def with_count(rrule: str, count: int) -> str:
    """``rrule`` with COUNT set to ``count`` (in place of the old one)."""
    return _rrule_text(
        [(n, str(count)) if n == "COUNT" else (n, v) for n, v in _rrule_parts(rrule)]
    )


def same_rrule(a: str, b: str) -> bool:
    return sorted(_rrule_parts(a)) == sorted(_rrule_parts(b))


def occurrences_before(fields: dict, rid_value) -> int:
    """Rule instances (EXDATEs included, as COUNT counts them) of the series
    that start before ``rid_value``."""
    from dateutil.rrule import rrulestr

    start_v, _ = ical_times(fields)
    as_dt = lambda v: v if isinstance(v, datetime) else datetime(v.year, v.month, v.day)  # noqa: E731
    start_dt, limit = as_dt(start_v), as_dt(rid_value)
    if (start_dt.tzinfo is None) != (limit.tzinfo is None):
        # RECURRENCE-ID in another form than DTSTART: compare column forms.
        start_dt, limit = to_naive(start_dt)[0], to_naive(limit)[0]
    rule = rrulestr(fields["rrule"], dtstart=start_dt)
    return sum(1 for value in rule.between(start_dt, limit, inc=True) if value < limit)


def split_overrides(raw, uid: str, rid_start: datetime, all_day: bool):
    """``(raw, later)``: ``raw`` without the overrides of ``uid`` whose
    RECURRENCE-ID is at or after ``rid_start`` (naive, column form), and
    those overrides. Overrides past a series' end still show in clients
    (recurring-ical-events lists them too), so they must not stay."""
    cal = parse(raw)
    if cal is None:
        return raw, []
    later = []
    for comp in cal.subcomponents:
        if comp.name != "VEVENT" or str(comp.get("uid", "")) != uid:
            continue
        rid_p = comp.get("recurrence-id")
        if rid_p is None:
            continue
        rid, _ = to_naive(rid_p.dt)
        if rid >= rid_start or (all_day and rid.date() >= rid_start.date()):
            later.append(comp)
    if not later:
        return raw, []
    cal.subcomponents = [c for c in cal.subcomponents if c not in later]
    has_vevent = any(c.name == "VEVENT" for c in cal.subcomponents)
    return (cal.to_ical().decode("utf-8") if has_vevent else None), later


def stored_exdate_keys(raw, uid: str) -> list:
    """Occurrence keys of the EXDATEs the stored master carries (the server's
    skipped occurrences, which the columns do not model)."""
    cal = parse(raw)
    if cal is None:
        return []
    master = next((c for c in uid_vevents(cal, uid) if c.get("recurrence-id") is None), None)
    if master is None:
        return []
    from src.caldav_writeback import _exdate_keys
    return sorted(_exdate_keys(master))


def series_from_overrides(new_uid: str, overrides, *, mark: bool):
    """iCalendar text holding ``overrides`` re-keyed to ``new_uid`` (for the
    new series of a split), or None when there are none."""
    if not overrides:
        return None
    from icalendar import Event
    from icalendar.prop import vText
    cal = _new_calendar()
    for comp in overrides:
        copy = Event.from_ical(comp.to_ical())
        copy["UID"] = vText(new_uid)
        copy.pop(LOCAL_EDIT, None)
        if mark:
            copy.add(LOCAL_EDIT, "TRUE")
        cal.add_component(copy)
    try:
        cal.add_missing_timezones()
    except Exception:
        logger.debug("Could not add VTIMEZONE for split overrides", exc_info=True)
    return cal.to_ical().decode("utf-8")


def prune_overrides_after_until(cal, uid: str, master) -> bool:
    """Drop overrides of ``uid`` that start after the master's UNTIL. Used by
    write-back when a series was ended here, so the server copy does not keep
    orphaned occurrences. Returns True when anything was removed."""
    rule = master.get("rrule") if master is not None else None
    until = rule.get("UNTIL") if rule is not None else None
    if not until:
        return False
    until_naive, until_all_day = to_naive(until[0])
    if until_all_day:
        until_naive = until_naive + timedelta(days=1) - timedelta(microseconds=1)
    dead = []
    for comp in cal.subcomponents:
        if comp.name != "VEVENT" or str(comp.get("uid", "")) != uid:
            continue
        rid_p = comp.get("recurrence-id")
        if rid_p is None:
            continue
        rid, _ = to_naive(rid_p.dt)
        if rid > until_naive:
            dead.append(comp)
    if not dead:
        return False
    cal.subcomponents = [c for c in cal.subcomponents if c not in dead]
    return True


__all__ = [
    "LOCAL_EDIT", "Occurrence", "apply_local_overrides", "end_rrule", "expand",
    "find_occurrence", "group_vevents", "keep_unpushed_edits", "master_component",
    "master_vevent", "occurrence_key", "occurrences_before", "parse",
    "prune_overrides_after_until", "row_fields", "row_vevents", "rrule_count",
    "same_rrule", "series_calendar", "series_from_overrides", "series_text",
    "split_local_edits", "split_overrides", "stored_exdate_keys", "stored_overrides",
    "to_naive", "uid_vevents", "until_text", "upsert_override", "with_count",
]

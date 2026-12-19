"""Calendar event reminders through the shared reminder service.

The calendar owns its reminders: an event's `reminder_minutes` column (kept
in step with its VALARM, src/calendar_alarms.py) is the whole of it. No note
is written. On each scan this provider expands every event with a reminder
over the scan window, so each occurrence of a recurring event reminds, and
only the next one is ever pending; nothing is stored ahead of time.

Times: a timed event whose columns hold UTC (`is_utc`) is read as UTC. A
floating event, and every all-day event, is read in the owner's zone (their
assistant's time zone), else the server's.

The text is rendered when the reminder goes out ("Starts in 10 min (3:00
PM)"), not when it was set.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import List, Optional

from src.reminders.scheduler import Occurrence, Provider, owner_clause, register

logger = logging.getLogger(__name__)

SOURCE = "calendar"
# A reminder this many days before its event is the most the provider looks
# back for when it widens a scan window into event starts (a guard on the
# expansion window, not a model or hardware limit).
_MAX_LEAD_DAYS = 366


def _zone_for(db, owner: Optional[str], cache: dict):
    from core.note_reminders import _zone, owner_zone
    key = owner or ""
    if key not in cache:
        cache[key] = _zone(owner_zone(db, owner))
    return cache[key]


def _to_aware(naive: datetime, utc: bool, zone) -> datetime:
    if utc:
        return naive.replace(tzinfo=timezone.utc)
    if zone is None:
        return naive.astimezone().astimezone(timezone.utc)
    return naive.replace(tzinfo=zone).astimezone(timezone.utc)


def _to_frame(instant: datetime, utc: bool, zone) -> datetime:
    """`instant` (aware) as a naive value in the event columns' frame."""
    if utc:
        return instant.astimezone(timezone.utc).replace(tzinfo=None)
    if zone is None:
        return instant.astimezone().replace(tzinfo=None)
    return instant.astimezone(zone).replace(tzinfo=None)


def _event_starts(ev, lo: datetime, hi: datetime):
    """(naive start, key, utc) of each occurrence of `ev` starting in [lo, hi] (column frame)."""
    from src import calendar_ical
    from src import calendar_limits
    utc = bool(getattr(ev, "is_utc", False)) and not ev.all_day
    if not (ev.rrule or "").strip():
        if lo <= ev.dtstart <= hi:
            yield ev.dtstart, calendar_ical.occurrence_key(ev.dtstart, bool(ev.all_day)), utc
        return
    from routes.calendar_routes import _series_fields
    try:
        occurrences, _truncated = calendar_ical.expand(
            _series_fields(ev), getattr(ev, "ical_raw", None), lo, hi + timedelta(seconds=1),
            calendar_limits.rrule_expansion_limit(),
        )
    except Exception:
        logger.warning("calendar reminders: could not expand %s", ev.uid, exc_info=True)
        return
    for occ in occurrences:
        if lo <= occ.start <= hi:
            yield occ.start, occ.key, (utc or bool(occ.aware)) and not ev.all_day


class CalendarReminders(Provider):
    source = SOURCE

    def _query(self, db, owner: Optional[str]):
        from core.database import CalendarCal, CalendarEvent
        q = (db.query(CalendarEvent, CalendarCal.owner)
             .join(CalendarCal, CalendarEvent.calendar_id == CalendarCal.id)
             .filter(CalendarEvent.reminder_minutes.isnot(None),
                     (CalendarEvent.status.is_(None)) | (CalendarEvent.status != "cancelled"),
                     (CalendarEvent.caldav_sync_pending.is_(None)) | (CalendarEvent.caldav_sync_pending != "delete")))
        clause = owner_clause(CalendarCal.owner, owner)
        if clause is not None:
            q = q.filter(clause)
        return q

    def owners(self, db):
        from core.database import CalendarCal, CalendarEvent
        rows = (db.query(CalendarCal.owner)
                .join(CalendarEvent, CalendarEvent.calendar_id == CalendarCal.id)
                .filter(CalendarEvent.reminder_minutes.isnot(None))
                .distinct().all())
        return [r[0] for r in rows if r[0]]

    def occurrences(self, db, owner: str, start: datetime, end: datetime) -> List[Occurrence]:
        zones: dict = {}
        out: List[Occurrence] = []
        for ev, cal_owner in self._query(db, owner).all():
            minutes = max(0, int(ev.reminder_minutes or 0))
            if minutes > _MAX_LEAD_DAYS * 24 * 60:
                continue
            ev_owner = cal_owner or owner or ""
            zone = _zone_for(db, ev_owner or None, zones)
            utc = bool(getattr(ev, "is_utc", False)) and not ev.all_day
            lead = timedelta(minutes=minutes)
            lo = _to_frame(start + lead, utc, zone)
            hi = _to_frame(end + lead, utc, zone)
            # Floating times shift with the zone; a day of slack on each side,
            # then the exact test on the aware instant below.
            if not utc:
                lo -= timedelta(days=1)
                hi += timedelta(days=1)
            for occ_start, key, occ_utc in _event_starts(ev, lo, hi):
                begins = _to_aware(occ_start, occ_utc, zone)
                fire_at = begins - lead
                if not (start <= fire_at <= end):
                    continue
                out.append(Occurrence(
                    source=SOURCE, source_id=ev.uid, occurrence_key=f"{key}@{minutes}",
                    owner=ev_owner, fire_at=fire_at,
                    title=(ev.summary or "(no title)").strip() or "(no title)",
                    link=f"#event-{ev.uid}",
                    data={"begins": begins, "all_day": bool(ev.all_day), "location": (ev.location or "").strip(),
                          "zone": zone},
                ))
        return out

    def render(self, db, occ: Occurrence, now: datetime):
        begins = occ.data.get("begins")
        zone = occ.data.get("zone")
        location = occ.data.get("location") or ""
        if begins is None:
            return occ.title, ""
        local = begins.astimezone(zone) if zone is not None else begins.astimezone()
        if occ.data.get("all_day"):
            when = local.strftime("%a %b %d").replace(" 0", " ")
            mins = None
        else:
            when = local.strftime("%I:%M %p").lstrip("0")
            local_now = now.astimezone(zone) if zone is not None else now.astimezone()
            if local.date() != local_now.date():
                when += " " + local.strftime("%b %d").replace(" 0", " ")
            mins = round((begins - now).total_seconds() / 60)
        if mins is None:
            lead = f"All day, {when}"
        elif mins >= 120:
            lead = f"Starts in {round(mins / 60)} hours ({when})"
        elif mins >= 1:
            lead = f"Starts in {mins} min ({when})"
        elif mins >= -1:
            lead = f"Starting now ({when})"
        else:
            lead = f"Started {abs(mins)} min ago ({when})"
        body = lead + (f" @ {location}" if location else "")
        return f"Calendar reminder: {occ.title}", body


register(CalendarReminders())

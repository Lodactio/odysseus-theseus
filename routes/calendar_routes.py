"""Calendar routes — local SQLite-backed calendar CRUD."""

import logging
import json
import re
import uuid
from datetime import datetime, date, timedelta, timezone
from typing import Optional, List, Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile, File
from pydantic import BaseModel
from sqlalchemy import or_, and_
from sqlalchemy.exc import IntegrityError
from dateutil.rrule import rrulestr

from core.database import SessionLocal, CalendarCal, CalendarDeletedEvent, CalendarEvent, Note
from core.note_tags import label_has_tag
from core.notes_sharing import delete_note_shares
from core.note_versions import delete_note_versions
from core.note_completions import delete_note_completions
from src.llm_timeouts import quick_llm_timeout
from src.agent_runtime.authority import person_only
from src.auth_helpers import effective_user, require_user
from src.upload_limits import read_upload_limited, ICS_MAX_BYTES
from src.upload_handler import reserve_upload_references
from src import calendar_alarms, calendar_ical, calendar_limits

logger = logging.getLogger(__name__)


# The CalDAV test timeout, the quick-add parse call's timeout and answer
# budget, and the recurrence expansion cap are settings
# (src/calendar_limits.py).
_DEFAULT_EVENT_MINUTES = 60
_DEFAULT_PARSE_CONFIDENCE = 0.7


def _ics_naive_dtstart(dt):
    """Naive value matching how import_ics STORES CalendarEvent.dtstart.

    Timed tz-aware events are stored as UTC with tzinfo stripped, all-day
    dates as midnight datetimes, naive datetimes unchanged. The ICS dedup
    must compute the same value or a re-import never matches the stored row.
    """
    if isinstance(dt, datetime):
        if dt.tzinfo is not None:
            from datetime import timezone as _tz
            return dt.astimezone(_tz.utc).replace(tzinfo=None)
        return dt
    if isinstance(dt, date):
        return datetime(dt.year, dt.month, dt.day)
    return dt


def _source_tzid(dt) -> str | None:
    """IANA zone name of an imported tz-aware DTSTART, or None for naive/UTC values."""
    tz = getattr(dt, "tzinfo", None) if isinstance(dt, datetime) else None
    name = getattr(tz, "key", None) or getattr(tz, "zone", None)
    if not name or name.upper() in {"UTC", "ETC/UTC"}:
        return None
    try:
        ZoneInfo(name)
    except Exception:
        return None
    return name


def _valid_tzid(name) -> str | None:
    """Return ``name`` when it is a usable IANA zone id, else None.

    UTC aliases map to None: a UTC-stored row with no tzid already expands in
    UTC, so storing "UTC" would add nothing.
    """
    if not isinstance(name, str):
        return None
    name = name.strip()
    if not name or len(name) > 80 or name.upper() in {"UTC", "ETC/UTC", "Z", "GMT"}:
        return None
    try:
        ZoneInfo(name)
    except Exception:
        return None
    return name


def _ensure_positive_duration(start_dt, end_dt, all_day):
    """Clamp an imported event's end so it has a positive duration.

    Some .ics exporters write a single-day all-day event with DTEND equal to
    DTSTART (treating DTEND as inclusive rather than the RFC 5545 exclusive
    bound). Stored verbatim that produces a zero-duration row, which the
    list_events overlap filter (dtstart < end AND dtend > start) silently
    drops — the event never appears on the calendar even though the web UI
    would otherwise show it. Normalize a non-positive end to the same default
    span used when DTEND is absent: one day for all-day events, one hour
    otherwise.
    """
    if end_dt <= start_dt:
        return start_dt + (timedelta(days=1) if all_day else timedelta(hours=1))
    return end_dt


# Single-user fallback identity. Used only when:
#   1. The app is configured for single-user (no auth middleware), AND
#   2. The request didn't resolve to an authenticated user.
# Override at deploy time via `ODYSSEUS_FALLBACK_OWNER` env var. In a real
# multi-user install set `ODYSSEUS_SINGLE_USER=0` so unauthenticated requests
# are rejected instead of silently writing to this address.
import os as _os
FALLBACK_OWNER = _os.environ.get("ODYSSEUS_FALLBACK_OWNER", "owner@localhost")
_SINGLE_USER_MODE = _os.environ.get("ODYSSEUS_SINGLE_USER", "1") != "0"


def _require_user(request: Request) -> str:
    """Return the authenticated user. Uses require_user so AUTH_ENABLED=false
    and single-user mode both work: require_user returns "" when auth is
    disabled or unconfigured, and only raises 401 when auth is configured but
    the caller is unauthenticated. Falls back to FALLBACK_OWNER for calendar
    writes so data isn't stored under an empty owner in single-user mode."""
    user = require_user(request)
    if user:
        return user
    # require_user returned "" — auth is off or unconfigured (single-user).
    # Use FALLBACK_OWNER so calendar rows have a stable owner for filtering.
    return FALLBACK_OWNER


async def _json_object_body(request: Request) -> dict:
    """Parse a JSON object body. An unreadable body counts as empty; a body
    that is valid JSON but not an object (a list, string or number) is a 400."""
    try:
        body = await request.json()
    except Exception:
        return {}
    if not isinstance(body, dict):
        raise HTTPException(400, "Request body must be a JSON object")
    return body


def _get_or_404_calendar(db, cal_id: str, owner: str) -> CalendarCal:
    cal = db.query(CalendarCal).filter(CalendarCal.id == cal_id).first()
    if not cal:
        raise HTTPException(404, "Calendar not found")
    # Tighten the legacy null-owner gate (v2 review HIGH-12): if the
    # caller is authenticated AND the calendar's owner is null OR
    # belongs to a different user, treat it as not-found. The previous
    # rule (`if cal.owner and cal.owner != owner`) silently allowed any
    # authenticated user to read/edit any calendar with owner=None.
    if owner and (cal.owner is None or cal.owner != owner):
        raise HTTPException(404, "Calendar not found")
    return cal


def _get_or_404_event(db, uid: str, owner: str) -> CalendarEvent:
    ev = db.query(CalendarEvent).join(CalendarCal).filter(CalendarEvent.uid == uid).first()
    if not ev:
        raise HTTPException(404, "Event not found")
    cal = ev.calendar
    if owner and cal and (cal.owner is None or cal.owner != owner):
        raise HTTPException(404, "Event not found")
    return ev


def _ics_escape(text: str) -> str:
    """Escape a value for an iCalendar TEXT field (RFC 5545 §3.3.11).

    Backslash, semicolon and comma are structural in TEXT values and must be
    escaped, and newlines become a literal ``\\n``. Backslash is escaped first
    so the escapes we add aren't re-escaped.
    """
    return (
        (text or "")
        .replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
        .replace("\r", "\\n")
    )


def _safe_ics_filename(name: str) -> str:
    """Return a conservative .ics filename safe for Content-Disposition."""
    stem = name if isinstance(name, str) else ""
    stem = re.sub(r"[^A-Za-z0-9._-]", "_", stem).strip("._-")
    if not stem:
        stem = "calendar"
    return f"{stem[:128]}.ics"


def _resolve_base_uid(uid: str) -> str:
    """Extract the base series UID from a compound occurrence UID.

    Compound UIDs have the form ``{base_uid}::{date_suffix}``.
    For plain UIDs (no ``::``), returns the UID unchanged.
    """
    if not uid:
        raise ValueError("empty uid")
    idx = uid.find("::")
    if idx == -1:
        return uid       # plain UID — no suffix
    base = uid[:idx]
    if not base:
        raise ValueError("malformed compound UID: missing base before ::")
    return base


async def _push_caldav_event_after_commit(owner: str, uid: str, action: str):
    """Best-effort CalDAV write-through. Local writes stay authoritative if
    the remote server is unreachable; pending flags let /sync retry later."""
    try:
        result = {"ok": True}
        if action == "create":
            from src.caldav_sync import push_event_create
            result = await push_event_create(owner, uid)
        elif action == "update":
            from src.caldav_sync import push_event_update
            result = await push_event_update(owner, uid)
        elif action == "delete":
            from src.caldav_sync import push_event_delete
            result = await push_event_delete(owner, uid)
        if result and not result.get("ok") and not result.get("skipped"):
            raise RuntimeError(result.get("error") or result)
    except Exception as e:
        logger.warning("CalDAV %s push failed for uid=%s: %s", action, uid, e)
        if action in {"create", "update"}:
            db = SessionLocal()
            try:
                ev = _get_or_404_event(db, uid, owner)
                ev.caldav_sync_pending = action
                db.commit()
            except Exception:
                db.rollback()
            finally:
                db.close()


def _record_caldav_delete_tombstone(db, ev: CalendarEvent, owner: str) -> None:
    if not (ev.calendar and ev.calendar.source == "caldav"):
        return
    tombstone = db.query(CalendarDeletedEvent).filter(
        CalendarDeletedEvent.uid == ev.uid,
        CalendarDeletedEvent.owner == owner,
    ).first()
    if not tombstone:
        tombstone = CalendarDeletedEvent(uid=ev.uid, owner=owner)
        db.add(tombstone)
    tombstone.calendar_id = ev.calendar_id
    tombstone.remote_href = ev.remote_href
    tombstone.remote_etag = ev.remote_etag
    tombstone.caldav_base_url = getattr(ev.calendar, "caldav_base_url", None)
    tombstone.summary = ev.summary or ""
    tombstone.last_error = None

# ── Pydantic models ──

class EventCreate(BaseModel):
    summary: str
    dtstart: str  # ISO 8601
    dtend: Optional[str] = None
    all_day: bool = False
    description: str = ""
    location: str = ""
    calendar_href: Optional[str] = None  # calendar id
    rrule: Optional[str] = None
    color: Optional[str] = None  # per-event color override
    reminder_minutes: Optional[int] = None
    # IANA zone the wall times were entered in (the browser's zone). Stored so
    # recurring events keep their local hour across DST changes.
    tzid: Optional[str] = None


class EventUpdate(BaseModel):
    summary: Optional[str] = None
    dtstart: Optional[str] = None
    dtend: Optional[str] = None
    all_day: Optional[bool] = None
    description: Optional[str] = None
    location: Optional[str] = None
    rrule: Optional[str] = None
    color: Optional[str] = None
    reminder_minutes: Optional[int] = None
    tzid: Optional[str] = None
    # For a recurring occurrence uid ({uid}::{key}): "occurrence" moves only
    # that occurrence (an override in the stored iCalendar); "series" (the
    # default) shifts the whole series by the same amount; "following"
    # splits the series there (the old rule ends with UNTIL, a new series
    # with a new UID carries the edit). Ignored for non-recurring events.
    scope: Optional[str] = None


# Fields that only make sense for a whole series.
_SERIES_ONLY_FIELDS = {"rrule", "all_day", "color", "reminder_minutes", "tzid"}


# ── Helpers ──

_DEFAULT_CALENDAR_NAMESPACE = uuid.UUID("4840613a-9847-4a3b-bd75-19e6bc5fc3ce")


def _default_calendar_id(owner: str, collision_index: int = 0) -> str:
    """Return one stable primary-key candidate for an owner's lazy default.

    Slot zero preserves the original owner-derived identifier.  Later slots
    let a username be reused after its prior calendar was migrated to another
    owner during a rename, without making concurrent first use choose random
    and therefore divergent identifiers.
    """
    if collision_index == 0:
        candidate_name = owner
    else:
        candidate_name = json.dumps(
            [owner, collision_index],
            ensure_ascii=False,
            separators=(",", ":"),
        )
    return str(uuid.uuid5(_DEFAULT_CALENDAR_NAMESPACE, candidate_name))


def _begin_sqlite_default_write(db) -> None:
    """Serialize an absent-default check with other SQLite writers.

    SQLite's default deferred transactions allow two workers to both read an
    empty calendar set before either writes.  ``BEGIN IMMEDIATE`` acquires the
    writer reservation before the second, authoritative lookup.  We issue it
    only when the driver has not already opened a write transaction; a caller
    with a pending write already owns the required reservation.
    """
    connection = db.connection()
    dbapi_connection = connection.connection
    driver_connection = getattr(
        dbapi_connection,
        "driver_connection",
        dbapi_connection,
    )
    if not getattr(driver_connection, "in_transaction", False):
        connection.exec_driver_sql("BEGIN IMMEDIATE")


def _ensure_default_calendar(db, owner: str = None) -> CalendarCal:
    """Return the owner's calendar, staging a default in the caller's transaction.

    A stable owner-derived primary key makes concurrent first-use inserts
    converge on one row on every SQL backend.  SQLite additionally serializes
    the absent-row check because its deferred transactions otherwise permit
    both workers to read the gap before either writes.  Other backends recover
    a lost insert race inside a savepoint so the caller's event transaction
    remains usable and atomic.
    """
    owner = owner or FALLBACK_OWNER
    cal = db.query(CalendarCal).filter(CalendarCal.owner == owner).first()
    if cal:
        return cal

    dialect = db.get_bind().dialect.name
    if dialect == "sqlite":
        _begin_sqlite_default_write(db)
        # Another worker may have committed while BEGIN IMMEDIATE waited.
        cal = db.query(CalendarCal).filter(CalendarCal.owner == owner).first()
        if cal:
            return cal

    collision_index = 0
    while True:
        default_id = _default_calendar_id(owner, collision_index)

        if dialect == "sqlite":
            # BEGIN IMMEDIATE above makes this occupancy check authoritative:
            # another SQLite writer cannot rename, delete, or claim this slot
            # until the caller commits or rolls back.
            occupant = db.query(CalendarCal).filter(
                CalendarCal.id == default_id,
            ).first()
            if occupant is not None:
                if occupant.owner == owner:
                    return occupant
                collision_index += 1
                continue

        cal = CalendarCal(
            id=default_id,
            owner=owner,
            name="Personal",
            color="#5b8abf",
            source="local",
        )

        if dialect == "sqlite":
            db.add(cal)
            db.flush()
            return cal

        try:
            # A uniqueness failure rolls back only this savepoint, not an event
            # or reminder already staged by the caller's outer transaction.
            with db.begin_nested():
                db.add(cal)
                db.flush()
            return cal
        except IntegrityError:
            # Use a locking/current read so repeatable-read backends can observe
            # the row that won after our transaction's original empty snapshot.
            occupant = db.query(CalendarCal).filter(
                CalendarCal.id == default_id,
            ).with_for_update().first()
            if occupant is None:
                # Do not misclassify an unrelated integrity failure as an ID
                # collision and loop forever. A concurrently deleted winner is
                # safe for the caller to retry as a fresh transaction.
                raise
            if occupant.owner == owner:
                return occupant
            # A renamed calendar owns this deterministic slot. Advance to the
            # next stable slot; concurrent callers for this owner will still
            # converge there.
            collision_index += 1


# Per-request user time context. chat_routes sets this from browser timezone
# headers so natural-language times the LLM emits ("today at 9pm") are parsed
# in the user's timezone, not the server's clock. None = unknown, fall back to
# legacy server-local behavior.
from src.user_time import (
    get_user_tz_name,
    get_user_tz_offset,
    now_user_local,
    set_user_tz_name,
    set_user_tz_offset,
    user_timezone,
)


def parse_due_for_user(s: str) -> str:
    """Parse a due-date string emitted by the LLM / agent in the USER's tz.

    Returns an ISO 8601 string with explicit offset (e.g. "2026-05-13T21:00:00+09:00")
    so downstream consumers preserve the absolute moment. Falls back to the
    legacy naive ISO when no user offset is set.

    Handles three input shapes:
      - Tz-aware ISO ("...Z" or "...+09:00") → returned as ISO with offset.
      - Naive ISO ("2026-05-13T21:00:00") → attach the user's offset.
      - Natural-language ("today at 9pm", "tomorrow 14:00", "in 2 hours") →
        evaluated against the user's local "now" instead of the server's,
        then ISO-with-offset.
    """
    from datetime import timezone as _tz, timedelta as _td
    offset = get_user_tz_offset()
    tz_name = get_user_tz_name()
    s = (s or "").strip()
    if not s:
        return s

    # Tz-aware ISO short-circuit — preserve as-is.
    try:
        _s2 = s.replace("Z", "+00:00") if s.endswith("Z") else s
        parsed = datetime.fromisoformat(_s2)
        if parsed.tzinfo is not None:
            return parsed.isoformat()
    except ValueError:
        parsed = None

    if offset is None and not tz_name:
        # No user tz known — preserve legacy behavior (naive server-local).
        return _parse_dt(s).isoformat()

    user_tz = user_timezone()

    # Naive ISO → tag with user tz.
    if parsed is not None and parsed.tzinfo is None:
        return parsed.replace(tzinfo=user_tz).isoformat()

    # Natural language — evaluate against user's "now".
    server_now_utc = datetime.now(_tz.utc)
    user_now = now_user_local(server_now_utc)
    # Patch datetime.now() inside _parse_dt by leveraging the user's clock:
    # we re-implement the small natural-language phrases here against user_now
    # so the result is naturally in the user's tz.
    import re as _re
    lower = s.lower().strip()

    def _parse_time(t):
        t = _re.sub(r'\b([ap])(?:\s*\.)?\s*m\.?\b', r'\1m', t.strip(), flags=_re.IGNORECASE).strip()
        m = _re.match(r'^(\d{1,2})(?::(\d{2}))?[ \t]*(am|pm)?$', t, _re.IGNORECASE)
        if not m: return None
        h = int(m.group(1)); mn = int(m.group(2) or 0); ampm = (m.group(3) or "").lower()
        if ampm == "pm" and h < 12: h += 12
        elif ampm == "am" and h == 12: h = 0
        if not (0 <= h < 24 and 0 <= mn < 60): return None
        return h, mn

    today = user_now.replace(hour=0, minute=0, second=0, microsecond=0)

    m = _re.match(r'^(today|tonight|tomorrow|tmrw|yesterday)(?=$|\s)', lower)
    if m:
        word = m.group(1)
        rest = lower[m.end():].strip()
        if rest.startswith("at") and (len(rest) == 2 or rest[2].isspace()):
            rest = rest[2:].lstrip()
        base = today
        if word in ("tomorrow", "tmrw"): base = today + _td(days=1)
        elif word == "yesterday":         base = today - _td(days=1)
        if not rest:
            return base.isoformat()
        t = _parse_time(rest)
        if t is not None:
            return base.replace(hour=t[0], minute=t[1]).isoformat()

    # Time-first: "3pm today", "11pm today", "9am tomorrow"
    m = _re.match(r'^(.*\S)\s+(today|tonight|tomorrow|tmrw|yesterday)$', lower)
    if m:
        time_part, word = m.group(1).strip(), m.group(2)
        base = today
        if word in ("tomorrow", "tmrw"): base = today + _td(days=1)
        elif word == "yesterday":        base = today - _td(days=1)
        t = _parse_time(time_part)
        if t is not None:
            return base.replace(hour=t[0], minute=t[1]).isoformat()

    m = _re.match(r'^in\s+(\d+)\s*(hour|hr|minute|min|day)s?\s*$', lower)
    if m:
        n = int(m.group(1)); unit = m.group(2)
        if unit in ("hour", "hr"):  return (user_now + _td(hours=n)).isoformat()
        if unit in ("minute", "min"): return (user_now + _td(minutes=n)).isoformat()
        if unit == "day":             return (user_now + _td(days=n)).isoformat()

    t = _parse_time(lower)
    if t is not None:
        return today.replace(hour=t[0], minute=t[1]).isoformat()

    # Last resort: dateutil. Trust it but apply user tz if it returned naive.
    try:
        from dateutil import parser as _du
        parsed2 = _du.parse(s)
        if parsed2.tzinfo is None:
            parsed2 = parsed2.replace(tzinfo=user_tz)
        return parsed2.isoformat()
    except Exception:
        # Final fallback: legacy parser, naive.
        return _parse_dt(s).isoformat()


def _parse_dt_pair(s: str):
    """Parse a date/datetime string and return ``(datetime, is_utc)``.

    is_utc is True iff the input carried explicit timezone info (Z, +HH:MM,
    -HH:MM); the returned datetime is naive UTC. Otherwise the datetime is
    naive-local (legacy behavior). DB column is naive — callers that care
    about tz semantics should set ``CalendarEvent.is_utc`` accordingly.
    """
    from datetime import timezone as _tz
    s = (s or "").strip()
    if not s:
        raise ValueError("empty datetime string")
    try:
        if len(s) == 10:
            return datetime.fromisoformat(s), False
        _s2 = s.replace("Z", "+00:00") if s.endswith("Z") else s
        parsed = datetime.fromisoformat(_s2)
        if parsed.tzinfo is not None:
            return parsed.astimezone(_tz.utc).replace(tzinfo=None), True
        return parsed, False
    except ValueError:
        parsed = _parse_dt(s, preserve_timezone=True)
        if parsed.tzinfo is not None:
            return parsed.astimezone(_tz.utc).replace(tzinfo=None), True
        return parsed, False


def _parse_dt(s: str, *, preserve_timezone: bool = False) -> datetime:
    """Parse a date/datetime string.

    Strict ISO first (cheapest path; this is what most callers pass). On
    failure, fall through a small natural-language parser that handles the
    phrasings LLMs commonly emit when given prompts like "1pm tomorrow":
      - today/tomorrow/yesterday [at] HH(:MM)? (am/pm)?
      - next <weekday> [at] HH(:MM)? (am/pm)?
      - in N hour(s)/minute(s)/day(s)
      - bare time today: "1pm", "13:00"
      - YYYY-MM-DD optionally followed by time
    Anything still unparsed falls to dateutil.parser, which handles most
    other absolute formats. Local-naive datetimes returned to match the
    DB schema (CalendarEvent.dtstart is naive). ``preserve_timezone`` lets
    _parse_dt_pair retain explicit offsets until it records UTC provenance.
    """
    import re as _re
    s = (s or "").strip()
    if not s:
        raise ValueError("empty datetime string")
    # Fast path: strict ISO
    try:
        if len(s) == 10:
            return datetime.fromisoformat(s)
        _s2 = s.replace("Z", "+00:00") if s.endswith("Z") else s
        parsed = datetime.fromisoformat(_s2)
        # Strip tz for the legacy callers — they expect naive. Real tz
        # handling lives in _parse_dt_pair.
        if parsed.tzinfo is not None and not preserve_timezone:
            from datetime import timezone as _tz
            return parsed.astimezone(_tz.utc).replace(tzinfo=None)
        return parsed
    except ValueError:
        pass

    now = datetime.now()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    lower = s.lower().strip()

    def _parse_time(t: str):
        """Return (hour, minute) from '1pm', '1:30 PM', '13:00', etc., or None."""
        t = _re.sub(r'\b([ap])(?:\s*\.)?\s*m\.?\b', r'\1m', t.strip(), flags=_re.IGNORECASE).strip()
        m = _re.match(r'^(\d{1,2})(?::(\d{2}))?[ \t]*(am|pm)?$', t, _re.IGNORECASE)
        if not m:
            return None
        h = int(m.group(1))
        mn = int(m.group(2) or 0)
        ampm = (m.group(3) or "").lower()
        if ampm == "pm" and h < 12:
            h += 12
        elif ampm == "am" and h == 12:
            h = 0
        if not (0 <= h < 24 and 0 <= mn < 60):
            return None
        return h, mn

    # today/tonight/tomorrow/yesterday [at] TIME
    m = _re.match(r'^(today|tonight|tomorrow|tmrw|yesterday)(?=$|\s)', lower)
    if m:
        word = m.group(1)
        rest = lower[m.end():].strip()
        if rest.startswith("at") and (len(rest) == 2 or rest[2].isspace()):
            rest = rest[2:].lstrip()
        base = today
        if word in ("tomorrow", "tmrw"):
            base = today + timedelta(days=1)
        elif word == "yesterday":
            base = today - timedelta(days=1)
        if not rest:
            return base
        t = _parse_time(rest)
        if t is not None:
            return base.replace(hour=t[0], minute=t[1])

    # time-first: "3pm today", "9am tomorrow", "11pm tonight"
    # (parity with parse_due_for_user, which handles these via the same form)
    m = _re.match(r'^(.*\S)\s+(today|tonight|tomorrow|tmrw|yesterday)$', lower)
    if m:
        time_part, word = m.group(1).strip(), m.group(2)
        base = today
        if word in ("tomorrow", "tmrw"):
            base = today + timedelta(days=1)
        elif word == "yesterday":
            base = today - timedelta(days=1)
        t = _parse_time(time_part)
        if t is not None:
            return base.replace(hour=t[0], minute=t[1])

    # next <weekday> [at] TIME
    weekdays = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
    m = _re.match(r'^next\s+(\w+)(?=$|\s)', lower)
    if m and m.group(1) in weekdays:
        target_dow = weekdays.index(m.group(1))
        days = (target_dow - today.weekday()) % 7 or 7
        base = today + timedelta(days=days)
        rest = lower[m.end():].strip()
        if rest.startswith("at") and (len(rest) == 2 or rest[2].isspace()):
            rest = rest[2:].lstrip()
        if not rest:
            return base
        t = _parse_time(rest)
        if t is not None:
            return base.replace(hour=t[0], minute=t[1])

    # in N hours/minutes/days
    m = _re.match(r'^in\s+(\d+)\s*(hour|hr|minute|min|day)s?\s*$', lower)
    if m:
        n = int(m.group(1))
        unit = m.group(2)
        if unit in ("hour", "hr"):
            return now + timedelta(hours=n)
        if unit in ("minute", "min"):
            return now + timedelta(minutes=n)
        if unit == "day":
            return now + timedelta(days=n)

    # Bare time → today at that time
    t = _parse_time(lower)
    if t is not None:
        return today.replace(hour=t[0], minute=t[1])

    # Last resort: dateutil's fuzzy parser
    try:
        from dateutil import parser as _du
        parsed = _du.parse(s)
        # By default strip tz like the ISO path above — legacy callers
        # require naive datetimes (CalendarEvent.dtstart is naive). An
        # offset-bearing non-ISO input (e.g. RFC-2822 "Mon, 05 Jan 2026
        # 14:00:00 +0900") otherwise leaked tz-aware into the naive column and
        # crashed read-back comparisons in _expand_rrule with "can't compare
        # offset-naive and offset-aware datetimes".
        if parsed.tzinfo is not None and not preserve_timezone:
            from datetime import timezone as _tz
            return parsed.astimezone(_tz.utc).replace(tzinfo=None)
        return parsed
    except Exception:
        raise ValueError(f"could not parse datetime: {s!r}")


def _note_due_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        due = datetime.fromisoformat(text)
        if due.tzinfo is not None:
            return due.astimezone(timezone.utc).replace(tzinfo=None)
        return due
    except Exception:
        return None


def _reminder_titles(summary: str) -> list[str]:
    return [f"Calendar reminder: {summary}", f"Reminder: {summary}"]


def _calendar_reminder_notes(db, owner: str, ev: CalendarEvent, *, summary: str | None = None,
                             include_trashed: bool = False, by_title: bool = True) -> list:
    """Reminder notes of ``ev``: those linked by ``Note.event_uid``, plus
    legacy unlinked notes whose generated title names the event.

    The title fallback only reads notes without a link, so a reminder linked
    to another event of the same title is never taken. Pass ``summary`` to
    match the title the event had before a rename."""
    base = db.query(Note).filter(
        Note.owner == owner,
        Note.archived == False,  # noqa: E712
        label_has_tag(Note.label, "calendar"),
        Note.source == "calendar",
        Note.due_date.isnot(None),
    )
    if not include_trashed:
        base = base.filter(Note.deleted_at.is_(None))
    uid = getattr(ev, "uid", None)
    notes = list(base.filter(Note.event_uid == uid).all()) if uid else []
    title = (getattr(ev, "summary", "") if summary is None else summary) or ""
    title = title.strip()
    if title and by_title:
        notes.extend(
            base.filter(Note.event_uid.is_(None), Note.title.in_(_reminder_titles(title))).all()
        )
    return notes


def _link_legacy_reminder(db, note, ev: CalendarEvent) -> None:
    """Backfill ``event_uid`` on a title-matched reminder note. Committed only
    when the session holds no other change, so a read path never commits a
    caller's unfinished work; otherwise the caller's commit carries it."""
    if getattr(note, "event_uid", None) or not getattr(ev, "uid", None):
        return
    clean = not (db.new or db.dirty or db.deleted)
    note.event_uid = ev.uid
    if not clean:
        return
    try:
        db.commit()
    except Exception:
        db.rollback()
        logger.debug("Calendar reminder link backfill failed", exc_info=True)


def _calendar_reminder_for_event(db, owner: str, ev: CalendarEvent) -> dict | None:
    """Return the closest Notes reminder that belongs to this calendar event.

    Calendar alarms are delivered as Notes rows linked by ``Note.event_uid``.
    Older rows carry no link and are matched by the generated title plus a
    due_date before the event start; the match is then linked.
    """
    if not db or not owner or not ev or not ev.dtstart:
        return None
    notes = _calendar_reminder_notes(db, owner, ev)
    if not notes:
        return None

    start = ev.dtstart
    if getattr(start, "tzinfo", None) is not None:
        start = start.astimezone(timezone.utc).replace(tzinfo=None)
    best = None
    best_minutes = None
    for note in notes:
        due = _note_due_datetime(note.due_date)
        if due is None:
            continue
        minutes = round((start - due).total_seconds() / 60)
        if minutes < 0 or minutes > 7 * 24 * 60:
            continue
        if best is None or minutes < best_minutes:
            best = note
            best_minutes = minutes
    if best is None:
        return None
    _link_legacy_reminder(db, best, ev)
    return {
        "note_id": best.id,
        "due_date": best.due_date,
        "minutes": best_minutes,
    }


def _delete_calendar_reminders_for_event(db, owner: str, ev: CalendarEvent, *,
                                         summary: str | None = None, by_title: bool = True) -> int:
    """Delete the event's reminder notes; ``by_title=False`` deletes only
    linked ones (legacy title matches may belong to a same-titled event)."""
    if not db or not owner or not ev:
        return 0
    notes = _calendar_reminder_notes(db, owner, ev, summary=summary, include_trashed=True,
                                     by_title=by_title)
    for note in notes:
        delete_note_shares(db, note.id)
        delete_note_versions(db, [note.id])
        delete_note_completions(db, [note.id])
        db.delete(note)
    return len(notes)


def _create_calendar_reminder_for_event(db, owner: str, ev: CalendarEvent, minutes_before: int) -> dict:
    """Set the event's reminder: ``minutes_before`` its start, on the event itself.

    The shared reminder service (src/calendar_reminders.py) delivers it for
    each occurrence; no note is written. Any reminder notes an older version
    made for the event are removed. ``skipped_reason`` is set when nothing can
    fire any more: a one-off event that has already started.
    """
    if not ev or not ev.dtstart:
        return {"note_id": None, "minutes": None, "skipped_reason": "missing event"}
    minutes_before = max(0, int(minutes_before))
    ev.reminder_minutes = minutes_before
    if db is not None and owner:
        _delete_calendar_reminders_for_event(db, owner, ev, by_title=False)
    start = ev.dtstart
    if getattr(start, "tzinfo", None) is not None:
        start = start.astimezone(timezone.utc).replace(tzinfo=None)
    now = datetime.utcnow() if getattr(ev, "is_utc", False) else datetime.now()
    recurring = bool((ev.rrule or "").strip())
    skipped = None if recurring or start > now else "event already passed"
    return {"note_id": None, "minutes": minutes_before, "skipped_reason": skipped}


def _sync_calendar_reminder_note(db, owner: str, ev: CalendarEvent, *, summary: str | None = None) -> None:
    """Remove reminder notes an older version wrote for ``ev``.

    The event's ``reminder_minutes`` is its reminder now, delivered by the
    shared reminder service; the name is kept for the CalDAV pull and the
    routes that call it. ``summary`` is the title before a rename, for
    legacy notes matched by title.
    """
    _delete_calendar_reminders_for_event(db, owner, ev, summary=summary)


def _event_to_dict(ev: CalendarEvent, db=None, owner: str | None = None) -> dict:
    """Convert a CalendarEvent model to the API dict format.

    Timed events whose stored datetimes represent UTC (is_utc=True) are
    serialized with a trailing `Z` so the frontend `new Date()` interprets
    them as absolute UTC and renders in the user's current local time. Legacy
    rows without the flag are emitted as naive ISO (read as local) to avoid
    silently shifting existing events.
    """
    if ev.all_day:
        start_str = ev.dtstart.strftime("%Y-%m-%d")
        end_str = ev.dtend.strftime("%Y-%m-%d")
    else:
        suffix = "Z" if getattr(ev, "is_utc", False) else ""
        start_str = ev.dtstart.isoformat() + suffix
        end_str = ev.dtend.isoformat() + suffix
    stored_minutes = getattr(ev, "reminder_minutes", None)
    return {
        "uid": ev.uid,
        "summary": ev.summary or "",
        "dtstart": start_str,
        "dtend": end_str,
        "all_day": ev.all_day,
        "is_utc": bool(getattr(ev, "is_utc", False)),
        "description": ev.description or "",
        "location": ev.location or "",
        "rrule": ev.rrule or "",
        "recurrence_exdates": _recurrence_exdates(ev),
        "calendar": ev.calendar.name if ev.calendar else "",
        "calendar_href": ev.calendar_id,
        "color": ev.color or (ev.calendar.color if ev.calendar else ""),
        "event_type": getattr(ev, "event_type", None),
        "importance": getattr(ev, "importance", None) or "normal",
        # The event's own reminder (its VALARM or the form), delivered by the
        # shared reminder service for each occurrence. Reminder notes are
        # gone (core.database._migrate_calendar_reminder_notes), so the note
        # fields stay empty for old clients.
        "has_reminder": stored_minutes is not None,
        "reminder_note_id": None,
        "reminder_due_date": None,
        "reminder_minutes": stored_minutes,
        "source_email_uid": getattr(ev, "source_email_uid", None),
        "source_email_folder": getattr(ev, "source_email_folder", None),
        "source_email_account_id": getattr(ev, "source_email_account_id", None),
        "source_email_message_id": getattr(ev, "source_email_message_id", None),
    }


# ── Recurrence expansion ──


def _recurrence_exdates(ev: CalendarEvent) -> list[str]:
    raw = getattr(ev, "recurrence_exdates", "") or ""
    if not raw:
        return []
    try:
        values = json.loads(raw)
    except Exception:
        return []
    if not isinstance(values, list):
        return []
    return [str(v) for v in values if isinstance(v, str) and v.strip()]


def _occurrence_exdate_key(uid: str, ev: CalendarEvent) -> str:
    if "::" not in uid:
        return ""
    suffix = uid.split("::", 1)[1]
    if ev.all_day:
        return suffix[:10]
    return suffix[:16]


def _source_zone(ev: CalendarEvent):
    """Zone to expand a UTC-stored recurring event in, when its source TZID is known."""
    tzid = getattr(ev, "tzid", None)
    if not tzid or not getattr(ev, "is_utc", False) or ev.all_day:
        return None
    try:
        zone = ZoneInfo(tzid)
        rrulestr(ev.rrule, dtstart=ev.dtstart.replace(tzinfo=timezone.utc).astimezone(zone))
    except Exception:
        return None
    return zone


def _export_zone(ev: CalendarEvent):
    """Zone to write a timed UTC-stored event's DTSTART/DTEND in, or None."""
    tzid = _valid_tzid(getattr(ev, "tzid", None))
    if not tzid or ev.all_day or not getattr(ev, "is_utc", False):
        return None
    return ZoneInfo(tzid)


def _expand_rrule(
    ev: CalendarEvent, start: datetime, end: datetime, db=None, owner: str | None = None
) -> List[dict]:
    """Expand a single recurring CalendarEvent into occurrence dicts.

    Each occurrence gets a stable compound UID of the form
    ``{base_uid}::{date_or_datetime}`` so the frontend can tell
    occurrences apart while the series UID is still recoverable
    for edit/delete targeting.

    Non-recurring events (empty rrule) are returned as a single-item
    list — the caller doesn't need to branch.
    """
    if not ev.rrule or not ev.rrule.strip():
        # Non-recurring — return the base event as-is. list_events
        # already filters non-recurring rows with the overlap check
        # in SQL, so we don't re-check here.
        d = _event_to_dict(ev, db=db, owner=owner)
        d["is_recurrence"] = False
        d["series_uid"] = ev.uid
        d["truncated"] = False
        return [d]

    # Expand from the stored iCalendar with recurring-ical-events, so
    # EXDATE, RDATE and RECURRENCE-ID overrides from the source (or from an
    # occurrence drag) are honoured. The master comes from the columns.
    fields = _series_fields(ev)
    try:
        occurrences, truncated = calendar_ical.expand(
            fields, getattr(ev, "ical_raw", None), start, end,
            calendar_limits.rrule_expansion_limit(),
        )
    except Exception as ex:
        logger.warning(
            "Failed to parse rrule=%r for event %s: %s", ev.rrule, ev.uid, ex
        )
        d = _event_to_dict(ev, db=db, owner=owner)
        d["is_recurrence"] = False
        d["series_uid"] = ev.uid
        d["truncated"] = False
        # Malformed RRULE rows are fetched by the recurring SQL branch
        # with only dtstart < end_dt — the base event may not actually
        # overlap the window. Only return if it does.
        if ev.dtstart < end and ev.dtend > start:
            return [d]
        return []

    base = _event_to_dict(ev, db=db, owner=owner)
    exdates = set(_recurrence_exdates(ev))
    results = []
    for occ in occurrences:
        if occ.key in exdates:
            continue
        results.append(_occurrence_dict(ev, base, occ, truncated))
    return results


def _series_fields(ev: CalendarEvent) -> dict:
    """Row columns for expansion; an unusable tzid expands in UTC."""
    fields = calendar_ical.row_fields(ev)
    zone = _source_zone(ev)
    fields["tzid"] = zone.key if zone else None
    return fields


def _occurrence_dict(ev: CalendarEvent, base: dict, occ, truncated: bool) -> dict:
    """One occurrence as list_events returns it. The compound uid is keyed on
    RECURRENCE-ID, so a moved occurrence keeps its uid."""
    d = dict(base)
    d["uid"] = f"{ev.uid}::{occ.key}"
    d["series_uid"] = ev.uid
    d["is_recurrence"] = True
    d["truncated"] = truncated
    if ev.all_day:
        d["dtstart"] = occ.start.strftime("%Y-%m-%d")
        d["dtend"] = occ.end.strftime("%Y-%m-%d")
    else:
        is_utc = bool(getattr(ev, "is_utc", False)) or occ.aware
        suffix = "Z" if is_utc else ""
        d["dtstart"] = occ.start.isoformat() + suffix
        d["dtend"] = occ.end.isoformat() + suffix
        d["is_utc"] = is_utc
    if occ.override is not None:
        for name in ("summary", "description", "location"):
            if occ.override.get(name) is not None:
                d[name] = str(occ.override.get(name))
    return d


async def _update_occurrence(db, owner: str, ev: CalendarEvent, key: str, data: EventUpdate) -> dict:
    """Move, resize or retitle one occurrence of a recurring series.

    The change is stored as a RECURRENCE-ID override in the row's iCalendar
    (``ical_raw``); the series row itself is untouched. On a CalDAV calendar
    the override is marked as a local edit and pushed by write-back."""
    fields_set = getattr(data, "model_fields_set", getattr(data, "__fields_set__", set()))
    series_only = sorted(f for f in _SERIES_ONLY_FIELDS & set(fields_set) if getattr(data, f) is not None)
    if series_only:
        raise HTTPException(400, f"Cannot change {', '.join(series_only)} for one occurrence")
    fields = _series_fields(ev)
    raw = getattr(ev, "ical_raw", None)
    occ = calendar_ical.find_occurrence(fields, raw, key)
    if occ is None:
        raise HTTPException(404, "Occurrence not found")
    new_start, new_end, utc = occ.start, occ.end, occ.aware
    given_utc = []
    if data.dtstart is not None:
        new_start, s_utc = _parse_dt_pair(data.dtstart)
        given_utc.append(s_utc)
    if data.dtend is not None:
        new_end, e_utc = _parse_dt_pair(data.dtend)
        given_utc.append(e_utc)
    elif data.dtstart is not None:
        new_end = new_start + (occ.end - occ.start)
    if given_utc and not ev.all_day:
        utc = any(given_utc)
    new_end = _ensure_positive_duration(new_start, new_end, bool(ev.all_day))
    is_caldav = bool(ev.calendar and ev.calendar.source == "caldav")
    ev.ical_raw = calendar_ical.upsert_override(
        raw, fields, occ, dtstart=new_start, dtend=new_end, is_utc=utc,
        text={"summary": data.summary, "description": data.description, "location": data.location},
        mark=is_caldav,
    )
    if is_caldav:
        ev.caldav_sync_pending = "update"
    db.commit()
    db.refresh(ev)
    moved = calendar_ical.find_occurrence(_series_fields(ev), ev.ical_raw, key)
    event = _occurrence_dict(ev, _event_to_dict(ev, db=db, owner=owner), moved, False) if moved else None
    if is_caldav:
        await _push_caldav_event_after_commit(owner, ev.uid, "update")
    return {"ok": True, "scope": "occurrence", "event": event, "reminder": None}


def _parse_occurrence_key(key: str, all_day: bool):
    try:
        return datetime.strptime(key[:10], "%Y-%m-%d") if all_day else datetime.strptime(key[:16], "%Y-%m-%dT%H:%M")
    except ValueError:
        return None


def _end_series_before(ev: CalendarEvent, occ) -> list:
    """End ``ev``'s rule just before ``occ`` (the "this and following" cut).

    Sets UNTIL on the series row, drops overrides at or after the cut from
    the stored iCalendar and returns them, so a caller can carry them to a
    new series. The row's own EXDATEs stay (past UNTIL they are inert)."""
    rid_start, _ = calendar_ical.to_naive(occ.recurrence_id)
    all_day = bool(ev.all_day)
    ev.rrule = calendar_ical.end_rrule(
        ev.rrule, calendar_ical.until_text(rid_start, all_day=all_day, is_utc=bool(ev.is_utc)),
    )
    raw = getattr(ev, "ical_raw", None)
    if not raw:
        return []
    ev.ical_raw, later = calendar_ical.split_overrides(raw, ev.uid, rid_start, all_day)
    return later


def _is_first_occurrence(ev: CalendarEvent, occ) -> bool:
    rid_start, _ = calendar_ical.to_naive(occ.recurrence_id)
    return rid_start <= ev.dtstart


async def _update_following(db, owner: str, ev: CalendarEvent, key: str, data: EventUpdate):
    """Edit this and every later occurrence: split the series.

    Ports Nextcloud calendar-js ``createRecurrenceException(thisAndAllFuture)``:
    the original rule ends with UNTIL one second before the occurrence and a
    new series with a new UID starts at it, carrying the edit. Returns None
    when the occurrence is the first one, so the caller edits the series."""
    fields = _series_fields(ev)
    occ = calendar_ical.find_occurrence(fields, getattr(ev, "ical_raw", None), key)
    if occ is None:
        raise HTTPException(404, "Occurrence not found")
    if _is_first_occurrence(ev, occ):
        return None
    rid_start, _ = calendar_ical.to_naive(occ.recurrence_id)
    original_rrule = ev.rrule
    count = calendar_ical.rrule_count(original_rrule)
    remaining = None
    if count is not None:
        remaining = count - calendar_ical.occurrences_before(fields, occ.recurrence_id)
        if remaining <= 0:
            raise HTTPException(404, "Occurrence not found")

    # Times of the new series: the edited occurrence, like _update_occurrence.
    new_start, new_end = occ.start, occ.end
    is_utc = bool(ev.is_utc)
    if data.dtstart is not None:
        new_start, s_utc = _parse_dt_pair(data.dtstart)
        is_utc = is_utc or s_utc
    if data.dtend is not None:
        new_end, e_utc = _parse_dt_pair(data.dtend)
        is_utc = is_utc or e_utc
    elif data.dtstart is not None:
        new_end = new_start + (occ.end - occ.start)
    all_day = bool(ev.all_day if data.all_day is None else data.all_day)
    if all_day:
        is_utc = False
    new_end = _ensure_positive_duration(new_start, new_end, all_day)

    if data.rrule is not None and data.rrule.strip() and not calendar_ical.same_rrule(data.rrule, original_rrule):
        new_rrule = data.rrule.strip()
        rule_changed = True
    else:
        new_rrule = calendar_ical.with_count(original_rrule, remaining) if remaining is not None else original_rrule
        rule_changed = data.rrule is not None and not data.rrule.strip()
        if rule_changed:
            new_rrule = ""  # the form cleared the rule: a single event from here

    is_caldav = bool(ev.calendar and ev.calendar.source == "caldav")
    later_overrides = _end_series_before(ev, occ)

    # Skipped occurrences after the cut move with the series, shifted by the
    # same amount, both the ones edited here and the server's own.
    delta = new_start - rid_start
    keep_shape = all_day == bool(ev.all_day) and not rule_changed
    split_key = calendar_ical.occurrence_key(rid_start, bool(ev.all_day))
    moved_exdates = []
    if keep_shape:
        stored = calendar_ical.stored_exdate_keys(getattr(ev, "ical_raw", None), ev.uid)
        for k in sorted(set(_recurrence_exdates(ev)) | set(stored)):
            if k < split_key:
                continue
            parsed = _parse_occurrence_key(k, all_day)
            if parsed is not None:
                moved_exdates.append(calendar_ical.occurrence_key(parsed + delta, all_day))

    new_uid = str(uuid.uuid4())
    # Overrides keep their RECURRENCE-ID only when the occurrences stay put.
    carry = later_overrides if keep_shape and delta == timedelta(0) else []
    reminder_fields = getattr(data, "model_fields_set", getattr(data, "__fields_set__", set()))
    reminder_minutes = ev.reminder_minutes
    if "reminder_minutes" in reminder_fields:
        reminder_minutes = max(0, int(data.reminder_minutes)) if data.reminder_minutes is not None else None
    tzid = ev.tzid
    if data.tzid is not None and is_utc and not all_day:
        tzid = _valid_tzid(data.tzid)
    if not is_utc or all_day:
        tzid = None
    new_ev = CalendarEvent(
        uid=new_uid,
        calendar_id=ev.calendar_id,
        summary=data.summary if data.summary is not None else ev.summary,
        description=data.description if data.description is not None else ev.description,
        location=data.location if data.location is not None else ev.location,
        dtstart=new_start,
        dtend=new_end,
        all_day=all_day,
        is_utc=is_utc,
        tzid=tzid,
        rrule=new_rrule,
        recurrence_exdates=json.dumps(sorted(set(moved_exdates))) if moved_exdates else "",
        color=(data.color or None) if data.color is not None else ev.color,
        status=ev.status,
        importance=ev.importance,
        event_type=ev.event_type,
        reminder_minutes=reminder_minutes,
        ical_raw=calendar_ical.series_from_overrides(new_uid, carry, mark=is_caldav),
        caldav_sync_pending="create" if is_caldav else None,
    )
    db.add(new_ev)
    if is_caldav:
        ev.caldav_sync_pending = "update"
    db.commit()
    db.refresh(new_ev)
    if is_caldav:
        await _push_caldav_event_after_commit(owner, ev.uid, "update")
        await _push_caldav_event_after_commit(owner, new_uid, "create")
    return {
        "ok": True,
        "scope": "following",
        "series_uid": new_uid,
        "previous_series_uid": ev.uid,
        "event": _event_to_dict(new_ev, db=db, owner=owner),
        "reminder": None,
    }


def _export_vevent(ev: CalendarEvent, db=None, owner: str | None = None):
    """The master VEVENT of a row for ICS export, built on icalendar so
    escaping, folding, TZID and VTIMEZONE follow RFC 5545."""
    from icalendar.prop import vRecur

    fields = calendar_ical.row_fields(ev)
    zone = _export_zone(ev)
    fields["tzid"] = zone.key if zone else None
    ve = calendar_ical.master_component(fields, with_rrule=False)
    ve.add("dtstamp", datetime.now(timezone.utc))
    ve.add("summary", ev.summary or "")
    if ev.description:
        ve.add("description", ev.description)
    if ev.location:
        ve.add("location", ev.location)
    if ev.rrule:
        try:
            ve.add("rrule", vRecur.from_ical(ev.rrule))
        except Exception:
            logger.warning("ICS export: skipping unparseable rrule of %s", ev.uid)
    if getattr(ev, "event_type", None):
        ve.add("categories", [ev.event_type])
    raw = getattr(ev, "ical_raw", None)
    stored = calendar_ical.parse(raw) if raw else None
    master = calendar_ical.master_vevent(calendar_ical.uid_vevents(stored, ev.uid)) if stored else None
    if master is not None and master.get("recurrence-id") is None:
        if ev.rrule:
            # EXDATE/RDATE the source carried (the columns do not model them).
            for name in ("EXDATE", "RDATE"):
                if name in master:
                    ve[name] = master[name]
        # Every alarm the source carried; the reminder below updates only
        # the one that maps to reminder_minutes (src/calendar_alarms.py).
        from icalendar import Alarm
        for alarm in master.walk("VALARM"):
            ve.add_component(Alarm.from_ical(alarm.to_ical()))
    if ev.rrule:
        from src.caldav_writeback import _exdate_value
        start_value = ve["DTSTART"].dt
        for key in _recurrence_exdates(ev):
            try:
                ve.add("exdate", _exdate_value(fields, key, start_value))
            except Exception:
                logger.debug("ICS export: skipping unparseable exdate %r", key)
    minutes = getattr(ev, "reminder_minutes", None)
    if minutes is None:
        reminder = _calendar_reminder_for_event(db, owner, ev) if db and owner else None
        minutes = reminder.get("minutes") if reminder else None
    # No reminder: the stored alarm that mapped to it was cleared here.
    calendar_alarms.set_reminder(ve, minutes, ev.summary or "Reminder")
    return ve


def _export_calendar_text(cal: CalendarCal, events, db=None, owner: str | None = None) -> str:
    from icalendar import Calendar, Event
    from icalendar.prop import vText

    out = Calendar()
    out.add("prodid", calendar_ical.PRODID)
    out.add("version", "2.0")
    out.add("x-wr-calname", vText(cal.name or ""))
    for ev in events:
        out.add_component(_export_vevent(ev, db=db, owner=owner))
        if not ev.rrule:
            continue
        for override in calendar_ical.stored_overrides(getattr(ev, "ical_raw", None), ev.uid):
            copy = Event.from_ical(override.to_ical())
            calendar_ical.strip_local_marks(copy)
            out.add_component(copy)
    try:
        out.add_missing_timezones()
    except Exception as exc:
        logger.warning("ICS export: could not add VTIMEZONE: %s", exc)
    return out.to_ical().decode("utf-8")


# ── Routes ──

def setup_calendar_routes(upload_handler=None) -> APIRouter:
    router = APIRouter(prefix="/api/calendar", tags=["calendar"])

    def _reserve_calendar_uploads(db, request: Request, *values) -> None:
        missing_id = reserve_upload_references(
            upload_handler,
            effective_user(request),
            *values,
            db=db,
        )
        if missing_id:
            raise HTTPException(409, f"Referenced upload is no longer available: {missing_id}")

    # ── CalDAV multi-account helpers ─────────────────────────────────────────

    async def _get_caldav_accounts(owner: str) -> list:
        from starlette.concurrency import run_in_threadpool
        from src.caldav_sync import _load_caldav_accounts
        from core.optional_json import OptionalJSONError
        try:
            return await run_in_threadpool(_load_caldav_accounts, owner)
        except OptionalJSONError as exc:
            raise HTTPException(409, str(exc)) from None

    async def _mutate_caldav_accounts(owner: str, mutator) -> Any:
        # Run the complete CalDAV read-modify-write sequence inside a single
        # store transaction off the event-loop thread.
        from routes.prefs_routes import _mutate_off_loop
        from src.caldav_sync import _extract_caldav_accounts

        def _transaction(user_prefs: dict) -> Any:
            accounts = _extract_caldav_accounts(user_prefs)
            result, new_accounts = mutator(accounts)
            user_prefs["caldav_accounts"] = new_accounts
            user_prefs.pop("caldav", None)
            return result

        from core.optional_json import OptionalJSONError
        try:
            return await _mutate_off_loop(owner, _transaction)
        except OptionalJSONError as exc:
            raise HTTPException(409, str(exc)) from None

    # ── CalDAV config routes (backward-compat single-account API) ────────────

    @router.get("/config")
    async def get_config(request: Request):
        """Legacy single-account endpoint — returns the first configured account."""
        owner = _require_user(request)
        accounts = await _get_caldav_accounts(owner)
        if not accounts:
            return {"url": "", "username": "", "password": "", "has_password": False, "local": True}
        first = accounts[0]
        pw = first.get("password") or ""
        has_pw = False
        if pw:
            try:
                from src.secret_storage import decrypt
                has_pw = bool(decrypt(pw))
            except Exception:
                has_pw = bool(pw)
        return {
            "url": first.get("url", "") or "",
            "username": first.get("username", "") or "",
            "password": "",
            "has_password": has_pw,
            "local": not bool(first.get("url")),
        }

    @router.post("/config", dependencies=[Depends(person_only)])
    async def save_config(request: Request):
        """Legacy single-account endpoint — upserts the first account."""
        owner = _require_user(request)
        body = await _json_object_body(request)
        raw_url = (body.get("url") or "").strip()
        if not raw_url:
            def _mutate_clear(accounts: list):
                return {"ok": True, "cleared": True}, []

            return await _mutate_caldav_accounts(owner, _mutate_clear)

        from src.caldav_sync import validate_caldav_url
        try:
            validated_url = validate_caldav_url(raw_url)
        except ValueError as e:
            raise HTTPException(400, str(e))

        username = (body.get("username") or "").strip()
        encrypted_pw = None
        if body.get("password") is not None and not isinstance(body["password"], str):
            raise HTTPException(400, "Password must be a string")
        if body.get("password"):
            from src.secret_storage import encrypt
            encrypted_pw = encrypt(body["password"])

        def _mutate_upsert(accounts: list):
            import uuid as _uuid
            if accounts:
                acc = dict(accounts[0])
            else:
                acc = {"id": str(_uuid.uuid4()), "label": "CalDAV"}
            acc["url"] = validated_url
            acc["username"] = username
            if encrypted_pw:
                acc["password"] = encrypted_pw
            new_accounts = [acc] + (accounts[1:] if len(accounts) > 1 else [])
            return {"ok": True}, new_accounts

        return await _mutate_caldav_accounts(owner, _mutate_upsert)

    # ── CalDAV multi-account CRUD ─────────────────────────────────────────────

    @router.get("/config/accounts")
    async def list_caldav_accounts(request: Request):
        """Return all configured CalDAV accounts (passwords never returned)."""
        owner = _require_user(request)
        accounts = await _get_caldav_accounts(owner)
        safe = []
        for acc in accounts:
            pw = acc.get("password") or ""
            has_pw = False
            if pw:
                try:
                    from src.secret_storage import decrypt
                    has_pw = bool(decrypt(pw))
                except Exception:
                    has_pw = bool(pw)
            safe.append({
                "id": acc.get("id", ""),
                "label": acc.get("label", "") or acc.get("url", ""),
                "url": acc.get("url", "") or "",
                "username": acc.get("username", "") or "",
                "has_password": has_pw,
            })
        return {"accounts": safe}

    @router.post("/config/accounts", dependencies=[Depends(person_only)])
    async def add_caldav_account(request: Request):
        """Add a new CalDAV account."""
        import uuid as _uuid
        owner = _require_user(request)
        body = await _json_object_body(request)
        from src.caldav_sync import validate_caldav_url
        try:
            url = validate_caldav_url(body.get("url", ""))
        except ValueError as e:
            raise HTTPException(400, str(e))
        if not isinstance(body.get("password"), str) or not body["password"]:
            raise HTTPException(400, "Password must be a nonempty string")
        from src.secret_storage import encrypt
        new_acc = {
            "id": str(_uuid.uuid4()),
            "label": (body.get("label") or "").strip() or "CalDAV",
            "url": url,
            "username": (body.get("username") or "").strip(),
            "password": encrypt(body["password"]),
        }

        def _mutate_add(accounts: list):
            new_accounts = list(accounts)
            new_accounts.append(new_acc)
            return {"ok": True, "id": new_acc["id"]}, new_accounts

        return await _mutate_caldav_accounts(owner, _mutate_add)

    @router.put("/config/accounts/{account_id}", dependencies=[Depends(person_only)])
    async def update_caldav_account(account_id: str, request: Request):
        """Update an existing CalDAV account by id."""
        owner = _require_user(request)
        body = await _json_object_body(request)
        validated_url = None
        if body.get("url"):
            from src.caldav_sync import validate_caldav_url
            try:
                validated_url = validate_caldav_url(body["url"])
            except ValueError as e:
                raise HTTPException(400, str(e))
        encrypted_pw = None
        if body.get("password") is not None and not isinstance(body["password"], str):
            raise HTTPException(400, "Password must be a string")
        if body.get("password"):
            from src.secret_storage import encrypt
            encrypted_pw = encrypt(body["password"])

        def _mutate_update(accounts: list):
            idx = next((i for i, a in enumerate(accounts) if a.get("id") == account_id), None)
            if idx is None:
                raise HTTPException(404, "Account not found")
            new_accounts = list(accounts)
            acc = dict(new_accounts[idx])
            if validated_url:
                acc["url"] = validated_url
            if body.get("label") is not None:
                acc["label"] = (body.get("label") or "").strip() or "CalDAV"
            if body.get("username") is not None:
                acc["username"] = (body.get("username") or "").strip()
            if encrypted_pw:
                acc["password"] = encrypted_pw
            new_accounts[idx] = acc
            return {"ok": True}, new_accounts

        return await _mutate_caldav_accounts(owner, _mutate_update)

    @router.delete("/config/accounts/{account_id}")
    async def delete_caldav_account(account_id: str, request: Request):
        """Remove a CalDAV account by id."""
        owner = _require_user(request)

        def _mutate_delete(accounts: list):
            new_accounts = [a for a in accounts if a.get("id") != account_id]
            if len(new_accounts) == len(accounts):
                raise HTTPException(404, "Account not found")
            return {"ok": True}, new_accounts

        return await _mutate_caldav_accounts(owner, _mutate_delete)

    @router.post("/test")
    async def test_connection(request: Request):
        """Probe a CalDAV server with a PROPFIND. Accepts an optional body:
        {url, username, password} to test before saving, or {account_id} to
        test an already-saved account. Falls back to the first saved account
        when nothing is provided."""
        owner = _require_user(request)
        body = await _json_object_body(request)
        url = (body.get("url") or "").strip()
        user = (body.get("username") or "").strip()
        pw = body.get("password") or ""
        if not (url and user and pw):
            # Look up a saved account: by id if supplied, else first account.
            accounts = await _get_caldav_accounts(owner)
            acc = None
            if body.get("account_id"):
                acc = next((a for a in accounts if a.get("id") == body["account_id"]), None)
            if acc is None and accounts:
                acc = accounts[0]
            if acc:
                url = url or (acc.get("url") or "")
                user = user or (acc.get("username") or "")
                if not pw:
                    pw = acc.get("password") or ""
                    if pw:
                        try:
                            from src.secret_storage import decrypt
                            pw = decrypt(pw)
                        except Exception:
                            pass
        if not (url and user and pw):
            return {"ok": False, "error": "Missing URL, username, or password"}
        from src.caldav_sync import validate_caldav_url
        try:
            url = validate_caldav_url(url)
        except ValueError as e:
            from core.log_safety import safe_error_message
            return {"ok": False, "error": safe_error_message("Invalid CalDAV URL", e, logger=logger, public_message="Invalid CalDAV URL")}
        import httpx
        propfind_body = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<d:propfind xmlns:d="DAV:"><d:prop><d:resourcetype/>'
            '</d:prop></d:propfind>'
        )
        try:
            # Build an SSL context that trusts the operator's custom CA bundle
            # (SSL_CERT_FILE / REQUESTS_CA_BUNDLE) so self-signed CalDAV servers
            # pass the pre-flight the same way they pass the real sync.
            # trust_env=False is kept to block proxy/auth env leakage; the CA
            # bundle is loaded explicitly instead.
            import ssl as _ssl
            from urllib.parse import urlsplit as _urlsplit
            from src.tls_policy import context_for as _context_for
            _parts = _urlsplit(url)
            # Strict certificate checks unless an administrator listed this server.
            _ssl_ctx = _context_for(
                _parts.hostname or "", _parts.port or (80 if _parts.scheme == "http" else 443),
            )
            _ca_bundle = _os.environ.get("SSL_CERT_FILE") or _os.environ.get("REQUESTS_CA_BUNDLE")
            if _ca_bundle:
                if _os.path.isfile(_ca_bundle):
                    _ssl_ctx.load_verify_locations(_ca_bundle)
                else:
                    logger.warning("CalDAV test: CA bundle %s not found, using system CAs", _ca_bundle)
            from src.url_safety import SafeAsyncTransport
            from src.caldav_sync import _private_caldav_allowed
            _allow_private_caldav = _private_caldav_allowed()
            if not isinstance(_allow_private_caldav, bool):
                _allow_private_caldav = False
            _caldav_transport = SafeAsyncTransport(block_private=not _allow_private_caldav, verify=_ssl_ctx)
            async with httpx.AsyncClient(
                timeout=float(calendar_limits.caldav_timeout_seconds()),
                follow_redirects=False, trust_env=False,
                verify=_ssl_ctx,
                transport=_caldav_transport,
            ) as cx:
                r = await cx.request(
                    "PROPFIND", url,
                    auth=(user, pw),
                    headers={"Depth": "0", "Content-Type": "application/xml"},
                    content=propfind_body,
                )
                # If the server demands Digest (Baïkal default, SabreDAV-based
                # servers, Radicale with htdigest), the Basic attempt above
                # 401s. Retry once with httpx.DigestAuth so this test matches
                # what the real sync does via caldav.DAVClient in
                # src/caldav_sync.py (which negotiates the scheme).
                if r.status_code == 401 and "digest" in r.headers.get("www-authenticate", "").lower():
                    r = await cx.request(
                        "PROPFIND", url,
                        auth=httpx.DigestAuth(user, pw),
                        headers={"Depth": "0", "Content-Type": "application/xml"},
                        content=propfind_body,
                    )
            # 207 = Multi-Status — standard CalDAV success. 200 also
            # acceptable. Anything else (401/403/404/5xx) means trouble.
            if r.status_code in (200, 207):
                return {"ok": True}
            if r.status_code == 401:
                return {"ok": False, "error": "Auth failed — check username/password"}
            if r.status_code == 403:
                return {"ok": False, "error": "Forbidden — user can't access that URL"}
            if r.status_code == 404:
                return {"ok": False, "error": "Not found — check the URL path"}
            if 300 <= r.status_code < 400:
                return {"ok": False, "error": "Redirects are not followed for CalDAV safety; use the final URL"}
            return {"ok": False, "error": f"HTTP {r.status_code}"}
        except httpx.ConnectError as e:
            from core.log_safety import safe_error_message
            return {"ok": False, "error": safe_error_message("Connection refused", e, logger=logger, public_message="Connection refused")}
        except httpx.TimeoutException:
            return {"ok": False, "error": "Connection timed out"}
        except Exception as e:
            from core.log_safety import safe_error_message
            return {"ok": False, "error": safe_error_message("CalDAV connection failed", e, logger=logger)}

    @router.post("/sync")
    async def sync_caldav_endpoint(request: Request, direction: str = "pull"):
        """Sync events with the configured CalDAV server.
        Returns counts + any per-calendar errors. Called by the frontend
        on calendar open and by the periodic scheduler loop."""
        owner = _require_user(request)
        from src.caldav_sync import sync_caldav_direction
        return await sync_caldav_direction(owner, direction)


    @router.delete("/calendars/{cal_id}")
    async def delete_calendar(request: Request, cal_id: str):
        owner = _require_user(request)
        db = SessionLocal()
        try:
            cal = _get_or_404_calendar(db, cal_id, owner)
            db.query(CalendarEvent).filter(CalendarEvent.calendar_id == cal_id).delete()
            db.delete(cal)
            db.commit()
            return {"ok": True}
        except HTTPException:
            raise
        except Exception as e:
            db.rollback()
            logger.error("Failed to delete calendar %s: %s", cal_id, e)
            raise HTTPException(500, "Failed to delete calendar")
        finally:
            db.close()


    @router.get("/calendars")
    async def list_calendars(request: Request):
        owner = _require_user(request)
        db = SessionLocal()
        try:
            _ensure_default_calendar(db, owner)
            # Listing calendars intentionally lazily creates a durable default.
            # Other callers commit it with the event they are creating.
            db.commit()
            cals = db.query(CalendarCal).filter(CalendarCal.owner == owner).all()
            return {"calendars": [
                {"name": c.name, "href": c.id, "color": c.color, "source": c.source}
                for c in cals
            ]}
        except HTTPException:
            raise
        except Exception as e:
            db.rollback()
            logger.error("Failed to list calendars: %s", e)
            raise HTTPException(500, "Failed to list calendars")
        finally:
            db.close()

    @router.get("/events")
    async def list_events(request: Request, start: str, end: str, calendar: str = ""):
        owner = _require_user(request)
        try:
            start_dt = _parse_dt(start)
            end_dt = _parse_dt(end)
        except ValueError:
            # A malformed range (e.g. a stray "NaN-NaN-NaN" from the client)
            # shouldn't spam the user with an error notification on every poll —
            # just log it and return no events for this window.
            logger.warning("list_events: unparseable range start=%r end=%r", start, end)
            return {"events": []}
        db = SessionLocal()
        try:
            # Scope events to calendars owned by the caller.
            # Non-recurring events must overlap the query window; recurring
            # events (with RRULE) whose base dtstart is before the window end
            # are fetched so their actual occurrences can be expanded
            # server-side and appear in every year they repeat, not just the
            # DTSTART year.
            q = db.query(CalendarEvent).join(CalendarCal).filter(
                CalendarEvent.status != "cancelled",
                CalendarCal.owner == owner,
                or_(
                    # Non-recurring: event times must overlap the query window
                    and_(
                        or_(CalendarEvent.rrule == "", CalendarEvent.rrule.is_(None)),
                        CalendarEvent.dtstart < end_dt,
                        CalendarEvent.dtend > start_dt,
                    ),
                    # Recurring: dtstart before window end — RRULE expansion
                    # generates the actual occurrences within the window
                    and_(
                        CalendarEvent.rrule.isnot(None),
                        CalendarEvent.rrule != "",
                        CalendarEvent.dtstart < end_dt,
                    ),
                ),
            )
            if calendar:
                q = q.filter(
                    (CalendarEvent.calendar_id == calendar) |
                    (CalendarCal.name == calendar)
                )
            events = q.order_by(CalendarEvent.dtstart).all()

            # Expand recurring events into individual occurrences.
            expanded = []
            for e in events:
                expanded.extend(_expand_rrule(e, start_dt, end_dt, db=db, owner=owner))

            # Sort by occurrence start time for consistent frontend ordering.
            truncated = any(e.get("truncated") for e in expanded)
            expanded.sort(key=lambda d: d["dtstart"])
            response: dict = {"events": expanded}
            if truncated:
                response["truncated"] = True
            return response
        except HTTPException:
            raise
        except Exception as e:
            logger.error("Failed to list events: %s", e)
            raise HTTPException(500, "Failed to list events")
        finally:
            db.close()

    @router.post("/events")
    async def create_event(request: Request, data: EventCreate):
        owner = _require_user(request)
        db = SessionLocal()
        try:
            _reserve_calendar_uploads(db, request, data.color, data.description, data.location)
            cal = None
            if data.calendar_href:
                cal = db.query(CalendarCal).filter(CalendarCal.id == data.calendar_href).first()
                # Reject calendars that aren't owned by the caller. The
                # previous `if cal and cal.owner and ...` check silently
                # passed null-owner (legacy) rows, letting any authenticated
                # user write events into them. Same null-owner gate as
                # `_get_or_404_calendar`.
                if cal and (cal.owner is None or cal.owner != owner):
                    raise HTTPException(404, "Calendar not found")
            if not cal:
                cal = _ensure_default_calendar(db, owner)

            uid = str(uuid.uuid4())
            # Use the tz-detecting parser so events posted with an offset
            # (e.g. "2026-05-13T10:00:00+09:00" or "...Z") get stored as UTC
            # and flagged for proper Z-suffix on read-back.
            dtstart, _is_utc = _parse_dt_pair(data.dtstart)
            if data.dtend:
                dtend, _end_utc = _parse_dt_pair(data.dtend)
                # If start was tz-aware but end was naive (or vice-versa),
                # trust whichever flag is True — they should match.
                _is_utc = _is_utc or _end_utc
            elif data.all_day:
                dtend = dtstart + timedelta(days=1)
            else:
                dtend = dtstart + timedelta(hours=1)

            ev = CalendarEvent(
                uid=uid,
                calendar_id=cal.id,
                summary=data.summary,
                description=data.description,
                location=data.location,
                dtstart=dtstart,
                dtend=dtend,
                all_day=data.all_day,
                is_utc=_is_utc and not data.all_day,
                tzid=_valid_tzid(data.tzid) if _is_utc and not data.all_day else None,
                rrule=data.rrule or "",
                color=data.color or None,
                reminder_minutes=max(0, int(data.reminder_minutes)) if data.reminder_minutes is not None else None,
                caldav_sync_pending="create" if cal.source == "caldav" else None,
            )
            db.add(ev)
            reminder = None
            if data.reminder_minutes is not None:
                reminder = _create_calendar_reminder_for_event(db, owner, ev, data.reminder_minutes)
            db.commit()
            db.refresh(ev)
            if cal.source == "caldav":
                await _push_caldav_event_after_commit(owner, uid, "create")
            return {
                "ok": True,
                "uid": uid,
                "event": _event_to_dict(ev, db=db, owner=owner),
                "reminder": reminder,
            }
        except HTTPException:
            raise
        except Exception as e:
            db.rollback()
            logger.error("Failed to create event: %s", e)
            raise HTTPException(500, "Failed to create event")
        finally:
            db.close()

    @router.get("/events/{uid}")
    async def get_event(request: Request, uid: str):
        owner = _require_user(request)
        db = SessionLocal()
        try:
            base_uid = _resolve_base_uid(uid)
            ev = _get_or_404_event(db, base_uid, owner)
            return {"event": _event_to_dict(ev, db=db, owner=owner)}
        finally:
            db.close()

    @router.put("/events/{uid}")
    async def update_event(request: Request, uid: str, data: EventUpdate):
        owner = _require_user(request)
        try:
            base_uid = _resolve_base_uid(uid)
        except ValueError as e:
            raise HTTPException(400, str(e))
        db = SessionLocal()
        try:
            _reserve_calendar_uploads(db, request, data.color, data.description, data.location)
            ev = _get_or_404_event(db, base_uid, owner)
            scope = (data.scope or "series").strip().lower()
            if scope not in {"series", "occurrence", "instance", "following"}:
                raise HTTPException(400, "scope must be 'series', 'occurrence' or 'following'")
            occurrence_key = _occurrence_exdate_key(uid, ev) if ev.rrule else ""
            if scope == "following" and occurrence_key:
                split = await _update_following(db, owner, ev, occurrence_key, data)
                if split is not None:
                    return split
                # The first occurrence: "this and following" is the series.
            elif scope != "series" and occurrence_key:
                return await _update_occurrence(db, owner, ev, occurrence_key, data)
            # Without an occurrence (a non-recurring event) the scope is moot.
            previous_summary = ev.summary
            if data.summary is not None:
                ev.summary = data.summary
            if data.description is not None:
                ev.description = data.description
            if data.location is not None:
                ev.location = data.location
            new_start = new_end = None
            _s_utc = _e_utc = False
            if data.dtstart is not None:
                new_start, _s_utc = _parse_dt_pair(data.dtstart)
            if data.dtend is not None:
                new_end, _e_utc = _parse_dt_pair(data.dtend)
            occ = None
            if occurrence_key and (new_start is not None or new_end is not None):
                occ = calendar_ical.find_occurrence(
                    _series_fields(ev), getattr(ev, "ical_raw", None), occurrence_key
                )
                if occ is not None and (
                    occ.aware != (_s_utc or _e_utc)
                    or (data.all_day is not None and bool(data.all_day) != bool(ev.all_day))
                ):
                    occ = None  # times in another form: keep the absolute edit
            if occ is not None:
                # A series edit made from one occurrence (the event form)
                # moves the series by the same amount instead of moving its
                # first occurrence onto the edited one.
                shifted = ev.dtstart + (new_start - occ.start) if new_start is not None else ev.dtstart
                if new_end is not None:
                    ev.dtend = shifted + (new_end - (new_start if new_start is not None else occ.start))
                else:
                    ev.dtend = shifted + (ev.dtend - ev.dtstart)
                ev.dtstart = shifted
            else:
                if new_start is not None:
                    ev.dtstart = new_start
                if new_end is not None:
                    ev.dtend = new_end
            # When the incoming payload carries tz info, mark the row as
            # UTC-stored so the serializer adds Z. Don't flip the flag off if
            # start arrives naive but end was UTC — only escalate.
            if _s_utc or _e_utc:
                ev.is_utc = True
            if data.all_day is not None:
                ev.all_day = data.all_day
                if data.all_day:
                    ev.is_utc = False  # all-day stays date-only
            if data.rrule is not None:
                ev.rrule = data.rrule
            if data.tzid is not None and ev.is_utc and not ev.all_day:
                # An invalid or UTC zone clears the tzid (expand in UTC).
                ev.tzid = _valid_tzid(data.tzid)
            if data.color is not None:
                ev.color = data.color if data.color else None
            reminder = None
            reminder_fields = getattr(data, "model_fields_set", getattr(data, "__fields_set__", set()))
            if "reminder_minutes" in reminder_fields:
                _delete_calendar_reminders_for_event(db, owner, ev, summary=previous_summary)
                ev.reminder_minutes = (
                    max(0, int(data.reminder_minutes)) if data.reminder_minutes is not None else None
                )
                if data.reminder_minutes is not None:
                    reminder = _create_calendar_reminder_for_event(db, owner, ev, data.reminder_minutes)
            is_caldav = ev.calendar and ev.calendar.source == "caldav"
            if is_caldav:
                ev.caldav_sync_pending = "update"
            db.commit()
            db.refresh(ev)
            if is_caldav:
                await _push_caldav_event_after_commit(owner, base_uid, "update")
            return {
                "ok": True,
                "event": _event_to_dict(ev, db=db, owner=owner),
                "reminder": reminder,
            }
        except HTTPException:
            raise
        except Exception as e:
            db.rollback()
            logger.error("Failed to update event: %s", e)
            raise HTTPException(500, "Failed to update event")
        finally:
            db.close()

    @router.delete("/events/{uid}")
    async def delete_event(request: Request, uid: str, scope: str = "series"):
        owner = _require_user(request)
        try:
            base_uid = _resolve_base_uid(uid)
        except ValueError as e:
            raise HTTPException(400, str(e))
        db = SessionLocal()
        try:
            ev = _get_or_404_event(db, base_uid, owner)
            is_occurrence_delete = scope in {"occurrence", "instance"} and "::" in uid and bool(ev.rrule)
            is_caldav = ev.calendar and ev.calendar.source == "caldav"
            if scope in {"occurrence", "instance"} and not is_occurrence_delete:
                raise HTTPException(400, "Occurrence delete requires a recurring occurrence uid")
            if scope not in {"series", "occurrence", "instance", "following"}:
                raise HTTPException(400, "scope must be 'series', 'occurrence' or 'following'")
            if scope == "following" and "::" in uid and ev.rrule:
                # Delete this and every later occurrence: end the rule before
                # it. From the first occurrence that is the whole series.
                key = _occurrence_exdate_key(uid, ev)
                occ = calendar_ical.find_occurrence(_series_fields(ev), getattr(ev, "ical_raw", None), key)
                if occ is None:
                    raise HTTPException(404, "Occurrence not found")
                if not _is_first_occurrence(ev, occ):
                    _end_series_before(ev, occ)
                    if is_caldav:
                        ev.caldav_sync_pending = "update"
                    db.commit()
                    if is_caldav:
                        await _push_caldav_event_after_commit(owner, base_uid, "update")
                    return {"ok": True, "scope": "following", "rrule": ev.rrule}
            if is_occurrence_delete:
                key = _occurrence_exdate_key(uid, ev)
                if not key:
                    raise HTTPException(400, "Invalid recurring occurrence uid")
                exdates = _recurrence_exdates(ev)
                if key not in exdates:
                    exdates.append(key)
                ev.recurrence_exdates = json.dumps(sorted(exdates))
                if is_caldav:
                    ev.caldav_sync_pending = "update"
                db.commit()
                if is_caldav:
                    await _push_caldav_event_after_commit(owner, base_uid, "update")
                return {"ok": True, "scope": "occurrence", "exdate": key}
            if is_caldav:
                _record_caldav_delete_tombstone(db, ev, owner)
            _delete_calendar_reminders_for_event(db, owner, ev)
            db.delete(ev)
            db.commit()
            if is_caldav:
                await _push_caldav_event_after_commit(owner, base_uid, "delete")
            return {"ok": True}
        except HTTPException:
            raise
        except Exception as e:
            db.rollback()
            logger.error("Failed to delete event: %s", e)
            raise HTTPException(500, "Failed to delete event")
        finally:
            db.close()

    @router.post("/calendars")
    async def create_calendar(request: Request, name: str = "Imported", color: str = "#5b8abf"):
        owner = _require_user(request)
        db = SessionLocal()
        try:
            _reserve_calendar_uploads(db, request, color)
            cal = CalendarCal(
                id=str(uuid.uuid4()),
                owner=owner,
                name=name,
                color=color,
                source="local",
            )
            db.add(cal)
            db.commit()
            return {"ok": True, "id": cal.id, "name": cal.name, "color": cal.color}
        except HTTPException:
            raise
        except Exception as e:
            db.rollback()
            logger.error("Failed to create calendar: %s", e)
            raise HTTPException(500, "Failed to create calendar")
        finally:
            db.close()

    @router.put("/calendars/{cal_id}")
    async def update_calendar(request: Request, cal_id: str, name: str = None, color: str = None):
        owner = _require_user(request)
        db = SessionLocal()
        try:
            _reserve_calendar_uploads(db, request, color)
            cal = _get_or_404_calendar(db, cal_id, owner)
            if name is not None:
                cal.name = name
            if color is not None:
                cal.color = color
            db.commit()
            return {"ok": True}
        except HTTPException:
            raise
        except Exception as e:
            db.rollback()
            logger.error("Failed to update calendar: %s", e)
            raise HTTPException(500, "Failed to update calendar")
        finally:
            db.close()


    # Hard cap on ICS upload (ICS_MAX_BYTES, default 10 MB). Loading the whole
    # file into memory is unavoidable with python-icalendar, so an unbounded
    # upload would OOM.

    @router.post("/import")
    async def import_ics(request: Request, file: UploadFile = File(...), calendar_name: str = ""):
        """Import events from an .ics file (scoped to caller's account)."""
        from icalendar import Calendar as iCal

        owner = _require_user(request)
        db = SessionLocal()
        try:
            content = await read_upload_limited(file, ICS_MAX_BYTES, "ICS file")
            try:
                cal_data = iCal.from_ical(content)
            except Exception as e:
                raise HTTPException(400, f"Invalid ICS file: {e}")

            # Sanitize display name — length cap + strip control chars
            raw_name = calendar_name.strip() or re.sub(r"\.(?:calendar|ics|ical)$", "", file.filename or "", flags=re.IGNORECASE).replace("_", " ").strip() or "Imported"
            cal_display = "".join(c for c in raw_name if c.isprintable())[:120] or "Imported"

            target_cal = db.query(CalendarCal).filter(
                CalendarCal.name == cal_display,
                CalendarCal.owner == owner,
            ).first()
            if not target_cal:
                target_cal = CalendarCal(
                    id=str(uuid.uuid4()),
                    owner=owner,
                    name=cal_display,
                    color="#7c4dff",
                    source="import",
                )
                db.add(target_cal)
                db.commit()
                db.refresh(target_cal)

            imported = skipped = repaired = 0
            event_uids = []
            timezones = [c for c in cal_data.walk() if c.name == "VTIMEZONE"]
            # A recurring master and its RECURRENCE-ID overrides import as
            # one row; the overrides are kept in its stored iCalendar and
            # applied at expansion (they used to become extra rows that
            # duplicated the occurrences they replace).
            for comp, overrides in calendar_ical.group_vevents(cal_data):
                # Generate a fresh uid for each import. The old code reused
                # the VEVENT uid from the file, which leaked across users:
                # a uid present on ANY user's calendar caused this user's
                # row to be silently skipped (and enabled enumeration).
                # Using a fresh uuid scopes uniqueness per-row.
                uid_val = str(uuid.uuid4())
                dtstart = comp.get("dtstart")
                if not dtstart:
                    skipped += 1
                    continue

                # Dedup INSIDE this user's target calendar only — same
                # source-uid + same dtstart in the same target = duplicate.
                source_uid = str(comp.get("uid", "")) or None
                if source_uid:
                    src_dtstart = dtstart.dt
                    # Normalize to the SAME naive form import_ics stores, so a
                    # re-import of a tz-aware event matches the existing row.
                    # The old code stripped tzinfo WITHOUT converting to UTC
                    # (wall clock), while storage converts to UTC first, so
                    # every re-import of a TZID event created a duplicate.
                    naive_src = _ics_naive_dtstart(src_dtstart)
                    existing = (
                        db.query(CalendarEvent)
                        .filter(
                            CalendarEvent.calendar_id == target_cal.id,
                            CalendarEvent.dtstart == naive_src,
                            CalendarEvent.summary == str(comp.get("summary", "")),
                        )
                        .first()
                    )
                    if existing:
                        # An import predating the clamp below may have stored
                        # this same event with a non-positive duration, which
                        # the list_events overlap filter hides. Re-importing
                        # lands here and would skip without touching that row,
                        # so the event would stay invisible. Backfill the clamp
                        # onto the stored row before skipping it.
                        fixed_end = _ensure_positive_duration(
                            existing.dtstart, existing.dtend, bool(existing.all_day)
                        )
                        if fixed_end != existing.dtend:
                            existing.dtend = fixed_end
                            repaired += 1
                        event_uids.append(existing.uid)
                        skipped += 1
                        continue

                dt_val = dtstart.dt
                all_day = isinstance(dt_val, date) and not isinstance(dt_val, datetime)
                # For timed events, preserve the source timezone by converting
                # to UTC before stripping tzinfo (DB stores naive). We mark
                # the row with is_utc=True so the serializer adds the Z
                # suffix on output — without this, the frontend would parse
                # the naive ISO as the user's CURRENT local, which is exactly
                # the bug where imported events fire reminders at wrong times.
                from datetime import timezone as _tz
                row_is_utc = False
                if all_day:
                    start_dt = datetime(dt_val.year, dt_val.month, dt_val.day)
                    dtend = comp.get("dtend")
                    end_dt = datetime(dtend.dt.year, dtend.dt.month, dtend.dt.day) if dtend else start_dt + timedelta(days=1)
                else:
                    if hasattr(dt_val, 'tzinfo') and dt_val.tzinfo is not None:
                        start_dt = dt_val.astimezone(_tz.utc).replace(tzinfo=None)
                        row_is_utc = True
                    else:
                        start_dt = dt_val
                    dtend = comp.get("dtend")
                    if dtend:
                        d_end = dtend.dt
                        if hasattr(d_end, 'tzinfo') and d_end.tzinfo is not None:
                            end_dt = d_end.astimezone(_tz.utc).replace(tzinfo=None)
                        else:
                            end_dt = d_end
                    else:
                        end_dt = start_dt + timedelta(hours=1)

                end_dt = _ensure_positive_duration(start_dt, end_dt, all_day)

                ev = CalendarEvent(
                    uid=uid_val,
                    calendar_id=target_cal.id,
                    summary=str(comp.get("summary", "")),
                    description=str(comp.get("description", "")),
                    location=str(comp.get("location", "")),
                    dtstart=start_dt,
                    dtend=end_dt,
                    all_day=all_day,
                    is_utc=row_is_utc,
                    rrule=(comp.get("rrule").to_ical().decode() if comp.get("rrule") else ""),
                    tzid=None if all_day else _source_tzid(dt_val),
                    ical_raw=calendar_ical.series_text(uid_val, comp, overrides, timezones),
                    reminder_minutes=calendar_alarms.reminder_minutes(comp),
                )
                db.add(ev)
                if ev.reminder_minutes is not None:
                    # Delivered like a reminder set in the form; past
                    # events get none.
                    _create_calendar_reminder_for_event(db, owner, ev, ev.reminder_minutes)
                event_uids.append(uid_val)
                imported += 1

            db.commit()
            return {
                "ok": True,
                "imported": imported,
                "skipped": skipped,
                "repaired": repaired,
                "calendar": cal_display,
                "calendar_id": target_cal.id,
                "event_uids": event_uids,
            }
        except HTTPException:
            raise
        except Exception as e:
            db.rollback()
            logger.error("Failed to import ICS: %s", e)
            raise HTTPException(500, "Failed to import ICS")
        finally:
            db.close()

    @router.get("/export/{cal_id}")
    async def export_ics(request: Request, cal_id: str):
        """Export a calendar as .ics file."""
        from fastapi.responses import Response

        owner = _require_user(request)
        db = SessionLocal()
        try:
            cal = _get_or_404_calendar(db, cal_id, owner)
            events = db.query(CalendarEvent).filter(
                CalendarEvent.calendar_id == cal_id,
                CalendarEvent.status != "cancelled",
            ).all()

            ics_data = _export_calendar_text(cal, events, db=db, owner=owner)
            download_name = _safe_ics_filename(cal.name)
            return Response(
                content=ics_data,
                media_type="text/calendar",
                headers={
                    "Content-Disposition": f'attachment; filename="{download_name}"',
                    "X-Content-Type-Options": "nosniff",
                },
            )
        except HTTPException:
            raise
        except Exception as e:
            logger.error("Failed to export ICS: %s", e)
            raise HTTPException(500, "Failed to export ICS")
        finally:
            db.close()

    @router.post("/quick-parse")
    async def quick_parse(request: Request):
        """Parse a natural-language event description into structured fields.

        Input: {"text": "lunch with sara friday 1pm downtown", "tz": "America/New_York"}
        Output: {"ok": true, "event": {"summary", "dtstart", "dtend",
                  "all_day", "location", "description"}, "confidence": 0.0-1.0}

        Anchored on the server's current date/time so phrases like
        "tomorrow", "next Tuesday", "in 30 minutes" resolve correctly.
        Uses the "utility" endpoint (small / fast model) to keep latency low.
        """
        owner = _require_user(request)
        from src.endpoint_resolver import resolve_endpoint
        from src.llm_core import llm_call_async
        from src.text_helpers import strip_think
        import json as _json
        import re as _re

        body = await request.json()
        text = (body.get("text") or "").strip()
        if not text:
            raise HTTPException(400, "text is required")
        from src.user_time import (
            clear_user_time_context,
            current_datetime_prompt,
            now_user_local,
            set_user_tz_name,
            set_user_tz_offset,
        )

        clear_user_time_context()
        tz_hint = (body.get("tz") or "").strip()
        if body.get("tz_offset") is not None:
            set_user_tz_offset(body.get("tz_offset"))
        if tz_hint:
            set_user_tz_name(tz_hint)

        url, model, headers = resolve_endpoint("utility", owner=owner or None)
        if not url:
            url, model, headers = resolve_endpoint("default", owner=owner or None)
        if not url or not model:
            return {"ok": False, "error": "No LLM endpoint configured"}

        now = now_user_local()
        now_iso = now.strftime("%Y-%m-%dT%H:%M:%S")
        # The model gets only the schema it needs to fill out; we re-validate
        # everything client-side too.
        system_prompt = (
            current_datetime_prompt()
            + "You are a calendar event parser. Read the user's one-line "
            "description and emit STRICT JSON describing the event. "
            f"The current user-local timestamp is {now_iso}. "
            + "Resolve relative dates (\"tomorrow\", \"friday\", \"next monday\", "
              "\"in 30 minutes\") against today. Default duration is 60 minutes "
              "when no end time is given. If the text mentions a date with no "
              "time, treat it as an all-day event.\n\n"
              "Output ONLY this JSON shape, nothing else:\n"
              "{\n"
              '  "summary": "<event title, capitalized>",\n'
              '  "dtstart": "<YYYY-MM-DDTHH:MM:00>",\n'
              '  "dtend":   "<YYYY-MM-DDTHH:MM:00>",\n'
              '  "all_day": <true|false>,\n'
              '  "location": "<place or empty>",\n'
              '  "description": "",\n'
              '  "confidence": <0.0-1.0>\n'
              "}\n"
              "For all-day events use \"YYYY-MM-DD\" (no time) for both fields."
        )

        try:
            raw = await llm_call_async(
                url=url, model=model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": text},
                ],
                headers=headers,
                temperature=0.0,
                max_tokens=calendar_limits.event_parse_max_tokens(),
                timeout=quick_llm_timeout(calendar_limits.event_parse_timeout_seconds(), url),
            )
        except Exception as e:
            from core.log_safety import safe_error_message
            return {"ok": False, "error": safe_error_message("LLM call failed", e, logger=logger)}

        cleaned = strip_think(raw or "", prose=False, prompt_echo=True)
        cleaned = _re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=_re.MULTILINE).strip()
        m = _re.search(r"\{[\s\S]*\}", cleaned)
        if not m:
            return {"ok": False, "error": "Could not extract JSON", "raw": cleaned[:400]}
        try:
            parsed = _json.loads(m.group())
        except Exception as e:
            from core.log_safety import safe_error_message
            return {"ok": False, "error": safe_error_message("Invalid JSON response", e, logger=logger, public_message="Invalid JSON"), "raw": cleaned[:400]}

        # Light validation / defaults so the frontend can trust the shape.
        summary = (parsed.get("summary") or text)[:200]
        # Strip stale relative/absolute time tokens that the LLM (or the
        # user's raw input) sometimes leaks into the summary — these
        # would otherwise be displayed verbatim in reminder notifications
        # that fire much later, when "in 29 min" is no longer true. The
        # actual timing lives in dtstart/dtend.
        summary = " ".join(summary.split())
        summary = _re.sub(r'\bin \d+ ?(?:min|minute|hour|hr|day)s?\b', '', summary, flags=_re.IGNORECASE)
        summary = _re.sub(r'\( ?\d{1,2}:\d{2} ?\)', '', summary)
        summary = _re.sub(r'\b\d{1,2}(?::\d{2})? ?(?:am|pm)\b', '', summary, flags=_re.IGNORECASE)
        summary = _re.sub(r' @ (?=\d)', ' ', summary)  # drop "@" when right before a time
        summary = " ".join(summary.split()).strip(' -—,@')
        all_day = bool(parsed.get("all_day"))
        dtstart = (parsed.get("dtstart") or "").strip()
        dtend   = (parsed.get("dtend") or "").strip()
        # Force naive-local on LLM output. The model is anchored on the
        # user's local "now" via the system prompt, so its emitted
        # datetime is already meant to be the user's wall-clock time.
        # Some models append `Z` or a tz offset anyway, which would
        # make `_parse_dt_pair` flag the row as UTC and shift the
        # displayed time forward by the user's tz offset. Strip any
        # trailing tz marker so the time is stored exactly as the LLM
        # wrote it.
        def _strip_tz(s):
            if not s:
                return s
            s = s.strip()
            # Strip "Z"
            if s.endswith('Z') or s.endswith('z'):
                s = s[:-1]
            # Strip "+HH:MM" / "-HH:MM" if it followed a T-time
            s = _re.sub(r'[+-]\d{2}:?\d{2}$', '', s)
            return s
        dtstart = _strip_tz(dtstart)
        dtend   = _strip_tz(dtend)
        if not dtstart:
            return {"ok": False, "error": "Model did not produce a start time", "raw": cleaned[:400]}
        if not dtend:
            # Auto-fill +60 min for timed events; +0 for all-day (single-day).
            try:
                if all_day:
                    dtend = dtstart
                else:
                    dt = datetime.fromisoformat(dtstart)
                    dtend = (dt + timedelta(minutes=_DEFAULT_EVENT_MINUTES)).strftime("%Y-%m-%dT%H:%M:00")
            except Exception:
                dtend = dtstart

        return {
            "ok": True,
            "event": {
                "summary": summary,
                "dtstart": dtstart,
                "dtend": dtend,
                "all_day": all_day,
                "location": (parsed.get("location") or "").strip()[:200],
                "description": (parsed.get("description") or "").strip()[:2000],
            },
            "confidence": float(parsed.get("confidence", _DEFAULT_PARSE_CONFIDENCE) or _DEFAULT_PARSE_CONFIDENCE),
        }

    return router

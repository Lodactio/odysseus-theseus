"""CalDAV write-back: push local create/update/delete out to the remote (#800).

``src/caldav_sync.py`` is a one-way pull (remote → local). So events created,
edited, or deleted in Odysseus on a CalDAV-backed calendar only changed the local
SQLite copy and never reached the server (iCloud/Nextcloud/Radicale/Fastmail) —
they'd silently disappear on the next pull and never show on the user's phone.

This adds the missing write half. The remote calendar URL isn't stored locally
(the local calendar id is a one-way hash of it), so we re-discover the remote
calendar by matching that same hash, then PUT/DELETE the VEVENT via the
`caldav` lib's client. Writes are best-effort: the local DB stays the source of
truth, and a remote failure is reported, never fatal to the local operation.

Updates are non-destructive and conditional: the pull keeps each object's raw
iCalendar text and ETag, write-back patches only the fields Theseus edits and
PUTs with ``If-Match``, and a 412 triggers a field-wise three-way merge with
"server wins" for true conflicts (see ``merge_event_ical``). Creates send
``If-None-Match: *``.

The pure pieces (``build_event_ical``, ``find_remote_calendar``, ``push_event``)
take their inputs by argument so they unit-test against a fake client with no
network.
"""

import asyncio
import logging
from datetime import datetime, timezone
from urllib.parse import quote, urlparse

logger = logging.getLogger(__name__)


def _stable_cal_id(remote_url: str, owner: str = "", account_id: str = "") -> str:
    # Reuse the sync module's hashing so owner+account_id scoping stays consistent.
    from src.caldav_sync import _stable_cal_id as _sync_id
    return _sync_id(remote_url, owner=owner, account_id=account_id)


def _local_tz(ev: dict):
    """The event's IANA zone when its UTC instants should be written as wall
    time with a TZID, else None (UTC is then written as a Z time)."""
    from zoneinfo import ZoneInfo
    name = ev.get("tzid")
    if not name or not ev.get("is_utc") or ev.get("all_day"):
        return None
    try:
        return ZoneInfo(str(name))
    except Exception:
        return None


def _ical_times(ev: dict):
    """DTSTART/DTEND values for ``ev`` as icalendar should serialise them."""
    dtstart = ev["dtstart"]
    dtend = ev["dtend"]
    if ev.get("all_day"):
        return dtstart.date(), dtend.date()
    if ev.get("is_utc"):
        # Stored as naive-UTC instants. Re-attach UTC, then show them in the
        # event's own zone so the server keeps DTSTART;TZID= (DST-safe).
        start = dtstart.replace(tzinfo=timezone.utc)
        end = dtend.replace(tzinfo=timezone.utc)
        zone = _local_tz(ev)
        if zone is not None:
            return start.astimezone(zone), end.astimezone(zone)
        return start, end
    # Legacy naive-local ("floating") time — emit without a TZ.
    return dtstart, dtend


def _exdate_value(ev: dict, exdate: str, dtstart_value=None):
    if ev.get("all_day"):
        return datetime.strptime(exdate[:10], "%Y-%m-%d").date()
    dt = datetime.strptime(exdate[:16], "%Y-%m-%dT%H:%M")
    if not ev.get("is_utc"):
        return dt
    dt = dt.replace(tzinfo=timezone.utc)
    zone = getattr(dtstart_value, "tzinfo", None) or _local_tz(ev)
    return dt.astimezone(zone) if zone is not None else dt


def build_event_ical(ev: dict) -> str:
    """Serialize a local event dict to a VCALENDAR/VEVENT iCalendar string.

    Used only for events the server has never seen. Edits of a pulled event
    go through ``merge_event_ical`` so unmodelled server data survives.

    ``ev`` keys: uid, summary, description, location, dtstart (datetime),
    dtend (datetime), all_day (bool), is_utc (bool), tzid (str), rrule (str),
    recurrence_exdates (list[str]), reminder_minutes (int or None; written
    as one VALARM).
    Mirrors how the pull path interprets is_utc/all_day so a round-trip is stable.
    """
    from icalendar import Calendar, Event as iEvent
    from icalendar.prop import vRecur

    cal = Calendar()
    cal.add("prodid", "-//Odysseus//CalDAV write-back//EN")
    cal.add("version", "2.0")

    ve = iEvent()
    ve.add("uid", ev["uid"])
    ve.add("dtstamp", datetime.now(timezone.utc))
    ve.add("summary", ev.get("summary") or "")
    if ev.get("description"):
        ve.add("description", ev["description"])
    if ev.get("location"):
        ve.add("location", ev["location"])

    start, end = _ical_times(ev)
    ve.add("dtstart", start)
    ve.add("dtend", end)

    if ev.get("rrule"):
        try:
            ve.add("rrule", vRecur.from_ical(ev["rrule"]))
        except Exception:
            logger.debug("CalDAV write-back: skipping unparseable rrule %r", ev.get("rrule"))
    for exdate in ev.get("recurrence_exdates") or []:
        try:
            ve.add("exdate", _exdate_value(ev, exdate, start))
        except Exception:
            logger.debug("CalDAV write-back: skipping unparseable exdate %r", exdate)

    if _local_reminder(ev) is not None:
        from src.calendar_alarms import set_reminder
        set_reminder(ve, _local_reminder(ev), ev.get("summary") or "")

    cal.add_component(ve)
    if _local_tz(ev) is not None:
        cal.add_missing_timezones()
    # Occurrences moved here before the event first reached the server.
    from src.calendar_ical import apply_local_overrides
    apply_local_overrides(cal, ev["uid"], ev.get("local_overrides"))
    return cal.to_ical().decode("utf-8")


# ── In-place patching and three-way merge (vdirsyncer / khard model) ──
#
# Theseus models a handful of VEVENT fields. The server copy carries far more
# (ATTENDEE, VALARM, RECURRENCE-ID overrides, CATEGORIES, X- properties, the
# source TZID). Write-back therefore never rebuilds a pulled event: it parses
# the stored raw object, changes only the fields the user edited, and PUTs the
# whole object back with If-Match. When the server copy changed since the
# pull (412), the fresh copy is merged field by field against the stored base:
#   * a field only Theseus changed takes the local value;
#   * a field only the server changed keeps the server value;
#   * a field both sides changed differently is a conflict. Policy: the
#     server wins and the conflict is logged and returned, so server data is
#     never silently destroyed.
# The reminder is one such field: only the VALARM that maps to
# ``reminder_minutes`` is updated, added or removed (src/calendar_alarms.py);
# every other alarm stays as the server has it.

_MERGE_FIELDS = ("summary", "description", "location", "time", "rrule", "reminder")
# Merged only when the local event carries it (``reminder_minutes`` in ``ev``):
# callers that do not model the reminder leave every alarm as it is.
_OPTIONAL_FIELDS = {"reminder": "reminder_minutes"}


def _norm_rrule(value) -> str:
    from icalendar.prop import vRecur
    text = value.to_ical().decode() if hasattr(value, "to_ical") else str(value or "")
    text = text.strip()
    if not text:
        return ""
    try:
        return vRecur.from_ical(text).to_ical().decode().upper()
    except Exception:
        return text.upper()


def _uid_components(cal, uid: str) -> list:
    from src.calendar_ical import uid_vevents
    return uid_vevents(cal, uid)


def _row_component(cal, uid: str):
    """The VEVENT whose values the pull copied into the local row: the series
    master, else the last VEVENT for this UID (``calendar_ical.row_vevents``,
    used by ``_sync_blocking``). Change detection compares the row against
    it, so both sides share ``calendar_ical.master_vevent``."""
    from src.calendar_ical import master_vevent
    return master_vevent(_uid_components(cal, uid))


def _master_component(cal, uid: str):
    return _row_component(cal, uid)


def _component_fields(comp) -> dict:
    """Field values of a VEVENT, normalised exactly as the pull stores them."""
    from datetime import timedelta
    from src.caldav_sync import _to_utc_naive
    from routes.calendar_routes import _ensure_positive_duration

    time = None
    start_p = comp.get("dtstart")
    if start_p is not None:
        start, all_day = _to_utc_naive(start_p.dt)
        end_p = comp.get("dtend")
        if end_p is not None:
            end, _ = _to_utc_naive(end_p.dt)
        elif all_day:
            end = start + timedelta(days=1)
        else:
            end = start + timedelta(hours=1)
        time = (start, _ensure_positive_duration(start, end, all_day), bool(all_day))
    rrule = comp.get("rrule")
    from src.calendar_alarms import reminder_minutes
    return {
        "summary": str(comp.get("summary", "")),
        "description": str(comp.get("description", "")),
        "location": str(comp.get("location", "")),
        "time": time,
        "rrule": _norm_rrule(rrule) if rrule is not None else "",
        "reminder": reminder_minutes(comp),
    }


def _local_fields(ev: dict) -> dict:
    return {
        "summary": ev.get("summary") or "",
        "description": ev.get("description") or "",
        "location": ev.get("location") or "",
        "time": (ev["dtstart"], ev["dtend"], bool(ev.get("all_day"))),
        "rrule": _norm_rrule(ev.get("rrule") or ""),
        "reminder": _local_reminder(ev),
    }


def _local_reminder(ev: dict):
    value = ev.get("reminder_minutes")
    if value is None:
        return None
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return None


def _set_text(comp, name: str, value: str, *, keep_empty: bool = False) -> None:
    comp.pop(name, None)
    if value or keep_empty:
        comp.add(name, value)


def _apply_field(cal, comp, field: str, ev: dict) -> None:
    from icalendar.prop import vRecur
    if field == "summary":
        _set_text(comp, "summary", ev.get("summary") or "", keep_empty=True)
    elif field in ("description", "location"):
        _set_text(comp, field, ev.get(field) or "")
    elif field == "time":
        start, end = _ical_times(ev)
        for name in ("dtstart", "dtend", "duration"):
            comp.pop(name, None)
        comp.add("dtstart", start)
        comp.add("dtend", end)
    elif field == "rrule":
        comp.pop("rrule", None)
        if ev.get("rrule"):
            comp.add("rrule", vRecur.from_ical(ev["rrule"]))
    elif field == "reminder":
        from src.calendar_alarms import set_reminder
        set_reminder(comp, _local_reminder(ev), ev.get("summary") or "")


def _exdate_keys(comp) -> set:
    from src.caldav_sync import _to_utc_naive
    keys = set()
    raw = comp.get("exdate")
    for prop in (raw if isinstance(raw, list) else [raw] if raw is not None else []):
        for item in getattr(prop, "dts", []) or []:
            value, all_day = _to_utc_naive(item.dt)
            keys.add(value.strftime("%Y-%m-%d") if all_day else value.strftime("%Y-%m-%dT%H:%M"))
    return keys


def _add_exdates(comp, ev: dict) -> bool:
    """Add local skipped occurrences the server copy lacks. Never removes a
    server EXDATE."""
    present = _exdate_keys(comp)
    start_p = comp.get("dtstart")
    added = False
    for exdate in ev.get("recurrence_exdates") or []:
        key = exdate[:10] if ev.get("all_day") else exdate[:16]
        if key in present:
            continue
        try:
            comp.add("exdate", _exdate_value(ev, exdate, start_p.dt if start_p is not None else None))
        except Exception:
            logger.debug("CalDAV write-back: skipping unparseable exdate %r", exdate)
            continue
        present.add(key)
        added = True
    return added


def merge_event_ical(base_raw, target_raw: str, ev: dict):
    """Apply the user's edits in ``ev`` to the server copy ``target_raw``.

    ``base_raw`` is the copy the local row was pulled from. A field counts as
    edited when the local value differs from the base; it is applied only when
    the server still has the base value. ``base_raw=None`` means the base is
    unknown, so every differing field is a conflict (the server wins).

    Returns ``(body, applied, conflicts)``; ``body`` is None when nothing
    needs to be written.
    """
    from icalendar import Calendar

    uid = ev["uid"]
    target = Calendar.from_ical(target_raw)
    row_comp = _row_component(target, uid)
    master = _master_component(target, uid)
    if row_comp is None or master is None:
        raise ValueError("server copy has no VEVENT")
    server = _component_fields(row_comp)
    if base_raw is None:
        base = None
    elif base_raw == target_raw:
        base = server
    else:
        base_comp = _row_component(Calendar.from_ical(base_raw), uid)
        base = _component_fields(base_comp) if base_comp is not None else None
    local = _local_fields(ev)

    applied, conflicts = [], []
    for field in _MERGE_FIELDS:
        if field in _OPTIONAL_FIELDS and _OPTIONAL_FIELDS[field] not in ev:
            continue
        if local[field] == server[field]:
            continue
        if base is not None and local[field] == base[field]:
            continue  # not edited here; the server's change stands
        if base is not None and server[field] == base[field]:
            _apply_field(target, master, field, ev)
            applied.append(field)
        else:
            conflicts.append(field)
    if _add_exdates(master, ev):
        applied.append("exdates")
    from src.calendar_ical import apply_local_overrides, prune_overrides_after_until
    # A series ended here ("this and following" split): overrides past the
    # new UNTIL would otherwise linger on the server as orphan occurrences.
    if "rrule" in applied and prune_overrides_after_until(target, uid, master):
        applied.append("pruned-overrides")
    if apply_local_overrides(target, uid, ev.get("local_overrides")):
        applied.append("overrides")
    if not applied:
        return None, applied, conflicts

    now = datetime.now(timezone.utc)
    for name in ("dtstamp", "last-modified"):
        master.pop(name, None)
        master.add(name, now)
    # Bump SEQUENCE for a rescheduling only when nobody else organises the
    # event (Theseus cannot speak for another organizer).
    if master.get("organizer") is None and {"time", "rrule"} & set(applied):
        try:
            seq = int(master.get("sequence", 0))
        except Exception:
            seq = 0
        master.pop("sequence", None)
        master.add("sequence", seq + 1)
    if "time" in applied and _local_tz(ev) is not None:
        target.add_missing_timezones()
    return target.to_ical().decode("utf-8"), applied, conflicts


def find_remote_calendar(calendars, local_cal_id: str, owner: str = "", account_id: str = ""):
    """Find the remote calendar whose URL hashes to ``local_cal_id``, or None.

    ``owner`` and ``account_id`` must match what was used when the local calendar
    id was originally computed in ``_sync_blocking`` so the hash round-trips."""
    for cal in calendars:
        try:
            if _stable_cal_id(str(cal.url), owner=owner, account_id=account_id) == local_cal_id:
                return cal
        except Exception:
            continue
    return None


def _resource_href(obj) -> str:
    try:
        return str(getattr(obj, "url", "") or "")
    except Exception:
        return ""


def _resource_etag(obj) -> str:
    try:
        etag = getattr(obj, "etag", None)
        if callable(etag):
            etag = etag()
        return str(etag or "")
    except Exception:
        return ""


_ICAL_HEADERS = {"Content-Type": "text/calendar; charset=utf-8"}


def _same_origin(href: str, base: str) -> bool:
    a, b = urlparse(href), urlparse(base)
    return bool(a.scheme and a.netloc) and (a.scheme, a.netloc) == (b.scheme, b.netloc)


def _response_etag(response) -> str:
    headers = getattr(response, "headers", None) or {}
    try:
        return str(headers.get("etag") or headers.get("ETag") or "")
    except Exception:
        return ""


def _dav_put(remote, href: str, body: str, headers: dict):
    """Conditional PUT through the calendar's own (redirect-pinned) client."""
    if not _same_origin(href, str(remote.url)):
        raise ValueError("CalDAV resource is outside the calendar's server")
    response = remote.client.put(href, body, {**_ICAL_HEADERS, **headers})
    return int(getattr(response, "status", 0) or 0), _response_etag(response)


def _dav_get(remote, href: str):
    if not _same_origin(href, str(remote.url)):
        raise ValueError("CalDAV resource is outside the calendar's server")
    response = remote.client.request(href, "GET")
    status = int(getattr(response, "status", 0) or 0)
    body = getattr(response, "raw", "") if 200 <= status < 300 else ""
    if isinstance(body, bytes):
        body = body.decode("utf-8", errors="replace")
    return status, body or "", _response_etag(response)


def _fetch_server_copy(remote, href, uid):
    """``(href, body, etag)`` of the server's current object, or None when it
    is gone. Looks the UID up when the stored href no longer resolves."""
    if href:
        status, body, etag = _dav_get(remote, href)
        if 200 <= status < 300 and body.strip():
            return href, body, etag
        if status not in (404, 410):
            raise RuntimeError(f"CalDAV GET returned {status}")
    from caldav.lib.error import NotFoundError
    try:
        existing = remote.get_event_by_uid(uid)
    except NotFoundError:
        return None
    except Exception:
        logger.debug("CalDAV write-back: UID lookup failed", exc_info=True)
        return None
    found = _resource_href(existing)
    if not found:
        return None
    status, body, etag = _dav_get(remote, found)
    if 200 <= status < 300 and body.strip():
        return found, body, etag
    return None


def _written(remote, href: str, body: str, etag: str, **flags) -> dict:
    """Success result. When the PUT answered without an ETag (the server may
    have rewritten the object), re-read it so the next edit has a true base."""
    if not etag:
        try:
            status, fresh, fresh_etag = _dav_get(remote, href)
            if 200 <= status < 300 and fresh.strip():
                body, etag = fresh, fresh_etag
        except Exception:
            logger.debug("CalDAV write-back: post-PUT re-read failed", exc_info=True)
    return {
        "ok": True, **flags,
        "calendar_url": str(getattr(remote, "url", "") or ""),
        "remote_href": href, "remote_etag": etag or None, "ical_raw": body,
    }


def _create_remote(remote, ev: dict, body: str | None = None, href: str | None = None) -> dict:
    """Create the object with ``If-None-Match: *`` so an existing server copy
    is never overwritten by a create."""
    body = body or build_event_ical(ev)
    target = href or (str(remote.url).rstrip("/") + "/" + quote(ev["uid"], safe="") + ".ics")
    status, etag = _dav_put(remote, target, body, {"If-None-Match": "*"})
    if 200 <= status < 300:
        return _written(remote, target, body, etag, created=True)
    return {"ok": False, "error": f"CalDAV create returned {status}", "status": status}


def _update_remote(remote, ev: dict) -> dict:
    """Patch the stored server copy and PUT it with If-Match; on 412 merge
    against the fresh server copy (see ``merge_event_ical``)."""
    uid = ev["uid"]
    href = ev.get("remote_href") or None
    base_raw = ev.get("ical_raw") or None
    base_etag = ev.get("remote_etag") or None
    if href and not _same_origin(href, str(remote.url)):
        href = None

    if href and base_raw and base_etag:
        try:
            body, applied, _ = merge_event_ical(base_raw, base_raw, ev)
        except Exception:
            logger.warning("CalDAV write-back: stored object unparseable; re-reading server copy")
            base_raw = None
        else:
            if body is None:
                return {"ok": True, "unchanged": True, "calendar_url": str(remote.url),
                        "remote_href": href, "remote_etag": base_etag, "ical_raw": base_raw}
            status, etag = _dav_put(remote, href, body, {"If-Match": base_etag})
            if 200 <= status < 300:
                return _written(remote, href, body, etag, updated=True, applied=applied)
            if status not in (404, 410, 412):
                return {"ok": False, "error": f"CalDAV update returned {status}", "status": status}

    server = _fetch_server_copy(remote, href, uid)
    if server is None:
        # Deleted on the server while edited here: the edit wins, as in
        # vdirsyncer. Recreate from the patched copy so its data survives.
        body = None
        if base_raw:
            try:
                body, _, _ = merge_event_ical(base_raw, base_raw, ev)
                body = body or base_raw
            except Exception:
                body = None
        return _create_remote(remote, ev, body)

    s_href, s_body, s_etag = server
    if base_raw:
        base = base_raw
    elif not base_etag or (s_etag and s_etag == base_etag):
        # No stored copy (rows pulled before raw storage): the server copy is
        # the base when it is unchanged since the pull, or when the server
        # never gave ETags.
        base = s_body
    else:
        base = None
    body, applied, conflicts = merge_event_ical(base, s_body, ev)
    if conflicts:
        logger.warning(
            "CalDAV write-back conflict on %s: server copy kept for %s",
            uid, ", ".join(conflicts),
        )
    if body is None:
        out = _written(remote, s_href, s_body, s_etag, unchanged=True)
    else:
        headers = {"If-Match": s_etag} if s_etag else {}
        status, etag = _dav_put(remote, s_href, body, headers)
        if not 200 <= status < 300:
            return {"ok": False, "status": status,
                    "error": f"CalDAV update returned {status} after merge; will retry"}
        out = _written(remote, s_href, body, etag, updated=True, merged=True, applied=applied)
    if conflicts:
        out["conflicts"] = conflicts
    return out


def push_event(calendars, local_cal_id: str, ev: dict, *, delete: bool = False,
               owner: str = "", account_id: str = "") -> dict:
    """Create/update (or delete) ``ev`` on the matching remote calendar.

    Returns ``{"ok": bool, ...}``. ``calendars`` is the discovered caldav
    calendar list (injected so this is unit-testable with fakes).
    ``owner`` and ``account_id`` are forwarded to ``find_remote_calendar``
    so the URL hash round-trips correctly (#2765).

    Updates patch the stored server copy (``ev["ical_raw"]``) in place and
    send ``If-Match`` with the stored ETag; creates send ``If-None-Match: *``.
    A successful result carries ``ical_raw``/``remote_etag`` to store as the
    next base, and ``conflicts`` when the server copy won a field.
    """
    uid = (ev or {}).get("uid") if isinstance(ev, dict) else None
    if not uid:
        return {"ok": False, "error": "event uid is required"}

    remote = find_remote_calendar(calendars, local_cal_id, owner=owner, account_id=account_id)
    if remote is None:
        return {"ok": False, "error": "remote calendar not found"}
    remote_url = str(getattr(remote, "url", "") or "")

    create_only = bool(ev.get("_create_only")) and not delete
    if create_only:
        from caldav.lib.error import NotFoundError

        # A transport/authentication failure does not prove absence. The
        # pending local event is retried by UID, not by a fresh model call.
        try:
            existing = remote.get_event_by_uid(uid)
        except NotFoundError:
            existing = None
        else:
            if existing is None:
                return {"ok": False, "error": "CalDAV UID lookup returned no result"}
            href = _resource_href(existing)
            if not href:
                return {"ok": False, "error": "CalDAV UID reconciliation lacks resource identity"}
            return {
                "ok": True, "reconciled": True, "calendar_url": remote_url,
                "remote_href": href, "remote_etag": _resource_etag(existing),
            }
        ical = build_event_ical(ev)
        created = remote.save_event(ical, no_overwrite=True)
        if not _resource_href(created):
            return {"ok": False, "error": "CalDAV create returned no resource identity"}
        return {
            "ok": True, "created": True, "calendar_url": remote_url,
            "remote_href": _resource_href(created),
            "remote_etag": _resource_etag(created),
        }

    if delete:
        try:
            existing = remote.get_event_by_uid(uid)
        except Exception:
            existing = None
        if existing is None:
            return {"ok": True, "note": "already absent on remote", "calendar_url": remote_url}
        existing.delete()
        return {
            "ok": True,
            "calendar_url": remote_url,
            "remote_href": _resource_href(existing),
            "remote_etag": _resource_etag(existing),
        }

    return _update_remote(remote, ev)


def _discover_calendars(client):
    """Discover the principal's calendars, falling back to the URL itself —
    same strategy as the pull path."""
    from caldav.lib.error import AuthorizationError, NotFoundError
    try:
        return client.principal().calendars()
    except (AuthorizationError, NotFoundError):
        raise
    except Exception:
        try:
            return [client.calendar(url=str(client.url))]
        except Exception:
            return []


def _writeback_blocking(local_cal_id, ev, delete, url, username, password,
                        owner="", account_id="") -> dict:
    from src.caldav_sync import _build_dav_client
    # Redirects disabled here too: the write-back path opens its own DAVClient,
    # so it needs the same SSRF-via-redirect protection as the pull path.
    client = _build_dav_client(url, username, password)
    try:
        calendars = _discover_calendars(client)
        if not calendars:
            return {"ok": False, "error": "no remote calendars discovered"}
        return push_event(calendars, local_cal_id, ev, delete=delete,
                          owner=owner, account_id=account_id)
    finally:
        client.close()


def _persist_writeback_result(owner: str, calendar_id: str, uid: str, result: dict, *, delete: bool,
                              pushed_overrides=()) -> None:
    from core.database import CalendarCal, CalendarDeletedEvent, CalendarEvent, SessionLocal

    if not uid or not isinstance(result, dict):
        return

    db = SessionLocal()
    try:
        calendar = db.query(CalendarCal).filter(
            CalendarCal.id == calendar_id,
            CalendarCal.owner == owner,
        ).first()
        if calendar and result.get("calendar_url"):
            calendar.caldav_base_url = result.get("calendar_url")

        if delete:
            tombstone = db.query(CalendarDeletedEvent).filter(
                CalendarDeletedEvent.uid == uid,
                CalendarDeletedEvent.owner == owner,
            ).first()
            if result.get("ok"):
                if tombstone:
                    db.delete(tombstone)
            elif tombstone:
                tombstone.last_error = str(result.get("error") or result)[:500]
            db.commit()
            return

        event = (
            db.query(CalendarEvent)
            .join(CalendarCal)
            .filter(CalendarEvent.uid == uid, CalendarCal.owner == owner)
            .first()
        )
        if event and result.get("ok"):
            unpushed = False
            if result.get("remote_href"):
                event.remote_href = result.get("remote_href")
            if "ical_raw" in result:
                # The written object is the base for the next edit; an
                # unknown ETag is cleared rather than left stale. An
                # occurrence moved while this push was in flight stays
                # marked and pending.
                from src.calendar_ical import keep_unpushed_edits
                event.ical_raw, unpushed = keep_unpushed_edits(
                    event.ical_raw, result.get("ical_raw"), pushed_overrides, uid
                )
                event.remote_etag = result.get("remote_etag") or None
            elif result.get("remote_etag"):
                event.remote_etag = result.get("remote_etag")
            event.caldav_sync_pending = "update" if unpushed else None
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("CalDAV write-back metadata persistence failed")
    finally:
        db.close()


async def writeback_event(owner: str, calendar_source: str, calendar_id: str,
                          ev: dict, *, delete: bool = False) -> dict:
    """Best-effort push of a local change to the remote CalDAV server.

    No-ops (``{"skipped": ...}``) when the calendar isn't CalDAV-backed or no
    credentials are configured. Never raises — a remote failure is logged and
    returned, the local DB remaining the source of truth.
    """
    if calendar_source != "caldav":
        return {"skipped": "not a caldav calendar"}
    try:
        from src.caldav_sync import _load_caldav_accounts
        from src.secret_storage import decrypt
        from core.database import CalendarCal, SessionLocal

        accounts = _load_caldav_accounts(owner)
        if not accounts:
            return {"skipped": "caldav not configured"}

        # Find which account owns this calendar.
        acc = None
        if len(accounts) > 1:
            db = SessionLocal()
            try:
                cal_row = db.query(CalendarCal).filter(CalendarCal.id == calendar_id).first()
                cal_account_id = cal_row.account_id if cal_row else None
            finally:
                db.close()
            if cal_account_id:
                acc = next((a for a in accounts if a.get("id") == cal_account_id), None)
        # Fall back to first account (covers single-account and legacy rows with
        # no account_id stamped).
        if acc is None:
            acc = accounts[0]

        url = (acc.get("url") or "").strip()
        user = (acc.get("username") or "").strip()
        pw = decrypt(acc.get("password") or "")
        if not (url and user and pw):
            return {"skipped": "caldav account credentials incomplete"}
        from src.caldav_sync import validate_caldav_url
        try:
            url = validate_caldav_url(url)
        except ValueError as e:
            logger.warning("CalDAV write-back URL rejected: %s", e)
            return {"ok": False, "error": str(e)[:200]}
        acc_id = acc.get("id") or ""
        result = await asyncio.to_thread(
            _writeback_blocking, calendar_id, ev, delete, url, user, pw, owner, acc_id
        )
        _persist_writeback_result(owner, calendar_id, (ev or {}).get("uid", ""), result, delete=delete,
                                  pushed_overrides=(ev or {}).get("local_overrides") or ())
        if not result.get("ok"):
            logger.warning("CalDAV write-back did not apply: %s", result.get("error") or result)
        return result
    except Exception as e:
        logger.exception("CalDAV write-back raised")
        result = {"ok": False, "error": str(e)[:200]}
        _persist_writeback_result(owner, calendar_id, (ev or {}).get("uid", ""), result, delete=delete)
        return result

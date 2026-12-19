"""Events created from the UI, the agent and email invites keep their zone.

They used to be stored as UTC instants with no tzid, so a weekly 09:00 New
York event was expanded in UTC and showed at 10:00 after the March DST change.
The UTC instants stay; the IANA tzid is stored beside them and drives
recurrence expansion and ICS export. Rows without a tzid keep UTC expansion.
"""
import json
import uuid
from datetime import datetime
from email.message import EmailMessage
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

pytest.importorskip("sqlalchemy")
pytest.importorskip("icalendar")

from tests.helpers.import_state import clear_fake_database_modules
from tests.helpers.sqlite_db import make_temp_sqlite

clear_fake_database_modules()

import core.database as cdb  # noqa: E402
import routes.calendar_routes as cr  # noqa: E402
from core.database import CalendarEvent, CrewMember  # noqa: E402

_TS, _ENGINE, _TMPDB = make_temp_sqlite(cdb.Base.metadata)
_NY = ZoneInfo("America/New_York")
_OWNER = "tzid-tester"


@pytest.fixture(autouse=True)
def _bind_temp_db(monkeypatch):
    monkeypatch.setattr(cdb, "SessionLocal", _TS)
    monkeypatch.setattr(cr, "SessionLocal", _TS)
    monkeypatch.setattr(cr, "require_user", lambda request: _OWNER)

    async def no_push(*args, **kwargs):
        return None

    monkeypatch.setattr(cr, "_push_caldav_event_after_commit", no_push)
    from src.user_time import clear_user_time_context
    clear_user_time_context()
    yield
    clear_user_time_context()


def _endpoint(path, method):
    for route in cr.setup_calendar_routes().routes:
        if route.path == path and method in route.methods:
            return route.endpoint
    raise AssertionError(f"no {method} {path}")


def _request():
    return SimpleNamespace(state=SimpleNamespace(current_user=_OWNER))


def _row(uid):
    db = _TS()
    try:
        return db.get(CalendarEvent, uid)
    finally:
        db.close()


async def _create(**fields):
    data = cr.EventCreate(summary="Standup", rrule="FREQ=WEEKLY", **fields)
    res = await _endpoint("/api/calendar/events", "POST")(_request(), data)
    return res["uid"]


async def _local_starts(uid):
    out = await _endpoint("/api/calendar/events", "GET")(
        _request(), start="2026-03-01T00:00:00Z", end="2026-03-20T00:00:00Z",
    )
    return [
        datetime.fromisoformat(e["dtstart"].replace("Z", "+00:00")).astimezone(_NY)
        for e in out["events"] if e["series_uid"] == uid
    ]


async def test_ui_weekly_event_keeps_its_local_hour_across_dst():
    uid = await _create(
        dtstart="2026-03-02T09:00:00-05:00", dtend="2026-03-02T09:30:00-05:00",
        tzid="America/New_York",
    )

    assert _row(uid).tzid == "America/New_York"
    starts = await _local_starts(uid)
    # March 8 is the US DST change; the later Mondays stay at 09:00.
    assert [s.day for s in starts] == [2, 9, 16]
    assert all((s.hour, s.minute) == (9, 0) for s in starts)


async def test_ui_event_without_tzid_keeps_utc_expansion():
    uid = await _create(dtstart="2026-03-02T09:00:00-05:00", dtend="2026-03-02T09:30:00-05:00")

    assert _row(uid).tzid is None
    assert [s.hour for s in await _local_starts(uid)] == [9, 10, 10]


@pytest.mark.parametrize("tzid", ["UTC", "Not/AZone", ""])
async def test_ui_create_ignores_unusable_tzid(tzid):
    uid = await _create(dtstart="2026-03-02T09:00:00-05:00", tzid=tzid)
    assert _row(uid).tzid is None


async def test_ui_update_sets_tzid():
    uid = await _create(dtstart="2026-03-02T09:00:00-05:00", dtend="2026-03-02T09:30:00-05:00")
    update = _endpoint("/api/calendar/events/{uid}", "PUT")

    await update(_request(), uid, cr.EventUpdate(tzid="America/New_York"))

    assert _row(uid).tzid == "America/New_York"
    assert [s.hour for s in await _local_starts(uid)] == [9, 9, 9]


async def test_ics_export_writes_wall_time_with_tzid_and_vtimezone():
    zoned = await _create(
        dtstart="2026-03-02T09:00:00-05:00", dtend="2026-03-02T09:30:00-05:00",
        tzid="America/New_York",
    )
    legacy = await _create(dtstart="2026-03-03T09:00:00-05:00", dtend="2026-03-03T09:30:00-05:00")
    cal_id = _row(zoned).calendar_id

    res = await _endpoint("/api/calendar/export/{cal_id}", "GET")(_request(), cal_id)
    text = res.body.decode()

    from icalendar import Calendar
    parsed = {str(c["uid"]): c for c in Calendar.from_ical(text).walk("VEVENT")}
    assert parsed[zoned]["dtstart"].dt == datetime(2026, 3, 2, 9, 0, tzinfo=_NY)
    assert parsed[zoned]["dtstart"].params["TZID"] == "America/New_York"
    assert parsed[legacy]["dtstart"].to_ical() == b"20260303T140000Z"
    assert text.count("BEGIN:VTIMEZONE") == 1
    assert "TZID:America/New_York" in text


async def _agent_create(**args):
    from src.tools.calendar import do_manage_calendar

    payload = {"action": "create_event", "summary": "Call " + uuid.uuid4().hex,
               "dtstart": "2026-03-02T09:00:00", "rrule": "FREQ=WEEKLY", **args}
    res = await do_manage_calendar(json.dumps(payload), owner=_OWNER)
    assert res.get("exit_code") == 0, res
    return _row(res["uid"])


async def test_agent_event_stores_explicit_iana_zone():
    assert (await _agent_create(timezone="America/New_York")).tzid == "America/New_York"


async def test_agent_event_with_fixed_offset_has_no_tzid():
    assert (await _agent_create(timezone="+05:30")).tzid is None


async def test_agent_event_uses_browser_zone_of_the_chat_request():
    from src.user_time import set_user_timezone
    set_user_timezone("Europe/Berlin", 60)

    ev = await _agent_create()

    assert ev.is_utc and ev.tzid == "Europe/Berlin"


async def test_agent_event_falls_back_to_owner_assistant_zone():
    db = _TS()
    db.add(CrewMember(id=uuid.uuid4().hex, owner=_OWNER, name="Assistant",
                      is_default_assistant=True, timezone="Asia/Tokyo"))
    db.commit()
    db.close()
    try:
        ev = await _agent_create(dtstart="2026-03-02T09:00:00+09:00")
        assert ev.tzid == "Asia/Tokyo"
    finally:
        db = _TS()
        db.query(CrewMember).filter(CrewMember.owner == _OWNER).delete()
        db.commit()
        db.close()


async def test_email_invite_keeps_its_zone(tmp_path, monkeypatch):
    monkeypatch.setattr("src.constants.DATA_DIR", str(tmp_path))
    from routes.email.email_pollers import _import_calendar_attachments

    ics = "\r\n".join([
        "BEGIN:VCALENDAR", "VERSION:2.0", "METHOD:REQUEST", "BEGIN:VEVENT",
        "UID:tz-invite-1", "SEQUENCE:0", "DTSTAMP:20260216T100000Z", "SUMMARY:Sync",
        "DTSTART;TZID=America/New_York:20260302T090000",
        "DTEND;TZID=America/New_York:20260302T093000",
        "RRULE:FREQ=WEEKLY", "END:VEVENT", "END:VCALENDAR", "",
    ])
    msg = EmailMessage()
    msg.set_content("Invitation")
    msg.add_attachment(ics.encode(), maintype="text", subtype="calendar", filename="invite.ics")

    uids, created = await _import_calendar_attachments(
        msg, owner=_OWNER, sender="organizer@example.test", subject="Sync",
    )

    assert created == 1
    ev = _row(uids[0])
    assert ev.tzid == "America/New_York"
    assert ev.dtstart == datetime(2026, 3, 2, 14, 0)
    assert [s.hour for s in await _local_starts(uids[0])] == [9, 9, 9]

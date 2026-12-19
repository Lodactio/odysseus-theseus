"""Two-way VALARM reminders and the stable reminder-note link (research C10).

Pull and import read one VALARM (the one Theseus wrote, else the earliest
start-relative DISPLAY/AUDIO alarm) into ``reminder_minutes``; write-back
updates, adds or removes only that alarm, as a field of the three-way merge;
every other alarm survives. Reminder notes are linked to their event by
``Note.event_uid``; title matching remains only for unlinked legacy notes,
which are linked when found.
"""
import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

pytest.importorskip("sqlalchemy")
pytest.importorskip("icalendar")

from icalendar import Calendar  # noqa: E402
from sqlalchemy import create_engine, inspect, text  # noqa: E402
from sqlalchemy.pool import NullPool  # noqa: E402

from tests.helpers.import_state import clear_fake_database_modules  # noqa: E402
from tests.helpers.sqlite_db import make_temp_sqlite  # noqa: E402

clear_fake_database_modules()

import core.database as cdb  # noqa: E402
import routes.calendar_routes as cr  # noqa: E402
from core.database import CalendarCal, CalendarEvent, Note  # noqa: E402
from src import calendar_alarms  # noqa: E402
from src.caldav_writeback import build_event_ical, merge_event_ical, push_event  # noqa: E402
from tests.test_caldav_writeback_merge import CAL_ID, HREF, FakeCalendar, FakeDav  # noqa: E402

_TS, _ENGINE, _TMPDB = make_temp_sqlite(cdb.Base.metadata)
_OWNER = "valarm-tester"

_START = (datetime.utcnow() + timedelta(days=30)).replace(hour=9, minute=0, second=0, microsecond=0)
_STAMP = _START.strftime("%Y%m%dT%H%M%SZ")
_END_STAMP = (_START + timedelta(minutes=30)).strftime("%Y%m%dT%H%M%SZ")
_ABS_STAMP = (_START - timedelta(days=1)).strftime("%Y%m%dT%H%M%SZ")

_ALARMS = (
    # Absolute and end-relative triggers never map and are never touched.
    f"BEGIN:VALARM\r\nACTION:DISPLAY\r\nDESCRIPTION:Abs\r\nTRIGGER;VALUE=DATE-TIME:{_ABS_STAMP}\r\nEND:VALARM\r\n"
    "BEGIN:VALARM\r\nACTION:DISPLAY\r\nDESCRIPTION:End\r\nTRIGGER;RELATED=END:-PT5M\r\nEND:VALARM\r\n"
    "BEGIN:VALARM\r\nACTION:EMAIL\r\nDESCRIPTION:Mail\r\nSUMMARY:x\r\nATTENDEE:mailto:a@example.com\r\n"
    "TRIGGER:-P2D\r\nEND:VALARM\r\n"
    "BEGIN:VALARM\r\nACTION:DISPLAY\r\nDESCRIPTION:Ten\r\nTRIGGER:-PT10M\r\nEND:VALARM\r\n"
    "BEGIN:VALARM\r\nACTION:AUDIO\r\nTRIGGER:-PT1H\r\nEND:VALARM\r\n"
)


def _ics(alarms=_ALARMS, uid="dentist", summary="Dentist", extra=""):
    return (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Other//EN\r\n"
        f"BEGIN:VEVENT\r\nUID:{uid}\r\nDTSTAMP:20260101T000000Z\r\nSUMMARY:{summary}\r\n"
        f"DTSTART:{_STAMP}\r\nDTEND:{_END_STAMP}\r\n{extra}{alarms}"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    )


def _vevent(body, uid="dentist"):
    return [c for c in Calendar.from_ical(body).walk("VEVENT") if str(c.get("uid")) == uid][0]


def _descriptions(comp):
    return sorted(str(a.get("description", a.get("action"))) for a in comp.walk("VALARM"))


@pytest.fixture(autouse=True)
def _bind_temp_db(monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "core.database", cdb)
    monkeypatch.setattr(cdb, "SessionLocal", _TS)
    monkeypatch.setattr(cr, "SessionLocal", _TS)
    monkeypatch.setattr(cr, "require_user", lambda request: _OWNER)

    async def no_push(*args, **kwargs):
        return None

    monkeypatch.setattr(cr, "_push_caldav_event_after_commit", no_push)
    yield
    db = _TS()
    db.query(Note).delete()
    db.query(CalendarEvent).delete()
    db.query(CalendarCal).delete()
    db.commit()
    db.close()


# ── Mapping ──

def test_earliest_relative_display_or_audio_alarm_maps():
    comp = _vevent(_ics())
    alarm, minutes = calendar_alarms.mapped_alarm(comp)
    assert minutes == 60 and str(alarm["action"]) == "AUDIO"


def test_absolute_end_relative_and_email_alarms_do_not_map():
    only_unmapped = _ALARMS.split("BEGIN:VALARM\r\nACTION:DISPLAY\r\nDESCRIPTION:Ten")[0]
    assert calendar_alarms.reminder_minutes(_vevent(_ics(only_unmapped))) is None
    assert calendar_alarms.reminder_minutes(_vevent(_ics(""))) is None


def test_theseus_alarm_wins_over_an_earlier_one():
    comp = _vevent(_ics())
    calendar_alarms.set_reminder(comp, 1440)  # adopts the 1 h alarm
    assert calendar_alarms.reminder_minutes(comp) == 1440
    comp.add_component(_vevent(_ics("BEGIN:VALARM\r\nACTION:DISPLAY\r\nTRIGGER:-P3D\r\nEND:VALARM\r\n"))
                       .walk("VALARM")[0])
    assert calendar_alarms.reminder_minutes(comp) == 1440


def test_set_reminder_updates_one_alarm_and_clearing_removes_only_it():
    comp = _vevent(_ics())
    before = len(comp.walk("VALARM"))
    assert calendar_alarms.set_reminder(comp, 15)
    assert len(comp.walk("VALARM")) == before
    assert calendar_alarms.reminder_minutes(comp) == 15
    assert calendar_alarms.set_reminder(comp, 15) is False  # idempotent
    assert calendar_alarms.set_reminder(comp, None)
    assert len(comp.walk("VALARM")) == before - 1
    assert _descriptions(comp) == ["Abs", "End", "Mail", "Ten"]

    bare = _vevent(_ics(""))
    assert calendar_alarms.set_reminder(bare, 0, "Dentist")
    assert calendar_alarms.reminder_minutes(bare) == 0


# ── Write-back ──

def _pulled(dav, body, **edits):
    etag = dav.store(HREF, body)
    ev = dict(
        uid="dentist", summary="Dentist", description="", location="",
        dtstart=_START, dtend=_START + timedelta(minutes=30), all_day=False, is_utc=True,
        tzid=None, rrule="", recurrence_exdates=[], remote_href=HREF, remote_etag=etag,
        ical_raw=body, reminder_minutes=60,
    )
    ev.update(edits)
    return ev


def test_reminder_change_is_written_into_the_mapped_alarm_with_if_match():
    dav = FakeDav()
    body = _ics()
    ev = _pulled(dav, body, reminder_minutes=30)

    res = push_event([FakeCalendar(dav)], CAL_ID, ev)

    assert res["ok"] and res["applied"] == ["reminder"]
    assert dav.puts[-1][1]["If-Match"] == ev["remote_etag"]
    written = _vevent(dav.objects[HREF][0])
    assert calendar_alarms.reminder_minutes(written) == 30
    assert len(written.walk("VALARM")) == 5
    assert _descriptions(written).count("Ten") == 1


def test_cleared_reminder_removes_only_the_mapped_alarm():
    dav = FakeDav()
    res = push_event([FakeCalendar(dav)], CAL_ID, _pulled(dav, _ics(), reminder_minutes=None))
    written = _vevent(dav.objects[HREF][0])
    assert res["ok"] and res["applied"] == ["reminder"]
    assert _descriptions(written) == ["Abs", "End", "Mail", "Ten"]


def test_unchanged_reminder_and_callers_without_it_leave_alarms_alone():
    dav = FakeDav()
    assert push_event([FakeCalendar(dav)], CAL_ID, _pulled(dav, _ics())).get("unchanged")
    ev = _pulled(dav, _ics())
    ev.pop("reminder_minutes")
    assert push_event([FakeCalendar(dav)], CAL_ID, ev).get("unchanged")
    assert dav.puts == []


def test_412_server_alarm_change_wins_over_a_local_reminder_change():
    dav = FakeDav()
    ev = _pulled(dav, _ics(), reminder_minutes=30)
    dav.store(HREF, _ics().replace("TRIGGER:-PT1H", "TRIGGER:-PT2H"))

    res = push_event([FakeCalendar(dav)], CAL_ID, ev)

    assert res["ok"] and res["conflicts"] == ["reminder"]
    assert calendar_alarms.reminder_minutes(_vevent(dav.objects[HREF][0])) == 120


def test_412_merges_a_server_location_change_with_a_local_reminder():
    dav = FakeDav()
    ev = _pulled(dav, _ics(), reminder_minutes=5)
    dav.store(HREF, _ics(extra="LOCATION:Clinic\r\n"))

    res = push_event([FakeCalendar(dav)], CAL_ID, ev)

    written = _vevent(dav.objects[HREF][0])
    assert res["ok"] and res["merged"] and "conflicts" not in res
    assert str(written["location"]) == "Clinic"
    assert calendar_alarms.reminder_minutes(written) == 5


def test_new_event_carries_one_valarm():
    body = build_event_ical(dict(
        uid="n1", summary="Call", dtstart=_START, dtend=_START + timedelta(hours=1),
        all_day=False, is_utc=True, reminder_minutes=15,
    ))
    comp = _vevent(body, "n1")
    assert len(comp.walk("VALARM")) == 1
    assert calendar_alarms.reminder_minutes(comp) == 15
    assert merge_event_ical(body, body, dict(
        uid="n1", summary="Call", dtstart=_START, dtend=_START + timedelta(hours=1),
        all_day=False, is_utc=True, reminder_minutes=15,
    ))[0] is None


# ── Pull ──

def _pull(body, etag='"e1"'):
    import src.caldav_sync as sync

    class Obj:
        url = HREF
        data = body

    Obj.etag = etag

    class PullCalendar(FakeCalendar):
        name = "Home"

        def search(self, **_kw):
            return [Obj()]

    client = SimpleNamespace(
        principal=lambda: SimpleNamespace(calendars=lambda: [PullCalendar(FakeDav())]),
        close=lambda: None,
    )
    orig = sync._build_dav_client
    sync._build_dav_client = lambda *a: client
    try:
        return sync._sync_blocking(_OWNER, "https://dav.example.com/cal/home/", "u", "p")
    finally:
        sync._build_dav_client = orig


def _row_and_notes(uid="dentist"):
    db = _TS()
    try:
        row = db.query(CalendarEvent).filter_by(uid=uid).one()
        notes = db.query(Note).filter(Note.owner == _OWNER).all()
        return row, [(n.event_uid, n.due_date) for n in notes]
    finally:
        db.close()


def test_pull_maps_valarm_and_creates_a_linked_reminder_note():
    _pull(_ics())
    row, notes = _row_and_notes()
    assert row.reminder_minutes == 60
    assert notes == [("dentist", (_START - timedelta(hours=1)).isoformat() + "Z")]

    # The server moves the alarm: the note follows. Unchanged pulls keep it.
    _pull(_ics().replace("TRIGGER:-PT1H", "TRIGGER:-PT2H"), '"e2"')
    _pull(_ics().replace("TRIGGER:-PT1H", "TRIGGER:-PT2H"), '"e2"')
    row, notes = _row_and_notes()
    assert row.reminder_minutes == 120
    assert notes == [("dentist", (_START - timedelta(hours=2)).isoformat() + "Z")]

    # Alarm removed on the server: the reminder goes too.
    _pull(_ics(""), '"e3"')
    row, notes = _row_and_notes()
    assert row.reminder_minutes is None and notes == []


def test_pull_keeps_a_pending_local_reminder():
    _pull(_ics())
    db = _TS()
    row = db.query(CalendarEvent).filter_by(uid="dentist").one()
    row.reminder_minutes = 5
    row.caldav_sync_pending = "update"
    db.commit()
    db.close()

    _pull(_ics().replace("TRIGGER:-PT1H", "TRIGGER:-PT2H"), '"e2"')

    row, _ = _row_and_notes()
    assert row.reminder_minutes == 5


def test_pull_leaves_a_legacy_note_only_reminder_alone():
    _pull(_ics(""))
    db = _TS()
    db.add(_legacy_note("legacy", "Dentist", _START - timedelta(minutes=20)))
    db.commit()
    db.close()

    _pull(_ics(""), '"e2"')

    _, notes = _row_and_notes()
    assert len(notes) == 1


# ── Note link ──

def _legacy_note(note_id, summary, due):
    return Note(
        id=note_id, owner=_OWNER, title=f"Calendar reminder: {summary}",
        content="- [ ] x", note_type="todo", label="calendar",
        due_date=due.isoformat() + "Z", source="calendar", archived=False,
    )


def _event(db, uid, summary, minutes=None):
    cal = db.query(CalendarCal).filter_by(id="local").first()
    if cal is None:
        cal = CalendarCal(id="local", owner=_OWNER, name="Personal", source="local")
        db.add(cal)
        db.flush()
    ev = CalendarEvent(uid=uid, calendar_id="local", summary=summary, dtstart=_START,
                       dtend=_START + timedelta(hours=1), is_utc=True, reminder_minutes=minutes)
    db.add(ev)
    return ev


def test_legacy_title_match_is_linked_and_survives_a_rename():
    db = _TS()
    try:
        ev = _event(db, "e1", "Dentist")
        db.add(_legacy_note("n1", "Dentist", _START - timedelta(minutes=15)))
        db.commit()

        assert cr._event_to_dict(ev, db=db, owner=_OWNER)["reminder_minutes"] == 15
        assert db.get(Note, "n1").event_uid == "e1"

        ev.summary = "Orthodontist"
        db.commit()
        out = cr._event_to_dict(ev, db=db, owner=_OWNER)
        assert out["reminder_note_id"] == "n1" and out["has_reminder"]
    finally:
        db.close()


def test_a_note_linked_to_another_event_is_not_taken_by_title():
    db = _TS()
    try:
        _event(db, "e1", "Standup")
        other = _event(db, "e2", "Standup")
        note = _legacy_note("n1", "Standup", _START - timedelta(minutes=10))
        note.event_uid = "e1"
        db.add(note)
        db.commit()

        assert cr._calendar_reminder_for_event(db, _OWNER, other) is None
        assert cr._delete_calendar_reminders_for_event(db, _OWNER, other) == 0
    finally:
        db.close()


def _endpoint(path, method):
    for route in cr.setup_calendar_routes().routes:
        if route.path == path and method in route.methods:
            return route.endpoint
    raise AssertionError(f"no {method} {path}")


def _request():
    return SimpleNamespace(state=SimpleNamespace(current_user=_OWNER))


def test_form_reminder_is_stored_on_the_event_and_linked():
    create = _endpoint("/api/calendar/events", "POST")
    update = _endpoint("/api/calendar/events/{uid}", "PUT")
    out = asyncio.run(create(_request(), cr.EventCreate(
        summary="Call", dtstart=_START.isoformat() + "Z", reminder_minutes=30)))
    uid = out["uid"]
    assert out["event"]["reminder_minutes"] == 30
    asyncio.run(update(_request(), uid, cr.EventUpdate(summary="Call Ann", reminder_minutes=10)))
    row, notes = _row_and_notes(uid)
    assert row.reminder_minutes == 10
    assert [n[0] for n in notes] == [uid]
    asyncio.run(update(_request(), uid, cr.EventUpdate(reminder_minutes=None)))
    row, notes = _row_and_notes(uid)
    assert row.reminder_minutes is None and notes == []


# ── Import and export ──

class _Upload:
    filename = "fixture.ics"

    def __init__(self, text_):
        self._content = text_.encode()

    async def read(self, n=-1):
        return self._content


def test_import_reads_the_alarm_and_export_keeps_every_other_alarm():
    res = asyncio.run(_endpoint("/api/calendar/import", "POST")(
        _request(), file=_Upload(_ics()), calendar_name="Fixture"))
    uid = res["event_uids"][0]
    row, notes = _row_and_notes(uid)
    assert row.reminder_minutes == 60
    assert [n[0] for n in notes] == [uid]

    db = _TS()
    row = db.get(CalendarEvent, uid)
    row.reminder_minutes = 45
    db.commit()
    db.close()

    exported = asyncio.run(_endpoint("/api/calendar/export/{cal_id}", "GET")(_request(), res["calendar_id"]))
    comp = [c for c in Calendar.from_ical(exported.body).walk("VEVENT")][0]
    assert calendar_alarms.reminder_minutes(comp) == 45
    assert len(comp.walk("VALARM")) == 5
    assert "Abs" in _descriptions(comp) and "End" in _descriptions(comp)


# ── Migration ──

def test_migration_adds_link_columns_and_fills_reminders_from_stored_alarms(monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}", poolclass=NullPool)
    cdb.Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(text("DROP INDEX IF EXISTS ix_notes_event_uid"))
        conn.execute(text("ALTER TABLE notes DROP COLUMN event_uid"))
        conn.execute(text("ALTER TABLE calendar_events DROP COLUMN reminder_minutes"))
        conn.execute(text("INSERT INTO calendars (id, owner, name, created_at, updated_at) "
                          "VALUES ('c', 'o', 'C', '2026-01-01', '2026-01-01')"))
        for uid, raw in (("dentist", _ics()), ("plain", _ics("", uid="plain"))):
            conn.execute(
                text("INSERT INTO calendar_events (uid, calendar_id, summary, dtstart, dtend, is_utc, "
                     "ical_raw, created_at, updated_at) VALUES (:u, 'c', 's', '2026-01-01 09:00:00', "
                     "'2026-01-01 10:00:00', 0, :r, '2026-01-01', '2026-01-01')"),
                {"u": uid, "r": raw},
            )
    monkeypatch.setattr(cdb, "engine", engine)

    cdb._migrate_add_calendar_reminder_link()
    cdb._migrate_add_calendar_reminder_link()  # idempotent

    insp = inspect(engine)
    assert "event_uid" in {c["name"] for c in insp.get_columns("notes")}
    with engine.connect() as conn:
        rows = dict(conn.execute(text("SELECT uid, reminder_minutes FROM calendar_events")).fetchall())
    assert rows == {"dentist": 60, "plain": None}


# ── Settings ──

def test_calendar_limits_come_from_settings_and_are_clamped(monkeypatch):
    import src.settings as settings
    from src import calendar_limits
    from routes import auth_routes  # noqa: F401  (validation table imports the ranges)

    values = {}
    monkeypatch.setattr(settings, "get_setting", lambda key, default=None: values.get(key, default))
    assert calendar_limits.caldav_sync_window_days() == (90, 365)
    assert calendar_limits.rrule_expansion_limit() == 1000
    assert calendar_limits.caldav_timeout_seconds() == 8
    assert calendar_limits.event_parse_timeout_seconds() == 20
    assert calendar_limits.event_parse_max_tokens() == 512

    values.update(caldav_sync_lookback_days=7, caldav_sync_lookahead_days=0,
                  calendar_rrule_expansion_limit="nope", calendar_event_parse_max_tokens=10)
    assert calendar_limits.caldav_sync_window_days() == (7, 1)
    assert calendar_limits.rrule_expansion_limit() == 1000
    assert calendar_limits.event_parse_max_tokens() == 64
    assert set(calendar_limits.RANGES) <= set(settings.DEFAULT_SETTINGS)


def test_expansion_cap_setting_limits_occurrences(monkeypatch):
    import src.settings as settings

    monkeypatch.setattr(settings, "get_setting",
                        lambda key, default=None: 3 if key == "calendar_rrule_expansion_limit" else default)
    ev = SimpleNamespace(uid="daily", calendar_id="c", summary="D", description="", location="", dtstart=datetime(2026, 1, 1, 9),
                         dtend=datetime(2026, 1, 1, 10), all_day=False, is_utc=False, tzid=None,
                         rrule="FREQ=DAILY", recurrence_exdates="", ical_raw=None, calendar=None,
                         color=None, event_type=None, importance="normal", reminder_minutes=None)
    out = cr._expand_rrule(ev, datetime(2026, 1, 1), datetime(2026, 2, 1))
    assert len(out) == 3 and all(o["truncated"] for o in out)


def test_sync_window_setting_drives_the_search_range(monkeypatch):
    import src.settings as settings
    import src.caldav_sync as sync

    monkeypatch.setattr(settings, "get_setting",
                        lambda key, default=None: {"caldav_sync_lookback_days": 1,
                                                   "caldav_sync_lookahead_days": 2}.get(key, default))
    seen = {}

    class Cal(FakeCalendar):
        name = "Home"

        def search(self, start, end, **_kw):
            seen["span"] = end - start
            return []

    client = SimpleNamespace(principal=lambda: SimpleNamespace(calendars=lambda: [Cal(FakeDav())]),
                             close=lambda: None)
    monkeypatch.setattr(sync, "_build_dav_client", lambda *a: client)
    sync._sync_blocking(_OWNER, "https://dav.example.com/cal/home/", "u", "p")
    assert abs(seen["span"] - timedelta(days=3)) < timedelta(seconds=5)

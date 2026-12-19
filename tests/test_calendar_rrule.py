"""Issue #1320 — the agent's manage_calendar tool can create a recurring event.

The create_event handler already persists `rrule`, but it wasn't documented in the
tool schema, so the agent took "a roundabout way". This pins the end-to-end path:
calling do_manage_calendar with an rrule stores a single event carrying that RRULE.
"""

import json
import sys
import uuid
from datetime import datetime

import pytest

from tests.helpers.import_state import clear_fake_database_modules
from tests.helpers.sqlite_db import make_temp_sqlite

clear_fake_database_modules()

import core.database as cdb
from core.database import CalendarCal, CalendarEvent, Note

_TS, _ENGINE, _TMPDB = make_temp_sqlite(cdb.Base.metadata)


@pytest.fixture(autouse=True)
def _bind_temp_db(monkeypatch):
    # do_manage_calendar does `from core.database import SessionLocal` at call
    # time, so patch the module attribute to our temp DB — via monkeypatch so it
    # is RESTORED after each test and can't leak into later tests in the process.
    monkeypatch.setitem(sys.modules, "core.database", cdb)
    parent = sys.modules.get("core")
    if parent is not None:
        monkeypatch.setattr(parent, "database", cdb, raising=False)
    monkeypatch.setattr(cdb, "SessionLocal", _TS)
    yield


async def test_create_event_with_rrule_persists_recurrence():
    from src.tool_implementations import do_manage_calendar

    owner = "tester-" + uuid.uuid4().hex[:6]
    rrule = "FREQ=WEEKLY;BYDAY=MO"
    res = await do_manage_calendar(json.dumps({
        "action": "create_event",
        "summary": "Standup",
        "dtstart": "2026-06-08T09:00:00Z",
        "rrule": rrule,
    }), owner=owner)
    assert res.get("exit_code", 0) == 0, res
    uid = res.get("uid")
    assert uid, res

    db = _TS()
    try:
        ev = db.query(CalendarEvent).filter(CalendarEvent.uid == uid).first()
        assert ev is not None
        assert ev.rrule == rrule  # ONE event carrying the recurrence rule
        assert ev.summary == "Standup"
    finally:
        db.close()


def _legacy_reminder_setup(db, owner, *, content="- [ ] Take out trash — Mon Aug 31 08:00", reminder_minutes=None):
    cal = CalendarCal(id="cal-" + uuid.uuid4().hex[:6], owner=owner, name="Personal")
    ev = CalendarEvent(
        uid="event-" + uuid.uuid4().hex[:6],
        calendar_id=cal.id,
        summary="Take out trash",
        dtstart=datetime(2026, 8, 31, 8, 0),
        dtend=datetime(2026, 8, 31, 8, 30),
        all_day=False,
        is_utc=True,
        reminder_minutes=reminder_minutes,
    )
    note = Note(
        id="note-" + uuid.uuid4().hex[:6],
        owner=owner,
        title="Calendar reminder: Take out trash",
        content=content,
        note_type="todo",
        label="calendar",
        due_date="2026-08-31T07:45:00Z",
        source="calendar",
        archived=False,
    )
    db.add_all([cal, ev, note])
    db.commit()
    return ev.uid, note.id


def test_untouched_legacy_reminder_note_moves_onto_its_event():
    from routes.calendar_routes import _event_to_dict

    owner = "tester-" + uuid.uuid4().hex[:6]
    db = _TS()
    try:
        uid, note_id = _legacy_reminder_setup(db, owner)
    finally:
        db.close()
    cdb._migrate_calendar_reminder_notes()
    db = _TS()
    try:
        assert db.get(Note, note_id) is None, "the generated note is gone"
        ev = db.get(CalendarEvent, uid)
        assert ev.reminder_minutes == 15, "its offset is the event's reminder now"
        out = _event_to_dict(ev, db=db, owner=owner)
        assert out["has_reminder"] is True
        assert out["reminder_minutes"] == 15
        assert out["reminder_note_id"] is None
    finally:
        db.close()
    # Nothing is left to do on the next start.
    cdb._migrate_calendar_reminder_notes()


def test_hand_edited_legacy_reminder_note_is_kept_as_a_plain_note():
    owner = "tester-" + uuid.uuid4().hex[:6]
    db = _TS()
    try:
        uid, note_id = _legacy_reminder_setup(
            db, owner, content="- [ ] Take out trash — Mon Aug 31 08:00\nAlso the recycling bin.")
    finally:
        db.close()
    cdb._migrate_calendar_reminder_notes()
    db = _TS()
    try:
        note = db.get(Note, note_id)
        assert note is not None, "the owner's own text is kept"
        assert note.source == "note" and note.event_uid is None
        assert note.due_date == "2026-08-31T07:45:00Z", "it still reminds on its own date"
        assert db.get(CalendarEvent, uid).reminder_minutes is None, "no second reminder on the event"
    finally:
        db.close()


def test_delete_calendar_reminders_removes_duplicate_legacy_rows():
    from routes.calendar_routes import _delete_calendar_reminders_for_event

    owner = "tester-" + uuid.uuid4().hex[:6]
    db = _TS()
    try:
        cal = CalendarCal(id="cal-" + uuid.uuid4().hex[:6], owner=owner, name="Personal")
        ev = CalendarEvent(
            uid="event-" + uuid.uuid4().hex[:6],
            calendar_id=cal.id,
            summary="Pickup",
            dtstart=datetime(2026, 8, 31, 8, 0),
            dtend=datetime(2026, 8, 31, 8, 30),
            all_day=False,
        )
        db.add(cal)
        db.add(ev)
        for title in ("Reminder: Pickup", "Calendar reminder: Pickup"):
            db.add(Note(
                id="note-" + uuid.uuid4().hex[:6],
                owner=owner,
                title=title,
                items=json.dumps([{"text": "Pickup", "done": False}]),
                note_type="todo",
                label="calendar",
                due_date="2026-08-31T07:45:00Z",
                source="calendar",
                archived=False,
            ))
        db.commit()

        assert _delete_calendar_reminders_for_event(db, owner, ev) == 2
        db.commit()
        remaining = db.query(Note).filter(Note.owner == owner, Note.source == "calendar").all()
        assert remaining == []
    finally:
        db.close()


async def test_create_event_without_rrule_is_single():
    from src.tool_implementations import do_manage_calendar

    owner = "tester-" + uuid.uuid4().hex[:6]
    res = await do_manage_calendar(json.dumps({
        "action": "create_event",
        "summary": "One-off",
        "dtstart": "2026-06-09T10:00:00Z",
    }), owner=owner)
    assert res.get("exit_code", 0) == 0, res
    db = _TS()
    try:
        ev = db.query(CalendarEvent).filter(CalendarEvent.uid == res["uid"]).first()
        assert ev is not None and (ev.rrule or "") == ""
    finally:
        db.close()


async def test_update_event_can_clear_rrule():
    from src.tool_implementations import do_manage_calendar

    owner = "tester-" + uuid.uuid4().hex[:6]
    created = await do_manage_calendar(json.dumps({
        "action": "create_event",
        "summary": "Repeating standup",
        "dtstart": "2026-07-01T14:00:00Z",
        "rrule": "FREQ=WEEKLY;BYDAY=WE",
    }), owner=owner)
    assert created.get("exit_code", 0) == 0, created

    updated = await do_manage_calendar(json.dumps({
        "action": "update_event",
        "uid": created["uid"],
        "rrule": "",
    }), owner=owner)
    assert updated.get("exit_code", 0) == 0, updated

    db = _TS()
    try:
        ev = db.query(CalendarEvent).filter(CalendarEvent.uid == created["uid"]).first()
        assert ev is not None
        assert (ev.rrule or "") == ""
    finally:
        db.close()


async def test_update_event_can_clear_rrule_with_repeat_none_alias():
    from src.tool_implementations import do_manage_calendar

    owner = "tester-" + uuid.uuid4().hex[:6]
    created = await do_manage_calendar(json.dumps({
        "action": "create_event",
        "summary": "Repeating review",
        "dtstart": "2026-07-01T15:00:00Z",
        "rrule": "FREQ=WEEKLY;BYDAY=WE",
    }), owner=owner)
    assert created.get("exit_code", 0) == 0, created

    updated = await do_manage_calendar(json.dumps({
        "action": "update_event",
        "uid": created["uid"],
        "repeat": "none",
    }), owner=owner)
    assert updated.get("exit_code", 0) == 0, updated

    db = _TS()
    try:
        ev = db.query(CalendarEvent).filter(CalendarEvent.uid == created["uid"]).first()
        assert ev is not None
        assert (ev.rrule or "") == ""
    finally:
        db.close()


async def test_list_events_exposes_rrule_for_repeating_events():
    from src.tool_implementations import do_manage_calendar

    owner = "tester-" + uuid.uuid4().hex[:6]
    rrule = "FREQ=WEEKLY;BYDAY=WE"
    created = await do_manage_calendar(json.dumps({
        "action": "create_event",
        "summary": "Weekly sync",
        "dtstart": "2026-07-01T14:00:00Z",
        "rrule": rrule,
    }), owner=owner)
    assert created.get("exit_code", 0) == 0, created

    listed = await do_manage_calendar(json.dumps({
        "action": "list_events",
        "start": "2026-07-01T00:00:00Z",
        "end": "2026-07-02T00:00:00Z",
    }), owner=owner)
    assert listed.get("exit_code", 0) == 0, listed
    matches = [ev for ev in listed["events"] if ev["uid"] == created["uid"]]
    assert matches
    assert matches[0]["rrule"] == rrule
    assert f"repeats({rrule})" in listed["response"]

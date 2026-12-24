"""Recurring edit scope "this and following" splits a series.

The calendar asks "This event / This and following events / All events" when
an occurrence of a repeating event is edited, dragged, resized or deleted.
"This and following" follows Nextcloud calendar-js
(``createRecurrenceException(thisAndAllFuture)``, see
docs/theseus/research/2026-12-19-oss-calendar-contacts.md, finding C3): the
original rule ends with UNTIL one second before the occurrence and a new
series with its own UID starts at it. CalDAV write-back pushes the shortened
series without orphan overrides and creates the new one.
"""
import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

pytest.importorskip("sqlalchemy")
pytest.importorskip("icalendar")
pytest.importorskip("recurring_ical_events")

from tests.helpers.import_state import clear_fake_database_modules
from tests.helpers.sqlite_db import make_temp_sqlite

clear_fake_database_modules()

import core.database as cdb  # noqa: E402
import routes.calendar_routes as cr  # noqa: E402
from core.database import CalendarCal, CalendarEvent  # noqa: E402
from src import calendar_ical  # noqa: E402

_TS, _ENGINE, _TMPDB = make_temp_sqlite(cdb.Base.metadata)
_OWNER = "scope-tester"
_PUSHES = []


@pytest.fixture(autouse=True)
def _bind_temp_db(monkeypatch):
    monkeypatch.setattr(cdb, "SessionLocal", _TS)
    monkeypatch.setattr(cr, "SessionLocal", _TS)
    monkeypatch.setattr(cr, "require_user", lambda request: _OWNER)

    async def record_push(owner, uid, action):
        _PUSHES.append((uid, action))

    monkeypatch.setattr(cr, "_push_caldav_event_after_commit", record_push)
    _PUSHES.clear()
    yield
    db = _TS()
    db.query(CalendarEvent).delete()
    db.query(CalendarCal).delete()
    db.commit()
    db.close()


def _endpoint(path, method):
    for route in cr.setup_calendar_routes().routes:
        if route.path == path and method in route.methods:
            return route.endpoint
    raise AssertionError(f"no {method} {path}")


def _request():
    return SimpleNamespace(state=SimpleNamespace(current_user=_OWNER))


def _run(coro):
    return asyncio.run(coro)


def _create(**fields):
    data = cr.EventCreate(**fields)
    return _run(_endpoint("/api/calendar/events", "POST")(_request(), data))["uid"]


def _weekly(**extra):
    fields = dict(
        summary="Review", rrule="FREQ=WEEKLY", tzid="Europe/Berlin",
        dtstart="2026-03-04T09:00:00+01:00", dtend="2026-03-04T10:00:00+01:00",
    )
    fields.update(extra)
    return _create(**fields)


def _list(start="2026-03-01T00:00:00Z", end="2026-05-01T00:00:00Z"):
    return _run(_endpoint("/api/calendar/events", "GET")(_request(), start=start, end=end))["events"]


def _put(uid, **fields):
    return _run(_endpoint("/api/calendar/events/{uid}", "PUT")(_request(), uid, cr.EventUpdate(**fields)))


def _delete(uid, scope):
    return _run(_endpoint("/api/calendar/events/{uid}", "DELETE")(_request(), uid, scope=scope))


def _row(uid):
    db = _TS()
    try:
        return db.get(CalendarEvent, uid)
    finally:
        db.close()


def _series(events, uid):
    return [(e["dtstart"], e["summary"]) for e in events if e["series_uid"] == uid]


def _occ(uid, n):
    return [e for e in _list() if e["series_uid"] == uid][n]["uid"]


# ── Edit: this and following ──

def test_following_edit_splits_the_series_at_the_occurrence():
    uid = _weekly()
    third = _occ(uid, 2)  # 18 March

    res = _put(third, summary="Review v2", scope="following")

    assert res["scope"] == "following"
    new_uid = res["series_uid"]
    assert new_uid != uid
    # Original ends one second before the 18 March 09:00 CET (08:00Z) start.
    assert _row(uid).rrule == "FREQ=WEEKLY;UNTIL=20260318T075959Z"
    events = _list()
    assert _series(events, uid) == [
        ("2026-03-04T08:00:00Z", "Review"), ("2026-03-11T08:00:00Z", "Review"),
    ]
    later = _series(events, new_uid)
    assert later[:3] == [
        ("2026-03-18T08:00:00Z", "Review v2"),
        ("2026-03-25T08:00:00Z", "Review v2"),
        ("2026-04-01T07:00:00Z", "Review v2"),  # CEST: the wall time holds
    ]
    new = _row(new_uid)
    assert new.rrule == "FREQ=WEEKLY" and new.tzid == "Europe/Berlin" and new.calendar_id == _row(uid).calendar_id


def test_following_drag_moves_the_rest_of_the_series_by_the_same_amount():
    uid = _weekly()
    third = _occ(uid, 2)

    res = _put(third, dtstart="2026-03-19T11:00:00+01:00", dtend="2026-03-19T12:00:00+01:00", scope="following")

    later = _series(_list(), res["series_uid"])
    assert [s for s, _ in later[:3]] == [
        "2026-03-19T10:00:00Z", "2026-03-26T10:00:00Z", "2026-04-02T09:00:00Z",
    ]
    assert len(_series(_list(), uid)) == 2


def test_following_keeps_the_remaining_count():
    uid = _weekly(rrule="FREQ=WEEKLY;COUNT=5")
    third = _occ(uid, 2)

    res = _put(third, summary="Later", rrule="FREQ=WEEKLY;COUNT=5", scope="following")

    assert _row(res["series_uid"]).rrule == "FREQ=WEEKLY;COUNT=3"
    assert len(_series(_list(), uid)) == 2
    assert len(_series(_list(), res["series_uid"])) == 3


def test_following_with_a_new_rule_uses_it():
    uid = _weekly()
    third = _occ(uid, 2)

    res = _put(third, rrule="FREQ=DAILY;COUNT=2", scope="following")

    assert [s for s, _ in _series(_list(), res["series_uid"])] == [
        "2026-03-18T08:00:00Z", "2026-03-19T08:00:00Z",
    ]


def test_following_from_the_first_occurrence_edits_the_whole_series():
    uid = _weekly()
    first = _occ(uid, 0)

    res = _put(first, summary="Renamed", scope="following")

    assert "series_uid" not in res
    assert [e["summary"] for e in _list()] and {e["summary"] for e in _list()} == {"Renamed"}
    assert _row(uid).rrule == "FREQ=WEEKLY"


def test_following_carries_skipped_and_moved_occurrences():
    uid = _weekly()
    fourth, fifth = _occ(uid, 3), _occ(uid, 4)  # 25 March, 1 April
    _delete(fourth, "occurrence")
    _put(fifth, dtstart="2026-04-01T15:00:00+02:00", dtend="2026-04-01T16:00:00+02:00", scope="occurrence")
    third = _occ(uid, 2)

    res = _put(third, summary="Split", scope="following")

    new_uid = res["series_uid"]
    later = _series(_list(), new_uid)
    assert ("2026-03-25T08:00:00Z", "Split") not in later, "a skipped occurrence must stay skipped"
    assert later[1][0] == "2026-04-01T13:00:00Z", "a moved occurrence keeps its new time"
    assert not calendar_ical.stored_overrides(_row(uid).ical_raw or "", uid), \
        "overrides past UNTIL must leave the old series"


def test_following_all_day_series_ends_the_day_before():
    uid = _create(summary="Bins", rrule="FREQ=WEEKLY", all_day=True, dtstart="2026-03-02", dtend="2026-03-03")
    third = _occ(uid, 2)

    res = _put(third, summary="Bins (new)", scope="following")

    assert _row(uid).rrule == "FREQ=WEEKLY;UNTIL=20260315"
    assert _series(_list(), res["series_uid"])[0] == ("2026-03-16", "Bins (new)")
    assert len(_series(_list(), uid)) == 2


def test_unknown_scope_is_rejected():
    uid = _weekly()
    with pytest.raises(cr.HTTPException) as err:
        _put(_occ(uid, 1), summary="x", scope="sometimes")
    assert err.value.status_code == 400


# ── Delete: this and following ──

def test_following_delete_ends_the_series_before_the_occurrence():
    uid = _weekly()
    third = _occ(uid, 2)

    res = _delete(third, "following")

    assert res["scope"] == "following"
    assert [s for s, _ in _series(_list(), uid)] == ["2026-03-04T08:00:00Z", "2026-03-11T08:00:00Z"]


def test_following_delete_from_the_first_occurrence_deletes_the_series():
    uid = _weekly()

    _delete(_occ(uid, 0), "following")

    assert _row(uid) is None


def test_occurrence_delete_never_falls_back_to_the_series():
    uid = _weekly()

    with pytest.raises(cr.HTTPException) as err:
        _delete(uid, "occurrence")

    assert err.value.status_code == 400
    assert _row(uid) is not None


# ── CalDAV write-back ──

def _caldav_calendar():
    db = _TS()
    try:
        cal = CalendarCal(id="dav-cal", owner=_OWNER, name="Work", color="#5b8abf", source="caldav")
        db.add(cal)
        db.commit()
        return cal.id
    finally:
        db.close()


def test_caldav_split_pushes_the_update_and_creates_the_new_series():
    import src.caldav_sync as sync
    from src.caldav_writeback import build_event_ical

    cal_id = _caldav_calendar()
    uid = _weekly(calendar_href=cal_id)
    _PUSHES.clear()

    res = _put(_occ(uid, 2), summary="New", scope="following")

    assert _PUSHES == [(uid, "update"), (res["series_uid"], "create")]
    assert _row(uid).caldav_sync_pending == "update"
    assert _row(res["series_uid"]).caldav_sync_pending == "create"
    body = build_event_ical(sync._event_payload(_row(res["series_uid"])))
    assert "SUMMARY:New" in body and "RRULE:FREQ=WEEKLY" in body


SERVER_SERIES = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Fixture//EN\r\n"
    "BEGIN:VEVENT\r\nUID:s@example.test\r\nDTSTAMP:20260101T000000Z\r\nSUMMARY:Sync\r\n"
    "DTSTART:20260105T090000Z\r\nDTEND:20260105T100000Z\r\nRRULE:FREQ=WEEKLY\r\n"
    "END:VEVENT\r\n"
    "BEGIN:VEVENT\r\nUID:s@example.test\r\nDTSTAMP:20260101T000000Z\r\nSUMMARY:Sync (moved)\r\n"
    "RECURRENCE-ID:20260126T090000Z\r\n"
    "DTSTART:20260126T120000Z\r\nDTEND:20260126T130000Z\r\n"
    "END:VEVENT\r\nEND:VCALENDAR\r\n"
)


def test_write_back_of_an_ended_series_drops_orphan_overrides():
    from src.caldav_writeback import merge_event_ical

    ev = {
        "uid": "s@example.test", "summary": "Sync", "description": "", "location": "",
        "dtstart": datetime(2026, 1, 5, 9, 0), "dtend": datetime(2026, 1, 5, 10, 0),
        "all_day": False, "is_utc": True, "tzid": None,
        "rrule": "FREQ=WEEKLY;UNTIL=20260118T085959Z",
    }

    body, applied, conflicts = merge_event_ical(SERVER_SERIES, SERVER_SERIES, ev)

    assert conflicts == [] and "rrule" in applied and "pruned-overrides" in applied
    assert "RECURRENCE-ID" not in body and "UNTIL=20260118T085959Z" in body


def test_write_back_keeps_overrides_before_until():
    from src.caldav_writeback import merge_event_ical

    ev = {
        "uid": "s@example.test", "summary": "Sync", "description": "", "location": "",
        "dtstart": datetime(2026, 1, 5, 9, 0), "dtend": datetime(2026, 1, 5, 10, 0),
        "all_day": False, "is_utc": True, "tzid": None,
        "rrule": "FREQ=WEEKLY;UNTIL=20260201T000000Z",
    }

    body, applied, _ = merge_event_ical(SERVER_SERIES, SERVER_SERIES, ev)

    assert "pruned-overrides" not in applied and "Sync (moved)" in body


# ── Helpers ──

def test_until_text_matches_the_dtstart_value_type():
    rid = datetime(2026, 3, 18, 8, 0)
    assert calendar_ical.until_text(rid, all_day=False, is_utc=True) == "20260318T075959Z"
    assert calendar_ical.until_text(rid, all_day=False, is_utc=False) == "20260318T075959"
    assert calendar_ical.until_text(datetime(2026, 3, 16), all_day=True, is_utc=False) == "20260315"


def test_end_rrule_replaces_count_and_until():
    assert calendar_ical.end_rrule("FREQ=WEEKLY;COUNT=5;BYDAY=MO", "20260101") == "FREQ=WEEKLY;BYDAY=MO;UNTIL=20260101"
    assert calendar_ical.with_count("FREQ=DAILY;COUNT=9", 4) == "FREQ=DAILY;COUNT=4"
    assert calendar_ical.same_rrule("FREQ=DAILY;COUNT=2", "count=2;freq=daily".upper())


def test_occurrences_before_counts_rule_instances():
    fields = {
        "uid": "x", "dtstart": datetime(2026, 1, 5, 9), "dtend": datetime(2026, 1, 5, 10),
        "all_day": False, "is_utc": True, "tzid": None, "rrule": "FREQ=WEEKLY;COUNT=5",
    }
    rid = datetime(2026, 1, 19, 9, tzinfo=timezone.utc)
    assert calendar_ical.occurrences_before(fields, rid) == 2

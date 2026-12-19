"""Recurring series keep their EXDATEs and RECURRENCE-ID overrides.

Research findings C3, C4 and C8 (docs/theseus/research/2026-12-19-oss-calendar-contacts.md):
the CalDAV pull and ICS import collapsed a master and its overrides into one
row (the last VEVENT won, erasing the RRULE, or each override became an extra
row), expansion ignored EXDATE and overrides from the source, and dragging one
occurrence rewrote the whole series. Expansion now runs on the stored
iCalendar with recurring-ical-events, and an occurrence drag writes an
override that CalDAV write-back pushes.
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
_OWNER = "series-tester"

# Weekly Wednesday standup in Berlin across the 29 March 2026 DST change:
# 25 March moved to the afternoon, 1 April cancelled, 8 April skipped.
BERLIN_SERIES = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Fixture//EN\r\n"
    "BEGIN:VEVENT\r\nUID:standup@example.test\r\nDTSTAMP:20260101T000000Z\r\n"
    "SUMMARY:Standup\r\n"
    "DTSTART;TZID=Europe/Berlin:20260318T090000\r\n"
    "DTEND;TZID=Europe/Berlin:20260318T091500\r\n"
    "RRULE:FREQ=WEEKLY;COUNT=5\r\n"
    "EXDATE;TZID=Europe/Berlin:20260408T090000\r\n"
    "END:VEVENT\r\n"
    "BEGIN:VEVENT\r\nUID:standup@example.test\r\nDTSTAMP:20260101T000000Z\r\n"
    "RECURRENCE-ID;TZID=Europe/Berlin:20260325T090000\r\n"
    "SUMMARY:Standup (moved)\r\n"
    "DTSTART;TZID=Europe/Berlin:20260325T140000\r\n"
    "DTEND;TZID=Europe/Berlin:20260325T141500\r\n"
    "END:VEVENT\r\n"
    "BEGIN:VEVENT\r\nUID:standup@example.test\r\nDTSTAMP:20260101T000000Z\r\n"
    "RECURRENCE-ID;TZID=Europe/Berlin:20260401T090000\r\n"
    "SUMMARY:Standup\r\nSTATUS:CANCELLED\r\n"
    "DTSTART;TZID=Europe/Berlin:20260401T090000\r\n"
    "DTEND;TZID=Europe/Berlin:20260401T091500\r\n"
    "END:VEVENT\r\nEND:VCALENDAR\r\n"
)
BERLIN_EXPECTED = [
    ("2026-03-18T08:00:00Z", "Standup"),
    ("2026-03-25T13:00:00Z", "Standup (moved)"),
    ("2026-04-15T07:00:00Z", "Standup"),  # CEST from 29 March
]

# Weekly all-day series: 12 January skipped, 19 January moved to Tuesday.
ALL_DAY_SERIES = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Fixture//EN\r\n"
    "BEGIN:VEVENT\r\nUID:bins@example.test\r\nSUMMARY:Bins\r\n"
    "DTSTART;VALUE=DATE:20260105\r\nDTEND;VALUE=DATE:20260106\r\n"
    "RRULE:FREQ=WEEKLY;COUNT=4\r\nEXDATE;VALUE=DATE:20260112\r\n"
    "END:VEVENT\r\n"
    "BEGIN:VEVENT\r\nUID:bins@example.test\r\nSUMMARY:Bins (Tue)\r\n"
    "RECURRENCE-ID;VALUE=DATE:20260119\r\n"
    "DTSTART;VALUE=DATE:20260120\r\nDTEND;VALUE=DATE:20260121\r\n"
    "END:VEVENT\r\nEND:VCALENDAR\r\n"
)


@pytest.fixture(autouse=True)
def _bind_temp_db(monkeypatch):
    monkeypatch.setattr(cdb, "SessionLocal", _TS)
    monkeypatch.setattr(cr, "SessionLocal", _TS)
    monkeypatch.setattr(cr, "require_user", lambda request: _OWNER)

    async def no_push(*args, **kwargs):
        return None

    monkeypatch.setattr(cr, "_push_caldav_event_after_commit", no_push)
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


class _Upload:
    def __init__(self, text):
        self._content = text.encode()
        self.filename = "fixture.ics"

    async def read(self, n=-1):
        return self._content


def _run(coro):
    return asyncio.run(coro)


def _import(text, name="Fixture"):
    return _run(_endpoint("/api/calendar/import", "POST")(_request(), file=_Upload(text), calendar_name=name))


def _list(start, end):
    out = _run(_endpoint("/api/calendar/events", "GET")(_request(), start=start, end=end))
    return out["events"]


def _rows():
    db = _TS()
    try:
        return db.query(CalendarEvent).all()
    finally:
        db.close()


def _row(uid):
    db = _TS()
    try:
        return db.get(CalendarEvent, uid)
    finally:
        db.close()


# ── Import and expansion ──

def test_import_keeps_master_rule_and_applies_overrides_and_exdate_across_dst():
    res = _import(BERLIN_SERIES)

    assert res["imported"] == 1, "a master and its overrides must import as one series"
    (row,) = _rows()
    assert row.rrule == "FREQ=WEEKLY;COUNT=5"
    events = _list("2026-03-01T00:00:00Z", "2026-05-01T00:00:00Z")
    assert [(e["dtstart"], e["summary"]) for e in events] == BERLIN_EXPECTED
    assert events[1]["uid"] == f"{row.uid}::2026-03-25T08:00", "a moved occurrence keeps its RECURRENCE-ID key"


def test_import_all_day_series_with_exdate_and_moved_occurrence():
    assert _import(ALL_DAY_SERIES)["imported"] == 1

    events = _list("2026-01-01T00:00:00", "2026-02-01T00:00:00")

    assert [(e["dtstart"], e["summary"]) for e in events] == [
        ("2026-01-05", "Bins"), ("2026-01-20", "Bins (Tue)"), ("2026-01-26", "Bins"),
    ]


def test_export_round_trips_exdate_overrides_and_timezone():
    import recurring_ical_events
    from icalendar import Calendar

    res = _import(BERLIN_SERIES)
    exported = _run(_endpoint("/api/calendar/export/{cal_id}", "GET")(_request(), res["calendar_id"]))
    text = exported.body.decode()

    assert "BEGIN:VTIMEZONE" in text and "X-ODYSSEUS" not in text
    cal = Calendar.from_ical(text)
    starts = [
        (e["DTSTART"].dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), str(e["SUMMARY"]))
        for e in recurring_ical_events.of(cal).between(datetime(2026, 3, 1), datetime(2026, 5, 1))
        if str(e.get("STATUS", "")) != "CANCELLED"
    ]
    assert starts == BERLIN_EXPECTED


# ── CalDAV pull ──

class _PulledObject:
    url = "https://dav.example.test/cal/standup.ics"
    data = BERLIN_SERIES
    etag = '"e1"'


class _PullCalendar:
    url = "https://dav.example.test/cal/"
    name = "Work"

    def search(self, **kwargs):
        assert kwargs.get("event") is True and kwargs.get("expand") is False
        return [_PulledObject()]


def _pull(monkeypatch):
    import src.caldav_sync as sync

    client = SimpleNamespace(
        principal=lambda: SimpleNamespace(calendars=lambda: [_PullCalendar()]),
        close=lambda: None,
    )
    monkeypatch.setattr(sync, "_build_dav_client", lambda *a: client)
    return sync._sync_blocking(_OWNER, _PullCalendar.url, "u", "p")


def test_pull_stores_the_master_and_expands_server_overrides(monkeypatch):
    result = _pull(monkeypatch)

    assert not result["errors"]
    row = _row("standup@example.test")
    assert row.rrule == "FREQ=WEEKLY;COUNT=5", "the last VEVENT (an override) used to replace the master"
    assert row.summary == "Standup" and row.tzid == "Europe/Berlin"
    events = _list("2026-03-01T00:00:00Z", "2026-05-01T00:00:00Z")
    assert [(e["dtstart"], e["summary"]) for e in events] == BERLIN_EXPECTED


def test_pulled_series_counts_as_unchanged_for_write_back(monkeypatch):
    import src.caldav_sync as sync
    from src.caldav_writeback import merge_event_ical

    _pull(monkeypatch)
    payload = sync._event_payload(_row("standup@example.test"))

    body, applied, conflicts = merge_event_ical(payload["ical_raw"], payload["ical_raw"], payload)

    assert (body, applied, conflicts) == (None, [], [])


# ── Occurrence edits ──

def _weekly_ui_event():
    data = cr.EventCreate(
        summary="Review", rrule="FREQ=WEEKLY", tzid="Europe/Berlin",
        dtstart="2026-03-18T09:00:00+01:00", dtend="2026-03-18T10:00:00+01:00",
    )
    return _run(_endpoint("/api/calendar/events", "POST")(_request(), data))["uid"]


def _starts(uid):
    return [
        (e["uid"], e["dtstart"], e["dtend"])
        for e in _list("2026-03-01T00:00:00Z", "2026-04-10T00:00:00Z") if e["series_uid"] == uid
    ]


def _put(uid, **fields):
    return _run(_endpoint("/api/calendar/events/{uid}", "PUT")(_request(), uid, cr.EventUpdate(**fields)))


def test_dragging_one_occurrence_moves_only_that_occurrence():
    uid = _weekly_ui_event()
    before = _starts(uid)
    second = before[1][0]

    res = _put(second, dtstart="2026-03-26T15:00:00+01:00", dtend="2026-03-26T16:00:00+01:00", scope="occurrence")

    assert res["event"]["uid"] == second
    assert _row(uid).dtstart == datetime(2026, 3, 18, 8, 0), "the series anchor must not move"
    after = _starts(uid)
    assert after[1] == (second, "2026-03-26T14:00:00Z", "2026-03-26T15:00:00Z")
    assert after[0] == before[0] and after[2:] == before[2:]


def test_resizing_a_moved_occurrence_updates_the_same_override():
    uid = _weekly_ui_event()
    second = _starts(uid)[1][0]
    _put(second, dtstart="2026-03-26T15:00:00+01:00", dtend="2026-03-26T16:00:00+01:00", scope="occurrence")

    _put(second, dtend="2026-03-26T17:00:00+01:00", scope="occurrence")

    assert _starts(uid)[1] == (second, "2026-03-26T14:00:00Z", "2026-03-26T16:00:00Z")
    assert len(calendar_ical.stored_overrides(_row(uid).ical_raw, uid)) == 1


def test_deleting_a_moved_occurrence_hides_it():
    uid = _weekly_ui_event()
    second = _starts(uid)[1][0]
    _put(second, dtstart="2026-03-26T15:00:00+01:00", dtend="2026-03-26T16:00:00+01:00", scope="occurrence")

    _run(_endpoint("/api/calendar/events/{uid}", "DELETE")(_request(), second, scope="occurrence"))

    assert second not in [s[0] for s in _starts(uid)]


def test_occurrence_scope_rejects_series_fields():
    uid = _weekly_ui_event()
    second = _starts(uid)[1][0]

    with pytest.raises(cr.HTTPException) as err:
        _put(second, rrule="FREQ=DAILY", scope="occurrence")

    assert err.value.status_code == 400


def test_form_edit_from_an_occurrence_shifts_the_series_by_the_delta():
    uid = _weekly_ui_event()
    third = _starts(uid)[2][0]

    # Saving the form unchanged must not move the series onto this occurrence.
    _put(third, summary="Review", dtstart="2026-04-01T09:00:00+02:00", dtend="2026-04-01T10:00:00+02:00")
    assert _row(uid).dtstart == datetime(2026, 3, 18, 8, 0)

    _put(third, dtstart="2026-04-01T10:00:00+02:00", dtend="2026-04-01T11:30:00+02:00")
    row = _row(uid)
    assert (row.dtstart, row.dtend) == (datetime(2026, 3, 18, 9, 0), datetime(2026, 3, 18, 10, 30))


# ── CalDAV write-back of an occurrence override ──

class _FakeDav:
    def __init__(self, body):
        self.objects = {_PulledObject.url: (body, '"e1"')}
        self.puts = []

    def put(self, href, body, headers):
        self.puts.append((body, dict(headers)))
        current = self.objects.get(href)
        if "If-Match" in headers and (current is None or current[1] != headers["If-Match"]):
            return SimpleNamespace(status=412, headers={})
        etag = f'"e{len(self.puts) + 1}"'
        self.objects[href] = (body, etag)
        return SimpleNamespace(status=204, headers={"ETag": etag})

    def request(self, href, method="GET"):
        body, etag = self.objects[href]
        return SimpleNamespace(status=200, headers={"ETag": etag}, raw=body)


class _DavCalendar:
    url = _PullCalendar.url

    def __init__(self, dav):
        self.client = dav


def _drag_pulled_occurrence(monkeypatch):
    import src.caldav_sync as sync

    _pull(monkeypatch)
    _put("standup@example.test::2026-04-15T07:00", scope="occurrence",
         dtstart="2026-04-16T09:00:00Z", dtend="2026-04-16T09:15:00Z")
    row = _row("standup@example.test")
    assert row.caldav_sync_pending == "update"
    assert calendar_ical.LOCAL_EDIT in row.ical_raw
    return sync._event_payload(row), row


def _pushed_override(body):
    from icalendar import Calendar
    comps = [c for c in Calendar.from_ical(body).walk("VEVENT")
             if c.get("recurrence-id") is not None and c["RECURRENCE-ID"].dt.day == 15]
    assert len(comps) == 1
    return comps[0]


@pytest.mark.parametrize("server_changed", [False, True])
def test_write_back_pushes_the_occurrence_override(monkeypatch, server_changed):
    from src.caldav_writeback import _stable_cal_id, push_event

    payload, row = _drag_pulled_occurrence(monkeypatch)
    assert len(payload["local_overrides"]) == 1 and calendar_ical.LOCAL_EDIT not in payload["ical_raw"]
    server_body = BERLIN_SERIES.replace("SUMMARY:Standup\r\nDTSTART", "SUMMARY:Standup\r\nLOCATION:B\r\nDTSTART", 1)
    dav = _FakeDav(server_body if server_changed else BERLIN_SERIES)
    if server_changed:
        dav.objects[_PulledObject.url] = (server_body, '"e9"')

    res = push_event([_DavCalendar(dav)], _stable_cal_id(_PullCalendar.url, owner=_OWNER), payload, owner=_OWNER)

    assert res["ok"] and "overrides" in res["applied"]
    body, headers = dav.puts[-1]
    assert "If-Match" in headers and "X-ODYSSEUS" not in body
    override = _pushed_override(body)
    assert override["DTSTART"].dt.astimezone(timezone.utc) == datetime(2026, 4, 16, 9, 0, tzinfo=timezone.utc)
    assert "Standup (moved)" in body, "the server's own overrides must survive"
    if server_changed:
        assert "LOCATION:B" in body


def test_push_result_keeps_an_occurrence_moved_while_the_push_was_in_flight(monkeypatch):
    payload, row = _drag_pulled_occurrence(monkeypatch)
    fields = calendar_ical.row_fields(row)
    occ = calendar_ical.find_occurrence(fields, row.ical_raw, "2026-03-18T08:00")
    late_raw = calendar_ical.upsert_override(
        row.ical_raw, fields, occ, dtstart=datetime(2026, 3, 19, 8, 0), dtend=datetime(2026, 3, 19, 8, 15),
        is_utc=True, text={}, mark=True,
    )

    stored, unpushed = calendar_ical.keep_unpushed_edits(
        late_raw, BERLIN_SERIES, payload["local_overrides"], row.uid,
    )

    assert unpushed is True
    _, local = calendar_ical.split_local_edits(stored, row.uid)
    assert len(local) == 1 and "20260319" in local[0]
    assert calendar_ical.keep_unpushed_edits(row.ical_raw, BERLIN_SERIES, payload["local_overrides"], row.uid) == (
        BERLIN_SERIES, False,
    )

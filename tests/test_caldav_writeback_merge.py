"""CalDAV write-back must not clobber the server copy (research C1, C7).

Write-back used to rebuild a pulled event from nine columns and PUT it over
the server object with no precondition: attendees, alarms, overrides,
categories and the source TZID were wiped, and a concurrent server change was
silently overwritten. These tests drive ``push_event`` against a fake CalDAV
server that enforces ``If-Match`` / ``If-None-Match`` like a real one.
"""

import importlib.util
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from caldav.lib.error import NotFoundError
from icalendar import Calendar

from src.caldav_writeback import _stable_cal_id, merge_event_ical, push_event

CAL_URL = "https://dav.example.com/cal/home/"
HREF = CAL_URL + "standup.ics"
CAL_ID = _stable_cal_id(CAL_URL)

SERVER_ICS = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Other//EN\r\n"
    "BEGIN:VTIMEZONE\r\nTZID:Europe/Berlin\r\n"
    "BEGIN:STANDARD\r\nDTSTART:19701025T030000\r\nTZOFFSETFROM:+0200\r\n"
    "TZOFFSETTO:+0100\r\nRRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU\r\nEND:STANDARD\r\n"
    "BEGIN:DAYLIGHT\r\nDTSTART:19700329T020000\r\nTZOFFSETFROM:+0100\r\n"
    "TZOFFSETTO:+0200\r\nRRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU\r\nEND:DAYLIGHT\r\n"
    "END:VTIMEZONE\r\n"
    # The override comes first: the pull copies the last VEVENT of a UID into
    # the local row, so here the row reflects the master.
    "BEGIN:VEVENT\r\nUID:standup\r\nDTSTAMP:20260101T000000Z\r\nSUMMARY:Standup\r\n"
    "RECURRENCE-ID;TZID=Europe/Berlin:20260617T090000\r\n"
    "DTSTART;TZID=Europe/Berlin:20260617T100000\r\n"
    "DTEND;TZID=Europe/Berlin:20260617T101500\r\n"
    "END:VEVENT\r\n"
    "BEGIN:VEVENT\r\nUID:standup\r\nDTSTAMP:20260101T000000Z\r\nSUMMARY:Standup\r\n"
    "LOCATION:Room 1\r\n"
    "DTSTART;TZID=Europe/Berlin:20260610T090000\r\n"
    "DTEND;TZID=Europe/Berlin:20260610T091500\r\n"
    "RRULE:FREQ=WEEKLY;BYDAY=WE\r\nCATEGORIES:Work\r\nX-CUSTOM:keep-me\r\n"
    "ORGANIZER:mailto:boss@example.com\r\n"
    "ATTENDEE;CN=Ann:mailto:ann@example.com\r\n"
    "BEGIN:VALARM\r\nACTION:DISPLAY\r\nDESCRIPTION:Reminder\r\nTRIGGER:-PT10M\r\nEND:VALARM\r\n"
    "END:VEVENT\r\nEND:VCALENDAR\r\n"
)


class FakeDav:
    """Minimal CalDAV object store honouring conditional PUTs."""

    def __init__(self):
        self.objects = {}
        self.puts = []
        self._n = 0

    def store(self, href, body):
        self._n += 1
        self.objects[href] = (body, f'"e{self._n}"')
        return self.objects[href][1]

    def put(self, href, body, headers):
        self.puts.append((href, dict(headers)))
        current = self.objects.get(href)
        if headers.get("If-None-Match") == "*" and current is not None:
            return SimpleNamespace(status=412, headers={})
        if "If-Match" in headers and (current is None or current[1] != headers["If-Match"]):
            return SimpleNamespace(status=412, headers={})
        etag = self.store(href, body)
        return SimpleNamespace(status=204 if current else 201, headers={"ETag": etag})

    def request(self, href, method="GET"):
        assert method == "GET"
        if href not in self.objects:
            return SimpleNamespace(status=404, headers={}, raw="")
        body, etag = self.objects[href]
        return SimpleNamespace(status=200, headers={"ETag": etag}, raw=body)


class FakeCalendar:
    def __init__(self, dav):
        self.url = CAL_URL
        self.client = dav

    def event_by_uid(self, uid):
        for href, (body, _) in self.client.objects.items():
            if f"UID:{uid}\r\n" in body:
                return SimpleNamespace(url=href)
        raise NotFoundError("missing")


def _pulled_event(dav, **edits):
    """The write-back payload of a row pulled from ``SERVER_ICS``."""
    etag = dav.store(HREF, SERVER_ICS)
    ev = dict(
        uid="standup", summary="Standup", description="", location="Room 1",
        dtstart=datetime(2026, 6, 10, 7, 0), dtend=datetime(2026, 6, 10, 7, 15),
        all_day=False, is_utc=True, tzid="Europe/Berlin",
        rrule="FREQ=WEEKLY;BYDAY=WE", recurrence_exdates=[],
        remote_href=HREF, remote_etag=etag, ical_raw=SERVER_ICS,
    )
    ev.update(edits)
    return ev


def _master(body):
    cal = Calendar.from_ical(body)
    return [c for c in cal.walk("VEVENT") if c.get("recurrence-id") is None][0], cal


def _assert_server_data_kept(body):
    master, cal = _master(body)
    assert str(master["attendee"]) == "mailto:ann@example.com"
    assert master["categories"].cats == ["Work"]
    assert str(master["x-custom"]) == "keep-me"
    assert [c.name for c in master.subcomponents] == ["VALARM"]
    assert len([c for c in cal.walk("VEVENT") if c.get("recurrence-id") is not None]) == 1


def test_summary_edit_keeps_unmodelled_data_and_sends_if_match():
    dav = FakeDav()
    ev = _pulled_event(dav, summary="Daily sync")
    sent_etag = ev["remote_etag"]

    res = push_event([FakeCalendar(dav)], CAL_ID, ev)

    assert res["ok"] and res["updated"] and res["applied"] == ["summary"]
    assert dav.puts == [(HREF, {"Content-Type": "text/calendar; charset=utf-8", "If-Match": sent_etag})]
    body = dav.objects[HREF][0]
    master, _ = _master(body)
    assert str(master["summary"]) == "Daily sync"
    _assert_server_data_kept(body)
    # An unedited start keeps the source zone instead of becoming UTC.
    assert "DTSTART;TZID=Europe/Berlin:20260610T090000" in body
    assert res["ical_raw"] == body and res["remote_etag"] == dav.objects[HREF][1]


def test_time_edit_is_written_as_wall_time_in_the_event_zone():
    dav = FakeDav()
    ev = _pulled_event(dav, dtstart=datetime(2026, 6, 10, 8, 0), dtend=datetime(2026, 6, 10, 8, 30))

    res = push_event([FakeCalendar(dav)], CAL_ID, ev)

    body = dav.objects[HREF][0]
    assert res["ok"] and res["applied"] == ["time"]
    assert "DTSTART;TZID=Europe/Berlin:20260610T100000" in body
    assert "DTEND;TZID=Europe/Berlin:20260610T103000" in body
    _assert_server_data_kept(body)


def test_unedited_event_is_not_rewritten():
    dav = FakeDav()
    res = push_event([FakeCalendar(dav)], CAL_ID, _pulled_event(dav))
    assert res["ok"] and res.get("unchanged")
    assert dav.puts == []


def test_412_merges_server_change_to_another_field():
    dav = FakeDav()
    ev = _pulled_event(dav, summary="Daily sync")
    # Someone moves the meeting room on the server after our pull.
    dav.store(HREF, SERVER_ICS.replace("LOCATION:Room 1", "LOCATION:Room 9"))

    res = push_event([FakeCalendar(dav)], CAL_ID, ev)

    assert res["ok"] and res["merged"] and "conflicts" not in res
    master, _ = _master(dav.objects[HREF][0])
    assert str(master["summary"]) == "Daily sync"
    assert str(master["location"]) == "Room 9"
    # First PUT used the stale ETag and got 412; the retry used the fresh one.
    assert [h["If-Match"] for _, h in dav.puts] == ['"e1"', '"e2"']


def test_412_conflict_on_same_field_keeps_server_value():
    dav = FakeDav()
    ev = _pulled_event(dav, summary="Mine")
    server_copy = SERVER_ICS.replace("SUMMARY:Standup\r\nLOCATION", "SUMMARY:Theirs\r\nLOCATION")
    dav.store(HREF, server_copy)

    res = push_event([FakeCalendar(dav)], CAL_ID, ev)

    assert res["ok"] and res["conflicts"] == ["summary"]
    assert dav.objects[HREF][0] == server_copy  # nothing rewritten
    assert res["ical_raw"] == server_copy and res["remote_etag"] == dav.objects[HREF][1]


def test_create_uses_if_none_match_and_never_overwrites():
    dav = FakeDav()
    cal = FakeCalendar(dav)
    new = dict(uid="fresh", summary="New", dtstart=datetime(2026, 6, 1, 9), dtend=datetime(2026, 6, 1, 10),
               all_day=False, is_utc=True, tzid="Europe/Berlin")

    res = push_event([cal], CAL_ID, new)

    assert res["ok"] and res["created"]
    assert dav.puts[-1][1]["If-None-Match"] == "*"
    assert "DTSTART;TZID=Europe/Berlin:20260601T110000" in dav.objects[CAL_URL + "fresh.ics"][0]

    # A resource already at that URL (but not found by UID) is left alone.
    dav.objects[CAL_URL + "other.ics"] = ("BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n", '"x"')
    res = push_event([cal], CAL_ID, dict(new, uid="other"))
    assert res["ok"] is False and res["status"] == 412
    assert dav.objects[CAL_URL + "other.ics"][1] == '"x"'


def test_server_deleted_copy_is_recreated_from_the_patched_object():
    dav = FakeDav()
    ev = _pulled_event(dav, summary="Daily sync")
    del dav.objects[HREF]

    res = push_event([FakeCalendar(dav)], CAL_ID, ev)

    assert res["ok"] and res["created"]
    _assert_server_data_kept(res["ical_raw"])


def test_unknown_base_with_changed_server_copy_is_a_conflict():
    # A row pulled before raw storage existed, whose server copy changed since.
    server = SERVER_ICS.replace("SUMMARY:Standup\r\nLOCATION", "SUMMARY:Theirs\r\nLOCATION")
    ev = _pulled_event(FakeDav(), summary="Mine")
    body, applied, conflicts = merge_event_ical(None, server, ev)
    assert body is None and applied == [] and conflicts == ["summary"]


def test_pull_then_edit_round_trip_keeps_server_data(tmp_path, monkeypatch):
    import src.caldav_sync as sync

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'calendar.db'}")
    spec = importlib.util.spec_from_file_location("core.database", Path("core/database.py"))
    dbmod = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "core.database", dbmod)
    spec.loader.exec_module(dbmod)
    dbmod.Base.metadata.create_all(dbmod.engine)

    dav = FakeDav()
    dav.store(HREF, SERVER_ICS)

    class PulledObject:
        url = HREF
        data = SERVER_ICS
        etag = '"e1"'

    class PullCalendar(FakeCalendar):
        name = "Home"

        def date_search(self, **_kw):
            return [PulledObject()]

    client = SimpleNamespace(
        principal=lambda: SimpleNamespace(calendars=lambda: [PullCalendar(dav)]),
        close=lambda: None,
    )
    monkeypatch.setattr(sync, "_build_dav_client", lambda *a: client)
    sync._sync_blocking("alice", CAL_URL, "u", "p")

    session = dbmod.SessionLocal()
    try:
        row = session.query(dbmod.CalendarEvent).filter_by(uid="standup").one()
        assert row.ical_raw == SERVER_ICS and row.remote_etag == '"e1"'
        row.location = "Room 2"
        ev = sync._event_payload(row)
    finally:
        session.close()

    res = push_event([FakeCalendar(dav)], row.calendar_id, ev, owner="alice")

    assert res["ok"] and res["applied"] == ["location"]
    master, _ = _master(dav.objects[HREF][0])
    assert str(master["location"]) == "Room 2"
    _assert_server_data_kept(dav.objects[HREF][0])

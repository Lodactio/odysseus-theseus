"""Repeating note reminders that repeat from completion, and the read-only
VTODO export of notes with a due date.

With `repeat_from: completion` a repeating checklist moves on when its last
open task is ticked, from that moment in the note's zone, and the scanner and
the browser no longer move it on delivery.
"""
import datetime

import pytest

from core.note_reminders import advance_from_completion, normalize_repeat_from
from core.note_vtodo import repeat_to_rrule
from tests.test_note_reminder_schedule import INSTANT, UTC, api, scan, utc_server  # noqa: F401

NY = "America/New_York"


# ---------------------------------------------------------------------------
# Time rules
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("due, repeat, completed, expected", [
    # Completed at 07:00 the day after a missed 09:00: tomorrow at 09:00, not today.
    ("2026-10-05T09:00", "daily", "2026-10-07T11:00Z", "2026-10-08T09:00"),
    # Late at night still steps one day from the completion day.
    ("2026-10-07T09:00", "daily", "2026-10-08T03:30Z", "2026-10-08T09:00"),
    # Weekly Wednesday, completed on Friday: the next Wednesday after it.
    ("2026-09-30T09:00", "weekly:3", "2026-10-09T15:00Z", "2026-10-14T09:00"),
    # Monthly day 15 completed on 3 December: 15 January.
    ("2026-11-15T09:00", "monthly:day:15", "2026-12-03T15:00Z", "2027-01-15T09:00"),
    # Yearly: a year after completion.
    ("2025-03-01T09:00", "yearly", "2026-10-07T15:00Z", "2027-10-07T09:00"),
    # A date-only due stays date-only.
    ("2026-10-05", "daily", "2026-10-07T15:00Z", "2026-10-08"),
])
def test_advance_from_completion_steps_from_the_completion_day(due, repeat, completed, expected):
    when = datetime.datetime.fromisoformat(completed.replace("Z", "+00:00"))
    assert advance_from_completion(due, repeat, NY, when) == expected


def test_repeat_from_values():
    assert normalize_repeat_from(None) is None
    assert normalize_repeat_from(" Completion ") == "completion"
    assert normalize_repeat_from("due") == "due"
    with pytest.raises(ValueError):
        normalize_repeat_from("whenever")


# ---------------------------------------------------------------------------
# The scanner does not advance on delivery
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_scanner_delivers_but_does_not_advance_a_completion_reminder(scan):
    scan.add("chores", "2026-10-07T09:00", due_tz=NY, repeat="daily", repeat_from="completion",
             content="- [ ] dishes\n")
    assert await scan.run() == ["chores"]
    assert scan.row("chores").due_date == "2026-10-07T09:00"
    scan.clock.now = INSTANT + datetime.timedelta(hours=3)
    assert await scan.run() == [], "too late to resend, and it waits for completion"
    assert scan.row("chores").due_date == "2026-10-07T09:00"


# ---------------------------------------------------------------------------
# REST: ticking the last task advances, once
# ---------------------------------------------------------------------------

async def _checklist(api, **extra):
    r = await api.call("POST", "/api/notes", json={
        "title": "chores", "note_type": "checklist", "due_date": "2020-01-01T09:00", "due_tz": NY,
        "repeat": "daily", "items": [{"text": "a", "done": False}, {"text": "b", "done": False}], **extra,
    })
    assert r.status_code == 200, r.text
    return r.json()


async def _tick(api, note, index, done=True):
    r = await api.call("POST", f"/api/notes/{note['id']}/items/{index}/toggle",
                       json={"body_revision": note["body_revision"], "done": done})
    assert r.status_code == 200, r.text
    return r.json()["note"]


@pytest.mark.asyncio
async def test_ticking_the_last_task_advances_from_completion(api):
    note = await _checklist(api, repeat_from="completion")
    assert note["repeat_from"] == "completion"
    note = await _tick(api, note, 0)
    assert note["due_date"] == "2020-01-01T09:00", "one task still open"
    note = await _tick(api, note, 1)
    assert note["due_date"] > "2026-01-01", "stepped on from now, not from 2020"
    assert note["due_tz"] == NY
    assert all(item["done"] for item in note["items"]), "tasks stay ticked, as on any repeat"
    moved = note["due_date"]
    # Setting a ticked task to ticked again is not a new completion.
    note = await _tick(api, note, 1, done=True)
    assert note["due_date"] == moved


@pytest.mark.asyncio
async def test_due_mode_ticking_does_not_advance(api):
    note = await _checklist(api)
    assert note["repeat_from"] == "due"
    note = await _tick(api, note, 0)
    note = await _tick(api, note, 1)
    assert note["due_date"] == "2020-01-01T09:00"


@pytest.mark.asyncio
async def test_items_write_completing_the_list_advances(api):
    note = await _checklist(api, repeat_from="completion")
    r = await api.call("PUT", f"/api/notes/{note['id']}", json={
        "items": [{"text": "a", "done": True}, {"text": "b", "done": True}],
        "body_revision": note["body_revision"],
    })
    assert r.status_code == 200, r.text
    assert r.json()["due_date"] > "2026-01-01"


@pytest.mark.asyncio
async def test_browser_advance_is_not_applied_to_a_completion_reminder(api):
    note = await _checklist(api, repeat_from="completion")
    r = await api.call("PUT", f"/api/notes/{note['id']}",
                       json={"due_date": "2020-01-02T09:00", "base_due_date": "2020-01-01T09:00"})
    assert r.status_code == 200, r.text
    assert r.json()["due_date"] == "2020-01-01T09:00"
    # The owner editing the date still works.
    r = await api.call("PUT", f"/api/notes/{note['id']}", json={"due_date": "2020-01-03T09:00"})
    assert r.json()["due_date"] == "2020-01-03T09:00"


@pytest.mark.asyncio
async def test_repeat_from_is_validated_and_updatable(api):
    r = await api.call("POST", "/api/notes", json={"title": "x", "repeat_from": "sometimes"})
    assert r.status_code == 422
    note = await _checklist(api)
    r = await api.call("PUT", f"/api/notes/{note['id']}", json={"repeat_from": "completion"})
    assert r.status_code == 200, r.text
    assert api.row(note["id"]).repeat_from == "completion"


# ---------------------------------------------------------------------------
# The agent tool
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_manage_notes_accepts_repeat_from_and_completion_advances(api, monkeypatch):
    import json

    from src.tools import notes as tool

    monkeypatch.setattr(tool, "reserve_upload_references", lambda *a, **kw: None)
    note = await _checklist(api)

    async def call(**args):
        return await tool.do_manage_notes(json.dumps(args), owner="alice")

    out = await call(action="update", id=note["id"], repeat_from="never")
    assert out["exit_code"] == 1 and "repeat_from" in out["error"]
    out = await call(action="update", id=note["id"], repeat_from="completion")
    assert out["exit_code"] == 0, out
    assert api.row(note["id"]).repeat_from == "completion"
    revision = (await api.call("GET", f"/api/notes/{note['id']}")).json()["body_revision"]
    out = await call(action="toggle_item", id=note["id"], index=0, done=True, body_revision=revision)
    assert out["exit_code"] == 0, out
    revision = (await api.call("GET", f"/api/notes/{note['id']}")).json()["body_revision"]
    out = await call(action="toggle_item", id=note["id"], index=1, done=True, body_revision=revision)
    assert out["exit_code"] == 0, out
    assert api.row(note["id"]).due_date > "2026-01-01"


# ---------------------------------------------------------------------------
# VTODO export
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("repeat, wall, expected", [
    ("daily", "2026-10-07T09:00", "FREQ=DAILY"),
    ("weekly:3", "2026-10-07T09:00", "FREQ=WEEKLY;BYDAY=WE"),
    ("weekly", "2026-10-07T09:00", "FREQ=WEEKLY;BYDAY=WE"),
    ("monthly:day:15", "2026-10-15T09:00", "FREQ=MONTHLY;BYMONTHDAY=15"),
    ("monthly:day:31", "2026-10-31T09:00", "FREQ=MONTHLY;BYMONTHDAY=-1"),
    ("monthly:day:30", "2026-10-30T09:00", "FREQ=MONTHLY;BYMONTHDAY=28,29,30;BYSETPOS=-1"),
    ("monthly:nth:2:4", "2026-10-08T09:00", "FREQ=MONTHLY;BYDAY=2TH"),
    ("monthly:nth:5:4", "2026-10-29T09:00", "FREQ=MONTHLY;BYDAY=-1TH"),
    ("monthly:last:0", "2026-10-25T09:00", "FREQ=MONTHLY;BYDAY=-1SU"),
    ("yearly", "2026-10-07T09:00", "FREQ=YEARLY"),
    ("yearly", "2028-02-29T09:00", None),
    ("none", "2026-10-07T09:00", None),
    ("fortnightly", "2026-10-07T09:00", None),
])
def test_repeat_rule_translation(repeat, wall, expected):
    assert repeat_to_rrule(repeat, datetime.datetime.fromisoformat(wall)) == expected


@pytest.mark.parametrize("due, repeat", [
    ("2026-10-31T09:00", "monthly:day:30"),
    ("2026-01-31T09:00", "monthly:day:31"),
    ("2026-10-29T09:00", "monthly:nth:5:4"),
    ("2026-10-25T09:00", "monthly:last:0"),
    ("2026-10-07T09:00", "weekly:3"),
])
def test_translated_rules_match_the_server_advance(due, repeat):
    """The RRULE's occurrences are the ones the server would step through."""
    from dateutil.rrule import rrulestr

    from core.note_reminders import advance_due

    start = datetime.datetime.fromisoformat(due)
    rule = rrulestr(repeat_to_rrule(repeat, start), dtstart=start)
    server, current = [], due
    for _ in range(14):
        current = advance_due(current, repeat, "UTC",
                              datetime.datetime.fromisoformat(current).replace(tzinfo=UTC))
        server.append(current)
    expected = [d.strftime("%Y-%m-%dT%H:%M") for d in rule.xafter(start, count=14)]
    assert server == expected


@pytest.mark.asyncio
async def test_export_renders_the_owners_due_notes_as_vtodo(api):
    from icalendar import Calendar

    from core.database import Note

    note = await _checklist(api)
    await api.call("PUT", f"/api/notes/{note['id']}", json={"content": "Body; with, specials\n" + "x" * 9000,
                                                             "replace_content": True,
                                                             "body_revision": note["body_revision"]})
    done = await _checklist(api, repeat_from="completion")
    await _tick(api, await _tick(api, done, 0), 1)
    await api.call("POST", "/api/notes", json={"title": "no date"})
    gone = await _checklist(api)
    await api.call("DELETE", f"/api/notes/{gone['id']}")
    # Another account's note never appears.
    import core.database as cdb
    with cdb.SessionLocal() as db:
        db.add(Note(id="bob-note", owner="bob", title="bob's", due_date="2026-10-07T09:00"))
        db.commit()

    r = await api.call("GET", "/api/notes/export.ics")
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/calendar")
    cal = Calendar.from_ical(r.text)
    todos = {str(t["UID"]): t for t in cal.walk("VTODO")}
    assert set(todos) == {f"{note['id']}@notes.odysseus", f"{done['id']}@notes.odysseus"}
    first = todos[f"{note['id']}@notes.odysseus"]
    assert str(first["SUMMARY"]) == "chores"
    assert first["DUE"].params["TZID"] == NY
    assert first["DUE"].dt.replace(tzinfo=None) == datetime.datetime(2020, 1, 1, 9)
    assert first["RRULE"].to_ical() == b"FREQ=DAILY"
    assert str(first["STATUS"]) == "NEEDS-ACTION"
    assert str(first["DESCRIPTION"]).startswith("Body; with, specials")
    assert len(str(first["DESCRIPTION"])) <= 4000
    alarm = first.walk("VALARM")[0]
    assert alarm["TRIGGER"].params["RELATED"] == "END"
    second = todos[f"{done['id']}@notes.odysseus"]
    assert str(second["STATUS"]) == "COMPLETED"
    assert "RRULE" not in second, "repeat from completion has no RRULE form"
    assert [str(tz["TZID"]) for tz in cal.walk("VTIMEZONE")] == [NY]


@pytest.mark.asyncio
async def test_export_needs_an_account(api, monkeypatch):
    import routes.note_routes as nr
    from fastapi import HTTPException

    def no_user(request):
        raise HTTPException(401, "Authentication required")

    monkeypatch.setattr(nr, "require_user", no_user)
    r = await api.call("GET", "/api/notes/export.ics")
    assert r.status_code == 401

"""Note tag filters match one tag, not the whole space-separated label.

`Note.label` holds tags separated by spaces (`work urgent`). The REST list,
the shared-with-me list, the manage_notes tool and the odysseus-notes CLI
must all find that note by `work`, and none may match a tag that only
contains the word (`homework`) or treat LIKE wildcards as wildcards. A
calendar reminder note stays one when the user adds a tag to it.
"""
import asyncio
import json
from types import SimpleNamespace

import pytest

import core.database as cdb
from core.database import Note, NoteShare
from core.note_tags import has_tag, parse_tags
from src import tool_implementations
from tests.helpers.cli_loader import load_script
from tests.helpers.database import disposable_database
from tests.helpers.note_routes_client import notes_routes_harness

_LABELS = {
    "multi": "work urgent",
    "single": "work",
    "hashed": "#work",
    "lookalike": "homework",
    "wild": "w_rk",
    "none": None,
}


def _seed(factory, owner="alice"):
    with factory() as db:
        for note_id, label in _LABELS.items():
            db.add(Note(id=note_id, owner=owner, title=note_id, content="", label=label))
        db.commit()


@pytest.mark.parametrize("label,tag,expected", [
    ("work urgent", "work", True),
    ("work\turgent", "urgent", True),
    ("#work", "work", True),
    ("work", "#work", True),
    ("homework", "work", False),
    ("work-urgent", "work", False),
    (None, "work", False),
    ("work", "", False),
])
def test_has_tag_matches_whole_tags(label, tag, expected):
    assert has_tag(label, tag) is expected


def test_parse_tags_matches_the_frontend_reading():
    assert parse_tags("  #work  urgent work ") == ["work", "urgent"]


@pytest.mark.asyncio
async def test_list_route_matches_one_tag_in_own_and_shared_notes(monkeypatch, tmp_path):
    with notes_routes_harness(monkeypatch, tmp_path) as h:
        h.seed("shared-multi", "", owner="carol")
        h.seed("shared-other", "", owner="carol")
        with cdb.SessionLocal() as db:
            db.get(Note, "shared-multi").label = "errands work"
            db.get(Note, "shared-other").label = "homework"
            for note_id, label in _LABELS.items():
                db.add(Note(id=note_id, owner="bob", title=note_id, content="", label=label))
            db.commit()

        r = await h.call("GET", "/api/notes", user="bob", params={"label": "work"})
        assert r.status_code == 200
        assert sorted(n["id"] for n in r.json()["notes"]) == ["hashed", "multi", "shared-multi", "single"]

        r = await h.call("GET", "/api/notes", user="bob", params={"label": "w_rk"})
        assert [n["id"] for n in r.json()["notes"]] == ["wild"]

        r = await h.call("GET", "/api/notes", user="bob")
        assert len(r.json()["notes"]) == len(_LABELS) + 2


@pytest.fixture
def factory(monkeypatch, tmp_path):
    with disposable_database(tmp_path) as f:
        monkeypatch.setattr(cdb, "SessionLocal", f)
        yield f


def test_manage_notes_list_matches_one_tag(factory):
    _seed(factory)
    out = asyncio.run(tool_implementations.do_manage_notes(json.dumps({"action": "list", "label": "work"}), owner="alice"))
    text = json.dumps(out)
    for note_id in ("multi", "single", "hashed"):
        assert f"[{note_id}]" in text
    for note_id in ("lookalike", "wild", "none"):
        assert f"[{note_id}]" not in text


def test_manage_notes_keeps_calendar_reminder_with_extra_tag_hidden(factory):
    with factory() as db:
        db.add(Note(id="cal-tagged", owner="alice", title="Calendar reminder: Dentist", source="calendar", label="calendar health"))
        db.add(Note(id="plain", owner="alice", title="Plain", label="health"))
        db.commit()
    listed = json.dumps(asyncio.run(tool_implementations.do_manage_notes(json.dumps({"action": "list"}), owner="alice")))
    assert "[plain]" in listed and "[cal-tagged]" not in listed
    with_cal = json.dumps(asyncio.run(tool_implementations.do_manage_notes(
        json.dumps({"action": "list", "include_calendar_reminders": True}), owner="alice")))
    assert "[cal-tagged]" in with_cal


def test_cli_list_matches_one_tag(factory, monkeypatch, capsys):
    _seed(factory)
    cli = load_script("odysseus-notes")
    monkeypatch.setattr(cli, "SessionLocal", factory)
    cli.cmd_list(SimpleNamespace(archived=False, label="work", pinned=False, limit=50, pretty=False))
    ids = sorted(n["id"] for n in json.loads(capsys.readouterr().out))
    assert ids == ["hashed", "multi", "single"]


def test_calendar_finds_and_deletes_its_reminder_after_user_adds_a_tag(factory):
    from datetime import datetime

    from core.database import CalendarCal, CalendarEvent
    from routes.calendar_routes import _calendar_reminder_for_event, _delete_calendar_reminders_for_event

    with factory() as db:
        cal = CalendarCal(id="cal-1", owner="alice", name="Personal")
        ev = CalendarEvent(uid="ev-1", calendar_id=cal.id, summary="Pickup",
                           dtstart=datetime(2026, 8, 31, 8, 0), dtend=datetime(2026, 8, 31, 8, 30), all_day=False)
        db.add_all([cal, ev])
        db.add(Note(id="rem", owner="alice", title="Reminder: Pickup", label="calendar kids",
                    due_date="2026-08-31T07:45:00Z", source="calendar", archived=False))
        db.add(Note(id="other", owner="alice", title="Reminder: Pickup", label="calendars",
                    due_date="2026-08-31T07:50:00Z", source="calendar", archived=False))
        db.commit()
        assert _calendar_reminder_for_event(db, "alice", ev)["note_id"] == "rem"
        assert _delete_calendar_reminders_for_event(db, "alice", ev) == 1
        db.commit()
        assert [n.id for n in db.query(Note).all()] == ["other"]

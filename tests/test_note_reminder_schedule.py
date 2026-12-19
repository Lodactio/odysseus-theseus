"""Note reminders fire in the note's time zone, catch up after downtime, and
repeating reminders advance on the server exactly once.

The browser stores a reminder as wall-clock text ('2026-10-07T09:00'). The
server used to read that text in its own zone (UTC in Docker), so email, ntfy
and webhook reminders fired hours off; it only fired within ±90 s, so a
reminder due while it was down was lost; and only the browser advanced a
repeating reminder, so with no tab open it fired once and stopped.
"""
from src.reminders import delivery as reminder_delivery
import contextlib
import datetime
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from core.note_reminders import advance_due, parse_due
from tests.helpers.database import disposable_database

UTC = datetime.timezone.utc
# 13:00 UTC is 09:00 in New York (EDT) on this date.
INSTANT = datetime.datetime(2026, 10, 7, 13, tzinfo=UTC)


@pytest.fixture
def utc_server(monkeypatch):
    """Run as a server whose own zone is UTC, as in the Docker image."""
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


# ---------------------------------------------------------------------------
# Time rules
# ---------------------------------------------------------------------------

def test_wall_clock_due_is_read_in_the_note_zone(utc_server):
    assert parse_due("2026-10-07T09:00", "America/New_York") == INSTANT
    assert parse_due("2026-10-07T09:00", None) == datetime.datetime(2026, 10, 7, 9, tzinfo=UTC)
    assert parse_due("2026-10-07T13:00:00Z", "Asia/Tokyo") == INSTANT
    assert parse_due("2026-10-07T09:00", "Not/AZone") == datetime.datetime(2026, 10, 7, 9, tzinfo=UTC)


@pytest.mark.parametrize("due, repeat, now, expected", [
    # Daily keeps the wall-clock time across the DST change (1 Nov 2026 in New York).
    ("2026-10-31T09:00", "daily", "2026-10-31T13:30Z", "2026-11-01T09:00"),
    # Skips every missed occurrence, like the browser.
    ("2026-10-01T09:00", "daily", "2026-10-07T13:30Z", "2026-10-08T09:00"),
    # weekly:3 is Wednesday (JavaScript numbering, Sunday is 0).
    ("2026-10-07T09:00", "weekly:3", "2026-10-07T13:30Z", "2026-10-14T09:00"),
    ("2026-01-31T09:00", "monthly:day:31", "2026-01-31T15:00Z", "2026-02-28T09:00"),
    # 2nd Thursday, last Sunday; a 5th weekday that a month lacks falls back a week.
    ("2026-10-08T09:00", "monthly:nth:2:4", "2026-10-08T14:00Z", "2026-11-12T09:00"),
    ("2026-10-25T09:00", "monthly:last:0", "2026-10-25T14:00Z", "2026-11-29T09:00"),
    ("2026-10-29T09:00", "monthly:nth:5:4", "2026-10-29T14:00Z", "2026-11-26T09:00"),
    # Legacy bare values take their parameters from the date.
    ("2026-10-07T09:00", "weekly", "2026-10-07T13:30Z", "2026-10-14T09:00"),
    ("2028-02-29T09:00", "yearly", "2028-02-29T15:00Z", "2029-03-01T09:00"),
])
def test_advance_matches_the_browser_rules(due, repeat, now, expected):
    now_dt = datetime.datetime.fromisoformat(now.replace("Z", "+00:00"))
    assert advance_due(due, repeat, "America/New_York", now_dt) == expected


def test_advance_ignores_non_repeating_and_unreadable_dates():
    assert advance_due("2026-10-07T09:00", "none", "UTC", INSTANT) is None
    assert advance_due("soon", "daily", "UTC", INSTANT) is None


# ---------------------------------------------------------------------------
# The background scanner
# ---------------------------------------------------------------------------

@pytest.fixture
def scan(tmp_path, monkeypatch, utc_server):
    from core import database
    from routes import note_routes
    from src import builtin_actions, settings

    clock = SimpleNamespace(now=INSTANT)

    class Clock(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.now.astimezone(tz) if tz else clock.now.replace(tzinfo=None)

    sent = []
    config = {"reminder_channel": "browser"}

    # The real dispatcher, so its delivery receipts take part; the in-app
    # notification queue records what was sent.
    queue = SimpleNamespace(add_notification=lambda **kw: sent.append(kw["task_id"].removeprefix("reminder-")))
    monkeypatch.setattr(reminder_delivery, "_scheduler_ref", queue)
    monkeypatch.setattr(reminder_delivery, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(settings, "load_settings", lambda: config)
    monkeypatch.setattr(builtin_actions, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(datetime, "datetime", Clock)
    with disposable_database(tmp_path) as factory:
        monkeypatch.setattr(database, "SessionLocal", factory)

        def add(note_id, due, **fields):
            with factory() as db:
                db.add(database.Note(id=note_id, owner="alice", title=note_id, due_date=due, **fields))
                db.commit()

        def row(note_id):
            with factory() as db:
                return db.get(database.Note, note_id)

        async def run():
            sent.clear()
            try:
                await builtin_actions.action_ping_notes("alice")
            except builtin_actions.TaskNoop:
                pass
            return list(sent)

        yield SimpleNamespace(add=add, row=row, run=run, clock=clock, config=config, factory=factory)


@pytest.mark.asyncio
async def test_reminder_fires_at_the_note_zone_time_not_the_server_zone(scan):
    scan.add("ny", "2026-10-07T09:00", due_tz="America/New_York")
    scan.clock.now = datetime.datetime(2026, 10, 7, 9, tzinfo=UTC)
    assert await scan.run() == [], "09:00 UTC is 05:00 in New York"
    scan.clock.now = INSTANT
    assert await scan.run() == ["ny"]


@pytest.mark.asyncio
async def test_legacy_note_uses_the_owner_configured_zone(scan):
    from core.database import CrewMember
    with scan.factory() as db:
        db.add(CrewMember(id="pa", owner="alice", name="PA", is_default_assistant=True, timezone="America/New_York"))
        db.commit()
    scan.add("legacy", "2026-10-07T09:00")
    assert await scan.run() == ["legacy"]


@pytest.mark.asyncio
async def test_missed_reminder_is_caught_up_once_within_the_setting(scan):
    scan.add("late", "2026-10-07T12:30", due_tz="UTC")       # 30 min overdue
    scan.add("too-late", "2026-10-07T11:30", due_tz="UTC")   # 90 min overdue
    assert await scan.run() == ["late"]
    scan.clock.now = INSTANT + datetime.timedelta(minutes=27)
    assert await scan.run() == [], "each occurrence is sent once, past the 25-minute re-ping window too"


@pytest.mark.asyncio
async def test_catchup_zero_keeps_the_old_window(scan):
    scan.config["reminder_catchup_minutes"] = 0
    scan.add("late", "2026-10-07T12:57", due_tz="UTC")
    scan.add("now", "2026-10-07T12:59", due_tz="UTC")
    assert await scan.run() == ["now"]


@pytest.mark.asyncio
async def test_repeating_reminder_advances_on_the_server_after_delivery(scan):
    scan.add("daily", "2026-10-07T09:00", due_tz="America/New_York", repeat="daily")
    assert await scan.run() == ["daily"]
    assert scan.row("daily").due_date == "2026-10-08T09:00"
    assert await scan.run() == []
    assert scan.row("daily").due_date == "2026-10-08T09:00", "advanced once"
    scan.clock.now = INSTANT + datetime.timedelta(days=1)
    assert await scan.run() == ["daily"]
    assert scan.row("daily").due_date == "2026-10-09T09:00"


@pytest.mark.asyncio
async def test_failed_delivery_does_not_advance(scan, monkeypatch):
    from routes import note_routes

    monkeypatch.setattr(reminder_delivery, "_scheduler_ref", None)  # nothing can deliver
    scan.add("daily", "2026-10-07T09:00", due_tz="America/New_York", repeat="daily")
    await scan.run()
    assert scan.row("daily").due_date == "2026-10-07T09:00"


@pytest.mark.asyncio
async def test_repeating_reminder_too_late_to_send_skips_ahead_silently(scan):
    scan.add("weekly", "2026-09-30T09:00", due_tz="America/New_York", repeat="weekly:3")
    assert await scan.run() == []
    assert scan.row("weekly").due_date == "2026-10-14T09:00"


# ---------------------------------------------------------------------------
# The browser's write: zone stored, advance is a compare-and-swap
# ---------------------------------------------------------------------------

class _Identity:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            scope.setdefault("state", {})["current_user"] = "alice"
        await self.app(scope, receive, send)


class _Auth:
    is_configured = True

    def get_privileges(self, user):
        return {}

    def is_admin(self, user):
        return False

    @contextlib.contextmanager
    def account_mutation_guard(self, **kw):
        yield

    @contextlib.contextmanager
    def account_deletion_guard(self, username):
        yield


@pytest.fixture
def api(monkeypatch, tmp_path):
    import core.database as cdb
    import routes.note_routes as nr

    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.delenv("LOCALHOST_BYPASS", raising=False)
    with disposable_database(tmp_path) as factory:
        monkeypatch.setattr(nr, "SessionLocal", factory)
        monkeypatch.setattr(cdb, "SessionLocal", factory)
        monkeypatch.setattr(nr, "reserve_upload_ids", lambda *a, **kw: None)
        auth = _Auth()
        monkeypatch.setattr("core.auth.AuthManager", lambda *a, **kw: auth)
        monkeypatch.setattr("core.auth._DEFAULT_AUTH_MANAGER", auth)
        app = FastAPI()
        app.state.auth_manager = auth
        app.include_router(nr.setup_note_routes(upload_handler=None))

        async def call(method, url, **kw):
            transport = httpx.ASGITransport(app=_Identity(app), client=("203.0.113.7", 54321))
            async with httpx.AsyncClient(transport=transport, base_url="http://notes.test") as c:
                return await c.request(method, url, **kw)

        def row(note_id):
            with factory() as db:
                return db.get(cdb.Note, note_id)

        yield SimpleNamespace(call=call, row=row)


@pytest.mark.asyncio
async def test_reminder_zone_is_stored_and_returned(api):
    r = await api.call("POST", "/api/notes", json={"title": "t", "due_date": "2026-10-07T09:00", "due_tz": "America/New_York"})
    assert r.status_code == 200, r.text
    note_id = r.json()["id"]
    assert r.json()["due_tz"] == "America/New_York"
    r = await api.call("PUT", f"/api/notes/{note_id}", json={"due_date": "2026-10-08T09:00", "due_tz": "Bogus/Zone"})
    assert r.status_code == 200, r.text
    assert api.row(note_id).due_tz is None, "an unknown zone falls back to the server's rules"


@pytest.mark.asyncio
async def test_browser_advance_does_not_step_past_a_server_advance(api):
    r = await api.call("POST", "/api/notes", json={"title": "t", "due_date": "2026-10-08T09:00", "repeat": "daily"})
    note_id = r.json()["id"]
    # The server already moved 2026-10-07 on to 2026-10-08; the browser's
    # advance from the old date must not apply.
    r = await api.call("PUT", f"/api/notes/{note_id}", json={"due_date": "2026-10-09T09:00", "base_due_date": "2026-10-07T09:00"})
    assert r.status_code == 200, r.text
    assert r.json()["due_date"] == "2026-10-08T09:00"
    r = await api.call("PUT", f"/api/notes/{note_id}", json={"due_date": "2026-10-09T09:00", "base_due_date": "2026-10-08T09:00"})
    assert r.json()["due_date"] == "2026-10-09T09:00"

"""Local-principal ownership for Calendar and Mail reminder notifications (#246).

Verifies that:
- with AUTH_ENABLED=false, Calendar reminders (stored under calendar
  FALLBACK_OWNER) and Mail reply reminders (stored under "") are delivered to
  DEFAULT_LOCAL_OWNER in both the live browser queue and NotificationLog,
  returned exactly once by GET /api/tasks/notifications, persisted once in
  GET /api/tasks/notification-logs, and not duplicated on rescan;
- with AUTH_ENABLED=false, a Mail reminder alone (no calendar owner), a custom
  FALLBACK_OWNER, and delegated API tokens behave properly;
- request sentinel owners are never rewritten to DEFAULT_LOCAL_OWNER;
- with AUTH_ENABLED=true, alice and bob each see only their own Calendar and
  Mail reminders, anonymous callers get [] without draining the queue, and
  FALLBACK_OWNER is not remapped to DEFAULT_LOCAL_OWNER.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from tests.helpers.import_state import clear_fake_database_modules

clear_fake_database_modules()

import core.database as cdb
import core.note_reminders as nr
import routes.calendar_routes as calendar_routes
import routes.task_routes as task_routes
import src.email_reply_reminders as err
from src.owner_identity import DEFAULT_LOCAL_OWNER, REQUEST_SENTINEL_OWNERS
from src.reminders import delivery, scheduler as reminder_scheduler
from src.task_scheduler import TaskScheduler

_SETTINGS = {
    "reminder_channel": "browser",
    "reminder_scan_interval_seconds": 60,
    "reminder_catchup_minutes": 10,
}


def _endpoint(router, path_suffix: str, method: str):
    return next(
        route.endpoint
        for route in router.routes
        if route.path.endswith(path_suffix) and method in route.methods
    )


def _req(user=None, *, api_token: bool = False):
    state = SimpleNamespace()
    if user is not None:
        state.current_user = user
    if api_token:
        state.api_token = True
        state.api_token_owner = user or "alice"
    return SimpleNamespace(state=state, headers={})


@pytest.fixture
def env(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'reminders.db'}",
        connect_args={"check_same_thread": False},
        poolclass=NullPool,
    )
    cdb.Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    monkeypatch.setattr(cdb, "SessionLocal", session_factory)
    monkeypatch.setattr(task_routes, "SessionLocal", session_factory)
    monkeypatch.setattr(nr, "owner_zone", lambda db, owner: "UTC")
    monkeypatch.setattr(err, "_answered", lambda owner, row: False)
    monkeypatch.setattr(delivery, "DATA_DIR", str(tmp_path))

    sch = TaskScheduler.__new__(TaskScheduler)
    sch._pending_notifications = []
    sch.ensure_defaults = AsyncMock()
    monkeypatch.setattr(delivery, "_scheduler_ref", sch)

    router = task_routes.setup_task_routes(sch)
    return SimpleNamespace(
        db=session_factory,
        scheduler=sch,
        get_notifications=_endpoint(router, "/notifications", "GET"),
        get_logs=_endpoint(router, "/notification-logs", "GET"),
    )


def _seed_calendar_reminder(db_factory, owner: str, start_utc: datetime, summary: str, minutes: int = 10):
    db = db_factory()
    try:
        cal = cdb.CalendarCal(id="cal-" + uuid.uuid4().hex[:8], owner=owner, name="Personal")
        ev = cdb.CalendarEvent(
            uid="ev-" + uuid.uuid4().hex[:8],
            calendar_id=cal.id,
            summary=summary,
            dtstart=start_utc.replace(tzinfo=None),
            dtend=(start_utc + timedelta(minutes=30)).replace(tzinfo=None),
            all_day=False,
            is_utc=True,
            reminder_minutes=minutes,
        )
        db.add(cal)
        db.add(ev)
        db.commit()
        return ev.uid
    finally:
        db.close()


def _seed_mail_reminder(db_factory, owner: str, fire_at_utc: datetime, subject: str):
    db = db_factory()
    try:
        row = err.create(
            db,
            owner,
            remind_at=fire_at_utc.replace(tzinfo=None),
            folder="INBOX",
            uid="u-" + uuid.uuid4().hex[:6],
            message_id=f"<{uuid.uuid4().hex[:8]}@example.test>",
            subject=subject,
            sender="sender@example.test",
        )
        return row.id
    finally:
        db.close()


def _log_rows(db_factory):
    db = db_factory()
    try:
        return db.query(cdb.NotificationLog).order_by(cdb.NotificationLog.timestamp.asc()).all()
    finally:
        db.close()


@pytest.mark.asyncio
async def test_auth_disabled_calendar_and_mail_reminders_reach_browser_and_history_once(env, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "false")
    now = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)

    _seed_calendar_reminder(env.db, calendar_routes.FALLBACK_OWNER, now + timedelta(minutes=10), "Board Sync")
    _seed_mail_reminder(env.db, "", now, "Quarterly Report")

    owners = env.scheduler._known_task_owners()
    assert owners == [calendar_routes.FALLBACK_OWNER]

    sent = []
    for owner in owners:
        sent.extend(await reminder_scheduler.scan_providers(owner, now=now, settings=_SETTINGS))
    assert sorted(sent) == ["Calendar reminder: Board Sync", "Reply: Quarterly Report"]

    # Rescanning must not deliver or persist a second copy.
    for owner in owners:
        assert await reminder_scheduler.scan_providers(owner, now=now + timedelta(seconds=30), settings=_SETTINGS) == []

    # Persisted rows belong to the established local principal, not FALLBACK_OWNER or None.
    rows = _log_rows(env.db)
    assert sorted(r.task_name for r in rows) == ["Calendar reminder: Board Sync", "Reply: Quarterly Report"]
    assert {r.owner for r in rows} == {DEFAULT_LOCAL_OWNER}

    # Live browser queue returns both reminders once and clears them.
    first_poll = await env.get_notifications(_req())
    assert sorted(n["task_name"] for n in first_poll["notifications"]) == [
        "Calendar reminder: Board Sync",
        "Reply: Quarterly Report",
    ]
    assert all(n["history_recorded"] is True for n in first_poll["notifications"])
    assert await env.get_notifications(_req()) == {"notifications": []}

    # History endpoint stays intact and shows both rows exactly once.
    history = await env.get_logs(_req(), limit=20)
    assert sorted(n["task_name"] for n in history["notifications"]) == [
        "Calendar reminder: Board Sync",
        "Reply: Quarterly Report",
    ]


@pytest.mark.asyncio
async def test_history_write_failure_still_delivers_live_notification(env, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "false")

    def unavailable_session():
        raise RuntimeError("Notification history storage unavailable")

    monkeypatch.setattr(cdb, "SessionLocal", unavailable_session)
    env.scheduler.add_notification("Reply: Follow up", "success", body="A test reminder")

    live = (await env.get_notifications(_req()))["notifications"]
    assert len(live) == 1
    assert live[0]["body"] == "A test reminder"
    assert live[0]["history_recorded"] is False
    assert await env.get_logs(_req(), limit=20) == {"notifications": []}


@pytest.mark.asyncio
async def test_auth_disabled_mail_only_reminder_reaches_browser_and_history_once(env, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "false")
    now = datetime(2026, 12, 30, 13, 0, tzinfo=timezone.utc)

    _seed_mail_reminder(env.db, "", now, "Renew Domain")

    owners = env.scheduler._known_task_owners()
    scan_owners = owners or [""]
    sent = []
    for owner in scan_owners:
        sent.extend(await reminder_scheduler.scan_providers(owner, now=now, settings=_SETTINGS))
    assert sent == ["Reply: Renew Domain"]

    rows = _log_rows(env.db)
    assert [(r.owner, r.task_name) for r in rows] == [(DEFAULT_LOCAL_OWNER, "Reply: Renew Domain")]

    first_poll = await env.get_notifications(_req())
    assert [n["task_name"] for n in first_poll["notifications"]] == ["Reply: Renew Domain"]
    assert await env.get_notifications(_req()) == {"notifications": []}

    history = await env.get_logs(_req(), limit=20)
    assert [n["task_name"] for n in history["notifications"]] == ["Reply: Renew Domain"]


@pytest.mark.asyncio
async def test_auth_disabled_custom_calendar_fallback_owner_maps_to_local_owner(env, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setattr(calendar_routes, "FALLBACK_OWNER", "operator@local.invalid")
    now = datetime(2026, 12, 30, 14, 0, tzinfo=timezone.utc)

    _seed_calendar_reminder(env.db, "operator@local.invalid", now + timedelta(minutes=10), "Dentist")

    sent = await reminder_scheduler.scan_providers("operator@local.invalid", now=now, settings=_SETTINGS)
    assert sent == ["Calendar reminder: Dentist"]

    rows = _log_rows(env.db)
    assert [(r.owner, r.task_name) for r in rows] == [(DEFAULT_LOCAL_OWNER, "Calendar reminder: Dentist")]

    polled = await env.get_notifications(_req())
    assert [n["task_name"] for n in polled["notifications"]] == ["Calendar reminder: Dentist"]


@pytest.mark.asyncio
@pytest.mark.parametrize("sentinel", sorted(REQUEST_SENTINEL_OWNERS))
async def test_auth_disabled_never_maps_request_sentinel_to_local_owner(env, monkeypatch, sentinel):
    monkeypatch.setenv("AUTH_ENABLED", "false")

    env.scheduler.add_notification("Sentinel task", "success", "t-s", owner=sentinel, body="body")

    rows = _log_rows(env.db)
    assert len(rows) == 1
    assert rows[0].owner is None
    assert await env.get_notifications(_req()) == {"notifications": []}
    assert await env.get_logs(_req(), limit=20) == {"notifications": []}


@pytest.mark.asyncio
async def test_auth_disabled_delegated_api_token_still_rejected(env, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "false")

    with pytest.raises(HTTPException) as exc:
        await env.get_notifications(_req("alice", api_token=True))

    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_auth_enabled_two_account_isolation_and_no_fallback_remap(env, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    now = datetime(2026, 12, 30, 15, 0, tzinfo=timezone.utc)

    _seed_calendar_reminder(env.db, "alice", now + timedelta(minutes=10), "Alice Event")
    _seed_mail_reminder(env.db, "alice", now, "Alice Mail")
    _seed_calendar_reminder(env.db, "bob", now + timedelta(minutes=10), "Bob Event")
    _seed_mail_reminder(env.db, "bob", now, "Bob Mail")
    _seed_calendar_reminder(env.db, calendar_routes.FALLBACK_OWNER, now + timedelta(minutes=10), "Fallback Event")

    for owner in ("alice", "bob", calendar_routes.FALLBACK_OWNER):
        await reminder_scheduler.scan_providers(owner, now=now, settings=_SETTINGS)

    # FALLBACK_OWNER must not be remapped to DEFAULT_LOCAL_OWNER when auth is on.
    rows = _log_rows(env.db)
    by_title = {r.task_name: r.owner for r in rows}
    assert by_title == {
        "Calendar reminder: Alice Event": "alice",
        "Reply: Alice Mail": "alice",
        "Calendar reminder: Bob Event": "bob",
        "Reply: Bob Mail": "bob",
        "Calendar reminder: Fallback Event": calendar_routes.FALLBACK_OWNER,
    }

    # Anonymous caller gets nothing and drains nothing.
    assert await env.get_notifications(_req()) == {"notifications": []}
    assert await env.get_logs(_req(), limit=20) == {"notifications": []}

    # Alice sees only Alice's reminders, once in live queue and persistently in history.
    alice_live = await env.get_notifications(_req("alice"))
    assert sorted(n["task_name"] for n in alice_live["notifications"]) == [
        "Calendar reminder: Alice Event",
        "Reply: Alice Mail",
    ]
    assert await env.get_notifications(_req("alice")) == {"notifications": []}
    alice_logs = await env.get_logs(_req("alice"), limit=20)
    assert sorted(n["task_name"] for n in alice_logs["notifications"]) == [
        "Calendar reminder: Alice Event",
        "Reply: Alice Mail",
    ]

    # Bob sees only Bob's reminders.
    bob_live = await env.get_notifications(_req("bob"))
    assert sorted(n["task_name"] for n in bob_live["notifications"]) == [
        "Calendar reminder: Bob Event",
        "Reply: Bob Mail",
    ]
    assert await env.get_notifications(_req("bob")) == {"notifications": []}
    bob_logs = await env.get_logs(_req("bob"), limit=20)
    assert sorted(n["task_name"] for n in bob_logs["notifications"]) == [
        "Calendar reminder: Bob Event",
        "Reply: Bob Mail",
    ]

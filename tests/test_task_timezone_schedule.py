"""Per-task IANA timezone: schedules keep their wall clock across DST.

Tasks with ``timezone`` NULL keep the legacy meaning (scheduled_time is a UTC
wall clock, cron evaluated in UTC) so existing rows never shift.
"""

import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from tests.helpers.import_state import clear_fake_database_modules

clear_fake_database_modules()

import core.database as cdb
import routes.task_routes as task_routes
from src.task_scheduler import (
    _resolve_task_timezone,
    compute_next_run,
    normalize_task_timezone,
)
from src.tools.system import do_manage_tasks

NY = "America/New_York"


def _local(dt_naive_utc, zone):
    return dt_naive_utc.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(zone))


# ---- compute_next_run -------------------------------------------------------

def test_daily_task_keeps_local_time_across_spring_forward():
    # 2026-03-08 is the US spring-forward day.
    before = compute_next_run("daily", "09:00", after=datetime(2026, 3, 7, 0, 0), tz_name=NY)
    after = compute_next_run("daily", "09:00", after=datetime(2026, 3, 8, 15, 0), tz_name=NY)
    assert before == datetime(2026, 3, 7, 14, 0)  # 09:00 EST
    assert after == datetime(2026, 3, 9, 13, 0)   # 09:00 EDT
    assert _local(after, NY).hour == 9


def test_weekly_monday_evening_fires_monday_local_not_sunday():
    # Monday 20:00 in New York is Tuesday 01:00 UTC.
    nxt = compute_next_run("weekly", "20:00", scheduled_day=0,
                           after=datetime(2026, 12, 20, 12, 0), tz_name=NY)
    assert nxt == datetime(2026, 12, 22, 1, 0)
    assert _local(nxt, NY).weekday() == 0 and _local(nxt, NY).hour == 20


def test_cron_is_evaluated_in_task_zone_and_legacy_stays_utc():
    after = datetime(2026, 7, 1, 0, 0)
    assert compute_next_run("cron", None, after=after, cron_expression="0 9 * * *",
                            tz_name=NY) == datetime(2026, 7, 1, 13, 0)
    assert compute_next_run("cron", None, after=after,
                            cron_expression="0 9 * * *") == datetime(2026, 7, 1, 9, 0)


def test_cron_in_zone_follows_dst_change():
    # First 09:00 after the autumn change (2026-11-01) is 14:00 UTC, not 13:00.
    nxt = compute_next_run("cron", None, after=datetime(2026, 11, 1, 12, 0),
                           cron_expression="0 9 * * *", tz_name=NY)
    assert nxt == datetime(2026, 11, 1, 14, 0)


# ---- zone resolution / validation -------------------------------------------

def test_task_zone_wins_and_null_zone_is_legacy():
    db = MagicMock()
    assert _resolve_task_timezone(db, SimpleNamespace(timezone="Asia/Tokyo", crew_member_id="c1")) == "Asia/Tokyo"
    assert _resolve_task_timezone(db, SimpleNamespace(timezone=None, crew_member_id=None)) is None
    db.query.assert_not_called()


def test_normalize_task_timezone():
    assert normalize_task_timezone(None) is None
    assert normalize_task_timezone("  ") is None
    assert normalize_task_timezone(" Europe/Berlin ") == "Europe/Berlin"
    with pytest.raises(ValueError):
        normalize_task_timezone("Mars/Olympus")


# ---- routes -----------------------------------------------------------------

@pytest.fixture
def routes_db(monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'tasks.db'}", connect_args={"check_same_thread": False})
    cdb.Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(task_routes, "SessionLocal", factory)
    yield factory
    engine.dispose()


def _endpoint(method, path):
    router = task_routes.setup_task_routes(MagicMock())
    for route in router.routes:
        if getattr(route, "path", None) == path and method in getattr(route, "methods", set()):
            return route.endpoint
    raise RuntimeError(f"{method} {path} not found")


def _req(user="alice"):
    return SimpleNamespace(state=SimpleNamespace(current_user=user), headers={})


@pytest.mark.asyncio
async def test_create_with_timezone_stores_wall_clock_in_that_zone(routes_db):
    create = _endpoint("POST", "/api/tasks")
    out = await create(_req(), task_routes.TaskCreate(
        name="Zoned", prompt="p", schedule="daily", scheduled_time="09:00", timezone="Asia/Tokyo"))
    assert out["timezone"] == "Asia/Tokyo"
    assert out["scheduled_time"] == "09:00"
    nxt = datetime.fromisoformat(out["next_run"].rstrip("Z"))
    assert (nxt.hour, nxt.minute) == (0, 0)  # 09:00 JST


@pytest.mark.asyncio
async def test_create_without_timezone_keeps_legacy_utc(routes_db):
    create = _endpoint("POST", "/api/tasks")
    out = await create(_req(), task_routes.TaskCreate(
        name="Legacy", prompt="p", schedule="daily", scheduled_time="09:00"))
    assert out["timezone"] is None
    assert datetime.fromisoformat(out["next_run"].rstrip("Z")).hour == 9


@pytest.mark.asyncio
async def test_create_rejects_unknown_timezone(routes_db):
    create = _endpoint("POST", "/api/tasks")
    with pytest.raises(HTTPException) as exc:
        await create(_req(), task_routes.TaskCreate(
            name="Bad", prompt="p", schedule="daily", scheduled_time="09:00", timezone="Nowhere/Here"))
    assert exc.value.status_code == 400


@pytest.mark.asyncio
async def test_update_omitting_timezone_keeps_it_and_empty_clears_it(routes_db):
    create = _endpoint("POST", "/api/tasks")
    update = _endpoint("PUT", "/api/tasks/{task_id}")
    out = await create(_req(), task_routes.TaskCreate(
        name="Zoned", prompt="p", schedule="daily", scheduled_time="09:00", timezone="Asia/Tokyo"))
    kept = await update(_req(), out["id"], task_routes.TaskUpdate(scheduled_time="10:00"))
    assert kept["timezone"] == "Asia/Tokyo"
    assert datetime.fromisoformat(kept["next_run"].rstrip("Z")).hour == 1  # 10:00 JST
    cleared = await update(_req(), out["id"], task_routes.TaskUpdate(timezone=""))
    assert cleared["timezone"] is None
    assert datetime.fromisoformat(cleared["next_run"].rstrip("Z")).hour == 10  # UTC wall clock


# ---- agent tool -------------------------------------------------------------

@pytest.mark.asyncio
async def test_agent_tool_schedule_edit_drops_zone_because_it_speaks_utc(monkeypatch, tmp_path):
    engine = create_engine("sqlite:///" + str(tmp_path / "agent.db"))
    cdb.Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(cdb, "SessionLocal", factory)
    monkeypatch.setattr("src.task_scheduler._utcnow", lambda: datetime(2026, 10, 4))
    with factory() as db:
        db.add(cdb.ScheduledTask(id="t1", owner="o", name="Zoned", prompt="p", schedule="daily",
                                 scheduled_time="09:00", timezone="Asia/Tokyo", status="active"))
        db.commit()
    res = await do_manage_tasks(json.dumps({"action": "edit", "task_id": "t1", "scheduled_time": "07:30"}), owner="o")
    assert res["exit_code"] == 0, res
    with factory() as db:
        task = db.get(cdb.ScheduledTask, "t1")
        assert task.timezone is None
        assert task.next_run == datetime(2026, 10, 4, 7, 30)
    engine.dispose()


# ---- migration --------------------------------------------------------------

def test_migration_adds_nullable_timezone_without_touching_rows(monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE scheduled_tasks (id VARCHAR PRIMARY KEY, scheduled_time VARCHAR)"))
        conn.execute(text("INSERT INTO scheduled_tasks VALUES ('old', '09:00')"))
    monkeypatch.setattr(cdb, "engine", engine)
    cdb._migrate_add_task_timezone_column()
    cdb._migrate_add_task_timezone_column()  # idempotent
    with engine.begin() as conn:
        row = conn.execute(text("SELECT scheduled_time, timezone FROM scheduled_tasks")).one()
    assert tuple(row) == ("09:00", None)
    engine.dispose()

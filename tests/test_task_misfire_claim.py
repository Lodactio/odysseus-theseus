"""Scheduled-task misfire handling and the database-level slot claim.

Misfire: a slot later than ``task_misfire_grace_seconds`` is recorded as a
``missed`` run instead of fired; ``task_misfire_coalesce`` decides whether a
backlog runs once ("latest") or slot by slot ("all").

Claim: a scheduled run records the slot it serves in
``TaskRun.scheduled_for``; a compare-and-set on ``next_run`` plus the unique
``(task_id, scheduled_for)`` index stop two scheduler processes sharing one
database from running the same slot twice.
"""

import asyncio
import threading
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from tests.helpers.import_state import clear_fake_database_modules

clear_fake_database_modules()

import core.database as cdb
import src.task_scheduler as ts
from src.task_states import TASK_RUN_STATUS_MISSED, TASK_RUN_STATUS_QUEUED

NOW = datetime(2026, 12, 19, 12, 0)
WEEK = 7 * 24 * 3600


def _daily_slots(hour=9):
    def _after(t):
        return ts.compute_next_run("daily", f"{hour:02d}:00", after=t)
    return _after


# ---- plan_misfire -----------------------------------------------------------

def test_grace_zero_always_runs_the_overdue_slot():
    slot = NOW - timedelta(days=30)
    plan = ts.plan_misfire(slot, NOW, grace_seconds=0, coalesce="latest", slot_after=_daily_slots())
    assert plan.run_slot == slot and plan.missed_count == 0


def test_latest_runs_one_catch_up_when_newest_slot_is_within_grace():
    # Daily 09:00, down for ten days, grace one day: today's 09:00 is 3 h old.
    slot = NOW.replace(hour=9) - timedelta(days=10)
    plan = ts.plan_misfire(slot, NOW, grace_seconds=24 * 3600, coalesce="latest",
                           slot_after=_daily_slots())
    assert plan.run_slot == slot
    assert plan.missed_count == 0


def test_all_marks_slots_beyond_grace_missed_and_runs_the_rest_in_order():
    slot = NOW.replace(hour=9) - timedelta(days=3)          # 16th 09:00
    plan = ts.plan_misfire(slot, NOW, grace_seconds=36 * 3600, coalesce="all",
                           slot_after=_daily_slots())
    # Deadline is the 18th 00:00: the 16th and 17th are missed, the 18th runs.
    assert plan.missed_count == 2
    assert plan.missed_first == datetime(2026, 12, 16, 9, 0)
    assert plan.missed_last == datetime(2026, 12, 17, 9, 0)
    assert plan.run_slot == datetime(2026, 12, 18, 9, 0)
    assert plan.next_run == plan.run_slot


def test_one_off_older_than_grace_is_missed_with_no_next_run():
    slot = NOW - timedelta(days=21)

    def _once_after(t):
        return ts.compute_next_run("once", None, scheduled_date=slot, after=t)

    plan = ts.plan_misfire(slot, NOW, grace_seconds=WEEK, coalesce="latest", slot_after=_once_after)
    assert plan.run_slot is None
    assert plan.missed_count == 1
    assert plan.next_run is None


def test_event_task_deferral_is_never_treated_as_a_missed_slot():
    slot = NOW - timedelta(days=30)
    plan = ts.plan_misfire(slot, NOW, grace_seconds=60, coalesce="latest",
                           slot_after=_daily_slots(), schedule_triggered=False)
    assert plan.run_slot == slot and plan.missed_count == 0


def test_coalesce_all_moves_next_run_on_from_the_served_slot(monkeypatch):
    monkeypatch.setattr("src.settings.load_settings", lambda: {"task_misfire_coalesce": "all"})
    served = NOW - timedelta(hours=5)
    assert ts._next_run_after_run(object(), served, NOW) == served
    monkeypatch.setattr("src.settings.load_settings", lambda: {"task_misfire_coalesce": "latest"})
    assert ts._next_run_after_run(object(), served, NOW) == NOW


def test_settings_are_clamped_and_unknown_policy_falls_back():
    assert ts.task_misfire_grace_seconds({"task_misfire_grace_seconds": -5}) == 0
    assert ts.task_misfire_grace_seconds({}) == WEEK
    assert ts.task_misfire_coalesce({"task_misfire_coalesce": "sometimes"}) == "latest"


# ---- scheduler against a real database ---------------------------------------

@pytest.fixture
def task_db(monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'tasks.db'}",
                           connect_args={"check_same_thread": False, "timeout": 5})
    cdb.Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False)
    monkeypatch.setattr(cdb, "engine", engine)
    monkeypatch.setattr(cdb, "SessionLocal", factory)
    monkeypatch.setattr("src.interactive_gate.has_foreground_activity", lambda: False)
    settings = {"task_misfire_grace_seconds": WEEK, "task_misfire_coalesce": "latest"}
    monkeypatch.setattr("src.settings.load_settings", lambda: settings)
    yield factory, settings
    engine.dispose()


def _scheduler():
    sch = ts.TaskScheduler.__new__(ts.TaskScheduler)
    sch._executing = set()
    sch._executing_lock = threading.RLock()
    sch._task_handles = {}
    return sch


def _poll(monkeypatch, *schedulers):
    """Run one _check_due_tasks per scheduler; return the dispatched run ids."""
    dispatched = []

    def _fake_create_task(coro):
        frame = getattr(coro, "cr_frame", None)
        if frame is not None:
            dispatched.append(frame.f_locals.get("run_id"))
        coro.close()

    monkeypatch.setattr("src.task_scheduler.asyncio.create_task", _fake_create_task)

    async def _drive():
        for sch in schedulers:
            await sch._check_due_tasks()

    asyncio.run(_drive())
    return dispatched


def _add_task(factory, **fields):
    base = dict(id="t1", owner="alice", name="Report", prompt="p", status="active",
                trigger_type="schedule", schedule="daily", scheduled_time="09:00")
    base.update(fields)
    with factory() as db:
        db.add(cdb.ScheduledTask(**base))
        db.commit()


def _runs(factory, task_id="t1"):
    with factory() as db:
        return [(r.status, r.scheduled_for, r.result)
                for r in db.query(cdb.TaskRun).filter(cdb.TaskRun.task_id == task_id).all()]


def test_old_one_off_task_is_recorded_missed_and_completed(monkeypatch, task_db):
    factory, _ = task_db
    slot = ts._utcnow().replace(microsecond=0) - timedelta(days=21)
    _add_task(factory, schedule="once", scheduled_time=None, scheduled_date=slot, next_run=slot)

    assert _poll(monkeypatch, _scheduler()) == []

    runs = _runs(factory)
    assert [(s, f) for s, f, _ in runs] == [(TASK_RUN_STATUS_MISSED, slot)]
    assert "Missed 1 scheduled run" in runs[0][2]
    with factory() as db:
        task = db.get(cdb.ScheduledTask, "t1")
        assert (task.status, task.next_run) == ("completed", None)


def test_grace_zero_keeps_firing_old_one_off_tasks(monkeypatch, task_db):
    factory, settings = task_db
    settings["task_misfire_grace_seconds"] = 0
    slot = ts._utcnow().replace(microsecond=0) - timedelta(days=21)
    _add_task(factory, schedule="once", scheduled_time=None, scheduled_date=slot, next_run=slot)

    dispatched = _poll(monkeypatch, _scheduler())

    assert len(dispatched) == 1
    assert _runs(factory)[0][:2] == (TASK_RUN_STATUS_QUEUED, slot)


def test_two_schedulers_on_one_database_run_a_slot_once(monkeypatch, task_db):
    factory, _ = task_db
    slot = ts._utcnow().replace(microsecond=0) - timedelta(minutes=1)
    _add_task(factory, next_run=slot)

    dispatched = _poll(monkeypatch, _scheduler(), _scheduler())

    assert len(dispatched) == 1
    assert [(s, f) for s, f, _ in _runs(factory)] == [(TASK_RUN_STATUS_QUEUED, slot)]


def test_slot_whose_run_already_finished_moves_on_instead_of_rerunning(monkeypatch, task_db):
    # A crash left the slot's run aborted while next_run still names it.
    factory, _ = task_db
    slot = ts._utcnow().replace(microsecond=0) - timedelta(minutes=1)
    _add_task(factory, next_run=slot)
    with factory() as db:
        db.add(cdb.TaskRun(id="r0", task_id="t1", status="aborted", scheduled_for=slot,
                           started_at=slot))
        db.commit()

    assert _poll(monkeypatch, _scheduler()) == []

    with factory() as db:
        assert db.get(cdb.ScheduledTask, "t1").next_run > ts._utcnow()


def test_startup_records_missed_monthly_slot_but_still_catches_up_weekly(monkeypatch, task_db):
    factory, _ = task_db
    now = NOW
    monkeypatch.setattr(ts, "_utcnow", lambda: now)
    _add_task(factory, id="monthly", schedule="monthly", scheduled_day=1, next_run=now - timedelta(days=20))
    _add_task(factory, id="weekly", schedule="weekly", scheduled_day=0, next_run=now - timedelta(days=20))
    monkeypatch.setattr("src.task_scheduler.asyncio.create_task", lambda coro: coro.close())

    async def _sweep_only():
        sch = _scheduler()
        sch._running = True
        sch._known_task_owners = lambda: []
        sch._task_defer_counts = {}
        sch._concurrency_cap = 1
        await sch.start()

    asyncio.run(_sweep_only())

    monthly_runs = _runs(factory, "monthly")
    assert [s for s, _, _ in monthly_runs] == [TASK_RUN_STATUS_MISSED]
    with factory() as db:
        monthly = db.get(cdb.ScheduledTask, "monthly")
        weekly = db.get(cdb.ScheduledTask, "weekly")
        assert monthly.next_run > now
        # Weekly: its newest slot is under a week old, so it fires once soon.
        assert now < weekly.next_run <= now + timedelta(seconds=90)
    assert _runs(factory, "weekly") == []


def test_startup_catches_up_monthly_and_weekly_just_after_month_boundary(monkeypatch, task_db):
    """Just after a month/year boundary, both tasks are within the 7-day grace window.

    Contract (src/task_scheduler.py):
    - plan_misfire: with grace_seconds=WEEK (7 days), coalesce="latest", and
      now=2027-01-02 03:35 UTC, deadline=2026-12-26 03:35 UTC. Both monthly
      (first_ok=2027-01-01 09:00 UTC) and weekly (first_ok=2026-12-28 09:00 UTC)
      have a slot in [deadline, now], so both return MisfirePlan(slot) with
      missed_count=0.
    - TaskScheduler.start() startup sweep: overdue active tasks with
      missed_count=0 and coalesce != "all" are pushed to next_run=now+60s with
      no TaskRun written.
    """
    factory, _ = task_db
    now = datetime(2027, 1, 2, 3, 35)
    monkeypatch.setattr(ts, "_utcnow", lambda: now)
    _add_task(factory, id="monthly", schedule="monthly", scheduled_day=1, next_run=now - timedelta(days=20))
    _add_task(factory, id="weekly", schedule="weekly", scheduled_day=0, next_run=now - timedelta(days=20))
    monkeypatch.setattr("src.task_scheduler.asyncio.create_task", lambda coro: coro.close())

    async def _sweep_only():
        sch = _scheduler()
        sch._running = True
        sch._known_task_owners = lambda: []
        sch._task_defer_counts = {}
        sch._concurrency_cap = 1
        await sch.start()

    asyncio.run(_sweep_only())

    expected_next_run = now + timedelta(seconds=60)
    assert _runs(factory, "monthly") == []
    assert _runs(factory, "weekly") == []
    with factory() as db:
        monthly = db.get(cdb.ScheduledTask, "monthly")
        weekly = db.get(cdb.ScheduledTask, "weekly")
        assert (monthly.status, monthly.next_run) == ("active", expected_next_run)
        assert (weekly.status, weekly.next_run) == ("active", expected_next_run)


# ---- schema ------------------------------------------------------------------

def test_unique_slot_index_rejects_a_second_run_but_allows_unslotted_runs(task_db):
    factory, _ = task_db
    slot = datetime(2026, 12, 19, 9, 0)
    _add_task(factory, next_run=slot)
    with factory() as db:
        db.add_all([
            cdb.TaskRun(id="a", task_id="t1", scheduled_for=slot),
            cdb.TaskRun(id="m1", task_id="t1", scheduled_for=None),
            cdb.TaskRun(id="m2", task_id="t1", scheduled_for=None),
        ])
        db.commit()
        db.add(cdb.TaskRun(id="b", task_id="t1", scheduled_for=slot))
        with pytest.raises(IntegrityError):
            db.commit()


def test_migration_adds_slot_column_and_unique_index_idempotently(monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE task_runs (id VARCHAR PRIMARY KEY, task_id VARCHAR, status VARCHAR)"))
        conn.execute(text("INSERT INTO task_runs VALUES ('old', 't1', 'success')"))
    monkeypatch.setattr(cdb, "engine", engine)
    cdb._migrate_add_task_run_slot_column()
    cdb._migrate_add_task_run_slot_column()
    with engine.begin() as conn:
        row = conn.execute(text("SELECT status, scheduled_for FROM task_runs")).one()
        indexes = {ix["name"]: ix for ix in inspect(conn).get_indexes("task_runs")}
    assert tuple(row) == ("success", None)
    assert indexes["uq_task_runs_task_slot"]["unique"]
    engine.dispose()


# ---- task_defer_minutes / scheduled_research_max_rounds -----------------------

@pytest.mark.parametrize("configured, expected", [(None, 15), (40, 40)])
def test_a_due_task_deferred_by_chat_activity_moves_by_the_setting(monkeypatch, task_db, configured, expected):
    factory, settings = task_db
    if configured is not None:
        settings["task_defer_minutes"] = configured
    monkeypatch.setattr("src.interactive_gate.has_foreground_activity", lambda: True)
    slot = ts._utcnow().replace(microsecond=0) - timedelta(minutes=1)
    _add_task(factory, next_run=slot)

    before = ts._utcnow()
    assert _poll(monkeypatch, _scheduler()) == []

    with factory() as db:
        moved = db.get(cdb.ScheduledTask, "t1").next_run
    assert before + timedelta(minutes=expected - 1) < moved <= ts._utcnow() + timedelta(minutes=expected)
    assert _runs(factory) == []


def test_defer_and_research_round_settings_are_clamped():
    assert ts.task_defer_minutes({}) == 15
    assert ts.task_defer_minutes({"task_defer_minutes": 0}) == 1
    assert ts.task_defer_minutes({"task_defer_minutes": "soon"}) == 15
    assert ts.scheduled_research_max_rounds({}) == 8
    assert ts.scheduled_research_max_rounds({"scheduled_research_max_rounds": 99}) == 20
    assert ts.scheduled_research_max_rounds({"scheduled_research_max_rounds": 3}) == 3

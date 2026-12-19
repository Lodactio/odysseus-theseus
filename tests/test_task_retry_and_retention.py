"""Scheduled task retries with backoff, kept deferral rows and run retention.

Retry: a scheduled LLM/research run that fails with a transient error
(timeout, connection, 5xx, 429) is tried again after an exponential delay,
up to ``task_retry_max_attempts`` times, and never past the task's next
scheduled slot. Each try records its ``attempt`` on the run.

Retention: ``task_run_retention_days`` prunes old finished runs but keeps
active runs and each task's latest run.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

import pytest

from src.task_retry import TaskRetryStrategy, is_retryable_error

NOW = datetime(2026, 12, 19, 12, 0)


class _Status(Exception):
    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.status_code = status


# ---- strategy -----------------------------------------------------------------

@pytest.mark.parametrize("error, expected", [
    (TimeoutError("read timed out"), True),
    (ConnectionError("refused"), True),
    (_Status(503), True),
    (_Status(500), True),
    (_Status(429), True),
    (_Status(401), False),
    (_Status(400), False),
    (_Status(402), False),
    (RuntimeError("No model/endpoint configured"), False),
])
def test_only_transient_errors_are_retryable(error, expected):
    assert is_retryable_error(error) is expected


def test_backoff_doubles_is_capped_and_stops_after_max_attempts():
    s = TaskRetryStrategy(max_attempts=4, base_seconds=60, max_seconds=150, jitter=0)
    err = TimeoutError()
    assert [s.retry_in(err, n) for n in (1, 2, 3, 4)] == [60, 120, 150, 150]
    assert s.retry_in(err, 5) is None
    assert s.retry_in(_Status(403), 1) is None


def test_zero_attempts_means_no_retry_and_jitter_stays_within_a_quarter():
    assert TaskRetryStrategy(max_attempts=0).retry_in(TimeoutError(), 1) is None
    low = TaskRetryStrategy(max_attempts=1, base_seconds=100, max_seconds=1000, rand=lambda: 0.0)
    high = TaskRetryStrategy(max_attempts=1, base_seconds=100, max_seconds=1000, rand=lambda: 0.999)
    assert low.retry_in(TimeoutError(), 1) == pytest.approx(75)
    assert 124 < high.retry_in(TimeoutError(), 1) <= 125


def test_settings_are_clamped():
    s = TaskRetryStrategy.from_settings({
        "task_retry_max_attempts": 99, "task_retry_base_seconds": -3, "task_retry_max_seconds": "x",
    })
    assert (s.max_attempts, s.base_seconds, s.max_seconds) == (10, 1, 3600)
    assert TaskRetryStrategy.from_settings({}).max_attempts == 0


# ---- scheduler against a real database ---------------------------------------

@pytest.fixture
def env(tmp_path, monkeypatch):
    import src.task_scheduler as ts
    from src.settings import DEFAULT_SETTINGS
    from tests.helpers.account_lifecycle import install_account_lifecycle

    lifecycle = install_account_lifecycle(tmp_path, monkeypatch)
    settings = {**DEFAULT_SETTINGS, "task_retry_max_attempts": 2,
                "task_retry_base_seconds": 60, "task_retry_max_seconds": 3600,
                "task_misfire_grace_seconds": 0}
    monkeypatch.setattr("src.settings.load_settings", lambda: settings)
    monkeypatch.setattr("src.task_retry.random.random", lambda: 0.5)  # no jitter
    clock = {"now": NOW}
    monkeypatch.setattr(ts, "_utcnow", lambda: clock["now"])
    return ts, lifecycle, settings, clock


def _add_task(factory, *, task_type="llm", action=None):
    from core.database import ScheduledTask
    from src.agent_runtime.authority import seal_task_authority

    with factory.begin() as db:
        db.add(ScheduledTask(
            id="t1", name="digest", owner="alice", task_type=task_type, action=action,
            status="active", prompt="summarise", trigger_type="schedule",
            schedule="daily", scheduled_time="09:00", next_run=NOW.replace(hour=9),
            notifications_enabled=True,
            request_authority_json=seal_task_authority("summarise", task_type, action, owner="alice")))


def _scheduler(ts, monkeypatch, failure, notes):
    sch = ts.TaskScheduler(session_manager=None)

    async def failing_llm(task, db, trigger_input=None):
        if failure is None:
            return "done"
        raise failure

    async def deliver(*a, **k):
        return None

    monkeypatch.setattr(sch, "_execute_llm_task", failing_llm)
    monkeypatch.setattr(sch, "_deliver_task_result", deliver)
    monkeypatch.setattr(sch, "_log_to_assistant", lambda *a, **k: None)
    monkeypatch.setattr(sch, "add_notification", lambda *a, **k: notes.append(a[1]))
    return sch


def _claim_and_run(ts, sch, factory):
    from core.database import ScheduledTask
    with factory() as db:
        task = db.get(ScheduledTask, "t1")
        slot = task.next_run
    run_id = sch._claim_slot(task, slot, "latest")
    assert run_id is not None
    asyncio.run(sch._execute_task_locked("t1", run_id, release_executing=False, gate_foreground=False))
    return run_id


def test_transient_failure_retries_with_backoff_then_gives_up(env, monkeypatch):
    from core.database import ScheduledTask, TaskRun
    ts, lifecycle, _settings, clock = env
    _add_task(lifecycle.factory)
    notes = []
    sch = _scheduler(ts, monkeypatch, TimeoutError("upstream timed out"), notes)

    first = _claim_and_run(ts, sch, lifecycle.factory)
    with lifecycle.factory() as db:
        run, task = db.get(TaskRun, first), db.get(ScheduledTask, "t1")
        assert (run.status, run.attempt) == ("error", 1)
        assert run.retry_at == NOW + timedelta(seconds=60) == task.next_run
        assert "retrying (attempt 2)" in run.result
    assert notes == []  # not reported as failed while a retry is ahead

    clock["now"] = NOW + timedelta(seconds=60)
    second = _claim_and_run(ts, sch, lifecycle.factory)
    with lifecycle.factory() as db:
        run, task = db.get(TaskRun, second), db.get(ScheduledTask, "t1")
        assert run.attempt == 2
        assert task.next_run == clock["now"] + timedelta(seconds=120)

    clock["now"] = clock["now"] + timedelta(seconds=120)
    third = _claim_and_run(ts, sch, lifecycle.factory)
    with lifecycle.factory() as db:
        run, task = db.get(TaskRun, third), db.get(ScheduledTask, "t1")
        assert (run.status, run.attempt, run.retry_at) == ("error", 3, None)
        assert task.next_run == datetime(2026, 12, 20, 9, 0)
    assert notes == ["error"]


def test_success_after_retry_starts_the_next_slot_at_attempt_one(env, monkeypatch):
    from core.database import ScheduledTask, TaskRun
    ts, lifecycle, _settings, clock = env
    _add_task(lifecycle.factory)
    failing = _scheduler(ts, monkeypatch, _Status(503), [])
    _claim_and_run(ts, failing, lifecycle.factory)
    clock["now"] = NOW + timedelta(seconds=60)
    ok = _scheduler(ts, monkeypatch, None, [])
    second = _claim_and_run(ts, ok, lifecycle.factory)
    with lifecycle.factory() as db:
        assert (db.get(TaskRun, second).status, db.get(TaskRun, second).attempt) == ("success", 2)
        task = db.get(ScheduledTask, "t1")
        assert task.next_run == datetime(2026, 12, 20, 9, 0)
        assert ts._attempt_for_slot(db, "t1", task.next_run) == 1


@pytest.mark.parametrize("failure", [_Status(401), RuntimeError("bad prompt")])
def test_permanent_errors_are_not_retried(env, monkeypatch, failure):
    from core.database import ScheduledTask, TaskRun
    ts, lifecycle, _settings, _clock = env
    _add_task(lifecycle.factory)
    run_id = _claim_and_run(ts, _scheduler(ts, monkeypatch, failure, []), lifecycle.factory)
    with lifecycle.factory() as db:
        assert db.get(TaskRun, run_id).retry_at is None
        assert db.get(ScheduledTask, "t1").next_run == datetime(2026, 12, 20, 9, 0)


def test_retry_off_by_default_and_never_past_the_next_slot(env, monkeypatch):
    from core.database import ScheduledTask, TaskRun
    ts, lifecycle, settings, _clock = env
    _add_task(lifecycle.factory)
    settings["task_retry_max_attempts"] = 0
    run_id = _claim_and_run(ts, _scheduler(ts, monkeypatch, TimeoutError(), []), lifecycle.factory)
    with lifecycle.factory() as db:
        assert db.get(TaskRun, run_id).retry_at is None

    settings["task_retry_max_attempts"] = 2
    settings["task_retry_base_seconds"] = 86400  # a day: past tomorrow's 09:00
    with lifecycle.factory.begin() as db:
        db.get(ScheduledTask, "t1").next_run = NOW.replace(hour=11)
    run_id = _claim_and_run(ts, _scheduler(ts, monkeypatch, TimeoutError(), []), lifecycle.factory)
    with lifecycle.factory() as db:
        assert db.get(TaskRun, run_id).retry_at is None
        assert db.get(ScheduledTask, "t1").next_run == datetime(2026, 12, 20, 9, 0)


def test_action_tasks_are_never_retried(env, monkeypatch):
    from core.database import TaskRun
    ts, lifecycle, _settings, _clock = env
    _add_task(lifecycle.factory, task_type="action", action="tidy_sessions")
    sch = _scheduler(ts, monkeypatch, None, [])

    async def failing_action(task, run_id=None):
        raise TimeoutError("smtp timed out")

    monkeypatch.setattr(sch, "_execute_action", failing_action)
    run_id = _claim_and_run(ts, sch, lifecycle.factory)
    with lifecycle.factory() as db:
        assert db.get(TaskRun, run_id).retry_at is None


def test_deferred_run_is_kept_as_skipped_and_keeps_its_attempt(env, monkeypatch):
    from core.database import ScheduledTask, TaskRun
    from src.builtin_actions import TaskDeferred
    ts, lifecycle, _settings, _clock = env
    _add_task(lifecycle.factory)
    run_id = _claim_and_run(
        ts, _scheduler(ts, monkeypatch, TaskDeferred("model busy", delay_seconds=600), []),
        lifecycle.factory)
    with lifecycle.factory() as db:
        run, task = db.get(TaskRun, run_id), db.get(ScheduledTask, "t1")
        assert run is not None and run.status == "skipped"
        assert "Deferred" in run.result and "model busy" in run.result
        assert task.next_run == run.retry_at == NOW + timedelta(seconds=600)
        assert ts._attempt_for_slot(db, "t1", task.next_run) == 1


# ---- retention ----------------------------------------------------------------

def test_prune_keeps_active_runs_latest_run_and_recent_runs(env):
    from core.database import ScheduledTask, TaskRun
    ts, lifecycle, _settings, _clock = env
    old = NOW - timedelta(days=200)
    with lifecycle.factory.begin() as db:
        for tid in ("a", "b"):
            db.add(ScheduledTask(id=tid, name=tid, owner="alice", status="active", prompt="p"))
        db.flush()
        db.add(TaskRun(id="a-old", task_id="a", status="success", started_at=old, finished_at=old))
        db.add(TaskRun(id="a-stuck", task_id="a", status="running", started_at=old + timedelta(hours=1)))
        db.add(TaskRun(id="a-recent", task_id="a", status="error", started_at=NOW - timedelta(days=5),
                       finished_at=NOW - timedelta(days=5)))
        db.add(TaskRun(id="a-latest", task_id="a", status="success", started_at=NOW, finished_at=NOW))
        # Task b ran only long ago: its latest run stays.
        db.add(TaskRun(id="b-older", task_id="b", status="missed", started_at=old, finished_at=old))
        db.add(TaskRun(id="b-latest", task_id="b", status="success", started_at=old + timedelta(days=1),
                       finished_at=old + timedelta(days=1)))

    with lifecycle.factory() as db:
        assert ts.prune_task_runs(db, NOW, 0) == 0
        assert ts.prune_task_runs(db, NOW, 90) == 2
    with lifecycle.factory() as db:
        assert {r.id for r in db.query(TaskRun).all()} == {"a-stuck", "a-recent", "a-latest", "b-latest"}


def test_retention_setting_is_clamped_and_defaults_to_ninety_days():
    import src.task_scheduler as ts
    assert ts.task_run_retention_days({}) == 90
    assert ts.task_run_retention_days({"task_run_retention_days": -1}) == 0
    assert ts.task_run_retention_days({"task_run_retention_days": "junk"}) == 90

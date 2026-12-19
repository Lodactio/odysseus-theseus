"""Overlapping task runs keep their own resolved model.

Housekeeping actions and forced runs skip the scheduler semaphore, so a short
action can start and finish while a long LLM run is still waiting on its model.
The LLM run must still record (and deliver with) the model it resolved.
"""
from __future__ import annotations

import asyncio


async def test_overlapping_action_run_does_not_clobber_llm_run_model(tmp_path, monkeypatch):
    from core.database import ScheduledTask, TaskRun
    from src.agent_runtime.authority import seal_task_authority
    from src.task_scheduler import TaskScheduler, _record_run_model
    from tests.helpers.account_lifecycle import install_account_lifecycle

    lifecycle = install_account_lifecycle(tmp_path, monkeypatch)
    with lifecycle.factory.begin() as db:
        db.add(ScheduledTask(
            id="llm-task", name="llm", owner="alice", task_type="llm", status="active",
            prompt="summarise", trigger_type="manual",
            request_authority_json=seal_task_authority("summarise", "llm", None, owner="alice")))
        db.add(ScheduledTask(
            id="action-task", name="tidy", owner="alice", task_type="action", action="tidy_sessions",
            status="active", prompt="", trigger_type="manual",
            request_authority_json=seal_task_authority("", "action", "tidy_sessions", owner="alice")))
        db.flush()
        db.add(TaskRun(id="llm-run", task_id="llm-task", status="queued"))
        db.add(TaskRun(id="action-run", task_id="action-task", status="queued"))

    scheduler = TaskScheduler(session_manager=None)
    model_resolved = asyncio.Event()
    action_done = asyncio.Event()

    async def slow_llm(task, db):
        _record_run_model("llm-model")
        model_resolved.set()
        await action_done.wait()
        return "llm output"

    async def quick_action(task, run_id=None):
        return "tidied", True

    delivered = {}

    async def capture_delivery(task, result, db, model=None):
        delivered[task.id] = model

    monkeypatch.setattr(scheduler, "_execute_llm_task", slow_llm)
    monkeypatch.setattr(scheduler, "_execute_action", quick_action)
    monkeypatch.setattr(scheduler, "_deliver_task_result", capture_delivery)
    monkeypatch.setattr(scheduler, "add_notification", lambda *a, **k: None)

    async def run_action_mid_llm():
        await model_resolved.wait()
        await scheduler._execute_task_locked("action-task", "action-run", gate_foreground=False)
        action_done.set()

    await asyncio.wait_for(asyncio.gather(
        scheduler._execute_task_locked("llm-task", "llm-run", gate_foreground=False),
        run_action_mid_llm(),
    ), timeout=10)

    with lifecycle.factory() as db:
        llm_run = db.get(TaskRun, "llm-run")
        action_run = db.get(TaskRun, "action-run")
        assert llm_run.status == "success"
        assert llm_run.model == "llm-model"
        assert action_run.status == "success"
        assert action_run.model is None
    assert delivered == {"llm-task": "llm-model", "action-task": None}

"""Browser-free tests for durable job reconnect, resume, approvals, and cancel."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from src.execution.caller import Caller
from src.execution.resume import (
    DEFAULT_FALLBACK_POLL_MS,
    MAX_FALLBACK_POLL_MS,
    build_resume_snapshot,
    cancel_job_idempotent,
)
from src.run_status import RunPhase, TERMINAL_PHASES


@dataclass
class _FakeJob:
    id: str
    task_id: str
    owner: str
    kind: str
    subject: str
    phase: RunPhase
    progress: dict[str, Any] = field(default_factory=dict)
    event_number: int = 0
    result: Any = None
    error: Any = None
    delivery_status: Optional[str] = None

    @property
    def finished(self) -> bool:
        return self.phase in TERMINAL_PHASES


class _FakeJobStore:
    def __init__(self, jobs: dict[str, _FakeJob], events: dict[str, list[tuple[int, dict[str, Any]]]]):
        self.jobs = jobs
        self.events = events

    def get(self, job_id: str, caller: Caller) -> Optional[_FakeJob]:
        job = self.jobs.get(job_id)
        if job is None or job.owner != caller.user:
            return None
        return job

    def events_after(self, job_id: str, number: int, caller: Caller) -> list[tuple[int, dict[str, Any]]]:
        job = self.get(job_id, caller)
        if job is None:
            return []
        return [(seq, data) for seq, data in self.events.get(job_id, []) if seq > number]

    def cancel(self, job_id: str, caller: Caller) -> bool:
        job = self.get(job_id, caller)
        if job is None or job.finished:
            return False
        job.phase = RunPhase.CANCELLED
        return True


def _caller(owner: str) -> Caller:
    return Caller(user=owner, kind="app")


def test_reconnect_resumes_ordered_deduped_events_and_surfaces_pending_approval():
    job = _FakeJob(
        id="job-1",
        task_id="task-1",
        owner="alice",
        kind="research",
        subject="sub-1",
        phase=RunPhase.RUNNING,
        progress={"pct": 40, "pending_approval": {"id": "apr-1", "tool": "shell"}},
        event_number=4,
    )
    # Deliberately out of order and duplicated.
    events = {
        "job-1": [
            (1, {"type": "started"}),
            (4, {"type": "step", "n": 4}),
            (2, {"type": "step", "n": 2}),
            (3, {"type": "step", "n": 3}),
            (3, {"type": "step", "n": 3}),
        ]
    }
    store = _FakeJobStore({"job-1": job}, events)

    snap = build_resume_snapshot(store, "job-1", _caller("alice"), last_event_id=1)
    assert snap is not None
    assert [e["id"] for e in snap["events"]] == [2, 3, 4]
    assert snap["last_event_id"] == 4
    assert snap["pending_approvals"] == [{"id": "apr-1", "tool": "shell"}]
    assert snap["poll_after_ms"] == MAX_FALLBACK_POLL_MS

    # Revoked / different user sees nothing.
    assert build_resume_snapshot(store, "job-1", _caller("bob"), last_event_id=0) is None


def test_idempotent_cancel_across_two_tabs_and_finished_job():
    job = _FakeJob(
        id="job-2",
        task_id="task-2",
        owner="alice",
        kind="research",
        subject="sub-2",
        phase=RunPhase.RUNNING,
        event_number=1,
    )
    store = _FakeJobStore({"job-2": job}, {"job-2": []})

    first = cancel_job_idempotent(store, "job-2", _caller("alice"))
    assert first == {
        "job_id": "job-2",
        "cancelled": True,
        "phase": RunPhase.CANCELLED.value,
        "already_finished": True,
    }

    # Second tab cancelling the same job gets a clean non-error response.
    second = cancel_job_idempotent(store, "job-2", _caller("alice"))
    assert second == {
        "job_id": "job-2",
        "cancelled": False,
        "phase": RunPhase.CANCELLED.value,
        "already_finished": True,
    }

    # Unauthorized user cannot cancel.
    assert cancel_job_idempotent(store, "job-2", _caller("eve")) is None


def test_finished_job_stops_fallback_polling():
    job = _FakeJob(
        id="job-3",
        task_id="task-3",
        owner="alice",
        kind="research",
        subject="sub-3",
        phase=RunPhase.SUCCEEDED,
        result={"summary": "done"},
        delivery_status="delivered",
    )
    store = _FakeJobStore({"job-3": job}, {"job-3": []})

    running_job = _FakeJob(
        id="job-4",
        task_id="task-4",
        owner="alice",
        kind="research",
        subject="sub-4",
        phase=RunPhase.RUNNING,
    )
    store.jobs["job-4"] = running_job

    done_snap = build_resume_snapshot(store, "job-3", _caller("alice"))
    run_snap = build_resume_snapshot(store, "job-4", _caller("alice"))
    assert done_snap is not None and done_snap["poll_after_ms"] is None
    assert done_snap["result"] == {"summary": "done"}
    assert run_snap is not None and run_snap["poll_after_ms"] == DEFAULT_FALLBACK_POLL_MS

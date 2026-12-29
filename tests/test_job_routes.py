"""Tests for HTTP/SSE durable job resume and cancel routes (routes/job_routes.py)."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Optional

from fastapi import FastAPI
from fastapi.testclient import TestClient

from routes.job_routes import setup_job_routes
from src.execution.caller import Caller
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


class _FakeStore:
    def __init__(self, jobs: dict[str, _FakeJob], events: dict[str, list[tuple[int, dict[str, Any]]]]):
        self.jobs = jobs
        self.events = events

    def get(self, job_id: str, caller: Caller) -> Optional[_FakeJob]:
        j = self.jobs.get(job_id)
        return j if j is not None and j.owner == caller.user else None

    def events_after(self, job_id: str, number: int, caller: Caller) -> list[tuple[int, dict[str, Any]]]:
        if self.get(job_id, caller) is None:
            return []
        return [(s, d) for s, d in self.events.get(job_id, []) if s > number]

    def cancel(self, job_id: str, caller: Caller) -> bool:
        j = self.get(job_id, caller)
        if j is None or j.finished:
            return False
        j.phase = RunPhase.CANCELLED
        return True


def _make_app(owner: str | None, store: _FakeStore) -> FastAPI:
    app = FastAPI()

    @app.middleware("http")
    async def _attach_user(request, call_next):
        if owner is not None:
            request.state.current_user = owner
        return await call_next(request)

    app.include_router(setup_job_routes(job_store=store))  # type: ignore[arg-type]
    return app


def test_job_resume_auth_and_revoked_access():
    job = _FakeJob(
        id="j1", task_id="t1", owner="alice", kind="research", subject="s1",
        phase=RunPhase.RUNNING, event_number=3,
        progress={"pending_approval": {"id": "ap1", "tool": "bash"}},
    )
    store = _FakeStore({"j1": job}, {"j1": [(1, {"a": 1}), (2, {"a": 2}), (3, {"a": 3}), (3, {"a": 3})]})

    assert TestClient(_make_app(None, store)).get("/api/jobs/j1/resume").status_code == 401
    assert TestClient(_make_app("bob", store)).get("/api/jobs/j1/resume").status_code == 404

    r = TestClient(_make_app("alice", store)).get("/api/jobs/j1/resume?last_event_id=1")
    assert r.status_code == 200
    body = r.json()
    assert [e["id"] for e in body["events"]] == [2, 3]
    assert body["pending_approvals"] == [{"id": "ap1", "tool": "bash"}]


def test_job_stream_emits_ordered_events_and_closes_when_finished():
    job = _FakeJob(
        id="j2", task_id="t2", owner="alice", kind="research", subject="s2",
        phase=RunPhase.SUCCEEDED, event_number=2, result={"ok": True},
    )
    store = _FakeStore({"j2": job}, {"j2": [(2, {"msg": "two"}), (1, {"msg": "one"})]})
    r = TestClient(_make_app("alice", store)).get("/api/jobs/j2/stream?last_event_id=0")
    assert r.status_code == 200
    assert "event: job_event" in r.text
    assert "event: snapshot" in r.text
    assert '"finished": true' in r.text
    ids = [
        json.loads(line[6:])["id"]
        for line in r.text.splitlines()
        if line.startswith("data: ") and '"data":' in line
    ]
    assert ids == [1, 2]


def test_job_cancel_is_idempotent_and_owner_scoped():
    job = _FakeJob(
        id="j3", task_id="t3", owner="alice", kind="research", subject="s3",
        phase=RunPhase.RUNNING, event_number=1,
    )
    store = _FakeStore({"j3": job}, {"j3": []})
    assert TestClient(_make_app("eve", store)).post("/api/jobs/j3/cancel").status_code == 404
    alice = TestClient(_make_app("alice", store))
    r1 = alice.post("/api/jobs/j3/cancel")
    r2 = alice.post("/api/jobs/j3/cancel")
    assert r1.status_code == 200 and r1.json()["cancelled"] is True
    assert r2.status_code == 200 and r2.json()["cancelled"] is False and r2.json()["already_finished"] is True


def test_job_resume_works_with_auth_disabled_and_rejects_when_enabled(monkeypatch):
    job = _FakeJob(
        id="j-local", task_id="t-local", owner="", kind="research", subject="s-local",
        phase=RunPhase.RUNNING, event_number=1,
    )
    store = _FakeStore({"j-local": job}, {"j-local": [(1, {"ok": True})]})

    monkeypatch.setenv("AUTH_ENABLED", "false")
    r_off = TestClient(_make_app(None, store)).get("/api/jobs/j-local/resume?last_event_id=0")
    assert r_off.status_code == 200
    assert r_off.json()["job_id"] == "j-local"
    assert [e["id"] for e in r_off.json()["events"]] == [1]

    monkeypatch.setenv("AUTH_ENABLED", "true")
    r_on = TestClient(_make_app(None, store)).get("/api/jobs/j-local/resume?last_event_id=0")
    assert r_on.status_code == 401


def test_job_status_fails_closed_when_account_lifecycle_is_busy(monkeypatch):
    from contextlib import contextmanager
    import routes.job_routes as job_routes
    from core.account_operations import AccountBusy

    class _StatusStore(_FakeStore):
        def __init__(self):
            super().__init__({}, {})
            self.called = False

        def active_count(self, caller: Caller, owner_created: Optional[float]) -> int:
            self.called = True
            return 3

    store = _StatusStore()
    app = FastAPI()

    @app.middleware("http")
    async def _attach_user(request, call_next):
        request.state.current_user = "alice"
        request.state.owner_created = 123.0
        return await call_next(request)

    app.include_router(setup_job_routes(job_store=store))  # type: ignore[arg-type]

    @contextmanager
    def _busy(owner, generation):
        assert owner == "alice"
        assert generation == 123.0
        raise AccountBusy("Account is no longer active")
        yield  # pragma: no cover

    monkeypatch.setattr(job_routes, "account_lifecycle", _busy)
    resp = TestClient(app).get("/api/jobs/status")
    assert resp.status_code == 404
    assert resp.json() == {"detail": "Job status unavailable"}
    assert "active_jobs" not in resp.text
    assert "pending_approvals" not in resp.text
    assert store.called is False


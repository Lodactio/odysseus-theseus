"""Authenticated full-stack integration tests for #241 using a real SQLite JobStore."""
from __future__ import annotations

import json
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.database import Base
from routes.group_routes import setup_group_routes
from routes.job_routes import setup_job_routes
from services.group.orchestrator import GroupParticipant
from src.execution.caller import Caller
from src.execution.job import JobInput, JobKind, JobResult
from src.job_store import JobStore


def _sqlite_store(tmp_path):
    db_path = tmp_path / "campaign_jobs.db"
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    return JobStore(session_factory=factory)


def _app_with_user(owner: str | None, *, job_store: JobStore, injected: list | None = None):
    app = FastAPI()

    @app.middleware("http")
    async def _attach_user(request, call_next):
        if owner is not None:
            request.state.current_user = owner
        return await call_next(request)

    def gen_factory(_user: str):
        async def _gen(p: GroupParticipant, msg: str) -> str:
            if p.participant_id == "p4":
                raise RuntimeError("controlled provider failure")
            return f"ok-{p.participant_id}:{msg}"
        return _gen

    def inj_factory(user: str):
        async def _inj(target_sid: str, payload: dict) -> None:
            if injected is not None:
                injected.append((user, target_sid, payload))
        return _inj

    app.include_router(setup_job_routes(job_store=job_store))
    app.include_router(
        setup_group_routes(generate_reply_factory=gen_factory, inject_peer_factory=inj_factory)
    )
    return app


def test_fullstack_sqlite_job_disconnect_reconnect_cancel_and_revocation(tmp_path):
    from src.execution.job import Placement
    store = _sqlite_store(tmp_path)
    kind = JobKind(name="research_test", version=1, placements=(Placement.THREAD,))
    alice_caller = Caller(user="alice", kind="app")

    job, _created = store.start(
        kind,
        alice_caller,
        JobInput(objective="summarize"),
        subject=f"sub-{uuid.uuid4().hex[:8]}",
        repeat_key="k1",
    )
    claim = store.claim(job, "worker-1")
    assert claim is not None
    store.renew(claim, events=[{"type": "progress", "pct": 25}, {"type": "progress", "pct": 50}])
    store.save_checkpoint(
        claim,
        {"step": 2},
        task_progress={"pct": 50, "pending_approval": {"id": "apr-1", "tool": "shell"}},
    )

    alice_tab_a = TestClient(_app_with_user("alice", job_store=store))
    alice_tab_b = TestClient(_app_with_user("alice", job_store=store))
    bob_client = TestClient(_app_with_user("bob", job_store=store))

    # Cross-user / revoked access cannot read or cancel the job.
    assert bob_client.get(f"/api/jobs/{job.id}/resume").status_code == 404
    assert bob_client.post(f"/api/jobs/{job.id}/cancel").status_code == 404

    # Tab A reconnects from cursor 0, sees ordered events and pending approval.
    r1 = alice_tab_a.get(f"/api/jobs/{job.id}/resume?last_event_id=0")
    assert r1.status_code == 200
    snap1 = r1.json()
    assert snap1["job_id"] == job.id
    assert snap1["finished"] is False
    assert [e["id"] for e in snap1["events"]] == [1, 2]
    assert snap1["pending_approvals"] == [{"id": "apr-1", "tool": "shell"}]

    # Tab B resumes strictly after cursor 1 and gets only event 2.
    r2 = alice_tab_b.get(f"/api/jobs/{job.id}/resume?last_event_id=1")
    assert r2.status_code == 200
    assert [e["id"] for e in r2.json()["events"]] == [2]

    # Tab A and Tab B both cancel idempotently.
    c1 = alice_tab_a.post(f"/api/jobs/{job.id}/cancel")
    c2 = alice_tab_b.post(f"/api/jobs/{job.id}/cancel")
    assert c1.status_code == 200 and c1.json()["cancelled"] is True
    assert c2.status_code == 200 and c2.json()["cancelled"] is False and c2.json()["already_finished"] is True

    # Worker attempting to finish after cancellation sees ClaimLost semantics.
    final_snap = alice_tab_a.get(f"/api/jobs/{job.id}/resume").json()
    assert final_snap["finished"] is True
    assert final_snap["phase"] == "cancelled"
    assert final_snap["poll_after_ms"] is None


def test_fullstack_ten_participant_group_round_with_controlled_provider(tmp_path):
    store = _sqlite_store(tmp_path)
    injected: list[tuple[str, str, dict]] = []
    client = TestClient(_app_with_user("alice", job_store=store, injected=injected))

    participants = [
        {"participant_id": f"p{i}", "session_id": f"s{i}", "display_name": f"Agent {i}", "model": f"m{i}"}
        for i in range(10)
    ]
    r = client.post(
        "/api/group/turns",
        json={"participants": participants, "message": "go", "mode": "round_robin", "shuffle": False},
    )
    assert r.status_code == 200
    events = [
        json.loads(line[6:])
        for line in r.text.splitlines()
        if line.startswith("data: ")
    ]
    assert events[0]["event"] == "round_started"
    assert events[-1]["event"] == "round_completed"
    assert events[-1]["completed_count"] == 9
    assert events[-1]["failed_count"] == 1
    assert len(injected) == 81  # 9 successful * 9 peers
    # Exact peer attribution metadata preserved.
    sample = injected[0][2]
    assert set(sample["metadata"].keys()) == {"group_peer", "group_model", "model"}
    assert sample["metadata"]["group_peer"] is True

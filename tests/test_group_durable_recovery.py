"""Durable group turn recovery, fencing, and cross-process tests (Part of #284, #261).

Uses real SQLite databases, isolated subprocesses, and synchronization
primitives (no ``sleep`` calls).
"""
from __future__ import annotations

import asyncio
from datetime import timedelta
import json
import os
from pathlib import Path
import subprocess
import sys

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest

from core.database import ExecutionAttempt, ExecutionEvent, ExecutionJob, utcnow_naive
from routes.group_routes import setup_group_routes
from services.group.orchestrator import GroupParticipant
from src.execution.caller import Caller, CallerKind
from src.execution.job import ExternalEffects, JobInput, JobKind, Placement, RestartPolicy
from src.group_jobs import (
    GROUP_TURN_KIND,
    append_group_event,
    finish_group_job,
    group_caller,
    recover_interrupted_group_turns,
    start_and_claim_group_job,
)
from src.job_store import ClaimLost, JobStore
from src.run_status import RunPhase

_REPO_ROOT = Path(__file__).resolve().parent.parent
_PARTICIPANTS = [
    {"participant_id": "p0", "session_id": "s0", "display_name": "Alpha", "model": "m0"},
    {"participant_id": "p1", "session_id": "s1", "display_name": "Beta", "model": "m1"},
]


def _make_app(
    *,
    job_store: JobStore,
    gen_factory=None,
    inj_factory=None,
):
    app = FastAPI()

    @app.middleware("http")
    async def _attach_user(request, call_next):
        user = request.headers.get("x-test-user")
        if user is not None:
            request.state.current_user = user
        return await call_next(request)

    if gen_factory is None:
        def gen_factory(_owner: str):
            async def _gen(participant: GroupParticipant, message: str) -> str:
                return f"{participant.display_name}: {message}"
            return _gen

    if inj_factory is None:
        def inj_factory(_owner: str):
            async def _inj(_sid: str, _payload: dict) -> None:
                return None
            return _inj

    app.include_router(
        setup_group_routes(
            generate_reply_factory=gen_factory,
            inject_peer_factory=inj_factory,
            job_store=job_store,
        )
    )
    return app


def _parse_sse_frames(text: str) -> list[tuple[int, dict]]:
    frames: list[tuple[int, dict]] = []
    cur_id = 0
    for line in text.splitlines():
        if line.startswith("id: "):
            cur_id = int(line[4:].strip())
        elif line.startswith("data: "):
            frames.append((cur_id, json.loads(line[6:])))
            cur_id = 0
    return frames


def _run_subprocess(code: str, db_path: Path, env_extra: dict[str, str] | None = None) -> dict:
    env = {
        **os.environ,
        "PYTHONPATH": str(_REPO_ROOT),
        "ODYSSEUS_DB_PATH": str(db_path),
    }
    if env_extra:
        env.update(env_extra)
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(_REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, (
        f"Subprocess failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


# --- JobStore Slice 3 helper contracts --------------------------------------


def test_job_store_renew_cancel_reason_and_mark_interrupted(job_database):
    store = JobStore()
    kind = JobKind(
        "slice3_unit",
        1,
        frozenset({Placement.LOOP}),
        restart=RestartPolicy.REPORT_ONLY,
        effects=ExternalEffects.ONCE_ONLY,
    )
    ada = Caller("ada", CallerKind.APP)
    job, created = store.start(kind, ada, JobInput("check helpers"))
    assert created is True
    claim = store.claim(job, "runner-1")
    assert claim is not None

    assert store.renew(claim) == 0
    assert store.renew(claim, events=[{"n": 1}]) == 1
    assert store.renew(claim, events=[{"n": 2}, {"n": 3}]) == 3

    # require_expired_claim=True must refuse to interrupt an active claim.
    assert (
        store.mark_interrupted(
            job.id,
            reason="should not fire",
            event={"event": "round_interrupted"},
            require_expired_claim=True,
        )
        is False
    )
    assert store.get(job.id, ada).phase is RunPhase.RUNNING

    # Force-interrupting (startup recovery) marks job & attempt interrupted
    # and persists the event atomically.
    assert (
        store.mark_interrupted(
            job.id,
            reason="restarted",
            event={"event": "round_interrupted", "turn_id": job.subject},
            require_expired_claim=False,
        )
        is True
    )
    after = store.get(job.id, ada)
    assert after.phase is RunPhase.INTERRUPTED
    assert after.error.code.value == "outcome_unknown"
    assert after.error.message == "restarted"
    assert store.events_after(job.id, 3, ada) == [
        (4, {"event": "round_interrupted", "turn_id": job.subject})
    ]
    with job_database() as db:
        attempt = db.query(ExecutionAttempt).filter_by(job_id=job.id, number=claim.number).one()
        assert attempt.phase == RunPhase.INTERRUPTED.value
        assert attempt.ended_at is not None

    # Default and custom cancel reasons.
    j2, _ = store.start(kind, ada, JobInput("default cancel"))
    assert store.cancel(j2.id, ada) is True
    assert store.get(j2.id, ada).error.message == "Research cancelled."

    j3, _ = store.start(kind, ada, JobInput("custom cancel"))
    assert store.cancel(j3.id, ada, reason="Group turn cancelled.") is True
    assert store.get(j3.id, ada).error.message == "Group turn cancelled."


# --- Test 1: completed turn survives simulated restart ----------------------


def test_completed_group_turn_survives_router_restart(job_database):
    store = JobStore()
    app1 = _make_app(job_store=store)
    client1 = TestClient(app1)

    resp = client1.post(
        "/api/group/turns",
        headers={"x-test-user": "alice"},
        json={
            "turn_id": "grp-persist-1",
            "participants": _PARTICIPANTS,
            "message": "hello durable world",
        },
    )
    assert resp.status_code == 200
    original_frames = _parse_sse_frames(resp.text)
    assert [ev["event"] for _, ev in original_frames] == [
        "round_started",
        "participant_started",
        "participant_completed",
        "participant_started",
        "participant_completed",
        "round_completed",
    ]

    # Simulate process restart: fresh router with empty in-memory `turns`.
    app2 = _make_app(job_store=store)
    client2 = TestClient(app2)

    snap_full = client2.get(
        "/api/group/turns/grp-persist-1/resume",
        headers={"x-test-user": "alice"},
    )
    assert snap_full.status_code == 200
    body = snap_full.json()
    assert body["turn_id"] == "grp-persist-1"
    assert body["job_id"]
    assert body["status"] == "completed"
    assert body["phase"] == "succeeded"
    assert body["finished"] is True
    assert body["interrupted"] is False
    assert body["error"] is None
    assert [(item["id"], item["data"]) for item in body["events"]] == original_frames

    # Partial cursor replay.
    cutoff = original_frames[2][0]
    snap_tail = client2.get(
        f"/api/group/turns/grp-persist-1/resume?last_event_id={cutoff}",
        headers={"x-test-user": "alice"},
    )
    assert snap_tail.status_code == 200
    assert [(item["id"], item["data"]) for item in snap_tail.json()["events"]] == original_frames[3:]

    # SSE stream replay on fresh router.
    stream_resp = client2.get(
        "/api/group/turns/grp-persist-1/stream",
        headers={"x-test-user": "alice"},
    )
    assert stream_resp.status_code == 200
    assert _parse_sse_frames(stream_resp.text) == original_frames

    # Cross-user access denied (reads as 404).
    assert (
        client2.get("/api/group/turns/grp-persist-1/resume", headers={"x-test-user": "bob"}).status_code
        == 404
    )
    assert (
        client2.get("/api/group/turns/grp-persist-1/stream", headers={"x-test-user": "bob"}).status_code
        == 404
    )


# --- Test 2: real subprocess crash / restart recovery -----------------------


def test_subprocess_crash_recovery_reports_interrupted_without_retry(tmp_path):
    db_path = tmp_path / "group_crash.db"

    # Subprocess A starts/claims a group turn, emits two events, and exits
    # abruptly without calling finish (simulating server crash).
    producer = _run_subprocess(
        """
import json, os
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from core.database import Base
from src.group_jobs import append_group_event, start_and_claim_group_job
from src.job_store import JobStore

engine = create_engine(f"sqlite:///{os.environ['ODYSSEUS_DB_PATH']}", future=True)
Base.metadata.create_all(engine)
factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
store = JobStore(session_factory=factory)
job, claim = start_and_claim_group_job(
    store,
    owner="alice",
    turn_id="grp-crash-1",
    message="do something once",
    mode="round_robin",
    shuffle=False,
    participants=[{"participant_id": "p0", "session_id": "s0", "display_name": "Alpha", "model": "m0"}],
)
s1 = append_group_event(store, claim, {"event": "round_started", "turn_id": "grp-crash-1", "mode": "round_robin", "order": ["p0"]})
s2 = append_group_event(store, claim, {"event": "participant_started", "turn_id": "grp-crash-1", "participant_id": "p0", "session_id": "s0", "order_index": 0})
print(json.dumps({"job_id": job.id, "seqs": [s1, s2]}))
""",
        db_path,
    )
    assert producer["seqs"] == [1, 2]

    # Subprocess B simulates server startup: recovers open group turns honestly
    # and serves reconnect /resume and /stream + permits reusing turn_id.
    recovered = _run_subprocess(
        """
import json, os
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from core.database import ExecutionJob
from routes.group_routes import setup_group_routes
from services.group.orchestrator import GroupParticipant
from src.group_jobs import GROUP_TURN_KIND, recover_interrupted_group_turns
from src.job_store import JobStore

engine = create_engine(f"sqlite:///{os.environ['ODYSSEUS_DB_PATH']}", future=True)
factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
store = JobStore(session_factory=factory)

count = recover_interrupted_group_turns(store, include_active_claims=True)

app = FastAPI()
@app.middleware("http")
async def _user(request, call_next):
    request.state.current_user = request.headers.get("x-test-user", "")
    return await call_next(request)

def _gen(_owner):
    async def _g(p: GroupParticipant, msg: str) -> str:
        return f"{p.display_name}: retry-manual {msg}"
    return _g

def _inj(_owner):
    async def _i(_sid: str, _payload: dict) -> None:
        return None
    return _i

app.include_router(setup_group_routes(generate_reply_factory=_gen, inject_peer_factory=_inj, job_store=store))
client = TestClient(app)

snap = client.get("/api/group/turns/grp-crash-1/resume", headers={"x-test-user": "alice"})
stream = client.get("/api/group/turns/grp-crash-1/stream", headers={"x-test-user": "alice"})

with factory() as db:
    jobs_before = db.query(ExecutionJob).filter_by(kind=GROUP_TURN_KIND.name, subject="grp-crash-1").count()

reuse = client.post(
    "/api/group/turns",
    headers={"x-test-user": "alice"},
    json={
        "turn_id": "grp-crash-1",
        "participants": [{"participant_id": "p0", "session_id": "s0", "display_name": "Alpha", "model": "m0"}],
        "message": "explicit new turn",
    },
)
with factory() as db:
    jobs_after = db.query(ExecutionJob).filter_by(kind=GROUP_TURN_KIND.name, subject="grp-crash-1").count()

print(json.dumps({
    "recovered": count,
    "snap_status": snap.status_code,
    "snap": snap.json(),
    "stream_status": stream.status_code,
    "stream_text": stream.text,
    "jobs_before": jobs_before,
    "reuse_status": reuse.status_code,
    "jobs_after": jobs_after,
}))
""",
        db_path,
    )

    assert recovered["recovered"] == 1
    assert recovered["jobs_before"] == 1
    snap = recovered["snap"]
    assert recovered["snap_status"] == 200
    assert snap["job_id"] == producer["job_id"]
    assert snap["finished"] is True
    assert snap["status"] == "interrupted"
    assert snap["phase"] == "interrupted"
    assert snap["interrupted"] is True
    assert snap["error"]["code"] == "outcome_unknown"
    event_names = [item["data"]["event"] for item in snap["events"]]
    assert event_names == ["round_started", "participant_started", "round_interrupted"]

    assert recovered["stream_status"] == 200
    stream_events = [ev["event"] for _, ev in _parse_sse_frames(recovered["stream_text"])]
    assert stream_events == ["round_started", "participant_started", "round_interrupted"]

    # Explicit reuse of the same turn_id succeeds with a brand-new job row.
    assert recovered["reuse_status"] == 200
    assert recovered["jobs_after"] == 2


# --- Test 3: expired worker claim lazy interruption + ClaimLost fencing -----


def test_expired_claim_lazy_interruption_and_fencing(job_database):
    store = JobStore()
    job, claim = start_and_claim_group_job(
        store,
        owner="alice",
        turn_id="grp-expired-1",
        message="expire me",
        mode="round_robin",
        shuffle=False,
        participants=_PARTICIPANTS,
    )
    assert append_group_event(store, claim, {"event": "round_started", "turn_id": "grp-expired-1"}) == 1

    # Simulate dead worker whose claim TTL elapsed.
    with job_database() as db:
        db.query(ExecutionJob).filter_by(id=job.id).update(
            {"claim_expires_at": utcnow_naive() - timedelta(seconds=5)}
        )
        db.commit()

    fresh_client = TestClient(_make_app(job_store=store))
    snap = fresh_client.get("/api/group/turns/grp-expired-1/resume", headers={"x-test-user": "alice"})
    assert snap.status_code == 200
    body = snap.json()
    assert body["finished"] is True
    assert body["phase"] == "interrupted"
    assert body["interrupted"] is True
    assert body["error"]["code"] == "outcome_unknown"
    assert [item["data"]["event"] for item in body["events"]] == [
        "round_started",
        "round_interrupted",
    ]

    # Stale runner is fenced from writing events or finishing.
    with pytest.raises(ClaimLost):
        append_group_event(store, claim, {"event": "participant_completed", "turn_id": "grp-expired-1"})
    assert finish_group_job(store, claim, RunPhase.SUCCEEDED) is False
    assert store.get(job.id, group_caller("alice")).phase is RunPhase.INTERRUPTED


# --- Test 4: cross-process cancel fences running router ---------------------


def test_cross_router_cancel_fences_runner_and_blocks_cross_user(job_database):
    async def _run():
        store = JobStore()
        started = asyncio.Event()
        release = asyncio.Event()

        def _gen_factory(_owner: str):
            async def _gen(participant: GroupParticipant, message: str) -> str:
                if participant.participant_id == "p0":
                    started.set()
                    await release.wait()
                return f"{participant.display_name}: {message}"
            return _gen

        app1 = _make_app(job_store=store, gen_factory=_gen_factory)
        app2 = _make_app(job_store=store)

        async with (
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app1), base_url="http://t1") as c1,
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app2), base_url="http://t2") as c2,
        ):
            # httpx.ASGITransport buffers the full SSE body before returning, so
            # run the POST in a concurrent task synchronized via asyncio.Event.
            turn_task = asyncio.create_task(
                c1.post(
                    "/api/group/turns",
                    headers={"x-test-user": "alice"},
                    json={
                        "turn_id": "grp-xcancel-1",
                        "participants": _PARTICIPANTS,
                        "message": "wait here",
                    },
                )
            )
            await asyncio.wait_for(started.wait(), timeout=5)

            # Bob cannot cancel Alice's turn through Router 2.
            bob_cancel = await c2.post(
                "/api/group/turns/grp-xcancel-1/cancel",
                headers={"x-test-user": "bob"},
            )
            assert bob_cancel.status_code == 404
            job = store.latest(GROUP_TURN_KIND.name, "grp-xcancel-1", group_caller("alice"))
            assert job is not None
            assert job.phase is RunPhase.RUNNING

            # Alice cancels via Router 2 (not the router holding the task).
            alice_cancel = await c2.post(
                "/api/group/turns/grp-xcancel-1/cancel",
                headers={"x-test-user": "alice"},
            )
            assert alice_cancel.status_code == 200
            assert alice_cancel.json() == {"turn_id": "grp-xcancel-1", "cancelled": True}

            # Release Router 1's blocked reply; it must see ClaimLost, stop,
            # emit round_cancelled locally, and never overwrite DB state.
            release.set()
            resp = await asyncio.wait_for(turn_task, timeout=5)
            assert resp.status_code == 200
            all_events = [ev["event"] for _, ev in _parse_sse_frames(resp.text)]
            assert all_events == ["round_started", "participant_started", "round_cancelled"]
            final_job = store.get(job.id, group_caller("alice"))
            assert final_job is not None
            assert final_job.phase is RunPhase.CANCELLED
            persisted_events = [ev["event"] for _, ev in store.events_after(job.id, 0, group_caller("alice"))]
            assert "participant_completed" not in persisted_events
            assert "round_completed" not in persisted_events

    asyncio.run(_run())


# --- Test 5: duplicate active turn_id across routers returns 409 ------------


def test_duplicate_active_turn_id_across_routers_returns_409(job_database):
    async def _run():
        store = JobStore()
        started = asyncio.Event()
        release = asyncio.Event()

        def _gen_factory(_owner: str):
            async def _gen(participant: GroupParticipant, message: str) -> str:
                if message == "hold":
                    started.set()
                    await release.wait()
                return f"{participant.display_name}: ok"
            return _gen

        app1 = _make_app(job_store=store, gen_factory=_gen_factory)
        app2 = _make_app(job_store=store, gen_factory=_gen_factory)

        async with (
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app1), base_url="http://t1") as c1,
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app2), base_url="http://t2") as c2,
        ):
            turn_task = asyncio.create_task(
                c1.post(
                    "/api/group/turns",
                    headers={"x-test-user": "alice"},
                    json={
                        "turn_id": "grp-dup-1",
                        "participants": _PARTICIPANTS[:1],
                        "message": "hold",
                    },
                )
            )
            await asyncio.wait_for(started.wait(), timeout=5)

            dup = await c2.post(
                "/api/group/turns",
                headers={"x-test-user": "alice"},
                json={
                    "turn_id": "grp-dup-1",
                    "participants": _PARTICIPANTS[:1],
                    "message": "collide",
                },
            )
            assert dup.status_code == 409

            # Another owner may use the same turn_id independently.
            other = await c2.post(
                "/api/group/turns",
                headers={"x-test-user": "bob"},
                json={
                    "turn_id": "grp-dup-1",
                    "participants": _PARTICIPANTS[:1],
                    "message": "bob-ok",
                },
            )
            assert other.status_code == 200

            release.set()
            resp = await asyncio.wait_for(turn_task, timeout=5)
            assert resp.status_code == 200

            with job_database() as db:
                alice_events = (
                    db.query(ExecutionEvent)
                    .join(ExecutionJob)
                    .filter(ExecutionJob.owner == "alice", ExecutionJob.subject == "grp-dup-1")
                    .count()
                )
                assert alice_events >= 1

    asyncio.run(_run())

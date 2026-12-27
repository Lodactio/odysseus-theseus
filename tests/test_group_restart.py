"""Group jobs survive process loss as history, never as instructions to run again."""
from datetime import timedelta
import os
import subprocess
import sys
import threading
import time

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from core.database import ExecutionJob, utcnow_naive
from routes.group_routes import setup_group_routes
from routes.job_routes import setup_job_routes
from src.execution.caller import Caller, CallerKind
from src.group_jobs import recover_turns, start_turn
from src.job_store import ClaimLost, JobStore
from src.run_status import RunPhase

BASE = "/api/group/turns"
ALICE = Caller("alice", CallerKind.APP)


def test_other_process_recovers_only_expired_claim_and_fences_late_writer(job_database, tmp_path):
    store = JobStore()
    lost = start_turn(store, "alice", None, "lost", "a")
    live = start_turn(store, "alice", None, "live", "b")
    store.renew(lost, events=[{"event": "participant_started"}])
    with job_database() as db:
        db.get(ExecutionJob, lost.job_id).claim_expires_at = utcnow_naive() - timedelta(seconds=1)
        db.commit()
    subprocess.run(
        [sys.executable, "-c", """
from src.group_jobs import recover_turns, start_turn
from src.job_store import JobStore
store = JobStore()
recover_turns(store)
assert start_turn(store, "alice", None, "lost", "a") is None
"""], env={**os.environ, "DATABASE_URL": f"sqlite:///{tmp_path / 'jobs.db'}"},
        check=True, timeout=30,
    )
    recover_turns(store)
    assert store.get(live.job_id, ALICE).phase == RunPhase.RUNNING
    assert store.get(lost.job_id, ALICE).phase == RunPhase.INTERRUPTED
    assert [(n, e["event"]) for n, e in store.events_after(lost.job_id, 0, ALICE)] == [
        (1, "participant_started"), (2, "round_interrupted")
    ]
    with pytest.raises(ClaimLost):
        store.renew(lost, events=[{"event": "late"}])
    with pytest.raises(ClaimLost):
        store.finish(lost, RunPhase.SUCCEEDED, final_event={"event": "round_completed"})


def test_remote_stop_and_stale_approval_never_restore_authority(job_database, monkeypatch):
    from core import auth

    class Manager:
        generation = 1.0

        def get_user_created_stamp(self, owner):
            return self.generation

    manager = Manager()
    monkeypatch.setattr(auth, "get_auth_manager", lambda: manager)
    store = JobStore()
    claim = start_turn(store, "alice", 1.0, "detached", "once")
    store.renew(claim, events=[{"event": "approval_required", "approval_id": "expired"}])
    app = FastAPI()

    @app.middleware("http")
    async def attach(request, call_next):
        request.state.current_user = request.headers.get("user", "alice")
        request.state.owner_created = 1.0
        return await call_next(request)

    app.include_router(setup_group_routes())
    app.include_router(setup_job_routes())
    url = f"{BASE}/detached"
    generic = f"/api/jobs/{claim.job_id}"
    with TestClient(app) as client:
        assert client.post(f"{url}/cancel", headers={"user": "bob"}).status_code == 404
        snap = client.get(f"{url}/resume").json()
        assert snap["pending_approvals"] == []
        assert snap["events"][0]["data"]["event"] == "approval_expired"
        assert "expired" not in client.get(f"{generic}/resume").text
        manager.generation = 2.0
        for path in (url, generic):
            assert client.get(f"{path}/resume").status_code == 404
            assert client.get(f"{path}/stream").status_code == 404
            assert client.post(f"{path}/cancel").status_code == 404
        manager.generation = 1.0
        assert client.post(f"{url}/cancel").status_code == 200
        assert "round_cancelled" in client.get(f"{url}/stream?last_event_id=1").text
        with pytest.raises(ClaimLost):
            store.renew(claim)


def test_real_app_kill_replays_completion_and_never_reissues_interrupted_request():
    from tests.helpers.live_app import HeldProvider, LiveApp, _answer

    received = threading.Event()
    release = threading.Event()
    calls = []

    def answer(path, body):
        if path.endswith("/chat/completions") and b"hold-once" in body:
            calls.append(path)
            received.set()
            release.wait(60)
        return _answer(path, body)

    provider = HeldProvider(answer)
    try:
        app = LiveApp(provider)
        try:
            with app.client() as client:
                client.post("/api/auth/settings", json={
                    "job_claim_seconds": 10, "job_claim_renew_seconds": 1,
                }).raise_for_status()

                def payload(name):
                    session = client.post("/api/session", data={
                        "name": name, "endpoint_url": f"{provider.url}/v1/chat/completions", "model": "fake",
                    }).json()["id"]
                    return {"turn_id": name, "message": name,
                            "participants": [{"participant_id": "p", "session_id": session}]}

                done = payload("completed-once")
                completed = client.post(BASE, json=done)
                assert "participant_completed" in completed.text, completed.text
                before = client.get(f"{BASE}/completed-once/resume").json()
                pending = payload("hold-once")
                with client.stream("POST", BASE, json=pending) as stream:
                    assert stream.status_code == 200
                    assert received.wait(30), app.log_tail()
                    app.kill()
            release.set()
            app.start()
            with app.client() as client:
                assert client.get(f"{BASE}/completed-once/resume").json() == before
                assert client.get(f"{BASE}/completed-once/stream").text == completed.text
                assert client.post(BASE, json=done).status_code == 409
                deadline = time.monotonic() + 30
                while True:
                    snap = client.get(f"{BASE}/hold-once/resume").json()
                    if snap["finished"]:
                        break
                    assert snap["status"] == "recovering"
                    assert time.monotonic() < deadline, snap
                    time.sleep(0.1)  # real-wait: waiting for server-side lease expiry in another process
                assert snap["status"] == "interrupted"
                assert snap["error"]["code"] == "outcome_unknown"
                assert snap["events"][-1]["data"]["event"] == "round_interrupted"
                assert client.post(BASE, json=pending).status_code == 409
                assert len(calls) == 1
        finally:
            release.set()
            app.close()
    finally:
        provider.close()

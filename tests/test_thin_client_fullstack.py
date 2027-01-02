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


def test_status_is_an_owner_scoped_snapshot_without_action_data(tmp_path, monkeypatch):
    from src.execution.job import Placement
    from src import tool_approvals

    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setattr(tool_approvals, "tool_approval_store", tool_approvals.ToolApprovalStore())
    store = _sqlite_store(tmp_path)
    caller = Caller(user="alice", kind="app")
    kind = JobKind(name="research_test", version=1, placements=(Placement.THREAD,))
    alice = TestClient(_app_with_user("alice", job_store=store))
    bob = TestClient(_app_with_user("bob", job_store=store))
    anonymous = TestClient(_app_with_user(None, job_store=store))
    url = "/api/jobs/status"
    assert anonymous.get(url).status_code == 401
    job, _ = store.start(kind, caller, JobInput(objective="private"), subject="subject")
    assert alice.get(url).json()["active_jobs"] == 1
    claim = store.claim(job, "test")
    assert claim is not None
    store.save_checkpoint(claim, {"step": 1}, task_progress={"pending_approvals": [
        {"id": "approval", "tool": "private"}, {"id": "approval"},
        {"id": "old", "expires_at": 1}, {"approval_id": "stale-tool-card"},
    ]})
    response = alice.get(url)
    assert response.headers["cache-control"] == "private, no-store"
    from src.execution.resume import DEFAULT_FALLBACK_POLL_MS
    assert response.json() == {
        "active_jobs": 1, "pending_approvals": 0, "poll_after_ms": DEFAULT_FALLBACK_POLL_MS,
    }
    other = bob.get(url + "?owner=alice").json()
    assert other["active_jobs"] == other["pending_approvals"] == 0
    assert store.cancel(job.id, caller)
    cleared = alice.get(url).json()
    assert cleared["active_jobs"] == cleared["pending_approvals"] == 0
    # A follow-up job reuses ExecutionTask but not its old approval.
    store.start(kind, caller, JobInput(objective="next"), subject="subject")
    assert alice.get(url).json()["pending_approvals"] == 0


def test_status_from_another_process_does_not_resurrect_native_cards(tmp_path):
    import subprocess
    import sys
    from pathlib import Path
    from src.execution.job import Placement

    store = _sqlite_store(tmp_path)
    caller = Caller(user="alice", kind="app")
    kind = JobKind(name="status_test", version=1, placements=(Placement.THREAD,))
    job, _ = store.start(kind, caller, JobInput(objective="private"))
    claim = store.claim(job, "worker")
    assert claim is not None
    store.save_checkpoint(claim, {"step": 1}, task_progress={"pending_approvals": [
        {"id": "durable"}, {"approval_id": "not-live-in-reader"},
    ]})
    reader = """
import json, sys
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from src.job_store import JobStore
from src.execution.caller import Caller
from src.execution.resume import build_status_summary
store = JobStore(sessionmaker(bind=create_engine('sqlite:///' + sys.argv[1])))
print(json.dumps(build_status_summary(store, Caller('alice', 'app'), None)))
"""
    result = subprocess.run(
        [sys.executable, "-c", reader, str(tmp_path / "campaign_jobs.db")],
        cwd=Path(__file__).resolve().parents[1], check=True, capture_output=True, text=True, timeout=60,
    )
    summary = json.loads(result.stdout.splitlines()[-1])
    assert summary["active_jobs"] == 1
    assert summary["pending_approvals"] == 0


def test_status_excludes_replaced_accounts_and_expired_claims(tmp_path, monkeypatch):
    from datetime import timedelta
    from src.execution.job import Placement
    from src import job_store

    store = _sqlite_store(tmp_path)
    caller = Caller(user="alice", kind="app")
    kind = JobKind(name="status_test", version=1, placements=(Placement.THREAD,))
    job, _ = store.start(kind, caller, JobInput(objective="private", options={"owner_created": 1.0}))
    assert store.active_count(caller, 2.0) == 0
    assert store.active_count(caller, 1.0) == 1
    # Use an unstamped job to exercise the physical claim independently.
    other = Caller(user="bob", kind="app")
    active, _ = store.start(kind, other, JobInput(objective="private"))
    claim = store.claim(active, "worker")
    assert claim is not None
    assert store.active_count(other, None) == 1
    future = job_store.utcnow_naive() + timedelta(seconds=job_store.claim_seconds() + 1)
    monkeypatch.setattr(job_store, "utcnow_naive", lambda: future)
    assert store.active_count(other, None) == 0


def test_active_count_matches_owner_is_current_for_owner_created_variants(tmp_path, monkeypatch):
    import core.auth as auth_module
    from sqlalchemy import delete
    from core.database import ExecutionJob
    from src.execution.job import Placement

    monkeypatch.setenv("AUTH_ENABLED", "true")
    manager = auth_module.AuthManager(str(tmp_path / "auth.json"))
    assert manager.create_user("alice", "alice-password-1")
    assert manager.is_configured is True
    monkeypatch.setattr(auth_module, "_DEFAULT_AUTH_MANAGER", manager)
    alice_gen = manager.get_user_created_stamp("alice")
    assert isinstance(alice_gen, float)

    store = _sqlite_store(tmp_path)
    caller = Caller(user="alice", kind="app")
    kind = JobKind(name="status_test", version=1, placements=(Placement.THREAD,))

    cases = [
        # (name, raw_input, expected_current, expected_with_alice_gen, expected_with_none, extra_gen_checks)
        ("explicit_null", {"objective": "x", "options": {"owner_created": None}}, False, 0, 0, []),
        ("options_absent", {"objective": "x"}, True, 1, 1, []),
        ("options_null", {"objective": "x", "options": None}, True, 1, 1, []),
        ("options_empty", {"objective": "x", "options": {}}, True, 1, 1, []),
        ("non_numeric_string", {"objective": "x", "options": {"owner_created": "not-a-float"}}, False, 0, 0, [(0.0, 0)]),
        ("numeric_string", {"objective": "x", "options": {"owner_created": str(alice_gen)}}, False, 0, 0, []),
        ("bool_true", {"objective": "x", "options": {"owner_created": True}}, False, 0, 0, [(1.0, 0)]),
        ("bool_false", {"objective": "x", "options": {"owner_created": False}}, False, 0, 0, [(0.0, 0)]),
        ("mismatched_float", {"objective": "x", "options": {"owner_created": alice_gen - 10.0}}, False, 0, 0, []),
        ("matching_float", {"objective": "x", "options": {"owner_created": alice_gen}}, True, 1, 0, []),
        ("matching_int", {"objective": "x", "options": {"owner_created": int(alice_gen)}}, alice_gen == int(alice_gen),
         1 if alice_gen == int(alice_gen) else 0, 0, [(float(int(alice_gen)), 1)]),
    ]

    for name, raw_input, expected_current, expected_alice, expected_none, extra_checks in cases:
        with store._transaction() as db:
            db.execute(delete(ExecutionJob))
        job, _ = store.start(kind, caller, JobInput(objective="x"))
        with store._transaction() as db:
            row = db.get(ExecutionJob, job.id)
            row.input = raw_input
        loaded = store.load(job.id)
        assert loaded is not None, name
        assert loaded.owner_is_current() is expected_current, name
        assert store.active_count(caller, alice_gen) == expected_alice, name
        assert store.active_count(caller, None) == expected_none, name
        for test_gen, expected_count in extra_checks:
            assert store.active_count(caller, test_gen) == expected_count, f"{name} gen={test_gen}"


def test_status_endpoint_excludes_explicit_null_owner_created_under_configured_auth(tmp_path, monkeypatch):
    import core.auth as auth_module
    from src import tool_approvals
    from src.execution.job import Placement

    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setattr(tool_approvals, "tool_approval_store", tool_approvals.ToolApprovalStore())
    manager = auth_module.AuthManager(str(tmp_path / "auth.json"))
    assert manager.create_user("alice", "alice-password-1")
    assert manager.is_configured is True
    monkeypatch.setattr(auth_module, "_DEFAULT_AUTH_MANAGER", manager)
    alice_gen = manager.get_user_created_stamp("alice")
    assert isinstance(alice_gen, float)

    store = _sqlite_store(tmp_path)
    caller = Caller(user="alice", kind="app")
    kind = JobKind(name="group_turn_test", version=1, placements=(Placement.LOOP,))

    # Simulate a job written with explicit JSON {"owner_created": null} in auth-disabled mode.
    stale_job, _ = store.start(kind, caller, JobInput(objective="old", options={"owner_created": None}))
    assert stale_job.owner_is_current() is False
    assert store.get(stale_job.id, caller) is None

    app = FastAPI()

    @app.middleware("http")
    async def _attach_alice(request, call_next):
        request.state.current_user = "alice"
        request.state.owner_created = alice_gen
        return await call_next(request)

    app.include_router(setup_job_routes(job_store=store))
    client = TestClient(app)

    r1 = client.get("/api/jobs/status")
    assert r1.status_code == 200
    assert r1.json()["active_jobs"] == 0

    # A job stamped with Alice's current generation is counted.
    store.start(kind, caller, JobInput(objective="current", options={"owner_created": alice_gen}))
    r2 = client.get("/api/jobs/status")
    assert r2.status_code == 200
    assert r2.json()["active_jobs"] == 1


def _non_sqlite_dialect_store(sqlite_store: JobStore) -> JobStore:
    """Wrap a real SQLite JobStore so active_count takes its non-SQLite branch."""
    class _FakeDialect:
        name = "postgresql"

    class _FakeBind:
        dialect = _FakeDialect()

    class _ProxySession:
        def __init__(self, inner):
            self._inner = inner

        def get_bind(self):
            return _FakeBind()

        def __getattr__(self, name):
            return getattr(self._inner, name)

    return JobStore(session_factory=lambda: _ProxySession(sqlite_store._factory()))


def test_active_count_auth_disabled_null_owner_created_and_fail_closed_variants(tmp_path, monkeypatch):
    import core.auth as auth_module
    from sqlalchemy import delete
    from core.database import ExecutionJob
    from src import group_jobs, tool_approvals
    from src.execution.job import Placement

    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setattr(tool_approvals, "tool_approval_store", tool_approvals.ToolApprovalStore())
    store = _sqlite_store(tmp_path)
    fallback_store = _non_sqlite_dialect_store(store)
    caller = Caller(user="alice", kind="app")
    kind = JobKind(name="group_turn_test", version=1, placements=(Placement.LOOP,))
    past_gen = 1_000.0

    # Real producer shape: group_jobs.start_turn stores explicit {"owner_created": None}.
    claim = group_jobs.start_turn(store, "alice", None, "turn-auth-off", "digest-1")
    assert claim is not None
    loaded = store.load(claim.job_id)
    assert loaded is not None
    assert "owner_created" in loaded.input.options and loaded.input.options["owner_created"] is None
    assert loaded.owner_is_current() is True
    assert store.get(loaded.id, caller) is not None
    assert store.active_count(caller, None) == 1
    assert fallback_store.active_count(caller, None) == 1
    # A non-None float generation still rejects explicit JSON null even with AUTH_ENABLED=false.
    assert store.active_count(caller, past_gen) == 0
    assert fallback_store.active_count(caller, past_gen) == 0

    client = TestClient(_app_with_user("alice", job_store=store))
    status = client.get("/api/jobs/status")
    assert status.status_code == 200
    assert status.json()["active_jobs"] == 1

    # With AUTH_ENABLED=true and a real configured AuthManager, the exact same
    # explicit {"owner_created": null} job fails closed for both alice_gen and None.
    manager = auth_module.AuthManager(str(tmp_path / "auth.json"))
    assert manager.create_user("alice", "alice-password-1")
    assert manager.is_configured is True
    monkeypatch.setattr(auth_module, "_DEFAULT_AUTH_MANAGER", manager)
    alice_gen = manager.get_user_created_stamp("alice")
    assert isinstance(alice_gen, float)

    monkeypatch.setenv("AUTH_ENABLED", "true")
    assert store.active_count(caller, alice_gen) == 0
    assert store.active_count(caller, None) == 0
    assert fallback_store.active_count(caller, alice_gen) == 0
    assert fallback_store.active_count(caller, None) == 0

    # Even with AUTH_ENABLED=false, malformed values and float-stamped jobs return 0
    # for caller owner_created=None on both SQLite and the non-SQLite fallback.
    monkeypatch.setenv("AUTH_ENABLED", "false")
    rejected_values = [
        ("non_numeric_string", "not-a-float"),
        ("numeric_string", "1.0"),
        ("bool_true", True),
        ("bool_false", False),
        ("array", []),
        ("object", {}),
        ("nan", float("nan")),
        ("pos_inf", float("inf")),
        ("neg_inf", float("-inf")),
        ("float_stamp", past_gen),
    ]
    for name, bad_value in rejected_values:
        with store._transaction() as db:
            db.execute(delete(ExecutionJob))
        job, _ = store.start(kind, caller, JobInput(objective="x"))
        with store._transaction() as db:
            row = db.get(ExecutionJob, job.id)
            row.input = {"objective": "x", "options": {"owner_created": bad_value}}
        assert store.active_count(caller, None) == 0, f"sqlite:{name}"
        assert fallback_store.active_count(caller, None) == 0, f"fallback:{name}"

    # Unstamped jobs (missing owner_created key) continue to count on both paths.
    with store._transaction() as db:
        db.execute(delete(ExecutionJob))
    store.start(kind, caller, JobInput(objective="unstamped"))
    assert store.active_count(caller, None) == 1
    assert fallback_store.active_count(caller, None) == 1

"""Group jobs survive process loss as history, never as instructions to run again."""
import asyncio
from datetime import timedelta
import os
import queue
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


def test_remote_stop_and_stale_approval_never_restore_authority(job_database, tmp_path, monkeypatch):
    from core import auth

    class Manager:
        generation = 1.0
        auth_path = str(tmp_path / "auth.json")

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


def test_resume_snapshot_does_not_skip_event_written_after_head_read(job_database, monkeypatch):
    store = JobStore()
    claim = start_turn(store, "alice", None, "snapshot-race", "once")
    store.renew(claim, events=[{"event": "participant_started"}])
    original = JobStore.events_after
    injected = False

    def concurrent_write(self, job_id, number, caller, **kwargs):
        nonlocal injected
        if not injected:
            injected = True
            store.renew(claim, events=[{"event": "participant_completed"}])
        return original(self, job_id, number, caller, **kwargs)

    monkeypatch.setattr(JobStore, "events_after", concurrent_write)
    app = FastAPI()

    @app.middleware("http")
    async def attach(request, call_next):
        request.state.current_user = "alice"
        request.state.owner_created = None
        return await call_next(request)

    app.include_router(setup_group_routes())
    with TestClient(app) as client:
        first = client.get(f"{BASE}/snapshot-race/resume").json()
        assert first["last_event_id"] == 1
        assert [item["id"] for item in first["events"]] == [1]
        second = client.get(f"{BASE}/snapshot-race/resume?last_event_id=1").json()
        assert second["last_event_id"] == 2
        assert [item["id"] for item in second["events"]] == [2]


def test_deleted_and_recreated_account_cannot_read_old_group_events(job_database, tmp_path, monkeypatch):
    """Exercise real account deletion and recreation, not just a fake stamp."""
    from core import auth

    monkeypatch.setenv("AUTH_ENABLED", "true")
    manager = auth.AuthManager(str(tmp_path / "auth.json"))
    assert manager.setup("admin", "AdminPass12345!")
    assert manager.create_user("alice", "AlicePass12345!")
    generation = manager.get_user_created_stamp("alice")
    monkeypatch.setattr(auth, "get_auth_manager", lambda: manager)
    store = JobStore()
    claim = start_turn(store, "alice", generation, "old-account", "once")
    store.renew(claim, events=[{"event": "participant_completed", "message": "private"}])
    app = FastAPI()

    @app.middleware("http")
    async def attach(request, call_next):
        request.state.current_user = "alice"
        request.state.owner_created = float(request.headers["generation"])
        return await call_next(request)

    app.include_router(setup_group_routes())
    with TestClient(app) as client:
        old = {"generation": str(generation)}
        assert client.get(f"{BASE}/old-account/resume", headers=old).status_code == 200
        assert manager.delete_user("alice", "admin")
        assert client.get(f"{BASE}/old-account/resume", headers=old).status_code == 404
        assert manager.finish_delete_user("alice")
        assert manager.create_user("alice", "NewAlicePass12345!")
        replacement = manager.get_user_created_stamp("alice")
        assert replacement != generation
        for stamp in (generation, replacement):
            headers = {"generation": str(stamp)}
            for suffix in ("resume", "stream"):
                response = client.get(f"{BASE}/old-account/{suffix}", headers=headers)
                assert response.status_code == 404
                assert "private" not in response.text


def test_multiprocess_delete_recreate_waits_for_admitted_snapshot(job_database, tmp_path, monkeypatch):
    """A real second-process account mutation shares the snapshot's lock."""
    from core import auth
    from core.account_lifecycle import owner_lifecycle

    monkeypatch.setenv("AUTH_ENABLED", "true")
    path = str(tmp_path / "auth.json")
    manager = auth.AuthManager(path)
    assert manager.setup("admin", "AdminPass12345!")
    assert manager.create_user("alice", "AlicePass12345!")
    generation = manager.get_user_created_stamp("alice")
    monkeypatch.setattr(auth, "get_auth_manager", lambda: manager)
    store = JobStore()
    claim = start_turn(store, "alice", generation, "process-delete", "once")
    store.renew(claim, events=[{"event": "participant_completed", "message": "private"}])
    code = """
import sys
from core.auth import AuthManager
manager = AuthManager(sys.argv[1])
print('ready', flush=True)
sys.stdin.readline()
print('deleting', flush=True)
assert manager.delete_user('alice', 'admin')
assert manager.finish_delete_user('alice')
assert manager.create_user('alice', 'NewAlicePass12345!')
print('done', flush=True)
"""
    proc = subprocess.Popen(
        [sys.executable, "-u", "-c", code, path], stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        env={**os.environ, "DATABASE_URL": f"sqlite:///{tmp_path / 'jobs.db'}"},
    )
    lines = queue.Queue()
    reader = threading.Thread(target=lambda: [lines.put(line.strip()) for line in proc.stdout], daemon=True)
    reader.start()
    try:
        assert lines.get(timeout=15) == "ready"
        with owner_lifecycle(path, "alice"):
            proc.stdin.write("go\n")
            proc.stdin.flush()
            assert lines.get(timeout=5) == "deleting"
            with pytest.raises(queue.Empty):
                lines.get(timeout=0.3)
            assert store.events_after(claim.job_id, 0, ALICE)[0][1]["message"] == "private"
        assert lines.get(timeout=15) == "done"
        assert proc.wait(timeout=10) == 0
        assert manager.get_user_created_stamp("alice") != generation
        from core.account_operations import AccountBusy, account_lifecycle
        with pytest.raises(AccountBusy):
            with account_lifecycle("alice", generation):
                pytest.fail("the old generation must not acquire protected data")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream:
                stream.close()
        reader.join(timeout=5)


def test_multiprocess_http_delete_waits_for_protected_snapshot_and_purges(job_database, tmp_path, monkeypatch):
    """The routed SQL purge and protected read share a process-wide fence."""
    from core import auth
    from core.account_lifecycle import owner_lifecycle

    monkeypatch.setenv("AUTH_ENABLED", "true")
    path = str(tmp_path / "auth.json")
    manager = auth.AuthManager(path)
    assert manager.setup("admin", "AdminPass12345!")
    assert manager.create_user("alice", "AlicePass12345!")
    token = manager.create_session_trusted("admin")
    generation = manager.get_user_created_stamp("alice")
    monkeypatch.setattr(auth, "get_auth_manager", lambda: manager)
    store = JobStore()
    claim = start_turn(store, "alice", generation, "process-http-delete", "once")
    store.renew(claim, events=[{"event": "participant_completed", "message": "private"}])
    code = """
import sys
from fastapi import FastAPI
from fastapi.testclient import TestClient
from core import auth
import core.notes_sharing
import routes.auth_routes as routes
manager = auth.AuthManager(sys.argv[1])
auth.get_auth_manager = lambda: manager
routes._purge_owned_user_data_non_sql = lambda *args, **kwargs: []
core.notes_sharing.purge_notes_owned_by = lambda *args, **kwargs: {}
app = FastAPI()
app.state.auth_manager = manager
app.include_router(routes.setup_auth_routes(manager))
with TestClient(app) as client:
    client.cookies.set(routes.SESSION_COOKIE, sys.stdin.readline().strip())
    print('ready', flush=True)
    sys.stdin.readline()
    print('deleting', flush=True)
    response = client.request('DELETE', '/api/auth/users', json={'username': 'alice'})
    assert response.status_code == 200, (response.status_code, response.text)
    print('done', flush=True)
"""
    proc = subprocess.Popen(
        [sys.executable, "-u", "-c", code, path], stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        env={**os.environ, "DATABASE_URL": f"sqlite:///{tmp_path / 'jobs.db'}"},
    )
    lines = queue.Queue()
    reader = threading.Thread(target=lambda: [lines.put(line.strip()) for line in proc.stdout], daemon=True)
    reader.start()
    try:
        proc.stdin.write(token + "\n")
        proc.stdin.flush()
        assert lines.get(timeout=15) == "ready"
        with owner_lifecycle(path, "alice"):
            proc.stdin.write("go\n")
            proc.stdin.flush()
            assert lines.get(timeout=5) == "deleting"
            with pytest.raises(queue.Empty):
                lines.get(timeout=0.3)
            assert store.events_after(claim.job_id, 0, ALICE)[0][1]["message"] == "private"
        assert lines.get(timeout=15) == "done"
        assert proc.wait(timeout=10) == 0
        with job_database() as db:
            assert db.get(ExecutionJob, claim.job_id) is None
        assert manager.create_user("alice", "NewAlicePass12345!")
        assert manager.get_user_created_stamp("alice") != generation
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream:
                stream.close()
        reader.join(timeout=5)


def test_http_account_deletion_purges_group_jobs(job_database, tmp_path, monkeypatch):
    """The actual account route removes group jobs and their events from SQL."""
    from core import auth
    import routes.auth_routes as auth_routes

    monkeypatch.setenv("AUTH_ENABLED", "true")
    manager = auth.AuthManager(str(tmp_path / "auth.json"))
    assert manager.setup("admin", "AdminPass12345!")
    assert manager.create_user("alice", "AlicePass12345!")
    admin_token = manager.create_session_trusted("admin")
    generation = manager.get_user_created_stamp("alice")
    monkeypatch.setattr(auth, "get_auth_manager", lambda: manager)
    # Avoid touching non-SQL stores outside this isolated fixture.
    monkeypatch.setattr(auth_routes, "_purge_owned_user_data_non_sql", lambda *args, **kwargs: [])
    monkeypatch.setattr("core.notes_sharing.purge_notes_owned_by", lambda *args, **kwargs: {})
    store = JobStore()
    claim = start_turn(store, "alice", generation, "http-delete", "once")
    store.renew(claim, events=[{"event": "participant_completed", "message": "private"}])

    app = FastAPI()
    app.state.auth_manager = manager
    app.include_router(auth_routes.setup_auth_routes(manager))
    with TestClient(app) as client:
        client.cookies.set(auth_routes.SESSION_COOKIE, admin_token)
        response = client.request("DELETE", "/api/auth/users", json={"username": "alice"})
        assert response.status_code == 200, response.text
    with job_database() as db:
        assert db.get(ExecutionJob, claim.job_id) is None
    assert manager.create_user("alice", "NewAlicePass12345!")
    assert manager.get_user_created_stamp("alice") != generation
    assert store.events_after(claim.job_id, 0, ALICE) == []


def test_snapshot_admitted_before_delete_finishes_acquisition_before_delete(job_database, tmp_path, monkeypatch):
    """A snapshot that wins admission must finish acquiring data before deletion."""
    from core import auth
    import routes.auth_routes as auth_routes

    monkeypatch.setenv("AUTH_ENABLED", "true")
    manager = auth.AuthManager(str(tmp_path / "auth.json"))
    assert manager.setup("admin", "AdminPass12345!")
    assert manager.create_user("alice", "AlicePass12345!")
    admin_token = manager.create_session_trusted("admin")
    generation = manager.get_user_created_stamp("alice")
    monkeypatch.setattr(auth, "get_auth_manager", lambda: manager)
    monkeypatch.setattr(auth_routes, "_purge_owned_user_data_non_sql", lambda *args, **kwargs: [])
    monkeypatch.setattr("core.notes_sharing.purge_notes_owned_by", lambda *args, **kwargs: {})
    store = JobStore()
    claim = start_turn(store, "alice", generation, "delete-race", "once")
    store.renew(claim, events=[{"event": "participant_completed", "message": "private"}])

    entered = threading.Event()
    allow_read = threading.Event()
    delete_started = threading.Event()
    delete_done = threading.Event()
    original = JobStore.events_after

    def paused_read(self, job_id, number, caller, **kwargs):
        entered.set()
        assert allow_read.wait(10)
        return original(self, job_id, number, caller, **kwargs)

    monkeypatch.setattr(JobStore, "events_after", paused_read)
    app = FastAPI()
    app.state.auth_manager = manager

    @app.middleware("http")
    async def attach(request, call_next):
        request.state.current_user = "alice"
        request.state.owner_created = generation
        return await call_next(request)

    app.include_router(setup_group_routes())
    app.include_router(auth_routes.setup_auth_routes(manager))
    results = {}
    with TestClient(app) as client:
        client.cookies.set(auth_routes.SESSION_COOKIE, admin_token)
        request_thread = threading.Thread(
            target=lambda: results.setdefault("snapshot", client.get(f"{BASE}/delete-race/resume")))

        def delete():
            delete_started.set()
            results["deleted"] = client.request("DELETE", "/api/auth/users", json={"username": "alice"})
            delete_done.set()

        delete_thread = threading.Thread(target=delete)
        request_thread.start()
        try:
            assert entered.wait(5)
            delete_thread.start()
            assert delete_started.wait(5)
            deleted_while_acquiring = delete_done.wait(1)
        finally:
            allow_read.set()
            request_thread.join(10)
            if delete_thread.ident:
                delete_thread.join(10)
        assert not request_thread.is_alive() and not delete_thread.is_alive()
        assert results["deleted"].status_code == 200
        assert not deleted_while_acquiring
        assert results["snapshot"].status_code == 200
        assert "private" in results["snapshot"].text
        assert client.get(f"{BASE}/delete-race/resume").status_code == 404


def test_generic_snapshot_finishes_acquisition_before_delete(job_database, tmp_path, monkeypatch):
    """The generic job route fences acquisition against real account deletion."""
    from core import auth

    monkeypatch.setenv("AUTH_ENABLED", "true")
    manager = auth.AuthManager(str(tmp_path / "auth.json"))
    assert manager.setup("admin", "AdminPass12345!")
    assert manager.create_user("alice", "AlicePass12345!")
    generation = manager.get_user_created_stamp("alice")
    monkeypatch.setattr(auth, "get_auth_manager", lambda: manager)
    store = JobStore()
    claim = start_turn(store, "alice", generation, "generic-delete", "once")
    store.renew(claim, events=[{"event": "participant_completed", "message": "private"}])
    entered, release, deleting, deleted = (threading.Event() for _ in range(4))
    original = JobStore.events_after

    def paused(self, job_id, number, caller, **kwargs):
        entered.set()
        assert release.wait(10)
        return original(self, job_id, number, caller, **kwargs)

    monkeypatch.setattr(JobStore, "events_after", paused)
    app = FastAPI()

    @app.middleware("http")
    async def attach(request, call_next):
        request.state.current_user = "alice"
        request.state.owner_created = generation
        return await call_next(request)

    app.include_router(setup_job_routes())
    results = {}
    with TestClient(app) as client:
        reader = threading.Thread(target=lambda: results.setdefault(
            "snapshot", client.get(f"/api/jobs/{claim.job_id}/resume")))

        def delete():
            deleting.set()
            results["deleted"] = manager.delete_user("alice", "admin")
            deleted.set()

        worker = threading.Thread(target=delete)
        reader.start()
        try:
            assert entered.wait(5)
            worker.start()
            assert deleting.wait(5)
            assert not deleted.wait(0.3)
        finally:
            release.set()
            reader.join(10)
            if worker.ident:
                worker.join(10)
        assert not reader.is_alive() and not worker.is_alive()
        assert results["deleted"] is True
        assert results["snapshot"].status_code == 200
        assert "private" in results["snapshot"].text
        for method, suffix in ((client.get, "resume"), (client.get, "stream"), (client.post, "cancel")):
            response = method(f"/api/jobs/{claim.job_id}/{suffix}")
            assert response.status_code == 404
            assert "private" not in response.text


def test_delete_tombstone_before_snapshot_refuses_events(job_database, tmp_path, monkeypatch):
    """An in-progress deletion that wins admission makes replay unavailable."""
    from core import auth

    monkeypatch.setenv("AUTH_ENABLED", "true")
    manager = auth.AuthManager(str(tmp_path / "auth.json"))
    assert manager.setup("admin", "AdminPass12345!")
    assert manager.create_user("alice", "AlicePass12345!")
    generation = manager.get_user_created_stamp("alice")
    monkeypatch.setattr(auth, "get_auth_manager", lambda: manager)
    store = JobStore()
    claim = start_turn(store, "alice", generation, "delete-first", "once")
    store.renew(claim, events=[{"event": "participant_completed", "message": "private"}])
    tombstoned = threading.Event()
    finish = threading.Event()
    result = {}

    def delete():
        result["deleted"] = manager.delete_user("alice", "admin")
        tombstoned.set()
        finish.wait(10)
        result["finished"] = manager.finish_delete_user("alice")

    app = FastAPI()

    @app.middleware("http")
    async def attach(request, call_next):
        request.state.current_user = "alice"
        request.state.owner_created = generation
        return await call_next(request)

    app.include_router(setup_group_routes())
    app.include_router(setup_job_routes())
    with TestClient(app) as client:
        worker = threading.Thread(target=delete)
        worker.start()
        try:
            assert tombstoned.wait(5)
            assert result["deleted"] is True
            for suffix in ("resume", "stream"):
                response = client.get(f"{BASE}/delete-first/{suffix}")
                assert response.status_code == 404
                assert "private" not in response.text
            for method, suffix in ((client.get, "resume"), (client.get, "stream"), (client.post, "cancel")):
                response = method(f"/api/jobs/{claim.job_id}/{suffix}")
                assert response.status_code == 404
                assert "private" not in response.text
        finally:
            finish.set()
            worker.join(10)
        assert not worker.is_alive()
        assert result["finished"] is True


@pytest.mark.asyncio
async def test_cancelled_snapshot_waiter_does_not_release_worker_lifecycle(job_database, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from core import auth

    monkeypatch.setenv("AUTH_ENABLED", "true")
    manager = auth.AuthManager(str(tmp_path / "auth.json"))
    assert manager.setup("admin", "AdminPass12345!")
    assert manager.create_user("alice", "AlicePass12345!")
    generation = manager.get_user_created_stamp("alice")
    monkeypatch.setattr(auth, "get_auth_manager", lambda: manager)
    store = JobStore()
    claim = start_turn(store, "alice", generation, "cancelled-waiter", "once")
    store.renew(claim, events=[{"event": "participant_completed"}])
    entered, release = threading.Event(), threading.Event()
    original = JobStore.events_after

    def paused_read(self, job_id, number, caller, **kwargs):
        entered.set()
        assert release.wait(10)
        return original(self, job_id, number, caller, **kwargs)

    monkeypatch.setattr(JobStore, "events_after", paused_read)
    router = setup_group_routes()
    endpoint = next(route.endpoint for route in router.routes if route.path == f"{BASE}/{{turn_id}}/resume")
    request = SimpleNamespace(state=SimpleNamespace(current_user="alice", owner_created=generation))
    waiting = asyncio.create_task(endpoint(request=request, turn_id="cancelled-waiter", last_event_id=0))
    deletion = None
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        deletion = asyncio.create_task(asyncio.to_thread(manager.delete_user, "alice", "admin"))
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.shield(deletion), timeout=0.5)
    finally:
        release.set()
        if deletion:
            assert await asyncio.wait_for(deletion, timeout=10)


def test_idle_initial_subscription_ends_after_account_deletion(job_database, tmp_path, monkeypatch):
    from core import auth

    monkeypatch.setenv("AUTH_ENABLED", "true")
    manager = auth.AuthManager(str(tmp_path / "auth.json"))
    assert manager.setup("admin", "AdminPass12345!")
    assert manager.create_user("alice", "AlicePass12345!")
    generation = manager.get_user_created_stamp("alice")
    monkeypatch.setattr(auth, "get_auth_manager", lambda: manager)
    started = threading.Event()
    release = threading.Event()
    results = {}

    def factory(owner):
        async def generate(participant, message):
            started.set()
            await asyncio.to_thread(release.wait, 10)
            return "late"
        return generate

    app = FastAPI()

    @app.middleware("http")
    async def attach(request, call_next):
        request.state.current_user = "alice"
        request.state.owner_created = generation
        return await call_next(request)

    app.include_router(setup_group_routes(generate_reply_factory=factory))
    payload = {"turn_id": "idle-revoked", "message": "hello",
               "participants": [{"participant_id": "p", "session_id": "s"}]}
    with TestClient(app) as client:
        worker = threading.Thread(target=lambda: results.setdefault("response", client.post(BASE, json=payload)))
        worker.start()
        try:
            assert started.wait(5)
            assert manager.delete_user("alice", "admin")
            worker.join(5)
            assert not worker.is_alive(), "idle stream remained open after revocation"
            assert results["response"].status_code == 200
            assert "late" not in results["response"].text
        finally:
            release.set()
            worker.join(10)


def test_active_duplicate_reattaches_without_dispatching_twice(job_database, monkeypatch):
    import routes.group_routes as routes

    started = threading.Event()
    release = threading.Event()
    attached = threading.Event()
    calls = []

    def start(*args, **kwargs):
        result = start_turn(*args, **kwargs)
        if result is None:
            attached.set()
        return result

    monkeypatch.setattr(routes, "start_turn", start)

    def factory(owner):
        async def generate(participant, message):
            calls.append(participant.participant_id)
            started.set()
            await asyncio.to_thread(release.wait, 10)
            return "answer"
        return generate

    app = FastAPI()

    @app.middleware("http")
    async def attach(request, call_next):
        request.state.current_user = request.headers.get("user", "alice")
        request.state.owner_created = None
        return await call_next(request)

    app.include_router(setup_group_routes(generate_reply_factory=factory))
    payload = {"turn_id": "same-active", "message": "hello",
               "participants": [{"participant_id": "p", "session_id": "s"}]}
    results = {}
    with TestClient(app) as client:
        threads = [threading.Thread(target=lambda key=key: results.setdefault(key, client.post(BASE, json=payload)))
                   for key in ("first", "retry")]
        threads[0].start()
        try:
            assert started.wait(5)
            threads[1].start()
            assert attached.wait(5)
            conflict = client.post(BASE, json={**payload, "message": "different"})
            assert conflict.status_code == 409
            assert client.get(f"{BASE}/same-active/resume", headers={"user": "bob"}).status_code == 404
        finally:
            release.set()
            for thread in threads:
                if thread.ident:
                    thread.join(10)
        assert all(not thread.is_alive() for thread in threads)
        assert calls == ["p"]
        assert results["first"].status_code == results["retry"].status_code == 200
        assert "round_completed" in results["retry"].text


def test_failed_renewal_cannot_revive_running_attempt(job_database, monkeypatch):
    import routes.group_routes as routes

    started = threading.Event()
    release = threading.Event()
    fail_renewal = threading.Event()
    failed = threading.Event()
    stopped = threading.Event()
    original = JobStore.renew
    original_stop = routes._GroupTurnExecution.stop
    calls = []

    def renew(self, claim, **kwargs):
        if fail_renewal.is_set() and not failed.is_set():
            failed.set()
            raise OSError("injected renewal failure")
        return original(self, claim, **kwargs)

    def factory(owner):
        async def generate(participant, message):
            calls.append(participant.participant_id)
            started.set()
            await asyncio.to_thread(release.wait, 10)
            return "late output"
        return generate

    monkeypatch.setattr(JobStore, "renew", renew)
    monkeypatch.setattr(routes, "renew_seconds", lambda: 0.05)

    def stop(execution):
        original_stop(execution)
        stopped.set()

    monkeypatch.setattr(routes._GroupTurnExecution, "stop", stop)
    app = FastAPI()

    @app.middleware("http")
    async def attach(request, call_next):
        request.state.current_user = "alice"
        request.state.owner_created = None
        return await call_next(request)

    app.include_router(setup_group_routes(generate_reply_factory=factory))
    payload = {"turn_id": "renew-failure", "message": "hello",
               "participants": [{"participant_id": "p", "session_id": "s"}]}
    result = {}
    with TestClient(app) as client:
        thread = threading.Thread(target=lambda: result.setdefault("response", client.post(BASE, json=payload)))
        thread.start()
        try:
            assert started.wait(5)
            fail_renewal.set()
            assert failed.wait(5)
            assert stopped.wait(5)
        finally:
            release.set()
            thread.join(10)
        assert not thread.is_alive()
        assert calls == ["p"]
        snap = client.get(f"{BASE}/renew-failure/resume").json()
        assert snap["status"] == "interrupted"
        assert all(item["data"]["event"] != "round_completed" for item in snap["events"])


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
                # Give the real chat route an actionable request. The turn ID
                # still carries the marker used by the held provider, while a
                # bare marker is correctly handled by the low-signal fast path.
                pending["message"] = "Read hold-once.txt and tell me what it contains."
                with client.stream("POST", BASE, json=pending) as stream:
                    assert stream.status_code == 200
                    assert received.wait(30), app.log_tail()
                    app.kill()
            release.set()
            app.start()
            with app.client() as client:
                assert client.get(f"{BASE}/completed-once/resume").json() == before
                assert client.get(f"{BASE}/completed-once/stream").text == completed.text
                duplicate = client.post(BASE, json=done)
                assert duplicate.status_code == 200
                assert duplicate.text == completed.text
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
                duplicate = client.post(BASE, json=pending)
                assert duplicate.status_code == 200
                assert "round_interrupted" in duplicate.text
                assert len(calls) == 1
        finally:
            release.set()
            app.close()
    finally:
        provider.close()

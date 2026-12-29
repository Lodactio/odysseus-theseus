"""What a resumed run may still use, and who may read or delete a job."""
import json
from pathlib import Path
from types import SimpleNamespace
import threading

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from core import database
from src import research_handler as rh
from src.execution.caller import Caller, CallerKind
from src.execution.errors import ErrorCode, ExecutionError
from src.execution.job import JobInput
from src.job_store import JobStore
from src.research_jobs import (
    RESEARCH_ACCOUNT_ID, RESEARCH_KIND, endpoint_identity, research_identity_matches,
    resolve_model_access,
)
from src.run_status import RunPhase

URL = "http://models.test:8000/v1/chat/completions"


@pytest.fixture
def accounts(monkeypatch):
    # Keep auth_helpers' imported auth_disabled function bound to the real
    # environment-aware implementation before stubbing the owner module.
    import src.auth_helpers

    manager = SimpleNamespace(is_configured=True, users={"ada": {}}, privileges={})
    manager.get_privileges = lambda owner: manager.privileges
    monkeypatch.setattr("core.auth.get_auth_manager", lambda: manager)
    monkeypatch.setattr("src.owner_identity.auth_disabled", lambda: False)
    monkeypatch.setattr("src.model_policy.require_model_allowed_for_owner", lambda owner, model: None)
    return manager


def _job(url=URL, chat_id=None, account_id=None):
    options = {"endpoint": endpoint_identity(url), "model": "m"}
    if account_id is not None:
        options[RESEARCH_ACCOUNT_ID] = account_id
    return JobStore().start(
        RESEARCH_KIND, Caller("ada", CallerKind.APP, chat_id=chat_id),
        JobInput("q", options=options), subject="rp-1")[0]


def _endpoint(job_database, **values):
    with job_database() as db:
        db.add(database.ModelEndpoint(**{
            "id": "e", "name": "E", "base_url": "http://models.test:8000/v1", "api_key": "current-key",
            "is_enabled": True, "owner": "ada", **values}))
        db.commit()


def test_the_current_key_is_used_and_none_is_stored(job_database, accounts):
    _endpoint(job_database)
    job = _job("http://user:secret@models.test:8000/v1/chat/completions?key=secret")
    assert "secret" not in str(job.input.to_dict())
    url, model, headers = resolve_model_access(job)
    assert (url, model) == (URL, "m")
    assert "current-key" in str(headers)


@pytest.mark.parametrize("change,words", [
    ({"is_enabled": False}, "removed or turned off"),
    ({"owner": "bob"}, "removed or turned off"),
])
def test_an_endpoint_that_is_no_longer_there_is_refused(job_database, accounts, change, words):
    _endpoint(job_database, **change)
    with pytest.raises(ExecutionError, match=words):
        resolve_model_access(_job())


def test_an_account_that_lost_access_is_refused(job_database, accounts, monkeypatch):
    _endpoint(job_database)
    job = _job()
    accounts.privileges = {"can_use_research": False}
    with pytest.raises(ExecutionError, match="no longer use research"):
        resolve_model_access(job)
    accounts.privileges = {}
    accounts.users = {}
    with pytest.raises(ExecutionError, match="is gone") as refused:
        resolve_model_access(job)
    assert refused.value.code is ErrorCode.NOT_ALLOWED
    accounts.users = {"ada": {}}

    def forbid(owner, model):
        raise PermissionError(model)

    monkeypatch.setattr("src.model_policy.require_model_allowed_for_owner", forbid)
    with pytest.raises(ExecutionError, match="no longer use the model"):
        resolve_model_access(job)


@pytest.fixture
def client(job_database, tmp_path, monkeypatch):
    from routes.research import research_routes

    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setattr(rh, "RESEARCH_DATA_DIR", tmp_path)
    monkeypatch.setattr(research_routes, "DEEP_RESEARCH_DIR", str(tmp_path))
    handler = rh.ResearchHandler.__new__(rh.ResearchHandler)
    handler._active_tasks = {}
    app = FastAPI()
    user = {"name": "ada"}

    @app.middleware("http")
    async def identify(request, call_next):
        request.state.current_user = user["name"]
        return await call_next(request)

    app.include_router(research_routes.setup_research_routes(handler))
    client = TestClient(app)
    client.user = user
    return client


def test_a_reader_catches_up_and_another_account_does_not(client):
    store = JobStore()
    client.user["name"] = ""
    local_job, _created = store.start(
        RESEARCH_KIND, Caller("", CallerKind.APP),
        JobInput("q", options={"endpoint": endpoint_identity(URL), "model": "m"}),
        subject="rp-1",
    )
    claim = store.claim(local_job, "r")
    store.renew(claim, events=[{"phase": "planning"}, {"phase": "searching", "round": 1}])
    assert client.get("/api/research/events/rp-1?after=1").json() == {
        "status": "running", "last": 2, "events": [{"number": 2, "phase": "searching", "round": 1}]}
    client.user["name"] = "bob"
    assert client.get("/api/research/events/rp-1").status_code == 404


def test_a_reader_gets_no_event_twice_when_one_is_saved_meanwhile(client, monkeypatch):
    store = JobStore()
    client.user["name"] = ""
    local_job, _created = store.start(
        RESEARCH_KIND, Caller("", CallerKind.APP),
        JobInput("q", options={"endpoint": endpoint_identity(URL), "model": "m"}),
        subject="rp-1",
    )
    claim = store.claim(local_job, "r")
    read = JobStore.latest

    def saved_just_after(self, *args):
        job = read(self, *args)
        store.renew(claim, events=[{"phase": "planning"}])
        return job

    monkeypatch.setattr(JobStore, "latest", saved_just_after)
    seen = client.get("/api/research/events/rp-1").json()
    assert [seen["last"]] == [event["number"] for event in seen["events"]]


def test_deleting_an_unstamped_report_does_not_forget_its_jobs(client, job_database, tmp_path, monkeypatch):
    store = JobStore()
    store.finish(store.claim(_job(), "r"), RunPhase.SUCCEEDED)
    (tmp_path / "rp-1.json").write_text('{"owner": "ada", "query": "q"}')

    def refused(*args, **kwargs):
        raise AssertionError("username forget is not the research delete path")

    monkeypatch.setattr("src.research_jobs.forget_research", refused)
    response = client.delete("/api/research/rp-1")
    assert response.status_code == 404
    assert (tmp_path / "rp-1.json").exists()
    with job_database() as db:
        assert db.query(database.ExecutionJob).count() == 1


def test_research_reads_are_fenced_against_account_deletion(job_database, tmp_path, monkeypatch):
    """An admitted catch-up finishes before deletion; later requests fail closed."""
    from core import auth
    from routes.research import research_routes

    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setattr(rh, "RESEARCH_DATA_DIR", tmp_path)
    monkeypatch.setattr(research_routes, "DEEP_RESEARCH_DIR", str(tmp_path))
    manager = auth.AuthManager(str(tmp_path / "auth.json"))
    assert manager.setup("admin", "AdminPass12345!")
    assert manager.create_user("ada", "AdaPass12345!")
    generation = manager.get_user_created_stamp("ada")
    account_id = manager.signed_in_account_id("ada", generation)
    monkeypatch.setattr(auth, "get_auth_manager", lambda: manager)
    store = JobStore()
    claim = store.claim(_job(account_id=account_id), "r")
    store.renew(claim, events=[{"phase": "planning", "query": "private"}])
    handler = rh.ResearchHandler.__new__(rh.ResearchHandler)
    entry = handler._entry_for(store.get(claim.job_id, Caller("ada", CallerKind.APP)))
    entry["status"] = "done"
    handler._active_tasks = {"rp-1": entry}
    app = FastAPI()
    app.state.background_tool_jobs = SimpleNamespace(list_for_chat=lambda chat, owner: [{"query": "private"}])

    @app.middleware("http")
    async def identify(request, call_next):
        request.state.current_user = "ada"
        request.state.owner_created = generation
        return await call_next(request)

    app.include_router(research_routes.setup_research_routes(handler))
    entered, release, deleting, deleted = (threading.Event() for _ in range(4))
    original = JobStore.events_after

    def paused(self, job_id, number, caller, **kwargs):
        entered.set()
        assert release.wait(10)
        return original(self, job_id, number, caller, **kwargs)

    monkeypatch.setattr(JobStore, "events_after", paused)
    result = {}
    with TestClient(app) as client:
        assert client.get("/api/research/chat-jobs/chat-1").status_code == 200
        assert client.get("/api/research/stream/rp-1").status_code == 200
        reader = threading.Thread(target=lambda: result.setdefault(
            "response", client.get("/api/research/events/rp-1")))

        def delete():
            deleting.set()
            result["deleted"] = manager.delete_user("ada", "admin")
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
        assert result["deleted"] is True
        assert result["response"].status_code == 200
        assert "private" in result["response"].text
        for path in ("events/rp-1", "stream/rp-1", "chat-jobs/chat-1"):
            response = client.get(f"/api/research/{path}")
            assert response.status_code == 404
            assert "private" not in response.text


def test_research_stream_terminates_when_account_is_deleted(job_database, tmp_path, monkeypatch):
    """An admitted poll finishes under Option 1; later polls stop after deletion."""
    from core import auth
    from routes.research import research_routes

    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setattr(rh, "RESEARCH_DATA_DIR", tmp_path)
    monkeypatch.setattr(research_routes, "DEEP_RESEARCH_DIR", str(tmp_path))
    manager = auth.AuthManager(str(tmp_path / "auth.json"))
    assert manager.setup("admin", "AdminPass12345!")
    assert manager.create_user("ada", "AdaPass12345!")
    generation = manager.get_user_created_stamp("ada")
    account_id = manager.signed_in_account_id("ada", generation)
    monkeypatch.setattr(auth, "get_auth_manager", lambda: manager)
    store = JobStore()
    claim = store.claim(_job(account_id=account_id), "r")
    store.renew(claim, events=[{"phase": "planning", "query": "private"}])
    handler = rh.ResearchHandler.__new__(rh.ResearchHandler)
    entry = handler._entry_for(store.get(claim.job_id, Caller("ada", CallerKind.APP)))
    entry["status"] = "running"
    entry["progress"] = {"phase": "planning", "query": "private"}
    handler._active_tasks = {"rp-1": entry}
    app = FastAPI()

    @app.middleware("http")
    async def identify(request, call_next):
        request.state.current_user = "ada"
        request.state.owner_created = generation
        return await call_next(request)

    app.include_router(research_routes.setup_research_routes(handler))
    result = {"payloads": []}
    first_payload = threading.Event()

    def read_stream():
        with TestClient(app) as client:
            with client.stream("GET", "/api/research/stream/rp-1") as response:
                assert response.status_code == 200
                for line in response.iter_lines():
                    if line.startswith("data:"):
                        result["payloads"].append(line)
                        first_payload.set()

    reader = threading.Thread(target=read_stream)
    reader.start()
    assert first_payload.wait(10), "the stream never delivered its admitted snapshot"
    assert manager.delete_user("ada", "admin")
    reader.join(10)
    assert not reader.is_alive(), "the stream kept polling after account deletion"
    assert len(result["payloads"]) == 1, "no authorized payload may arrive after deletion"
    assert "private" in result["payloads"][0]


def test_recreated_account_cannot_read_unstamped_research_job(job_database, tmp_path, monkeypatch):
    """A same-name replacement must not inherit a prior account's events."""
    import asyncio
    from core import auth
    from fastapi import HTTPException
    from routes.research import research_routes
    from starlette.requests import Request

    monkeypatch.setenv("AUTH_ENABLED", "true")
    manager = auth.AuthManager(str(tmp_path / "auth.json"))
    assert manager.setup("admin", "AdminPass12345!")
    assert manager.create_user("ada", "AdaPass12345!")
    old_generation = manager.get_user_created_stamp("ada")
    monkeypatch.setattr(auth, "get_auth_manager", lambda: manager)
    store = JobStore()
    claim = store.claim(_job(), "r")
    store.renew(claim, events=[{"phase": "planning", "query": "private"}])
    assert manager.delete_user("ada", "admin")
    assert manager.finish_delete_user("ada")
    assert manager.create_user("ada", "NewAdaPass12345!")
    generation = manager.get_user_created_stamp("ada")
    assert generation != old_generation
    handler = rh.ResearchHandler.__new__(rh.ResearchHandler)
    handler._active_tasks = {}
    handler.__dict__["_job_store"] = store
    async def run_inline(function, *args, **kwargs):
        return function(*args, **kwargs)

    monkeypatch.setattr(research_routes.asyncio, "to_thread", run_inline)
    router = research_routes.setup_research_routes(handler)
    route = next(
        route.endpoint for route in router.routes
        if getattr(route, "path", "") == "/api/research/events/{session_id}"
    )
    request = Request({
        "type": "http", "method": "GET", "path": "/api/research/events/rp-1",
        "headers": [], "server": ("testserver", 80), "scheme": "http",
        "query_string": b"", "client": ("testclient", 123), "root_path": "",
    })
    request.state.current_user = "ada"
    request.state.owner_created = generation
    request.state.api_token = False
    with pytest.raises(HTTPException) as caught:
        asyncio.run(route(session_id="rp-1", request=request))
    assert caught.value.status_code == 404


def test_events_after_requires_the_current_job_account_uuid(job_database):
    store = JobStore()
    claim = store.claim(_job(account_id=ADA_REPORT_ID), "r")
    store.renew(claim, events=[{"phase": "planning", "query": "private"}])
    handler = rh.ResearchHandler.__new__(rh.ResearchHandler)
    handler.__dict__["_job_store"] = store

    current = handler.events_after("rp-1", 0, "ada", ADA_REPORT_ID)
    stale = handler.events_after("rp-1", 0, "ada", BOB_REPORT_ID)
    assert current is not None
    assert current["events"] == [{"number": 1, "phase": "planning", "query": "private"}]
    assert stale is None


@pytest.mark.parametrize("owner,stored,expected", [
    ("", "missing", True),
    ("   ", "missing", True),
    ("ada", "missing", False),
    ("__odysseus_local__", "missing", False),
    ("", "null", False),
    ("", "malformed", False),
    ("", "valid", False),
])
def test_events_after_keeps_auth_disabled_identity_exception_narrow(
    job_database, monkeypatch, owner, stored, expected,
):
    monkeypatch.setenv("AUTH_ENABLED", "false")
    options = {"endpoint": endpoint_identity(URL), "model": "m"}
    if stored != "missing":
        options[RESEARCH_ACCOUNT_ID] = {
            "null": None,
            "malformed": "not-an-account-uuid",
            "valid": ADA_REPORT_ID,
        }[stored]
    store = JobStore()
    job, _created = store.start(
        RESEARCH_KIND, Caller(owner, CallerKind.APP),
        JobInput("q", options=options), subject="rp-local-events",
    )
    claim = store.claim(job, "r")
    store.renew(claim, events=[{"phase": "planning", "query": "local"}])
    handler = rh.ResearchHandler.__new__(rh.ResearchHandler)
    handler.__dict__["_job_store"] = store

    result = handler.events_after("rp-local-events", 0, owner, "")

    assert (result is not None) is expected
    if expected:
        assert result["events"] == [{"number": 1, "phase": "planning", "query": "local"}]


_FENCE_ACCOUNT = "0ce7b7d8-285e-4e51-a1b0-8f1e2c21db1c"
_FENCE_OTHER = "6ba7b810-9dad-11d1-80b4-00c04fd430c8"
_FENCE_KEY = "research_account_id"


def _fence_hex(number):
    return f"{number:032x}"


def _fence_plant(
    db, *, job_id, task_id, phase="succeeded", kind="research", owner="ada",
    subject="rp-fence", account_id=_FENCE_ACCOUNT, include_account=True, new_task=True,
):
    options = {_FENCE_KEY: account_id} if include_account else {}
    if new_task:
        db.add(database.ExecutionTask(
            id=task_id, owner=owner, kind=kind, subject=subject, objective="q"))
        db.flush()
    db.add(database.ExecutionJob(
        id=job_id, task_id=task_id, owner=owner, kind=kind, kind_version=1,
        subject=subject, caller={"kind": "app", "permissions": []}, caller_kind="app",
        input=JobInput("q", options=options).to_dict(), input_hash="x",
        phase=phase, claim_number=0,
    ))
    db.flush()


def _fence_exists(factory, model, row_id):
    with factory() as db:
        return db.get(model, row_id) is not None


def test_store_fence_rejects_bad_ids_before_the_transaction(job_database, monkeypatch):
    job_id, task_id = _fence_hex(1), _fence_hex(2)
    with job_database() as db:
        assert db.connection().exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
        _fence_plant(db, job_id=job_id, task_id=task_id)
        db.commit()
    store = JobStore()

    def swept(*args, **kwargs):
        raise AssertionError("empty tasks were swept")

    monkeypatch.setattr(JobStore, "_drop_empty_tasks", staticmethod(swept))
    hex_account = _FENCE_ACCOUNT.replace("-", "")
    refused = (
        lambda: store.delete_named_finished_research([], _FENCE_ACCOUNT),
        lambda: store.delete_named_finished_research([job_id, job_id], _FENCE_ACCOUNT),
        lambda: store.delete_named_finished_research(["rp-1"], _FENCE_ACCOUNT),
        lambda: store.delete_named_finished_research([job_id], ""),
        lambda: store.delete_named_finished_research([job_id], hex_account),
        lambda: store.delete_named_finished_research([job_id], _FENCE_ACCOUNT.upper()),
    )
    for call in refused:
        with pytest.raises(ExecutionError) as caught:
            call()
        assert caught.value.code is ErrorCode.INVALID_REQUEST
        assert _fence_exists(job_database, database.ExecutionJob, job_id)


def test_store_fence_rolls_back_when_any_named_id_does_not_match(job_database):
    good, running, missing = _fence_hex(11), _fence_hex(12), _fence_hex(13)
    legacy, other_kind, mismatch = _fence_hex(16), _fence_hex(18), _fence_hex(20)
    with job_database() as db:
        _fence_plant(db, job_id=good, task_id=_fence_hex(14))
        _fence_plant(db, job_id=running, task_id=_fence_hex(15), phase="running")
        _fence_plant(db, job_id=legacy, task_id=_fence_hex(17), include_account=False)
        _fence_plant(db, job_id=other_kind, task_id=_fence_hex(19), kind="mail")
        _fence_plant(db, job_id=mismatch, task_id=_fence_hex(21), account_id=_FENCE_OTHER)
        db.commit()
    store = JobStore()
    for ids in ([good, running], [good, missing], [legacy], [other_kind], [mismatch], [good, legacy]):
        with pytest.raises(ExecutionError) as caught:
            store.delete_named_finished_research(ids, _FENCE_ACCOUNT)
        assert caught.value.code is ErrorCode.INVALID_REQUEST
    with job_database() as db:
        assert db.query(database.ExecutionJob).count() == 5
        assert db.get(database.ExecutionJob, good).phase == "succeeded"


def test_store_fence_deletes_only_the_named_finished_rows(job_database, monkeypatch):
    def swept(*args, **kwargs):
        raise AssertionError("empty tasks were swept")

    monkeypatch.setattr(JobStore, "_drop_empty_tasks", staticmethod(swept))
    first, second, unnamed, other = _fence_hex(31), _fence_hex(32), _fence_hex(33), _fence_hex(34)
    empty_task = _fence_hex(39)
    with job_database() as db:
        _fence_plant(db, job_id=first, task_id=_fence_hex(35), subject="rp-one", owner="bob")
        _fence_plant(db, job_id=second, task_id=_fence_hex(36), subject="rp-two", phase="failed")
        _fence_plant(db, job_id=unnamed, task_id=_fence_hex(37), subject="rp-unnamed")
        _fence_plant(db, job_id=other, task_id=_fence_hex(38), account_id=_FENCE_OTHER)
        db.add(database.ExecutionEvent(job_id=first, number=1, data={"phase": "done"}))
        db.add(database.ExecutionAttempt(job_id=first, number=1, runner="r", phase="succeeded"))
        db.add(database.ExecutionTask(
            id=empty_task, owner="ada", kind="research", subject="other-empty", objective="q"))
        db.commit()
    assert JobStore().delete_named_finished_research([second, first], _FENCE_ACCOUNT) is None
    with job_database() as db:
        assert db.get(database.ExecutionJob, first) is None
        assert db.get(database.ExecutionJob, second) is None
        assert db.get(database.ExecutionTask, _fence_hex(35)) is None
        assert db.get(database.ExecutionTask, _fence_hex(36)) is None
        assert db.query(database.ExecutionEvent).count() == 0
        assert db.query(database.ExecutionAttempt).count() == 0
        assert db.get(database.ExecutionJob, unnamed) is not None
        assert db.get(database.ExecutionJob, other) is not None
        assert db.get(database.ExecutionTask, empty_task) is not None


def test_store_fence_keeps_a_task_another_row_still_needs(job_database):
    shared, gone, stays = _fence_hex(41), _fence_hex(42), _fence_hex(43)
    artifact_task, artifact_job = _fence_hex(44), _fence_hex(45)
    owned_task, owned_job = _fence_hex(46), _fence_hex(47)
    with job_database() as db:
        _fence_plant(db, job_id=gone, task_id=shared, subject="rp-shared")
        _fence_plant(db, job_id=stays, task_id=shared, subject="rp-shared", new_task=False, phase="cancelled")
        _fence_plant(db, job_id=artifact_job, task_id=artifact_task, subject="rp-artifact")
        db.add(database.ExecutionArtifact(
            id=_fence_hex(48), task_id=artifact_task, job_id=None, owner="ada", kind="report",
            media_type="application/json", size=1, sha256="a" * 64, location="keep"))
        _fence_plant(db, job_id=owned_job, task_id=owned_task, subject="rp-owned", phase="skipped")
        db.add(database.ExecutionArtifact(
            id=_fence_hex(49), task_id=owned_task, job_id=owned_job, owner="ada", kind="report",
            media_type="application/json", size=1, sha256="b" * 64, location="drop"))
        db.commit()
    store = JobStore()
    store.delete_named_finished_research([gone], _FENCE_ACCOUNT)
    store.delete_named_finished_research([artifact_job], _FENCE_ACCOUNT)
    store.delete_named_finished_research([owned_job], _FENCE_ACCOUNT)
    with job_database() as db:
        assert db.get(database.ExecutionJob, gone) is None
        assert db.get(database.ExecutionJob, stays) is not None
        assert db.get(database.ExecutionTask, shared) is not None
        assert db.get(database.ExecutionJob, artifact_job) is None
        assert db.get(database.ExecutionArtifact, _fence_hex(48)) is not None
        assert db.get(database.ExecutionTask, artifact_task) is not None
        assert db.get(database.ExecutionJob, owned_job) is None
        assert db.get(database.ExecutionArtifact, _fence_hex(49)) is None
        assert db.get(database.ExecutionTask, owned_task) is None


def test_store_fence_accepts_every_finished_phase_and_refuses_the_others(job_database):
    store = JobStore()
    finished = ("succeeded", "failed", "cancelled", "interrupted", "skipped")
    for number, phase in enumerate(finished, start=50):
        job_id, task_id = _fence_hex(number), _fence_hex(number + 30)
        with job_database() as db:
            _fence_plant(db, job_id=job_id, task_id=task_id, phase=phase, subject=f"rp-{phase}")
            db.commit()
        assert store.delete_named_finished_research([job_id], _FENCE_ACCOUNT) is None
        assert not _fence_exists(job_database, database.ExecutionJob, job_id)
        assert not _fence_exists(job_database, database.ExecutionTask, task_id)
    for number, phase in enumerate(("queued", "running", "waiting_permission", "unknown"), start=90):
        job_id, task_id = _fence_hex(number), _fence_hex(number + 30)
        with job_database() as db:
            _fence_plant(db, job_id=job_id, task_id=task_id, phase=phase, subject=f"rp-{phase}")
            db.commit()
        with pytest.raises(ExecutionError) as caught:
            store.delete_named_finished_research([job_id], _FENCE_ACCOUNT)
        assert caught.value.code is ErrorCode.INVALID_REQUEST
        assert _fence_exists(job_database, database.ExecutionJob, job_id)


def test_store_fence_does_not_change_forget(job_database):
    from src.research_jobs import forget_research

    finished, running = _fence_hex(81), _fence_hex(82)
    with job_database() as db:
        _fence_plant(db, job_id=finished, task_id=_fence_hex(83), subject="rp-forget", include_account=False)
        _fence_plant(db, job_id=running, task_id=_fence_hex(84), subject="rp-forget", phase="running", include_account=False)
        db.commit()
    with pytest.raises(ExecutionError):
        JobStore().delete_named_finished_research([finished], _FENCE_ACCOUNT)
    assert _fence_exists(job_database, database.ExecutionJob, finished)
    assert JobStore().forget("research", "rp-forget", Caller("ada", CallerKind.APP)) == 1
    assert not _fence_exists(job_database, database.ExecutionJob, finished)
    assert _fence_exists(job_database, database.ExecutionJob, running)
    forget_research("rp-forget", "ada")
    assert _fence_exists(job_database, database.ExecutionJob, running)



def test_research_identity_matches_keeps_the_absent_key_exception_narrow(monkeypatch):
    account = "0ce7b7d8-285e-4e51-a1b0-8f1e2c21db1c"
    monkeypatch.setenv("AUTH_ENABLED", "true")
    assert research_identity_matches("ada", account, account)
    for stored in (None, "", "not-a-uuid", account.replace("-", ""), account.upper()):
        assert not research_identity_matches("ada", stored, account)
    monkeypatch.setenv("AUTH_ENABLED", " FALSE ")
    monkeypatch.setenv("LOCALHOST_BYPASS", "true")
    for owner in ("", "   ", None):
        assert research_identity_matches(owner, None, "")
    for stored in ("", "not-a-uuid", account):
        assert not research_identity_matches("", stored, "")
    for owner in ("ada", "__odysseus_local__", "internal-tool", "api", "demo", "system"):
        assert not research_identity_matches(owner, None, "")
    monkeypatch.setenv("AUTH_ENABLED", "true")
    for owner in ("", "   ", None, "__odysseus_local__", "ada"):
        assert not research_identity_matches(owner, None, "")


ADA_REPORT_ID = "0ce7b7d8-285e-4e51-a1b0-8f1e2c21db1c"
BOB_REPORT_ID = "6ba7b810-9dad-11d1-80b4-00c04fd430c8"
_REPORT_STAMP = 7.0


def _report_manager():
    manager = SimpleNamespace(is_configured=True)

    def stamp(owner):
        return _REPORT_STAMP if owner in {"ada", "bob"} else None

    def signed_in(username, created=None):
        if created != _REPORT_STAMP:
            return None
        if username == "ada":
            return ADA_REPORT_ID
        if username == "bob":
            return BOB_REPORT_ID
        return None

    manager.get_user_created_stamp = stamp
    manager.signed_in_account_id = signed_in
    return manager


def _report_authority(owner, stamp=_REPORT_STAMP):
    from dataclasses import replace
    from src.agent_runtime.authority import RequestAuthority

    created = None if stamp is None else float(stamp)
    return replace(RequestAuthority.empty(owner=owner), owner_created=created)


def _save_report(directory, stem, **fields):
    import json
    from pathlib import Path

    path = Path(directory) / f"{stem}.json"
    path.write_text(json.dumps(fields), encoding="utf-8")
    return path


def _bind_reports(monkeypatch, directory):
    monkeypatch.setattr("src.tools.research.DEEP_RESEARCH_DIR", str(directory))
    monkeypatch.setattr("core.auth.get_auth_manager", lambda: _report_manager())


async def test_manage_research_reads_only_the_admitted_account(tmp_path, monkeypatch):
    import json
    from src.agent_runtime.authority import bind_request_authority
    from src.tools.research import do_manage_research

    _bind_reports(monkeypatch, tmp_path)
    _save_report(tmp_path, "ada-report", owner="ada", query="ada question", result="ada body",
                 **{RESEARCH_ACCOUNT_ID: ADA_REPORT_ID})
    _save_report(tmp_path, "bob-report", owner="bob", query="bob question", result="bob body",
                 **{RESEARCH_ACCOUNT_ID: BOB_REPORT_ID})
    _save_report(tmp_path, "missing-report", owner="ada", query="missing question", result="missing body")
    _save_report(tmp_path, "bad-report", owner="ada", query="bad question", result="bad body",
                 **{RESEARCH_ACCOUNT_ID: "not-a-uuid"})
    _save_report(tmp_path, "null-report", owner="ada", query="null question", result="null body",
                 **{RESEARCH_ACCOUNT_ID: None})
    calls = []
    monkeypatch.setattr("src.research_jobs.forget_research", lambda *args, **kwargs: calls.append(args))

    def locked(*_args, **_kwargs):
        raise AssertionError("research tool took the lifecycle lock")

    monkeypatch.setattr("core.account_lifecycle.owner_lifecycle", locked)
    with bind_request_authority(_report_authority("Ada")):
        listed = await do_manage_research(json.dumps({
            "action": "list", "owner": "bob",
        }), owner="Ada")
        ada = await do_manage_research(json.dumps({"action": "read", "id": "ada-report"}), owner="ada")
        bob = await do_manage_research(json.dumps({"action": "read", "id": "bob-report"}), owner="ada")
        missing = await do_manage_research(json.dumps({"action": "read", "id": "missing-report"}), owner="ada")
        malformed = await do_manage_research(json.dumps({"action": "read", "id": "bad-report"}), owner="ada")
        present_null = await do_manage_research(json.dumps({"action": "read", "id": "null-report"}), owner="ada")
        deleted = await do_manage_research(json.dumps({"action": "delete", "id": "ada-report"}), owner="ada")
    assert "ada question" in listed["output"]
    assert "bob question" not in listed["output"]
    assert "missing question" not in listed["output"]
    assert "bad question" not in listed["output"]
    assert "null question" not in listed["output"]
    assert "ada body" in ada["output"]
    assert bob.get("error") == "Research 'bob-report' not found."
    assert "bob body" not in bob.get("output", "")
    assert "not found" in missing["error"]
    assert "not found" in malformed["error"]
    assert present_null.get("error") == "Research 'null-report' not found."
    assert "null body" not in present_null.get("output", "")
    assert deleted["error"] == "Research delete is not available."
    assert (tmp_path / "ada-report.json").exists()
    assert (tmp_path / "bob-report.json").exists()
    assert (tmp_path / "null-report.json").exists()
    assert calls == []


async def test_manage_research_rejects_missing_or_mismatched_authority(tmp_path, monkeypatch):
    import json
    from src.agent_runtime.authority import bind_request_authority
    from src.tools.research import do_manage_research

    _bind_reports(monkeypatch, tmp_path)
    _save_report(tmp_path, "ada-report", owner="ada", query="ada question", result="ada body",
                 **{RESEARCH_ACCOUNT_ID: ADA_REPORT_ID})
    missing = await do_manage_research(json.dumps({"action": "list"}), owner="ada")
    with bind_request_authority(_report_authority("bob")):
        mismatched = await do_manage_research(json.dumps({"action": "read", "id": "ada-report"}), owner="ada")
    with bind_request_authority(_report_authority("ada", stamp=1.0)):
        stale = await do_manage_research(json.dumps({"action": "list"}), owner="ada")
    monkeypatch.setattr(
        "core.auth.get_auth_manager",
        lambda: SimpleNamespace(
            is_configured=True,
            get_user_created_stamp=lambda owner: _REPORT_STAMP,
            signed_in_account_id=lambda username, created=None: None,
        ),
    )
    with bind_request_authority(_report_authority("ada")):
        unresolved = await do_manage_research(json.dumps({"action": "list"}), owner="ada")
    for result in (missing, mismatched, stale, unresolved):
        assert result["error"] == "Research is not available for this account."
        assert "ada body" not in result.get("output", "")
        assert "ada question" not in result.get("output", "")


async def test_manage_research_auth_disabled_reads_only_absent_uuid_empty_owner(tmp_path, monkeypatch):
    import json
    from src.agent_runtime.authority import bind_request_authority
    from src.tools.research import do_manage_research

    monkeypatch.setenv("AUTH_ENABLED", "false")
    _bind_reports(monkeypatch, tmp_path)
    _save_report(tmp_path, "local-report", owner="   ", query="local question", result="local body")
    _save_report(tmp_path, "named-report", owner="ada", query="named question", result="named body")
    _save_report(tmp_path, "sentinel-report", owner="__odysseus_local__", query="sentinel question")
    _save_report(tmp_path, "uuid-report", owner="", query="uuid question", result="uuid body",
                 **{RESEARCH_ACCOUNT_ID: ADA_REPORT_ID})
    _save_report(tmp_path, "blank-uuid", owner="", query="blank question",
                 **{RESEARCH_ACCOUNT_ID: ""})
    _save_report(tmp_path, "null-report", owner="", query="null question", result="null body",
                 **{RESEARCH_ACCOUNT_ID: None})
    with bind_request_authority(_report_authority("", stamp=None)):
        listed = await do_manage_research(json.dumps({"action": "list"}), owner="")
        local = await do_manage_research(json.dumps({"action": "read", "id": "local-report"}), owner=None)
        named = await do_manage_research(json.dumps({"action": "read", "id": "named-report"}), owner="")
        present = await do_manage_research(json.dumps({"action": "read", "id": "uuid-report"}), owner="")
        blank = await do_manage_research(json.dumps({"action": "read", "id": "blank-uuid"}), owner="")
        present_null = await do_manage_research(json.dumps({"action": "read", "id": "null-report"}), owner="")
        deleted = await do_manage_research(json.dumps({"action": "delete", "id": "local-report"}), owner="")
    assert "local question" in listed["output"]
    assert "named question" not in listed["output"]
    assert "sentinel question" not in listed["output"]
    assert "uuid question" not in listed["output"]
    assert "blank question" not in listed["output"]
    assert "null question" not in listed["output"]
    assert "local body" in local["output"]
    assert "not found" in named["error"]
    assert "not found" in present["error"]
    assert "not found" in blank["error"]
    assert present_null.get("error") == "Research 'null-report' not found."
    assert "null body" not in present_null.get("output", "")
    assert deleted["error"] == "Research delete is not available."
    assert (tmp_path / "local-report.json").exists()
    assert (tmp_path / "null-report.json").exists()
    with bind_request_authority(_report_authority("ada")):
        named_caller = await do_manage_research(json.dumps({"action": "list"}), owner="ada")
    assert named_caller["error"] == "Research is not available for this account."


def _ada_account(tmp_path, monkeypatch):
    from core import auth

    manager = auth.AuthManager(str(tmp_path / "auth.json"))
    assert manager.setup("admin", "AdminPass12345!")
    assert manager.create_user("ada", "AdaPass12345!")
    generation = manager.get_user_created_stamp("ada")
    account_id = manager.signed_in_account_id("ada", generation)
    monkeypatch.setattr(auth, "get_auth_manager", lambda: manager)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    return manager, generation, account_id


def _stamped_job(account_id, subject="rp-1", *, finish=True):
    job = JobStore().start(
        RESEARCH_KIND,
        Caller("ada", CallerKind.APP),
        JobInput("q", options={
            "endpoint": endpoint_identity(URL),
            "model": "m",
            RESEARCH_ACCOUNT_ID: account_id,
        }),
        subject=subject,
    )[0]
    if finish:
        JobStore().finish(JobStore().claim(job, "r"), RunPhase.SUCCEEDED)
    return job


def _delete_app(tmp_path, monkeypatch, generation, manager):
    from routes.research import research_routes

    monkeypatch.setattr(rh, "RESEARCH_DATA_DIR", tmp_path)
    monkeypatch.setattr(research_routes, "DEEP_RESEARCH_DIR", str(tmp_path))
    handler = rh.ResearchHandler.__new__(rh.ResearchHandler)
    handler._active_tasks = {}
    app = FastAPI()
    app.state.auth_manager = manager

    @app.middleware("http")
    async def identify(request, call_next):
        request.state.current_user = "ada"
        request.state.owner_created = generation
        request.state.api_token = False
        return await call_next(request)

    app.include_router(research_routes.setup_research_routes(handler))
    return TestClient(app), handler


def test_deleting_a_stamped_report_deletes_its_named_jobs(job_database, tmp_path, monkeypatch):
    manager, generation, account_id = _ada_account(tmp_path, monkeypatch)
    _stamped_job(account_id)
    (tmp_path / "rp-1.json").write_text(
        '{"owner": "renamed", "query": "q", "research_account_id": "%s"}' % account_id,
        encoding="utf-8",
    )

    def refused(*args, **kwargs):
        raise AssertionError("username forget is not the research delete path")

    monkeypatch.setattr("src.research_jobs.forget_research", refused)
    client, _handler = _delete_app(tmp_path, monkeypatch, generation, manager)
    assert client.delete("/api/research/rp-1").json() == {"deleted": True}
    assert not (tmp_path / "rp-1.json").exists()
    with job_database() as db:
        assert db.query(database.ExecutionJob).count() == db.query(database.ExecutionTask).count() == 0


def test_delete_keeps_a_report_another_job_still_needs(job_database, tmp_path, monkeypatch):
    manager, generation, account_id = _ada_account(tmp_path, monkeypatch)
    _stamped_job(account_id)
    _stamped_job(account_id, finish=False)
    (tmp_path / "rp-1.json").write_text(
        '{"owner": "ada", "research_account_id": "%s"}' % account_id, encoding="utf-8")
    client, _handler = _delete_app(tmp_path, monkeypatch, generation, manager)
    assert client.delete("/api/research/rp-1").json() == {"deleted": False}
    assert (tmp_path / "rp-1.json").exists()
    with job_database() as db:
        assert db.query(database.ExecutionJob).count() == 2


def test_report_start_artifact_adoption_serializes_with_delete(
    job_database, tmp_path, monkeypatch,
):
    import threading
    from contextlib import contextmanager
    from core import account_operations
    from core.account_lifecycle import LifecycleBusy, owner_lifecycle

    manager, generation, account_id = _ada_account(tmp_path, monkeypatch)
    report_path = _save_report(
        tmp_path, "rp-start-race", owner="ada", query="prior", result="prior report",
        **{RESEARCH_ACCOUNT_ID: account_id},
    )
    client, handler = _delete_app(tmp_path, monkeypatch, generation, manager)
    handler._legacy_engine = None
    monkeypatch.setattr(handler, "_claim", lambda *_args, **_kwargs: None)

    adoption_entered, release_adoption, delete_guard_entered, delete_done = (
        threading.Event() for _ in range(4)
    )
    actual_prior = handler._prior_artifact

    def pause_before_adoption(session_id, owner, active_account_id=None):
        adoption_entered.set()
        assert release_adoption.wait(5)
        return actual_prior(session_id, owner, active_account_id)

    handler._prior_artifact = pause_before_adoption
    actual_guard = account_operations.account_lifecycle
    guard_entries = 0
    guard_entries_lock = threading.Lock()

    @contextmanager
    def observed_guard(owner, active_generation):
        nonlocal guard_entries
        with guard_entries_lock:
            guard_entries += 1
            if guard_entries == 2:
                delete_guard_entered.set()
        with actual_guard(owner, active_generation):
            yield

    monkeypatch.setattr(account_operations, "account_lifecycle", observed_guard)
    from routes.research import research_routes
    monkeypatch.setattr(research_routes, "account_lifecycle", observed_guard)

    result = {}

    def start():
        result["started"] = handler.start_research(
            "rp-start-race", "continue", URL, "m", owner="ada",
            prior_report="prior report", account_id=account_id,
            owner_created=generation,
        )

    start_thread = threading.Thread(target=start)
    start_thread.start()
    try:
        assert adoption_entered.wait(5)

        def delete():
            result["delete_response"] = client.delete("/api/research/rp-start-race")
            delete_done.set()

        delete_thread = threading.Thread(target=delete)
        delete_thread.start()
        assert delete_guard_entered.wait(5)
        assert not delete_done.wait(0.05)
    finally:
        release_adoption.set()
        start_thread.join(10)
        if "delete_thread" in locals():
            delete_thread.join(10)

    assert not start_thread.is_alive()
    assert "started" in result
    assert "delete_response" in result
    assert result["delete_response"].json() == {"deleted": False}
    assert report_path.exists()
    job = JobStore().latest(RESEARCH_KIND.name, "rp-start-race", Caller("ada", CallerKind.APP))
    assert job is not None and len(job.input.inputs) == 1


def test_delete_refuses_a_report_whose_account_does_not_match(job_database, tmp_path, monkeypatch):
    manager, generation, account_id = _ada_account(tmp_path, monkeypatch)
    _stamped_job(account_id)
    (tmp_path / "rp-1.json").write_text(
        '{"owner": "ada", "research_account_id": "%s"}' % BOB_REPORT_ID, encoding="utf-8")
    client, _handler = _delete_app(tmp_path, monkeypatch, generation, manager)
    assert client.delete("/api/research/rp-1").status_code == 404
    assert (tmp_path / "rp-1.json").exists()
    with job_database() as db:
        assert db.query(database.ExecutionJob).count() == 1


def test_report_detachment_linearizes_before_account_deletion(job_database, tmp_path, monkeypatch):
    import threading
    from routes.research import research_routes

    manager, generation, account_id = _ada_account(tmp_path, monkeypatch)
    report_path = tmp_path / "rp-1.json"
    report_path.write_text(
        '{"owner":"ada","research_account_id":"%s"}' % account_id,
        encoding="utf-8",
    )
    client, _handler = _delete_app(tmp_path, monkeypatch, generation, manager)
    detached, release, deleting, deleted = (threading.Event() for _ in range(4))
    original_replace = research_routes.os.replace

    def pause_after_detachment(source, target):
        original_replace(source, target)
        detached.set()
        assert release.wait(10)

    monkeypatch.setattr(research_routes.os, "replace", pause_after_detachment)
    result = {}
    reader = threading.Thread(target=lambda: result.setdefault(
        "response", client.delete("/api/research/rp-1")))

    def delete_account():
        deleting.set()
        result["deleted"] = manager.delete_user("ada", "admin")
        deleted.set()

    deleter = threading.Thread(target=delete_account)
    reader.start()
    try:
        assert detached.wait(5), "report was not detached under the account guard"
        deleter.start()
        assert deleting.wait(5)
        assert not deleted.wait(0.2), "account deletion passed the guarded detachment"
    finally:
        release.set()
        reader.join(10)
        if deleter.ident:
            deleter.join(10)
    assert not reader.is_alive() and not deleter.is_alive()
    assert result["response"].json() == {"deleted": True}
    assert result["deleted"] is True
    assert not report_path.exists()


def test_stale_delete_cannot_detach_recreated_accounts_report(job_database, tmp_path, monkeypatch):
    from routes.research import research_routes

    manager, old_generation, _old_id = _ada_account(tmp_path, monkeypatch)
    report_path = tmp_path / "rp-1.json"
    report_path.write_text(
        '{"owner":"ada","research_account_id":"%s"}' % _old_id,
        encoding="utf-8",
    )
    stale_client, _handler = _delete_app(tmp_path, monkeypatch, old_generation, manager)
    assert manager.delete_user("ada", "admin")
    assert manager.finish_delete_user("ada")
    assert manager.create_user("ada", "NewAdaPass12345!")
    new_generation = manager.get_user_created_stamp("ada")
    new_id = manager.signed_in_account_id("ada", new_generation)
    assert new_generation != old_generation
    report_path.write_text(
        '{"owner":"ada","research_account_id":"%s","query":"new report"}' % new_id,
        encoding="utf-8",
    )
    replacements = []
    monkeypatch.setattr(
        research_routes.os, "replace",
        lambda source, target: replacements.append((source, target)),
    )

    response = stale_client.delete("/api/research/rp-1")

    assert response.status_code == 404
    assert replacements == []
    assert json.loads(report_path.read_text(encoding="utf-8"))["research_account_id"] == new_id


def test_report_cleanup_cannot_unlink_a_replacement_at_the_live_path(
    job_database, tmp_path, monkeypatch,
):
    from routes.research import research_routes

    manager, generation, account_id = _ada_account(tmp_path, monkeypatch)
    report_path = tmp_path / "rp-1.json"
    report_path.write_text(
        '{"owner":"ada","research_account_id":"%s"}' % account_id,
        encoding="utf-8",
    )
    client, _handler = _delete_app(tmp_path, monkeypatch, generation, manager)
    original_unlink = Path.unlink
    replacements = []

    def replace_before_tombstone_cleanup(path, *args, **kwargs):
        if path != report_path and path.name.endswith(".tombstone"):
            report_path.write_text(
                '{"owner":"ada","research_account_id":"%s","query":"replacement"}'
                % BOB_REPORT_ID,
                encoding="utf-8",
            )
            replacements.append(path)
        return original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", replace_before_tombstone_cleanup)
    response = client.delete("/api/research/rp-1")

    assert response.json() == {"deleted": True}
    assert len(replacements) == 1
    assert report_path.exists()
    assert json.loads(report_path.read_text(encoding="utf-8"))["query"] == "replacement"
    assert not replacements[0].exists()


def test_report_delete_fails_closed_when_atomic_detachment_fails(
    job_database, tmp_path, monkeypatch,
):
    from routes.research import research_routes

    manager, generation, account_id = _ada_account(tmp_path, monkeypatch)
    report_path = tmp_path / "rp-1.json"
    report_path.write_text(
        '{"owner":"ada","research_account_id":"%s"}' % account_id,
        encoding="utf-8",
    )
    client, _handler = _delete_app(tmp_path, monkeypatch, generation, manager)

    def fail_replace(_source, _target):
        raise OSError("rename refused")

    monkeypatch.setattr(research_routes.os, "replace", fail_replace)
    response = client.delete("/api/research/rp-1")

    assert response.json() == {"deleted": False}
    assert report_path.exists()
    assert list(tmp_path.glob(".*.tombstone")) == []


def test_report_detachment_does_not_overwrite_an_existing_tombstone_name(
    job_database, tmp_path, monkeypatch,
):
    from types import SimpleNamespace
    from routes.research import research_routes

    manager, generation, account_id = _ada_account(tmp_path, monkeypatch)
    report_path = tmp_path / "rp-1.json"
    report_path.write_text(
        '{"owner":"ada","research_account_id":"%s"}' % account_id,
        encoding="utf-8",
    )
    occupied = tmp_path / ".rp-1.json.occupied.tombstone"
    occupied.write_text("keep existing tombstone", encoding="utf-8")
    client, _handler = _delete_app(tmp_path, monkeypatch, generation, manager)
    ids = iter(("occupied", "fresh"))
    monkeypatch.setattr(
        research_routes.uuid, "uuid4", lambda: SimpleNamespace(hex=next(ids)),
    )

    response = client.delete("/api/research/rp-1")

    assert response.json() == {"deleted": True}
    assert not report_path.exists()
    assert occupied.read_text(encoding="utf-8") == "keep existing tombstone"
    assert not (tmp_path / ".rp-1.json.fresh.tombstone").exists()


def test_report_delete_reports_tombstone_cleanup_failure(
    job_database, tmp_path, monkeypatch, caplog,
):
    from routes.research import research_routes

    manager, generation, account_id = _ada_account(tmp_path, monkeypatch)
    report_path = tmp_path / "rp-1.json"
    report_path.write_text(
        '{"owner":"ada","research_account_id":"%s"}' % account_id,
        encoding="utf-8",
    )
    client, _handler = _delete_app(tmp_path, monkeypatch, generation, manager)
    original_unlink = Path.unlink
    tombstones = []

    def fail_tombstone_cleanup(path, *args, **kwargs):
        if path.name.endswith(".tombstone"):
            tombstones.append(path)
            raise OSError("cleanup refused")
        return original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_tombstone_cleanup)
    response = client.delete("/api/research/rp-1")

    assert response.json() == {"deleted": True}
    assert not report_path.exists()
    assert len(tombstones) == 1 and tombstones[0].exists()
    assert "tombstone cleanup failed" in caplog.text


def test_delete_keeps_report_referenced_by_task_level_artifact(
    job_database, tmp_path, monkeypatch,
):
    import asyncio
    import json
    from contextlib import nullcontext
    from routes.research import research_routes

    generation, account_id = 7.0, ADA_REPORT_ID
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setattr(research_routes, "DEEP_RESEARCH_DIR", str(tmp_path))
    monkeypatch.setattr(research_routes, "get_current_user", lambda request: request.state.current_user)
    monkeypatch.setattr(research_routes, "_auth_disabled", lambda: False)
    monkeypatch.setattr(
        research_routes, "admitted_research_account_id",
        lambda _user, stamp: account_id if stamp == generation else None,
    )
    monkeypatch.setattr(research_routes, "account_lifecycle", lambda *_args: nullcontext())

    async def run_inline(function, *args, **kwargs):
        return function(*args, **kwargs)

    monkeypatch.setattr(research_routes.asyncio, "to_thread", run_inline)
    report_path = tmp_path / "rp-1.json"
    report_path.write_text(
        json.dumps({"owner": "ada", "research_account_id": account_id}),
        encoding="utf-8",
    )
    task_id, artifact_id = _fence_hex(101), _fence_hex(102)
    with job_database() as db:
        db.add(database.ExecutionTask(
            id=task_id, owner="ada", kind=RESEARCH_KIND.name,
            subject="rp-1", objective="research report",
        ))
        db.flush()
        db.add(database.ExecutionArtifact(
            id=artifact_id, task_id=task_id, job_id=None, owner="ada",
            kind="research_report", media_type="application/json", size=1,
            sha256="a" * 64, location=report_path.name,
        ))
        db.commit()

    router = research_routes.setup_research_routes(SimpleNamespace(_active_tasks={}))
    route = next(
        route.endpoint for route in router.routes
        if getattr(route, "path", "") == "/api/research/{session_id}"
        and "DELETE" in getattr(route, "methods", set())
    )
    request = SimpleNamespace(state=SimpleNamespace(
        current_user="ada", owner_created=generation, api_token=False,
    ))
    assert asyncio.run(route(session_id="rp-1", request=request)) == {"deleted": False}
    assert report_path.exists()
    with job_database() as db:
        assert db.get(database.ExecutionArtifact, artifact_id) is not None
        assert db.get(database.ExecutionTask, task_id) is not None


def test_active_and_status_hide_stale_same_name_cache(tmp_path, monkeypatch):
    manager, generation, _account_id = _ada_account(tmp_path, monkeypatch)
    client, handler = _delete_app(tmp_path, monkeypatch, generation, manager)
    handler._active_tasks["rp-stale"] = {
        "owner": "ada",
        RESEARCH_ACCOUNT_ID: BOB_REPORT_ID,
        "status": rh.RESEARCH_STATUS_RUNNING,
        "query": "another account's private query",
        "progress": {"phase": "private"},
        "started_at": 1,
    }

    active = client.get("/api/research/active")
    status = client.get("/api/research/status/rp-stale")
    assert active.status_code == 200
    assert active.json() == {"active": []}
    assert status.status_code == 200
    assert status.json() == {"status": "none"}


def test_status_holds_account_lifecycle_guard_for_its_snapshot(tmp_path, monkeypatch):
    manager, generation, account_id = _ada_account(tmp_path, monkeypatch)
    client, handler = _delete_app(tmp_path, monkeypatch, generation, manager)
    handler._active_tasks["rp-current"] = {
        "owner": "ada", RESEARCH_ACCOUNT_ID: account_id,
        "status": rh.RESEARCH_STATUS_RUNNING, "query": "q", "progress": {},
    }
    entered, release, deleting, deleted = (threading.Event() for _ in range(4))

    def paused_status(_session_id):
        entered.set()
        assert release.wait(10)
        return {"status": rh.RESEARCH_STATUS_RUNNING, "progress": {}}

    handler.get_status = paused_status
    handler.get_source_state = lambda _sid: None
    handler.get_source_coverage = lambda _sid: None
    handler.get_navigation_trace = lambda _sid: None
    handler.get_action_trace = lambda _sid: None
    result = {}

    def read_status():
        result["response"] = client.get("/api/research/status/rp-current")

    def delete_account():
        deleting.set()
        result["deleted"] = manager.delete_user("ada", "admin")
        deleted.set()

    reader = threading.Thread(target=read_status)
    deleter = threading.Thread(target=delete_account)
    reader.start()
    try:
        assert entered.wait(5)
        deleter.start()
        assert deleting.wait(5)
        assert not deleted.wait(0.3)
    finally:
        release.set()
        reader.join(10)
        if deleter.ident:
            deleter.join(10)
    assert not reader.is_alive() and not deleter.is_alive()
    assert result["response"].status_code == 200
    assert result["response"].json()["status"] == rh.RESEARCH_STATUS_RUNNING
    assert result["deleted"] is True


@pytest.mark.parametrize("endpoint", ["result-peek", "spinoff"])
@pytest.mark.parametrize("source", ["memory", "disk"])
def test_report_snapshot_reads_are_inside_account_lifecycle_guard(
    tmp_path, monkeypatch, endpoint, source,
):
    import asyncio
    import json
    from contextlib import contextmanager
    from routes.research import research_routes

    account_id = ADA_REPORT_ID
    generation = 7.0
    guard_state = {"held": False}

    class FakeSession:
        endpoint_url = ""
        model = ""
        headers = {}

        def __init__(self):
            self.messages = []

        def add_message(self, message):
            self.messages.append(message)

    class FakeSessionManager:
        def __init__(self):
            self.created = None

        def get_session(self, _session_id):
            assert guard_state["held"]
            raise KeyError(_session_id)

        def create_session(self, **_kwargs):
            assert guard_state["held"]
            self.created = FakeSession()
            return self.created

        def save_sessions(self):
            assert guard_state["held"]
            pass

    session_manager = FakeSessionManager() if endpoint == "spinoff" else None
    handler = SimpleNamespace(_active_tasks={})
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setattr(research_routes, "DEEP_RESEARCH_DIR", str(tmp_path))
    monkeypatch.setattr(research_routes, "get_current_user", lambda request: request.state.current_user)
    monkeypatch.setattr(research_routes, "_auth_disabled", lambda: False)
    monkeypatch.setattr(
        research_routes, "admitted_research_account_id",
        lambda _user, stamp: account_id if stamp == generation else None,
    )

    async def run_inline(function, *args, **kwargs):
        return function(*args, **kwargs)

    monkeypatch.setattr(research_routes.asyncio, "to_thread", run_inline)

    @contextmanager
    def guarded_lifecycle(_owner, _generation):
        guard_state["held"] = True
        try:
            yield
        finally:
            guard_state["held"] = False

    monkeypatch.setattr(research_routes, "account_lifecycle", guarded_lifecycle)
    session_id = "rp-current"
    if source == "memory":
        handler._active_tasks[session_id] = {
            "owner": "ada", RESEARCH_ACCOUNT_ID: account_id,
            "status": rh.RESEARCH_STATUS_DONE,
        }

        def guarded_value(value):
            assert guard_state["held"]
            return value

        handler.get_result = lambda _sid: guarded_value("saved report")
        handler.get_sources = lambda _sid: guarded_value(["source"])
        handler.get_raw_findings = lambda _sid: guarded_value([])
        handler.get_analyzed_urls = lambda _sid: guarded_value([])
        handler.get_source_state = lambda _sid: guarded_value(None)
        handler.get_source_coverage = lambda _sid: guarded_value({})
        handler.get_navigation_trace = lambda _sid: guarded_value([])
        handler.get_action_trace = lambda _sid: guarded_value([])
        handler.get_unavailable_sources = lambda _sid: guarded_value([])
        handler.get_category = lambda _sid: guarded_value("")
        handler.get_mode = lambda _sid: guarded_value("")
    else:
        report_path = tmp_path / f"{session_id}.json"
        report_path.write_text(
            json.dumps({
                "owner": "ada", RESEARCH_ACCOUNT_ID: account_id,
                "result": "saved report", "sources": ["source"], "query": "saved query",
            }),
            encoding="utf-8",
        )
        from pathlib import Path
        original_read_text = Path.read_text

        def guarded_report_read(path, *args, **kwargs):
            if path == report_path:
                assert guard_state["held"]
            return original_read_text(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", guarded_report_read)
        handler.get_result = lambda _sid: None
        handler.get_sources = lambda _sid: []
    if endpoint == "spinoff":
        def resolve_with_guard(*_args, **_kwargs):
            assert guard_state["held"]
            return "http://endpoint/v1", "model", {}

        monkeypatch.setattr(
            "routes.research.research_routes.resolve_endpoint",
            resolve_with_guard,
        )

    router = research_routes.setup_research_routes(
        handler, session_manager=session_manager,
    )
    path = f"/api/research/{endpoint}/{{session_id}}"
    route = next(
        route.endpoint for route in router.routes
        if getattr(route, "path", "") == path
    )
    request = SimpleNamespace(state=SimpleNamespace(
        current_user="ada", owner_created=generation, api_token=False,
    ))
    response = asyncio.run(route(session_id=session_id, request=request))
    assert not guard_state["held"]
    if endpoint == "result-peek":
        assert response["result"] == "saved report"
    else:
        assert response["source_count"] == 1
        assert session_manager.created is not None


def test_spinoff_refuses_to_persist_snapshot_after_deletion_wins_gap(tmp_path, monkeypatch):
    import asyncio
    from contextlib import contextmanager
    from fastapi import HTTPException
    from routes.research import research_routes
    from starlette.requests import Request

    account_id, generation = ADA_REPORT_ID, 7.0
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setattr(research_routes, "DEEP_RESEARCH_DIR", str(tmp_path))
    monkeypatch.setattr(research_routes, "get_current_user", lambda request: request.state.current_user)
    monkeypatch.setattr(research_routes, "_auth_disabled", lambda: False)
    account_resolutions = []
    endpoint_resolutions = []
    def admitted_account(_user, stamp):
        account_resolutions.append(stamp)
        # Deletion completed after the report snapshot, so the stale request
        # generation no longer resolves to an active account on the second guard.
        return account_id if len(account_resolutions) == 1 and stamp == generation else None

    monkeypatch.setattr(research_routes, "admitted_research_account_id", admitted_account)

    @contextmanager
    def deletion_wins_before_second_guard(_owner, _generation):
        yield

    monkeypatch.setattr(research_routes, "account_lifecycle", deletion_wins_before_second_guard)

    async def run_inline(function, *args, **kwargs):
        return function(*args, **kwargs)

    monkeypatch.setattr(research_routes.asyncio, "to_thread", run_inline)
    handler = SimpleNamespace(
        _active_tasks={"rp-current": {
            "owner": "ada", RESEARCH_ACCOUNT_ID: account_id,
            "status": rh.RESEARCH_STATUS_DONE,
        }},
        get_result=lambda _sid: "private report",
        get_sources=lambda _sid: ["source"],
    )

    class FakeSessionManager:
        created = None

        def get_session(self, _session_id):
            raise KeyError(_session_id)

        def create_session(self, **_kwargs):
            self.created = object()
            return self.created

        def save_sessions(self):
            pass

    session_manager = FakeSessionManager()
    monkeypatch.setattr(
        "routes.research.research_routes.resolve_endpoint",
        lambda *_args, **_kwargs: endpoint_resolutions.append(True) or (
            "http://endpoint/v1", "model", {},
        ),
    )
    router = research_routes.setup_research_routes(handler, session_manager=session_manager)
    route = next(
        route.endpoint for route in router.routes
        if getattr(route, "path", "") == "/api/research/spinoff/{session_id}"
    )
    request = Request({
        "type": "http", "method": "POST", "path": "/api/research/spinoff/rp-current",
        "headers": [], "server": ("testserver", 80), "scheme": "http",
        "query_string": b"", "client": ("testclient", 123), "root_path": "",
    })
    request.state.current_user = "ada"
    request.state.owner_created = generation
    request.state.api_token = False
    with pytest.raises(HTTPException) as caught:
        asyncio.run(route(session_id="rp-current", request=request))
    assert caught.value.status_code == 404
    assert account_resolutions == [generation, generation]
    assert endpoint_resolutions == []
    assert session_manager.created is None


def test_start_research_stamps_only_a_canonical_account_id(job_database, monkeypatch, tmp_path):
    manager, generation, account_id = _ada_account(tmp_path, monkeypatch)
    monkeypatch.setattr(rh, "RESEARCH_DATA_DIR", tmp_path)
    handler = rh.ResearchHandler.__new__(rh.ResearchHandler)
    handler._active_tasks = {}
    handler._legacy_engine = None
    monkeypatch.setattr(handler, "_launch", lambda *args, **kwargs: None)
    handler.start_research(
        "rp-stamp", "q", URL, "m", owner="ada", account_id=account_id,
        owner_created=generation,
    )
    job = JobStore().latest(RESEARCH_KIND.name, "rp-stamp", Caller("ada", CallerKind.APP))
    assert job.input.options[RESEARCH_ACCOUNT_ID] == account_id
    report = handler._report_data({
        **handler._entry_for(job), "status": "done", "result": "body",
    })
    assert report[RESEARCH_ACCOUNT_ID] == account_id
    assert report["owner"] == "ada"

    # A same-name report from an earlier account generation is not adopted.
    _save_report(
        tmp_path, "rp-old-account", owner="ada", query="old query", result="old body",
        **{RESEARCH_ACCOUNT_ID: BOB_REPORT_ID},
    )
    handler.start_research(
        "rp-old-account", "continue", URL, "m", owner="ada", prior_report="old body",
        account_id=account_id, owner_created=generation,
    )
    old_report_job = JobStore().latest(
        RESEARCH_KIND.name, "rp-old-account", Caller("ada", CallerKind.APP),
    )
    assert old_report_job.input.inputs == ()

    handler.start_research("rp-plain", "q", URL, "m", owner="ada")
    plain = JobStore().latest(RESEARCH_KIND.name, "rp-plain", Caller("ada", CallerKind.APP))
    assert RESEARCH_ACCOUNT_ID not in plain.input.options
    plain_report = handler._report_data({
        **handler._entry_for(plain), "status": "done", "result": "body",
    })
    assert RESEARCH_ACCOUNT_ID not in plain_report
    with pytest.raises(ExecutionError) as refused:
        handler.start_research("rp-bad", "q", URL, "m", owner="ada", account_id="not-a-uuid")
    assert refused.value.code is ErrorCode.INVALID_REQUEST
    assert JobStore().latest(RESEARCH_KIND.name, "rp-bad", Caller("ada", CallerKind.APP)) is None


def test_start_research_refuses_a_stale_generation_before_adopting_report(
    job_database, monkeypatch, tmp_path,
):
    manager, generation, account_id = _ada_account(tmp_path, monkeypatch)
    monkeypatch.setattr(rh, "RESEARCH_DATA_DIR", tmp_path)
    _save_report(
        tmp_path, "rp-stale", owner="ada", query="prior", result="private",
        **{RESEARCH_ACCOUNT_ID: account_id},
    )
    handler = rh.ResearchHandler.__new__(rh.ResearchHandler)
    handler._active_tasks = {}
    handler._legacy_engine = None
    monkeypatch.setattr(handler, "_launch", lambda *args, **kwargs: None)
    manager.get_user_created_stamp = lambda _owner: generation + 1

    with pytest.raises(ExecutionError) as refused:
        handler.start_research(
            "rp-stale", "continue", URL, "m", owner="ada", prior_report="private",
            account_id=account_id, owner_created=generation,
        )
    assert refused.value.code is ErrorCode.NOT_ALLOWED
    assert JobStore().latest(RESEARCH_KIND.name, "rp-stale", Caller("ada", CallerKind.APP)) is None


def test_start_research_auth_disabled_requires_an_absent_uuid_for_prior_report(
    job_database, monkeypatch, tmp_path,
):
    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setattr(rh, "RESEARCH_DATA_DIR", tmp_path)
    handler = rh.ResearchHandler.__new__(rh.ResearchHandler)
    handler._active_tasks = {}
    handler._legacy_engine = None
    monkeypatch.setattr(handler, "_launch", lambda *args, **kwargs: None)

    _save_report(tmp_path, "rp-absent-id", owner="", query="local", result="local report")
    handler.start_research("rp-absent-id", "continue", URL, "m", prior_report="local report")
    absent = JobStore().latest(
        RESEARCH_KIND.name, "rp-absent-id", Caller("", CallerKind.APP),
    )
    assert len(absent.input.inputs) == 1

    for session_id, stored_id in (
        ("rp-null-id", None),
        ("rp-empty-id", ""),
        ("rp-malformed-id", "not-a-uuid"),
        ("rp-present-id", ADA_REPORT_ID),
    ):
        _save_report(
            tmp_path, session_id, owner="", query="local", result="local report",
            **{RESEARCH_ACCOUNT_ID: stored_id},
        )
        handler.start_research(session_id, "continue", URL, "m", prior_report="local report")
        job = JobStore().latest(RESEARCH_KIND.name, session_id, Caller("", CallerKind.APP))
        assert job.input.inputs == ()


def _spinoff_oauth_client(monkeypatch, manager, generation, account_id, resolve_endpoint):
    from routes.research import research_routes

    class Session:
        def __init__(self):
            self.headers = {}
            self.messages = []

        def add_message(self, message):
            self.messages.append(message)

    class SessionManager:
        def __init__(self):
            self.created = []

        def get_session(self, _session_id):
            raise KeyError(_session_id)

        def create_session(self, **kwargs):
            session = Session()
            self.created.append((kwargs, session))
            return session

        def save_sessions(self):
            pass

    handler = SimpleNamespace(
        _active_tasks={"rp-refresh": {
            "owner": "ada", RESEARCH_ACCOUNT_ID: account_id,
            "status": rh.RESEARCH_STATUS_DONE,
        }},
        get_result=lambda _sid: "saved report",
        get_sources=lambda _sid: [],
    )
    session_manager = SessionManager()
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setattr(research_routes, "get_current_user", lambda request: request.state.current_user)
    monkeypatch.setattr(research_routes, "_auth_disabled", lambda: False)
    monkeypatch.setattr(research_routes, "resolve_endpoint", resolve_endpoint)
    app = FastAPI()

    @app.middleware("http")
    async def identify(request, call_next):
        request.state.current_user = "ada"
        request.state.owner_created = generation
        request.state.api_token = False
        return await call_next(request)

    app.include_router(research_routes.setup_research_routes(handler, session_manager=session_manager))
    return TestClient(app), session_manager


def test_spinoff_oauth_refresh_serializes_same_owner_delete_but_not_other_owner(
    job_database, monkeypatch, tmp_path,
):
    from contextlib import contextmanager
    from core import account_operations
    from routes.research import research_routes

    manager, generation, account_id = _ada_account(tmp_path, monkeypatch)
    assert manager.create_user("bob", "BobPass12345!")
    bob_generation = manager.get_user_created_stamp("bob")
    refresh_entered = threading.Event()
    release_refresh = threading.Event()
    delete_started = threading.Event()
    delete_done = threading.Event()
    bob_done = threading.Event()
    guard_state = threading.local()
    real_guard = account_operations.account_lifecycle

    @contextmanager
    def observed_guard(owner, stamp):
        with real_guard(owner, stamp):
            guard_state.owner = owner
            try:
                yield
            finally:
                del guard_state.owner

    monkeypatch.setattr(research_routes, "account_lifecycle", observed_guard)
    endpoint = SimpleNamespace(
        base_url="https://chatgpt.com/backend-api/codex", api_key=None,
        provider_auth_id="auth-ada", cached_models='["gpt-5"]', hidden_models=None,
    )

    def refresh(_auth_id, owner=None):
        assert owner == "ada"
        assert getattr(guard_state, "owner", None) == owner
        refresh_entered.set()
        assert release_refresh.wait(10)
        return {"base_url": endpoint.base_url, "api_key": "mock-access-token"}

    monkeypatch.setattr("src.chatgpt_subscription.resolve_runtime_credentials", refresh)
    monkeypatch.setattr(
        research_routes, "resolve_endpoint",
        lambda _prefix, owner=None: research_routes._resolve_endpoint_runtime(
            endpoint, owner=owner, model="gpt-5",
        ),
    )
    client, sessions = _spinoff_oauth_client(
        monkeypatch, manager, generation, account_id, research_routes.resolve_endpoint,
    )
    results = {}

    def create_spinoff():
        results["response"] = client.post("/api/research/spinoff/rp-refresh")

    def delete_account():
        delete_started.set()
        results["deleted"] = manager.delete_user("ada", "admin")
        delete_done.set()

    def unrelated_owner_work():
        with account_operations.account_lifecycle("bob", bob_generation):
            assert manager.get_user_created_stamp("bob") == bob_generation
        bob_done.set()

    spinoff = threading.Thread(target=create_spinoff)
    deleter = threading.Thread(target=delete_account)
    unrelated = threading.Thread(target=unrelated_owner_work)
    spinoff.start()
    try:
        assert refresh_entered.wait(5)
        deleter.start()
        assert delete_started.wait(5)
        with pytest.raises(LifecycleBusy):
            with owner_lifecycle(manager.auth_path, "ada", blocking=False):
                pytest.fail("same-owner refresh did not hold its lifecycle lock")
        assert not delete_done.is_set(), "same-owner deletion passed an in-flight guarded refresh"
        unrelated.start()
        assert bob_done.wait(5), "one owner's refresh blocked unrelated-owner lifecycle work"
    finally:
        release_refresh.set()
        spinoff.join(10)
        if deleter.ident:
            deleter.join(10)
        if unrelated.ident:
            unrelated.join(10)

    assert not spinoff.is_alive() and not deleter.is_alive() and not unrelated.is_alive()
    assert results["response"].status_code == 200, results["response"].text
    assert results["deleted"] is True
    assert len(sessions.created) == 1


def test_spinoff_oauth_refresh_timeout_releases_account_lifecycle_guard(
    job_database, monkeypatch, tmp_path,
):
    from core import account_operations
    from routes.research import research_routes

    manager, generation, account_id = _ada_account(tmp_path, monkeypatch)
    endpoint = SimpleNamespace(
        base_url="https://chatgpt.com/backend-api/codex", api_key=None,
        provider_auth_id="auth-ada", cached_models='["gpt-5"]', hidden_models=None,
    )
    refresh_calls = []

    def timed_out(_auth_id, owner=None):
        assert owner == "ada"
        refresh_calls.append(owner)
        raise TimeoutError("mocked token refresh timeout")

    monkeypatch.setattr("src.chatgpt_subscription.resolve_runtime_credentials", timed_out)
    monkeypatch.setattr(
        research_routes, "resolve_endpoint",
        lambda _prefix, owner=None: research_routes._resolve_endpoint_runtime(
            endpoint, owner=owner, model="gpt-5",
        ),
    )
    client, sessions = _spinoff_oauth_client(
        monkeypatch, manager, generation, account_id, research_routes.resolve_endpoint,
    )

    response = client.post("/api/research/spinoff/rp-refresh")

    assert response.status_code == 400
    assert refresh_calls
    assert sessions.created == []
    with account_operations.account_lifecycle("ada", generation):
        assert manager.get_user_created_stamp("ada") == generation


@pytest.mark.asyncio
async def test_research_start_stamps_the_session_generation_not_the_body(tmp_path, monkeypatch):
    import httpx
    from routes.research import research_routes

    manager, generation, account_id = _ada_account(tmp_path, monkeypatch)
    monkeypatch.setattr(research_routes, "resolve_endpoint", lambda *args, **kwargs: ("http://m.test", "m", {}))
    monkeypatch.setattr("src.model_policy.require_model_allowed_for_owner", lambda *args, **kwargs: None)
    started = []

    class ResearchService:
        def start_research(self, **kwargs):
            started.append(kwargs)
            return {"session_id": kwargs["session_id"], "status": "running"}

    app = FastAPI()
    app.state.auth_manager = manager

    @app.middleware("http")
    async def identify(request, call_next):
        request.state.current_user = "ada"
        request.state.owner_created = generation
        request.state.api_token = False
        return await call_next(request)

    app.include_router(research_routes.setup_research_routes(ResearchService()))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        accepted = await client.post("/api/research/start", json={
            "query": "q", "research_account_id": BOB_REPORT_ID,
        })
        assert accepted.status_code == 200, accepted.text
        missing = await client.post("/api/research/start", json={"query": "q"})
    app_without_generation = FastAPI()
    app_without_generation.state.auth_manager = manager

    @app_without_generation.middleware("http")
    async def identify_without_generation(request, call_next):
        request.state.current_user = "ada"
        request.state.api_token = False
        return await call_next(request)

    app_without_generation.include_router(research_routes.setup_research_routes(ResearchService()))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_without_generation), base_url="http://t",
    ) as client:
        refused = await client.post("/api/research/start", json={
            "query": "q", "research_account_id": account_id,
        })
    assert missing.status_code == 200, missing.text
    assert refused.status_code == 404
    assert [item["account_id"] for item in started] == [account_id, account_id]
    assert BOB_REPORT_ID not in started[0]["account_id"]


@pytest.mark.asyncio
async def test_trigger_research_does_not_post_without_an_admitted_account(monkeypatch):
    import httpx
    from src.tools.research import do_trigger_research

    posted = []

    class Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, url, **kwargs):
            posted.append(kwargs)
            return httpx.Response(200, json={"session_id": "rp-fixture"})

    monkeypatch.setattr(httpx, "AsyncClient", Client)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    result = await do_trigger_research('{"topic": "AI", "owner_created": 1}', owner="ada")
    assert result["error"] == "Research is not available for this account."
    assert posted == []

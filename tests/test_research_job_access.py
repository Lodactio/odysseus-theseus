"""What a resumed run may still use, and who may read or delete a job."""
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from core import database
from src import research_handler as rh
from src.execution.caller import Caller, CallerKind
from src.execution.errors import ErrorCode, ExecutionError
from src.execution.job import JobInput
from src.job_store import JobStore
from src.research_jobs import RESEARCH_KIND, endpoint_identity, resolve_model_access
from src.run_status import RunPhase

URL = "http://models.test:8000/v1/chat/completions"


@pytest.fixture
def accounts(monkeypatch):
    manager = SimpleNamespace(is_configured=True, users={"ada": {}}, privileges={})
    manager.get_privileges = lambda owner: manager.privileges
    monkeypatch.setattr("core.auth.get_auth_manager", lambda: manager)
    monkeypatch.setattr("src.owner_identity.auth_disabled", lambda: False)
    monkeypatch.setattr("src.model_policy.require_model_allowed_for_owner", lambda owner, model: None)
    return manager


def _job(url=URL, chat_id=None):
    return JobStore().start(
        RESEARCH_KIND, Caller("ada", CallerKind.APP, chat_id=chat_id),
        JobInput("q", options={"endpoint": endpoint_identity(url), "model": "m"}), subject="rp-1")[0]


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
    claim = store.claim(_job(), "r")
    store.renew(claim, events=[{"phase": "planning"}, {"phase": "searching", "round": 1}])
    assert client.get("/api/research/events/rp-1?after=1").json() == {
        "status": "running", "last": 2, "events": [{"number": 2, "phase": "searching", "round": 1}]}
    client.user["name"] = "bob"
    assert client.get("/api/research/events/rp-1").status_code == 404


def test_a_reader_gets_no_event_twice_when_one_is_saved_meanwhile(client, monkeypatch):
    store = JobStore()
    claim = store.claim(_job(), "r")
    read = JobStore.latest

    def saved_just_after(self, *args):
        job = read(self, *args)
        store.renew(claim, events=[{"phase": "planning"}])
        return job

    monkeypatch.setattr(JobStore, "latest", saved_just_after)
    seen = client.get("/api/research/events/rp-1").json()
    assert [seen["last"]] == [event["number"] for event in seen["events"]]


def test_deleting_a_report_deletes_its_jobs(client, job_database, tmp_path):
    store = JobStore()
    store.finish(store.claim(_job(), "r"), RunPhase.SUCCEEDED)
    (tmp_path / "rp-1.json").write_text('{"owner": "ada", "query": "q"}')
    assert client.delete("/api/research/rp-1").json() == {"deleted": True}
    with job_database() as db:
        assert db.query(database.ExecutionJob).count() == db.query(database.ExecutionTask).count() == 0

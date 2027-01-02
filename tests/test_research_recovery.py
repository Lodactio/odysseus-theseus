"""Deep research as a job: stopping, taking over, resuming and giving up."""
import asyncio
from datetime import timedelta
import json

import pytest

from core import database
from core.database import ExecutionJob, utcnow_naive
from src import research_handler as rh
from src.execution.caller import Caller, CallerKind
from src.execution.errors import ErrorCode, ExecutionError
from src.job_store import JobStore
from src.research_jobs import DELIVER_REPLY, RESEARCH_KIND
from src.run_status import RunPhase

URL = "http://model.test/v1/chat/completions"
ADA = Caller("ada", CallerKind.APP)


class _Researcher:
    """Three rounds. Round ``stop_at`` waits until ``go`` is set."""

    stop_at = 0
    go = None
    reached = None
    seen = []

    def __init__(self, *, checkpoint_callback, progress_callback, llm_model, **_):
        self.save, self.emit, self.llm_model = checkpoint_callback, progress_callback, llm_model
        self.category, self.findings, self.evolving_report, self.rounds = None, [], "", 0

    async def research(self, query, prior_report="", prior_findings=None, prior_urls=None, resume_state=None):
        type(self).seen.append({"query": query, "prior_report": prior_report, "prior_urls": prior_urls,
                                "resume_state": resume_state})
        self.rounds = (resume_state or {}).get("round", 0)
        self.evolving_report = (resume_state or {}).get("report", "")
        for number in range(self.rounds + 1, 4):
            self.emit({"phase": "searching", "round": number, "total_sources": number})
            if number == self.stop_at:
                self.reached.set()
                await self.go.wait()
            self.rounds = number
            self.evolving_report += f"[{number}]"
            await self.save({"round": number, "report": self.evolving_report, "findings": [], "urls_fetched": [],
                             "elapsed_seconds": 1.0})
        return self.evolving_report

    def cancel(self):
        pass

    def elapsed_seconds(self):
        return 1.0

    def unavailable_sources(self):
        return [{"name": "https://down.example.com", "reason": "HTTP 503", "kind": "web_fetch"}]

    def get_stats(self):
        return {"Rounds": self.rounds}

    def _source_state_summary(self):
        return ""

    def _source_coverage(self):
        return {}


@pytest.fixture
def world(job_database, tmp_path, monkeypatch):
    """A place for reports, a scripted researcher, and a model that answers."""
    reports = tmp_path / "deep_research"
    monkeypatch.setattr(rh, "RESEARCH_DATA_DIR", reports)
    script = type("Script", (_Researcher,), {"seen": []})
    from src.deep_research import DeepResearcher
    script.from_checkpoint = DeepResearcher.from_checkpoint
    monkeypatch.setattr("src.deep_research.DeepResearcher", script)
    script.model_error = None

    async def probe(*_args):
        if script.model_error:
            raise RuntimeError(script.model_error)

    monkeypatch.setattr(rh.ResearchHandler, "_probe_endpoint", staticmethod(probe))
    monkeypatch.setattr(rh, "resolve_model_access", lambda job: (URL, job.input.options["model"], {}))
    script.reports = reports
    return script


def _handler():
    handler = rh.ResearchHandler.__new__(rh.ResearchHandler)
    handler._active_tasks = {}
    handler._legacy_engine = None
    return handler


def _hold(script, number):
    script.stop_at, script.go, script.reached = number, asyncio.Event(), asyncio.Event()


def _start(handler, query="q", **kwargs):
    return handler.start_research("rp-1", query, URL, "m", owner="ada", **kwargs)


def _job():
    return JobStore().latest(RESEARCH_KIND.name, "rp-1", ADA)


def _edit(job_database, **values):
    with job_database() as db:
        db.query(ExecutionJob).filter_by(id=_job().id).update(values)
        db.commit()


async def _done(handler):
    while handler.is_running("rp-1"):
        await asyncio.sleep(0.01)


async def _crash(handler, job_database):
    """End the run as a dead process does: nothing is saved, the claim runs out."""
    entry = handler._active_tasks["rp-1"]
    claim_free = {"claim_expires_at": utcnow_naive() - timedelta(seconds=1)}
    entry["stop"] = "crash"
    handler.__dict__["_job_store"] = _DeadStore()
    entry["task"].cancel()
    await asyncio.wait([entry["task"]])
    _edit(job_database, **claim_free)


class _DeadStore:
    def __getattr__(self, name):
        def nothing(*_args, **_kwargs):
            raise ExecutionError(ErrorCode.UNAVAILABLE, "the process is gone")
        return nothing


@pytest.mark.asyncio
async def test_a_crashed_run_resumes_in_a_new_process(world, job_database):
    _hold(world, 3)
    first = _handler()
    _start(first)
    await world.reached.wait()
    await _crash(first, job_database)

    world.stop_at = 0
    second = _handler()
    await second.recover(resume=False)
    status = second.get_status("rp-1")
    assert (status["status"], status["progress"]["phase"], status["query"]) == ("running", "resuming", "q")
    await second.recover()
    await _done(second)

    assert world.seen[1]["resume_state"]["round"] == 2
    saved = json.loads((world.reports / "rp-1.json").read_text())
    assert saved["raw_report"] == "[1][2][3]"
    assert saved["owner"] == "ada"
    assert saved["unavailable_sources"][0]["name"] == "https://down.example.com"
    job = _job()
    assert job.phase is RunPhase.SUCCEEDED and job.result.partial
    artifact, = JobStore().artifacts(job.id, ADA)
    assert artifact.size == (world.reports / "rp-1.json").stat().st_size


@pytest.mark.asyncio
async def test_a_run_that_was_taken_over_stops_and_writes_nothing(world, job_database, monkeypatch):
    _hold(world, 2)
    handler = _handler()
    _start(handler)
    await world.reached.wait()
    # Another process took the job over, and has already finished it.
    _edit(job_database, claim_number=9, phase="succeeded", result={"data": {}, "unavailable": []})
    world.go.set()
    await asyncio.wait([handler._active_tasks["rp-1"]["task"]], timeout=5)
    assert not (world.reports / "rp-1.json").exists()
    assert not handler.is_running("rp-1")
    assert _job().claim_number == 9


@pytest.mark.asyncio
async def test_a_normal_shutdown_hands_the_job_back(world):
    _hold(world, 2)
    first = _handler()
    _start(first)
    await world.reached.wait()
    await first.shutdown()
    job = _job()
    assert (job.phase, job.claim_expires_at, job.recoveries) == (RunPhase.QUEUED, None, 0)

    world.stop_at = 0
    second = _handler()
    await second.recover()
    await _done(second)
    assert _job().phase is RunPhase.SUCCEEDED


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["running", "recovering", "waiting for its model"])
async def test_stop_works(world, job_database, state):
    _hold(world, 2)
    handler = _handler()
    _start(handler)
    await world.reached.wait()
    if state != "running":
        await _crash(handler, job_database)
        handler = _handler()
        if state == "recovering":  # its old claim still counts, so nobody runs it
            _edit(job_database, claim_expires_at=utcnow_naive() + timedelta(seconds=60))
            await handler.recover()
        else:
            world.model_error = "connection refused"
            await handler.recover()
            while _job().phase is not RunPhase.QUEUED:
                await asyncio.sleep(0.01)
    assert handler.is_running("rp-1")
    assert handler.cancel_research("rp-1")
    assert handler.get_status("rp-1")["status"] == "cancelled"
    assert _job().phase is RunPhase.CANCELLED
    later = _handler()
    await later.recover()
    assert later.get_status("rp-1") is None
    assert not (world.reports / "rp-1.json").exists()


@pytest.mark.asyncio
async def test_an_unreachable_model_is_tried_again_and_then_given_up(world, job_database, monkeypatch):
    monkeypatch.setattr(rh, "job_setting", lambda key: 2)
    _hold(world, 3)
    handler = _handler()
    _start(handler)
    await world.reached.wait()
    await _crash(handler, job_database)

    world.model_error = "connection refused"
    handler = _handler()
    await handler.recover()
    while _job().phase is not RunPhase.QUEUED:
        await asyncio.sleep(0.01)
    assert _job().not_before > database.utcnow_naive().replace(tzinfo=_job().not_before.tzinfo)
    assert handler.is_running("rp-1")

    _edit(job_database, not_before=None)
    await asyncio.sleep(0.05)
    await handler.recover()
    await _done(handler)
    saved = json.loads((world.reports / "rp-1.json").read_text())
    assert "This report is incomplete" in saved["raw_report"]
    assert "connection refused" in saved["raw_report"]
    assert "[1][2]" in saved["raw_report"]


@pytest.mark.asyncio
async def test_giving_up_without_a_finished_round_is_an_error(world, job_database, monkeypatch):
    monkeypatch.setattr(rh, "job_setting", lambda key: 0)
    _hold(world, 1)
    handler = _handler()
    _start(handler)
    await world.reached.wait()
    await _crash(handler, job_database)
    handler = _handler()
    await handler.recover()
    await _done(handler)
    assert handler.get_status("rp-1")["status"] == "error"
    assert "turned off in the settings" in _job().error.message
    assert not (world.reports / "rp-1.json").exists()


@pytest.mark.asyncio
async def test_access_is_checked_again_before_resuming(world, job_database, monkeypatch):
    _hold(world, 1)
    handler = _handler()
    _start(handler)
    await world.reached.wait()
    await _crash(handler, job_database)

    def refuse(job):
        raise ExecutionError(ErrorCode.NOT_ALLOWED, "This account may no longer use research.")

    monkeypatch.setattr(rh, "resolve_model_access", refuse)
    handler = _handler()
    await handler.recover()
    await _done(handler)
    job = _job()
    assert (job.phase, job.error.code) == (RunPhase.FAILED, ErrorCode.NOT_ALLOWED)
    assert len(world.seen) == 1


@pytest.mark.asyncio
async def test_an_access_check_that_fails_is_tried_again(world, job_database, monkeypatch):
    _hold(world, 2)
    handler = _handler()
    _start(handler)
    await world.reached.wait()
    await _crash(handler, job_database)

    def offline(job):
        raise OSError("sign-in server unreachable")

    allowed = rh.resolve_model_access
    monkeypatch.setattr(rh, "resolve_model_access", offline)
    handler = _handler()
    await handler.recover()
    await asyncio.wait([handler._active_tasks["rp-1"]["task"]], timeout=5)
    assert (_job().phase, handler.is_running("rp-1")) == (RunPhase.QUEUED, True)

    world.stop_at = 0
    monkeypatch.setattr(rh, "resolve_model_access", allowed)
    _edit(job_database, not_before=None)
    await handler.recover()
    await _done(handler)
    assert _job().phase is RunPhase.SUCCEEDED


@pytest.mark.asyncio
async def test_two_starts_with_one_repeat_key_run_once(world):
    _hold(world, 1)
    handler = _handler()
    _start(handler, repeat_key="k")
    again = handler.start_research("rp-2", "q", URL, "m", owner="ada", repeat_key="k")
    assert again == {"session_id": "rp-1", "status": "running", "query": "q"}
    assert list(handler._active_tasks) == ["rp-1"]
    world.go.set()
    await _done(handler)
    assert len(world.seen) == 1


@pytest.mark.asyncio
async def test_a_follow_up_is_a_second_job_and_survives_a_crash(
    world, job_database, monkeypatch,
):
    # This legacy un-stamped report is eligible only for the explicit local-owner
    # exception. Authenticated runs must carry the current account UUID instead.
    monkeypatch.setenv("AUTH_ENABLED", "false")
    world.reports.mkdir()
    # Written by a version without jobs.
    old = {"owner": "", "query": "q", "status": "done", "result": "old", "raw_report": "old report",
           "raw_findings": [], "sources": [{"url": "https://example.org/a"}], "started_at": 1, "completed_at": 5}
    (world.reports / "rp-1.json").write_text(json.dumps(old))
    handler = _handler()
    assert handler.get_status("rp-1")["status"] == "done"
    assert handler.get_result("rp-1") == "old"
    assert handler.get_unavailable_sources("rp-1") == []

    _hold(world, 1)
    _start(handler, "and what else?", prior_report="old report", prior_urls={"https://example.org/a"})
    await world.reached.wait()
    first = _job()
    reference, = first.input.inputs
    assert reference["kind"] == "artifact" and len(reference["version"]) == 64
    await _crash(handler, job_database)
    world.stop_at = 0
    handler = _handler()
    await handler.recover()
    await _done(handler)
    assert world.seen[1]["prior_report"] == "old report"
    assert world.seen[1]["prior_urls"] == {"https://example.org/a"}

    _start(handler, "once more", prior_report="[1][2][3]")
    await _done(handler)
    assert _job().task_id == first.task_id and _job().id != first.id


@pytest.mark.asyncio
@pytest.mark.parametrize("incognito", [False, True])
async def test_the_chat_gets_its_reply_after_a_crash_unless_incognito(world, job_database, incognito):
    from src.incognito_cleanup import purge_incognito_sessions

    with job_database() as db:
        db.add(database.Session(id="rp-1", owner="ada", name="c", model="m", endpoint_url=URL,
                                is_incognito=incognito))
        db.commit()
    _hold(world, 3)
    handler = _handler()
    _start(handler, chat_id="rp-1", delivery=None if incognito else DELIVER_REPLY)
    await world.reached.wait()
    await _crash(handler, job_database)
    purge_incognito_sessions(startup_mode=True, session_factory=job_database, delete_images=False)
    world.stop_at = 0
    handler = _handler()
    await handler.recover()
    await _done(handler)
    with job_database() as db:
        texts = [m.content for m in db.query(database.ChatMessage)]
        assert db.query(database.ExecutionTask).count() == (0 if incognito else 1)
    if incognito:
        assert texts == [] and len(world.seen) == 1
    else:
        assert len(texts) == 1 and "[1][2][3]" in texts[0]


def test_the_turn_of_research_that_goes_on_is_not_marked_interrupted(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from src import agent_runs

    marker = tmp_path / "marker.json"
    marker.write_text("{}")
    monkeypatch.setattr(agent_runs, "list_inflight_markers", lambda: [
        {"_path": str(marker), "session_id": "s", "run_id": "r", "user_message_id": "u"}])
    added = []
    manager = SimpleNamespace(
        get_session=lambda sid: SimpleNamespace(
            history=[SimpleNamespace(role="user", metadata={"_db_id": "u"})]),
        add_message=lambda *args: added.append(args))
    result, = agent_runs.recover_interrupted_turns(manager, goes_on=lambda sid: sid == "s")
    assert result["action"] == "goes_on"
    assert added == [] and not marker.exists()

"""The job store: claims, repeat keys, recovery and deletion (decision record 0004)."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import json
import threading

import pytest
from sqlalchemy import create_engine, inspect, text

from core import database
from core.database import (
    ExecutionArtifact, ExecutionAttempt, ExecutionEvent, ExecutionJob, ExecutionTask,
    utcnow_naive,
)
from src.execution.caller import Caller, CallerKind
from src.execution.errors import ErrorCode, ExecutionError
from src.execution.job import (
    ArtifactRef, ExternalEffects, JobInput, JobKind, JobResult, Placement, RestartPolicy,
    UnavailableSource, item_ref,
)
from src.job_store import ClaimLost, JobStore
from src.run_status import RunPhase

KIND = JobKind("example", 1, {Placement.LOOP}, restart=RestartPolicy.RESUME, effects=ExternalEffects.NONE)
ADA = Caller("ada", CallerKind.APP)
BOB = Caller("bob", CallerKind.APP)


@pytest.fixture
def store(job_database):
    return JobStore()


def _start(store, objective="find out", caller=ADA, **kwargs):
    return store.start(KIND, caller, JobInput(objective), **kwargs)[0]


def _lapse(job_database, job):
    """Let the claim run out, as after a crash."""
    with job_database() as db:
        db.query(ExecutionJob).filter_by(id=job.id).update(
            {"claim_expires_at": utcnow_naive() - timedelta(seconds=1)})
        db.commit()


def _artifact(name="r1", owner="ada"):
    return ArtifactRef(id=name, kind="report", owner=owner, media_type="text/plain", size=3, sha256="a" * 64)


# --- An old runner cannot write -----------------------------------------

WRITES = {
    "progress": lambda s, c: s.renew(c, events=[{"phase": "late"}]),
    "renewal": lambda s, c: s.renew(c),
    "checkpoint": lambda s, c: s.save_checkpoint(c, {"round": 99}, task_progress={"rounds": 99}),
    "artifact": lambda s, c: s.finish(c, RunPhase.SUCCEEDED, artifact=_artifact("late"), location="late"),
    "result": lambda s, c: s.finish(c, RunPhase.SUCCEEDED, result=JobResult({"late": True})),
    "failure": lambda s, c: s.finish(c, RunPhase.FAILED, error=ExecutionError(ErrorCode.TIMED_OUT, "late")),
    "release": lambda s, c: s.release(c),
}


def _state(job_database, job):
    with job_database() as db:
        row = db.get(ExecutionJob, job.id)
        columns = {c.key: getattr(row, c.key) for c in inspect(ExecutionJob).columns if c.key != "updated_at"}
        return (columns, db.get(ExecutionTask, job.task_id).progress,
                db.query(ExecutionEvent).count(), db.query(ExecutionArtifact).count())


@pytest.mark.parametrize("write", WRITES)
@pytest.mark.parametrize("replacement", ["running", "finished"])
def test_a_replaced_runner_changes_nothing(store, job_database, write, replacement):
    job = _start(store)
    old = store.claim(job, "old")
    store.save_checkpoint(old, {"round": 1}, task_progress={"rounds": 1})
    _lapse(job_database, job)
    new = store.claim(store.load(job.id), "new")
    assert new.number == old.number + 1
    if replacement == "finished":
        store.finish(new, RunPhase.SUCCEEDED, result=JobResult({"from": "new"}))
    before = _state(job_database, job)

    with pytest.raises(ClaimLost):
        WRITES[write](store, old)
    assert _state(job_database, job) == before


def test_a_replaced_runner_cannot_replace_the_file(store, job_database):
    job = _start(store)
    old = store.claim(job, "old")
    _lapse(job_database, job)
    store.claim(store.load(job.id), "new")
    published = []
    with pytest.raises(ClaimLost):
        store.finish(old, RunPhase.SUCCEEDED, publish=lambda: published.append(1))
    assert published == []


def test_a_claim_that_ran_out_but_was_not_taken_can_be_renewed(store, job_database):
    job = _start(store)
    claim = store.claim(job, "slept")
    _lapse(job_database, job)
    store.renew(claim)
    assert store.claim(store.load(job.id), "other") is None


def test_a_job_is_claimed_by_one_runner_at_a_time(store):
    job = _start(store)
    barrier = threading.Barrier(6)

    def claim(name):
        barrier.wait()
        return store.claim(job, name)

    with ThreadPoolExecutor(6) as threads:
        claims = [c for c in threads.map(claim, "abcdef") if c]
    assert len(claims) == 1
    assert store.load(job.id).claim_number == claims[0].number


def test_result_and_file_are_saved_together(store):
    claim = store.claim(_start(store), "r")

    def full_disk():
        raise OSError("No space left on device")

    with pytest.raises(OSError):
        store.finish(claim, RunPhase.SUCCEEDED, artifact=_artifact(), location="x", publish=full_disk)
    assert store.load(claim.job_id).phase is RunPhase.RUNNING
    assert store.artifacts(claim.job_id, ADA) == []


# --- Repeat keys ----------------------------------------------------------

def test_a_repeat_key_returns_the_first_job(store, job_database):
    first, created = store.start(KIND, ADA, JobInput("q"), repeat_key="k")
    again, created_again = store.start(KIND, ADA, JobInput("q"), repeat_key="k")
    assert (created, created_again, again.id) == (True, False, first.id)
    with job_database() as db:
        assert db.query(ExecutionJob).count() == db.query(ExecutionTask).count() == 1


def test_two_starts_at_once_give_one_job(store, job_database):
    barrier = threading.Barrier(4)

    def start(_):
        barrier.wait()
        return store.start(KIND, ADA, JobInput("q"), repeat_key="k")

    with ThreadPoolExecutor(4) as threads:
        started = list(threads.map(start, range(4)))
    assert len({job.id for job, _ in started}) == 1
    assert sorted(created for _, created in started) == [False, False, False, True]
    with job_database() as db:
        assert db.query(ExecutionJob).count() == 1


@pytest.mark.parametrize("other", [
    JobInput("something else"),
    JobInput("q", options={"rounds": 3}),
    JobInput("q", inputs=(item_ref("note", "n1", "2"),)),
])
def test_a_repeat_key_with_other_input_is_refused(store, other):
    store.start(KIND, ADA, JobInput("q", inputs=()), repeat_key="k")
    with pytest.raises(ExecutionError) as refused:
        store.start(KIND, ADA, other, repeat_key="k")
    assert refused.value.code is ErrorCode.INVALID_REQUEST


def test_a_repeat_key_belongs_to_one_caller_and_kind(store):
    other_kind = JobKind("other", 1, {Placement.LOOP})
    jobs = [
        store.start(kind, caller, JobInput("q"), repeat_key="k")[0].id
        for kind, caller in [(KIND, ADA), (KIND, BOB), (KIND, Caller("ada", CallerKind.AGENT)), (other_kind, ADA)]
    ]
    assert len(set(jobs)) == 4


def test_without_a_repeat_key_every_start_is_a_job_of_the_same_task(store):
    first, second = _start(store, subject="s"), _start(store, "follow up", subject="s")
    assert first.id != second.id
    assert first.task_id == second.task_id


# --- Recovery -------------------------------------------------------------

def test_only_a_job_whose_claim_ran_out_can_be_taken_over(store, job_database):
    job = _start(store)
    store.claim(job, "alive")
    now = database.utcnow_naive().replace(tzinfo=job.created_at.tzinfo)
    assert not store.load(job.id).can_be_claimed(now)
    assert store.claim(store.load(job.id), "other") is None
    _lapse(job_database, job)
    assert store.load(job.id).can_be_claimed(now)
    assert store.claim(store.load(job.id), "other")
    with job_database() as db:
        assert [(a.runner, a.phase) for a in db.query(ExecutionAttempt).order_by(ExecutionAttempt.number)] == [
            ("alive", "interrupted"), ("other", "running")]


def test_recoveries_count_until_there_is_progress(store, job_database):
    job = _start(store)
    store.claim(job, "1")
    for expected in (1, 2):
        _lapse(job_database, job)
        claim = store.claim(store.load(job.id), "n")
        assert store.load(job.id).recoveries == expected
    store.save_checkpoint(claim, {"round": 1}, task_progress={})
    assert store.load(job.id).recoveries == 0


def test_a_released_job_is_free_at_once_and_does_not_count(store):
    job = _start(store)
    claim = store.claim(job, "1")
    store.save_checkpoint(claim, {"round": 1}, task_progress={})
    store.release(claim)
    again = store.claim(store.load(job.id), "2")
    assert store.checkpoint(again) == {"round": 1}
    assert store.load(job.id).recoveries == 0


def test_a_failed_start_waits_and_counts(store):
    job = _start(store)
    store.release(store.claim(job, "1"), wait_seconds=60, failed_start=True)
    assert store.claim(store.load(job.id), "2") is None
    assert store.load(job.id).recoveries == 1


# --- Stop -------------------------------------------------------------------

@pytest.mark.parametrize("state", ["queued", "running", "lapsed", "waiting"])
def test_stop_works_in_every_open_state(store, job_database, state):
    job = _start(store)
    claim = None if state == "queued" else store.claim(job, "r")
    if state == "lapsed":
        _lapse(job_database, job)
    if state == "waiting":
        store.release(claim, wait_seconds=600)
    assert not store.cancel(job.id, BOB)
    assert store.cancel(job.id, ADA)
    assert store.load(job.id).phase is RunPhase.CANCELLED
    assert store.claim(store.load(job.id), "other") is None
    if claim:
        with pytest.raises(ClaimLost):
            store.renew(claim)
    assert not store.cancel(job.id, ADA)


# --- Reading --------------------------------------------------------------------

def test_a_reader_catches_up_by_number(store, job_database):
    job = _start(store)
    claim = store.claim(job, "1")
    store.renew(claim, events=[{"n": 1}, {"n": 2}])
    _lapse(job_database, job)
    store.renew(store.claim(store.load(job.id), "2"), events=[{"n": 3}])
    assert store.events_after(job.id, 0, ADA) == [(1, {"n": 1}), (2, {"n": 2}), (3, {"n": 3})]
    assert store.events_after(job.id, 2, ADA) == [(3, {"n": 3})]
    assert store.load(job.id).progress == {"n": 3}


def test_another_account_sees_nothing(store):
    job = _start(store, subject="s")
    claim = store.claim(job, "1")
    store.renew(claim, events=[{"n": 1}])
    store.finish(claim, RunPhase.SUCCEEDED, artifact=_artifact(), location="x")
    assert store.get(job.id, BOB) is None
    assert store.latest("example", "s", BOB) is None
    assert store.events_after(job.id, 0, BOB) == []
    assert store.artifacts(job.id, BOB) == []
    assert store.forget("example", "s", BOB) == 0


def test_a_grant_is_checked_again_when_it_is_used(store, job_database):
    ref = store.adopt_artifact("example", "s", _artifact(), "report.json")
    job = store.start(KIND, ADA, JobInput("q", inputs=(item_ref("artifact", ref.id, ref.sha256),)), subject="s")[0]
    claim = store.claim(job, "1")
    grant = store.grant(job, claim)
    assert store.artifact_location(ref.id, grant) == "report.json"
    with pytest.raises(ExecutionError):
        store.artifact_location("not-given", grant)

    with job_database() as db:  # the artifact changed hands after the start
        db.query(ExecutionArtifact).update({"owner": "bob"})
        db.commit()
    with pytest.raises(ExecutionError) as refused:
        store.artifact_location(ref.id, grant)
    assert refused.value.code is ErrorCode.NOT_ALLOWED

    store.cancel(job.id, ADA)
    with pytest.raises(ClaimLost):
        store.artifact_location(ref.id, grant)


def test_input_and_result_come_back_as_given(store):
    given = JobInput("q", requirements=("only 2026",), inputs=({"kind": "note", "id": "n1"},),
                     expected_output="a table", prerequisites=("model",), options={"a": [1, None]})
    job = store.start(KIND, ADA, given)[0]
    result = JobResult({"rows": 0}, (UnavailableSource("wiki", "timed out", "index"),))
    store.finish(store.claim(job, "1"), RunPhase.SUCCEEDED, result=result)
    loaded = store.load(job.id)
    assert loaded.input == given
    assert loaded.input.inputs == ({"kind": "note", "id": "n1", "version": ""},)
    assert loaded.result == result and loaded.result.partial


def test_tokens_and_input_versions_are_kept_per_attempt(store, job_database):
    job = _start(store)
    first = store.claim(job, "1", harness="h", provider="http://m", model="m")
    store.record_usage(first, {"model_calls": 2, "input_tokens": 50, "cache_read_tokens": 40})
    _lapse(job_database, job)
    second = store.claim(store.load(job.id), "2")
    store.record_usage(second, {"model_calls": 1, "input_tokens": 7, "cache_write_tokens": 5})
    store.record_usage(first, {"model_calls": 3, "input_tokens": 60, "cache_read_tokens": 45})
    store.record_inputs_read(second, [item_ref("artifact", "r1", "b" * 64)])
    with job_database() as db:
        one, two = db.query(ExecutionAttempt).order_by(ExecutionAttempt.number)
        assert (one.model_calls, one.input_tokens, one.cache_read_tokens, one.model) == (3, 60, 45, "m")
        assert (two.model_calls, two.input_tokens, two.cache_write_tokens) == (1, 7, 5)
        assert two.inputs_read == [{"kind": "artifact", "id": "r1", "version": "b" * 64}]
        assert two.context_manifest is None


# --- Deleting ---------------------------------------------------------------------

def test_prune_removes_old_finished_jobs_and_keeps_the_rest(store, job_database):
    with job_database() as db:
        db.add(database.Session(id="chat", owner="ada", name="c", model="m", endpoint_url="http://m"))
        db.commit()
    done, recent, still_open = (_start(store, subject=name) for name in ("done", "recent", "open"))
    card = store.start(KIND, Caller("ada", CallerKind.AGENT, chat_id="chat"), JobInput("q"),
                       subject="card", delivery="summary")[0]
    for job in (done, recent, card):
        claim = store.claim(job, "1")
        store.renew(claim, events=[{"n": 1}])
        store.finish(claim, RunPhase.SUCCEEDED)
    old = utcnow_naive() - timedelta(days=100)
    with job_database() as db:
        db.query(ExecutionJob).filter(ExecutionJob.id.in_([done.id, card.id])).update({"finished_at": old})
        db.query(ExecutionTask).update({"created_at": old})
        db.commit()
    assert store.prune(0) == 0
    assert store.prune(90) == 1
    with job_database() as db:
        assert {j.id for j in db.query(ExecutionJob)} == {recent.id, still_open.id, card.id}
        assert {t.subject for t in db.query(ExecutionTask)} == {"recent", "open", "card"}
        assert {e.job_id for e in db.query(ExecutionEvent)} == {recent.id}


def test_old_chat_research_becomes_jobs(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    database.Base.metadata.create_all(engine)
    row = {"owner": "ada", "tool": "research", "query": "q", "rounds": 2, "summary": None,
           "message_id": None, "created_at": "2026-12-01 10:00:00.000000"}
    rows = [
        {**row, "id": "rp-done", "session_id": "chat", "status": "delivered", "message_id": "m1", "summary": "s",
         "payload": json.dumps({"report": "r", "sources": [{}, {}]})},
        {**row, "id": "rp-ready", "session_id": "chat", "status": "ready",
         "payload": json.dumps({"report": "Timed out.", "sources": [], "error": True})},
        {**row, "id": "rp-running", "session_id": "chat", "status": "running", "payload": None},
        {**row, "id": "rp-orphan", "session_id": "gone", "status": "delivered", "payload": "not json"},
    ]
    with engine.begin() as conn:
        conn.execute(database.Session.__table__.insert().values(
            id="chat", owner="ada", name="c", model="m", endpoint_url="u"))
        conn.execute(text(
            "CREATE TABLE background_tool_jobs (id VARCHAR PRIMARY KEY, session_id VARCHAR, owner VARCHAR, "
            "tool VARCHAR, query TEXT, rounds INTEGER, status VARCHAR, payload TEXT, summary TEXT, "
            "message_id VARCHAR, created_at DATETIME, updated_at DATETIME)"))
        for values in rows:
            names = ", ".join(values)
            conn.execute(text(f"INSERT INTO background_tool_jobs ({names}) VALUES (:{', :'.join(values)})"), values)
        database._move_background_tool_jobs(conn)
        database._move_background_tool_jobs(conn)  # nothing left to move
        assert "background_tool_jobs" not in inspect(conn).get_table_names()

    from sqlalchemy.orm import sessionmaker
    store = JobStore(sessionmaker(bind=engine))
    done, ready, running, orphan = (store.load(r["id"]) for r in rows)
    assert (done.phase, done.delivery_status, done.message_id) == (RunPhase.SUCCEEDED, "delivered", "m1")
    assert done.result.data["source_count"] == 2
    assert (ready.phase, ready.delivery_status, ready.error.message) == (RunPhase.FAILED, "ready", "Timed out.")
    # Its process is gone. The chat is told instead of waiting forever.
    assert (running.phase, running.delivery_status) == (RunPhase.INTERRUPTED, "ready")
    assert orphan.chat_id is None
    assert store.open_jobs("research") == []
    engine.dispose()

"""Webhook triggers that arrive while their task runs are queued, not lost.

Covers the per-task queue (dedupe window, cap, order), the scheduler hand-off
(queued trigger starts when the run finishes, Stop clears the queue) and the
HTTP answers of the webhook route (200 started, 202 queued, 200 duplicate,
409 only when queueing is off).
"""

import asyncio
from types import SimpleNamespace

import pytest
from starlette.datastructures import Headers

from src import task_webhook_queue as wq
from src.task_webhook_queue import WebhookTriggerQueue


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _queue(*, cap=10, window=30.0, clock=None):
    return WebhookTriggerQueue(
        clock=clock or _Clock(), max_queued=lambda: cap, debounce=lambda: window)


# --- queue ---------------------------------------------------------------

def test_idle_task_starts_and_busy_task_queues_in_order():
    q = _queue()
    assert q.offer("t", "a", busy=False).status == wq.STARTED
    first = q.offer("t", "b", busy=True)
    second = q.offer("t", "c", busy=True)
    assert (first.status, first.position) == (wq.QUEUED, 1)
    assert (second.status, second.position) == (wq.QUEUED, 2)
    assert q.pop_next("t").key == "b"
    assert q.pop_next("t").key == "c"
    assert q.pop_next("t") is None


def test_duplicate_within_window_collapses_and_expires_after():
    clock = _Clock()
    q = _queue(clock=clock, window=30.0)
    assert q.offer("t", "a", busy=False).status == wq.STARTED
    dup_of_started = q.offer("t", "a", busy=True)
    assert (dup_of_started.status, dup_of_started.position) == (wq.DUPLICATE, 0)
    assert q.offer("t", "b", busy=True).status == wq.QUEUED
    dup_of_queued = q.offer("t", "b", busy=True)
    assert (dup_of_queued.status, dup_of_queued.position) == (wq.DUPLICATE, 1)
    assert q.pending("t") == 1

    clock.now += 30.0
    assert q.offer("t", "a", busy=True).status == wq.QUEUED
    # Keys are per task.
    assert q.offer("other", "a", busy=False).status == wq.STARTED


def test_zero_window_turns_dedupe_off():
    q = _queue(window=0)
    assert q.offer("t", "a", busy=True).status == wq.QUEUED
    assert q.offer("t", "a", busy=True).status == wq.QUEUED
    assert q.pending("t") == 2


def test_cap_drops_oldest(caplog):
    q = _queue(cap=2)
    for key in ("a", "b", "c"):
        offer = q.offer("t", key, busy=True)
    assert (offer.status, offer.position, offer.dropped) == (wq.QUEUED, 2, 1)
    assert [q.pop_next("t").key, q.pop_next("t").key] == ["b", "c"]
    assert "dropped oldest trigger" in caplog.text


def test_zero_cap_means_busy_like_before():
    q = _queue(cap=0)
    assert q.offer("t", "a", busy=True).status == wq.BUSY
    assert q.pending("t") == 0


def test_clear_forgets_waiting_triggers():
    q = _queue()
    q.offer("t", "a", busy=True)
    q.offer("t", "b", busy=True)
    assert q.clear("t") == 2
    assert q.pop_next("t") is None


def test_settings_are_clamped(monkeypatch):
    values = {wq.QUEUE_MAX_KEY: "9999", wq.DEBOUNCE_KEY: "-5"}
    import src.settings as settings
    monkeypatch.setattr(settings, "get_setting", lambda key, default=None: values.get(key, default))
    assert wq.queue_max() == wq.MAX_QUEUE_MAX
    assert wq.debounce_seconds() == 0.0
    values[wq.QUEUE_MAX_KEY] = "not a number"
    assert wq.queue_max() == wq.DEFAULT_QUEUE_MAX


def test_dedupe_key_prefers_delivery_id_then_body_hash():
    by_id = wq.dedupe_key(Headers({"X-GitHub-Delivery": "abc-1"}), b"x")
    assert by_id == "id:x-github-delivery:abc-1"
    assert wq.dedupe_key(Headers({}), b"x") == wq.dedupe_key({}, b"x")
    assert wq.dedupe_key({}, b"x") != wq.dedupe_key({}, b"y")
    big = b"z" * wq.MAX_BODY_BYTES
    assert wq.dedupe_key({}, big + b"tail") == wq.dedupe_key({}, big)
    long_id = wq.dedupe_key({"x-delivery-id": "q" * 5000}, b"")
    assert len(long_id) <= wq.MAX_DELIVERY_ID_CHARS + len("id:x-delivery-id:")


# --- scheduler hand-off ----------------------------------------------------

class _FakeDb:
    def add(self, _row):
        pass

    def commit(self):
        pass

    def close(self):
        pass


@pytest.fixture
def scheduler(monkeypatch):
    import core.database as cdb
    from src.task_scheduler import TaskScheduler

    monkeypatch.setattr(cdb, "SessionLocal", lambda: _FakeDb())
    monkeypatch.setattr(cdb, "TaskRun", lambda **kw: SimpleNamespace(**kw))
    sched = TaskScheduler(None)
    sched._webhook_queue = _queue()
    sched._task_needs_model_slot = lambda task_id: False
    sched._mark_run_aborted = lambda task_id, run_id=None, message="": False
    sched._defer_immediately_due_task = lambda task_id, delay: None
    sched.runs = []
    sched.gates = []

    async def fake_locked(task_id, run_id, *, release_executing=True, gate_foreground=True):
        gate = asyncio.Event()
        sched.runs.append(task_id)
        sched.gates.append(gate)
        await gate.wait()

    sched._execute_task_locked = fake_locked
    return sched


async def _settle():
    for _ in range(5):
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_queued_trigger_starts_when_run_finishes(scheduler):
    assert (await scheduler.trigger_from_webhook("t", "a")).status == wq.STARTED
    await _settle()
    assert scheduler.runs == ["t"]

    queued = await scheduler.trigger_from_webhook("t", "b")
    assert (queued.status, queued.position) == (wq.QUEUED, 1)
    await _settle()
    assert scheduler.runs == ["t"]

    scheduler.gates[0].set()
    await _settle()
    assert scheduler.runs == ["t", "t"]
    assert "t" in scheduler._executing

    scheduler.gates[1].set()
    await _settle()
    assert "t" not in scheduler._executing
    assert scheduler.runs == ["t", "t"]


@pytest.mark.asyncio
async def test_stop_clears_queue_so_nothing_restarts(scheduler):
    await scheduler.trigger_from_webhook("t", "a")
    await _settle()
    await scheduler.trigger_from_webhook("t", "b")
    assert await scheduler.stop_task("t") is True
    await _settle()
    assert scheduler.runs == ["t"]
    assert scheduler._webhook_queue.pending("t") == 0


# --- HTTP route -------------------------------------------------------------

class _FakeQuery:
    def __init__(self, row):
        self._row = row

    def filter(self, *_a, **_k):
        return self

    def first(self):
        return self._row


class _FakeRouteDb:
    def __init__(self, row):
        self._row = row

    def query(self, *_a):
        return _FakeQuery(self._row)

    def commit(self):
        pass

    def close(self):
        pass


@pytest.fixture
def client(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import routes.task.task_routes as task_routes

    row = SimpleNamespace(task_type="llm", action=None, owner="alice")
    monkeypatch.setattr(task_routes, "SessionLocal", lambda: _FakeRouteDb(row))

    sched = SimpleNamespace(seen=[], outcomes=[])

    async def trigger_from_webhook(task_id, key):
        sched.seen.append((task_id, key))
        return sched.outcomes.pop(0)

    sched.trigger_from_webhook = trigger_from_webhook
    app = FastAPI()
    app.include_router(task_routes.setup_task_routes(sched))
    return TestClient(app), sched


def test_route_answers_per_outcome(client):
    http, sched = client
    sched.outcomes = [
        wq.WebhookOffer(wq.STARTED),
        wq.WebhookOffer(wq.QUEUED, position=2),
        wq.WebhookOffer(wq.DUPLICATE, position=1),
        wq.WebhookOffer(wq.BUSY),
    ]
    url = "/api/tasks/t1/webhook/tok"

    r = http.post(url, content=b'{"x":1}', headers={"X-GitHub-Delivery": "d1"})
    assert r.status_code == 200 and r.json()["ok"] is True
    assert sched.seen[-1] == ("t1", "id:x-github-delivery:d1")

    r = http.post(url, content=b"payload")
    assert r.status_code == 202
    assert r.json() == {"ok": True, "queued": True, "position": 2,
                        "message": "Task is running; trigger queued"}
    assert sched.seen[-1] == ("t1", wq.dedupe_key({}, b"payload"))

    r = http.post(url)
    assert r.status_code == 200 and r.json()["duplicate"] is True and r.json()["position"] == 1

    r = http.post(url)
    assert r.status_code == 409

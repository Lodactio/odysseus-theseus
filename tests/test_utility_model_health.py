"""Utility-model health: windowed failure counting, isolation, retry and the
fallback-chain ordering it drives. The clock is injected; nothing sleeps."""
import asyncio
import logging

import pytest
from fastapi import HTTPException

from src import llm_core
from src import utility_model_health as umh

URL_A = "https://a.example/v1/chat/completions"
URL_B = "https://b.example/v1/chat/completions"


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _tracker(**limits):
    clock = _Clock()
    notices = []
    tracker = umh.UtilityModelHealth(
        clock=clock,
        wall_clock=lambda: 5000.0,
        thresholds=lambda: umh.Thresholds(**limits),
        notifier=lambda *args: notices.append(args),
    )
    return tracker, clock, notices


def _state(tracker, owner="alice", url=URL_A, model="m"):
    rows = [r for r in tracker.snapshot(owner) if r["model"] == model and url.startswith(r["endpoint"])]
    return rows[0]["state"] if rows else umh.HEALTHY


def test_runtime_failures_warn_then_isolate():
    tracker, _clock, notices = _tracker()
    for _ in range(2):
        tracker.record_failure("alice", URL_A, "m", HTTPException(503, "busy"))
    assert _state(tracker) == umh.HEALTHY
    tracker.record_failure("alice", URL_A, "m", HTTPException(503, "busy"))
    assert _state(tracker) == umh.DEGRADED
    tracker.record_failure("alice", URL_A, "m", TimeoutError())
    assert _state(tracker) == umh.DEGRADED
    tracker.record_failure("alice", URL_A, "m", HTTPException(502, "bad gateway"))
    row = tracker.snapshot("alice")[0]
    assert row["state"] == umh.ISOLATED
    assert row["last_error_class"] == "HTTPException (HTTP 502)"
    assert row["tried_last"] is True
    # One notice per worsening transition, not per failure.
    assert [n[3] for n in notices] == [umh.DEGRADED, umh.ISOLATED]


def test_successes_slide_failures_out_of_the_window():
    tracker, _clock, _notices = _tracker(window=5)
    for _ in range(3):
        tracker.record_failure("alice", URL_A, "m", HTTPException(500, "x"))
    assert _state(tracker) == umh.DEGRADED
    tracker.record_success("alice", URL_A, "m")
    tracker.record_success("alice", URL_A, "m")
    assert _state(tracker) == umh.DEGRADED  # still 3 of the last 5
    tracker.record_success("alice", URL_A, "m")
    assert _state(tracker) == umh.HEALTHY


@pytest.mark.parametrize("status", [401, 402, 403, 404])
def test_deterministic_failure_isolates_at_once(status):
    tracker, _clock, notices = _tracker()
    tracker.record_failure("alice", URL_A, "m", HTTPException(status, "nope"))
    assert _state(tracker) == umh.ISOLATED
    assert [n[3] for n in notices] == [umh.ISOLATED]


def test_quota_429_is_deterministic_but_plain_429_is_not():
    tracker, _clock, _notices = _tracker()
    tracker.record_failure("alice", URL_A, "m", HTTPException(429, "insufficient_quota"))
    assert _state(tracker) == umh.ISOLATED
    tracker.record_failure("alice", URL_B, "m", HTTPException(429, "slow down"))
    assert _state(tracker, url=URL_B) == umh.HEALTHY


def test_request_shaped_errors_are_not_counted():
    tracker, _clock, _notices = _tracker(warn_failures=1, isolate_failures=1)
    tracker.record_failure("alice", URL_A, "m", HTTPException(400, "context too long"))
    assert tracker.snapshot() == []


def test_isolated_route_retried_after_window_and_recovers():
    tracker, clock, notices = _tracker(retry_seconds=60)
    tracker.record_failure("alice", URL_A, "m", HTTPException(401, "bad key"))
    assert tracker.is_isolated("alice", URL_A, "m")
    clock.now += 59
    assert tracker.is_isolated("alice", URL_A, "m")
    clock.now += 1
    assert not tracker.is_isolated("alice", URL_A, "m")
    # Retry fails: isolated for another period, no second notice.
    tracker.record_failure("alice", URL_A, "m", HTTPException(503, "down"))
    assert tracker.is_isolated("alice", URL_A, "m")
    assert len(notices) == 1
    clock.now += 60
    tracker.record_success("alice", URL_A, "m")
    row = tracker.snapshot("alice")[0]
    assert row["state"] == umh.HEALTHY
    assert row["failures_in_window"] == 0
    # A new episode notifies again.
    tracker.record_failure("alice", URL_A, "m", HTTPException(404, "gone"))
    assert len(notices) == 2


def test_state_changes_log_once(caplog):
    tracker, _clock, _notices = _tracker()
    with caplog.at_level(logging.WARNING, logger="src.utility_model_health"):
        for _ in range(4):
            tracker.record_failure("alice", URL_A, "m", HTTPException(503, "busy"))
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "degraded" in warnings[0].getMessage()


def test_owners_are_tracked_separately():
    tracker, _clock, _notices = _tracker()
    tracker.record_failure("alice", URL_A, "m", HTTPException(401, "bad key"))
    assert tracker.is_isolated("alice", URL_A, "m")
    assert not tracker.is_isolated("bob", URL_A, "m")
    assert tracker.snapshot("bob") == []


def test_order_moves_isolated_last_and_keeps_single_route():
    tracker, _clock, _notices = _tracker()
    a, b = (URL_A, "m", {}), (URL_B, "n", {})
    tracker.record_failure("alice", URL_A, "m", HTTPException(401, "bad key"))
    assert tracker.order("alice", [a, b]) == [b, a]
    assert tracker.order("alice", [a]) == [a]
    assert tracker.order("bob", [a, b]) == [a, b]


def test_snapshot_strips_credentials_from_url():
    tracker, _clock, _notices = _tracker()
    tracker.record_failure("alice", "https://user:secret@a.example/v1?key=abc", "m", TimeoutError())
    row = tracker.snapshot()[0]
    assert row["endpoint"] == "https://a.example/v1"


def test_thresholds_clamped(monkeypatch):
    values = {
        umh.WINDOW_KEY: "0",
        umh.WARN_FAILURES_KEY: 50,
        umh.ISOLATE_FAILURES_KEY: "junk",
        umh.RETRY_SECONDS_KEY: -5,
    }
    monkeypatch.setattr(umh, "_setting", lambda key, default: values.get(key, default))
    limits = umh.Thresholds.from_settings()
    assert limits.window == 1
    assert limits.isolate_failures == 1  # default 5 clamped to the window
    assert limits.warn_failures == 1
    assert limits.retry_seconds == umh.MIN_RETRY_SECONDS


def test_fallback_chain_feeds_health_and_tries_isolated_last(monkeypatch):
    tracker, _clock, _notices = _tracker()
    monkeypatch.setattr(umh, "health", tracker)
    calls = []

    async def fake_call(url, model, messages, headers=None, **kwargs):
        calls.append(model)
        if model == "bad":
            raise HTTPException(401, "invalid api key")
        return "ok"

    monkeypatch.setattr(llm_core, "llm_call_async", fake_call)
    monkeypatch.setattr(llm_core, "_is_host_dead", lambda _url: False)
    chain = [(URL_A, "bad", {}), (URL_B, "good", {})]

    assert asyncio.run(llm_core.llm_call_async_with_fallback(chain, [], health_owner="alice")) == "ok"
    assert calls == ["bad", "good"]
    assert tracker.is_isolated("alice", URL_A, "bad")

    calls.clear()
    assert asyncio.run(llm_core.llm_call_async_with_fallback(chain, [], health_owner="alice")) == "ok"
    assert calls == ["good"]


def test_fallback_chain_ignores_cooldown_short_circuit(monkeypatch):
    tracker, _clock, _notices = _tracker(warn_failures=1, isolate_failures=1)
    monkeypatch.setattr(umh, "health", tracker)

    async def fake_call(url, model, messages, headers=None, **kwargs):
        raise HTTPException(503, "marked unreachable (cooldown active)")

    monkeypatch.setattr(llm_core, "llm_call_async", fake_call)
    monkeypatch.setattr(llm_core, "_is_host_dead", lambda _url: True)
    with pytest.raises(HTTPException):
        asyncio.run(llm_core.llm_call_async_with_fallback([(URL_A, "m", {})], [], health_owner="alice"))
    assert tracker.snapshot() == []


def test_sync_fallback_chain_feeds_health(monkeypatch):
    tracker, _clock, _notices = _tracker()
    monkeypatch.setattr(umh, "health", tracker)

    def fake_call(url, model, messages, headers=None, **kwargs):
        raise HTTPException(404, "model not found")

    monkeypatch.setattr(llm_core, "llm_call", fake_call)
    monkeypatch.setattr(llm_core, "_is_host_dead", lambda _url: False)
    with pytest.raises(HTTPException):
        llm_core.llm_call_with_fallback([(URL_A, "m", {})], [], health_owner="alice")
    assert tracker.is_isolated("alice", URL_A, "m")


def test_notifier_uses_task_notification_queue(monkeypatch):
    added = []

    class _Scheduler:
        def add_notification(self, **kwargs):
            added.append(kwargs)

    from src import event_bus

    monkeypatch.setattr(event_bus, "get_task_scheduler", lambda: _Scheduler())
    umh._notify_owner("alice", "https://a.example/v1", "m", umh.ISOLATED, "deterministic failure")
    assert added and added[0]["owner"] == "alice"
    assert added[0]["status"] == "error"
    assert "m" in added[0]["task_name"]


def test_diagnostics_route_is_admin_guarded_and_read_only(monkeypatch):
    pytest.importorskip("starlette.testclient")
    from fastapi import FastAPI, Request
    from starlette.testclient import TestClient
    diag = pytest.importorskip("routes.diagnostics_routes")

    tracker, _clock, _notices = _tracker()
    tracker.record_failure("alice", URL_A, "m", HTTPException(401, "bad key"))
    monkeypatch.setattr(umh, "health", tracker)
    allowed = {"ok": False}

    def gate(_request: Request):
        if not allowed["ok"]:
            raise HTTPException(403, "Admin only")

    monkeypatch.setattr(diag, "require_admin", gate)
    app = FastAPI()
    app.include_router(diag.setup_diagnostics_routes(
        rag_manager=None, rag_available=False, research_handler=None, memory_vector=None))
    client = TestClient(app, raise_server_exceptions=False)

    assert client.get("/api/diagnostics/utility-models").status_code == 403
    allowed["ok"] = True
    body = client.get("/api/diagnostics/utility-models").json()
    assert body["models"][0]["state"] == umh.ISOLATED
    assert body["thresholds"]["window"] >= 1
    assert tracker.snapshot()[0]["state"] == umh.ISOLATED

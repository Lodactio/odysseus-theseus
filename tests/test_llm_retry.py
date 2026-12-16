"""Retry policy for LLM requests: backoff by error kind, Retry-After, no replay."""
import asyncio
import email.utils

import httpx
import pytest
from fastapi import HTTPException

import src.llm_core as llm_core
import src.llm_retry as llm_retry
from src.llm_retry import OVERLOAD, QUOTA, RATE_LIMIT, FATAL, RetryPolicy


@pytest.fixture
def fake_settings(monkeypatch):
    from src import settings

    values = {}
    monkeypatch.setattr(settings, "get_setting", lambda key, default=None: values.get(key, default))
    return values


@pytest.fixture
def sleeps(monkeypatch):
    waited = []

    async def fake_sleep(seconds):
        waited.append(seconds)

    monkeypatch.setattr(llm_retry, "sleep", fake_sleep)
    return waited


def _policy(**kw):
    kw.setdefault("rand", lambda: 0.5)  # zero jitter
    return RetryPolicy(**kw)


@pytest.mark.parametrize(
    ("status", "body", "kind"),
    [
        (503, "", OVERLOAD),
        (529, "overloaded", OVERLOAD),
        (502, "", OVERLOAD),
        (429, "slow down", RATE_LIMIT),
        (429, '{"error": {"code": "insufficient_quota"}}', QUOTA),
        (402, "", QUOTA),
        (400, "bad request", FATAL),
        (401, "", FATAL),
        (500, "", FATAL),
    ],
)
def test_classify_status(status, body, kind):
    assert llm_retry.classify_status(status, body) == kind


def test_overload_backoff_doubles_to_cap():
    p = _policy(base_delay=2, max_delay=30, max_attempts=10)
    assert [p.backoff(OVERLOAD, n) for n in range(1, 7)] == [2, 4, 8, 16, 30, 30]


def test_jitter_stays_within_bounds_and_cap():
    low = _policy(base_delay=4, max_delay=30, rand=lambda: 0.0)
    high = _policy(base_delay=4, max_delay=30, rand=lambda: 1.0)
    assert low.backoff(OVERLOAD, 1) == pytest.approx(3.0)
    assert high.backoff(OVERLOAD, 1) == pytest.approx(5.0)
    # Jitter never pushes a capped delay above the cap.
    assert high.backoff(OVERLOAD, 5) == 30


def test_rate_limit_starts_longer_and_has_fewer_attempts():
    p = _policy(max_attempts=4, rate_limit_delay=15, max_delay=30)
    assert p.delay_after(RATE_LIMIT, 1) == 15
    assert p.delay_after(RATE_LIMIT, 2) is None
    assert p.delay_after(OVERLOAD, 3) is not None
    assert p.delay_after(OVERLOAD, 4) is None


def test_quota_and_fatal_are_never_retried():
    p = _policy(max_attempts=5)
    assert p.delay_after(QUOTA, 1) is None
    assert p.delay_after(FATAL, 1) is None


def test_retry_after_is_honoured_or_fails_fast():
    p = _policy(max_attempts=3, max_delay=30)
    assert p.delay_after_status(429, 1, headers={"Retry-After": "7"}) == 7
    assert p.delay_after_status(503, 1, headers={"retry-after-ms": "1500"}) == 1.5
    assert p.delay_after_status(429, 1, headers={"Retry-After": "120"}) is None


def test_retry_after_http_date():
    when = email.utils.formatdate(1_000_010, usegmt=True)
    assert llm_retry.parse_retry_after({"Retry-After": when}, now=1_000_000) == pytest.approx(10)
    assert llm_retry.parse_retry_after({"Retry-After": "soon"}) is None
    assert llm_retry.parse_retry_after(None) is None


def test_no_retry_after_output_delivered():
    assert _policy().delay_after(OVERLOAD, 1, output_delivered=True) is None


def test_settings_are_read_and_clamped(fake_settings):
    fake_settings.update({
        "llm_retry_max_attempts": 99,
        "llm_retry_base_delay_seconds": "abc",
        "llm_retry_max_delay_seconds": -5,
        "llm_rate_limit_retry_delay_seconds": 3,
    })
    p = RetryPolicy.from_settings()
    assert p.max_attempts == llm_retry.MAX_ATTEMPTS
    assert p.base_delay == llm_retry.DEFAULT_BASE_DELAY_SECONDS
    assert p.max_delay == 0
    assert p.rate_limit_delay == 3
    # A caller's explicit attempt count wins over the setting.
    assert RetryPolicy.from_settings(1).max_attempts == 1


class _Response:
    def __init__(self, status, body="", headers=None, payload=None):
        self.status_code = status
        self.is_success = 200 <= status < 300
        self.text = body
        self.headers = dict(headers or {})
        self._payload = payload

    def json(self):
        return self._payload


# llm_call_async catches httpx exception classes; with httpx stubbed out (it is
# optional in the test environment) those handlers cannot run.
needs_httpx = pytest.mark.skipif(
    not isinstance(getattr(httpx, "ConnectError", None), type),
    reason="httpx is not installed",
)


def _ok():
    return _Response(200, payload={"choices": [{"message": {"role": "assistant", "content": "done"}}]})


def _run(monkeypatch, responses, **kwargs):
    calls = []

    async def fake_post(client, url, headers, **kw):
        calls.append(url)
        item = responses[len(calls) - 1]
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(llm_core, "httpx_post_kimi_aware_async", fake_post)
    monkeypatch.setattr(llm_core, "_get_http_client", lambda: object())
    monkeypatch.setattr(llm_core, "_is_host_dead", lambda url: False)
    monkeypatch.setattr(llm_core, "_mark_host_dead", lambda url: False)
    llm_core._response_cache.clear()
    coro = llm_core.llm_call_async(
        "http://retry.test/v1/chat/completions", "retry-model",
        [{"role": "user", "content": "q"}], max_tokens=0, **kwargs,
    )
    return calls, coro


@needs_httpx
def test_call_retries_overload_with_backoff(monkeypatch, fake_settings, sleeps):
    monkeypatch.setattr(llm_retry.random, "random", lambda: 0.5)
    calls, coro = _run(monkeypatch, [_Response(503, "loading model"), _Response(503), _ok()])
    assert asyncio.run(coro) == "done"
    assert len(calls) == 3
    assert sleeps == [2.0, 4.0]


@needs_httpx
def test_call_retries_connect_error(monkeypatch, fake_settings, sleeps):
    calls, coro = _run(monkeypatch, [httpx.ConnectError("refused"), _ok()])
    assert asyncio.run(coro) == "done"
    assert len(calls) == 2 and len(sleeps) == 1


@needs_httpx
def test_call_does_not_retry_quota(monkeypatch, fake_settings, sleeps):
    calls, coro = _run(monkeypatch, [_Response(429, '{"error":{"code":"insufficient_quota"}}'), _ok()])
    with pytest.raises(HTTPException) as err:
        asyncio.run(coro)
    assert err.value.status_code == 429
    assert len(calls) == 1 and sleeps == []


@needs_httpx
def test_call_fails_fast_on_long_retry_after(monkeypatch, fake_settings, sleeps):
    calls, coro = _run(monkeypatch, [_Response(429, "", {"Retry-After": "3600"}), _ok()])
    with pytest.raises(HTTPException):
        asyncio.run(coro)
    assert len(calls) == 1 and sleeps == []


@needs_httpx
def test_call_honours_short_retry_after(monkeypatch, fake_settings, sleeps):
    calls, coro = _run(monkeypatch, [_Response(429, "", {"Retry-After": "4"}), _ok()])
    assert asyncio.run(coro) == "done"
    assert sleeps == [4.0]


@needs_httpx
def test_call_respects_attempts_setting_and_caller(monkeypatch, fake_settings, sleeps):
    fake_settings["llm_retry_max_attempts"] = 2
    calls, coro = _run(monkeypatch, [_Response(503)] * 3)
    with pytest.raises(HTTPException):
        asyncio.run(coro)
    assert len(calls) == 2

    calls, coro = _run(monkeypatch, [_Response(503)] * 3, max_retries=1)
    with pytest.raises(HTTPException):
        asyncio.run(coro)
    assert len(calls) == 1


def test_anthropic_payload_without_budget_uses_default_setting(fake_settings):
    fake_settings["default_max_output_tokens"] = 12_345
    payload = llm_core._build_anthropic_payload("claude-x", [{"role": "user", "content": "q"}], 0.5, 0)
    assert payload["max_tokens"] == 12_345

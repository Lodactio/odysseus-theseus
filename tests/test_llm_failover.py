"""Failover decision table (src.llm_failover) and its use by the fallback chains."""
import asyncio

import httpx
import pytest
from fastapi import HTTPException

from src import llm_core, llm_failover
from src import utility_model_health as health_mod


@pytest.fixture(autouse=True)
def _defaults(monkeypatch):
    monkeypatch.setattr(llm_failover, "_setting", lambda key, default: default)
    monkeypatch.setattr(llm_core, "_is_host_dead", lambda url: False)
    health_mod.health.reset()
    yield
    health_mod.health.reset()


# --- the table -------------------------------------------------------------

@pytest.mark.parametrize(
    ("error", "cause", "switch"),
    [
        (HTTPException(401, "xAI rejected the API key"), llm_failover.AUTH, True),
        (HTTPException(403, "denied access (403)"), llm_failover.AUTH, True),
        (HTTPException(400, "API key not valid. Please pass a valid API key."), llm_failover.AUTH, True),
        (HTTPException(402, "payment required"), llm_failover.QUOTA, True),
        (HTTPException(429, "insufficient_quota: You exceeded your quota"), llm_failover.QUOTA, True),
        (HTTPException(429, "rate-limited the request (429)"), llm_failover.RATE_LIMIT, True),
        (HTTPException(503, "Cannot reach host"), llm_failover.OVERLOAD, True),
        (HTTPException(529, "overloaded"), llm_failover.OVERLOAD, True),
        (HTTPException(500, "internal error"), llm_failover.OVERLOAD, True),
        (HTTPException(408, "request timeout"), llm_failover.OVERLOAD, True),
        (httpx.ConnectError("refused"), llm_failover.UNREACHABLE, True),
        (HTTPException(404, "check the base URL and model name"), llm_failover.NOT_FOUND, True),
        (HTTPException(400, "The model `foo` does not exist"), llm_failover.NOT_FOUND, True),
        (HTTPException(400, "Unsupported parameter: 'reasoning_effort'"), llm_failover.UNSUPPORTED, True),
        (HTTPException(422, "Extra inputs are not permitted"), llm_failover.UNSUPPORTED, True),
        (HTTPException(400, "This model's maximum context length is 8192 tokens"), llm_failover.CONTEXT_OVERFLOW, False),
        (HTTPException(500, "context_length_exceeded"), llm_failover.CONTEXT_OVERFLOW, False),
        (HTTPException(413, "payload too large"), llm_failover.CONTEXT_OVERFLOW, False),
        (HTTPException(400, "messages: field required"), llm_failover.INVALID_REQUEST, False),
        (HTTPException(422, "validation failed"), llm_failover.INVALID_REQUEST, False),
        (HTTPException(400, "The response was filtered due to the content_filter"), llm_failover.CONTENT_FILTER, False),
        (HTTPException(400, "rejected as a result of our safety system"), llm_failover.CONTENT_FILTER, False),
        (RuntimeError("something odd"), llm_failover.UNKNOWN, True),
    ],
)
def test_table_classifies_each_cause(error, cause, switch):
    status, text, transport = llm_failover.error_signals(error)
    assert llm_failover.classify_cause(status, text, transport) == cause
    decided, reason = llm_failover.should_fail_over(error)
    assert decided is switch
    assert reason.startswith(cause)


def test_sse_error_chunk_is_classified():
    chunk = 'event: error\ndata: {"status": 400, "text": "maximum context length is 4096"}\n\n'
    assert llm_failover.should_fail_over(chunk) == (False, "context_overflow (HTTP 400)")
    chunk = 'event: error\ndata: {"status": 503, "error": "down"}\n\n'
    assert llm_failover.should_fail_over(chunk) == (True, "overload (HTTP 503)")


def test_sync_llm_call_embedded_status_wins_over_wrapper_502():
    error = HTTPException(502, "Upstream http://x/v1/chat/completions -> 400: {\"error\": \"bad\"}")
    assert llm_failover.should_fail_over(error) == (False, "invalid_request (HTTP 400)")


def test_context_overflow_switches_when_a_larger_window_follows():
    error = HTTPException(400, "maximum context length is 8192 tokens")
    assert llm_failover.should_fail_over(error, larger_window_available=True)[0] is True


def test_invalid_request_setting_restores_switching(monkeypatch):
    monkeypatch.setattr(
        llm_failover, "_setting",
        lambda key, default: True if key == llm_failover.FAILOVER_ON_INVALID_REQUEST_KEY else default,
    )
    assert llm_failover.should_fail_over(HTTPException(400, "bad"))[0] is True
    # The setting does not touch the other stay causes.
    assert llm_failover.should_fail_over(HTTPException(400, "content_filter"))[0] is False


# --- the helpers -----------------------------------------------------------

CANDS = [("http://a/v1", "primary", {}), ("http://b/v1", "backup", {})]


def _async_chain(monkeypatch, primary_error):
    calls = []

    async def fake_call(url, model, messages, **kw):
        calls.append(model)
        if model == "primary":
            raise primary_error
        return "ok"

    monkeypatch.setattr(llm_core, "llm_call_async", fake_call)
    return calls


def test_async_fallback_switches_on_auth(monkeypatch):
    calls = _async_chain(monkeypatch, HTTPException(401, "bad key"))
    assert asyncio.run(llm_core.llm_call_async_with_fallback(CANDS, [])) == "ok"
    assert calls == ["primary", "backup"]


def test_async_fallback_stays_on_invalid_request_and_still_records_health(monkeypatch):
    recorded = []
    monkeypatch.setattr(
        health_mod.health, "record_failure",
        lambda owner, url, model, error: recorded.append((model, error.status_code)),
    )
    calls = _async_chain(monkeypatch, HTTPException(400, "messages: field required"))
    with pytest.raises(HTTPException) as exc:
        asyncio.run(llm_core.llm_call_async_with_fallback(CANDS, []))
    assert exc.value.status_code == 400
    assert calls == ["primary"]
    assert recorded == [("primary", 400)]


def test_async_fallback_keeps_switching_on_unsupported_parameter(monkeypatch):
    calls = _async_chain(monkeypatch, HTTPException(400, "Unsupported parameter: 'temperature'"))
    assert asyncio.run(llm_core.llm_call_async_with_fallback(CANDS, [])) == "ok"
    assert calls == ["primary", "backup"]


def test_async_fallback_context_overflow_uses_larger_window_only(monkeypatch):
    windows = {"primary": 8192, "backup": 8192}
    monkeypatch.setattr(
        "src.model_context.get_context_length_known",
        lambda url, model: (windows[model], True),
    )
    overflow = HTTPException(400, "This model's maximum context length is 8192 tokens")
    calls = _async_chain(monkeypatch, overflow)
    with pytest.raises(HTTPException):
        asyncio.run(llm_core.llm_call_async_with_fallback(CANDS, []))
    assert calls == ["primary"]

    windows["backup"] = 131072
    calls.clear()
    assert asyncio.run(llm_core.llm_call_async_with_fallback(CANDS, [])) == "ok"
    assert calls == ["primary", "backup"]


def test_sync_fallback_stays_on_content_filter(monkeypatch):
    calls = []

    def fake_call(url, model, messages, **kw):
        calls.append(model)
        raise HTTPException(502, f"Upstream {url} -> 400: content_policy_violation")

    monkeypatch.setattr(llm_core, "llm_call", fake_call)
    with pytest.raises(HTTPException):
        llm_core.llm_call_with_fallback(CANDS, [])
    assert calls == ["primary"]


def test_route_fallback_allowlisted_status_still_needs_the_table(monkeypatch):
    calls = []

    async def fake_call(url, model, messages, **kw):
        calls.append(model)
        if model == "primary":
            raise HTTPException(500, "context_length_exceeded")
        return "ok"

    monkeypatch.setattr(llm_core, "llm_call_async", fake_call)
    with pytest.raises(HTTPException):
        asyncio.run(llm_core.llm_call_async_with_route_fallback(CANDS, [], fallback_statuses={500}))
    assert calls == ["primary"]


def _stream(monkeypatch, primary_chunks, **kwargs):
    async def fake_stream(url, model, messages, **kw):
        chunks = primary_chunks if model == "primary" else ['data: {"delta": "hi"}\n\n', "data: [DONE]\n\n"]
        for chunk in chunks:
            yield chunk

    monkeypatch.setattr(llm_core, "stream_llm", fake_stream)

    async def run():
        return [c async for c in llm_core.stream_llm_with_fallback(CANDS, [], **kwargs)]

    return asyncio.run(run())


def test_stream_switches_on_quota_before_output(monkeypatch):
    chunks = _stream(monkeypatch, ['event: error\ndata: {"status": 402, "text": "payment required"}\n\n'])
    assert any('"fallback"' in c for c in chunks)
    assert any('"delta": "hi"' in c for c in chunks)


def test_stream_stays_on_content_filter(monkeypatch):
    err = 'event: error\ndata: {"status": 400, "text": "blocked by content_filter"}\n\n'
    assert _stream(monkeypatch, [err]) == [err]


def test_stream_never_switches_after_output_was_delivered(monkeypatch):
    err = 'event: error\ndata: {"status": 503, "text": "down"}\n\n'
    chunks = _stream(monkeypatch, ['data: {"delta": "partial"}\n\n', err])
    assert chunks == ['data: {"delta": "partial"}\n\n', err]

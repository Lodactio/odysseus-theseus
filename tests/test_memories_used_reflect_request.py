"""A reply lists only the memories and documents the model received (#137)."""
import copy
import json
from types import SimpleNamespace

import pytest

from routes import chat_helpers
from src import context_receipts, llm_core
from src.clean_agent_preview import conversation, provider_request_messages, provider_wire_messages
from src.chat_processor import ChatProcessor, MemoryUse

pytestmark = pytest.mark.area_routes

MEMORY = {"id": "m1", "text": "User likes <<<green>>> tea", "category": "preference", "pinned": True}
DOCUMENT = {"document": "Retention is seven years. " * 20,
            "metadata": {"filename": "policy.txt"}, "similarity": 0.9}


def _context():
    processor = ChatProcessor(
        memory_manager=SimpleNamespace(load=lambda owner=None: [dict(MEMORY, category="identity")]),
        personal_docs_manager=SimpleNamespace(
            rag_manager=SimpleNamespace(search=lambda *a, **k: [DOCUMENT])),
    )
    use = MemoryUse()
    preface, _, _ = processor.build_context_preface(
        "what is my retention policy", SimpleNamespace(), memory_use=use, owner="tester")
    return preface, use


def _without(preface, source):
    return [m for m in preface if not (m.get("metadata") or {}).get("source", "").startswith(source)]


def test_only_context_left_in_the_request_is_listed():
    preface, use = _context()
    context_receipts.received(_without(_without(preface, "saved memory"), "retrieved documents"))
    assert use.received == [] and use.documents == [] and use.take_uncounted() == []

    context_receipts.received(_without(preface, "retrieved documents"))
    assert [m["text"] for m in use.received] == [MEMORY["text"]]
    assert use.documents == []

    # A copy of the request still reports, and nothing is listed or counted twice.
    context_receipts.received(copy.deepcopy(preface))
    context_receipts.received(preface)
    assert len(use.received) == 1
    assert [s["filename"] for s in use.documents] == ["policy.txt"]
    assert use.take_uncounted() == ["m1"] and use.take_uncounted() == []


def test_a_memory_truncated_away_is_not_listed():
    preface, use = _context()
    message = next(m for m in preface if (m.get("metadata") or {}).get("source", "").startswith("saved memory"))
    context_receipts.received([dict(message, content=message["content"][:40])])
    assert use.received == []
    json.dumps(message)  # what a message carries stays serializable


def test_the_compact_runtime_keeps_the_report_but_does_not_send_it():
    preface, use = _context()
    rebuilt = provider_request_messages([
        *preface, {"role": "user", "content": "what is my retention policy"},
    ])
    assert all("metadata" not in m for m in provider_wire_messages(rebuilt))
    context_receipts.received(rebuilt)
    assert [m["text"] for m in use.received] == [MEMORY["text"]]


def test_compact_conversation_keeps_typed_context_out_of_user_intent():
    preface, use = _context()
    authored = {"role": "user", "content": "what is my retention policy"}
    original = copy.deepcopy([*preface, authored])

    messages = conversation(None, [*preface, authored])
    typed = conversation(None, [*preface, authored], typed_only=True)

    assert [*preface, authored] == original
    assert typed == [authored]
    assert messages[-1] == authored
    assert any(m.get("role") == "server_context" and "tea" in m.get("content", "") for m in messages)
    assert any(m.get("role") == "server_context" and "Retention" in m.get("content", "") for m in messages)
    context_receipts.received(messages)
    assert [m["text"] for m in use.received] == [MEMORY["text"]]
    assert [d["filename"] for d in use.documents] == ["policy.txt"]


@pytest.mark.parametrize("answers", [True, False])
async def test_streaming_reports_only_requests_the_model_answered(monkeypatch, answers):
    preface, use = _context()

    async def fake_stream(url, model, messages, **kwargs):
        if answers:
            yield 'data: {"delta": "hello"}\n\n'
            yield "data: [DONE]\n\n"
        else:
            yield 'event: error\ndata: {"error": "down", "status": 500}\n\n'

    monkeypatch.setattr(llm_core, "stream_llm", fake_stream)
    async for _ in llm_core.stream_llm_with_fallback([("http://x/v1", "m", {})], preface):
        pass
    assert bool(use.received) is answers
    assert bool(use.documents) is answers


async def test_lists_are_sent_and_counted_once_the_model_answers():
    preface, use = _context()
    counted = []
    processor = SimpleNamespace(count_memory_use=counted.extend)
    ctx = SimpleNamespace(memory_use=use, used_memories=use.received, rag_sources=use.documents)

    async def reply():
        yield "data: early\n\n"
        context_receipts.received(preface)
        yield "data: first\n\n"
        yield "data: second\n\n"

    chunks = [c async for c in chat_helpers.report_received_context(ctx, processor, reply())]
    assert chunks[0] == "data: early\n\n"
    assert [json.loads(c[6:])["type"] for c in chunks[1:3]] == ["rag_sources", "memories_used"]
    assert chunks[3:] == ["data: first\n\n", "data: second\n\n"]
    assert counted == ["m1"]


def _http_answering(monkeypatch, lines, sent):
    """Serve ``lines`` to stream_llm and keep the request body it built."""
    class Response:
        status_code = 200
        is_success = True
        headers = {}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def aiter_lines(self):
            for line in lines:
                yield line

        async def aread(self):
            return b""

    class Client:
        def stream(self, method, url, **kwargs):
            sent.append(json.dumps(kwargs.get("json")))
            return Response()

    monkeypatch.setattr(llm_core, "_get_http_client", lambda: Client())
    monkeypatch.setattr(llm_core, "_is_host_dead", lambda _url: False)


def _sse(*events):
    return [f"data: {json.dumps(e)}" for e in events]


NATIVE = {
    "anthropic": (
        "https://api.anthropic.com/v1", "claude-sonnet-4-6",
        _sse({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Hi"}},
             {"type": "message_stop"}),
    ),
    "ollama": (
        "http://localhost:11434/api/chat", "llama3",
        [json.dumps({"message": {"content": "Hi"}, "done": False}),
         json.dumps({"message": {"content": ""}, "done": True})],
    ),
    "cut off after text": (
        "http://x/v1", "m",
        _sse({"choices": [{"delta": {"content": "Hi"}}]}, {"error": {"message": "lost"}}),
    ),
}


@pytest.mark.parametrize("case", NATIVE)
async def test_native_providers_and_cut_off_replies_report(monkeypatch, case):
    url, model, lines = NATIVE[case]
    preface, use = _context()
    sent = []
    _http_answering(monkeypatch, lines, sent)
    messages = [*preface, {"role": "user", "content": "what is my retention policy"}]
    async for _ in llm_core.stream_llm_with_fallback([(url, model, {})], messages):
        pass
    assert "tea" in sent[0] and "carries" not in sent[0]
    assert len(use.received) == 1 and len(use.documents) == 1


async def test_a_cached_reply_still_reports(monkeypatch):
    preface, use = _context()

    async def answer(*args, **kwargs):
        return "cached answer", "m"

    monkeypatch.setattr(llm_core, "llm_call_async", answer)
    await llm_core.llm_call_async_with_route_fallback(
        [("http://x/v1", "m", {})], preface, fallback_statuses=())
    assert len(use.received) == 1


@pytest.mark.parametrize("payload,listed", [
    ({"choices": [{"delta": {"content": "Seven years."}}]}, True),
    ({"error": "the model stopped"}, False),
])
async def test_compact_runtime_reports_on_output_not_on_http_200(monkeypatch, payload, listed):
    from src import clean_agent_preview as module
    from src.tool_policy import ToolPolicy
    from src.turn_contract import resolve_full_inventory_contract

    sent = []

    class Response:
        status_code = 200
        async def __aenter__(self): return self
        async def __aexit__(self, *exc): pass
        def raise_for_status(self): pass
        async def aiter_lines(self):
            yield "data: " + json.dumps(payload)
            yield "data: [DONE]"

    class Client:
        def __init__(self, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *exc): pass
        def stream(self, *args, **kwargs):
            sent.append(json.dumps(kwargs["json"]))
            return Response()

    monkeypatch.setattr(module.httpx, "AsyncClient", Client)
    preface, use = _context()
    async for _ in module.stream_preview(
        endpoint_url="http://test", model="odysseus-test",
        messages=[*preface, {"role": "user", "content": "what is my retention policy"}],
        headers={}, turn_contract=resolve_full_inventory_contract(schemas=[], policy=ToolPolicy()),
        session_id="receipts", owner="tester", disabled_tools=set(), tool_policy=ToolPolicy(),
    ):
        pass
    assert "tea" in sent[0] and "carries" not in sent[0]
    assert bool(use.received) is listed

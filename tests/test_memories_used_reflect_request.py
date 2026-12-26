"""A reply lists only the memories and documents the model received (#137)."""
import copy
import json
from types import SimpleNamespace

import pytest

from routes import chat_helpers
from src import context_receipts, llm_core
from src.clean_agent_preview import provider_request_messages, provider_wire_messages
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
    rebuilt = provider_request_messages(preface)
    assert all("metadata" not in m for m in provider_wire_messages(rebuilt))
    context_receipts.received(rebuilt)
    assert [m["text"] for m in use.received] == [MEMORY["text"]]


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

"""Regression: auto memory extraction must survive a runtime vector-store
failure.

A failing index falls through to the text comparison, and the facts are saved.
"""

import asyncio
import threading

import src.llm_core
import src.event_bus
from services.memory.memory_extractor import extract_and_store


class _FakeSession:
    """Minimal session: two-message history so extraction proceeds."""

    owner = "alice"
    session_id = "sess-1"

    def get_context_messages(self):
        return [
            {"role": "user", "content": "I live in Lisbon. I prefer tea over coffee."},
            {"role": "assistant", "content": "Noted."},
        ]


class _BrokenVectorStore:
    """Healthy at init, but every embedding-backed op raises at runtime."""

    healthy = True

    def find_similar(self, text, threshold=0.72, owner=None):
        raise RuntimeError("embedding backend unavailable")


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_extraction_persists_facts_when_vector_store_fails_at_runtime(memory_store, monkeypatch):
    facts_json = (
        '[{"text": "Alice lives in Lisbon", "category": "fact", "evidence": "I live in Lisbon"}, '
        '{"text": "Alice prefers tea over coffee", "category": "preference", "evidence": "I prefer tea over coffee"}]'
    )

    async def _fake_llm(url, model, messages, **kwargs):
        return facts_json

    monkeypatch.setattr(src.llm_core, "llm_call_async", _fake_llm)
    # fire_event touches an async event loop / disk — neutralize it.
    monkeypatch.setattr(src.event_bus, "fire_event", lambda *a, **k: None)

    mgr = memory_store.memories

    _run(extract_and_store(
        _FakeSession(),
        mgr,
        _BrokenVectorStore(),
        endpoint_url="http://x",
        model="m",
        headers=None,
    ))

    stored = mgr.load(owner="alice")
    texts = {e["text"] for e in stored}

    # The bug lost ALL of them (save() was never reached); both must survive.
    assert "Alice lives in Lisbon" in texts
    assert "Alice prefers tea over coffee" in texts


def test_healthy_vector_store_still_dedups_normally(memory_store, monkeypatch):
    """Control: a match with the user's own memory is a duplicate."""

    async def _fake_llm(url, model, messages, **kwargs):
        return '[{"text": "Alice lives in Lisbon", "category": "fact", "evidence": "I live in Lisbon"}]'

    monkeypatch.setattr(src.llm_core, "llm_call_async", _fake_llm)
    monkeypatch.setattr(src.event_bus, "fire_event", lambda *a, **k: None)

    mgr = memory_store.memories
    # Seed alice's own memory (persisted so load_all sees it) and point
    # find_similar at its real id.
    seeded = mgr.add("Alice's home city is Lisbon", source="auto", owner="alice")

    class _DedupVectorStore:
        healthy = True

        def find_similar(self, text, threshold=0.72, owner=None):
            return seeded["id"]  # matches alice's own seeded memory

    _run(extract_and_store(
        _FakeSession(), mgr, _DedupVectorStore(),
        endpoint_url="http://x", model="m", headers=None,
    ))
    # The new fact was deduped against alice's own memory, so only the
    # seeded entry remains (no duplicate added).
    assert [e["text"] for e in mgr.load(owner="alice")] == ["Alice's home city is Lisbon"]


def test_a_slow_embedding_server_does_not_hold_up_everything_else(memory_store, monkeypatch):
    """#127: the event loop keeps running while the index is searched."""
    async def _fake_llm(url, model, messages, **kwargs):
        return '[{"text": "Alice lives in Lisbon", "category": "fact", "evidence": "I live in Lisbon"}]'

    monkeypatch.setattr(src.llm_core, "llm_call_async", _fake_llm)
    monkeypatch.setattr(src.event_bus, "fire_event", lambda *a, **k: None)
    other_work = threading.Event()

    class _SlowVectorStore:
        healthy = True
        ran_meanwhile = None

        def find_similar(self, text, threshold=0.72, owner=None):
            self.ran_meanwhile = other_work.wait(10)
            return None

    vector = _SlowVectorStore()

    async def both():
        saving = asyncio.create_task(extract_and_store(
            _FakeSession(), memory_store.memories, vector, endpoint_url="http://x", model="m"))
        while not saving.done():
            if vector.ran_meanwhile is None:
                await asyncio.sleep(0.05)
                other_work.set()
            else:
                await saving

    _run(both())
    assert vector.ran_meanwhile
    assert "Alice lives in Lisbon" in {m["text"] for m in memory_store.memories.load("alice")}

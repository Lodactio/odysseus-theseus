"""Regression: a user's fact is only a duplicate of their own memories, and
automatic extraction leaves other people's and shared ones alone.
"""
import asyncio
import importlib.util
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_extractor():
    # Load services/memory/memory_extractor.py directly by path so we don't
    # trigger services/__init__ (which imports the search stack and its heavy
    # optional deps). The module's only module-level imports are stdlib; its
    # src.llm_core / src.event_bus imports are lazy and stubbed/guarded.
    path = ROOT / "services" / "memory" / "memory_extractor.py"
    spec = importlib.util.spec_from_file_location("memory_extractor_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _install_llm_stub(monkeypatch, facts_json):
    mod = types.ModuleType("src.llm_core")

    async def llm_call_async(*a, **k):
        return facts_json

    mod.llm_call_async = llm_call_async
    # Use monkeypatch.setitem so sys.modules is restored at teardown. A raw
    # assignment here permanently replaced the real src.llm_core with this
    # stripped stub, leaking "My home is in Lisbon" (and hiding _detect_provider)
    # into every later-collected test that imports the real module.
    src_pkg = sys.modules.get("src") or types.ModuleType("src")
    monkeypatch.setitem(sys.modules, "src", src_pkg)
    monkeypatch.setitem(sys.modules, "src.llm_core", mod)


class FakeSession:
    def __init__(self, owner):
        self.owner = owner

    def get_context_messages(self):
        return [
            {"role": "user", "content": "My home is in Lisbon. My role is architect."},
            {"role": "assistant", "content": "Noted."},
        ]


class FakeVector:
    """Healthy index whose find_similar always gives the same answer."""
    healthy = True

    def __init__(self, match_id=None):
        self._match_id = match_id

    def find_similar(self, text, threshold=0.92, owner=None):
        return self._match_id


def _extract(session, store, vector):
    module = _load_extractor()
    asyncio.run(module.extract_and_store(
        session, store.memories, vector, endpoint_url="http://x", model="m"))


def test_a_match_that_is_not_the_users_own_does_not_drop_their_fact(monkeypatch, memory_store):
    other = memory_store.memories.add("I live in Lisbon", owner="alice")
    _install_llm_stub(monkeypatch, '[{"text":"My home is in Lisbon","evidence":"My home is in Lisbon"}]')

    _extract(FakeSession(owner="bob"), memory_store, FakeVector(other["id"]))

    assert "My home is in Lisbon" in {r["text"] for r in memory_store.memories.load("bob")}


def test_identity_auto_pin_stops_after_first_five_for_owner(monkeypatch, memory_store):
    memory_store.memories.add_many([
        {"text": f"Seed identity {idx}", "category": "identity", "pinned": True} for idx in range(5)
    ], owner="alice")
    _install_llm_stub(
        monkeypatch,
        '[{"text": "User works as an architect", "category": "identity", "evidence": "My role is architect"}]',
    )

    _extract(FakeSession(owner="alice"), memory_store, FakeVector())

    rows = memory_store.memories.load("alice")
    added = next(r for r in rows if r["text"] == "User works as an architect")
    assert added["category"] == "identity" and not added["pinned"]
    assert sum(1 for r in rows if r["category"] == "identity" and r["pinned"]) == 5


class NameSession(FakeSession):
    def get_context_messages(self):
        return [{"role": "user", "content": "My name is Alex Morgan."},
                {"role": "assistant", "content": "Noted."}]


NAME = '[{"text":"Name is Alex Morgan","evidence":"My name is Alex Morgan"}]'


@pytest.mark.parametrize("vector_match", [False, True])
def test_name_refinement_never_rewrites_a_memory_nobody_owns(monkeypatch, memory_store, vector_match):
    legacy = memory_store.memories.add("Name is Alex")
    _install_llm_stub(monkeypatch, NAME)
    _extract(NameSession("bob"), memory_store, FakeVector(legacy["id"] if vector_match else None))
    texts = {row["id"]: row["text"] for row in memory_store.memories.load_all()}
    assert texts[legacy["id"]] == "Name is Alex"
    assert "Name is Alex Morgan" in {row["text"] for row in memory_store.memories.load("bob")}


@pytest.mark.parametrize("source, kept", [("auto", ["Name is Alex Morgan"]), ("user", ["Name is Alex"])])
def test_a_fuller_name_replaces_a_guess_but_not_what_a_person_wrote(monkeypatch, memory_store, source, kept):
    entry = memory_store.memories.add("Name is Alex", owner="bob", source=source)
    _install_llm_stub(monkeypatch, NAME)
    _extract(NameSession("bob"), memory_store, FakeVector())
    rows = memory_store.memories.load("bob")
    assert [r["text"] for r in rows if r["id"] == entry["id"]] == kept
    assert [e["text"] for e in memory_store.memories.past("bob")] == (["Name is Alex"] if source == "auto" else [])

"""Tests for the memory provider interface and native adapter."""

import asyncio
from types import SimpleNamespace

import pytest

from tests.helpers.memory_store import install_memory_index


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def env(memory_store, monkeypatch):
    from src.memory_provider import NativeMemoryProvider
    from src.memory_vector import MemoryVectorStore

    client, _embedder = install_memory_index(monkeypatch)
    index = MemoryVectorStore(memory_store.memories)
    return SimpleNamespace(memories=memory_store.memories, client=client, index=index,
                           provider=NativeMemoryProvider(memory_store.memories, index))


def test_native_provider_remember_writes_native_memory_and_index(env):
    record = run(env.provider.remember(
        "User prefers concise responses",
        owner="alice",
        session_id="session-1",
        category="preference",
        metadata={"confidence": 0.9},
    ))

    stored, = env.memories.load(owner="alice")
    assert stored["id"] == record.id
    assert stored["text"] == "User prefers concise responses"
    assert stored["category"] == "preference"
    assert stored["session_id"] == "session-1"
    assert record.metadata["confidence"] == 0.9
    env.index.catch_up()
    assert [hit["memory_id"] for hit in env.index.search("concise", 5, "alice")] == [record.id]


def test_native_provider_recall_finds_ones_own_among_closer_ones_of_others(env):
    """#135: the filter ran after the ranking, on a handful of results."""
    mine = run(env.provider.remember("green tea in the evening", owner="alice"))
    for i in range(40):
        env.memories.add(f"green tea {i}", owner="bob")
    env.index.catch_up()

    hits = run(env.provider.recall("green tea", owner="alice", top_k=5))

    assert [hit.memory.id for hit in hits] == [mine.id]
    assert hits[0].provider_id == "native"
    assert hits[0].score is not None


def test_native_provider_recall_falls_back_to_keyword_search(memory_store):
    from src.memory_provider import NativeMemoryProvider

    provider = NativeMemoryProvider(memory_store.memories)
    saved = run(provider.remember(
        "Alice prefers markdown notes",
        owner="alice",
        category="preference",
    ))

    hits = run(provider.recall("markdown preference", owner="alice", top_k=3))

    assert [hit.memory.id for hit in hits] == [saved.id]
    assert hits[0].score is None


def test_native_provider_recall_says_when_the_index_is_out_of_reach(env, monkeypatch):
    from src.memory_vector import MemoryIndexUnavailable

    def down(*args, **kwargs):
        raise MemoryIndexUnavailable("down")

    monkeypatch.setattr(env.index, "search", down)
    assert run(env.provider.recall("tea", owner="alice")) == [], "nothing is saved, so nothing is missing"
    saved = run(env.provider.remember("Alice drinks tea", owner="alice"))
    assert [hit.memory.id for hit in run(env.provider.recall("tea", owner="alice"))] == [saved.id]
    with pytest.raises(MemoryIndexUnavailable):
        run(env.provider.recall("beverages", owner="alice"))


def test_memory_provider_registry_exposes_only_active_provider_tools():
    from src.memory_provider import MemoryProvider, MemoryProviderRegistry

    class DummyProvider(MemoryProvider):
        def __init__(self, provider_id, enabled=True):
            self.provider_id = provider_id
            self.display_name = provider_id
            self.enabled = enabled

        async def remember(self, text, **kwargs):
            raise NotImplementedError

        async def recall(self, query, **kwargs):
            return []

        async def list_memories(self, **kwargs):
            return []

        async def delete(self, memory_id, **kwargs):
            return False

        def get_tool_schemas(self):
            return [{"name": f"{self.provider_id}_search", "description": "Search memory"}]

    registry = MemoryProviderRegistry([
        DummyProvider("active"),
        DummyProvider("disabled", enabled=False),
    ])

    assert registry.get_tool_schemas() == [
        {"name": "active_search", "description": "Search memory"}
    ]


def test_memory_provider_registry_rejects_tool_name_conflicts():
    from src.memory_provider import MemoryProvider, MemoryProviderRegistry

    class ConflictingProvider(MemoryProvider):
        def __init__(self, provider_id):
            self.provider_id = provider_id
            self.display_name = provider_id

        async def remember(self, text, **kwargs):
            raise NotImplementedError

        async def recall(self, query, **kwargs):
            return []

        async def list_memories(self, **kwargs):
            return []

        async def delete(self, memory_id, **kwargs):
            return False

        def get_tool_schemas(self):
            return [{"name": "memory_search"}]

    registry = MemoryProviderRegistry([
        ConflictingProvider("first"),
        ConflictingProvider("second"),
    ])

    try:
        registry.get_tool_schemas()
    except ValueError as exc:
        assert "memory_search" in str(exc)
    else:
        raise AssertionError("Expected duplicate memory tool names to be rejected")

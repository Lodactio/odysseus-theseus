"""A memory store that cannot be read must never be overwritten (issue #5673).

Reading a damaged memory.json used to answer "no memories", and the next save
replaced the whole file with one entry. Two places can meet that today: the
move from memory.json into the database, and every writer while the database is
not available.
"""
import asyncio
import json

import pytest

from core import memory_move
from src.memory import MemoryStoreUnreadable

_SEED = [
    {"id": "m1", "text": "user prefers dark mode", "owner": "alice"},
    {"id": "m2", "text": "user lives in Berlin", "owner": "alice"},
    {"id": "m3", "text": "bob's cat is called Mila", "owner": "bob"},
]
_GOOD = json.dumps(_SEED, indent=2)


# ── the move ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("damaged", [
    _GOOD[:_GOOD.rindex("]")], '[{"id": "m1", "text": "truncated mid-writ', "{}", "null", "", b"\xff\xfe\x00",
])
def test_the_move_stops_on_a_damaged_file_and_leaves_it(memory_store, damaged):
    data = damaged if isinstance(damaged, bytes) else damaged.encode()
    memory_store.backup.write_bytes(data)

    with pytest.raises(Exception, match="memory.json"):
        with memory_store.engine.begin() as conn:
            memory_move.move_memories(conn)

    assert memory_store.backup.read_bytes() == data
    assert memory_store.memories.load_all() == []

    # Repaired by hand, the next start moves it.
    memory_store.backup.write_text(_GOOD, encoding="utf-8")
    with memory_store.engine.begin() as conn:
        memory_move.move_memories(conn)
    assert {m["id"] for m in memory_store.memories.load_all()} == {"m1", "m2", "m3"}


# ── writers ───────────────────────────────────────────────────────────────

@pytest.fixture
def broken(memory_store):
    memory_store.memories.add_many(_SEED[:2], owner="alice")
    memory_store.memories.add_many(_SEED[2:], owner="bob")
    with memory_store.engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE memory_items RENAME TO away")
    yield memory_store.memories
    with memory_store.engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE away RENAME TO memory_items")
    assert {m["id"] for m in memory_store.memories.load_all()} == {"m1", "m2", "m3"}
    assert not any(m["uses"] for m in memory_store.memories.load_all())


@pytest.mark.parametrize("call", [
    lambda m: m.load("alice"), lambda m: m.load_all(), lambda m: m.past("alice"),
    lambda m: m.add("new", owner="alice"), lambda m: m.edit("m1", owner="alice", text="x"),
    lambda m: m.delete("m1", owner="alice"), lambda m: m.tidy("alice", [], {}, {"m1": None}),
    lambda m: m.purge_account("alice"), lambda m: m.claim_ownerless("alice"),
])
def test_no_answer_is_never_no_memories(broken, call):
    with pytest.raises(MemoryStoreUnreadable):
        call(broken)


def test_counting_a_use_does_not_fail_the_reply(broken):
    broken.increment_uses(["m1"])


def test_agent_memory_add_reports_it(broken, monkeypatch):
    from src import ai_interaction
    monkeypatch.setattr(ai_interaction, "_memory_manager", broken)
    assert "error" in asyncio.run(ai_interaction.do_manage_memory("add\nuser prefers tabs", owner="alice"))


def test_mcp_memory_add_reports_it(broken, monkeypatch):
    import mcp_servers.memory_server as memory_server

    monkeypatch.setattr(memory_server, "_memory_manager", broken)
    monkeypatch.setattr(memory_server, "_initialized", True)
    monkeypatch.setenv("ODYSSEUS_MCP_MEMORY_OWNER", "alice")
    result = asyncio.run(memory_server.call_tool("manage_memory", {"action": "add", "text": "user prefers tabs"}))
    assert result[0].text.startswith("Error:")


def test_native_provider_remember_reports_it(broken):
    from src.memory_provider import NativeMemoryProvider

    with pytest.raises(MemoryStoreUnreadable):
        asyncio.run(NativeMemoryProvider(broken).remember("user prefers tabs", owner="alice"))

"""Memory IDs must survive lookup, approval and persistence without retargeting."""
import json

import pytest

from src import ai_interaction as ai
from src.agent_runtime.authority import ExactOperation
from src.agent_runtime.owned_resources import bind_owned_operation, resolve_owned_operation


@pytest.fixture
def store(memory_store, monkeypatch):
    monkeypatch.setattr(ai, "_memory_manager", memory_store.memories)
    for memory_id, owner, text in (
        ("shared00-bob", "bob", "private marker"),
        ("shared00-alice", "alice", "first marker"),
        ("shared00-other", "alice", "second marker"),
    ):
        memory_store.memories.add_many([{"id": memory_id, "text": text}], owner=owner)
    return memory_store.memories


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["list", "search\nmarker"])
async def test_lookup_returns_full_owner_scoped_ids(store, command):
    result = await ai.do_manage_memory(command, owner="alice")
    assert "`shared00-alice`" in result["results"]
    assert "`shared00-other`" in result["results"]
    assert "shared00-bob" not in result["results"]


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["edit", "delete"])
async def test_ambiguous_or_missing_selectors_leave_store_untouched(store, action):
    manager = store
    before = manager.load_all()
    for selector in ("shared00", "missing", "shared00-bob"):
        content = json.dumps(dict(action=action, memory_id=selector, text="replacement"))
        result = await ai.do_manage_memory(content, owner="alice")
        assert "error" in result
    assert manager.load_all() == before


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["edit", "delete"])
async def test_unique_legacy_prefix_uses_full_id(store, action):
    manager = store
    result = await ai.do_manage_memory(f"{action}\nshared00\nchanged", owner="bob")
    assert result["memory_id"] == "shared00-bob"
    assert len(manager.load(owner="alice")) == 2
    if action == "edit":
        assert manager.load(owner="bob")[0]["text"] == "changed"
    else:
        assert not manager.load(owner="bob")


@pytest.mark.asyncio
async def test_bound_edit_requires_canonical_input_even_for_other_owned_ids(store):
    manager = store
    operation = ExactOperation.normalize("manage_memory", "edit\nshared00-a\nchanged")
    bound = resolve_owned_operation(operation, owner="alice", thread_id="s")
    with bind_owned_operation(bound):
        wrong = await ai.do_manage_memory("edit\nshared00-other\nchanged", owner="alice")
        assert "error" in wrong
        result = await ai.do_manage_memory(bound.execution_input, owner="alice")
    assert result["memory_id"] == "shared00-alice"
    assert [m["text"] for m in manager.load(owner="alice")] == ["changed", "second marker"]


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["list", "search\nmarker", "add\nnew", "edit\nshared00-alice\nchanged", "delete\nshared00-alice"])
async def test_an_unavailable_store_is_said_and_not_changed(store, memory_store, command):
    before = store.load_all()
    with memory_store.engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE memory_items RENAME TO away")
    result = await ai.do_manage_memory(command, owner="alice")
    assert "not available" in result["error"]
    with memory_store.engine.begin() as conn:
        conn.exec_driver_sql("ALTER TABLE away RENAME TO memory_items")
    assert store.load_all() == before


@pytest.mark.asyncio
async def test_a_call_without_an_owner_reaches_nothing_while_sign_in_is_on(store, memory_store):
    memory_store.leave_behind("legacy-local", None)
    before = store.load_all()
    for command in ("delete\nshared00-bob", "edit\nlegacy\nchanged"):
        assert "error" in await ai.do_manage_memory(command)
    assert store.load_all() == before

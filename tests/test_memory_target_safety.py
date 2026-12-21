"""Memory IDs must survive lookup, approval and persistence without retargeting."""
import json
from unittest.mock import Mock

import pytest

from src import ai_interaction as ai
from src.agent_runtime.authority import ExactOperation
from src.agent_runtime.owned_resources import bind_owned_operation, resolve_owned_operation
from src.memory import MemoryManager


@pytest.fixture
def store(tmp_path, monkeypatch):
    manager = MemoryManager(str(tmp_path))
    vector = Mock(healthy=True)
    monkeypatch.setattr(ai, "_memory_manager", manager)
    monkeypatch.setattr(ai, "_memory_vector", vector)
    manager.save([
        {"owner": "bob", "id": "shared00-bob", "text": "private marker"},
        {"owner": "alice", "id": "shared00-alice", "text": "first marker"},
        {"owner": "alice", "id": "shared00-other", "text": "second marker"},
    ])
    return manager, vector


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
    manager, vector = store
    manager.save(manager.load_all() + [{"owner": "alice", "id": None, "text": "malformed"}])
    before = manager.load_all()
    for selector in ("shared00", "missing", "shared00-bob"):
        content = json.dumps(dict(action=action, memory_id=selector, text="replacement"))
        result = await ai.do_manage_memory(content, owner="alice")
        assert "error" in result
    assert manager.load_all() == before
    assert not vector.method_calls


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["edit", "delete"])
async def test_unique_legacy_prefix_uses_full_id_in_store_and_index(store, action):
    manager, vector = store
    result = await ai.do_manage_memory(f"{action}\nshared00\nchanged", owner="bob")
    assert result["memory_id"] == "shared00-bob"
    assert len(manager.load(owner="alice")) == 2
    if action == "edit":
        assert manager.load(owner="bob")[0]["text"] == "changed"
        vector.add.assert_called_once_with("shared00-bob", "changed")
    else:
        assert not manager.load(owner="bob")
        vector.remove.assert_called_once_with("shared00-bob")


@pytest.mark.asyncio
async def test_bound_edit_requires_canonical_input_even_for_other_owned_ids(store):
    manager, _ = store
    operation = ExactOperation.normalize("manage_memory", "edit\nshared00-a\nchanged")
    bound = resolve_owned_operation(operation, owner="alice", thread_id="s")
    with bind_owned_operation(bound):
        wrong = await ai.do_manage_memory("edit\nshared00-other\nchanged", owner="alice")
        assert "error" in wrong
        result = await ai.do_manage_memory(bound.execution_input, owner="alice")
    assert result["memory_id"] == "shared00-alice"
    assert [m["text"] for m in manager.load(owner="alice")] == ["changed", "second marker"]


@pytest.mark.asyncio
async def test_duplicate_full_id_does_not_delete_another_owners_record_or_vector(store):
    manager, vector = store
    manager.save(manager.load_all() + [{"owner": "bob", "id": "shared00-alice", "text": "private"}])
    before = manager.load(owner="bob")
    result = await ai.do_manage_memory("delete\nshared00-alice", owner="alice")
    assert result["action"] == "delete"
    assert manager.load(owner="bob") == before
    assert not vector.method_calls


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["edit", "delete"])
async def test_unreadable_store_is_never_rewritten(store, tmp_path, action):
    _, vector = store
    path = tmp_path / "memory.json"
    path.write_text("[{", encoding="utf-8")
    result = await ai.do_manage_memory(f"{action}\nshared00-alice\nchanged", owner="alice")
    assert "unreadable" in result["error"]
    assert path.read_text(encoding="utf-8") == "[{"
    assert not vector.method_calls


@pytest.mark.asyncio
async def test_legacy_ownerless_call_can_only_change_ownerless_rows(store):
    manager, _ = store
    manager.save(manager.load_all() + [{"id": "legacy-local", "text": "original"}])
    denied = await ai.do_manage_memory("delete\nshared00-bob")
    assert "error" in denied
    result = await ai.do_manage_memory("edit\nlegacy\nchanged")
    assert result["memory_id"] == "legacy-local"
    assert manager.load_all()[-1]["text"] == "changed"

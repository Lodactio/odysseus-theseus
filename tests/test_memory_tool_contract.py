"""Contract tests for the single-step memory search/list tool."""

import pytest

import mcp_servers.memory_server as memory_server
from tests.helpers.memory_store import install_memory_store


@pytest.fixture
def memory_state(tmp_path, monkeypatch):
    store = install_memory_store(tmp_path / "store", monkeypatch, users=("maya", "other"))
    for memory_id, owner, text in (
        ("coffee_roaster-01", "maya", "Harbor Guji arrives Friday."),
        ("other-owner-01", "other", "Private other-owner memory."),
    ):
        store.memories.add_many([{"id": memory_id, "text": text}], owner=owner)
    monkeypatch.setattr(memory_server, "_memory_manager", store.memories)
    monkeypatch.setattr(memory_server, "_initialized", True)
    monkeypatch.setenv("ODYSSEUS_MCP_MEMORY_OWNER", "maya")


@pytest.mark.asyncio
async def test_memory_search_returns_matching_text_and_id(memory_state):
    result = await memory_server.call_tool("manage_memory", {"action": "search", "text": "Harbor Guji"})
    output = result[0].text
    assert "`coffee_r`" in output
    assert "Harbor Guji arrives Friday" in output
    assert "Private other-owner memory" not in output


@pytest.mark.asyncio
async def test_memory_list_is_owner_scoped(memory_state):
    result = await memory_server.call_tool("manage_memory", {"action": "list"})
    output = result[0].text
    assert "Harbor Guji arrives Friday" in output
    assert "Private other-owner memory" not in output

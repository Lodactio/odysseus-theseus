import asyncio

import mcp_servers.memory_server as memory_server
from tests.helpers.memory_store import install_memory_store


def _tool_text(arguments):
    result = asyncio.run(memory_server.call_tool("manage_memory", arguments))
    return result[0].text


def _entry(store, text, owner=None, memory_id=None):
    entry = {"text": text, **({"id": memory_id} if memory_id else {})}
    return store.memories.add_many([entry], owner=owner)[0]


def _configure_server(monkeypatch, manager):
    monkeypatch.setattr(memory_server, "_memory_manager", manager)
    monkeypatch.setattr(memory_server, "_initialized", True)
    for key in memory_server._OWNER_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def test_mcp_memory_uses_configured_owner_for_all_operations(monkeypatch, memory_store):
    manager = memory_store.memories
    _entry(
        memory_store,
        "Alice likes green tea",
        owner="alice",
        memory_id="aaaaaaaa-0000-0000-0000-000000000000",
    )
    bob = _entry(
        memory_store,
        "Bob likes espresso",
        owner="bob",
        memory_id="bbbbbbbb-0000-0000-0000-000000000000",
    )
    _configure_server(monkeypatch, manager)
    monkeypatch.setenv("ODYSSEUS_MCP_MEMORY_OWNER", "alice")

    list_text = _tool_text({"action": "list"})
    assert "Alice likes green tea" in list_text
    assert "Bob likes espresso" not in list_text

    search_text = _tool_text({"action": "search", "text": "likes"})
    assert "Alice likes green tea" in search_text
    assert "Bob likes espresso" not in search_text

    add_text = _tool_text({
        "action": "add",
        "text": "Alice prefers concise notes",
        "category": "preference",
    })
    assert "Memory added" in add_text
    added = next(
        entry for entry in manager.load_all()
        if entry["text"] == "Alice prefers concise notes"
    )
    assert added["owner"] == "alice"

    edit_text = _tool_text({
        "action": "edit",
        "memory_id": bob["id"][:8],
        "text": "Bob changed",
    })
    assert edit_text == "Error: Memory 'bbbbbbbb' not found"
    bob_after_edit = next(
        entry for entry in manager.load_all()
        if entry["id"] == bob["id"]
    )
    assert bob_after_edit["text"] == "Bob likes espresso"

    delete_text = _tool_text({"action": "delete", "memory_id": bob["id"][:8]})
    assert delete_text == "Error: Memory 'bbbbbbbb' not found"
    assert any(entry["id"] == bob["id"] for entry in manager.load_all())


def test_mcp_memory_fails_closed_without_owner_for_owner_scoped_store(monkeypatch, memory_store):
    manager = memory_store.memories
    alice = _entry(memory_store, "Alice private memory", owner="alice", memory_id="aaaaaaaa-0000")
    _entry(memory_store, "Bob private memory", owner="bob", memory_id="bbbbbbbb-0000")
    _configure_server(monkeypatch, manager)
    before = manager.load_all()

    actions = [
        {"action": "list"},
        {"action": "search", "text": "private"},
        {"action": "add", "text": "new ownerless memory"},
        {"action": "edit", "memory_id": alice["id"][:8], "text": "changed"},
        {"action": "delete", "memory_id": alice["id"][:8]},
    ]

    for arguments in actions:
        assert _tool_text(arguments).startswith("Error: Memory MCP owner is not configured")

    assert manager.load_all() == before


def test_mcp_memory_refuses_an_owner_without_an_account(monkeypatch, memory_store):
    _configure_server(monkeypatch, memory_store.memories)
    monkeypatch.setenv("ODYSSEUS_MCP_MEMORY_OWNER", "ghost")
    assert _tool_text({"action": "add", "text": "x"}) == "Error: There is no account named ghost"
    assert memory_store.memories.load_all() == []


def test_mcp_memory_does_not_guess_between_two_memories(monkeypatch, memory_store):
    for end in "12":
        _entry(memory_store, f"memory {end}", owner="alice", memory_id=f"aaaaaaaa-{end}")
    _configure_server(monkeypatch, memory_store.memories)
    monkeypatch.setenv("ODYSSEUS_MCP_MEMORY_OWNER", "alice")
    assert _tool_text({"action": "delete", "memory_id": "aaaaaaaa"}).startswith("Error: More than one")
    assert len(memory_store.memories.load("alice")) == 2


def test_mcp_memory_preserves_ownerless_local_behavior(monkeypatch, tmp_path):
    memory_store = install_memory_store(tmp_path / "solo", monkeypatch, sign_in=False)
    manager = memory_store.memories
    legacy = _entry(
        memory_store,
        "Legacy local memory",
        memory_id="llllllll-0000-0000-0000-000000000000",
    )
    _configure_server(monkeypatch, manager)

    assert "Legacy local memory" in _tool_text({"action": "list"})
    assert "Legacy local memory" in _tool_text({"action": "search", "text": "legacy"})

    add_text = _tool_text({"action": "add", "text": "Another local memory"})
    assert "Memory added" in add_text
    added = next(
        entry for entry in manager.load_all()
        if entry["text"] == "Another local memory"
    )
    assert "owner" not in added

    assert _tool_text({
        "action": "edit",
        "memory_id": legacy["id"][:8],
        "text": "Updated local memory",
    }) == "Memory updated: Updated local memory"
    assert any(entry["text"] == "Updated local memory" for entry in manager.load_all())

    delete_text = _tool_text({"action": "delete", "memory_id": legacy["id"][:8]})
    assert delete_text.startswith("Memory deleted:")
    assert all(entry["id"] != legacy["id"] for entry in manager.load_all())

import asyncio

from src import ai_interaction


def test_manage_memory_delete_blank_id_rejected(memory_store, monkeypatch):
    """Calling delete with a blank memory_id should return an error and not delete the first memory."""
    initial_memories = [
        {"id": "first-mem-1111", "text": "First memory that must not be deleted", "category": "fact", "timestamp": 1000},
        {"id": "second-mem-2222", "text": "Second memory", "category": "fact", "timestamp": 2000},
    ]
    manager = memory_store.memories
    manager.add_many(initial_memories, owner="alice")
    monkeypatch.setattr(ai_interaction, "_memory_manager", manager)

    # Calling delete with a blank line before the ID
    result = asyncio.run(ai_interaction.do_manage_memory("delete\n\nsecond-mem-2222", owner="alice"))

    # Must reject the call
    assert "error" in result
    assert "memory_id" in result["error"].lower()

    # Verify that the first memory was NOT deleted
    remaining = manager.load_all()
    assert len(remaining) == 2
    assert "first-mem-1111" in {m["id"] for m in remaining}


def test_manage_memory_edit_blank_id_rejected(memory_store, monkeypatch):
    """Calling edit with a blank memory_id should return an error and not overwrite the first memory."""
    initial_memories = [
        {"id": "first-mem-1111", "text": "First memory original content", "category": "fact", "timestamp": 1000},
        {"id": "second-mem-2222", "text": "Second memory", "category": "fact", "timestamp": 2000},
    ]
    manager = memory_store.memories
    manager.add_many(initial_memories, owner="alice")
    monkeypatch.setattr(ai_interaction, "_memory_manager", manager)

    # Calling edit with a blank line before the ID
    result = asyncio.run(ai_interaction.do_manage_memory("edit\n\nnew content for second", owner="alice"))

    # Must reject the call
    assert "error" in result
    assert "memory_id" in result["error"].lower()

    # Verify that the first memory was NOT overwritten
    remaining = manager.load_all()
    assert len(remaining) == 2
    assert {m["text"] for m in remaining} == {"First memory original content", "Second memory"}

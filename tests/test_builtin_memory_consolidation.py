import json
import sys
from unittest.mock import patch

import pytest


def _import_consolidate_action():
    mod = sys.modules.get("src.builtin_actions")
    if mod is not None and not hasattr(mod, "action_consolidate_memory"):
        sys.modules.pop("src.builtin_actions", None)
        if "src" in sys.modules and hasattr(sys.modules["src"], "builtin_actions"):
            delattr(sys.modules["src"], "builtin_actions")
    from src.builtin_actions import action_consolidate_memory

    return action_consolidate_memory


def _seed(store, memories, *, start=1_700_000_000.0):
    # Of two equal memories the newer second wins, so the clock stands within one.
    for number, entry in enumerate(memories):
        with patch("src.memory.time.time", return_value=start + number / 1000):
            store.memories.add_many([entry], owner=entry.get("owner"), learned=False)


def _saved(store):
    return {m["id"]: m for m in store.memories.load_all()}


@pytest.mark.asyncio
async def test_consolidate_memory_empty_owner_treats_each_owner_separately(monkeypatch, memory_store):
    from src import llm_core
    from src import task_endpoint
    action_consolidate_memory = _import_consolidate_action()

    long_alice_text = "Alice private project context. " + ("A" * 2200)
    _seed(
        memory_store,
        [
            {"id": "alice-long", "owner": "alice", "text": long_alice_text, "category": "project"},
            {"id": "alice-short", "owner": "alice", "text": "Alice likes quiet summaries.", "category": "preference"},
            {"id": "bob-keep", "owner": "bob", "text": "Bob secret deployment note.", "category": "project"},
            {"id": "bob-drop", "owner": "bob", "text": "Bob secret deployment note duplicate.", "category": "project"},
        ],
    )
    monkeypatch.setattr(
        task_endpoint,
        "resolve_task_candidates",
        lambda *args, **kwargs: [("http://llm", "model", {})],
    )

    prompts = []

    async def fake_llm_call_async(_candidates, **kwargs):
        system, = [m for m in kwargs["messages"] if m["role"] == "system"]
        source, = [m for m in kwargs["messages"] if (m.get("metadata") or {}).get("trusted") is False]
        assert "alice-long" not in system["content"] and "bob-keep" not in system["content"]
        assert source["metadata"]["trusted"] is False
        prompt = source["content"]
        prompts.append(prompt)
        if "alice-long" in prompt:
            assert "bob-keep" not in prompt
            return json.dumps(
                {
                    "keep": [
                        {"id": "alice-long", "text": "TRUNCATED REWRITE", "category": "project"},
                        {"id": "alice-short", "text": "Alice likes concise summaries.", "category": "preference"},
                    ],
                    "drop": [],
                }
            )
        assert "bob-keep" in prompt
        assert "alice-long" not in prompt
        return json.dumps(
            {
                "keep": [{"id": "bob-keep", "text": "Bob secret deployment note.", "category": "project"}],
                "drop": [{"id": "bob-drop", "reason": "duplicate"}],
            }
        )

    monkeypatch.setattr(llm_core, "llm_call_async_with_fallback", fake_llm_call_async)

    message, ok = await action_consolidate_memory("")

    assert ok is True
    assert "removed 1" in message.lower()
    assert len(prompts) == 2
    saved = _saved(memory_store)
    assert set(saved) == {"alice-long", "alice-short", "bob-keep"}
    assert saved["alice-long"]["text"] == long_alice_text
    assert saved["alice-short"]["text"] == "Alice likes concise summaries."


@pytest.mark.asyncio
async def test_consolidate_memory_specific_owner_does_not_absorb_ownerless_rows(monkeypatch, memory_store):
    from src import endpoint_resolver
    action_consolidate_memory = _import_consolidate_action()

    _seed(
        memory_store,
        [
            {"id": "alice-1", "owner": "alice", "text": "Alice likes local models.", "category": "preference"},
            {"id": "alice-2", "owner": "alice", "text": "Alice likes local models.", "category": "preference"},
            {"id": "legacy", "text": "Alice likes local models.", "category": "preference"},
            {"id": "bob-1", "owner": "bob", "text": "Bob likes hosted models.", "category": "preference"},
        ],
    )
    monkeypatch.setattr(endpoint_resolver, "resolve_endpoint", lambda *args, **kwargs: ("", "", {}))

    message, ok = await action_consolidate_memory("alice")

    assert ok is True
    assert "Removed 1 duplicate" in message
    saved = _saved(memory_store)
    assert set(saved) == {"alice-1", "legacy", "bob-1"}
    assert "owner" not in saved["legacy"]
    assert saved["bob-1"]["owner"] == "bob"
    past, = memory_store.memories.past("alice")
    assert past["id"] == "alice-2"


@pytest.mark.asyncio
async def test_consolidate_memory_removes_near_duplicates_before_ai(monkeypatch, memory_store):
    from src import llm_core
    from src import task_endpoint
    action_consolidate_memory = _import_consolidate_action()

    _seed(
        memory_store,
        [
            {"id": "a", "owner": "alice", "text": "User prefers bullet points when explaining.", "category": "preference"},
            {"id": "b", "owner": "alice", "text": "User prefers bulletpoints when explaining", "category": "preference", "pinned": True},
            {"id": "c", "owner": "alice", "text": "User likes local models.", "category": "preference"},
        ],
    )
    monkeypatch.setattr(
        task_endpoint,
        "resolve_task_candidates",
        lambda *args, **kwargs: [("http://llm", "model", {})],
    )

    async def fake_llm_call_async(_candidates, **kwargs):
        items = json.loads(next(line for line in kwargs["messages"][-1]["content"].splitlines() if line.startswith("[")))
        return json.dumps({
            "keep": [
                {"id": item["id"], "text": item["text"], "category": item["category"]}
                for item in items
            ],
            "drop": [],
        })

    monkeypatch.setattr(llm_core, "llm_call_async_with_fallback", fake_llm_call_async)

    message, ok = await action_consolidate_memory("alice")

    assert ok is True
    assert "removed 1" in message.lower()
    saved = _saved(memory_store)
    assert set(saved) == {"b", "c"}
    assert saved["b"]["pinned"] is True


@pytest.mark.asyncio
async def test_consolidate_memory_leaves_alone_what_a_person_brought_back(monkeypatch, memory_store):
    from src import endpoint_resolver
    action_consolidate_memory = _import_consolidate_action()
    monkeypatch.setattr(endpoint_resolver, "resolve_endpoint", lambda *args, **kwargs: ("", "", {}))
    _seed(memory_store, [
        {"id": "a", "owner": "alice", "text": "Alice likes local models.", "category": "preference"},
        {"id": "b", "owner": "alice", "text": "Alice likes local models.", "category": "preference"},
    ])
    await action_consolidate_memory("alice")
    assert set(_saved(memory_store)) == {"a"}

    memory_store.memories.bring_back("b", owner="alice")
    with pytest.raises(BaseException, match="no duplicates"):
        await action_consolidate_memory("alice")
    assert set(_saved(memory_store)) == {"a", "b"}


@pytest.mark.asyncio
async def test_consolidate_memory_keeps_the_same_words_once(monkeypatch, memory_store):
    """Also when the category differs, and a chain of duplicates names the one kept."""
    from src import endpoint_resolver
    action_consolidate_memory = _import_consolidate_action()
    monkeypatch.setattr(endpoint_resolver, "resolve_endpoint", lambda *args, **kwargs: ("", "", {}))
    _seed(memory_store, [
        {"id": "a", "owner": "alice", "text": "Lives in Cairo", "category": "fact", "source": "auto"},
        {"id": "b", "owner": "alice", "text": "Lives in Cairo", "category": "fact", "source": "user"},
        {"id": "c", "owner": "alice", "text": "lives in  cairo", "category": "identity", "pinned": True},
    ])
    message, ok = await action_consolidate_memory("alice")
    assert ok and "Removed 2" in message
    assert set(_saved(memory_store)) == {"c"}
    replaced = {i: memory_store.memories.get(i, "alice")["replaced_by"] for i in ("a", "b")}
    assert replaced["b"] == "c" and replaced["a"] in {"b", "c"}


@pytest.mark.asyncio
async def test_consolidate_memory_changes_nothing_when_memories_change_meanwhile(monkeypatch, memory_store):
    from src import llm_core, task_endpoint
    action_consolidate_memory = _import_consolidate_action()
    _seed(memory_store, [
        {"id": "a", "owner": "alice", "text": "Likes tea", "category": "fact"},
        {"id": "b", "owner": "alice", "text": "Lives in Cairo", "category": "fact"},
    ])
    monkeypatch.setattr(task_endpoint, "resolve_task_candidates", lambda *a, **k: [("http://llm", "model", {})])

    async def slow(_candidates, **kwargs):
        memory_store.memories.edit("a", owner="alice", text="Likes coffee")
        return json.dumps({"keep": [{"id": "b", "text": "Lives in Cairo", "category": "fact"}],
                           "drop": [{"id": "a", "reason": "junk"}]})

    monkeypatch.setattr(llm_core, "llm_call_async_with_fallback", slow)
    message, ok = await action_consolidate_memory("alice")
    assert not ok and "No changes saved" in message
    assert _saved(memory_store)["a"]["text"] == "Likes coffee"

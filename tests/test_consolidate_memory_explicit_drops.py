"""Memory consolidation must put away only memories the model explicitly drops.

The AI tidy path computed deletions as the complement of the model's `keep`
list, so any memory the model simply omitted (a common LLM lapse) was silently
deleted. The fix honors the explicit `drop` set, so an omitted memory survives.
"""
import asyncio
import json

import src.builtin_actions as ba
import src.llm_core
import src.task_endpoint


def test_omitted_memory_survives_only_explicit_drop(memory_store, monkeypatch):
    memory_store.memories.add_many([
        {"id": "a", "text": "Likes dark roast coffee", "category": "preference"},
        {"id": "b", "text": "Enjoys an espresso", "category": "preference"},
        {"id": "c", "text": "Lives in Cairo", "category": "fact"},
    ], owner="alice")
    monkeypatch.setattr(
        src.task_endpoint, "resolve_task_candidates",
        lambda owner=None, **kwargs: [("http://x/v1", "model", {})],
    )

    async def fake_llm(_candidates, **kwargs):
        # Model keeps 'a', drops 'b', and OMITS 'c' entirely.
        return json.dumps({
            "keep": [{"id": "a", "text": "Likes dark roast coffee", "category": "preference"}],
            "drop": [{"id": "b", "reason": "duplicate of a"}],
        })

    monkeypatch.setattr(src.llm_core, "llm_call_async_with_fallback", fake_llm)

    msg, ok = asyncio.run(ba.action_consolidate_memory("alice"))

    assert ok, msg
    assert {m["id"] for m in memory_store.memories.load("alice")} == {"a", "c"}

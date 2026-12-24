"""Sorting calendar events uses the owner's saved memories (#145).

It read a table that nothing filled, so the model never got any context.
"""
import asyncio
from datetime import datetime, timedelta

import src.llm_core
import src.task_endpoint
from core.database import CalendarCal, CalendarEvent
from src.builtin_actions import _memory_context_lines, action_classify_events


def test_uses_text_and_truncates_and_skips_blank():
    lines = _memory_context_lines([{"text": "Alice is my spouse"}, {"text": "   "}, {"text": "y" * 250}])
    assert lines == ["- Alice is my spouse", "- " + "y" * 200]


def test_respects_limit():
    assert len(_memory_context_lines([{"text": f"memory {i}"} for i in range(50)], limit=40)) == 40


def test_the_model_gets_the_owners_memories_and_nobody_elses(memory_store, monkeypatch):
    memory_store.memories.add("Sam is my dentist", owner="alice")
    pinned = memory_store.memories.add("Zorblax is my employer", owner="alice")
    memory_store.memories.set_pinned(pinned["id"], True, owner="alice")
    memory_store.memories.add("Bob's secret", owner="bob")
    with memory_store.factory() as db:
        db.add(CalendarCal(id="c", owner="alice", name="Home"))
        start = datetime.now() + timedelta(days=1)
        db.add(CalendarEvent(uid="e", calendar_id="c", summary="Zorblax", dtstart=start, dtend=start))
        db.commit()
    prompts = []

    async def answer(_candidates, messages, **kwargs):
        prompts.append(messages[-1]["content"])
        return "[]"

    monkeypatch.setattr(src.llm_core, "llm_call_async_with_fallback", answer)
    monkeypatch.setattr(src.task_endpoint, "resolve_task_candidates", lambda **k: [("http://llm", "m", {})])
    asyncio.run(action_classify_events("alice"))

    prompt, = prompts
    assert prompt.index("Zorblax is my employer") < prompt.index("Sam is my dentist")
    assert "secret" not in prompt

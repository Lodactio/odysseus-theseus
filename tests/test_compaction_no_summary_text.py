"""A summary call that answers nothing must not replace the older messages."""
import asyncio

import httpx
import pytest

from core.models import ChatMessage, Session
from src import context_compactor as cc
from src import llm_core

URL = "http://127.0.0.1:9/v1/chat/completions"


@pytest.mark.parametrize("message", [
    {"content": ""},
    {"content": None, "reasoning_content": "Let me think about the turns."},
    {"content": "<think>Let me think about the turns."},
])
def test_no_answer_text_leaves_the_chat_as_it_was(monkeypatch, message):
    async def post(client, url, headers, **kwargs):
        return httpx.Response(200, json={"choices": [{"message": message}]})

    monkeypatch.setattr(llm_core, "httpx_post_kimi_aware_async", post)
    monkeypatch.setattr(cc, "resolve_endpoint", lambda *a, **k: (None, None, None))
    monkeypatch.setattr(cc, "effort_for_call", lambda *a, **k: None)
    llm_core._response_cache.clear()
    history = [ChatMessage("user" if i % 2 == 0 else "assistant", f"fact-{i} " + "x " * 300,
                           {"_db_id": str(i)}) for i in range(10)]
    session = Session(id="s", name="n", endpoint_url=URL, model="m", history=history)
    messages = [m.to_dict() for m in history]

    out, _, compacted = asyncio.run(cc.maybe_compact(
        session, URL, "m", messages, context_length=1000))

    assert not compacted
    assert out is messages
    assert session.model_history() == history

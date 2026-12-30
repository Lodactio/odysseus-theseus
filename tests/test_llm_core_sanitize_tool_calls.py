"""Regression test: _sanitize_llm_messages must not drop the no-prose
assistant tool-call message.

Commit cb13d09 changed _append_tool_results so that when the model emits ONLY
tool calls (no prose), the follow-up assistant message carries content=None
(JSON null) instead of "" — Google Gemini's OpenAI-compatible endpoint and
Ollama reject tool_calls alongside an empty-string content with HTTP 400.

But _sanitize_llm_messages drops None values (`v is not None`) and then required
"content" to be present, so it dropped that assistant message entirely — leaving
a dangling role:"tool" result with no parent tool_calls. That re-breaks native
tool-calling on the follow-up round (and regresses providers that accepted ""
before, since the message is now removed instead of sent). cb13d09's tests only
exercised _append_tool_results in isolation, so the sanitizer interaction went
uncaught.

This test drives the real producer (_append_tool_results) into the sanitizer.
"""
import sys
from unittest.mock import MagicMock

# Mock heavy dependencies before importing (mirrors tests/test_agent_loop.py).
for mod in [
    'sqlalchemy', 'sqlalchemy.orm', 'sqlalchemy.ext', 'sqlalchemy.ext.declarative',
    'sqlalchemy.ext.hybrid', 'sqlalchemy.sql', 'sqlalchemy.sql.expression',
    'src.database', 'core.models', 'core.database',
]:
    if mod not in sys.modules:
        sys.modules[mod] = MagicMock()

from src.agent_loop import _append_tool_results
from src.llm_core import _sanitize_llm_messages
from src.prompt_security import untrusted_context_message


def test_sanitize_keeps_no_prose_assistant_tool_call_message():
    native = [{"id": "call_1", "name": "web_fetch",
               "arguments": '{"url": "https://example.com"}'}]
    messages = []
    # Model emitted only a tool call, no prose -> _append_tool_results sets the
    # assistant message's content to None (cb13d09).
    _append_tool_results(messages, "", native, [{}], ["page text"],
                         used_native=True, round_num=1)
    assert messages[0]["role"] == "assistant"
    assert messages[0]["content"] is None  # producer contract (cb13d09)

    out = _sanitize_llm_messages(messages)
    roles = [m["role"] for m in out]

    # The assistant tool-call message must survive sanitization, otherwise the
    # following tool result is dangling and the provider call breaks.
    assert "assistant" in roles, (
        "sanitize dropped the no-prose assistant tool-call message; the tool "
        "result is left dangling"
    )
    assistant = next(m for m in out if m["role"] == "assistant")
    assert assistant.get("tool_calls"), "assistant tool_calls were lost"
    # Faithful to cb13d09: keep explicit JSON null rather than an omitted key.
    assert assistant["content"] is None
    # Pairing intact: the tool result references the assistant's tool_call id.
    tool = next(m for m in out if m["role"] == "tool")
    assert tool["tool_call_id"] == assistant["tool_calls"][0]["id"]


def test_sanitize_preserves_consecutive_authored_user_messages():
    messages = [
        {"role": "system", "content": "System message 1"},
        {"role": "user", "content": "User message 1"},
        {"role": "user", "content": "User message 2"},
        {"role": "assistant", "content": "Assistant message"},
    ]
    assert _sanitize_llm_messages(messages) == messages


def test_search_context_is_attached_beneath_the_user_query():
    messages = [
        {"role": "system", "content": "You are a helpful assistant."},
        untrusted_context_message("web search results", "Python results"),
        {"role": "user", "content": "What is the latest version of python?"},
    ]
    out = _sanitize_llm_messages(messages)
    assert [message["role"] for message in out] == ["system", "user"]
    assert out[1]["content"].startswith("What is the latest version of python?\n")
    assert "Python results" in out[1]["content"]
    assert "Server Injected" in out[1]["content"]
    assert "\u2063" not in str(out)


def test_latest_user_question_remains_clear_after_prior_conversation():
    messages = [
        {"role": "user", "content": "What is the book?"},
        {"role": "assistant", "content": "This Modern Love."},
        untrusted_context_message("web search results", "Published in 2016."),
        {"role": "user", "content": "What year was it released?"},
    ]
    out = _sanitize_llm_messages(messages)
    assert [message["role"] for message in out] == ["user", "assistant", "user"]
    assert out[0] == messages[0]
    assert out[1] == messages[1]
    assert out[2]["content"].startswith("What year was it released?\n")
    assert "Published in 2016." in out[2]["content"]
    assert "\u2063" not in str(out)


def test_anthropic_payload_keeps_authored_turns_separate():
    from src.llm_core import _build_anthropic_payload

    messages = [{"role": "user", "content": "First"}, {"role": "user", "content": "Second"}]
    payload = _build_anthropic_payload("model", _sanitize_llm_messages(messages), 0.7, 1024)
    assert payload["messages"] == messages

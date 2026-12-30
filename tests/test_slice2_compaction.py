"""Typed context preserves its role and native tool batches during compaction."""

from datetime import datetime, timezone

from src.context_compactor import _compaction_split, _sanitize_tool_messages, trim_for_context
from src.prompt_security import untrusted_context_message
from src.user_time import current_datetime_context_message, current_datetime_context_message_for_tz


def test_tool_result_context_stays_with_the_native_batch():
    call = {"role": "assistant", "content": None, "tool_calls": [
        {"id": "call-1", "type": "function", "function": {"name": "read", "arguments": "{}"}}
    ]}
    result = {"role": "tool", "tool_call_id": "call-1", "content": "result"}
    context = untrusted_context_message("tool visual evidence", "evidence")
    messages = [{"role": "user", "content": "old"}, {"role": "assistant", "content": "old answer"},
                {"role": "user", "content": "read"}, call, context, result,
                {"role": "assistant", "content": "done"}, {"role": "user", "content": "next"}]

    sanitized = _sanitize_tool_messages(messages)
    assert sanitized == messages
    split = _compaction_split(messages)
    assert not (messages.index(call) < split <= messages.index(result))


def test_textual_tool_context_is_not_split_from_its_assistant_turn():
    context = untrusted_context_message("tool execution results", "saved")
    messages = [{"role": "user", "content": "old"}, {"role": "assistant", "content": "old"},
                {"role": "user", "content": "save"}, {"role": "assistant", "content": "running"},
                context, {"role": "assistant", "content": "done"},
                {"role": "user", "content": "next"}, {"role": "assistant", "content": "answer"}]
    assert _compaction_split(messages) == 3


def test_date_context_uses_typed_provenance_in_both_time_paths():
    now = datetime(2026, 6, 7, 9, 16, tzinfo=timezone.utc)
    for message in (current_datetime_context_message(now), current_datetime_context_message_for_tz("UTC", now)):
        assert message["role"] == "server_context"
        assert message["metadata"]["source"] == "current date and time"
        assert "2026-06-07" in message["content"]


def test_trim_keeps_clock_and_genuine_request_when_history_exceeds_budget():
    clock = current_datetime_context_message_for_tz("UTC", datetime(2026, 6, 7, tzinfo=timezone.utc))
    request = {"role": "user", "content": "What day is it?"}
    messages = [{"role": "system", "content": "assistant"},
                {"role": "user", "content": "old " * 4000},
                {"role": "assistant", "content": "old " * 4000}, clock, request]
    result = trim_for_context(messages, context_length=2048, reserve_tokens=512)
    assert clock in result
    assert result[-1] == request
    assert not any(m.get("content") == "\u2063" for m in result)


def test_trim_preserves_trailing_clock_when_other_context_is_large():
    clock = current_datetime_context_message_for_tz("UTC", datetime(2026, 6, 7, tzinfo=timezone.utc))
    request = {"role": "user", "content": "What day is it?"}
    contexts = [untrusted_context_message(f"document-{i}", "large " * 3000) for i in range(20)]
    messages = [{"role": "system", "content": "assistant"}, request, *contexts, clock]

    result = trim_for_context(messages, context_length=2048, reserve_tokens=512)

    assert request in result
    assert clock in result

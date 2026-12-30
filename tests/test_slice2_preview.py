"""Compact preview must retain the origin of server recovery messages."""

from copy import deepcopy

import pytest

from src.clean_agent_preview import provider_request_messages, provider_wire_messages
from src.prompt_security import untrusted_context_message


def test_recovery_instruction_stays_server_owned_until_wire_serialization():
    history = [
        {"role": "user", "content": "Answer my question"},
        {"role": "assistant", "content": "Draft answer"},
        {"role": "user", "_harness_control": True, "content": "Complete the answer"},
    ]
    original = deepcopy(history)

    request = provider_request_messages(history)
    wire = provider_wire_messages(request)

    assert history == original
    assert request[-1]["role"] == "server_context"
    assert [message["role"] for message in wire] == ["user", "assistant"]
    assert wire[0]["content"] == "Answer my question"
    assert wire[1]["content"].startswith("Draft answer\n")
    assert "Server Injected" in wire[1]["content"]
    assert "Complete the answer" in wire[1]["content"]


def test_unflagged_user_turn_remains_genuine():
    history = [{"role": "user", "content": "What should I do?"}]
    assert provider_wire_messages(provider_request_messages(history)) == history


def test_preview_does_not_discard_unmarked_empty_assistant_history():
    history = [{"role": "user", "content": "Hello"}, {"role": "assistant", "content": None}]
    with pytest.raises(ValueError, match="empty assistant"):
        provider_wire_messages(history)


def test_preview_retains_context_provenance_before_serializing():
    context = untrusted_context_message("active editor", "Selected document")
    history = [{"role": "user", "content": "Explain the document"}, context]

    request = provider_request_messages(history)
    assert request[-1]["metadata"]["source"] == "active editor"
    assert request[-1]["metadata"]["trusted"] is False
    wire = provider_wire_messages(request)
    assert [item["role"] for item in wire] == ["user"]
    assert "active editor" in wire[0]["content"]
    assert "Selected document" in wire[0]["content"]


def test_preview_keeps_tool_visual_evidence_after_its_native_result():
    context = untrusted_context_message("tool visual evidence", "Captured image")
    context["content"] = [
        {"type": "text", "text": context["content"]},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,aQ=="}},
    ]
    history = [
        {"role": "user", "content": "Inspect"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "call_1", "type": "function", "function": {"name": "inspect", "arguments": "{}"}},
        ]},
        {"role": "tool", "tool_call_id": "call_1", "content": "Image captured"},
        context,
    ]

    wire = provider_wire_messages(history)
    assert [item["role"] for item in wire] == ["user", "assistant", "tool"]
    assert wire[1]["tool_calls"][0]["id"] == wire[2]["tool_call_id"] == "call_1"
    assert wire[2]["content"][0]["text"] == "Image captured"
    assert wire[2]["content"][-2] == context["content"][1]

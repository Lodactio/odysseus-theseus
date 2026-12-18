"""Harness-neutral transcript interchange format (src/harness/transcript.py)."""
import json

import pytest

from core.models import ChatMessage
from src.context_compactor import build_compaction_record
from src.harness.transcript import (
    TRANSCRIPT_SCHEMA_VERSION,
    EntryKind,
    Transcript,
    TranscriptEntry,
    from_session_messages,
    to_chat_messages,
    to_message_dicts,
    tool_event_failed,
)


def _stored_messages():
    return [
        ChatMessage("user", "Fix the failing test", {"timestamp": "2026-12-18T10:00:00Z", "_db_id": 7}),
        ChatMessage("assistant", "Fixed it.", {
            "model": "local-model",
            "thinking": "Run the tests first.",
            "custom": {"kept": True},
            "tool_events": [
                {"round": 1, "tool": "bash", "command": "pytest -q", "output": "1 failed", "exit_code": 1},
                {"round": 2, "tool": "edit_file", "command": '{"path": "a.py"}', "output": "",
                 "model": "other-model"},
                {"round": 3, "tool": "write_file", "desc": "write_file: BLOCKED", "blocked": True},
            ],
        }),
        build_compaction_record("The user wants a.py fixed.", summarized_count=2),
        {"role": "tool", "content": [{"type": "text", "text": "page"}], "metadata": {"k": 1}, "name": "x"},
        ChatMessage("mystery_role", "?", None),
    ]


def _as_dicts(messages):
    return [m.to_dict() if isinstance(m, ChatMessage) else m for m in messages]


def test_stored_messages_round_trip_exactly_through_json():
    messages = _stored_messages()
    transcript = from_session_messages(messages, session_id="s1")
    wire = json.loads(json.dumps(transcript.to_dict()))
    assert wire["schema_version"] == TRANSCRIPT_SCHEMA_VERSION
    assert to_message_dicts(Transcript.from_dict(wire)) == _as_dicts(messages)


def test_entry_kinds_ids_and_metadata_are_mapped():
    transcript = from_session_messages(_stored_messages(), harness="native")
    kinds = [e.kind for e in transcript.entries]
    assert kinds == [
        "user", "thinking", "tool_use", "tool_result", "tool_use", "tool_result",
        "tool_use", "tool_result", "assistant", "summary", "tool_result", "mystery_role",
    ]
    user = transcript.entries[0]
    assert user.id == "7" and user.timestamp == "2026-12-18T10:00:00Z" and user.harness == "native"
    bash_use, bash_result = transcript.entries[2:4]
    assert bash_use.tool_name == "bash" and bash_use.arguments == "pytest -q" and bash_use.model == "local-model"
    assert bash_result.call_id == bash_use.call_id and bash_result.exit_code == 1 and bash_result.is_error
    assert transcript.entries[5].is_error is False
    assert transcript.entries[7].is_error is True  # blocked
    assert transcript.entries[4].model == "other-model"
    assert not transcript.entries[-1].known_kind


def test_summary_is_kept_beside_the_stored_messages():
    messages = _stored_messages()
    transcript = from_session_messages(messages)
    message_ids = {e.message_id for e in transcript.entries}
    assert len(message_ids) == len(messages)  # nothing replaced by the summary
    summary = next(e for e in transcript.entries if e.kind == EntryKind.SUMMARY.value)
    assert "a.py fixed" in summary.text


def test_unknown_fields_survive_a_round_trip():
    wire = {
        "schema_version": 1,
        "harness": "other",
        "future_top": {"a": 1},
        "entries": [
            {"kind": "user", "id": "u1", "text": "hi", "future_field": [1, 2]},
            {"kind": "future_kind", "id": "f1", "text": "x", "extra": {"opaque": True}},
        ],
    }
    transcript = Transcript.from_dict(wire)
    assert transcript.entries[0].unknown == {"future_field": [1, 2]}
    assert transcript.entries[1].kind == "future_kind"
    assert transcript.to_dict() == wire


@pytest.mark.parametrize("bad", [
    {"entries": []},
    {"schema_version": 0, "entries": []},
    {"schema_version": 1, "entries": {}},
    {"schema_version": 1, "entries": [{"kind": "user"}]},
])
def test_malformed_transcripts_are_rejected(bad):
    with pytest.raises(ValueError):
        Transcript.from_dict(bad)


def test_foreign_entries_fold_into_one_assistant_message_per_turn():
    entries = [
        TranscriptEntry(kind="user", id="u", text="go", harness="acp"),
        TranscriptEntry(kind="thinking", id="t", text="plan", harness="acp"),
        TranscriptEntry(kind="tool_use", id="c.use", call_id="c", tool_name="bash", arguments="ls"),
        TranscriptEntry(kind="tool_result", id="c.res", call_id="c", text="a.py", exit_code=0),
        TranscriptEntry(kind="assistant", id="a", text="done", model="m"),
        TranscriptEntry(kind="user", id="u2", text="next"),
    ]
    messages = to_message_dicts(entries)
    assert [m["role"] for m in messages] == ["user", "assistant", "user"]
    assistant = messages[1]
    assert assistant["content"] == "done"
    assert assistant["metadata"]["thinking"] == "plan"
    assert assistant["metadata"]["tool_events"] == [
        {"tool": "bash", "command": "ls", "output": "a.py", "exit_code": 0}]
    assert assistant["metadata"]["model"] == "m"


def test_to_chat_messages_builds_chat_message_objects():
    messages = to_chat_messages(from_session_messages(_stored_messages()[:2]))
    assert all(isinstance(m, ChatMessage) for m in messages)
    assert messages[1].metadata["tool_events"][0]["exit_code"] == 1


@pytest.mark.parametrize("event,failed", [
    ({"exit_code": 0}, False),
    ({"exit_code": 2}, True),
    ({"error": "boom"}, True),
    ({"success": False}, True),
    ({"desc": "bash: APPROVAL REQUIRED"}, True),
    ({"output": "fine"}, False),
])
def test_tool_event_failed(event, failed):
    assert tool_event_failed(event) is failed

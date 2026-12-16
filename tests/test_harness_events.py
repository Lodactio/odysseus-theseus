"""Harness event envelope: native SSE mapping, predicates, wire compatibility."""
import json

import pytest

from src.harness.events import (
    EVENT_SCHEMA_VERSION,
    NATIVE_TYPE_KINDS,
    EventKind,
    EventScope,
    HarnessEvent,
    NativeMapContext,
    belongs_to_turn,
    error_data,
    is_liveness,
    is_terminal,
    map_native_payload,
    map_native_sse,
    native_sse_frame,
)

# Every ``type`` value found on the native chat SSE stream (src/agent_loop.py,
# routes/chat_routes.py, src/agent_runs.py, src/llm_core.py frames forwarded by
# the loop, src/clean_agent_preview.py, src/teacher_escalation.py) when this
# list was written, with the envelope kind it must map to. A new native type
# should be added here and to NATIVE_TYPE_KINDS together.
NATIVE_TYPES = {
    "tool_start": EventKind.TOOL_USE,
    "tool_progress": EventKind.TOOL_PROGRESS,
    "tool_output": EventKind.TOOL_RESULT,
    "final_response": EventKind.TEXT,
    "ask_user": EventKind.INTERACTION_REQUEST,
    "tool_approval_resolved": EventKind.INTERACTION_RESOLVED,
    "generated_image": EventKind.IMAGE,
    "plan_update": EventKind.PLAN_UPDATE,
    "agent_prep": EventKind.STATUS,
    "agent_step": EventKind.STATUS,
    "turn_mode": EventKind.STATUS,
    "model_info": EventKind.STATUS,
    "model_actual": EventKind.STATUS,
    "fallback": EventKind.STATUS,
    "rounds_exhausted": EventKind.STATUS,
    "budget_exceeded": EventKind.STATUS,
    "teacher_takeover": EventKind.STATUS,
    "compacted": EventKind.COMPACT_BOUNDARY,
    "context_trimmed": EventKind.COMPACT_BOUNDARY,
    "metrics": EventKind.USAGE,
    "agent_terminal": EventKind.USAGE,
    "chat_terminal": EventKind.USAGE,
}
NATIVE_EXTENSION_TYPES = [
    "artifact_body_handoff", "artifact_finish_after_reinspection",
    "artifact_finish_after_verified_correction", "artifact_finish_nudge",
    "artifact_repair_required", "attachments", "completion_blocked",
    "completion_decision", "completion_recovery", "doc_stream_delta",
    "doc_stream_open", "doc_suggestions", "doc_update", "editor_progress",
    "email_open", "escalation_failed", "intent_nudge_exhausted",
    "loop_breaker_triggered", "memories_used", "message_saved",
    "model_request_snapshot", "model_response_ref", "model_tool_proposal",
    "rag_sources", "replay_lossy", "research_done", "research_findings",
    "research_progress", "research_sources", "skill_save_failed", "skill_saved",
    "source_evidence_required", "tool_argument_recovery", "tool_loop_recovery",
    "tool_markup_recovery", "tool_resolution_audit", "tool_retry_blocked",
    "tool_routing_audit", "turn_contract", "ui_control", "user_message_saved",
    "web_sources", "workspace_rejected",
]

CTX = NativeMapContext(turn_generation=3, attempt_token="att-1")


def _frame(payload):
    return f"data: {json.dumps(payload)}\n\n"


@pytest.mark.parametrize("native_type,kind", sorted(NATIVE_TYPES.items()))
def test_every_typed_native_event_maps_to_its_kind(native_type, kind):
    payload = {"type": native_type, "data": {"x": 1}, "round": 2}
    event = map_native_sse(_frame(payload), CTX)
    assert event.kind is kind
    assert event.extension_type == native_type
    assert dict(event.native) == payload
    assert (event.turn_generation, event.attempt_token, event.source) == (3, "att-1", "native")


@pytest.mark.parametrize("native_type", NATIVE_EXTENSION_TYPES)
def test_odysseus_only_events_travel_as_extension_with_payload(native_type):
    payload = {"type": native_type, "data": {"keep": [1, 2]}}
    event = map_native_sse(_frame(payload), CTX)
    assert event.kind is EventKind.EXTENSION
    assert event.extension_type == native_type
    assert native_sse_frame(event) == _frame(payload)


def test_mapping_table_covers_exactly_the_known_native_types():
    assert set(NATIVE_TYPE_KINDS) == set(NATIVE_TYPES) | set(NATIVE_EXTENSION_TYPES)


def test_unknown_native_type_becomes_extension_and_round_trips():
    payload = {"type": "brand_new_thing", "value": 7}
    event = map_native_sse(_frame(payload), CTX)
    assert event.kind is EventKind.EXTENSION
    assert native_sse_frame(event) == _frame(payload)


def test_untyped_frames_delta_thinking_error_done_and_heartbeat():
    text = map_native_sse(_frame({"delta": "hi"}), CTX)
    assert text.kind is EventKind.TEXT and text.data["text"] == "hi" and text.data["final"] is False
    thinking = map_native_sse(_frame({"delta": "hm", "thinking": True}), CTX)
    assert thinking.kind is EventKind.THINKING
    err = map_native_sse(_frame({"error": "boom", "status": 502}), CTX)
    assert err.kind is EventKind.ERROR
    assert err.data["message"] == "boom" and err.data["status"] == 502 and err.data["will_retry"] is False
    done = map_native_sse("data: [DONE]\n\n", CTX)
    assert done.kind is EventKind.DONE
    assert native_sse_frame(done) == "data: [DONE]\n\n"
    assert map_native_sse(": heartbeat 4\n\n", CTX) is None
    raw = map_native_sse("data: not json\n\n", CTX)
    assert raw.kind is EventKind.EXTENSION and raw.data["text"] == "not json"


def test_sse_id_becomes_seq():
    event = map_native_sse("id: 12\n" + _frame({"type": "agent_step"}), CTX)
    assert event.seq == 12


def test_normalized_tool_and_usage_data():
    tool = map_native_payload({"type": "tool_start", "tool": "bash", "call_id": "c1", "command": "ls"}, CTX)
    assert dict(tool.data) == {"tool": "bash", "call_id": "c1", "input": "ls"}
    usage = map_native_payload({"type": "metrics", "data": {"input_tokens": 5}}, CTX)
    assert usage.data["metrics"] == {"input_tokens": 5} and usage.data["terminal_metadata"] is False


# ── predicates ────────────────────────────────────────────────────────────

def _ev(kind, data=None, scope=EventScope.TURN):
    return HarnessEvent(kind, data or {}, scope=scope)


def test_is_terminal():
    assert is_terminal(_ev(EventKind.DONE))
    assert is_terminal(_ev(EventKind.ERROR, error_data("x")))
    assert not is_terminal(_ev(EventKind.ERROR, error_data("x", will_retry=True, retry_attempt=1)))
    assert not is_terminal(_ev(EventKind.ERROR, error_data("x", terminal=False)))
    assert is_terminal(_ev(EventKind.STATUS, {"running": False}))
    assert not is_terminal(_ev(EventKind.STATUS, {"status": "agent_step"}))
    assert not is_terminal(_ev(EventKind.TEXT, {"text": "a"}))
    assert not is_terminal(_ev(EventKind.DONE, scope=EventScope.BACKGROUND))


def test_is_liveness():
    assert is_liveness(_ev(EventKind.TEXT, {"text": "a"}))
    assert not is_liveness(_ev(EventKind.TEXT, {"text": "  \n"}))
    assert is_liveness(_ev(EventKind.TOOL_PROGRESS))
    assert is_liveness(_ev(EventKind.INTERACTION_REQUEST))
    for kind in (EventKind.STATUS, EventKind.USAGE, EventKind.EXTENSION, EventKind.DONE):
        assert not is_liveness(_ev(kind))
    assert not is_liveness(_ev(EventKind.TOOL_USE, scope=EventScope.BACKGROUND))


def test_belongs_to_turn_drops_stale_attempts():
    event = HarnessEvent(EventKind.TEXT, {"text": "a"}, turn_generation=2, attempt_token="t2")
    assert belongs_to_turn(event, 2, "t2")
    assert not belongs_to_turn(event, 1, "t2")
    assert not belongs_to_turn(event, 2, "t1")


# ── wire compatibility ────────────────────────────────────────────────────

def test_unknown_fields_and_kind_round_trip():
    raw = {
        "schema_version": EVENT_SCHEMA_VERSION + 1,
        "kind": "hologram",
        "data": {"a": 1},
        "turn_generation": 4,
        "attempt_token": "t",
        "scope": "turn",
        "origin": "scheduler",
        "source": "other",
        "future_field": {"nested": True},
    }
    event = HarnessEvent.from_dict(raw)
    assert event.kind is EventKind.EXTENSION
    assert event.extra["future_field"] == {"nested": True}
    out = event.to_dict()
    for key, value in raw.items():
        assert out[key] == value


def test_unknown_scope_is_never_foreground():
    event = HarnessEvent.from_dict({"kind": "done", "scope": "galaxy"})
    assert not is_terminal(event)


def test_malformed_schema_version_falls_back():
    assert HarnessEvent.from_dict({"kind": "text", "schema_version": "x"}).schema_version == EVENT_SCHEMA_VERSION

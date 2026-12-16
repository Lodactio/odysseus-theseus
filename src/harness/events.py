"""One typed event envelope for every harness (H7, H8, H9).

Each harness translates its native output into :class:`HarnessEvent`
envelopes. The envelope carries turn identity (``turn_generation`` and
``attempt_token``) so late events from an aborted or retried turn can be
dropped, a ``scope`` (foreground turn or background work), the turn's
``origin`` and the ``source`` harness kind.

The vocabulary is deliberately small (17 kinds plus ``extension``). Anything a
harness emits that has no harness-neutral meaning travels as an
``extension`` event carrying its original payload, so presentation code that
understands the native format keeps working unchanged.

Terminality and liveness are functions over events (:func:`is_terminal`,
:func:`is_liveness`), not guesses at call sites.

The second half of this module maps the native Odysseus SSE stream
(``src/agent_loop.py``, ``routes/chat_routes.py``, ``src/agent_runs.py``,
``src/clean_agent_preview.py``, ``src/teacher_escalation.py``) onto envelopes.
:func:`native_sse_frame` turns an envelope back into the exact native frame, so
a caller can route native output through envelopes without changing the UI.

Wire compatibility (E37): fields are only ever added. :meth:`HarnessEvent.from_dict`
keeps unknown top-level fields in ``extra`` and an unknown ``kind`` as an
extension event that serialises back under its original kind.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum
import json
from types import MappingProxyType
from typing import Any, Mapping, Optional, Union

# Version of the envelope wire format. Bump only for an additive change that a
# peer must declare before it is used; never for a removal or a rename.
EVENT_SCHEMA_VERSION = 1


class EventKind(str, Enum):
    TEXT = "text"
    THINKING = "thinking"
    TOOL_USE = "tool_use"
    TOOL_PROGRESS = "tool_progress"
    TOOL_RESULT = "tool_result"
    AGENT_TASK_UPDATE = "agent_task_update"    # sub-agent / delegated task
    IMAGE = "image"
    TURN_DIFF = "turn_diff"                    # workspace changes of the turn
    INTERACTION_REQUEST = "interaction_request"
    INTERACTION_RESOLVED = "interaction_resolved"  # answered, denied or withdrawn
    PLAN_UPDATE = "plan_update"
    STATUS = "status"                          # progress / routing notices
    COMPACT_BOUNDARY = "compact_boundary"
    SESSION_ID = "session_id"                  # native session id announced
    USAGE = "usage"
    DONE = "done"
    ERROR = "error"
    EXTENSION = "extension"


class EventScope(str, Enum):
    TURN = "turn"
    BACKGROUND = "background"


class TurnOrigin(str, Enum):
    USER = "user"
    SCHEDULER = "scheduler"
    HOOK = "hook"
    AUTO_RESUME = "auto_resume"
    SYSTEM = "system"


_ENVELOPE_FIELDS = frozenset({
    "schema_version", "kind", "data", "turn_generation", "attempt_token",
    "scope", "origin", "source", "seq", "extension_type", "native",
})


@dataclass(frozen=True)
class HarnessEvent:
    kind: EventKind
    data: Mapping[str, Any] = field(default_factory=dict)
    turn_generation: Optional[int] = None
    attempt_token: Optional[str] = None
    scope: EventScope = EventScope.TURN
    origin: str = TurnOrigin.USER.value
    source: str = ""
    seq: Optional[int] = None
    # For EXTENSION: the native or vendor event type it carries.
    extension_type: str = ""
    # The original native payload (a JSON object), when translated from one.
    native: Optional[Mapping[str, Any]] = None
    schema_version: int = EVENT_SCHEMA_VERSION
    # Unknown top-level fields from a newer peer, preserved verbatim.
    extra: Mapping[str, Any] = field(default_factory=dict)
    # An unknown kind from a newer peer; consumers see EXTENSION.
    unknown_kind: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "kind", EventKind(self.kind))
        object.__setattr__(self, "scope", EventScope(self.scope))
        object.__setattr__(self, "data", MappingProxyType(dict(self.data)))
        object.__setattr__(self, "extra", MappingProxyType(dict(self.extra)))
        if self.native is not None:
            object.__setattr__(self, "native", MappingProxyType(dict(self.native)))

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = dict(self.extra)
        out.update({
            "schema_version": self.schema_version,
            "kind": self.unknown_kind or self.kind.value,
            "data": dict(self.data),
            "turn_generation": self.turn_generation,
            "attempt_token": self.attempt_token,
            "scope": self.scope.value,
            "origin": self.origin,
            "source": self.source,
        })
        if self.seq is not None:
            out["seq"] = self.seq
        if self.extension_type:
            out["extension_type"] = self.extension_type
        if self.native is not None:
            out["native"] = dict(self.native)
        return out

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "HarnessEvent":
        kind_text = str(raw.get("kind") or "")
        unknown_kind = ""
        try:
            kind = EventKind(kind_text)
        except ValueError:
            kind, unknown_kind = EventKind.EXTENSION, kind_text
        try:
            scope = EventScope(str(raw.get("scope") or EventScope.TURN.value))
        except ValueError:
            scope = EventScope.BACKGROUND  # unknown scope never counts as turn liveness
        generation = raw.get("turn_generation")
        seq = raw.get("seq")
        native = raw.get("native")
        data = raw.get("data")
        return cls(
            kind=kind,
            data=dict(data) if isinstance(data, Mapping) else {},
            turn_generation=generation if isinstance(generation, int) and not isinstance(generation, bool) else None,
            attempt_token=str(raw["attempt_token"]) if raw.get("attempt_token") is not None else None,
            scope=scope,
            origin=str(raw.get("origin") or TurnOrigin.USER.value),
            source=str(raw.get("source") or ""),
            seq=seq if isinstance(seq, int) and not isinstance(seq, bool) else None,
            extension_type=str(raw.get("extension_type") or unknown_kind or ""),
            native=dict(native) if isinstance(native, Mapping) else None,
            schema_version=_schema_version(raw.get("schema_version")),
            extra={k: v for k, v in raw.items() if k not in _ENVELOPE_FIELDS},
            unknown_kind=unknown_kind,
        )


def _schema_version(value: Any) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return EVENT_SCHEMA_VERSION


def error_data(
    message: str,
    *,
    reason: str = "",
    will_retry: bool = False,
    retry_attempt: Optional[int] = None,
    max_retries: Optional[int] = None,
    terminal: Optional[bool] = None,
    status: Optional[int] = None,
) -> dict[str, Any]:
    """Payload for an ERROR event. ``terminal=None`` means "terminal unless retrying"."""
    out: dict[str, Any] = {"message": str(message), "reason": str(reason), "will_retry": bool(will_retry)}
    if retry_attempt is not None:
        out["retry_attempt"] = int(retry_attempt)
    if max_retries is not None:
        out["max_retries"] = int(max_retries)
    if terminal is not None:
        out["terminal"] = bool(terminal)
    if status is not None:
        out["status"] = int(status)
    return out


# ── Predicates ────────────────────────────────────────────────────────────

def is_terminal(event: HarnessEvent) -> bool:
    """Whether the event ends its turn.

    ``done`` always does; ``status`` does when it reports ``running: False``;
    an ``error`` does unless it says it will be retried or is explicitly
    non-terminal. Background-scope events never end the foreground turn.
    """
    if event.scope is not EventScope.TURN:
        return False
    if event.kind is EventKind.DONE:
        return True
    if event.kind is EventKind.STATUS:
        return event.data.get("running") is False
    if event.kind is EventKind.ERROR:
        if event.data.get("will_retry") is True:
            return False
        return event.data.get("terminal") is not False
    return False


_LIVENESS_KINDS = frozenset({
    EventKind.TOOL_USE, EventKind.TOOL_PROGRESS, EventKind.TOOL_RESULT,
    EventKind.AGENT_TASK_UPDATE, EventKind.IMAGE, EventKind.INTERACTION_REQUEST,
})


def is_liveness(event: HarnessEvent) -> bool:
    """Whether the event shows the foreground turn is making progress.

    Used by a stall watchdog: only foreground text or thinking with visible
    characters, tool activity, sub-agent updates, images and interaction
    requests count. Status, usage and extension events do not.
    """
    if event.scope is not EventScope.TURN:
        return False
    if event.kind in (EventKind.TEXT, EventKind.THINKING):
        return bool(str(event.data.get("text") or "").strip())
    return event.kind in _LIVENESS_KINDS


def belongs_to_turn(
    event: HarnessEvent, turn_generation: Optional[int], attempt_token: Optional[str]
) -> bool:
    """Whether an event belongs to the given turn attempt (drop it otherwise).

    An event without identity is accepted only when the caller has none
    either; a stale generation or attempt token is rejected.
    """
    if event.turn_generation != turn_generation:
        return False
    if attempt_token is not None and event.attempt_token != attempt_token:
        return False
    return True


# ── Native Odysseus SSE mapping ───────────────────────────────────────────

NATIVE_SOURCE = "native"

# Every ``type`` the native stack emits on the chat SSE stream, with its kind.
# EXTENSION entries are Odysseus-specific presentation or diagnostics; the UI
# keeps reading them from the preserved native payload.
NATIVE_TYPE_KINDS: Mapping[str, EventKind] = MappingProxyType({
    # tools
    "tool_start": EventKind.TOOL_USE,
    "tool_progress": EventKind.TOOL_PROGRESS,
    "tool_output": EventKind.TOOL_RESULT,
    # final answer text replacing the streamed draft
    "final_response": EventKind.TEXT,
    # approvals and questions (native approvals end the turn)
    "ask_user": EventKind.INTERACTION_REQUEST,
    "tool_approval_resolved": EventKind.INTERACTION_RESOLVED,
    "generated_image": EventKind.IMAGE,
    "plan_update": EventKind.PLAN_UPDATE,
    # progress and routing notices
    "agent_prep": EventKind.STATUS,
    "agent_step": EventKind.STATUS,
    "turn_mode": EventKind.STATUS,
    "model_info": EventKind.STATUS,
    "model_actual": EventKind.STATUS,
    "fallback": EventKind.STATUS,
    "rounds_exhausted": EventKind.STATUS,
    "budget_exceeded": EventKind.STATUS,
    "teacher_takeover": EventKind.STATUS,
    # context shaping
    "compacted": EventKind.COMPACT_BOUNDARY,
    "context_trimmed": EventKind.COMPACT_BOUNDARY,
    # usage and terminal metadata
    "metrics": EventKind.USAGE,
    "agent_terminal": EventKind.USAGE,
    "chat_terminal": EventKind.USAGE,
    # Odysseus-specific presentation and diagnostics
    "artifact_body_handoff": EventKind.EXTENSION,
    "artifact_finish_after_reinspection": EventKind.EXTENSION,
    "artifact_finish_after_verified_correction": EventKind.EXTENSION,
    "artifact_finish_nudge": EventKind.EXTENSION,
    "artifact_repair_required": EventKind.EXTENSION,
    "attachments": EventKind.EXTENSION,
    "completion_blocked": EventKind.EXTENSION,
    "completion_decision": EventKind.EXTENSION,
    "completion_recovery": EventKind.EXTENSION,
    "doc_stream_delta": EventKind.EXTENSION,
    "doc_stream_open": EventKind.EXTENSION,
    "doc_suggestions": EventKind.EXTENSION,
    "doc_update": EventKind.EXTENSION,
    "editor_progress": EventKind.EXTENSION,
    "email_open": EventKind.EXTENSION,
    "escalation_failed": EventKind.EXTENSION,
    "intent_nudge_exhausted": EventKind.EXTENSION,
    "loop_breaker_triggered": EventKind.EXTENSION,
    "memories_used": EventKind.EXTENSION,
    "message_saved": EventKind.EXTENSION,
    "model_request_snapshot": EventKind.EXTENSION,
    "model_response_ref": EventKind.EXTENSION,
    "model_tool_proposal": EventKind.EXTENSION,
    "rag_sources": EventKind.EXTENSION,
    "replay_lossy": EventKind.EXTENSION,
    "research_done": EventKind.EXTENSION,
    "research_findings": EventKind.EXTENSION,
    "research_progress": EventKind.EXTENSION,
    "research_sources": EventKind.EXTENSION,
    "skill_save_failed": EventKind.EXTENSION,
    "skill_saved": EventKind.EXTENSION,
    "source_evidence_required": EventKind.EXTENSION,
    "tool_argument_recovery": EventKind.EXTENSION,
    "tool_loop_recovery": EventKind.EXTENSION,
    "tool_markup_recovery": EventKind.EXTENSION,
    "tool_resolution_audit": EventKind.EXTENSION,
    "tool_retry_blocked": EventKind.EXTENSION,
    "tool_routing_audit": EventKind.EXTENSION,
    "turn_contract": EventKind.EXTENSION,
    "ui_control": EventKind.EXTENSION,
    "user_message_saved": EventKind.EXTENSION,
    "web_sources": EventKind.EXTENSION,
    "workspace_rejected": EventKind.EXTENSION,
})

# Untyped native frames: ``{"delta": ...}`` (text, or thinking with
# ``"thinking": true``), ``{"error": ..., "status": N}`` and ``[DONE]``.
NATIVE_DONE_SENTINEL = "[DONE]"


@dataclass(frozen=True)
class NativeMapContext:
    """Turn identity stamped onto every envelope mapped from one native run."""

    turn_generation: Optional[int] = None
    attempt_token: Optional[str] = None
    scope: EventScope = EventScope.TURN
    origin: str = TurnOrigin.USER.value
    source: str = NATIVE_SOURCE


@dataclass(frozen=True)
class SseFrame:
    data: str = ""
    event: str = ""
    id: Optional[int] = None
    comment_only: bool = False


def parse_sse_frame(frame: str) -> SseFrame:
    """Parse one SSE frame (``id:``, ``event:``, ``data:`` and comment lines)."""
    data_lines: list[str] = []
    event = ""
    seq: Optional[int] = None
    saw_field = False
    for line in str(frame).splitlines():
        if not line or line.startswith(":"):
            continue
        name, _, value = line.partition(":")
        if value.startswith(" "):
            value = value[1:]
        saw_field = True
        if name == "data":
            data_lines.append(value)
        elif name == "event":
            event = value.strip()
        elif name == "id":
            try:
                seq = int(value.strip())
            except ValueError:
                seq = None
    return SseFrame("\n".join(data_lines), event, seq, comment_only=not saw_field)


def _text_of(value: Any) -> str:
    return value if isinstance(value, str) else ("" if value is None else str(value))


def _normalized(native_type: str, kind: EventKind, payload: Mapping[str, Any]) -> dict[str, Any]:
    call_id = payload.get("call_id") or payload.get("tool_call_id")
    if kind is EventKind.TEXT:
        return {"text": _text_of(payload.get("content") or payload.get("delta")), "final": True}
    if kind in (EventKind.TOOL_USE, EventKind.TOOL_PROGRESS, EventKind.TOOL_RESULT):
        out: dict[str, Any] = {"tool": _text_of(payload.get("tool"))}
        if call_id:
            out["call_id"] = _text_of(call_id)
        if kind is EventKind.TOOL_USE:
            out["input"] = _text_of(payload.get("full_command") or payload.get("command"))
        if kind is EventKind.TOOL_RESULT and "exit_code" in payload:
            out["exit_code"] = payload.get("exit_code")
        return out
    if kind is EventKind.INTERACTION_REQUEST:
        return {"request": payload.get("data") if isinstance(payload.get("data"), Mapping) else {}}
    if kind is EventKind.USAGE:
        metrics = payload.get("data")
        return {"metrics": dict(metrics) if isinstance(metrics, Mapping) else {}, "terminal_metadata": native_type != "metrics"}
    if kind in (EventKind.STATUS, EventKind.COMPACT_BOUNDARY):
        out = {"status": native_type}
        if isinstance(payload.get("round"), int):
            out["round"] = payload["round"]
        return out
    return {}


def map_native_payload(
    payload: Union[Mapping[str, Any], str],
    context: NativeMapContext = NativeMapContext(),
    *,
    seq: Optional[int] = None,
    sse_event: str = "",
) -> HarnessEvent:
    """Map one parsed native SSE payload (a JSON object or ``"[DONE]"``)."""
    stamp = dict(
        turn_generation=context.turn_generation,
        attempt_token=context.attempt_token,
        scope=context.scope,
        origin=context.origin,
        source=context.source,
        seq=seq,
    )
    if isinstance(payload, str):
        if payload.strip() == NATIVE_DONE_SENTINEL:
            return HarnessEvent(EventKind.DONE, {}, extension_type=NATIVE_DONE_SENTINEL, **stamp)
        return HarnessEvent(EventKind.EXTENSION, {"text": payload}, extension_type="raw", **stamp)
    payload = dict(payload)
    native_type = payload.get("type")
    if not isinstance(native_type, str) or not native_type:
        if "error" in payload or sse_event == "error":
            status = payload.get("status")
            return HarnessEvent(
                EventKind.ERROR,
                error_data(
                    _text_of(payload.get("error")),
                    reason=_text_of(payload.get("reason") or ("http_status" if status else "")),
                    status=status if isinstance(status, int) and not isinstance(status, bool) else None,
                ),
                native=payload,
                extension_type="error",
                **stamp,
            )
        if "delta" in payload:
            kind = EventKind.THINKING if payload.get("thinking") else EventKind.TEXT
            return HarnessEvent(kind, {"text": _text_of(payload.get("delta")), "final": False}, native=payload, **stamp)
        return HarnessEvent(EventKind.EXTENSION, {}, native=payload, extension_type="untyped", **stamp)
    kind = NATIVE_TYPE_KINDS.get(native_type, EventKind.EXTENSION)
    return HarnessEvent(
        kind,
        _normalized(native_type, kind, payload),
        native=payload,
        extension_type=native_type,
        **stamp,
    )


def map_native_sse(
    frame: str, context: NativeMapContext = NativeMapContext()
) -> Optional[HarnessEvent]:
    """Map one native SSE frame to an envelope; ``None`` for comment-only frames.

    Heartbeat comments (``: heartbeat N``) are transport keep-alives, not
    events. A ``data:`` body that is not JSON becomes an extension event.
    """
    parsed = parse_sse_frame(frame)
    if parsed.comment_only or (not parsed.data and not parsed.event):
        return None
    body = parsed.data.strip()
    if body == NATIVE_DONE_SENTINEL:
        return map_native_payload(body, context, seq=parsed.id)
    try:
        payload = json.loads(body)
    except (TypeError, ValueError):
        return map_native_payload(parsed.data, context, seq=parsed.id)
    if not isinstance(payload, Mapping):
        return HarnessEvent(
            EventKind.EXTENSION, {"value": payload}, extension_type="untyped",
            turn_generation=context.turn_generation, attempt_token=context.attempt_token,
            scope=context.scope, origin=context.origin, source=context.source, seq=parsed.id,
        )
    return map_native_payload(payload, context, seq=parsed.id, sse_event=parsed.event)


def native_sse_frame(event: HarnessEvent) -> Optional[str]:
    """The native SSE frame for an envelope mapped from native output.

    Returns ``None`` for envelopes that did not come from a native frame.
    """
    if event.kind is EventKind.DONE and event.extension_type == NATIVE_DONE_SENTINEL:
        return f"data: {NATIVE_DONE_SENTINEL}\n\n"
    if event.native is None:
        return None
    return f"data: {json.dumps(dict(event.native))}\n\n"


def with_seq(event: HarnessEvent, seq: int) -> HarnessEvent:
    return replace(event, seq=int(seq))

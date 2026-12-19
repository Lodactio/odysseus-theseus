"""Harness-neutral transcript interchange format (M32, decision 0002).

One flat list of entries that any harness can read or produce: ``user``,
``assistant``, ``tool_use``, ``tool_result``, ``thinking``, ``system`` and
``summary``. Entries carry an id, a timestamp, the harness kind and the model
where known. The format follows the wire-compatibility rule of decision 0001:

- fields are only added, never removed, renamed or reused;
- unknown fields survive a round trip (``extra`` on an entry, ``unknown`` on
  the transcript and its entries when read from JSON);
- an unknown entry kind is kept under its original name, not coerced.

Converters map Odysseus's stored session messages (``core.models.ChatMessage``
or the equivalent ``{"role", "content", "metadata"}`` dicts) into a transcript
and back. Compaction records (``metadata.compacted``) become ``summary``
entries; the transcript keeps every stored message next to them, so a summary
is something to present, never a replacement for the record. Tool calls stored
as ``metadata.tool_events`` become ``tool_use``/``tool_result`` pairs, and
``metadata.thinking`` becomes a ``thinking`` entry.

Converting stored messages to a transcript and back reproduces them exactly
(role, content, metadata). Entries that came from another harness convert
back to messages where that is meaningful: assistant-side entries between two
user messages fold into one assistant message.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Iterable, Mapping, Sequence

# Version of the transcript wire shape. Additive changes only.
TRANSCRIPT_SCHEMA_VERSION = 1

# Harness kind recorded on entries converted from Odysseus's own history.
NATIVE_HARNESS = "native"


class EntryKind(str, Enum):
    """Known entry kinds. Add members only; never rename or reuse."""

    USER = "user"
    ASSISTANT = "assistant"
    TOOL_USE = "tool_use"
    TOOL_RESULT = "tool_result"
    THINKING = "thinking"
    SYSTEM = "system"
    SUMMARY = "summary"


KNOWN_KINDS = frozenset(kind.value for kind in EntryKind)

# Kinds that open a new stored message when entries without a message id are
# converted back. Every other kind belongs to the assistant side of a turn.
_MESSAGE_OPENING_KINDS = frozenset({"user", "system", "summary"})

_ENTRY_FIELDS = (
    "kind", "id", "text", "timestamp", "harness", "model", "message_id",
    "tool_name", "call_id", "arguments", "exit_code", "is_error", "extra",
)


@dataclass(frozen=True)
class TranscriptEntry:
    """One transcript record.

    ``kind`` is a string so an unknown kind survives; compare it with
    ``EntryKind`` values. ``message_id`` groups entries that came from one
    stored message. ``extra`` holds every source field the format does not
    map, so a conversion back loses nothing. ``unknown`` holds fields of a
    serialized entry that this version does not know.
    """

    kind: str
    id: str
    text: str = ""
    timestamp: str | None = None
    harness: str | None = None
    model: str | None = None
    message_id: str | None = None
    tool_name: str | None = None
    call_id: str | None = None
    arguments: str | None = None
    exit_code: int | None = None
    is_error: bool | None = None
    extra: Mapping[str, Any] = field(default_factory=dict)
    unknown: Mapping[str, Any] = field(default_factory=dict)

    @property
    def known_kind(self) -> bool:
        return self.kind in KNOWN_KINDS

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"kind": self.kind, "id": self.id, "text": self.text}
        for name in _ENTRY_FIELDS[3:-1]:
            value = getattr(self, name)
            if value is not None:
                data[name] = value
        if self.extra:
            data["extra"] = copy.deepcopy(dict(self.extra))
        for key, value in self.unknown.items():
            data.setdefault(key, copy.deepcopy(value))
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "TranscriptEntry":
        if not isinstance(data, Mapping):
            raise ValueError("transcript entry must be an object")
        kind, entry_id = data.get("kind"), data.get("id")
        if not isinstance(kind, str) or not kind or not isinstance(entry_id, str) or not entry_id:
            raise ValueError("transcript entry needs a non-empty kind and id")
        text = data.get("text")
        extra = data.get("extra")
        exit_code = data.get("exit_code")
        is_error = data.get("is_error")
        return cls(
            kind=kind,
            id=entry_id,
            text=text if isinstance(text, str) else "",
            timestamp=_str_or_none(data.get("timestamp")),
            harness=_str_or_none(data.get("harness")),
            model=_str_or_none(data.get("model")),
            message_id=_str_or_none(data.get("message_id")),
            tool_name=_str_or_none(data.get("tool_name")),
            call_id=_str_or_none(data.get("call_id")),
            arguments=_str_or_none(data.get("arguments")),
            exit_code=exit_code if _is_int(exit_code) else None,
            is_error=is_error if isinstance(is_error, bool) else None,
            extra=copy.deepcopy(dict(extra)) if isinstance(extra, Mapping) else {},
            unknown={k: copy.deepcopy(v) for k, v in data.items() if k not in _ENTRY_FIELDS},
        )


@dataclass(frozen=True)
class Transcript:
    """An ordered list of entries plus where they came from."""

    entries: tuple[TranscriptEntry, ...] = ()
    session_id: str | None = None
    harness: str | None = None
    schema_version: int = TRANSCRIPT_SCHEMA_VERSION
    unknown: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "schema_version": self.schema_version,
            "entries": [entry.to_dict() for entry in self.entries],
        }
        if self.session_id is not None:
            data["session_id"] = self.session_id
        if self.harness is not None:
            data["harness"] = self.harness
        for key, value in self.unknown.items():
            data.setdefault(key, copy.deepcopy(value))
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Transcript":
        if not isinstance(data, Mapping):
            raise ValueError("transcript must be an object")
        version = data.get("schema_version")
        if not _is_int(version) or version < 1:
            raise ValueError("transcript needs a positive integer schema_version")
        entries = data.get("entries")
        if not isinstance(entries, list):
            raise ValueError("transcript entries must be a list")
        known = {"schema_version", "entries", "session_id", "harness"}
        return cls(
            entries=tuple(TranscriptEntry.from_dict(entry) for entry in entries),
            session_id=_str_or_none(data.get("session_id")),
            harness=_str_or_none(data.get("harness")),
            schema_version=version,
            unknown={k: copy.deepcopy(v) for k, v in data.items() if k not in known},
        )


# -- Odysseus stored messages -> transcript ---------------------------------

# Metadata keys lifted into entry fields. A key is lifted only when its value
# has the expected type; otherwise it stays in the preserved metadata.
_LIFTED_METADATA = ("timestamp", "model", "thinking", "tool_events")
# Tool event keys lifted into tool_use / tool_result fields, under the same rule.
_LIFTED_EVENT_USE = ("tool", "command", "model")
_LIFTED_EVENT_RESULT = ("output", "exit_code")


def is_compaction_message(role: Any, metadata: Any) -> bool:
    """A stored compaction summary record (``build_compaction_record``)."""
    return role == "system" and isinstance(metadata, Mapping) and metadata.get("compacted") is True


def from_session_messages(
    messages: Iterable[Any],
    *,
    session_id: str | None = None,
    harness: str = NATIVE_HARNESS,
) -> Transcript:
    """Convert stored session messages (``ChatMessage`` or dicts) to a transcript."""
    entries: list[TranscriptEntry] = []
    for index, message in enumerate(messages):
        entries.extend(_message_entries(index, message, harness))
    return Transcript(entries=tuple(entries), session_id=session_id, harness=harness)


def _message_parts(message: Any) -> tuple[str, Any, dict[str, Any], dict[str, Any]]:
    """(role, content, metadata copy, other top-level fields) of one message."""
    if isinstance(message, Mapping):
        role = message.get("role")
        content = message.get("content")
        metadata = message.get("metadata")
        others = {k: copy.deepcopy(v) for k, v in message.items() if k not in ("role", "content", "metadata")}
    else:
        role = getattr(message, "role", None)
        content = getattr(message, "content", None)
        metadata = getattr(message, "metadata", None)
        others = {}
    role = role if isinstance(role, str) and role else "unknown"
    meta = copy.deepcopy(dict(metadata)) if isinstance(metadata, Mapping) else {}
    if metadata is not None and not isinstance(metadata, Mapping):
        others["metadata"] = copy.deepcopy(metadata)
    return role, content, meta, others


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [item.get("text") for item in content
                 if isinstance(item, Mapping) and item.get("type") == "text" and isinstance(item.get("text"), str)]
        return "\n".join(parts)
    return ""


def _message_entries(index: int, message: Any, harness: str) -> list[TranscriptEntry]:
    role, content, meta, others = _message_parts(message)
    stored_id = meta.get("_db_id")
    if isinstance(stored_id, bool) or not isinstance(stored_id, (str, int)) or stored_id == "":
        message_id = f"msg-{index}"
    else:
        message_id = str(stored_id)

    lifted: dict[str, Any] = {}
    for key in _LIFTED_METADATA:
        value = meta.get(key)
        if key == "tool_events":
            ok = isinstance(value, list) and all(isinstance(event, Mapping) for event in value)
        else:
            ok = isinstance(value, str)
        if ok:
            lifted[key] = meta.pop(key)
    timestamp = lifted.get("timestamp")
    model = lifted.get("model")

    if role == "user":
        kind = EntryKind.USER.value
    elif role == "assistant":
        kind = EntryKind.ASSISTANT.value
    elif is_compaction_message(role, meta):
        kind = EntryKind.SUMMARY.value
    elif role == "system":
        kind = EntryKind.SYSTEM.value
    elif role == "tool":
        kind = EntryKind.TOOL_RESULT.value
    else:
        kind = role  # unknown role kept under its own name

    main_extra: dict[str, Any] = {"metadata": meta} if meta else {}
    if not isinstance(content, str):
        main_extra["content"] = copy.deepcopy(content)
    if others:
        main_extra["message"] = others

    common = dict(timestamp=timestamp, harness=harness, message_id=message_id)
    entries: list[TranscriptEntry] = []
    if "thinking" in lifted:
        entries.append(TranscriptEntry(
            kind=EntryKind.THINKING.value, id=f"{message_id}#thinking", text=lifted["thinking"],
            model=model, **common,
        ))
    for number, event in enumerate(lifted.get("tool_events") or (), 1):
        entries.extend(_tool_event_entries(message_id, number, event, model, common))
    entries.append(TranscriptEntry(
        kind=kind, id=message_id, text=_content_text(content), model=model,
        extra=main_extra, **common,
    ))
    return entries


def _tool_event_entries(message_id: str, number: int, event: Mapping[str, Any],
                        message_model: str | None, common: dict[str, Any]) -> list[TranscriptEntry]:
    rest = copy.deepcopy(dict(event))
    use: dict[str, Any] = {}
    for key in _LIFTED_EVENT_USE:
        if isinstance(rest.get(key), str):
            use[key] = rest.pop(key)
    # An empty output stays with the event fields so it survives a round trip.
    output = rest.pop("output") if isinstance(rest.get("output"), str) and rest["output"] else None
    exit_code = rest.pop("exit_code") if _is_int(rest.get("exit_code")) else None
    call_id = f"{message_id}#tool{number}"
    failed = tool_event_failed(event)
    return [
        TranscriptEntry(
            kind=EntryKind.TOOL_USE.value, id=f"{call_id}.use", call_id=call_id,
            tool_name=use.get("tool"), arguments=use.get("command"),
            model=use.get("model") or message_model, extra=rest, **common,
        ),
        TranscriptEntry(
            kind=EntryKind.TOOL_RESULT.value, id=f"{call_id}.result", call_id=call_id,
            tool_name=use.get("tool"), text=output or "", exit_code=exit_code, is_error=failed,
            # Remember a lifted model separately from the message's model so
            # the conversion back restores the event exactly.
            extra={"_event_model": True} if "model" in use else {}, **common,
        ),
    ]


def tool_event_failed(event: Mapping[str, Any]) -> bool:
    """Whether a stored tool event records a failed, blocked or denied call.

    Mirrors ``src.tool_capabilities.tool_result_is_successful`` for the fields
    a persisted tool event keeps, plus the ``: BLOCKED`` / ``: ERROR``
    descriptions the agent loop writes for refused calls.
    """
    code = event.get("exit_code")
    if _is_int(code) and code != 0:
        return True
    if event.get("error") or event.get("blocked") or event.get("approval_required"):
        return True
    if event.get("success") is False:
        return True
    desc = event.get("desc")
    if isinstance(desc, str):
        upper = desc.upper()
        if ": BLOCKED" in upper or ": ERROR" in upper or ": APPROVAL REQUIRED" in upper:
            return True
    return False


# -- transcript -> Odysseus stored messages ---------------------------------

def to_message_dicts(transcript: Transcript | Sequence[TranscriptEntry]) -> list[dict[str, Any]]:
    """Convert a transcript back to ``{"role", "content", "metadata"}`` dicts.

    ``metadata`` is present only when non-empty, as ``ChatMessage.to_dict``
    does. Unknown entry kinds become messages with that role.
    """
    entries = transcript.entries if isinstance(transcript, Transcript) else tuple(transcript)
    return [_group_to_message(group) for group in _group_entries(entries)]


def to_chat_messages(transcript: Transcript | Sequence[TranscriptEntry]) -> list[Any]:
    """Convert a transcript back to ``core.models.ChatMessage`` objects."""
    from core.models import ChatMessage

    messages = []
    for data in to_message_dicts(transcript):
        message = ChatMessage(role=data["role"], content=data["content"], metadata=data.get("metadata"))
        messages.append(message)
    return messages


def _group_entries(entries: Sequence[TranscriptEntry]) -> list[list[TranscriptEntry]]:
    groups: list[list[TranscriptEntry]] = []
    current: list[TranscriptEntry] = []
    current_key: Any = None
    for entry in entries:
        if entry.message_id is not None:
            key: Any = ("message", entry.message_id)
        elif entry.kind in _MESSAGE_OPENING_KINDS or not entry.known_kind:
            key = ("single", entry.id)
        else:
            # Assistant-side entries without a stored message id fold into one
            # assistant message until the next user or system entry.
            key = current_key if current_key and current_key[0] == "turn" else ("turn", entry.id)
        if current and key != current_key:
            groups.append(current)
            current = []
        current.append(entry)
        current_key = key
    if current:
        groups.append(current)
    return groups


_ROLE_FOR_KIND = {
    "user": "user", "assistant": "assistant", "system": "system", "summary": "system",
    "tool_result": "tool", "tool_use": "assistant", "thinking": "assistant",
}


def _group_to_message(group: list[TranscriptEntry]) -> dict[str, Any]:
    main = _main_entry(group)
    extra = dict(main.extra) if main is not None else {}
    metadata = copy.deepcopy(dict(extra.get("metadata") or {}))
    if main is not None and main.kind == EntryKind.SUMMARY.value and "metadata" not in extra:
        metadata["compacted"] = True
    role = _ROLE_FOR_KIND.get(main.kind, main.kind) if main is not None else "assistant"
    content: Any = extra["content"] if "content" in extra else (main.text if main is not None else "")

    thinking = [entry.text for entry in group if entry.kind == EntryKind.THINKING.value]
    if thinking:
        metadata["thinking"] = "\n\n".join(thinking)
    events = _tool_events(group, main)
    if events:
        metadata["tool_events"] = events
    if main is not None:
        if main.timestamp is not None:
            metadata["timestamp"] = main.timestamp
        if main.model is not None:
            metadata["model"] = main.model
    data: dict[str, Any] = {"role": role, "content": content}
    if metadata:
        data["metadata"] = metadata
    for key, value in (extra.get("message") or {}).items():
        data.setdefault(key, copy.deepcopy(value))
    return data


def _main_entry(group: list[TranscriptEntry]) -> TranscriptEntry | None:
    """The entry that stands for the message itself (not a sub-entry)."""
    for entry in group:
        if entry.message_id is not None and entry.id == entry.message_id:
            return entry
    for entry in group:
        if entry.kind not in (EntryKind.THINKING.value, EntryKind.TOOL_USE.value) and entry.call_id is None:
            return entry
    if len(group) == 1 and group[0].kind == EntryKind.TOOL_RESULT.value:
        return group[0]
    return None


def _tool_events(group: list[TranscriptEntry], main: TranscriptEntry | None) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    by_call: dict[str, dict[str, Any]] = {}
    for entry in group:
        if entry is main:
            continue
        if entry.kind == EntryKind.TOOL_USE.value:
            event = copy.deepcopy(dict(entry.extra))
            if entry.tool_name is not None:
                event["tool"] = entry.tool_name
            if entry.arguments is not None:
                event["command"] = entry.arguments
            events.append(event)
            if entry.call_id is not None:
                by_call[entry.call_id] = event
            event["__use_model"] = entry.model
        elif entry.kind == EntryKind.TOOL_RESULT.value:
            event = by_call.get(entry.call_id or "")
            if event is None:
                event = {"tool": entry.tool_name} if entry.tool_name else {}
                events.append(event)
            if entry.text or entry.message_id is None:
                event["output"] = entry.text
            if entry.exit_code is not None:
                event["exit_code"] = entry.exit_code
            elif (entry.is_error and entry.message_id is None
                  and not any(k in event for k in ("error", "exit_code", "success", "blocked"))):
                # Only foreign entries need a failure marker; a stored event
                # already carries whatever made it fail.
                event["success"] = False
            if entry.extra.get("_event_model") and event.get("__use_model") is not None:
                event["model"] = event["__use_model"]
            elif entry.message_id is None and event.get("__use_model") is not None:
                event["model"] = event["__use_model"]
    for event in events:
        event.pop("__use_model", None)
    return events


def _str_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)

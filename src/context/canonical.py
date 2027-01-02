"""Typed, provider-independent canonical inference request records (Slice A).

This module defines an immutable, harness-neutral canonical representation of
an inference request and a pure projection function from pre-wire message lists.
It exists in shadow alongside the existing request path: nothing here alters
outbound bytes, authored history, provider payload construction, or storage.

Existing repository contracts are reused directly rather than duplicated:

- :class:`src.prompts.models.PromptSlot` for versioned prompt slot identity
- :class:`src.information.ref.ItemRef` for source/item/media identity
- :class:`src.context.types.Manifest` / :class:`ContextRequest` / :class:`Level`
- :class:`src.harness.transcript.Transcript` for authored transcript reuse
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import hashlib
import json
import re
from types import MappingProxyType
from typing import Any, Mapping, Optional, Sequence

from src.context.builder import _KNOWN_AUTHORITIES as _KNOWN_SCOPED_AUTHORITIES
from src.context.types import ContextRequest, Level, Manifest, plain
from src.harness.transcript import EntryKind, Transcript, TranscriptEntry
from src.information.ref import ItemRef, content_version
from src.prompt_security import RESEARCH_SPINOFF_SOURCE, is_research_spinoff_message
from src.prompts.models import PromptSlot

CANONICAL_SCHEMA_VERSION = 1

_MEDIA_BLOCK_TYPES = frozenset({
    "image_url", "input_image", "image",
    "audio", "input_audio",
    "file", "input_file", "document",
})

# Provider-only continuation/reasoning/signature fields are kept strictly out
# of canonical payload parts and isolated as origin-bound attempt attachments.
_OPAQUE_MESSAGE_KEYS = frozenset({
    "reasoning_content",
    "reasoning_signature",
    "thought_signature",
    "thinking_signature",
    "signature",
    "provider_metadata",
    "response_id",
    "encrypted_content",
})

_OPAQUE_METADATA_KEYS = frozenset({
    "signature",
    "response_id",
    "encrypted_content",
    "thought_signature",
    "thinking_signature",
    "reasoning_signature",
    "provider_metadata",
})

_OPAQUE_TOOL_CALL_KEYS = frozenset({
    "extra_content",
    "thought_signature",
    "thinking_signature",
    "reasoning_signature",
    "signature",
    "provider_metadata",
})

_DATA_URL_MIME_RE = re.compile(r"^data:([^;,]+)", re.IGNORECASE)
_SAFE_ID_TOKEN_RE = re.compile(r"[^A-Za-z0-9._:-]+")

_KNOWN_REPRESENTATION_LEVELS = {level.value: level for level in Level}


class SemanticRole(str, Enum):
    """Canonical semantic role, independent of any provider wire encoding."""

    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


class RecordKind(str, Enum):
    """Canonical record kinds inside an inference request."""

    USER_TURN = "user_turn"
    MODEL_OUTPUT = "model_output"
    AUTHORIZED_INSTRUCTION = "authorized_instruction"
    TASK_OBJECTIVE = "task_objective"
    CALL_INTENT = "call_intent"
    OBSERVATION_RESULT = "observation_result"
    REVISION_SUPERSESSION = "revision_supersession"
    RECONSTRUCTION_BOUNDARY = "reconstruction_boundary"


class ActorKind(str, Enum):
    """Who authored a record or initiated an action."""

    HUMAN = "human"
    MODEL = "model"
    HARNESS = "harness"
    SYSTEM = "system"
    TOOL = "tool"
    UNKNOWN = "unknown"


class Visibility(str, Enum):
    """Whether a record is conversational history or inference-only context."""

    CONVERSATIONAL = "conversational"
    INFERENCE_ONLY = "inference_only"
    INTERNAL = "internal"


class AuthorityScope(str, Enum):
    """Instructional authority carried by a record.

    Evidence and model outputs never grant execution authority.
    Scoped skill/style procedures retain their scope independently of ``trusted``
    taint (matching ``src.context.builder.view_of``).
    """

    POLICY = "policy"
    SCOPED_TASK = "scoped_task"
    SCOPED_SKILL_PROCEDURE = "scoped_skill_procedure"
    SCOPED_WRITING_STYLE = "scoped_writing_style"
    USER_REQUEST = "user_request"
    EVIDENCE_ONLY = "evidence_only"
    NONE = "none"


class PartKind(str, Enum):
    """Typed payload part variants."""

    TEXT = "text"
    STRUCTURED = "structured"
    MEDIA_REF = "media_ref"
    CITED_SPAN = "cited_span"


def _freeze(value: Any, _seen: Optional[set[int]] = None) -> Any:
    """Return an immutable plain-data copy using exact built-in types only."""
    if value is None:
        return None
    vtype = type(value)
    if vtype is str or vtype is int or vtype is float or vtype is bool:
        return value
    if _seen is None:
        _seen = set()
    obj_id = id(value)
    if vtype is dict or vtype is MappingProxyType:
        if obj_id in _seen:
            return "<cycle>"
        _seen.add(obj_id)
        try:
            items = dict.items(value) if vtype is dict else value.items()
            return MappingProxyType({
                (k if type(k) is str else str(k) if type(k) in (int, float, bool) or k is None else f"<key:{type(k).__name__}>"): _freeze(v, _seen)
                for k, v in items
            })
        finally:
            _seen.discard(obj_id)
    if vtype is list or vtype is tuple:
        if obj_id in _seen:
            return "<cycle>"
        _seen.add(obj_id)
        try:
            it = list.__iter__(value) if vtype is list else tuple.__iter__(value)
            return tuple(_freeze(item, _seen) for item in it)
        finally:
            _seen.discard(obj_id)
    if vtype is set or vtype is frozenset:
        if obj_id in _seen:
            return frozenset(("<cycle>",))
        _seen.add(obj_id)
        try:
            it = set.__iter__(value) if vtype is set else frozenset.__iter__(value)
            return frozenset(_freeze(item, _seen) for item in it)
        finally:
            _seen.discard(obj_id)
    return f"<non-plain:{vtype.__name__}>"


def _thaw(value: Any, _seen: Optional[set[int]] = None) -> Any:
    """Convert frozen canonical structures into JSON-ready plain data with zero custom hooks."""
    if value is None:
        return None
    vtype = type(value)
    if vtype is str or vtype is int or vtype is float or vtype is bool:
        return value
    if issubclass(vtype, Enum):
        return value.value
    if vtype is ItemRef:
        return ItemRef.to_dict(value)
    if _seen is None:
        _seen = set()
    obj_id = id(value)
    if vtype is dict or vtype is MappingProxyType:
        if obj_id in _seen:
            return "<cycle>"
        _seen.add(obj_id)
        try:
            items = dict.items(value) if vtype is dict else value.items()
            return {
                (k if type(k) is str else str(k) if type(k) in (int, float, bool) or k is None else f"<key:{type(k).__name__}>"): _thaw(v, _seen)
                for k, v in items
            }
        finally:
            _seen.discard(obj_id)
    if vtype is list or vtype is tuple:
        if obj_id in _seen:
            return "<cycle>"
        _seen.add(obj_id)
        try:
            it = list.__iter__(value) if vtype is list else tuple.__iter__(value)
            return [_thaw(item, _seen) for item in it]
        finally:
            _seen.discard(obj_id)
    if vtype is set or vtype is frozenset:
        if obj_id in _seen:
            return ["<cycle>"]
        _seen.add(obj_id)
        try:
            it = set.__iter__(value) if vtype is set else frozenset.__iter__(value)
            return sorted(_thaw(item, _seen) for item in it)
        finally:
            _seen.discard(obj_id)
    return f"<non-plain:{vtype.__name__}>"


def _safe_token(raw: str) -> str:
    cleaned = _SAFE_ID_TOKEN_RE.sub("_", str(raw or "").strip())
    return cleaned[:96] if cleaned else "none"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _text_bytes_len(text: str) -> int:
    return len(text.encode("utf-8", errors="surrogatepass"))


def _is_opaque_metadata_key(key: str) -> bool:
    lower = key.lower()
    return (
        lower in _OPAQUE_METADATA_KEYS
        or lower.startswith("provider_")
        or lower.endswith("_signature")
    )


def _extract_media_descriptor(block: Mapping[str, Any], index: int) -> tuple[str, str, int, str]:
    """Return ``(block_type, media_type, byte_len, sha256)`` without storing raw blobs."""
    block_type = str(block.get("type") or "media")
    media_type = ""
    raw_value: Any = ""

    if block_type in ("image_url", "input_image"):
        url_obj = block.get("image_url")
        if isinstance(url_obj, Mapping):
            raw_value = url_obj.get("url") or ""
        elif isinstance(url_obj, str):
            raw_value = url_obj
        else:
            raw_value = block.get("url") or ""
    elif block_type == "image":
        source = block.get("source")
        if isinstance(source, Mapping):
            media_type = str(source.get("media_type") or "")
            raw_value = source.get("data") or source.get("url") or ""
        else:
            raw_value = block.get("url") or ""
    elif block_type in ("audio", "input_audio"):
        audio = block.get("input_audio") or block.get("audio")
        if isinstance(audio, Mapping):
            media_type = str(audio.get("format") or audio.get("media_type") or "")
            raw_value = audio.get("data") or audio.get("url") or ""
        else:
            raw_value = block.get("data") or block.get("url") or ""
    else:
        raw_value = (
            block.get("file_data")
            or block.get("fileData")
            or block.get("data")
            or block.get("url")
            or block.get("file_id")
            or json.dumps(_thaw(block), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        )
        media_type = str(block.get("mime_type") or block.get("media_type") or "")

    raw_str = raw_value if isinstance(raw_value, str) else json.dumps(
        _thaw(raw_value), sort_keys=True, ensure_ascii=False, separators=(",", ":")
    )
    if not media_type and raw_str:
        match = _DATA_URL_MIME_RE.match(raw_str)
        if match:
            media_type = match.group(1).lower()
    if not media_type:
        media_type = block_type

    return block_type, media_type, _text_bytes_len(raw_str), content_version(raw_str)


@dataclass(frozen=True)
class PayloadPart:
    """One typed part inside a canonical record."""

    kind: PartKind
    text: Optional[str] = None
    data: Optional[Mapping[str, Any]] = None
    media_ref: Optional[ItemRef] = None
    citation: Optional[ItemRef] = None
    span_start: Optional[int] = None
    span_end: Optional[int] = None
    media_type: str = ""
    bytes: int = 0
    sha256: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "kind", PartKind(self.kind))
        if self.data is not None:
            object.__setattr__(self, "data", _freeze(self.data))

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"kind": self.kind.value}
        if self.text is not None:
            out["text"] = self.text
        if self.data is not None:
            out["data"] = _thaw(self.data)
        if self.media_ref is not None:
            out["media_ref"] = self.media_ref.to_dict()
        if self.citation is not None:
            out["citation"] = self.citation.to_dict()
        if self.span_start is not None:
            out["span_start"] = self.span_start
        if self.span_end is not None:
            out["span_end"] = self.span_end
        if self.media_type:
            out["media_type"] = self.media_type
        if self.bytes:
            out["bytes"] = self.bytes
        if self.sha256:
            out["sha256"] = self.sha256
        return out


@dataclass(frozen=True)
class ProviderAttachment:
    """Opaque, origin-bound provider-only metadata kept apart from prose parts."""

    provider: str
    key: str
    value: Any
    record_id: str
    scope: str = "attempt"

    def __post_init__(self) -> None:
        object.__setattr__(self, "value", _freeze(self.value))

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "key": self.key,
            "value": _thaw(self.value),
            "record_id": self.record_id,
            "scope": self.scope,
        }


@dataclass(frozen=True)
class ToolCapability:
    """Request-level capability declaration placed beside ordered records."""

    name: str
    schema_sha256: str
    description_sha256: str = ""
    bytes: int = 0
    source: str = "request"

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": self.name,
            "schema_sha256": self.schema_sha256,
            "bytes": self.bytes,
            "source": self.source,
        }
        if self.description_sha256:
            out["description_sha256"] = self.description_sha256
        return out


@dataclass(frozen=True)
class CanonicalRecord:
    """One software-ordered, provider-independent inference record."""

    id: str
    sequence: int
    kind: RecordKind
    role: Optional[SemanticRole]
    actor: ActorKind
    initiator: ActorKind
    source_ref: Optional[ItemRef] = None
    source_label: str = ""
    call_id: str = ""
    tool_name: str = ""
    turn_id: str = ""
    parent_record_id: str = ""
    visibility: Visibility = Visibility.CONVERSATIONAL
    authority: AuthorityScope = AuthorityScope.NONE
    trusted: Optional[bool] = None
    representation: Optional[Level] = None
    validity_generation: str = ""
    prompt_slot_id: str = ""
    prompt_slot_version: str = ""
    parts: tuple[PayloadPart, ...] = ()
    attachments: tuple[ProviderAttachment, ...] = ()
    status: str = ""

    def __post_init__(self) -> None:
        if not self.id:
            raise ValueError("canonical record requires a non-empty id")
        if self.sequence < 1:
            raise ValueError("canonical record sequence starts at 1")
        object.__setattr__(self, "kind", RecordKind(self.kind))
        if self.role is not None:
            object.__setattr__(self, "role", SemanticRole(self.role))
        object.__setattr__(self, "actor", ActorKind(self.actor))
        object.__setattr__(self, "initiator", ActorKind(self.initiator))
        object.__setattr__(self, "visibility", Visibility(self.visibility))
        object.__setattr__(self, "authority", AuthorityScope(self.authority))
        if self.representation is not None:
            object.__setattr__(self, "representation", Level(self.representation))
        object.__setattr__(self, "parts", tuple(self.parts))
        object.__setattr__(self, "attachments", tuple(self.attachments))

    def to_normalized_dict(self, *, include_attachments: bool = False) -> dict[str, Any]:
        """Serialize for canonical comparison, excluding provider-only attachments by default."""
        out: dict[str, Any] = {
            "id": self.id,
            "sequence": self.sequence,
            "kind": self.kind.value,
            "actor": self.actor.value,
            "initiator": self.initiator.value,
            "visibility": self.visibility.value,
            "authority": self.authority.value,
            "parts": [part.to_dict() for part in self.parts],
        }
        if self.role is not None:
            out["role"] = self.role.value
        if self.source_ref is not None:
            out["source_ref"] = self.source_ref.to_dict()
        if self.source_label:
            out["source_label"] = self.source_label
        if self.call_id:
            out["call_id"] = self.call_id
        if self.tool_name:
            out["tool_name"] = self.tool_name
        if self.turn_id:
            out["turn_id"] = self.turn_id
        if self.parent_record_id:
            out["parent_record_id"] = self.parent_record_id
        if self.trusted is not None:
            out["trusted"] = self.trusted
        if self.representation is not None:
            out["representation"] = self.representation.value
        if self.validity_generation:
            out["validity_generation"] = self.validity_generation
        if self.prompt_slot_id:
            out["prompt_slot_id"] = self.prompt_slot_id
        if self.prompt_slot_version:
            out["prompt_slot_version"] = self.prompt_slot_version
        if self.status:
            out["status"] = self.status
        if include_attachments and self.attachments:
            out["attachments"] = [att.to_dict() for att in self.attachments]
        return out


@dataclass(frozen=True)
class CanonicalEnvelope:
    """Target-independent envelope describing an inference request."""

    schema_version: int = CANONICAL_SCHEMA_VERSION
    owner: str = ""
    project: str = ""
    session_id: str = ""
    branch: str = ""
    run_id: str = ""
    turn_id: str = ""
    objective: Optional[ItemRef] = None
    step: Optional[ItemRef] = None
    mode: str = ""
    epoch: int = 0
    tools: tuple[ToolCapability, ...] = ()
    policy_refs: tuple[ItemRef, ...] = ()
    config_refs: tuple[ItemRef, ...] = ()
    token_ceiling: Optional[int] = None

    def __post_init__(self) -> None:
        if self.schema_version < 1:
            raise ValueError("canonical schema_version must be >= 1")
        object.__setattr__(self, "tools", tuple(self.tools))
        object.__setattr__(self, "policy_refs", tuple(self.policy_refs))
        object.__setattr__(self, "config_refs", tuple(self.config_refs))

    def to_normalized_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "schema_version": self.schema_version,
            "epoch": self.epoch,
            "tools": [tool.to_dict() for tool in self.tools],
        }
        for name in ("owner", "project", "session_id", "branch", "run_id", "turn_id", "mode"):
            value = getattr(self, name)
            if value:
                out[name] = value
        if self.objective is not None:
            out["objective"] = self.objective.to_dict()
        if self.step is not None:
            out["step"] = self.step.to_dict()
        if self.policy_refs:
            out["policy_refs"] = [ref.to_dict() for ref in self.policy_refs]
        if self.config_refs:
            out["config_refs"] = [ref.to_dict() for ref in self.config_refs]
        if self.token_ceiling is not None:
            out["token_ceiling"] = self.token_ceiling
        return out


@dataclass(frozen=True)
class CanonicalRequest:
    """Complete canonical view of one inference request.

    ``observed_provider``, ``observed_model``, and ``manifest_id`` are kept
    outside canonical semantics so comparing projections across providers or
    renderers depends only on the canonical envelope and records.
    """

    envelope: CanonicalEnvelope
    records: tuple[CanonicalRecord, ...] = ()
    attachments: tuple[ProviderAttachment, ...] = ()
    manifest_id: str = ""
    observed_provider: str = ""
    observed_model: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "records", tuple(self.records))
        object.__setattr__(self, "attachments", tuple(self.attachments))
        seen: set[str] = set()
        for record in self.records:
            if record.id in seen:
                raise ValueError(f"duplicate canonical record id: {record.id!r}")
            seen.add(record.id)


@dataclass(frozen=True)
class CanonicalDiff:
    """Result of comparing two canonical captures by record ID."""

    matched: bool
    missing_in_actual: tuple[str, ...] = ()
    extra_in_actual: tuple[str, ...] = ()
    changed_records: tuple[tuple[str, tuple[str, ...]], ...] = ()
    order_mismatch: bool = False
    envelope_diffs: tuple[str, ...] = ()


def _canonical_tools(tools: Optional[Sequence[Mapping[str, Any]]]) -> tuple[ToolCapability, ...]:
    if not tools:
        return ()
    out: list[ToolCapability] = []
    for tool in tools:
        if not isinstance(tool, Mapping):
            continue
        function = tool.get("function")
        named = function if isinstance(function, Mapping) else tool
        name = str(named.get("name") or tool.get("type") or "")
        serialized = json.dumps(_thaw(tool), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        raw = serialized.encode("utf-8", errors="surrogatepass")
        desc = named.get("description")
        desc_hash = content_version(desc) if isinstance(desc, str) and desc else ""
        out.append(ToolCapability(
            name=name,
            schema_sha256=_sha256_bytes(raw),
            description_sha256=desc_hash,
            bytes=len(raw),
        ))
    return tuple(out)


def _content_parts(content: Any, legacy_images: Any = None) -> tuple[PayloadPart, ...]:
    parts: list[PayloadPart] = []
    if isinstance(content, str):
        if content:
            parts.append(PayloadPart(
                kind=PartKind.TEXT,
                text=content,
                bytes=_text_bytes_len(content),
                sha256=content_version(content),
            ))
    elif isinstance(content, list):
        for index, block in enumerate(content):
            if isinstance(block, str):
                parts.append(PayloadPart(
                    kind=PartKind.TEXT,
                    text=block,
                    bytes=_text_bytes_len(block),
                    sha256=content_version(block),
                ))
                continue
            if not isinstance(block, Mapping):
                serialized = json.dumps(_thaw(block), sort_keys=True, ensure_ascii=False)
                parts.append(PayloadPart(
                    kind=PartKind.STRUCTURED,
                    data={"value": _thaw(block)},
                    bytes=_text_bytes_len(serialized),
                    sha256=content_version(serialized),
                ))
                continue
            block_type = str(block.get("type") or "")
            if block_type == "text" and isinstance(block.get("text"), str):
                text = block["text"]
                parts.append(PayloadPart(
                    kind=PartKind.TEXT,
                    text=text,
                    bytes=_text_bytes_len(text),
                    sha256=content_version(text),
                ))
            elif block_type in _MEDIA_BLOCK_TYPES:
                btype, media_type, byte_len, digest = _extract_media_descriptor(block, index)
                parts.append(PayloadPart(
                    kind=PartKind.MEDIA_REF,
                    media_ref=ItemRef("media", f"{btype}:{index}", digest),
                    media_type=media_type,
                    bytes=byte_len,
                    sha256=digest,
                ))
            elif block_type == "cited_span" and isinstance(block.get("text"), str):
                text = block["text"]
                citation = None
                if isinstance(block.get("citation"), Mapping) and block["citation"].get("kind"):
                    citation = ItemRef.from_dict(block["citation"])
                parts.append(PayloadPart(
                    kind=PartKind.CITED_SPAN,
                    text=text,
                    citation=citation,
                    span_start=block.get("span_start") if isinstance(block.get("span_start"), int) else None,
                    span_end=block.get("span_end") if isinstance(block.get("span_end"), int) else None,
                    bytes=_text_bytes_len(text),
                    sha256=content_version(text),
                ))
            else:
                thawed = _thaw(block)
                serialized = json.dumps(thawed, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
                parts.append(PayloadPart(
                    kind=PartKind.STRUCTURED,
                    data=thawed,
                    bytes=_text_bytes_len(serialized),
                    sha256=content_version(serialized),
                ))
    elif content is not None:
        thawed = _thaw(content)
        serialized = json.dumps(thawed, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        parts.append(PayloadPart(
            kind=PartKind.STRUCTURED,
            data={"value": thawed},
            bytes=_text_bytes_len(serialized),
            sha256=content_version(serialized),
        ))

    if isinstance(legacy_images, list):
        for index, image in enumerate(legacy_images):
            if not isinstance(image, str):
                continue
            match = _DATA_URL_MIME_RE.match(image)
            media_type = match.group(1).lower() if match else "image"
            digest = content_version(image)
            parts.append(PayloadPart(
                kind=PartKind.MEDIA_REF,
                media_ref=ItemRef("media", f"image:{index}", digest),
                media_type=media_type,
                bytes=_text_bytes_len(image),
                sha256=digest,
            ))
    return tuple(parts)


def _extract_attachments(
    message: Mapping[str, Any],
    metadata: Mapping[str, Any],
    *,
    record_id: str,
    provider: str,
) -> tuple[ProviderAttachment, ...]:
    provider_name = provider or "unspecified"
    items: list[ProviderAttachment] = []
    for key in sorted(message.keys()):
        if key in _OPAQUE_MESSAGE_KEYS and message[key] is not None:
            items.append(ProviderAttachment(
                provider=provider_name,
                key=key,
                value=message[key],
                record_id=record_id,
            ))
    for key in sorted(metadata.keys()):
        if _is_opaque_metadata_key(key) and metadata[key] is not None:
            items.append(ProviderAttachment(
                provider=provider_name,
                key=f"metadata.{key}",
                value=metadata[key],
                record_id=record_id,
            ))
    return tuple(items)


def _extract_tool_call_attachments(
    tool_call: Mapping[str, Any],
    *,
    record_id: str,
    provider: str,
) -> tuple[ProviderAttachment, ...]:
    """Extract opaque provider-only continuation fields (e.g. Gemini extra_content)."""
    provider_name = provider or "unspecified"
    items: list[ProviderAttachment] = []
    keys = dict.keys(tool_call) if isinstance(tool_call, dict) else tool_call.keys()
    for key in sorted(keys, key=str):
        if key in _OPAQUE_TOOL_CALL_KEYS:
            value = dict.__getitem__(tool_call, key) if isinstance(tool_call, dict) else tool_call[key]
            if value is not None:
                items.append(ProviderAttachment(
                    provider=provider_name,
                    key=key,
                    value=value,
                    record_id=record_id,
                ))
    return tuple(items)


def _parts_source_version(parts: tuple[PayloadPart, ...]) -> str:
    if len(parts) == 1 and parts[0].sha256:
        return parts[0].sha256
    if parts:
        return content_version("\n".join(part.sha256 for part in parts))
    return ""


def _unique_id(base: str, used: set[str], sequence: int) -> str:
    candidate = base
    if candidate in used:
        candidate = f"{base}#{sequence}"
    used.add(candidate)
    return candidate


def _source_ref_for(
    kind: str,
    metadata: Mapping[str, Any],
    parts: tuple[PayloadPart, ...],
    *,
    matched_slot: Optional[PromptSlot] = None,
    call_id: str = "",
) -> Optional[ItemRef]:
    if matched_slot is not None:
        return ItemRef(
            kind="prompt",
            id=matched_slot.prompt_id,
            version=content_version(matched_slot.content),
            revision=str(matched_slot.version),
        )
    raw_ref = metadata.get("item_ref")
    if isinstance(raw_ref, Mapping) and isinstance(raw_ref.get("kind"), str):
        try:
            return ItemRef.from_dict(raw_ref)
        except ValueError:
            pass
    db_id = metadata.get("_db_id")
    item_id = "" if isinstance(db_id, bool) or db_id is None else str(db_id)
    if call_id and not item_id:
        item_id = call_id
    version = ""
    if len(parts) == 1 and parts[0].sha256:
        version = parts[0].sha256
    elif parts:
        combined = "\n".join(part.sha256 for part in parts)
        version = content_version(combined)
    revision = str(metadata.get("revision") or "") if isinstance(metadata.get("revision"), str) else ""
    ref_kind = _safe_token(kind).lower().replace("-", "_").replace(":", "_").replace(".", "_")
    if not ref_kind or not ref_kind[0].isalpha():
        ref_kind = "record"
    return ItemRef(kind=ref_kind, id=item_id, version=version, revision=revision)


def _representation_level(metadata: Mapping[str, Any]) -> Optional[Level]:
    raw = metadata.get("representation") or metadata.get("level")
    if isinstance(raw, Level):
        return raw
    if isinstance(raw, str):
        return _KNOWN_REPRESENTATION_LEVELS.get(raw.lower())
    return None


def canonical_record_from_prompt_slot(
    slot: PromptSlot,
    *,
    sequence: int,
    record_id: str = "",
    turn_id: str = "",
    instructional_authority: str = "",
) -> CanonicalRecord:
    """Project an existing :class:`PromptSlot` into a canonical record without duplicating it.

    Matches ``src/prompts/renderer.py``: only ``role == "system"`` slots are
    unconditional ``POLICY`` instructions. Trusted non-system slots carry
    ``SCOPED_TASK`` authority only when an explicit ``instructional_authority``
    from ``builder._KNOWN_AUTHORITIES`` is declared; otherwise they stay
    ``EVIDENCE_ONLY``. Untrusted wrappers are always ``EVIDENCE_ONLY``.
    """
    is_untrusted = slot.trust_boundary == "untrusted_wrapper"
    explicit_auth = (
        instructional_authority
        if (not is_untrusted and instructional_authority in _KNOWN_SCOPED_AUTHORITIES)
        else ""
    )
    if is_untrusted:
        kind = RecordKind.OBSERVATION_RESULT
        role: Optional[SemanticRole] = SemanticRole.TOOL
        actor = ActorKind.HARNESS
        authority = AuthorityScope.EVIDENCE_ONLY
        trusted = False
    elif slot.role == "system":
        kind = RecordKind.AUTHORIZED_INSTRUCTION
        role = SemanticRole.SYSTEM
        actor = ActorKind.SYSTEM
        authority = AuthorityScope.POLICY
        trusted = True
    elif explicit_auth == "task":
        kind = RecordKind.TASK_OBJECTIVE
        role = None
        actor = ActorKind.HARNESS
        authority = AuthorityScope.SCOPED_TASK
        trusted = True
    elif explicit_auth == "scoped_skill_procedure":
        kind = RecordKind.AUTHORIZED_INSTRUCTION
        role = SemanticRole.SYSTEM
        actor = ActorKind.SYSTEM
        authority = AuthorityScope.SCOPED_SKILL_PROCEDURE
        trusted = True
    elif explicit_auth == "scoped_writing_style":
        kind = RecordKind.AUTHORIZED_INSTRUCTION
        role = SemanticRole.SYSTEM
        actor = ActorKind.SYSTEM
        authority = AuthorityScope.SCOPED_WRITING_STYLE
        trusted = True
    else:
        kind = RecordKind.OBSERVATION_RESULT
        role = SemanticRole.TOOL
        actor = ActorKind.HARNESS
        authority = AuthorityScope.EVIDENCE_ONLY
        trusted = True

    part = PayloadPart(
        kind=PartKind.TEXT,
        text=slot.content,
        bytes=_text_bytes_len(slot.content),
        sha256=content_version(slot.content),
    )
    rid = record_id or f"rec:{sequence}:slot:{_safe_token(slot.slot_id)}"
    return CanonicalRecord(
        id=rid,
        sequence=sequence,
        kind=kind,
        role=role,
        actor=actor,
        initiator=actor,
        source_ref=ItemRef(
            kind="prompt",
            id=slot.prompt_id,
            version=part.sha256,
            revision=str(slot.version),
        ),
        source_label=slot.provenance_origin or slot.prompt_id,
        turn_id=turn_id,
        visibility=Visibility.INFERENCE_ONLY,
        authority=authority,
        trusted=trusted,
        prompt_slot_id=slot.slot_id,
        prompt_slot_version=str(slot.version),
        parts=(part,),
        status=explicit_auth,
    )


def project_canonical_request(
    messages: Sequence[Mapping[str, Any]],
    *,
    request: Optional[ContextRequest] = None,
    run_id: str = "",
    turn_id: str = "",
    session_id: str = "",
    epoch: int = 0,
    tools: Optional[Sequence[Mapping[str, Any]]] = None,
    prompt_slots: Sequence[PromptSlot] = (),
    provider: str = "",
    model: str = "",
    manifest_id: str = "",
    project: str = "",
    branch: str = "",
) -> CanonicalRequest:
    """Pure, non-mutating projection from pre-wire messages into a :class:`CanonicalRequest`.

    ``provider``, ``model``, and ``manifest_id`` are recorded only in the
    outer observational fields; they never alter ``envelope``, ``records``,
    record IDs, or sequence numbers.

    ``prompt_slots`` projection is available for slot-aware callers; live
    callers such as ``src.llm_core._stream_llm_inner`` do not fabricate
    :class:`PromptSlot` objects where none exist.
    """
    owner = request.caller.user if request is not None else ""
    resolved_session = session_id or (request.caller.chat_id or "" if request is not None else "")
    mode = request.purpose.value if request is not None else ""
    objective = request.objective if request is not None else None
    step = request.step if request is not None else None
    token_ceiling = request.token_ceiling if request is not None else None

    slots_by_slot_id = {slot.slot_id: slot for slot in prompt_slots}
    slots_by_prompt_id = {slot.prompt_id: slot for slot in prompt_slots}

    envelope = CanonicalEnvelope(
        schema_version=CANONICAL_SCHEMA_VERSION,
        owner=owner,
        project=project,
        session_id=resolved_session,
        branch=branch,
        run_id=run_id,
        turn_id=turn_id,
        objective=objective,
        step=step,
        mode=mode,
        epoch=epoch,
        tools=_canonical_tools(tools),
        token_ceiling=token_ceiling,
    )

    records: list[CanonicalRecord] = []
    used_ids: set[str] = set()
    call_intent_by_id: dict[str, str] = {}
    call_name_by_id: dict[str, str] = {}
    sequence = 0

    for msg_index, message in enumerate(messages or ()):
        if not isinstance(message, Mapping):
            sequence += 1
            rid = _unique_id(f"rec:{sequence}:unknown_entry", used_ids, sequence)
            thawed = _thaw(message)
            serialized = json.dumps(thawed, sort_keys=True, ensure_ascii=False)
            records.append(CanonicalRecord(
                id=rid,
                sequence=sequence,
                kind=RecordKind.OBSERVATION_RESULT,
                role=None,
                actor=ActorKind.UNKNOWN,
                initiator=ActorKind.UNKNOWN,
                turn_id=turn_id,
                visibility=Visibility.INTERNAL,
                authority=AuthorityScope.NONE,
                parts=(PayloadPart(
                    kind=PartKind.STRUCTURED,
                    data={"value": thawed},
                    bytes=_text_bytes_len(serialized),
                    sha256=content_version(serialized),
                ),),
                status="non_mapping_message",
            ))
            continue

        raw_role = message.get("role")
        role_str = raw_role if isinstance(raw_role, str) else ""
        raw_metadata = message.get("metadata")
        metadata: Mapping[str, Any] = raw_metadata if isinstance(raw_metadata, Mapping) else {}
        parts = _content_parts(message.get("content"), legacy_images=message.get("images"))
        raw_slot_id = (
            metadata.get("slot_id")
            if isinstance(metadata.get("slot_id"), str) and metadata.get("slot_id")
            else metadata.get("prompt_slot_id")
            if isinstance(metadata.get("prompt_slot_id"), str) and metadata.get("prompt_slot_id")
            else ""
        )
        matched_slot = (
            slots_by_slot_id.get(raw_slot_id)
            if raw_slot_id
            else slots_by_prompt_id.get(metadata.get("prompt_id"))
            if isinstance(metadata.get("prompt_id"), str)
            else None
        )
        resolved_slot_id = matched_slot.slot_id if matched_slot else raw_slot_id
        resolved_slot_version = str(matched_slot.version) if matched_slot else ""
        trusted = metadata.get("trusted") if isinstance(metadata.get("trusted"), bool) else None
        rep_level = _representation_level(metadata)
        validity = str(metadata.get("validity_generation") or metadata.get("generation") or "")
        source_label = str(metadata.get("source") or "")
        db_id = metadata.get("_db_id")
        db_id_str = "" if isinstance(db_id, bool) or db_id is None else str(db_id)

        if role_str == "system":
            sequence += 1
            if metadata.get("compacted") is True:
                rid = _unique_id(
                    f"rec:{sequence}:compaction:{_safe_token(db_id_str)}" if db_id_str
                    else f"rec:{sequence}:compaction",
                    used_ids, sequence,
                )
                records.append(CanonicalRecord(
                    id=rid,
                    sequence=sequence,
                    kind=RecordKind.OBSERVATION_RESULT,
                    role=SemanticRole.TOOL,
                    actor=ActorKind.HARNESS,
                    initiator=ActorKind.HARNESS,
                    source_ref=_source_ref_for("summary", metadata, parts, matched_slot=matched_slot),
                    source_label=source_label or "conversation compaction summary",
                    turn_id=turn_id,
                    visibility=Visibility.INFERENCE_ONLY,
                    authority=AuthorityScope.EVIDENCE_ONLY,
                    trusted=False if trusted is None else trusted,
                    representation=rep_level or Level.SUMMARY,
                    validity_generation=validity,
                    prompt_slot_id=resolved_slot_id,
                    prompt_slot_version=resolved_slot_version,
                    parts=parts,
                    attachments=_extract_attachments(message, metadata, record_id=rid, provider=provider),
                    status="compacted",
                ))
            elif is_research_spinoff_message(message):
                # Match native serializer (src/llm_core.py -> research_spinoff_context_message):
                # stored Research Discuss primers are untrusted reference evidence, never POLICY.
                rid = _unique_id(
                    f"rec:{sequence}:context:{_safe_token(db_id_str)}" if db_id_str
                    else f"rec:{sequence}:context",
                    used_ids, sequence,
                )
                records.append(CanonicalRecord(
                    id=rid,
                    sequence=sequence,
                    kind=RecordKind.OBSERVATION_RESULT,
                    role=SemanticRole.TOOL,
                    actor=ActorKind.HARNESS,
                    initiator=ActorKind.HARNESS,
                    source_ref=_source_ref_for("context", metadata, parts, matched_slot=matched_slot),
                    source_label=RESEARCH_SPINOFF_SOURCE,
                    turn_id=turn_id,
                    visibility=Visibility.INFERENCE_ONLY,
                    authority=AuthorityScope.EVIDENCE_ONLY,
                    trusted=False,
                    representation=rep_level,
                    validity_generation=validity,
                    prompt_slot_id=resolved_slot_id,
                    prompt_slot_version=resolved_slot_version,
                    parts=parts,
                    attachments=_extract_attachments(message, metadata, record_id=rid, provider=provider),
                    status="following_user",
                ))
            else:
                rid = _unique_id(
                    f"rec:{sequence}:instruction:{_safe_token(resolved_slot_id)}" if resolved_slot_id
                    else f"rec:{sequence}:instruction",
                    used_ids, sequence,
                )
                records.append(CanonicalRecord(
                    id=rid,
                    sequence=sequence,
                    kind=RecordKind.AUTHORIZED_INSTRUCTION,
                    role=SemanticRole.SYSTEM,
                    actor=ActorKind.SYSTEM,
                    initiator=ActorKind.SYSTEM,
                    source_ref=_source_ref_for("instructions", metadata, parts, matched_slot=matched_slot),
                    source_label=source_label or (matched_slot.prompt_id if matched_slot else ""),
                    turn_id=turn_id,
                    visibility=Visibility.INFERENCE_ONLY,
                    authority=AuthorityScope.POLICY,
                    trusted=True if trusted is None else trusted,
                    representation=rep_level,
                    validity_generation=validity,
                    prompt_slot_id=resolved_slot_id,
                    prompt_slot_version=resolved_slot_version,
                    parts=parts,
                    attachments=_extract_attachments(message, metadata, record_id=rid, provider=provider),
                ))

        elif role_str == "server_task":
            sequence += 1
            caller_kind = metadata.get("caller_kind")
            initiator = ActorKind.HUMAN if caller_kind == "human" else ActorKind.HARNESS
            rid = _unique_id(f"rec:{sequence}:task_objective", used_ids, sequence)
            records.append(CanonicalRecord(
                id=rid,
                sequence=sequence,
                kind=RecordKind.TASK_OBJECTIVE,
                role=None,
                actor=ActorKind.HARNESS,
                initiator=initiator,
                source_ref=_source_ref_for("task", metadata, parts, matched_slot=matched_slot),
                source_label=source_label or str(metadata.get("request_kind") or "server_task"),
                turn_id=turn_id,
                visibility=Visibility.INFERENCE_ONLY,
                authority=AuthorityScope.SCOPED_TASK,
                trusted=True if trusted is None else trusted,
                representation=rep_level,
                validity_generation=validity,
                prompt_slot_id=resolved_slot_id,
                prompt_slot_version=resolved_slot_version,
                parts=parts,
                attachments=_extract_attachments(message, metadata, record_id=rid, provider=provider),
                status=str(metadata.get("request_kind") or ""),
            ))

        elif role_str == "server_context":
            sequence += 1
            ctx_call_id = str(metadata.get("tool_call_id") or "")
            parent_id = call_intent_by_id.get(ctx_call_id, "") if ctx_call_id else ""
            association = str(metadata.get("association") or "")
            raw_inst_auth = metadata.get("instructional_authority")
            inst_auth = (
                raw_inst_auth
                if (isinstance(raw_inst_auth, str) and raw_inst_auth in _KNOWN_SCOPED_AUTHORITIES)
                else ""
            )
            if inst_auth == "task" and trusted is True:
                rec_kind = RecordKind.TASK_OBJECTIVE
                rec_role: Optional[SemanticRole] = None
                rec_actor = ActorKind.HARNESS
                rec_authority = AuthorityScope.SCOPED_TASK
                rec_trusted = True
                id_prefix = "task_slot"
            elif inst_auth == "scoped_skill_procedure":
                # Keep instructional scope and trusted taint independent (builder.view_of).
                rec_kind = RecordKind.OBSERVATION_RESULT
                rec_role = SemanticRole.TOOL
                rec_actor = ActorKind.HARNESS
                rec_authority = AuthorityScope.SCOPED_SKILL_PROCEDURE
                rec_trusted = False if trusted is None else trusted
                id_prefix = "scoped_skill"
            elif inst_auth == "scoped_writing_style":
                rec_kind = RecordKind.OBSERVATION_RESULT
                rec_role = SemanticRole.TOOL
                rec_actor = ActorKind.HARNESS
                rec_authority = AuthorityScope.SCOPED_WRITING_STYLE
                rec_trusted = False if trusted is None else trusted
                id_prefix = "scoped_style"
            else:
                rec_kind = RecordKind.OBSERVATION_RESULT
                rec_role = SemanticRole.TOOL
                rec_actor = ActorKind.HARNESS
                rec_authority = AuthorityScope.EVIDENCE_ONLY
                rec_trusted = False if trusted is None else trusted
                id_prefix = "context"
            rid = _unique_id(
                f"rec:{sequence}:{id_prefix}:{_safe_token(ctx_call_id)}" if ctx_call_id
                else f"rec:{sequence}:{id_prefix}:{_safe_token(resolved_slot_id)}" if resolved_slot_id and inst_auth and rec_authority is not AuthorityScope.EVIDENCE_ONLY
                else f"rec:{sequence}:{id_prefix}",
                used_ids, sequence,
            )
            records.append(CanonicalRecord(
                id=rid,
                sequence=sequence,
                kind=rec_kind,
                role=rec_role,
                actor=rec_actor,
                initiator=rec_actor,
                source_ref=_source_ref_for(
                    "task" if rec_authority is AuthorityScope.SCOPED_TASK else "context",
                    metadata, parts, matched_slot=matched_slot, call_id=ctx_call_id,
                ),
                source_label=source_label,
                call_id=ctx_call_id,
                turn_id=turn_id,
                parent_record_id=parent_id,
                visibility=Visibility.INFERENCE_ONLY,
                authority=rec_authority,
                trusted=rec_trusted,
                representation=rep_level,
                validity_generation=validity,
                prompt_slot_id=resolved_slot_id,
                prompt_slot_version=resolved_slot_version,
                parts=parts,
                attachments=_extract_attachments(message, metadata, record_id=rid, provider=provider),
                status=association,
            ))

        elif role_str == "user":
            sequence += 1
            rid = _unique_id(
                f"rec:{sequence}:user_turn:{_safe_token(db_id_str)}" if db_id_str
                else f"rec:{sequence}:user_turn",
                used_ids, sequence,
            )
            records.append(CanonicalRecord(
                id=rid,
                sequence=sequence,
                kind=RecordKind.USER_TURN,
                role=SemanticRole.USER,
                actor=ActorKind.HUMAN,
                initiator=ActorKind.HUMAN,
                source_ref=_source_ref_for("message", metadata, parts),
                source_label=source_label,
                turn_id=turn_id,
                visibility=Visibility.CONVERSATIONAL,
                authority=AuthorityScope.USER_REQUEST,
                trusted=trusted,
                representation=rep_level,
                validity_generation=validity,
                parts=parts,
                attachments=_extract_attachments(message, metadata, record_id=rid, provider=provider),
            ))

        elif role_str == "assistant":
            sequence += 1
            tool_calls = message.get("tool_calls")
            has_tool_calls = isinstance(tool_calls, list) and len(tool_calls) > 0
            status = "tool_only" if has_tool_calls and not parts else ("empty" if not parts and not has_tool_calls else "")
            assistant_id = _unique_id(
                f"rec:{sequence}:model_output:{_safe_token(db_id_str)}" if db_id_str
                else f"rec:{sequence}:model_output",
                used_ids, sequence,
            )
            records.append(CanonicalRecord(
                id=assistant_id,
                sequence=sequence,
                kind=RecordKind.MODEL_OUTPUT,
                role=SemanticRole.ASSISTANT,
                actor=ActorKind.MODEL,
                initiator=ActorKind.MODEL,
                source_ref=_source_ref_for("message", metadata, parts),
                source_label=source_label,
                turn_id=turn_id,
                visibility=Visibility.CONVERSATIONAL,
                authority=AuthorityScope.NONE,
                trusted=trusted,
                representation=rep_level,
                validity_generation=validity,
                parts=parts,
                attachments=_extract_attachments(message, metadata, record_id=assistant_id, provider=provider),
                status=status,
            ))
            if has_tool_calls:
                for call_index, tool_call in enumerate(tool_calls):
                    sequence += 1
                    tc = tool_call if isinstance(tool_call, Mapping) else {}
                    tc_id = str(tc.get("id") or "")
                    fn = tc.get("function") if isinstance(tc.get("function"), Mapping) else {}
                    fn_name = str(fn.get("name") or tc.get("name") or "")
                    raw_args = fn.get("arguments") if "arguments" in fn else tc.get("arguments")
                    call_payload = {
                        "name": fn_name,
                        "type": str(tc.get("type") or "function"),
                        "arguments": _thaw(raw_args),
                    }
                    serialized = json.dumps(call_payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
                    call_record_id = _unique_id(
                        f"rec:{sequence}:call_intent:{_safe_token(tc_id)}" if tc_id
                        else f"rec:{sequence}:call_intent:idx_{call_index}",
                        used_ids, sequence,
                    )
                    if tc_id and tc_id not in call_intent_by_id:
                        call_intent_by_id[tc_id] = call_record_id
                        call_name_by_id[tc_id] = fn_name
                    records.append(CanonicalRecord(
                        id=call_record_id,
                        sequence=sequence,
                        kind=RecordKind.CALL_INTENT,
                        role=SemanticRole.ASSISTANT,
                        actor=ActorKind.MODEL,
                        initiator=ActorKind.MODEL,
                        source_ref=ItemRef("tool_call", tc_id, content_version(serialized)),
                        call_id=tc_id,
                        tool_name=fn_name,
                        turn_id=turn_id,
                        parent_record_id=assistant_id,
                        visibility=Visibility.CONVERSATIONAL,
                        authority=AuthorityScope.NONE,
                        parts=(PayloadPart(
                            kind=PartKind.STRUCTURED,
                            data=call_payload,
                            bytes=_text_bytes_len(serialized),
                            sha256=content_version(serialized),
                        ),),
                        attachments=_extract_tool_call_attachments(
                            tc, record_id=call_record_id, provider=provider,
                        ),
                        status="" if tc_id else "missing_call_id",
                    ))

        elif role_str == "tool":
            sequence += 1
            call_id = str(message.get("tool_call_id") or message.get("call_id") or "")
            parent_id = call_intent_by_id.get(call_id, "") if call_id else ""
            tool_name = str(message.get("name") or call_name_by_id.get(call_id, ""))
            rid = _unique_id(
                f"rec:{sequence}:tool_result:{_safe_token(call_id)}" if call_id
                else f"rec:{sequence}:tool_result",
                used_ids, sequence,
            )
            records.append(CanonicalRecord(
                id=rid,
                sequence=sequence,
                kind=RecordKind.OBSERVATION_RESULT,
                role=SemanticRole.TOOL,
                actor=ActorKind.TOOL,
                initiator=ActorKind.MODEL if parent_id else ActorKind.UNKNOWN,
                source_ref=_source_ref_for("tool_result", metadata, parts, call_id=call_id),
                source_label=source_label or tool_name,
                call_id=call_id,
                tool_name=tool_name,
                turn_id=turn_id,
                parent_record_id=parent_id,
                visibility=Visibility.CONVERSATIONAL,
                authority=AuthorityScope.EVIDENCE_ONLY,
                trusted=False if trusted is None else trusted,
                representation=rep_level,
                validity_generation=validity,
                parts=parts,
                attachments=_extract_attachments(message, metadata, record_id=rid, provider=provider),
                status="" if parent_id else "unmatched_call",
            ))

        else:
            sequence += 1
            rid = _unique_id(f"rec:{sequence}:unknown_role", used_ids, sequence)
            records.append(CanonicalRecord(
                id=rid,
                sequence=sequence,
                kind=RecordKind.OBSERVATION_RESULT,
                role=None,
                actor=ActorKind.UNKNOWN,
                initiator=ActorKind.UNKNOWN,
                source_ref=_source_ref_for("unknown", metadata, parts),
                source_label=source_label,
                turn_id=turn_id,
                visibility=Visibility.INTERNAL,
                authority=AuthorityScope.NONE,
                trusted=trusted,
                representation=rep_level,
                validity_generation=validity,
                parts=parts,
                attachments=_extract_attachments(message, metadata, record_id=rid, provider=provider),
                status=f"unknown_role:{role_str or 'missing'}",
            ))

    return CanonicalRequest(
        envelope=envelope,
        records=tuple(records),
        manifest_id=manifest_id,
        observed_provider=provider,
        observed_model=model,
    )


def project_from_transcript(
    transcript: Transcript,
    *,
    request: Optional[ContextRequest] = None,
    run_id: str = "",
    turn_id: str = "",
    epoch: int = 0,
    provider: str = "",
    model: str = "",
) -> CanonicalRequest:
    """Project an existing :class:`Transcript` without modifying or adding entries."""
    envelope = CanonicalEnvelope(
        schema_version=CANONICAL_SCHEMA_VERSION,
        owner=request.caller.user if request is not None else "",
        session_id=transcript.session_id or (request.caller.chat_id or "" if request is not None else ""),
        run_id=run_id,
        turn_id=turn_id,
        objective=request.objective if request is not None else None,
        step=request.step if request is not None else None,
        mode=request.purpose.value if request is not None else "",
        epoch=epoch,
        token_ceiling=request.token_ceiling if request is not None else None,
    )
    records: list[CanonicalRecord] = []
    used_ids: set[str] = set()
    call_intent_by_id: dict[str, str] = {}
    sequence = 0

    for entry in transcript.entries:
        if not isinstance(entry, TranscriptEntry):
            continue
        sequence += 1
        extra_content = entry.extra.get("content") if isinstance(entry.extra, Mapping) and "content" in entry.extra else None
        extra_message = entry.extra.get("message") if isinstance(entry.extra, Mapping) and isinstance(entry.extra.get("message"), Mapping) else {}
        legacy_images = extra_message.get("images") if isinstance(extra_message, Mapping) else None
        if extra_content is not None or legacy_images is not None:
            parts = _content_parts(
                extra_content if extra_content is not None else entry.text,
                legacy_images=legacy_images,
            )
        else:
            parts = (
                (PayloadPart(
                    kind=PartKind.TEXT,
                    text=entry.text,
                    bytes=_text_bytes_len(entry.text),
                    sha256=content_version(entry.text),
                ),)
                if entry.text
                else ()
            )
        parts_version = _parts_source_version(parts)
        base_id = f"tr:{_safe_token(entry.id)}"
        rid = _unique_id(base_id, used_ids, sequence)

        if entry.kind == EntryKind.USER.value:
            records.append(CanonicalRecord(
                id=rid, sequence=sequence, kind=RecordKind.USER_TURN,
                role=SemanticRole.USER, actor=ActorKind.HUMAN, initiator=ActorKind.HUMAN,
                source_ref=ItemRef("transcript", entry.id, parts_version),
                turn_id=turn_id, visibility=Visibility.CONVERSATIONAL,
                authority=AuthorityScope.USER_REQUEST, parts=parts,
            ))
        elif entry.kind == EntryKind.ASSISTANT.value:
            records.append(CanonicalRecord(
                id=rid, sequence=sequence, kind=RecordKind.MODEL_OUTPUT,
                role=SemanticRole.ASSISTANT, actor=ActorKind.MODEL, initiator=ActorKind.MODEL,
                source_ref=ItemRef("transcript", entry.id, parts_version),
                turn_id=turn_id, visibility=Visibility.CONVERSATIONAL,
                authority=AuthorityScope.NONE, parts=parts,
            ))
        elif entry.kind == EntryKind.THINKING.value:
            # Reasoning stays in an opaque provider-bound attachment, never prose
            # parts or canonical source_ref.version (so default comparison ignores it).
            att = ProviderAttachment(
                provider=provider or entry.harness or "unspecified",
                key="reasoning_content",
                value=entry.text,
                record_id=rid,
            )
            records.append(CanonicalRecord(
                id=rid, sequence=sequence, kind=RecordKind.MODEL_OUTPUT,
                role=SemanticRole.ASSISTANT, actor=ActorKind.MODEL, initiator=ActorKind.MODEL,
                source_ref=ItemRef("transcript", entry.id),
                turn_id=turn_id, visibility=Visibility.INTERNAL,
                authority=AuthorityScope.NONE, parts=(), attachments=(att,),
                status="thinking_attachment",
            ))
        elif entry.kind == EntryKind.TOOL_USE.value:
            call_payload = {"name": entry.tool_name or "", "arguments": entry.arguments}
            serialized = json.dumps(call_payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
            if entry.call_id and entry.call_id not in call_intent_by_id:
                call_intent_by_id[entry.call_id] = rid
            records.append(CanonicalRecord(
                id=rid, sequence=sequence, kind=RecordKind.CALL_INTENT,
                role=SemanticRole.ASSISTANT, actor=ActorKind.MODEL, initiator=ActorKind.MODEL,
                source_ref=ItemRef("tool_call", entry.call_id or entry.id, content_version(serialized)),
                call_id=entry.call_id or "", tool_name=entry.tool_name or "",
                turn_id=turn_id, visibility=Visibility.CONVERSATIONAL,
                authority=AuthorityScope.NONE,
                parts=(PayloadPart(
                    kind=PartKind.STRUCTURED, data=call_payload,
                    bytes=_text_bytes_len(serialized), sha256=content_version(serialized),
                ),),
            ))
        elif entry.kind == EntryKind.TOOL_RESULT.value:
            parent_id = call_intent_by_id.get(entry.call_id or "", "")
            records.append(CanonicalRecord(
                id=rid, sequence=sequence, kind=RecordKind.OBSERVATION_RESULT,
                role=SemanticRole.TOOL, actor=ActorKind.TOOL,
                initiator=ActorKind.MODEL if parent_id else ActorKind.UNKNOWN,
                source_ref=ItemRef("tool_result", entry.call_id or entry.id, parts[0].sha256 if parts else ""),
                call_id=entry.call_id or "", tool_name=entry.tool_name or "",
                turn_id=turn_id, parent_record_id=parent_id,
                visibility=Visibility.CONVERSATIONAL,
                authority=AuthorityScope.EVIDENCE_ONLY, trusted=False,
                parts=parts,
                status="error" if entry.is_error else ("" if parent_id else "unmatched_call"),
            ))
        elif entry.kind == EntryKind.SUMMARY.value:
            records.append(CanonicalRecord(
                id=rid, sequence=sequence, kind=RecordKind.OBSERVATION_RESULT,
                role=SemanticRole.TOOL, actor=ActorKind.HARNESS, initiator=ActorKind.HARNESS,
                source_ref=ItemRef("summary", entry.id, parts[0].sha256 if parts else ""),
                source_label="conversation compaction summary",
                turn_id=turn_id, visibility=Visibility.INFERENCE_ONLY,
                authority=AuthorityScope.EVIDENCE_ONLY, trusted=False,
                representation=Level.SUMMARY, parts=parts, status="compacted",
            ))
        elif entry.kind == EntryKind.SYSTEM.value:
            records.append(CanonicalRecord(
                id=rid, sequence=sequence, kind=RecordKind.AUTHORIZED_INSTRUCTION,
                role=SemanticRole.SYSTEM, actor=ActorKind.SYSTEM, initiator=ActorKind.SYSTEM,
                source_ref=ItemRef("instructions", entry.id, parts[0].sha256 if parts else ""),
                turn_id=turn_id, visibility=Visibility.INFERENCE_ONLY,
                authority=AuthorityScope.POLICY, trusted=True, parts=parts,
            ))
        else:
            records.append(CanonicalRecord(
                id=rid, sequence=sequence, kind=RecordKind.OBSERVATION_RESULT,
                role=None, actor=ActorKind.UNKNOWN, initiator=ActorKind.UNKNOWN,
                source_ref=ItemRef("transcript", entry.id, parts[0].sha256 if parts else ""),
                turn_id=turn_id, visibility=Visibility.INTERNAL,
                authority=AuthorityScope.NONE, parts=parts,
                status=f"unknown_kind:{entry.kind}",
            ))

    return CanonicalRequest(
        envelope=envelope,
        records=tuple(records),
        observed_provider=provider,
        observed_model=model,
    )


def normalized_canonical_dict(
    canonical: CanonicalRequest,
    *,
    include_attachments: bool = False,
) -> dict[str, Any]:
    """Deterministic JSON-ready canonical capture for comparison across runs/providers."""
    data: dict[str, Any] = {
        "envelope": canonical.envelope.to_normalized_dict(),
        "records": [
            record.to_normalized_dict(include_attachments=include_attachments)
            for record in canonical.records
        ],
    }
    if include_attachments and canonical.attachments:
        data["attachments"] = [att.to_dict() for att in canonical.attachments]
    return data


def compare_canonical_requests(
    expected: CanonicalRequest,
    actual: CanonicalRequest,
    *,
    include_attachments: bool = False,
) -> CanonicalDiff:
    """Compare two normalized canonical captures by record ID."""
    expected_env = expected.envelope.to_normalized_dict()
    actual_env = actual.envelope.to_normalized_dict()
    env_keys = sorted(set(expected_env.keys()) | set(actual_env.keys()))
    envelope_diffs = tuple(key for key in env_keys if expected_env.get(key) != actual_env.get(key))

    expected_by_id = {
        rec.id: rec.to_normalized_dict(include_attachments=include_attachments)
        for rec in expected.records
    }
    actual_by_id = {
        rec.id: rec.to_normalized_dict(include_attachments=include_attachments)
        for rec in actual.records
    }
    expected_ids = [rec.id for rec in expected.records]
    actual_ids = [rec.id for rec in actual.records]

    missing_in_actual = tuple(rid for rid in expected_ids if rid not in actual_by_id)
    extra_in_actual = tuple(rid for rid in actual_ids if rid not in expected_by_id)

    common_expected = [rid for rid in expected_ids if rid in actual_by_id]
    common_actual = [rid for rid in actual_ids if rid in expected_by_id]
    order_mismatch = common_expected != common_actual

    changed: list[tuple[str, tuple[str, ...]]] = []
    for rid in common_expected:
        left = expected_by_id[rid]
        right = actual_by_id[rid]
        diff_fields = tuple(
            sorted(
                key for key in (set(left.keys()) | set(right.keys()))
                if left.get(key) != right.get(key)
            )
        )
        if diff_fields:
            changed.append((rid, diff_fields))

    matched = not (
        envelope_diffs
        or missing_in_actual
        or extra_in_actual
        or changed
        or order_mismatch
    )
    return CanonicalDiff(
        matched=matched,
        missing_in_actual=missing_in_actual,
        extra_in_actual=extra_in_actual,
        changed_records=tuple(changed),
        order_mismatch=order_mismatch,
        envelope_diffs=envelope_diffs,
    )


def link_canonical_to_manifest(
    canonical: CanonicalRequest,
    manifest: Manifest,
) -> dict[str, Any]:
    """Read-only linkage summary between a canonical projection and an actual-wire Manifest."""
    canonical_tool_names = [tool.name for tool in canonical.envelope.tools]
    manifest_tool_names = [tool.name for tool in manifest.tools]
    call_ids = [rec.call_id for rec in canonical.records if rec.kind is RecordKind.CALL_INTENT and rec.call_id]
    return plain({
        "manifest_id": manifest.id,
        "body_sha256": manifest.body_sha256,
        "body_bytes": manifest.body_bytes,
        "wire_parts_count": len(manifest.parts),
        "wire_tools_count": len(manifest.tools),
        "canonical_records_count": len(canonical.records),
        "canonical_call_ids": call_ids,
        "canonical_tool_names": canonical_tool_names,
        "manifest_tool_names": manifest_tool_names,
        "tools_match": sorted(canonical_tool_names) == sorted(manifest_tool_names),
    })

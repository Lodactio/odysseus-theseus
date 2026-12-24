"""Shared types for context assembly: the request, the items and the results.

Plain data only. A manifest says what one request held and what was left out,
and its trace says how that was decided. Both hold references, sizes and
hashes, never the text itself.
"""
from __future__ import annotations

from dataclasses import dataclass, field, fields, is_dataclass
from enum import Enum
from typing import Any, Mapping, Optional

from src.execution.caller import Caller
from src.execution.job import ArtifactRef

MANIFEST_VERSION = 1


def plain(value: Any) -> Any:
    """``value`` as JSON-ready data. Fields that are None or empty are omitted."""
    if isinstance(value, Enum):
        return value.value
    if hasattr(value, "to_dict"):
        return value.to_dict()
    if is_dataclass(value):
        out = {}
        for item in fields(value):
            data = plain(getattr(value, item.name))
            if data is not None and data != "" and data != [] and data != {}:
                out[item.name] = data
        return out
    if isinstance(value, Mapping):
        return {str(key): plain(data) for key, data in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(data) for data in value]
    return value


class Purpose(str, Enum):
    """What the context is for. Later steps pick a policy by it."""

    CHAT_REPLY = "chat_reply"
    AGENT_STEP = "agent_step"
    RESEARCH_ROUND = "research_round"
    MAIL_REPLY = "mail_reply"
    CHARACTER_TURN = "character_turn"
    ARTIFACT = "artifact"
    VERIFICATION = "verification"


class Reason(str, Enum):
    """Why an item is in the context, separate from its score and its level."""

    REQUIRED = "required"
    DEPENDENCY = "dependency"
    RELEVANT = "relevant"
    BACKGROUND = "background"
    UNKNOWN = "unknown"            # today's code does not say


class Level(str, Enum):
    POINTER = "pointer"
    SUMMARY = "summary"
    EXCERPT = "excerpt"
    FULL = "full"


class LeftOutWhy(str, Enum):
    SPACE = "space"                # cut to fit a limit
    SUMMARIZED = "summarized"      # a summary stands in for it
    NOT_CARRIED = "not_carried"    # this path does not pass this kind of item on
    UNKNOWN = "unknown"


class SourceState(str, Enum):
    SEARCHED = "searched"
    DEGRADED = "degraded"          # a weaker backup answered
    UNAVAILABLE = "unavailable"    # it could not look, which is not "found nothing"
    UNKNOWN = "unknown"            # the source does not say which of these it was


class Fit(str, Enum):
    COMPLETE = "complete"
    REDUCED = "reduced"
    DOES_NOT_FIT = "does_not_fit"


class Coverage(str, Enum):
    FULL = "full"
    PARTIAL = "partial"
    NONE = "none"
    UNKNOWN = "unknown"


class Sufficiency(str, Enum):
    MET = "met"
    NOT_MET = "not_met"
    UNKNOWN = "unknown"            # always, unless the step stated prerequisites


class InputMeaning(str, Enum):
    """What the provider's own input count covers."""

    EXCLUDES_CACHED = "excludes_cached"   # Anthropic ``input_tokens``
    INCLUDES_CACHED = "includes_cached"   # OpenAI ``prompt_tokens``
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class ItemRef:
    """Points at one piece of information. Holds no text, title or owner.

    ``version`` is an opaque hash of the content that was used, compared only
    for equality. ``part`` names a passage or range inside the item.
    """

    kind: str
    id: str = ""                   # empty when the item has no ID yet
    version: str = ""
    part: str = ""

    @classmethod
    def from_artifact(cls, artifact: ArtifactRef) -> "ItemRef":
        return cls(kind="artifact", id=artifact.id, version=artifact.sha256)


@dataclass(frozen=True)
class Target:
    """Where the context is going. A new target needs a new request."""

    model: str = ""
    provider: str = ""
    harness: str = ""
    can_look_up: Optional[bool] = None


@dataclass(frozen=True)
class ContextRequest:
    """What a feature asks context assembly for."""

    purpose: Purpose
    caller: Caller
    target: Target = Target()
    task_id: Optional[str] = None
    job_id: Optional[str] = None
    objective: Optional[ItemRef] = None        # the task's lasting goal
    step: Optional[ItemRef] = None             # in live chat, the current message
    inputs: tuple[ArtifactRef, ...] = ()
    prerequisites: tuple[ItemRef, ...] = ()
    expected_output: str = ""
    token_ceiling: Optional[int] = None


@dataclass(frozen=True)
class IncludedItem:
    ref: ItemRef
    level: Level
    reason: Reason
    bytes: int                     # as sent
    tokens: int                    # estimated
    parts: tuple[int, ...] = ()    # indexes into Manifest.parts
    source: str = ""               # for example "memory" or "library"
    method: str = ""               # how it was found, when the code says
    within: Optional[int] = None   # index of the included item that carries it
    images: int = 0
    images_left_out: int = 0
    original_bytes: Optional[int] = None  # set when less than all of it was sent
    trusted: Optional[bool] = None


@dataclass(frozen=True)
class LeftOutItem:
    ref: ItemRef
    why: LeftOutWhy
    bytes: int
    tokens: int
    source: str = ""
    method: str = ""
    at: str = ""                   # the stage that removed it


@dataclass(frozen=True)
class SourceReport:
    name: str
    state: SourceState
    method: str = ""
    found: Optional[int] = None
    used: Optional[int] = None
    detail: str = ""               # an error type, never its message
    ms: Optional[float] = None
    model_calls: int = 0


@dataclass(frozen=True)
class WirePart:
    """One message, or the system text, in the body that was sent."""

    where: str
    role: str
    bytes: int
    tokens: int
    sha256: str
    images: int = 0
    image_bytes: int = 0


@dataclass(frozen=True)
class WireTool:
    name: str
    bytes: int
    tokens: int


@dataclass(frozen=True)
class StageReport:
    """One step that changed what was going to be sent."""

    name: str
    messages_before: int
    messages_after: int
    tokens_before: int
    tokens_after: int
    ms: Optional[float] = None
    model_calls: int = 0           # small calls this step made to do its work


@dataclass(frozen=True)
class Manifest:
    id: str
    run_id: str
    sequence: int                  # requests in this run, from 1
    path: str                      # "chat", "agent" or "compact_agent"
    round: int
    sent_at: float
    request: ContextRequest
    body_sha256: str
    body_bytes: int
    parts: tuple[WirePart, ...]
    tools: tuple[WireTool, ...]
    items: tuple[IncludedItem, ...]
    left_out: tuple[LeftOutItem, ...]
    fit: Fit
    coverage: Coverage
    sufficiency: Sufficiency = Sufficiency.UNKNOWN
    has_untrusted_text: Optional[bool] = None
    # True when the recorder fell behind and part of this record is missing.
    incomplete: bool = False
    version: int = MANIFEST_VERSION


@dataclass(frozen=True)
class AssemblyTrace:
    """How the manifest with the same ID came about. It can be deleted sooner."""

    id: str
    stages: tuple[StageReport, ...] = ()
    sources: tuple[SourceReport, ...] = ()
    record_ms: float = 0.0


@dataclass(frozen=True)
class ProviderUsage:
    """What the provider said it counted. A missing count is None, never 0."""

    reported: bool
    input_meaning: InputMeaning = InputMeaning.UNKNOWN
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    cache_read_tokens: Optional[int] = None
    cache_write_tokens: Optional[int] = None
    raw: Mapping[str, int | float] = field(default_factory=dict)

"""Immutable prompt contracts and harness-neutral assembled requests."""

from __future__ import annotations

from enum import Enum
from itertools import zip_longest
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


class PromptKind(str, Enum):
    OPERATIONAL = "operational"
    BEHAVIORAL = "behavioral"
    DOMAIN_RULE = "domain_rule"
    CONTEXT_WRAPPER = "context_wrapper"


class CacheTier(str, Enum):
    """Declaration order is the stable-to-volatile assembly order."""

    STATIC = "static"
    CONFIGURATION = "configuration"
    PROJECT = "project"
    SESSION = "session"
    TURN = "turn"
    EXECUTION = "execution"


PromptId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]*(\.[a-z][a-z0-9_-]*)+$")]
Version = Annotated[int, Field(strict=True, gt=0)] | Annotated[
    str, Field(pattern=r"^[0-9]+(\.[0-9]+)*$")
]
Role = Literal["system", "user_context", "template"]
Trust = Literal["trusted", "untrusted_wrapper"]
OverrideSource = Literal["builtin", "adapter", "user"]


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class OutputContract(_Record):
    kind: Literal["json_schema", "delimited", "enum", "prose"]
    schema_ref: str | None = None
    markers: tuple[str, ...] = ()


class Compatibility(_Record):
    excludes: tuple[PromptId, ...] = ()


class PromptProfile(_Record):
    """A versioned sequence. Dependencies must precede their consumers."""

    version: Version
    modules: tuple[PromptId, ...]


class PromptModule(_Record):
    id: PromptId
    version: Version
    kind: PromptKind
    role: Role
    cache_tier: CacheTier
    trust_boundary: Trust
    inputs: tuple[str, ...]
    untrusted_inputs: tuple[str, ...]
    output_contract: OutputContract
    dependencies: tuple[PromptId, ...] = ()
    compatibility: Compatibility = Compatibility()
    source_path: str
    override_source: OverrideSource = "builtin"
    body: str = Field(repr=False)


class PromptSlot(_Record):
    slot_id: str = Field(min_length=1)
    prompt_id: PromptId
    version: Version
    source_path: str
    override_source: OverrideSource
    kind: PromptKind
    role: Role
    cache_tier: CacheTier
    trust_boundary: Trust
    content: str = Field(repr=False)
    estimated_tokens: int
    provenance_origin: str | None = None

    def prefix_fields(self) -> tuple[str, ...]:
        return self.slot_id, self.cache_tier.value, self.role, self.trust_boundary, self.content


class TierPrefix(_Record):
    cache_tier: CacheTier
    sha256: str
    estimated_tokens: int


class AssembledPayload(_Record):
    slots: tuple[PromptSlot, ...]
    prefixes: tuple[TierPrefix, ...]

    def first_diverging_slot(self, other: AssembledPayload) -> str | None:
        """Return the first change in slot identity, framing or text, including deletions."""
        for before, after in zip_longest(self.slots, other.slots):
            if before is None:
                return after.slot_id
            if after is None:
                return before.slot_id
            if before.prefix_fields() != after.prefix_fields():
                return after.slot_id
        return None

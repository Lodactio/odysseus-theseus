"""Per-feature capability status for harnesses (H21).

Every optional harness feature has a :class:`CapabilityStatus`: supported, or
unsupported with a closed :class:`UnsupportedReason`. An adapter declares a
static :class:`HarnessCapabilities` record; each session exposes a negotiated
record that can only narrow the static one (a session never gains a feature
its adapter did not declare). A feature absent from a record is unsupported
(``not_implemented``): records fail closed.

Wire compatibility (E37, see docs/theseus/decisions/0001-harness-contract.md):
records serialise to plain dicts; feature names and reasons this version does
not know are preserved on a round trip, but never treated as supported by
code that does not know them.

Capabilities are presentation and dispatch facts, not authority: a supported
feature grants no operation that the approval and authority layers deny.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Any, Iterable, Mapping, Optional


class Feature(str, Enum):
    """Optional harness features. Add members only; never rename or reuse."""

    STEER = "steer"                          # add input to the running turn
    ABORT = "abort"                          # cancel the running turn
    GRACEFUL_STOP = "graceful_stop"          # ask the turn to finish cleanly
    STARTUP_CANCEL = "startup_cancel"        # cancel a session still starting
    IN_TURN_INTERACTIONS = "in_turn_interactions"  # blocks on the resolver
    MODEL_SWITCH = "model_switch"            # set_model() on a live session
    MODEL_LISTING = "model_listing"          # Harness.list_models()
    AUTH = "auth"                            # Harness.auth_state()
    PERMISSION_MODES = "permission_modes"    # set_permission_mode() mid-session
    PLAN_MODE = "plan_mode"
    IMAGE_INPUT = "image_input"
    FILE_INPUT = "file_input"
    COMPACTION = "compaction"                # manual compact()
    FORK = "fork"
    REWIND = "rewind"
    NATIVE_RESUME = "native_resume"          # resume a native session by id
    DETACH = "detach"                        # run continues without a client
    USAGE_REPORTING = "usage_reporting"      # provider-reported token usage
    REASONING_DISPLAY = "reasoning_display"


class UnsupportedReason(str, Enum):
    NOT_IMPLEMENTED = "not_implemented"      # the adapter does not wire it
    PLATFORM_LIMITED = "platform_limited"    # OS, model or upstream limit
    HARNESS_MISSING = "harness_missing"      # binary/SDK absent or too old
    DISABLED_BY_SETTING = "disabled_by_setting"  # an owner/admin setting


@dataclass(frozen=True)
class CapabilityStatus:
    supported: bool
    reason: Optional[UnsupportedReason] = None
    message: str = ""
    upstream_ref: str = ""
    # A reason string from a newer peer that this version does not know.
    raw_reason: str = ""

    def __post_init__(self) -> None:
        if self.supported and self.reason is not None:
            raise ValueError("a supported capability carries no reason")
        if not self.supported and self.reason is None and not self.raw_reason:
            raise ValueError("an unsupported capability needs a reason")

    @classmethod
    def yes(cls, message: str = "") -> "CapabilityStatus":
        return cls(True, None, message)

    @classmethod
    def no(
        cls,
        reason: UnsupportedReason,
        message: str = "",
        upstream_ref: str = "",
    ) -> "CapabilityStatus":
        return cls(False, UnsupportedReason(reason), message, upstream_ref)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"supported": self.supported}
        if not self.supported:
            out["reason"] = self.reason.value if self.reason else self.raw_reason
        if self.message:
            out["message"] = self.message
        if self.upstream_ref:
            out["upstream_ref"] = self.upstream_ref
        return out

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "CapabilityStatus":
        supported = raw.get("supported") is True
        message = str(raw.get("message") or "")
        upstream_ref = str(raw.get("upstream_ref") or "")
        if supported:
            return cls(True, None, message, upstream_ref)
        reason_text = str(raw.get("reason") or UnsupportedReason.NOT_IMPLEMENTED.value)
        try:
            return cls(False, UnsupportedReason(reason_text), message, upstream_ref)
        except ValueError:
            return cls(False, None, message, upstream_ref, raw_reason=reason_text)


_MISSING = CapabilityStatus.no(
    UnsupportedReason.NOT_IMPLEMENTED, "not declared by the harness"
)


@dataclass(frozen=True)
class HarnessCapabilities:
    """A capability record: static per adapter or negotiated per session."""

    features: Mapping[Feature, CapabilityStatus] = field(default_factory=dict)
    # Permission modes the harness can honour (names from the shared set the
    # registry will own; free strings until that enum is decided).
    permission_modes: tuple[str, ...] = ()
    # Unknown feature entries from a newer peer, preserved verbatim.
    unknown_features: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    # Unknown top-level fields from a newer peer, preserved verbatim.
    extra: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "features", MappingProxyType(dict(self.features)))
        object.__setattr__(self, "unknown_features", MappingProxyType(dict(self.unknown_features)))
        object.__setattr__(self, "extra", MappingProxyType(dict(self.extra)))

    def status(self, feature: Feature) -> CapabilityStatus:
        return self.features.get(Feature(feature), _MISSING)

    def supports(self, feature: Feature) -> bool:
        return self.status(feature).supported

    def with_overrides(
        self, overrides: Mapping[Feature, CapabilityStatus]
    ) -> "HarnessCapabilities":
        merged = dict(self.features)
        merged.update(overrides)
        return HarnessCapabilities(merged, self.permission_modes, self.unknown_features, self.extra)

    def disabled(
        self, features: Iterable[Feature], message: str = ""
    ) -> "HarnessCapabilities":
        """Mark features off because an owner or admin setting forbids them."""
        return self.with_overrides({
            Feature(f): CapabilityStatus.no(UnsupportedReason.DISABLED_BY_SETTING, message)
            for f in features
        })

    def to_dict(self) -> dict[str, Any]:
        features: dict[str, Any] = {
            name: dict(value) for name, value in self.unknown_features.items()
        }
        features.update({f.value: s.to_dict() for f, s in self.features.items()})
        out: dict[str, Any] = dict(self.extra)
        out["features"] = features
        out["permission_modes"] = list(self.permission_modes)
        return out

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "HarnessCapabilities":
        known: dict[Feature, CapabilityStatus] = {}
        unknown: dict[str, Mapping[str, Any]] = {}
        for name, value in dict(raw.get("features") or {}).items():
            if not isinstance(value, Mapping):
                continue
            try:
                feature = Feature(name)
            except ValueError:
                unknown[str(name)] = dict(value)
                continue
            known[feature] = CapabilityStatus.from_dict(value)
        modes = tuple(str(m) for m in raw.get("permission_modes") or () if str(m))
        extra = {k: v for k, v in raw.items() if k not in {"features", "permission_modes"}}
        return cls(known, modes, unknown, extra)


def negotiate(
    static: HarnessCapabilities, offered: HarnessCapabilities
) -> HarnessCapabilities:
    """Negotiated record for one session: the intersection, never a widening.

    A feature is supported only if both the adapter's static record and the
    session's offer (for example a live handshake) support it. When either
    side does not, the static side's reason wins because it is the more
    durable explanation for the UI.
    """
    result: dict[Feature, CapabilityStatus] = {}
    for feature in Feature:
        mine = static.status(feature)
        theirs = offered.status(feature)
        if mine.supported and theirs.supported:
            result[feature] = theirs if theirs.message else mine
        elif not mine.supported:
            result[feature] = mine
        else:
            result[feature] = theirs
    if static.permission_modes:
        modes = tuple(m for m in offered.permission_modes if m in static.permission_modes)
    else:
        modes = ()
    return HarnessCapabilities(result, modes, offered.unknown_features, offered.extra)


class NotSupported(Exception):
    """An optional harness operation whose capability is not supported."""

    def __init__(self, feature: Feature, status: Optional[CapabilityStatus] = None):
        self.feature = Feature(feature)
        self.status = status or _MISSING
        reason = self.status.reason.value if self.status.reason else (self.status.raw_reason or "unknown")
        detail = f": {self.status.message}" if self.status.message else ""
        super().__init__(f"{self.feature.value} is not supported ({reason}){detail}")


def require(capabilities: HarnessCapabilities, feature: Feature) -> None:
    """Raise :class:`NotSupported` unless ``feature`` is supported."""
    status = capabilities.status(feature)
    if not status.supported:
        raise NotSupported(feature, status)

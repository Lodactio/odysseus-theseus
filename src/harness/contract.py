"""The harness contract: adapter and session protocols (H2, H4, H5, H6).

Two levels:

* :class:`Harness` is one adapter per harness kind. It declares its ``kind``
  and a static capability record, starts sessions, and is disposed when the
  registry retires it. Auth state and model listing are optional.
* :class:`HarnessSession` is one live session. Its required core is small:
  ``send``, ``steer``, ``abort``, ``graceful_stop``, ``close(reason)``,
  ``events()``, ``usage_snapshot()``, ``set_interaction_resolver()``,
  ``negotiated_capabilities`` and ``native_session_id``.

``steer``, ``abort`` and ``graceful_stop`` are in the core because every
caller needs to be able to try them; a session whose negotiated record does
not support one raises :class:`NotSupported` (see
``src/harness/capabilities.py``). Optional operations (model switch,
permission mode change, compaction, fork, rewind, auth, model listing) live in
:class:`HarnessSessionBase` and :class:`HarnessBase` and raise
:class:`NotSupported` unless the adapter overrides them; an adapter that
declares a feature supported must override the matching method
(:func:`undeclared_overrides` checks this in tests).

No vendor-specific member is ever added here (H6). Vendor settings travel in
:attr:`HarnessStartOptions.vendor_options`; vendor-only operations go in a
separate, named extension protocol owned by that adapter.

The registry (``src/harness/registry.py``) owns lifecycle, close reasons and
fault isolation; adapters own only translation between their native protocol
and this contract.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Any, AsyncIterator, Mapping, Optional, Protocol, runtime_checkable

from src.harness.capabilities import Feature, HarnessCapabilities, NotSupported
from src.harness.events import HarnessEvent, TurnOrigin
from src.harness.interactions import InteractionResolver
from src.harness.usage import UsageSnapshot

# Version of this contract's wire shapes (start options, close records,
# capability records, event envelopes). Additive changes only (E37).
CONTRACT_VERSION = 1


class HarnessKind(str, Enum):
    """Closed set of harness kinds. Add members only; never rename or reuse.

    Adding a member requires registering its adapter factory in
    ``src/harness/registry.py``; the registry refuses to import otherwise.
    """

    NATIVE = "native"


class CloseReason(str, Enum):
    """Why a session was closed. Recorded with the session (H4)."""

    REQUESTED = "requested"              # the owner or caller asked
    HARNESS_SWITCH = "harness_switch"    # the task moves to another harness
    RUNTIME_REFRESH = "runtime_refresh"  # settings or binary changed; rebuild
    STALLED = "stalled"                  # the turn watchdog gave up on it
    UNEXPECTED = "unexpected"            # the harness died or misbehaved
    # Teardown reasons: the host is going away, not the session's fault.
    NAVIGATION = "navigation"            # the client left the session
    ACCOUNT_BOUNDARY = "account_boundary"  # owner signed out or changed
    APP_SHUTDOWN = "app_shutdown"        # server stopping


TEARDOWN_REASONS = frozenset({
    CloseReason.NAVIGATION, CloseReason.ACCOUNT_BOUNDARY, CloseReason.APP_SHUTDOWN,
})


class StartStage(str, Enum):
    """Stage at which a session start failed (H4)."""

    PREPARE = "prepare"          # options, auth, binary, workspace checks
    HARNESS_START = "harness_start"  # the harness process or SDK session
    STORAGE = "storage"          # recording the session (native id, kind)


class HarnessStartError(Exception):
    def __init__(self, kind: "HarnessKind", stage: StartStage, message: str = "", *, cause: Optional[BaseException] = None):
        self.kind = HarnessKind(kind)
        self.stage = StartStage(stage)
        self.cause = cause
        super().__init__(f"{self.kind.value} harness failed to start at {self.stage.value}" + (f": {message}" if message else ""))


class StartupCancelled(Exception):
    """A session start was cancelled before the session existed (H5)."""


class StartupCancel:
    """Cancels a session that is still starting; distinct from ``close``.

    The caller keeps the token and calls :meth:`cancel`; the adapter checks
    :attr:`cancelled` (or awaits :meth:`wait`) between start steps and raises
    :class:`StartupCancelled`, releasing anything it already acquired.
    """

    def __init__(self) -> None:
        self._event = asyncio.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    async def wait(self) -> None:
        await self._event.wait()

    def raise_if_cancelled(self) -> None:
        if self._event.is_set():
            raise StartupCancelled()


@dataclass(frozen=True)
class HarnessStartOptions:
    """Typed start options plus an open vendor map (H5).

    ``task_id`` is the Odysseus task or chat session id; the harness's own
    session id is separate and reported as ``native_session_id`` (H3).
    """

    task_id: str
    owner: str
    workspace: str = ""
    model: str = ""
    endpoint_id: str = ""
    permission_mode: str = ""
    origin: str = TurnOrigin.USER.value
    # Resume this native session if the harness supports NATIVE_RESUME.
    resume_native_id: str = ""
    # Settings the owner chose for this harness; opaque to the core.
    vendor_options: Mapping[str, Any] = field(default_factory=dict)
    startup_cancel: Optional[StartupCancel] = field(default=None, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "vendor_options", MappingProxyType(dict(self.vendor_options)))


@dataclass(frozen=True)
class TurnInput:
    """One user (or scheduler, hook, resume) turn sent to a session."""

    text: str
    turn_generation: int
    attempt_token: str
    origin: str = TurnOrigin.USER.value
    # Attachment references (ids or paths the harness can resolve); the
    # session raises NotSupported for kinds it cannot take.
    attachments: tuple[Mapping[str, Any], ...] = ()
    extra: Mapping[str, Any] = field(default_factory=dict)


# ── Protocols ─────────────────────────────────────────────────────────────

@runtime_checkable
class HarnessSession(Protocol):
    kind: HarnessKind

    @property
    def native_session_id(self) -> Optional[str]: ...

    @property
    def negotiated_capabilities(self) -> HarnessCapabilities: ...

    async def send(self, turn: TurnInput) -> None: ...

    async def steer(self, text: str) -> None: ...

    async def abort(self, message: str = "") -> None: ...

    async def graceful_stop(self) -> None: ...

    async def close(self, reason: CloseReason) -> None: ...

    def events(self) -> AsyncIterator[HarnessEvent]: ...

    def usage_snapshot(self) -> UsageSnapshot: ...

    def set_interaction_resolver(self, resolver: Optional[InteractionResolver]) -> None: ...


@runtime_checkable
class Harness(Protocol):
    kind: HarnessKind

    @property
    def static_capabilities(self) -> HarnessCapabilities: ...

    async def start_session(self, options: HarnessStartOptions) -> HarnessSession: ...

    async def dispose(self) -> None: ...


# ── Bases with optional operations ────────────────────────────────────────

class HarnessSessionBase:
    """Optional session operations; each raises NotSupported unless overridden.

    Subclasses provide the required core. ``steer``, ``abort`` and
    ``graceful_stop`` default to NotSupported too, so a session that cannot
    steer simply does not override ``steer``.
    """

    kind: HarnessKind

    @property
    def negotiated_capabilities(self) -> HarnessCapabilities:  # pragma: no cover - overridden
        raise NotImplementedError

    def _unsupported(self, feature: Feature) -> NotSupported:
        return NotSupported(feature, self.negotiated_capabilities.status(feature))

    async def steer(self, text: str) -> None:
        raise self._unsupported(Feature.STEER)

    async def abort(self, message: str = "") -> None:
        raise self._unsupported(Feature.ABORT)

    async def graceful_stop(self) -> None:
        raise self._unsupported(Feature.GRACEFUL_STOP)

    async def set_model(self, model: str) -> None:
        raise self._unsupported(Feature.MODEL_SWITCH)

    async def set_permission_mode(self, mode: str) -> None:
        raise self._unsupported(Feature.PERMISSION_MODES)

    async def compact(self, instructions: str = "") -> None:
        raise self._unsupported(Feature.COMPACTION)

    async def fork(self) -> str:
        raise self._unsupported(Feature.FORK)

    async def rewind(self, turn_generation: int) -> None:
        raise self._unsupported(Feature.REWIND)


class HarnessBase:
    """Optional adapter operations; each raises NotSupported unless overridden."""

    kind: HarnessKind

    @property
    def static_capabilities(self) -> HarnessCapabilities:  # pragma: no cover - overridden
        raise NotImplementedError

    async def auth_state(self) -> Mapping[str, Any]:
        raise NotSupported(Feature.AUTH, self.static_capabilities.status(Feature.AUTH))

    async def list_models(self) -> list[Mapping[str, Any]]:
        raise NotSupported(Feature.MODEL_LISTING, self.static_capabilities.status(Feature.MODEL_LISTING))

    async def dispose(self) -> None:
        return None


# Which method implements which optional feature.
SESSION_FEATURE_METHODS: Mapping[Feature, str] = MappingProxyType({
    Feature.STEER: "steer",
    Feature.ABORT: "abort",
    Feature.GRACEFUL_STOP: "graceful_stop",
    Feature.MODEL_SWITCH: "set_model",
    Feature.PERMISSION_MODES: "set_permission_mode",
    Feature.COMPACTION: "compact",
    Feature.FORK: "fork",
    Feature.REWIND: "rewind",
})
HARNESS_FEATURE_METHODS: Mapping[Feature, str] = MappingProxyType({
    Feature.AUTH: "auth_state",
    Feature.MODEL_LISTING: "list_models",
})


def undeclared_overrides(
    cls: type, base: type, capabilities: HarnessCapabilities,
    feature_methods: Mapping[Feature, str],
) -> list[Feature]:
    """Features declared supported whose method ``cls`` does not override.

    An empty list means the class backs every capability it claims.
    """
    missing: list[Feature] = []
    for feature, name in feature_methods.items():
        if capabilities.supports(feature) and getattr(cls, name, None) is getattr(base, name, None):
            missing.append(feature)
    return missing


def is_teardown(reason: CloseReason) -> bool:
    return CloseReason(reason) in TEARDOWN_REASONS


def parse_close_reason(value: Any) -> CloseReason:
    """Parse a stored close reason; unknown values read as ``unexpected``."""
    try:
        return CloseReason(str(value))
    except ValueError:
        return CloseReason.UNEXPECTED


__all__ = [
    "CONTRACT_VERSION", "CloseReason", "Harness", "HarnessBase", "HarnessKind",
    "HarnessSession", "HarnessSessionBase", "HarnessStartError", "HarnessStartOptions",
    "StartStage", "StartupCancel", "StartupCancelled", "TEARDOWN_REASONS", "TurnInput",
    "is_teardown", "parse_close_reason", "undeclared_overrides",
    "SESSION_FEATURE_METHODS", "HARNESS_FEATURE_METHODS",
]

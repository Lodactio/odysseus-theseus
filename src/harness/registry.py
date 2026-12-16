"""Closed harness-kind registry with exhaustive dispatch (H1, H4, E32).

* :func:`parse_kind` admits only known kinds and raises
  :class:`UnknownHarnessKind` otherwise. There is no fallback to the native
  harness: a task stored with a kind this server does not know fails closed
  instead of silently running somewhere else.
* :func:`dispatch` picks a handler from a table that must cover every kind;
  an incomplete table is a programming error raised at the call, not a
  runtime surprise for the one kind that was forgotten.
* :class:`HarnessRegistry` creates adapters lazily, starts sessions in named
  stages (``prepare``, ``harness_start``, ``storage``), records close
  reasons and calls lifecycle hooks.

Recovery radius (E32): a failure stays inside the harness that failed. A
hook that raises is logged and skipped; an adapter that fails to build,
start, close or dispose affects only its own kind; :meth:`retire_kind`
closes only that kind's sessions. Nothing here restarts shared services.

Runtime selection is not authority: the registry grants no operation.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Iterable, Mapping, Optional, Protocol, TypeVar

from src.harness.capabilities import Feature, HarnessCapabilities
from src.harness.contract import (
    CloseReason, Harness, HarnessKind, HarnessSession, HarnessStartError,
    HarnessStartOptions, StartStage, StartupCancelled,
)

logger = logging.getLogger(__name__)

T = TypeVar("T")


class UnknownHarnessKind(ValueError):
    def __init__(self, value: Any):
        self.value = value
        super().__init__(f"unknown harness kind: {value!r}")


def parse_kind(value: Any) -> HarnessKind:
    """The kind named by ``value``; raises for anything not in the closed set."""
    if isinstance(value, HarnessKind):
        return value
    if not isinstance(value, str):
        raise UnknownHarnessKind(value)
    try:
        return HarnessKind(value)
    except ValueError:
        raise UnknownHarnessKind(value) from None


def dispatch(kind: Any, handlers: Mapping[HarnessKind, T]) -> T:
    """Exhaustive dispatch: ``handlers`` must name every kind."""
    missing = [k.value for k in HarnessKind if k not in handlers]
    if missing:
        raise TypeError(f"dispatch table misses harness kinds: {', '.join(missing)}")
    return handlers[parse_kind(kind)]


# ── Adapter factories ─────────────────────────────────────────────────────

def _native_factory() -> Harness:
    from src.harness.adapters.native import NativeHarness

    return NativeHarness()


AdapterFactory = Callable[[], Harness]

# One entry per kind; checked at import so a new kind cannot ship unwired.
ADAPTER_FACTORIES: Mapping[HarnessKind, AdapterFactory] = {
    HarnessKind.NATIVE: _native_factory,
}
dispatch(HarnessKind.NATIVE, ADAPTER_FACTORIES)


# ── Lifecycle hooks ───────────────────────────────────────────────────────

class LifecycleHooks(Protocol):
    """Observers of session lifecycle. All methods optional; errors are contained."""

    def on_session_started(self, kind: HarnessKind, session: HarnessSession, options: HarnessStartOptions) -> Any: ...

    def on_start_failed(self, kind: HarnessKind, error: HarnessStartError) -> Any: ...

    def on_session_closed(self, kind: HarnessKind, session: HarnessSession, reason: CloseReason) -> Any: ...


# Persists the new session's identity (task id, kind, native session id).
# Its failure is a ``storage`` stage start failure.
SessionRecorder = Callable[[HarnessKind, HarnessSession, HarnessStartOptions], Awaitable[None]]


@dataclass
class _Live:
    kind: HarnessKind
    session: HarnessSession
    options: HarnessStartOptions


def widened_features(static: HarnessCapabilities, negotiated: HarnessCapabilities) -> list[Feature]:
    """Features a session claims that its adapter did not declare."""
    return [f for f in Feature if negotiated.supports(f) and not static.supports(f)]


class HarnessRegistry:
    def __init__(
        self,
        factories: Optional[Mapping[HarnessKind, AdapterFactory]] = None,
        *,
        hooks: Iterable[Any] = (),
        recorder: Optional[SessionRecorder] = None,
    ) -> None:
        table = dict(ADAPTER_FACTORIES if factories is None else factories)
        dispatch(HarnessKind.NATIVE, table)  # exhaustive or raise
        self._factories = table
        self._adapters: dict[HarnessKind, Harness] = {}
        self._hooks = list(hooks)
        self._recorder = recorder
        self._live: dict[int, _Live] = {}
        self.close_reasons: dict[int, CloseReason] = {}

    # hooks never break the caller or other harnesses
    async def _call_hooks(self, name: str, *args: Any) -> None:
        for hook in self._hooks:
            method = getattr(hook, name, None)
            if method is None:
                continue
            try:
                result = method(*args)
                if hasattr(result, "__await__"):
                    await result
            except Exception:  # noqa: BLE001 - E32: contain hook faults
                logger.exception("harness lifecycle hook %s failed", name)

    def adapter(self, kind: Any) -> Harness:
        kind = parse_kind(kind)
        existing = self._adapters.get(kind)
        if existing is not None:
            return existing
        try:
            adapter = dispatch(kind, self._factories)()
        except Exception as exc:  # noqa: BLE001
            raise HarnessStartError(kind, StartStage.PREPARE, f"adapter unavailable: {exc}", cause=exc) from exc
        if parse_kind(getattr(adapter, "kind", None)) is not kind:
            raise HarnessStartError(kind, StartStage.PREPARE, "adapter reports a different kind")
        self._adapters[kind] = adapter
        return adapter

    def static_capabilities(self, kind: Any) -> HarnessCapabilities:
        return self.adapter(kind).static_capabilities

    async def start_session(self, kind: Any, options: HarnessStartOptions) -> HarnessSession:
        kind = parse_kind(kind)
        try:
            session = await self._start(kind, options)
        except HarnessStartError as error:
            await self._call_hooks("on_start_failed", kind, error)
            raise
        self._live[id(session)] = _Live(kind, session, options)
        await self._call_hooks("on_session_started", kind, session, options)
        return session

    async def _start(self, kind: HarnessKind, options: HarnessStartOptions) -> HarnessSession:
        cancel = options.startup_cancel
        # prepare
        adapter = self.adapter(kind)
        static = adapter.static_capabilities
        if options.permission_mode and options.permission_mode not in static.permission_modes:
            raise HarnessStartError(kind, StartStage.PREPARE, f"permission mode {options.permission_mode!r} is not supported")
        if options.resume_native_id and not static.supports(Feature.NATIVE_RESUME):
            raise HarnessStartError(kind, StartStage.PREPARE, "native resume is not supported")
        if cancel is not None:
            cancel.raise_if_cancelled()
        # harness_start
        try:
            session = await adapter.start_session(options)
        except (HarnessStartError, StartupCancelled):
            raise
        except Exception as exc:  # noqa: BLE001
            raise HarnessStartError(kind, StartStage.HARNESS_START, str(exc), cause=exc) from exc
        widened = widened_features(static, session.negotiated_capabilities)
        if widened or (cancel is not None and cancel.cancelled):
            await self._close_quietly(kind, session, CloseReason.UNEXPECTED if widened else CloseReason.REQUESTED)
            if widened:
                names = ", ".join(f.value for f in widened)
                raise HarnessStartError(kind, StartStage.HARNESS_START, f"session claims undeclared features: {names}")
            raise StartupCancelled()
        # storage
        if self._recorder is not None:
            try:
                await self._recorder(kind, session, options)
            except Exception as exc:  # noqa: BLE001
                await self._close_quietly(kind, session, CloseReason.UNEXPECTED)
                raise HarnessStartError(kind, StartStage.STORAGE, str(exc), cause=exc) from exc
        return session

    async def _close_quietly(self, kind: HarnessKind, session: HarnessSession, reason: CloseReason) -> None:
        try:
            await session.close(reason)
        except Exception:  # noqa: BLE001 - E32
            logger.exception("closing %s harness session failed", kind.value)

    async def close_session(self, session: HarnessSession, reason: CloseReason) -> None:
        """Close one session with a recorded reason; its errors stay contained."""
        reason = CloseReason(reason)
        live = self._live.pop(id(session), None)
        kind = live.kind if live else parse_kind(getattr(session, "kind", None))
        await self._close_quietly(kind, session, reason)
        self.close_reasons[id(session)] = reason
        await self._call_hooks("on_session_closed", kind, session, reason)

    def sessions(self, kind: Any = None) -> list[HarnessSession]:
        wanted = parse_kind(kind) if kind is not None else None
        return [l.session for l in self._live.values() if wanted is None or l.kind is wanted]

    async def retire_kind(self, kind: Any, reason: CloseReason = CloseReason.UNEXPECTED) -> None:
        """Close one kind's sessions and dispose its adapter. Other kinds are untouched."""
        kind = parse_kind(kind)
        for session in self.sessions(kind):
            await self.close_session(session, reason)
        adapter = self._adapters.pop(kind, None)
        if adapter is not None:
            try:
                await adapter.dispose()
            except Exception:  # noqa: BLE001 - E32
                logger.exception("disposing %s harness failed", kind.value)

    async def shutdown(self) -> None:
        for kind in list(HarnessKind):
            await self.retire_kind(kind, CloseReason.APP_SHUTDOWN)

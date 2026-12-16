"""Harness contract: registry dispatch, lifecycle, capabilities, NotSupported."""
from typing import Optional

import pytest

from src.harness.adapters.native import NATIVE_CAPABILITIES, NativeHarness
from src.harness.capabilities import (
    CapabilityStatus,
    Feature,
    HarnessCapabilities,
    NotSupported,
    UnsupportedReason,
    negotiate,
    require,
)
from src.harness.contract import (
    HARNESS_FEATURE_METHODS,
    SESSION_FEATURE_METHODS,
    CloseReason,
    Harness,
    HarnessBase,
    HarnessKind,
    HarnessSession,
    HarnessSessionBase,
    HarnessStartError,
    HarnessStartOptions,
    StartStage,
    StartupCancel,
    StartupCancelled,
    is_teardown,
    parse_close_reason,
    undeclared_overrides,
)
from src.harness.interactions import InteractionResolver
from src.harness.registry import (
    HarnessRegistry,
    UnknownHarnessKind,
    dispatch,
    parse_kind,
)
from src.harness.usage import UsageSnapshot

YES = CapabilityStatus.yes
NO = CapabilityStatus.no


# ── fakes ─────────────────────────────────────────────────────────────────

class FakeSession(HarnessSessionBase):
    kind = HarnessKind.NATIVE

    def __init__(self, caps: HarnessCapabilities, fail_close: bool = False):
        self._caps = caps
        self.closed: list[CloseReason] = []
        self.fail_close = fail_close
        self.resolver: Optional[InteractionResolver] = None

    @property
    def native_session_id(self):
        return "native-1"

    @property
    def negotiated_capabilities(self):
        return self._caps

    async def send(self, turn):
        return None

    async def abort(self, message=""):
        return None

    async def close(self, reason):
        self.closed.append(reason)
        if self.fail_close:
            raise RuntimeError("close blew up")

    async def events(self):
        if False:
            yield None

    def usage_snapshot(self):
        return UsageSnapshot()

    def set_interaction_resolver(self, resolver):
        self.resolver = resolver


STATIC = HarnessCapabilities({Feature.ABORT: YES(), Feature.STEER: NO(UnsupportedReason.NOT_IMPLEMENTED)}, permission_modes=("ask",))


class FakeHarness(HarnessBase):
    kind = HarnessKind.NATIVE

    def __init__(self, session_caps=STATIC, start_error: Optional[Exception] = None, fail_dispose=False):
        self.session_caps = session_caps
        self.start_error = start_error
        self.fail_dispose = fail_dispose
        self.sessions: list[FakeSession] = []
        self.disposed = False

    @property
    def static_capabilities(self):
        return STATIC

    async def start_session(self, options):
        if self.start_error is not None:
            raise self.start_error
        session = FakeSession(self.session_caps)
        self.sessions.append(session)
        return session

    async def dispose(self):
        self.disposed = True
        if self.fail_dispose:
            raise RuntimeError("dispose blew up")


def _opts(**kw):
    return HarnessStartOptions(task_id="task-1", owner="alice", **kw)


class RecordingHooks:
    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    def on_session_started(self, kind, session, options):
        self.calls.append(("started", kind))
        if self.fail:
            raise RuntimeError("hook failed")

    async def on_start_failed(self, kind, error):
        self.calls.append(("failed", error.stage))

    def on_session_closed(self, kind, session, reason):
        self.calls.append(("closed", reason))


# ── kinds and dispatch ────────────────────────────────────────────────────

def test_parse_kind_accepts_known_and_rejects_unknown():
    assert parse_kind("native") is HarnessKind.NATIVE
    for bad in ("Native", "", "opencode", None, 1):
        with pytest.raises(UnknownHarnessKind):
            parse_kind(bad)


def test_dispatch_is_exhaustive_and_has_no_fallback():
    table = {k: k.value for k in HarnessKind}
    assert dispatch("native", table) == "native"
    with pytest.raises(UnknownHarnessKind):
        dispatch("acp", table)
    with pytest.raises(TypeError):
        dispatch("native", {})


def test_registry_refuses_incomplete_factory_table():
    with pytest.raises(TypeError):
        HarnessRegistry({})


async def test_registry_unknown_kind_raises_without_starting_native():
    harness = FakeHarness()
    registry = HarnessRegistry({HarnessKind.NATIVE: lambda: harness})
    with pytest.raises(UnknownHarnessKind):
        await registry.start_session("claude_code", _opts())
    assert harness.sessions == []


def test_default_registry_builds_native_adapter():
    adapter = HarnessRegistry().adapter("native")
    assert isinstance(adapter, NativeHarness)
    assert isinstance(adapter, Harness)
    assert adapter.static_capabilities is NATIVE_CAPABILITIES


async def test_native_start_is_deferred_with_prepare_stage():
    with pytest.raises(HarnessStartError) as info:
        await HarnessRegistry().start_session("native", _opts())
    assert info.value.stage is StartStage.PREPARE


def test_native_capabilities_declare_reasons_and_modes():
    caps = NATIVE_CAPABILITIES
    assert caps.supports(Feature.ABORT) and caps.supports(Feature.GRACEFUL_STOP)
    assert caps.status(Feature.IN_TURN_INTERACTIONS).reason is UnsupportedReason.NOT_IMPLEMENTED
    assert caps.permission_modes == ("ask", "plan")
    assert set(caps.features) == set(Feature)
    assert undeclared_overrides(NativeHarness, HarnessBase, caps, HARNESS_FEATURE_METHODS) == []


# ── lifecycle ─────────────────────────────────────────────────────────────

async def test_start_and_close_record_reason_and_call_hooks():
    hooks = RecordingHooks()
    registry = HarnessRegistry({HarnessKind.NATIVE: FakeHarness}, hooks=[hooks])
    session = await registry.start_session("native", _opts(permission_mode="ask"))
    assert isinstance(session, HarnessSession)
    assert registry.sessions("native") == [session]
    await registry.close_session(session, CloseReason.HARNESS_SWITCH)
    assert session.closed == [CloseReason.HARNESS_SWITCH]
    assert registry.sessions() == []
    assert hooks.calls == [("started", HarnessKind.NATIVE), ("closed", CloseReason.HARNESS_SWITCH)]


async def test_start_failures_are_staged():
    hooks = RecordingHooks()
    registry = HarnessRegistry({HarnessKind.NATIVE: lambda: FakeHarness(start_error=OSError("no binary"))}, hooks=[hooks])
    with pytest.raises(HarnessStartError) as info:
        await registry.start_session("native", _opts())
    assert info.value.stage is StartStage.HARNESS_START
    assert hooks.calls == [("failed", StartStage.HARNESS_START)]

    with pytest.raises(HarnessStartError) as info:
        await HarnessRegistry({HarnessKind.NATIVE: FakeHarness}).start_session("native", _opts(permission_mode="bypass"))
    assert info.value.stage is StartStage.PREPARE

    with pytest.raises(HarnessStartError) as info:
        await HarnessRegistry({HarnessKind.NATIVE: FakeHarness}).start_session("native", _opts(resume_native_id="n-1"))
    assert info.value.stage is StartStage.PREPARE


async def test_storage_failure_closes_the_new_session():
    harness = FakeHarness()

    async def recorder(kind, session, options):
        raise RuntimeError("db down")

    registry = HarnessRegistry({HarnessKind.NATIVE: lambda: harness}, recorder=recorder)
    with pytest.raises(HarnessStartError) as info:
        await registry.start_session("native", _opts())
    assert info.value.stage is StartStage.STORAGE
    assert harness.sessions[0].closed == [CloseReason.UNEXPECTED]
    assert registry.sessions() == []


async def test_session_claiming_undeclared_feature_is_refused():
    widened = HarnessCapabilities({Feature.ABORT: YES(), Feature.FORK: YES()})
    harness = FakeHarness(session_caps=widened)
    registry = HarnessRegistry({HarnessKind.NATIVE: lambda: harness})
    with pytest.raises(HarnessStartError, match="fork"):
        await registry.start_session("native", _opts())
    assert harness.sessions[0].closed == [CloseReason.UNEXPECTED]


async def test_startup_cancel_before_start():
    cancel = StartupCancel()
    cancel.cancel()
    harness = FakeHarness()
    registry = HarnessRegistry({HarnessKind.NATIVE: lambda: harness})
    with pytest.raises(StartupCancelled):
        await registry.start_session("native", _opts(startup_cancel=cancel))
    assert harness.sessions == []


async def test_faults_stay_inside_the_failing_harness():
    """E32: hook, close and dispose failures are contained."""
    hooks = RecordingHooks(fail=True)
    harness = FakeHarness(fail_dispose=True)
    registry = HarnessRegistry({HarnessKind.NATIVE: lambda: harness}, hooks=[hooks])
    first = await registry.start_session("native", _opts())
    second = await registry.start_session("native", _opts())
    first.fail_close = True
    await registry.retire_kind("native", CloseReason.RUNTIME_REFRESH)
    assert first.closed == [CloseReason.RUNTIME_REFRESH]
    assert second.closed == [CloseReason.RUNTIME_REFRESH]
    assert harness.disposed
    assert registry.sessions() == []
    # A fresh adapter is built on next use.
    await registry.start_session("native", _opts())


def test_close_reasons():
    assert is_teardown(CloseReason.APP_SHUTDOWN)
    assert not is_teardown(CloseReason.REQUESTED)
    assert parse_close_reason("harness_switch") is CloseReason.HARNESS_SWITCH
    assert parse_close_reason("from_the_future") is CloseReason.UNEXPECTED


def test_start_options_vendor_options_are_read_only():
    options = _opts(vendor_options={"reasoning": "high"})
    with pytest.raises(TypeError):
        options.vendor_options["reasoning"] = "low"


# ── NotSupported ──────────────────────────────────────────────────────────

async def test_optional_operations_raise_not_supported_with_reason():
    session = FakeSession(STATIC)
    with pytest.raises(NotSupported) as info:
        await session.steer("go left")
    assert info.value.feature is Feature.STEER
    assert info.value.status.reason is UnsupportedReason.NOT_IMPLEMENTED
    for call in (session.graceful_stop(), session.set_model("m"), session.compact(), session.fork(), session.rewind(1), session.set_permission_mode("ask")):
        with pytest.raises(NotSupported):
            await call
    with pytest.raises(NotSupported) as info:
        await FakeHarness().auth_state()
    assert info.value.feature is Feature.AUTH


def test_undeclared_overrides_flags_claims_without_methods():
    claims = HarnessCapabilities({Feature.ABORT: YES(), Feature.FORK: YES()})
    assert undeclared_overrides(FakeSession, HarnessSessionBase, claims, SESSION_FEATURE_METHODS) == [Feature.FORK]


def test_require():
    require(STATIC, Feature.ABORT)
    with pytest.raises(NotSupported):
        require(STATIC, Feature.STEER)
    with pytest.raises(NotSupported):
        require(STATIC, Feature.FORK)  # absent means unsupported


# ── capabilities ──────────────────────────────────────────────────────────

def test_capability_status_validation():
    with pytest.raises(ValueError):
        CapabilityStatus(True, UnsupportedReason.PLATFORM_LIMITED)
    with pytest.raises(ValueError):
        CapabilityStatus(False)


def test_negotiation_only_narrows():
    static = HarnessCapabilities(
        {Feature.ABORT: YES(), Feature.STEER: YES(), Feature.FORK: NO(UnsupportedReason.PLATFORM_LIMITED, "no fork on this OS")},
        permission_modes=("ask", "plan"),
    )
    offered = HarnessCapabilities(
        {Feature.ABORT: YES(), Feature.STEER: NO(UnsupportedReason.HARNESS_MISSING, "binary too old"), Feature.FORK: YES(), Feature.REWIND: YES()},
        permission_modes=("plan", "bypass"),
    )
    result = negotiate(static, offered)
    assert result.supports(Feature.ABORT)
    assert result.status(Feature.STEER).reason is UnsupportedReason.HARNESS_MISSING
    assert result.status(Feature.FORK).message == "no fork on this OS"
    assert not result.supports(Feature.REWIND)
    assert result.permission_modes == ("plan",)


def test_disabled_by_setting():
    caps = STATIC.disabled([Feature.ABORT], "owner turned it off")
    assert caps.status(Feature.ABORT).reason is UnsupportedReason.DISABLED_BY_SETTING


def test_capabilities_unknown_fields_round_trip_and_fail_closed():
    raw = {
        "features": {
            "abort": {"supported": True},
            "teleport": {"supported": True, "since": 9},
            "steer": {"supported": False, "reason": "quota_exhausted", "message": "later"},
        },
        "permission_modes": ["ask"],
        "contract_version": 7,
    }
    caps = HarnessCapabilities.from_dict(raw)
    assert caps.supports(Feature.ABORT)
    assert not caps.supports(Feature.STEER)
    assert caps.status(Feature.STEER).raw_reason == "quota_exhausted"
    assert caps.to_dict() == raw

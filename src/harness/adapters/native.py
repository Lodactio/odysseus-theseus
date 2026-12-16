"""The native Odysseus agent loop as a harness kind (declaration only).

This adapter declares what the native loop (``src/agent_loop.py``, driven by
``routes/chat_routes.py`` and detached through ``src/agent_runs.py``) can do
today, as a static capability record, and maps its SSE output onto the
envelope (``src/harness/events.py``). It does not rewire the chat path: native
turns still run through the chat route, so :meth:`NativeHarness.start_session`
fails at the ``prepare`` stage with a clear message. Routing chat turns through
``HarnessRegistry`` is deferred (see docs/theseus/decisions/0001-harness-contract.md).

The compact (clean v3) preview runtime is a runtime of the native harness,
chosen per turn by ``src/agent_runtime/runtime_selection.py``; it is not a
separate harness kind.
"""
from __future__ import annotations

from src.harness.capabilities import (
    CapabilityStatus, Feature, HarnessCapabilities, UnsupportedReason,
)
from src.harness.contract import (
    HarnessBase, HarnessKind, HarnessSession, HarnessStartError, HarnessStartOptions, StartStage,
)

_yes = CapabilityStatus.yes
_no = CapabilityStatus.no
_NI = UnsupportedReason.NOT_IMPLEMENTED

# Native permission modes: ``ask`` is the default exact-approval flow; ``plan``
# is plan mode. ``tool_approval_mode=off`` is an admin bypass and is not
# offered as a per-session mode (H12).
NATIVE_PERMISSION_MODES = ("ask", "plan")

NATIVE_CAPABILITIES = HarnessCapabilities(
    {
        Feature.ABORT: _yes("agent_runs.stop cancels the running task"),
        Feature.GRACEFUL_STOP: _yes("agent_runs.request_finish asks the loop to finish"),
        Feature.STEER: _no(_NI, "no input queue into a running turn yet"),
        Feature.STARTUP_CANCEL: _no(_NI, "turn preparation is not cancellable separately"),
        Feature.IN_TURN_INTERACTIONS: _no(
            _NI, "native approvals and questions end the turn and resume it"
        ),
        Feature.MODEL_SWITCH: _yes("the model is chosen per turn"),
        Feature.MODEL_LISTING: _no(
            _NI, "models are listed by the endpoint routes, not through the contract yet"
        ),
        Feature.AUTH: _no(_NI, "endpoint credentials are managed in Settings"),
        Feature.PERMISSION_MODES: _yes("ask and plan"),
        Feature.PLAN_MODE: _yes(),
        Feature.IMAGE_INPUT: _yes("for vision-capable models"),
        Feature.FILE_INPUT: _yes(),
        Feature.COMPACTION: _yes("POST /session/{id}/compact"),
        Feature.FORK: _yes("POST /api/session/{id}/fork"),
        Feature.REWIND: _yes("POST /api/session/{id}/truncate"),
        Feature.NATIVE_RESUME: _no(_NI, "runs are in memory and do not survive a restart"),
        Feature.DETACH: _yes("agent_runs keeps the run going without a client"),
        Feature.USAGE_REPORTING: _yes("metrics event; some counts are estimates"),
        Feature.REASONING_DISPLAY: _yes("thinking deltas"),
    },
    permission_modes=NATIVE_PERMISSION_MODES,
)


class NativeHarness(HarnessBase):
    kind = HarnessKind.NATIVE

    @property
    def static_capabilities(self) -> HarnessCapabilities:
        return NATIVE_CAPABILITIES

    async def start_session(self, options: HarnessStartOptions) -> HarnessSession:
        raise HarnessStartError(
            self.kind,
            StartStage.PREPARE,
            "native turns run through the chat route; routing them through the registry is deferred",
        )

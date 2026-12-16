"""Harness interaction resolver and its bridge to ToolApprovalStore."""
import asyncio
import tempfile

import pytest
from tests.runtime_evidence_helpers import server_authorized_executor

from src.harness.interactions import (
    DecisionOutcome,
    DecisionSource,
    InteractionDecision,
    InteractionRequest,
    PermissionRequest,
    PlanReviewRequest,
    QuestionRequest,
    ToolApprovalBridge,
    checked_decision,
    deny_all_resolver,
    dismissed,
)
from src.tool_approvals import ToolApprovalStore


@pytest.fixture(autouse=True)
def standalone_dispatch_authority(monkeypatch):
    from src import tool_execution
    monkeypatch.setattr(tool_execution, "execute_tool_block",
                        server_authorized_executor(tool_execution.execute_tool_block))


def _permission(content="printf exact", request_id="r1"):
    return InteractionRequest(request_id, PermissionRequest("bash", content, title="Run a command"))


def _authority(owner="alice", session_id="session-1"):
    from src.agent_runtime.authority import OperationGrant, RequestAuthority
    from src.agent_runtime.resources import FilesystemRoot, NativeBackendResource, ProcessLaunchScope
    from src.containment import DEFAULT_REQUIRED
    scope = ProcessLaunchScope(
        NativeBackendResource("bash"),
        FilesystemRoot.seal(tempfile.mkdtemp(prefix="harness-approval-fixture-")),
        DEFAULT_REQUIRED,
    )
    return RequestAuthority("harness-test-request", owner, session_id, "", (OperationGrant("bash"),), launch_scopes=(scope,))


def _seal(bridge, request):
    return bridge.seal(
        request, owner="alice", session_id="session-1", origin_run_id="run-1",
        external_untrusted_context_seen=True, request_authority=_authority(),
    )


def test_bridge_allows_only_the_exact_sealed_action_once():
    store = ToolApprovalStore()
    bridge = ToolApprovalBridge(store)
    request = _permission()
    pending = _seal(bridge, request)
    assert pending.public_payload()["approval_id"] == pending.approval_id

    decision = bridge.decide(request, pending.approval_id, "approve", owner="alice", session_id="session-1")
    assert decision.outcome is DecisionOutcome.ALLOW
    assert decision.grants_permission()
    # Consumed: the same approval cannot be used again.
    again = bridge.decide(request, pending.approval_id, "approve", owner="alice", session_id="session-1")
    assert again.outcome is DecisionOutcome.DENY


def test_bridge_denies_a_different_action_or_owner():
    store = ToolApprovalStore()
    bridge = ToolApprovalBridge(store)
    pending = _seal(bridge, _permission("printf exact"))
    other_action = _permission("rm -rf /tmp/x")
    assert bridge.decide(other_action, pending.approval_id, "approve", owner="alice", session_id="session-1").outcome is DecisionOutcome.DENY

    pending = _seal(bridge, _permission())
    assert bridge.decide(_permission(), pending.approval_id, "approve", owner="mallory", session_id="session-1").outcome is DecisionOutcome.DENY


def test_bridge_deny_consumes_the_card():
    store = ToolApprovalStore()
    bridge = ToolApprovalBridge(store)
    request = _permission()
    pending = _seal(bridge, request)
    assert bridge.decide(request, pending.approval_id, "deny", owner="alice", session_id="session-1").outcome is DecisionOutcome.DENY
    assert store.peek(pending.approval_id) is None


def test_bridge_seals_permissions_only():
    bridge = ToolApprovalBridge(ToolApprovalStore())
    with pytest.raises(ValueError):
        bridge.seal(InteractionRequest("q", QuestionRequest("which?")), owner="a", session_id="s",
                    origin_run_id="r", external_untrusted_context_seen=False, request_authority=None)


def test_history_approval_is_never_new_permission():
    request = _permission()
    from_history = InteractionDecision("r1", DecisionOutcome.ALLOW, DecisionSource.HISTORY)
    assert not from_history.grants_permission()
    checked = checked_decision(request, from_history)
    assert checked.outcome is DecisionOutcome.DENY


def test_checked_decision_rejects_mismatched_or_malformed_answers():
    request = _permission()
    assert checked_decision(request, "yes").outcome is DecisionOutcome.DENY
    assert checked_decision(request, InteractionDecision("other", DecisionOutcome.ALLOW)).outcome is DecisionOutcome.DENY
    assert checked_decision(request, InteractionDecision("r1", DecisionOutcome.ANSWER, answer="x")).outcome is DecisionOutcome.DENY
    question = InteractionRequest("q1", QuestionRequest("pick", options=("a", "b")))
    assert checked_decision(question, InteractionDecision("q1", DecisionOutcome.ALLOW)).outcome is DecisionOutcome.DISMISSED
    ok = InteractionDecision("q1", DecisionOutcome.ANSWER, answer="a")
    assert checked_decision(question, ok) is ok
    plan = InteractionRequest("p1", PlanReviewRequest("1. do it"))
    assert checked_decision(plan, InteractionDecision("p1", DecisionOutcome.ACCEPT)).outcome is DecisionOutcome.ACCEPT


async def test_default_resolver_fails_closed():
    cancel = asyncio.Event()
    assert (await deny_all_resolver(_permission(), cancel)).outcome is DecisionOutcome.DENY
    question = InteractionRequest("q1", QuestionRequest("pick"))
    assert (await deny_all_resolver(question, cancel)).outcome is DecisionOutcome.DISMISSED
    assert dismissed(question).source is DecisionSource.POLICY

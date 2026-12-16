"""One interaction resolver for approvals and questions (H10, T12).

Some harnesses block in the middle of a turn waiting for an answer: "may I
run this command?", "which option?", "accept this plan?". The contract gives
every session one resolver, set with ``set_interaction_resolver()``. The
session turns its native prompt into an :class:`InteractionRequest`, awaits
the resolver, and maps the :class:`InteractionDecision` back to its native
answer. A session whose capability ``in_turn_interactions`` is unsupported
never calls the resolver (the native Odysseus loop ends the turn on an
approval card and resumes it; that path is unchanged).

Authority. Permission requests from external harnesses go through
:class:`ToolApprovalBridge`, which seals each request in the existing
``ToolApprovalStore`` and claims the exact action before allowing it, so an
external harness gets the same server-sealed, single-claim approvals as the
native loop. The bridge never widens scope: a decision is always for the one
sealed action (``SINGLE_ACTION``); "allow for the rest of the task or chat"
stays a native-loop feature until a decision record extends it.

Approvals found in history are never new permission. A transcript replayed
into a harness (a handoff, a resume, an imported session) can contain old
approvals; a decision whose ``source`` is :attr:`DecisionSource.HISTORY` is
display-only and :meth:`InteractionDecision.grants_permission` is false for
it. Only a live decision from the owner, or the server's own policy, grants.

This module does not change ``src/tool_approvals.py``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Any, Awaitable, Mapping, Optional, Protocol, Union, runtime_checkable
import asyncio


class InteractionKind(str, Enum):
    PERMISSION = "permission"      # may the harness perform one action
    QUESTION = "question"          # free text or a choice from options
    PLAN_REVIEW = "plan_review"    # accept or reject a proposed plan


class DecisionOutcome(str, Enum):
    ALLOW = "allow"        # permission granted for the one sealed action
    DENY = "deny"
    ANSWER = "answer"      # question answered (see ``answer``)
    ACCEPT = "accept"      # plan accepted
    REJECT = "reject"      # plan rejected (optionally with feedback)
    DISMISSED = "dismissed"  # withdrawn: turn aborted, timed out, superseded


class DecisionSource(str, Enum):
    USER = "user"          # the owner answered live
    POLICY = "policy"      # the server decided (admin setting, fail-closed rule)
    HISTORY = "history"    # read back from a transcript; never new permission


@dataclass(frozen=True)
class PermissionRequest:
    tool_name: str
    # The exact action, as the harness will execute it (command, arguments).
    content: str
    # Human-readable copy for the card; display only, never authority.
    title: str = ""
    workspace: str = ""
    kind: InteractionKind = field(default=InteractionKind.PERMISSION, init=False)


@dataclass(frozen=True)
class QuestionRequest:
    question: str
    options: tuple[str, ...] = ()
    allow_free_text: bool = True
    kind: InteractionKind = field(default=InteractionKind.QUESTION, init=False)


@dataclass(frozen=True)
class PlanReviewRequest:
    plan: str
    kind: InteractionKind = field(default=InteractionKind.PLAN_REVIEW, init=False)


RequestBody = Union[PermissionRequest, QuestionRequest, PlanReviewRequest]

_ALLOWED_OUTCOMES: Mapping[InteractionKind, frozenset[DecisionOutcome]] = MappingProxyType({
    InteractionKind.PERMISSION: frozenset({DecisionOutcome.ALLOW, DecisionOutcome.DENY, DecisionOutcome.DISMISSED}),
    InteractionKind.QUESTION: frozenset({DecisionOutcome.ANSWER, DecisionOutcome.DISMISSED}),
    InteractionKind.PLAN_REVIEW: frozenset({DecisionOutcome.ACCEPT, DecisionOutcome.REJECT, DecisionOutcome.DISMISSED}),
})


@dataclass(frozen=True)
class InteractionRequest:
    """One prompt from a harness, tagged by its body's kind."""

    request_id: str
    body: RequestBody
    # Turn identity, so a late answer for an aborted turn is not applied.
    turn_generation: Optional[int] = None
    attempt_token: Optional[str] = None
    # Native payload, kept for presentation; never authority.
    native: Optional[Mapping[str, Any]] = None

    @property
    def kind(self) -> InteractionKind:
        return self.body.kind


@dataclass(frozen=True)
class InteractionDecision:
    request_id: str
    outcome: DecisionOutcome
    source: DecisionSource = DecisionSource.USER
    answer: str = ""
    message: str = ""
    # Set by ToolApprovalBridge: the store's approval id the decision claimed.
    approval_id: str = ""

    def valid_for(self, request: InteractionRequest) -> bool:
        return (
            self.request_id == request.request_id
            and self.outcome in _ALLOWED_OUTCOMES[request.kind]
        )

    def grants_permission(self) -> bool:
        """True only for a live ALLOW. History never grants."""
        return self.outcome is DecisionOutcome.ALLOW and self.source is not DecisionSource.HISTORY


def dismissed(request: InteractionRequest, message: str = "") -> InteractionDecision:
    """The decision a session reports when a pending prompt is withdrawn."""
    return InteractionDecision(request.request_id, DecisionOutcome.DISMISSED, DecisionSource.POLICY, message=message)


def denied(request: InteractionRequest, message: str = "") -> InteractionDecision:
    return InteractionDecision(request.request_id, DecisionOutcome.DENY, DecisionSource.POLICY, message=message)


@runtime_checkable
class InteractionResolver(Protocol):
    """Resolve one request. ``cancel`` is set when the turn is aborted.

    A resolver must return :func:`dismissed` (not raise) when ``cancel`` is
    set before an answer arrives, so the session can finish the turn.
    """

    def __call__(self, request: InteractionRequest, cancel: asyncio.Event) -> Awaitable[InteractionDecision]: ...


async def deny_all_resolver(request: InteractionRequest, cancel: asyncio.Event) -> InteractionDecision:
    """Fail-closed default: deny permissions, dismiss everything else.

    Sessions use it until a resolver is set, so a harness never runs an
    action because nobody was listening.
    """
    if request.kind is InteractionKind.PERMISSION:
        return denied(request, "no interaction resolver is attached")
    return dismissed(request, "no interaction resolver is attached")


def checked_decision(request: InteractionRequest, decision: Any) -> InteractionDecision:
    """Validate a resolver's answer; anything malformed becomes a denial.

    Sessions call this on every decision before mapping it to the native
    answer, so a resolver bug can never turn into an approval.
    """
    if not isinstance(decision, InteractionDecision) or not decision.valid_for(request):
        if request.kind is InteractionKind.PERMISSION:
            return denied(request, "invalid decision")
        return dismissed(request, "invalid decision")
    if request.kind is InteractionKind.PERMISSION and decision.outcome is DecisionOutcome.ALLOW:
        if not decision.grants_permission():
            return denied(request, "an approval from history is not new permission")
    return decision


# ── Bridge to ToolApprovalStore ────────────────────────────────────────────

class ToolApprovalBridge:
    """Seals external harness permission requests in ``ToolApprovalStore``.

    Flow, for one blocking permission prompt from an external harness:

    1. :meth:`seal` creates a pending approval (exact tool and content, the
       turn's server-owned ``RequestAuthority``). Its ``public_payload()`` is
       what the UI shows, the same card the native loop uses.
    2. The owner answers through the existing approval route, which passes
       the wire decision (``approve``, ``approve_task``, ``deny``) here.
    3. :meth:`decide` consumes the approval with ``allow_continuation=False``
       (one sealed action, never a scope) and claims it against the exact
       action the harness is about to run. Only a successful claim yields
       ``ALLOW``; anything else yields ``DENY``.

    The bridge holds no authority of its own; the store does the checking.
    """

    def __init__(self, store: Any) -> None:
        self._store = store

    def seal(
        self,
        request: InteractionRequest,
        *,
        owner: str,
        session_id: str,
        origin_run_id: str,
        external_untrusted_context_seen: bool,
        request_authority: Any,
        workspace: Optional[str] = None,
    ) -> Any:
        if request.kind is not InteractionKind.PERMISSION:
            raise ValueError("only permission requests are sealed")
        from src.tool_capabilities import capabilities_for_action

        body: PermissionRequest = request.body  # type: ignore[assignment]
        ws = workspace if workspace is not None else (body.workspace or None)
        return self._store.create(
            owner=owner,
            session_id=session_id,
            origin_run_id=origin_run_id,
            tool_name=body.tool_name,
            content=body.content,
            workspace=ws,
            external_untrusted_context_seen=bool(external_untrusted_context_seen),
            capabilities=capabilities_for_action(body.tool_name, body.content),
            request_authority=request_authority,
        )

    def decide(
        self,
        request: InteractionRequest,
        approval_id: str,
        wire_decision: str,
        *,
        owner: str,
        session_id: str,
        workspace: Optional[str] = None,
    ) -> InteractionDecision:
        if request.kind is not InteractionKind.PERMISSION:
            raise ValueError("only permission requests are decided here")
        from src.tool_approval_scopes import DENY_APPROVAL_DECISION

        body: PermissionRequest = request.body  # type: ignore[assignment]
        normalized = str(wire_decision or "").strip().lower()
        if normalized == DENY_APPROVAL_DECISION:
            # Consume so the card cannot be approved later.
            self._store.consume(approval_id, decision=normalized, owner=owner, session_id=session_id, allow_continuation=False)
            return InteractionDecision(request.request_id, DecisionOutcome.DENY, DecisionSource.USER, approval_id=str(approval_id))
        grant = self._store.consume(
            approval_id, decision=normalized, owner=owner, session_id=session_id, allow_continuation=False,
        )
        ws = workspace if workspace is not None else (body.workspace or None)
        if grant is None or not grant.claim(
            owner=owner, session_id=session_id, tool_name=body.tool_name, content=body.content, workspace=ws,
        ):
            return InteractionDecision(
                request.request_id, DecisionOutcome.DENY, DecisionSource.POLICY,
                message="approval missing, expired or not for this exact action",
                approval_id=str(approval_id),
            )
        return InteractionDecision(request.request_id, DecisionOutcome.ALLOW, DecisionSource.USER, approval_id=str(approval_id))

"""Durable group turn jobs backed by :class:`src.job_store.JobStore`.

Keeps database and feature-specific helpers outside ``src/execution/`` per
ADR 0004 (rule 15). Group turns declare ``RestartPolicy.REPORT_ONLY`` and
``ExternalEffects.ONCE_ONLY`` so interrupted rounds are reported honestly and
never automatically retried after a crash or restart.
"""
from __future__ import annotations

from datetime import datetime, timezone
import os
from typing import Any, Iterable, Mapping, Optional
import uuid

from src.execution.caller import Caller, CallerKind
from src.execution.errors import ExecutionError
from src.execution.job import (
    Claim,
    ExternalEffects,
    JobInput,
    JobKind,
    JobResult,
    Placement,
    RestartPolicy,
    WorkloadClass,
)
from src.job_store import ClaimLost, Job, JobStore
from src.run_status import RunPhase

GROUP_TURN_KIND = JobKind(
    name="group_turn",
    version=1,
    placements=frozenset({Placement.LOOP}),
    workload=WorkloadClass.INTERACTIVE,
    restart=RestartPolicy.REPORT_ONLY,
    effects=ExternalEffects.ONCE_ONLY,
)

GROUP_TURN_INTERRUPTED_MESSAGE = (
    "Group turn was interrupted and was not automatically retried."
)
GROUP_TURN_CANCEL_REASON = "Group turn cancelled."


class GroupTurnAlreadyActiveError(RuntimeError):
    """Raised when an owner already has a non-terminal job for ``turn_id``."""

    def __init__(self, turn_id: str) -> None:
        super().__init__(f"Group turn {turn_id!r} is already active")
        self.turn_id = turn_id


def group_caller(owner: str) -> Caller:
    return Caller(owner or "", CallerKind.APP)


def status_from_phase(phase: RunPhase) -> str:
    if phase is RunPhase.SUCCEEDED:
        return "completed"
    if phase is RunPhase.CANCELLED:
        return "cancelled"
    if phase is RunPhase.INTERRUPTED:
        return "interrupted"
    if phase in (RunPhase.FAILED, RunPhase.SKIPPED, RunPhase.UNKNOWN):
        return "failed"
    return "running"


def _interrupted_event(job: Job, *, reason: str = "server_restart") -> dict[str, Any]:
    return {
        "event": "round_interrupted",
        "turn_id": job.subject,
        "job_id": job.id,
        "reason": reason,
        "message": GROUP_TURN_INTERRUPTED_MESSAGE,
    }


def start_and_claim_group_job(
    store: JobStore,
    *,
    owner: str,
    turn_id: str,
    message: str,
    mode: str,
    shuffle: bool,
    participants: Iterable[Mapping[str, Any]],
    runner: Optional[str] = None,
) -> tuple[Job, Claim]:
    """Create and claim a durable job for a group turn.

    Lazily interrupts a prior ``RUNNING`` job for the same ``turn_id`` whose
    claim has already expired, then starts a fresh job. Raises
    :class:`GroupTurnAlreadyActiveError` if another non-terminal job holds an
    unexpired claim (or is still queued to be claimed).
    """
    caller = group_caller(owner)
    existing = store.latest(GROUP_TURN_KIND.name, turn_id, caller)
    if existing is not None and not existing.finished:
        now = datetime.now(timezone.utc)
        if (
            existing.phase is RunPhase.RUNNING
            and existing.claim_expires_at is not None
            and existing.claim_expires_at <= now
        ):
            store.mark_interrupted(
                existing.id,
                reason=GROUP_TURN_INTERRUPTED_MESSAGE,
                event=_interrupted_event(existing, reason="claim_expired"),
                require_expired_claim=True,
            )
            existing = store.get(existing.id, caller)
        if existing is not None and not existing.finished:
            raise GroupTurnAlreadyActiveError(turn_id)

    sanitized_participants = [
        {
            "participant_id": str(p.get("participant_id") or ""),
            "session_id": str(p.get("session_id") or ""),
            "display_name": str(p.get("display_name") or ""),
            "model": str(p.get("model") or ""),
        }
        for p in participants
    ]
    objective = (message or "").strip()[:500] or "Group turn"
    job_input = JobInput(
        objective=objective,
        options={
            "turn_id": turn_id,
            "mode": str(mode or "round_robin"),
            "shuffle": bool(shuffle),
            "participants": sanitized_participants,
        },
    )
    job, _created = store.start(GROUP_TURN_KIND, caller, job_input, subject=turn_id)
    claim_owner = runner or f"group:{os.getpid()}:{uuid.uuid4().hex[:8]}"
    claim = store.claim(job, claim_owner)
    if claim is None:
        raise GroupTurnAlreadyActiveError(turn_id)
    return job, claim


def append_group_event(
    store: JobStore,
    claim: Claim,
    event: Mapping[str, Any],
) -> int:
    """Persist one group turn event under ``claim`` and return its sequence number.

    Lets :class:`src.job_store.ClaimLost` propagate so the caller can stop
    executing immediately.
    """
    return store.renew(claim, events=[event])


def finish_group_job(
    store: JobStore,
    claim: Claim,
    phase: RunPhase,
    *,
    error: Optional[ExecutionError] = None,
    summary: Optional[Mapping[str, Any]] = None,
) -> bool:
    """Finalize a durable group turn job under ``claim``.

    Returns ``False`` if the claim was already lost (cancelled or superseded).
    """
    try:
        store.finish(
            claim,
            phase,
            result=JobResult(data=dict(summary)) if summary is not None else None,
            error=error,
        )
        return True
    except ClaimLost:
        return False


def recover_interrupted_group_turns(
    store: JobStore,
    *,
    include_active_claims: bool = False,
) -> int:
    """Mark open group turn jobs interrupted without automatically retrying them.

    Set ``include_active_claims=True`` only at server startup when the previous
    process is known to be gone.
    """
    recovered = 0
    for job in store.open_jobs(GROUP_TURN_KIND.name):
        reason = "server_restart" if include_active_claims else "claim_expired"
        if store.mark_interrupted(
            job.id,
            reason=GROUP_TURN_INTERRUPTED_MESSAGE,
            event=_interrupted_event(job, reason=reason),
            require_expired_claim=not include_active_claims,
        ):
            recovered += 1
    return recovered


def _active_pending_approvals_from_events(
    owner: str,
    events: Iterable[tuple[int, dict[str, Any]]],
) -> list[dict[str, Any]]:
    candidates: dict[str, dict[str, Any]] = {}
    for _seq, ev in events:
        if ev.get("event") == "approval_required" and ev.get("approval_id"):
            candidates[str(ev["approval_id"])] = ev
    if not candidates:
        return []
    from src.tool_approvals import tool_approval_store

    normalized_owner = str(owner or "").strip().casefold()
    active: list[dict[str, Any]] = []
    for aid, payload in candidates.items():
        pending = tool_approval_store.peek(aid)
        item_session = str(payload.get("session_id") or "")
        if (
            pending is None
            or pending.owner != normalized_owner
            or (item_session and pending.session_id != item_session)
        ):
            continue
        active.append(dict(payload))
    return active


def build_durable_group_snapshot(
    store: JobStore,
    *,
    owner: str,
    turn_id: str,
    after_seq: int = 0,
) -> Optional[dict[str, Any]]:
    """Build an owner-checked reconnect snapshot from :class:`JobStore`.

    Lazily interrupts ``RUNNING`` jobs whose claim has expired before building
    the snapshot so callers never wait forever on a dead runner.
    """
    caller = group_caller(owner)
    job = store.latest(GROUP_TURN_KIND.name, turn_id, caller)
    if job is None:
        return None
    now = datetime.now(timezone.utc)
    if (
        job.phase is RunPhase.RUNNING
        and job.claim_expires_at is not None
        and job.claim_expires_at <= now
    ):
        store.mark_interrupted(
            job.id,
            reason=GROUP_TURN_INTERRUPTED_MESSAGE,
            event=_interrupted_event(job, reason="claim_expired"),
            require_expired_claim=True,
        )
        job = store.get(job.id, caller)
        if job is None:
            return None

    cursor = max(0, int(after_seq or 0))
    missed = store.events_after(job.id, cursor, caller)
    approval_source = missed if cursor == 0 else store.events_after(job.id, 0, caller)
    pending_approvals = _active_pending_approvals_from_events(owner, approval_source)
    last_event_id = missed[-1][0] if missed else max(cursor, job.event_number)
    return {
        "turn_id": turn_id,
        "job_id": job.id,
        "status": status_from_phase(job.phase),
        "phase": job.phase.value,
        "finished": job.finished,
        "interrupted": job.phase is RunPhase.INTERRUPTED,
        "error": job.error.to_dict() if job.error else None,
        "dropped_before_seq": 0,
        "last_event_id": last_event_id,
        "events": [{"id": seq, "data": ev} for seq, ev in missed],
        "pending_approvals": pending_approvals,
    }

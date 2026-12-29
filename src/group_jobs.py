"""Durable group rounds. A new process may report a lost attempt, never run it."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
import uuid

from core.account_operations import AccountBusy, account_lifecycle
from src.execution.caller import Caller, CallerKind
from src.execution.errors import ErrorCode, ExecutionError
from src.execution.job import Claim, JobInput, JobKind, Placement, WorkloadClass
from src.job_store import ClaimLost, Job, JobStore, claim_seconds, renew_seconds
from src.run_status import RunPhase

GROUP_TURN = JobKind("group_turn", 1, {Placement.LOOP}, WorkloadClass.INTERACTIVE)
_INTERRUPTED = ExecutionError(
    ErrorCode.OUTCOME_UNKNOWN,
    "Group turn interrupted. Check for external effects before starting a new turn.",
    area="group",
)
logger = logging.getLogger(__name__)


def start_turn(store: JobStore, owner: str, generation: float | None, turn_id: str,
               digest: str, *, context_options: dict | None = None) -> Claim | None:
    """A duplicate POST cannot start another attempt, even on a different server."""
    caller = Caller(owner, CallerKind.APP)
    # Cancellation fences local writes. It cannot prove that a request
    # already sent to an external provider did not take effect.
    try:
        with account_lifecycle(owner, generation):
            job, created = store.start(
                GROUP_TURN, caller,
                JobInput("Group turn", options={
                    "request_digest": digest, "owner_created": generation,
                    "cancel_event": {"event": "round_cancelled", "turn_id": turn_id},
                    **dict(context_options or {}),
                }),
                subject=turn_id, repeat_key=turn_id,
            )
            if created:
                return store.claim(job, uuid.uuid4().hex, harness="group")
            return None
    except AccountBusy as exc:
        raise ExecutionError(ErrorCode.NOT_ALLOWED, "Group turn not found") from exc


def interrupt(store: JobStore, claim: Claim, turn_id: str) -> dict:
    event = {"event": "round_interrupted", "turn_id": turn_id, "error": _INTERRUPTED.message}
    store.finish(claim, RunPhase.INTERRUPTED, error=_INTERRUPTED, final_event=event)
    return event


def recover_if_expired(store: JobStore, job: Job) -> None:
    now = datetime.now(timezone.utc)
    if not job.can_be_claimed(now):
        return
    # Allow admission to complete between start() and claim(). A crashed
    # admission has no runnable payload or authority to reconstruct.
    if job.phase == RunPhase.QUEUED and job.created_at + timedelta(seconds=claim_seconds()) > now:
        return
    try:
        with account_lifecycle(job.owner, job.input.options.get("owner_created")):
            claim = store.claim(job, uuid.uuid4().hex, harness="group-recovery")
            if claim:
                try:
                    interrupt(store, claim, job.subject)
                except ClaimLost:
                    pass  # Concurrent stop or recovery already fenced this attempt.
    except AccountBusy:
        return


def recover_turns(store: JobStore) -> None:
    for job in store.open_jobs(GROUP_TURN.name):
        recover_if_expired(store, job)


async def run_recovery() -> None:
    """Sweep independently of browser reconnects, including leases still live at startup."""
    store = JobStore()
    while True:
        try:
            await asyncio.to_thread(recover_turns, store)
        except Exception:
            logger.exception("Could not recover interrupted group turns")
        await asyncio.sleep(renew_seconds())

"""Client-facing durable job reconnect, ordered event resume, and cancellation.

Builds directly on :class:`src.job_store.JobStore` so every client (web UI,
companion, CLI) shares one owner-checked snapshot and resume contract:
- Rechecks caller access on every reconnect.
- Returns strictly ordered, deduplicated events after ``last_event_id``.
- Surfaces pending approvals explicitly without auto-approving or retrying
  uncertain side effects across disconnects.
- Provides bounded polling hints as fallback when SSE is unavailable.
"""
from __future__ import annotations

from typing import Any, Optional

from src.job_store import JobStore
from src.execution.caller import Caller

DEFAULT_FALLBACK_POLL_MS = 3000
MAX_FALLBACK_POLL_MS = 15000


def _dedupe_ordered_events(
    raw_events: list[tuple[int, dict[str, Any]]],
    *,
    after_event_id: int,
) -> list[dict[str, Any]]:
    """Return events strictly after ``after_event_id``, ordered and deduplicated."""
    seen: set[int] = set()
    ordered: list[dict[str, Any]] = []
    for seq, payload in sorted(raw_events, key=lambda item: int(item[0])):
        num = int(seq)
        if num <= after_event_id or num in seen:
            continue
        seen.add(num)
        ordered.append({"id": num, "data": dict(payload or {})})
    return ordered


def _extract_pending_approvals(progress: dict[str, Any]) -> list[dict[str, Any]]:
    """Surface pending approval records kept on the job while clients are offline."""
    raw = progress.get("pending_approvals")
    if isinstance(raw, list):
        return [dict(item) for item in raw if isinstance(item, dict)]
    single = progress.get("pending_approval")
    if isinstance(single, dict):
        return [dict(single)]
    return []


def build_status_summary(store: JobStore, caller: Caller, owner_created: Optional[float]) -> dict:
    """Counts only. Never reconstruct a live tool card from a persisted event."""
    from src.tool_approvals import tool_approval_store

    active = store.active_count(caller, owner_created)
    # ADR 0004: the supported deployment has one app owning live approvals.
    # Checkpoint and replay data are historical, even when they contain IDs.
    pending = tool_approval_store.pending_count_for(
        caller.user, owner_created=owner_created)
    return {
        "active_jobs": active,
        "pending_approvals": pending,
        "poll_after_ms": DEFAULT_FALLBACK_POLL_MS if active or pending else MAX_FALLBACK_POLL_MS,
    }


def _poll_after_ms(*, finished: bool, has_pending_approval: bool) -> Optional[int]:
    if finished:
        return None
    if has_pending_approval:
        return MAX_FALLBACK_POLL_MS
    return DEFAULT_FALLBACK_POLL_MS


def _load_task_progress(store: JobStore, task_id: str) -> dict[str, Any]:
    """Read ExecutionTask.progress when backed by a real JobStore.

    ``JobStore.save_checkpoint(..., task_progress=...)`` writes progress onto
    ``ExecutionTask`` rather than ``ExecutionJob``, so reconnect snapshots merge
    both to avoid dropping pending approvals saved during checkpoints.
    """
    tx = getattr(store, "_transaction", None)
    if not callable(tx) or not task_id:
        return {}
    try:
        from sqlalchemy import select
        from core.database import ExecutionTask

        with tx() as db:
            row = db.execute(
                select(ExecutionTask.progress).where(ExecutionTask.id == task_id)
            ).first()
            if row and isinstance(row[0], dict):
                return dict(row[0])
    except Exception:
        return {}
    return {}


def build_resume_snapshot(
    store: JobStore,
    job_id: str,
    caller: Caller,
    *,
    last_event_id: int = 0,
) -> Optional[dict[str, Any]]:
    """Reload an owner-checked job snapshot and resume ordered events.

    Returns ``None`` if the job does not exist or ``caller`` is not authorized
    to access it (including after access has been revoked).
    """
    job = store.get(job_id, caller)
    if job is None:
        return None

    cursor = max(0, int(last_event_id or 0))
    raw_events = store.events_after(job_id, cursor, caller)
    events = _dedupe_ordered_events(raw_events, after_event_id=cursor)
    latest_seq = events[-1]["id"] if events else max(cursor, int(job.event_number or 0))
    progress = {**_load_task_progress(store, job.task_id), **dict(job.progress or {})}
    # Group approval cards require a live, owner/session-checked admission.
    # Only the group endpoint can present them. Never offer a historical ID.
    if job.kind == "group_turn":
        for payload in [progress, *(item["data"] for item in events)]:
            if payload.get("event") == "approval_required":
                payload.clear()
                payload["event"] = "approval_history"
    pending_approvals = _extract_pending_approvals(progress)

    return {
        "job_id": job.id,
        "task_id": job.task_id,
        "kind": job.kind,
        "subject": job.subject,
        "phase": job.phase.value,
        "finished": job.finished,
        "progress": progress,
        "last_event_id": latest_seq,
        "events": events,
        "pending_approvals": pending_approvals,
        "result": job.result.to_dict() if hasattr(job.result, "to_dict") else job.result,
        "error": (
            {"code": job.error.code.value, "message": job.error.message}
            if job.error is not None
            else None
        ),
        "delivery_status": job.delivery_status,
        "poll_after_ms": _poll_after_ms(
            finished=job.finished,
            has_pending_approval=bool(pending_approvals),
        ),
    }


def cancel_job_idempotent(
    store: JobStore,
    job_id: str,
    caller: Caller,
) -> Optional[dict[str, Any]]:
    """Cancel a job owned by ``caller``; safe to call from multiple tabs/devices."""
    before = store.get(job_id, caller)
    if before is None:
        return None
    if before.finished:
        return {
            "job_id": before.id,
            "cancelled": False,
            "phase": before.phase.value,
            "already_finished": True,
        }
    cancelled = bool(store.cancel(job_id, caller))
    after = store.get(job_id, caller)
    return {
        "job_id": job_id,
        "cancelled": cancelled,
        "phase": after.phase.value if after is not None else before.phase.value,
        "already_finished": bool(after.finished) if after is not None else True,
    }

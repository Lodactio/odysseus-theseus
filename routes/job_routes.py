"""HTTP/SSE routes for durable job reconnect, ordered event resume, and cancel.

Builds directly on :class:`src.job_store.JobStore` and
:mod:`src.execution.resume`. Every request rechecks caller access so revoked
or cross-user callers receive 404 without leaking job existence.
"""
from __future__ import annotations

import asyncio
import json
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse

from core.account_operations import AccountBusy, account_lifecycle
from src.auth_helpers import require_user
from src.execution.caller import Caller
from src.execution.resume import (
    DEFAULT_FALLBACK_POLL_MS,
    build_status_summary,
    build_resume_snapshot,
    cancel_job_idempotent,
)
from src.job_store import JobStore

_MAX_STREAM_TICKS = 120


def _require_caller(request: Request) -> Caller:
    user = require_user(request)
    return Caller(user=user, kind="app")


def setup_job_routes(job_store: Optional[JobStore] = None) -> APIRouter:
    router = APIRouter(prefix="/api/jobs", tags=["jobs"])
    store = job_store or JobStore()

    def guarded(owner, generation, operation, *args, **kwargs):
        # Keep admission, all protected reads/writes, and the immutable result
        # in the same worker. A cancelled await cannot release its guard early.
        try:
            with account_lifecycle(owner, generation):
                return operation(*args, **kwargs)
        except AccountBusy:
            return None

    @router.get("/status")
    async def job_status(request: Request):
        """Reauthenticate each refresh, including after browser suspension."""
        caller = _require_caller(request)
        generation = getattr(request.state, "owner_created", None)
        summary = await asyncio.to_thread(
            guarded, caller.user, generation, build_status_summary,
            store, caller, generation
        )
        if summary is None:
            raise HTTPException(404, "Job status unavailable")
        return JSONResponse(summary, headers={"Cache-Control": "private, no-store"})

    @router.get("/{job_id}/resume")
    async def resume_job(
        request: Request,
        job_id: str,
        last_event_id: int = Query(default=0, ge=0),
    ):
        """Return an owner-checked job snapshot and ordered events after cursor."""
        caller = _require_caller(request)
        generation = getattr(request.state, "owner_created", None)
        snap = await asyncio.to_thread(
            guarded, caller.user, generation, build_resume_snapshot,
            store, job_id, caller, last_event_id=last_event_id
        )
        if snap is None:
            raise HTTPException(404, "Job not found")
        return snap

    @router.get("/{job_id}/stream")
    async def stream_job(
        request: Request,
        job_id: str,
        last_event_id: int = Query(default=0, ge=0),
        poll_ms: int = Query(default=DEFAULT_FALLBACK_POLL_MS, ge=100, le=15000),
    ):
        """Stream ordered, deduplicated job events and close on terminal phase."""
        caller = _require_caller(request)
        generation = getattr(request.state, "owner_created", None)
        header_cursor = request.headers.get("last-event-id")
        cursor = max(0, int(last_event_id))
        if header_cursor and header_cursor.isdigit():
            cursor = max(cursor, int(header_cursor))

        initial = await asyncio.to_thread(
            guarded, caller.user, generation, build_resume_snapshot,
            store, job_id, caller, last_event_id=cursor
        )
        if initial is None:
            raise HTTPException(404, "Job not found")

        async def _events():
            current = initial
            cur = cursor
            for _ in range(_MAX_STREAM_TICKS):
                for ev in current["events"]:
                    cur = max(cur, int(ev["id"]))
                    yield f"id: {ev['id']}\nevent: job_event\ndata: {json.dumps(ev)}\n\n"
                meta = {
                    "job_id": current["job_id"],
                    "phase": current["phase"],
                    "finished": current["finished"],
                    "last_event_id": cur,
                    "pending_approvals": current["pending_approvals"],
                    "result": current["result"],
                    "error": current["error"],
                    "poll_after_ms": current["poll_after_ms"],
                }
                yield f"id: {cur}\nevent: snapshot\ndata: {json.dumps(meta)}\n\n"
                if current["finished"]:
                    return
                await asyncio.sleep(poll_ms / 1000.0)
                if await request.is_disconnected():
                    return
                next_snap = await asyncio.to_thread(
                    guarded, caller.user, generation, build_resume_snapshot,
                    store, job_id, caller, last_event_id=cur
                )
                if next_snap is None:
                    # Access revoked mid-stream — close cleanly without data.
                    yield f"event: revoked\ndata: {json.dumps({'job_id': job_id})}\n\n"
                    return
                current = next_snap

        return StreamingResponse(
            _events(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @router.post("/{job_id}/cancel")
    async def cancel_job(request: Request, job_id: str):
        """Idempotently cancel a job owned by the caller."""
        caller = _require_caller(request)
        generation = getattr(request.state, "owner_created", None)
        res = await asyncio.to_thread(
            guarded, caller.user, generation, cancel_job_idempotent, store, job_id, caller
        )
        if res is None:
            raise HTTPException(404, "Job not found")
        return res

    return router

"""Read-only access to the records of what each model request held."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool

from src.auth_helpers import require_user
from src.context_records import recorder, store

# Long enough for the requests of a reply that just ended to be saved.
_CATCH_UP_SECONDS = 1.0


def setup_context_record_routes() -> APIRouter:
    router = APIRouter(prefix="/api/context-records")

    @router.get("")
    async def list_records(
        request: Request,
        session_id: str = Query(min_length=1),
        limit: int = Query(default=50, ge=1, le=200),
        before: Optional[float] = None,
    ):
        """The caller's records for one chat, newest first."""
        owner = require_user(request)

        def read():
            recorder.flush(_CATCH_UP_SECONDS)
            return store.list(owner, session_id, limit=limit, before=before)

        return {"records": await run_in_threadpool(read)}

    @router.get("/{record_id}")
    async def load_record(request: Request, record_id: str):
        owner = require_user(request)
        record = await run_in_threadpool(store.load, owner, record_id)
        if record is None:
            raise HTTPException(404, "Record not found")
        return record

    return router

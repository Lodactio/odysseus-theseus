"""The calls to external tools that wait for approval (src/external_actions.py)."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool

from src import external_actions
from src.agent_runtime.authority import require_user_approval_request
from src.auth_helpers import require_user
from src.execution.caller import Caller, CallerKind
from src.execution.errors import ErrorCode, ExecutionError


def require_person(request: Request) -> Caller:
    """Who decides here. Agents, tasks and API tokens are refused."""
    owner = require_user(request)  # refuses API tokens
    require_user_approval_request(request)  # refuses the agent's own requests
    return Caller(owner, CallerKind.APP)


def http_error(exc: ExecutionError) -> HTTPException:
    # Never a 5xx: nothing was sent, and the interface says so.
    status = {ErrorCode.NOT_ALLOWED: 403, ErrorCode.UNAVAILABLE: 409}.get(exc.code, 400)
    return HTTPException(status, exc.message)


def setup_held_action_routes() -> APIRouter:
    router = APIRouter(prefix="/api/held-actions")

    @router.get("")
    async def list_held_actions(request: Request):
        return {"actions": await run_in_threadpool(external_actions.listing, require_person(request))}

    @router.post("/{action_id}/approve")
    async def approve_held_action(request: Request, action_id: str):
        """``success`` is null when it is not known whether the tool ran."""
        try:
            outcome = await external_actions.approve(require_person(request), action_id)
        except ExecutionError as exc:
            raise http_error(exc) from exc
        success = None if outcome.status == external_actions.UNCONFIRMED else True
        return {"success": success, "status": outcome.status, "error": outcome.error}

    @router.delete("/{action_id}")
    async def discard_held_action(request: Request, action_id: str):
        done = await run_in_threadpool(external_actions.discard, require_person(request), action_id)
        return {"success": True} if done else {"success": False, "error": "It was already handled"}

    return router

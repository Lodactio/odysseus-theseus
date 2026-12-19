"""Routes of the shared reminder service (`/api/reminders`).

* `GET /api/reminders/upcoming`: the caller's calendar and email reminders
  due in the next days (`days`, default 7), soonest first. Note reminders
  are listed by the notes routes, which own them.
* `POST /api/reminders/test`: an admin's test reminder through the
  configured channel (the Settings test button), with on-screen overrides.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request

from core.middleware import INTERNAL_TOOL_USER
from src.auth_helpers import require_user
from src.reminders import delivery, scheduler


def _is_admin_or_single_user(request: Request, user) -> bool:
    if user == INTERNAL_TOOL_USER or not user:
        return True
    try:
        from core.auth import get_auth_manager
        auth_mgr = getattr(request.app.state, "auth_manager", None) or get_auth_manager()
        if not getattr(auth_mgr, "is_configured", True):
            return True
        return bool(auth_mgr.is_admin(user))
    except Exception:
        return False


def setup_reminder_routes() -> APIRouter:
    router = APIRouter(prefix="/api/reminders", tags=["reminders"])

    @router.get("/upcoming")
    def upcoming(request: Request, days: int = Query(scheduler.UPCOMING_HORIZON_DAYS, ge=1, le=366)):
        user = require_user(request)
        return {"reminders": scheduler.upcoming(user or "", days=days)}

    @router.post("/test")
    async def test_reminder(request: Request):
        user = require_user(request)
        if not _is_admin_or_single_user(request, user):
            raise HTTPException(403, "Admin only")
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(400, "JSON object required")
        title, text, override = delivery.test_request(body)
        return await delivery.dispatch_reminder(
            title=title, note_body=text, note_id=f"test-{body.get('note_id') or 'settings'}",
            owner=user or "", queue_browser=False, settings_override=override or None,
        )

    return router

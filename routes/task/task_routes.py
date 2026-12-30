"""CRUD routes for scheduled tasks."""

import json
import logging
import secrets
import uuid
from datetime import datetime
from typing import Optional, Dict, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from core.database import SessionLocal, ScheduledTask, TaskRun, NotificationLog
from core.constants import internal_api_base
from src.request_reading import read_request
from src.llm_timeouts import background_llm_timeout, quick_llm_timeout
from src.provider_wait import provider_wait
from src.agent_runtime.authority import person_only
from src.auth_helpers import get_current_user, storage_owner_for_request
from src.constants import DATA_DIR, EMAIL_URGENCY_CACHE_DIR
from src.endpoint_resolver import resolve_owner_registered_endpoint_url
from src.task_action_policy import (
    ADMIN_ONLY_TASK_ACTIONS,
    is_admin_only_task_action,
    owner_has_admin_task_privileges,
)
from src.task_scheduler import (
    compute_next_run, is_valid_cron, HOUSEKEEPING_DEFAULTS,
    normalize_task_timezone, _resolve_task_timezone,
)
from src.task_recurrence import MAX_PREVIEW_RUNS, cron_error, rrule_error
from src.task_states import (
    TASK_RUN_STATUS_ERROR, TASK_RUN_STATUS_SUCCESS, TASK_STATUS_ACTIVE, TASK_STATUS_COMPLETED,
    TASK_STATUS_PAUSED,
)
from routes.prefs_routes import _load_for_user, _update_off_loop

logger = logging.getLogger(__name__)


# Task notification log listing: default and maximum entries.
_NOTIFICATION_LOGS_DEFAULT_LIMIT = 200
_NOTIFICATION_LOGS_MAX_LIMIT = 1000


_HTTP_TIMEOUT_SECONDS = 10
# Calendar window scanned for task scheduling context.
_CALENDAR_LOOKBACK_DAYS = 30
_CALENDAR_LOOKAHEAD_DAYS = 365
_CLASSIFY_MAX_TOKENS = 20
_CLASSIFY_TIMEOUT_SECONDS = 15
_WEBHOOK_TOKEN_BYTES = 32
# Run listings: page sizes and result-text caps.
_RECENT_RUNS_LIMIT = 50
_RECENT_RUNS_RESULT_CHARS = 6000
_MIN_RESULT_CHARS = 500
_MAX_RESULT_CHARS = 20000
_RUN_SCAN_MULTIPLIER = 3
_RUNS_PAGE_SIZE = 20
# LLM call that drafts a task from a description.
_DRAFT_TEMPERATURE = 0.2
_DRAFT_MAX_TOKENS = 400
_DRAFT_TIMEOUT_SECONDS = 45


def _seal_request_task_authority(request, prompt, task_type, action, owner):
    from core.settings_authority import DEFAULT_MODEL_CHANGE_OPERATOR
    from src.agent_runtime.authority import MISSING_AUTHORITY, is_internal_tool_request, seal_task_authority
    # A tool HTTP call starts another ASGI context. Its model-produced body is
    # not a fresh user request, even though the internal token authenticates it.
    internal = is_internal_tool_request(request)
    parent = None if internal else MISSING_AUTHORITY
    default_model_change = (
        DEFAULT_MODEL_CHANGE_OPERATOR
        if (not internal and task_type == "action" and action == "cookbook_serve")
        else None
    )
    return seal_task_authority(
        prompt,
        task_type,
        action,
        owner=owner,
        parent_authority=parent,
        default_model_change=default_model_change,
    )


def _require_person_for_default_changing_cookbook_serve(
    request, task_type: str | None, action: str | None, prompt: Any
) -> None:
    """Block internal tool HTTP requests from creating or editing default-changing cookbook_serve tasks."""
    if task_type != "action" or action != "cookbook_serve":
        return
    from core.settings_authority import parse_cookbook_serve_set_default

    if parse_cookbook_serve_set_default(prompt):
        person_only(request)


def _maybe_cascade_calendar_event(task) -> None:
    """Delete the linked calendar event when a cookbook_serve task is
    removed. Two lookup strategies:

      1. PRIMARY — `cookbook_event_uid` marker stashed in task.prompt
         by cookbookSchedule.js right after creating the event. Direct
         UID match, no ambiguity.

      2. FALLBACK — for tasks created before the marker was wired up
         (or when the PATCH to add the marker failed silently), scan
         the Cookbook calendar for events whose summary equals the
         task name and delete the matches.

    Best-effort throughout: errors are logged but never block the task
    deletion itself."""
    if not task or task.task_type != "action" or task.action != "cookbook_serve":
        return

    import httpx
    from core.middleware import INTERNAL_TOOL_HEADER, INTERNAL_TOOL_TOKEN
    headers = {INTERNAL_TOOL_HEADER: INTERNAL_TOOL_TOKEN}
    if task.owner:
        headers["X-Odysseus-Owner"] = task.owner

    # Strategy 1: explicit UID marker in prompt.
    event_uid = ""
    if task.prompt:
        try:
            cfg = json.loads(task.prompt)
            if isinstance(cfg, dict):
                event_uid = (cfg.get("cookbook_event_uid") or "").strip()
        except Exception:
            pass

    def _try_delete(uid: str) -> bool:
        try:
            with httpx.Client(timeout=_HTTP_TIMEOUT_SECONDS) as client:
                r = client.delete(
                    f"{internal_api_base()}/api/calendar/events/{uid}",
                    headers=headers,
                )
                if r.status_code >= 400:
                    logger.info(
                        f"task delete: cascade calendar event {uid} returned "
                        f"HTTP {r.status_code}"
                    )
                    return False
                return True
        except Exception as e:
            logger.warning(f"task delete: cascade calendar event {uid} failed: {e}")
            return False

    if event_uid:
        _try_delete(event_uid)
        return

    # Strategy 2: scan the Cookbook calendar for matching summaries.
    # Only runs for tasks missing the marker (old tasks or PATCH failures).
    if not task.name:
        return
    try:
        with httpx.Client(timeout=_HTTP_TIMEOUT_SECONDS) as client:
            # Find the Cookbook calendar.
            cal_r = client.get(f"{internal_api_base()}/api/calendar/calendars", headers=headers)
            if cal_r.status_code >= 400:
                return
            cals = (cal_r.json() or {}).get("calendars", [])
            cookbook_cal = next(
                (c for c in cals if (c.get("name") or "").lower() == "cookbook"),
                None,
            )
            if not cookbook_cal:
                return
            cal_href = cookbook_cal.get("href") or cookbook_cal.get("id") or ""
            # List events in a wide window to catch recurring + upcoming.
            from datetime import datetime as _dt, timedelta as _td, timezone as _tz
            now = _dt.now(_tz.utc)
            start = (now - _td(days=_CALENDAR_LOOKBACK_DAYS)).isoformat()
            end = (now + _td(days=_CALENDAR_LOOKAHEAD_DAYS)).isoformat()
            ev_r = client.get(
                f"{internal_api_base()}/api/calendar/events",
                params={"start": start, "end": end, "calendar": cal_href},
                headers=headers,
            )
            if ev_r.status_code >= 400:
                return
            events = (ev_r.json() or {}).get("events", [])
            # Match by exact summary. Tasks named "Serve: <model>" are
            # created from the schedule modal; the event's summary mirrors
            # the task name 1:1 by design.
            target = (task.name or "").strip()
            uids_to_delete = set()
            for ev in events:
                if (ev.get("summary") or "").strip() != target:
                    continue
                uid = ev.get("uid") or ev.get("id") or ""
                # Strip the "::occurrence" suffix on recurring expansions —
                # we want to delete the MASTER once, not each instance.
                if "::" in uid:
                    uid = uid.split("::", 1)[0]
                if uid:
                    uids_to_delete.add(uid)
            for uid in uids_to_delete:
                _try_delete(uid)
            if uids_to_delete:
                logger.info(
                    f"task delete: cascade matched {len(uids_to_delete)} calendar event(s) "
                    f"by summary fallback for task {task.id} ({target!r})"
                )
    except Exception as e:
        logger.warning(f"task delete: cascade fallback scan failed: {e}")


def _schedule_rule_error(schedule: Optional[str], rule_text: Optional[str]) -> Optional[str]:
    """Readable error for a cron or RRULE schedule's rule text, else None."""
    if schedule == "cron":
        return cron_error(rule_text or "")
    if schedule == "rrule":
        return rrule_error(rule_text or "")
    return None


class SchedulePreview(BaseModel):
    """Schedule fields of a task form, previewed without saving."""
    schedule: str
    scheduled_time: Optional[str] = "09:00"
    scheduled_day: Optional[int] = None
    scheduled_date: Optional[str] = None
    cron_expression: Optional[str] = None         # cron text, or DTSTART+RRULE for "rrule"
    timezone: Optional[str] = None
    count: int = 5


class TaskCreate(BaseModel):
    name: Optional[str] = None
    prompt: Optional[str] = None
    task_type: str = "llm"                        # "llm" | "action" | "research"
    action: Optional[str] = None                  # builtin action name
    schedule: Optional[str] = None                # "once" | "daily" | "weekly" | "monthly" | "cron" | "rrule"
    scheduled_time: str = "09:00"                 # HH:MM
    scheduled_day: Optional[int] = None           # day-of-week (0=Mon) or day-of-month
    scheduled_date: Optional[str] = None          # ISO datetime for "once"
    cron_expression: Optional[str] = None         # cron string e.g. "*/5 * * * *"; DTSTART+RRULE text for "rrule"
    # IANA zone the time/day/cron are written in. Omitted = legacy: the
    # time is a UTC wall clock and cron is evaluated in UTC.
    timezone: Optional[str] = None
    trigger_type: str = "schedule"                # "schedule" | "event" | "webhook"
    trigger_event: Optional[str] = None           # e.g. "session_created"
    trigger_count: Optional[int] = None           # fire every N events
    output_target: str = "session"
    model: Optional[str] = None
    endpoint_url: Optional[str] = None
    then_task_id: Optional[str] = None            # chain: run this task after success
    notifications_enabled: Optional[bool] = None  # None lets action-specific defaults apply
    character_id: Optional[str] = None             # built-in persona id (PERSONAS) — biases output voice
    webhook_pass_payload: Optional[bool] = None    # pass the webhook body to the run as untrusted data
    precheck_command: Optional[str] = None         # pre-run check (admin only): exit 0 runs, 2 skips


class CookbookScheduleCreate(BaseModel):
    preset: str = ""
    repo_id: str = ""
    host: str = ""
    start_time: str                                # HH:MM local wall-clock
    end_time: str                                  # HH:MM local wall-clock
    days: list[str]                                # RFC 5545 weekday codes (MO..SU)
    timezone: Optional[str] = None                 # IANA zone name; omitted = UTC
    mirror_to_calendar: bool = False


class TaskUpdate(BaseModel):
    name: Optional[str] = None
    prompt: Optional[str] = None
    task_type: Optional[str] = None
    action: Optional[str] = None
    schedule: Optional[str] = None
    scheduled_time: Optional[str] = None
    scheduled_day: Optional[int] = None
    scheduled_date: Optional[str] = None
    cron_expression: Optional[str] = None
    timezone: Optional[str] = None                # "" clears (back to legacy UTC)
    trigger_type: Optional[str] = None
    trigger_event: Optional[str] = None
    trigger_count: Optional[int] = None
    output_target: Optional[str] = None
    model: Optional[str] = None
    endpoint_url: Optional[str] = None
    then_task_id: Optional[str] = None
    notifications_enabled: Optional[bool] = None
    character_id: Optional[str] = None
    webhook_pass_payload: Optional[bool] = None
    precheck_command: Optional[str] = None         # "" clears the check


def _display_task_name(t: ScheduledTask) -> str:
    defs = HOUSEKEEPING_DEFAULTS.get(t.action) if t.action else None
    if defs and (t.name or "") in set(defs.get("legacy_names") or []):
        return defs["name"]
    return t.name


def _task_to_dict(t: ScheduledTask, include_last_run_result: bool = False) -> dict:
    defs = HOUSEKEEPING_DEFAULTS.get(t.action) if t.action else None
    d = {
        "id": t.id,
        "name": _display_task_name(t),
        "prompt": t.prompt,
        "task_type": t.task_type or "llm",
        "action": t.action,
        "schedule": t.schedule,
        "scheduled_time": t.scheduled_time,
        "scheduled_day": t.scheduled_day,
        "scheduled_date": t.scheduled_date.isoformat() + "Z" if t.scheduled_date else None,
        "cron_expression": t.cron_expression,
        "timezone": getattr(t, "timezone", None),
        "trigger_type": t.trigger_type or "schedule",
        "trigger_event": t.trigger_event,
        "trigger_count": t.trigger_count,
        "trigger_counter": t.trigger_counter or 0,
        "next_run": t.next_run.isoformat() + "Z" if t.next_run else None,
        "last_run": t.last_run.isoformat() + "Z" if t.last_run else None,
        "status": t.status,
        "output_target": t.output_target,
        "session_id": t.session_id,
        "crew_member_id": getattr(t, "crew_member_id", None),
        "character_id": getattr(t, "character_id", None),
        "model": t.model,
        "endpoint_url": t.endpoint_url,
        "run_count": t.run_count or 0,
        "then_task_id": t.then_task_id,
        "notifications_enabled": bool(getattr(t, "notifications_enabled", True)),
        "webhook_token": t.webhook_token if (t.trigger_type or "schedule") == "webhook" else None,
        "webhook_pass_payload": bool(getattr(t, "webhook_pass_payload", False)),
        "precheck_command": getattr(t, "precheck_command", None),
        "created_at": t.created_at.isoformat() + "Z" if t.created_at else None,
        "updated_at": t.updated_at.isoformat() + "Z" if t.updated_at else None,
    }
    # Built-in housekeeping tasks (identified by their action) are flagged so
    # the UI can mark them and offer "revert to default" once altered.
    d["is_builtin"] = defs is not None
    if defs:
        default_names = {defs["name"], *set(defs.get("legacy_names") or [])}
        d["is_modified"] = (
            (t.name or "") not in default_names
            or (t.schedule or "") != (defs["schedule"] or "")
            or (t.scheduled_time or "") != (defs["scheduled_time"] or "")
            or (t.cron_expression or "") != (defs["cron_expression"] or "")
        )
    else:
        d["is_modified"] = False
    if include_last_run_result and t.runs:
        last = t.runs[0]  # ordered desc by started_at
        d["last_run_status"] = last.status
        d["last_run_result"] = (last.result or last.error or "")[:500]
    return d


def _run_to_dict(r: TaskRun) -> dict:
    return {
        "id": r.id,
        "task_id": r.task_id,
        "started_at": r.started_at.isoformat() + "Z" if r.started_at else None,
        "finished_at": r.finished_at.isoformat() + "Z" if r.finished_at else None,
        "status": r.status,
        "result": r.result,
        "error": r.error,
        "tokens_used": r.tokens_used,
        "model": r.model,
        "scheduled_for": (r.scheduled_for.isoformat() + "Z") if getattr(r, "scheduled_for", None) else None,
    }


def _run_research_id(task: ScheduledTask) -> str:
    if (task.task_type or "llm") == "research" and task.session_id:
        return task.session_id
    return ""


def _resolve_run_endpoint(db, task: ScheduledTask, run: TaskRun) -> str:
    """Best-effort endpoint URL for reopening a task run in chat."""
    if getattr(task, "endpoint_url", None):
        return task.endpoint_url or ""

    try:
        if getattr(task, "session_id", None):
            from core.database import Session as DbSession
            sess = db.query(DbSession).filter(DbSession.id == task.session_id).first()
            if sess and sess.endpoint_url:
                return sess.endpoint_url or ""
    except Exception:
        pass

    model = (getattr(run, "model", None) or getattr(task, "model", None) or "").strip()
    if not model:
        return ""

    try:
        from core.database import ModelEndpoint
        from src.auth_helpers import owner_filter
        from src.endpoint_resolver import _endpoint_enabled_models

        eps = owner_filter(
            db.query(ModelEndpoint).filter(ModelEndpoint.is_enabled == True),
            ModelEndpoint, getattr(task, "owner", None),
        ).all()
        for ep in eps:
            if model in _endpoint_enabled_models(ep):
                return ep.base_url or ""
    except Exception:
        pass
    return ""


async def _read_capped_body(request: Request, limit: int) -> bytes:
    """Read at most ``limit`` bytes of a request body; the rest is ignored."""
    chunks = []
    size = 0
    try:
        async for chunk in request.stream():
            if not chunk:
                continue
            room = limit - size
            if room <= 0:
                break
            chunk = chunk[:room]
            chunks.append(chunk)
            size += len(chunk)
            if size >= limit:
                break
    except Exception:
        logger.debug("webhook body read failed", exc_info=True)
    return b"".join(chunks)


def setup_task_routes(task_scheduler) -> APIRouter:
    router = APIRouter(prefix="/api/tasks", tags=["tasks"])

    def _owner(request: Request):
        from src.auth_helpers import is_delegated_credential
        if is_delegated_credential(request):
            raise HTTPException(403, "API tokens cannot access scheduled task routes")
        return get_current_user(request)

    def _notification_owner(request: Request):
        # With AUTH_ENABLED=false no request carries a user, so fall back to
        # the reserved local owner instead of rejecting every toast.
        return _owner(request) or storage_owner_for_request(request)

    async def _generate_task_name(prompt: str, owner: Optional[str] = None) -> str:
        """Use LLM to generate a short task name from the prompt."""
        try:
            from src.llm_core import llm_call_async
            from core.database import Session as DbSession
            db = SessionLocal()
            try:
                q = db.query(DbSession).filter(
                    DbSession.endpoint_url.isnot(None),
                    DbSession.model.isnot(None),
                )
                if owner:
                    q = q.filter(DbSession.owner == owner)
                recent = q.order_by(DbSession.created_at.desc()).first()
                if not recent:
                    return prompt[:50].strip()
                url, model = recent.endpoint_url, recent.model
                headers = recent.headers or {}
            finally:
                db.close()

            result = await llm_call_async(
                url=url, model=model,
                messages=[
                    {"role": "system", "content": "Generate a short title (3-5 words, no quotes) for this scheduled task. Reply with ONLY the title, nothing else."},
                    {"role": "user", "content": prompt[:500]},
                ],
                max_tokens=_CLASSIFY_MAX_TOKENS,
                headers=headers,
                timeout=quick_llm_timeout(_CLASSIFY_TIMEOUT_SECONDS, url),
                thinking_mode="off",
            )
            title = result.strip().strip('"\'').strip()
            return title[:60] if title else prompt[:50].strip()
        except Exception:
            first = prompt.split('\n')[0].split('.')[0].strip()
            return first[:50] if first else "Untitled Task"

    def _has_builtin_tasks(owner: str) -> bool:
        db = SessionLocal()
        try:
            return db.query(ScheduledTask.id).filter(
                ScheduledTask.owner == owner,
                ScheduledTask.task_type == "action",
                ScheduledTask.action.in_(list(HOUSEKEEPING_DEFAULTS.keys())),
            ).first() is not None
        finally:
            db.close()

    @router.get("")
    async def list_tasks(request: Request, status: Optional[str] = None,
                         include_last_run: bool = False):
        user = _owner(request)
        if user and not _has_builtin_tasks(user):
            # First visit by an account created since startup. Startup
            # reconciles every known owner; a read only fills in the defaults
            # a brand-new account has never had.
            await task_scheduler.ensure_defaults(user)
        db = SessionLocal()
        try:
            q = db.query(ScheduledTask)
            if user:
                q = q.filter(ScheduledTask.owner == user)
            if status:
                q = q.filter(ScheduledTask.status == status)
            tasks = q.order_by(ScheduledTask.created_at.desc()).all()
            return {"tasks": [_task_to_dict(t, include_last_run_result=include_last_run) for t in tasks]}
        finally:
            db.close()

    @router.get("/onboarding")
    async def get_tasks_onboarding(request: Request):
        user = _owner(request)
        prefs = _load_for_user(user) or {}
        return {
            "opened": bool(prefs.get("tasks_opened")),
            "enabled": bool(prefs.get("tasks_enabled")),
        }

    @router.post("/onboarding")
    async def update_tasks_onboarding(request: Request, body: dict):
        user = _owner(request)
        enable = bool(body.get("enabled"))
        # Onboarding owns only these keys. Writing them as a locked partial
        # update keeps a concurrent Settings save from being overwritten by
        # a stale copy of the whole record.
        onboarding_updates = {"tasks_opened": True}
        if enable:
            onboarding_updates["tasks_enabled"] = True
        prefs = await _update_off_loop(user, onboarding_updates)
        if user:
            await task_scheduler.ensure_defaults(user)

        resumed = 0
        if enable:
            db = SessionLocal()
            try:
                tasks = db.query(ScheduledTask).filter(
                    ScheduledTask.owner == user,
                    ScheduledTask.task_type == "action",
                    ScheduledTask.action.in_(list(HOUSEKEEPING_DEFAULTS.keys())),
                ).all()
                for task in tasks:
                    defs = HOUSEKEEPING_DEFAULTS.get(task.action or "")
                    if defs and defs.get("ship_paused"):
                        continue
                    if task.status == TASK_STATUS_ACTIVE:
                        continue
                    task.status = TASK_STATUS_ACTIVE
                    if (task.trigger_type or "schedule") == "schedule":
                        task.next_run = compute_next_run(
                            task.schedule,
                            task.scheduled_time,
                            task.scheduled_day,
                            task.scheduled_date,
                            cron_expression=task.cron_expression,
                            tz_name=_resolve_task_timezone(db, task),
                        )
                    resumed += 1
                db.commit()
            finally:
                db.close()
        return {"ok": True, "opened": True, "enabled": bool(prefs.get("tasks_enabled")), "resumed": resumed}

    # Actions that execute shell/SSH commands or cross into admin-only
    # Cookbook serving surfaces — restricted to admins.
    # Non-admin users cannot create tasks with these action types via the
    # API. See review CRIT-C.
    _ADMIN_ONLY_ACTIONS = ADMIN_ONLY_TASK_ACTIONS

    def _is_admin(user: str | None) -> bool:
        return owner_has_admin_task_privileges(user)

    def _require_admin_for_task_action(user: str | None, task_type: str | None, action: str | None) -> None:
        if is_admin_only_task_action(task_type, action) and not _is_admin(user):
            raise HTTPException(403, f"Action '{action}' requires admin privileges")

    def _precheck_fields(request, user: str | None, command: Optional[str]) -> tuple:
        """(command, sealed authority) for a pre-run check; (None, None) clears it."""
        from src import task_precheck
        try:
            normalized = task_precheck.normalize_command(command)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        if normalized is None:
            return None, None
        # Same policy as shell task actions: admins (or auth off) only.
        if not _is_admin(user):
            raise HTTPException(403, "Pre-run checks require admin privileges")
        sealed = task_precheck.seal(
            lambda prompt, task_type, action: _seal_request_task_authority(
                request, prompt, task_type, action, user),
            normalized,
        )
        return normalized, sealed

    def _validate_then_task_id(db, then_task_id: Optional[str], user: Optional[str], current_task_id: Optional[str] = None) -> Optional[str]:
        target_id = (then_task_id or "").strip()
        if not target_id:
            return None
        if current_task_id and target_id == current_task_id:
            raise HTTPException(400, "Task cannot chain to itself")
        q = db.query(ScheduledTask).filter(ScheduledTask.id == target_id)
        if user:
            q = q.filter(ScheduledTask.owner == user)
        target = q.first()
        if not target:
            raise HTTPException(404, "Chained task not found")
        return target.id

    @router.post("/schedule-preview")
    async def preview_schedule(request: Request, req: SchedulePreview):
        """Validate a schedule and list its next run times, without saving.

        Returns ``{"valid", "error", "next_runs", "timezone"}``; ``next_runs``
        are ISO UTC instants, at most ``MAX_PREVIEW_RUNS``.
        """
        _owner(request)
        try:
            task_tz = normalize_task_timezone(req.timezone)
        except ValueError:
            return {"valid": False, "error": "Unknown time zone", "next_runs": [], "timezone": None}
        if req.schedule not in ("once", "daily", "weekly", "monthly", "cron", "rrule"):
            return {"valid": False, "error": "Unknown schedule", "next_runs": [], "timezone": task_tz}
        problem = _schedule_rule_error(req.schedule, req.cron_expression)
        if problem:
            return {"valid": False, "error": problem, "next_runs": [], "timezone": task_tz}
        sched_date = None
        if req.schedule == "once":
            try:
                sched_date = datetime.fromisoformat(
                    (req.scheduled_date or "").replace("Z", "+00:00")).replace(tzinfo=None)
            except ValueError:
                return {"valid": False, "error": "Invalid scheduled_date format", "next_runs": [], "timezone": task_tz}
        count = max(1, min(int(req.count or 1), MAX_PREVIEW_RUNS))
        runs = []
        after = None
        for _ in range(count):
            nxt = compute_next_run(
                req.schedule, req.scheduled_time, req.scheduled_day, sched_date,
                after=after, cron_expression=req.cron_expression, tz_name=task_tz,
            )
            if nxt is None or (after is not None and nxt <= after):
                break
            runs.append(nxt.isoformat() + "Z")
            if req.schedule == "once":
                break
            after = nxt
        error = None
        if not runs:
            error = ("That time has already passed" if req.schedule == "once"
                     else "This schedule has no future runs")
        return {"valid": bool(runs), "error": error, "next_runs": runs, "timezone": task_tz}

    @router.post("")
    async def create_task(request: Request, req: TaskCreate):
        user = _owner(request)

        # Validate
        if req.task_type in ("llm", "research") and not req.prompt:
            raise HTTPException(400, "Prompt is required for LLM/research tasks")
        if req.task_type == "action" and not req.action:
            raise HTTPException(400, "Action name is required for action tasks")
        # Block shell-executing action types for non-admins. action_run_local
        # uses subprocess.run(shell=True) and ssh_command / run_script run
        # arbitrary commands.
        _require_admin_for_task_action(user, req.task_type, req.action)
        _require_person_for_default_changing_cookbook_serve(request, req.task_type, req.action, req.prompt)
        precheck_command, precheck_authority = _precheck_fields(request, user, req.precheck_command)
        if req.model:
            from src.model_policy import require_model_allowed_for_owner
            require_model_allowed_for_owner(
                user,
                req.model,
                auth_manager=getattr(getattr(request, "app", None), "state", None)
                and getattr(request.app.state, "auth_manager", None),
            )
        if req.trigger_type == "schedule" and not req.schedule:
            raise HTTPException(400, "Schedule is required for schedule-triggered tasks")
        if req.trigger_type == "schedule" and req.schedule == "cron" and not req.cron_expression:
            raise HTTPException(400, "Cron expression is required for cron schedule")
        if req.trigger_type == "schedule" and req.schedule == "cron" and req.cron_expression:
            if not is_valid_cron(req.cron_expression):
                raise HTTPException(400, "Invalid cron expression")
        if req.trigger_type == "schedule" and req.schedule == "rrule":
            rule_problem = rrule_error(req.cron_expression or "")
            if rule_problem:
                raise HTTPException(400, rule_problem)
        if req.trigger_type == "event" and not req.trigger_event:
            raise HTTPException(400, "Event name is required for event-triggered tasks")
        if req.trigger_type == "event" and not req.trigger_count:
            raise HTTPException(400, "Trigger count is required for event-triggered tasks")
        try:
            task_tz = normalize_task_timezone(req.timezone)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

        # Auto-generate name
        name = req.name
        if not name:
            if req.task_type == "action":
                from src.builtin_actions import BUILTIN_ACTION_INFO
                name = BUILTIN_ACTION_INFO.get(req.action, req.action or "Action Task")
            elif req.prompt:
                name = await _generate_task_name(req.prompt, owner=user)
            else:
                name = "Untitled Task"

        # Compute next_run for schedule-triggered tasks
        next_run = None
        sched_date = None
        if req.trigger_type == "schedule":
            if req.schedule == "once" and req.scheduled_date:
                try:
                    sched_date = datetime.fromisoformat(req.scheduled_date.replace("Z", "+00:00")).replace(tzinfo=None)
                except ValueError:
                    raise HTTPException(400, "Invalid scheduled_date format")
            next_run = compute_next_run(
                req.schedule, req.scheduled_time,
                req.scheduled_day, sched_date,
                cron_expression=req.cron_expression,
                tz_name=task_tz,
            )

        # Generate webhook token if needed
        webhook_token = None
        if req.trigger_type == "webhook":
            webhook_token = secrets.token_urlsafe(_WEBHOOK_TOKEN_BYTES)

        task_id = str(uuid.uuid4())
        db = SessionLocal()
        try:
            then_task_id = _validate_then_task_id(db, req.then_task_id, user)
            endpoint_url = None
            if req.endpoint_url:
                try:
                    endpoint_url = resolve_owner_registered_endpoint_url(db, req.endpoint_url, user)
                except ValueError as exc:
                    raise HTTPException(400, str(exc)) from exc
            notifications_enabled = (
                False if req.task_type == "action" and req.notifications_enabled is None
                else bool(req.notifications_enabled) if req.notifications_enabled is not None
                else True
            )
            # Validate chained task belongs to same owner
            if req.then_task_id:
                chain_target = db.query(ScheduledTask).filter(
                    ScheduledTask.id == req.then_task_id
                ).first()
                if not chain_target:
                    raise HTTPException(400, "Chained task not found")
                if chain_target.owner != user:
                    raise HTTPException(403, "Cannot chain to another user's task")
            task = ScheduledTask(
                id=task_id,
                owner=user,
                name=name,
                prompt=req.prompt,
                request_authority_json=await read_request(
                    _seal_request_task_authority,
                    request, req.prompt, req.task_type, req.action, user),
                task_type=req.task_type,
                action=req.action,
                schedule=req.schedule,
                scheduled_time=req.scheduled_time,
                scheduled_day=req.scheduled_day,
                scheduled_date=sched_date,
                cron_expression=req.cron_expression,
                timezone=task_tz,
                trigger_type=req.trigger_type,
                trigger_event=req.trigger_event,
                trigger_count=req.trigger_count,
                trigger_counter=0,
                next_run=next_run,
                status=TASK_STATUS_ACTIVE if (req.trigger_type in ("event", "webhook") or next_run) else TASK_STATUS_COMPLETED,
                output_target=req.output_target,
                model=req.model or None,
                endpoint_url=endpoint_url,
                then_task_id=then_task_id,
                webhook_token=webhook_token,
                notifications_enabled=notifications_enabled,
                character_id=(req.character_id or None),
                webhook_pass_payload=bool(req.webhook_pass_payload),
                precheck_command=precheck_command,
                precheck_authority_json=precheck_authority,
            )
            db.add(task)
            db.commit()
            db.refresh(task)
            return _task_to_dict(task)
        finally:
            db.close()

    def _sync_cookbook_task_calendar(task: ScheduledTask, event_body: dict) -> dict:
        import httpx
        from core.middleware import INTERNAL_TOOL_HEADER, INTERNAL_TOOL_TOKEN
        from services.cookbook.schedule import mirror_cookbook_event_idempotent

        headers = {INTERNAL_TOOL_HEADER: INTERNAL_TOOL_TOKEN}
        if task.owner:
            headers["X-Odysseus-Owner"] = task.owner

        existing_uid = ""
        existing_cal = ""
        if task.prompt:
            try:
                cfg = json.loads(task.prompt)
                if isinstance(cfg, dict):
                    existing_uid = str(cfg.get("cookbook_event_uid") or "").strip()
                    existing_cal = str(cfg.get("cookbook_event_calendar") or "").strip()
            except Exception:
                pass

        with httpx.Client(timeout=_HTTP_TIMEOUT_SECONDS) as client:
            def _list_calendars():
                r = client.get(f"{internal_api_base()}/api/calendar/calendars", headers=headers)
                if r.status_code >= 400:
                    raise RuntimeError(f"List calendars failed (HTTP {r.status_code})")
                return (r.json() or {}).get("calendars", [])

            def _create_calendar(cal_name: str, color: str):
                r = client.post(
                    f"{internal_api_base()}/api/calendar/calendars",
                    params={"name": cal_name, "color": color},
                    headers=headers,
                )
                if r.status_code >= 400:
                    raise RuntimeError(f"Create calendar failed (HTTP {r.status_code})")
                return r.json() or {}

            def _list_events(cal_href: str):
                from datetime import datetime as _dt, timedelta as _td, timezone as _tz
                now = _dt.now(_tz.utc)
                r = client.get(
                    f"{internal_api_base()}/api/calendar/events",
                    params={
                        "start": (now - _td(days=_CALENDAR_LOOKBACK_DAYS)).isoformat(),
                        "end": (now + _td(days=_CALENDAR_LOOKAHEAD_DAYS)).isoformat(),
                        "calendar": cal_href,
                    },
                    headers=headers,
                )
                if r.status_code >= 400:
                    raise RuntimeError(f"List events failed (HTTP {r.status_code})")
                return (r.json() or {}).get("events", [])

            def _create_event(payload: dict):
                r = client.post(
                    f"{internal_api_base()}/api/calendar/events",
                    json=payload,
                    headers=headers,
                )
                if r.status_code >= 400:
                    raise RuntimeError(f"Create event failed (HTTP {r.status_code})")
                return r.json() or {}

            return mirror_cookbook_event_idempotent(
                task_id=task.id,
                event_body=event_body,
                existing_event_uid=existing_uid,
                existing_calendar_href=existing_cal,
                list_calendars=_list_calendars,
                create_calendar=_create_calendar,
                list_events=_list_events,
                create_event=_create_event,
            )

    def _store_calendar_link(db, task: ScheduledTask, event_uid: str, calendar_href: str) -> None:
        cfg = {}
        if task.prompt:
            try:
                parsed = json.loads(task.prompt)
                if isinstance(parsed, dict):
                    cfg = parsed
            except Exception:
                cfg = {}
        cfg["cookbook_event_uid"] = event_uid
        cfg["cookbook_event_calendar"] = calendar_href or ""
        task.prompt = json.dumps(cfg)
        db.commit()
        db.refresh(task)

    @router.post("/cookbook-schedule")
    async def create_cookbook_schedule(request: Request, req: CookbookScheduleCreate):
        """Create a cookbook_serve task from a single local-time schedule spec.

        Optionally derives and mirrors a matching calendar event on the server,
        stores the event ID on the task, and reports partial failure cleanly
        without rolling back the saved task.
        """
        from services.cookbook.schedule import build_cookbook_schedule_spec

        user = _owner(request)
        _require_admin_for_task_action(user, "action", "cookbook_serve")
        try:
            spec = build_cookbook_schedule_spec(
                preset=req.preset,
                repo_id=req.repo_id,
                host=req.host,
                start_time=req.start_time,
                end_time=req.end_time,
                days=req.days,
                tz_name=req.timezone,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

        prompt_json = spec.prompt_json()
        _require_person_for_default_changing_cookbook_serve(request, "action", "cookbook_serve", prompt_json)
        task_id = str(uuid.uuid4())
        authority = await read_request(
            _seal_request_task_authority,
            request, prompt_json, "action", "cookbook_serve", user,
        )
        db = SessionLocal()
        try:
            task = ScheduledTask(
                id=task_id,
                owner=user,
                name=spec.name,
                prompt=prompt_json,
                request_authority_json=authority,
                task_type="action",
                action="cookbook_serve",
                schedule=spec.schedule,
                scheduled_time=spec.scheduled_time,
                scheduled_day=spec.scheduled_day,
                scheduled_date=None,
                cron_expression=spec.cron_expression,
                timezone=spec.timezone,
                trigger_type="schedule",
                trigger_counter=0,
                next_run=spec.next_run,
                status=TASK_STATUS_ACTIVE if spec.next_run else TASK_STATUS_COMPLETED,
                output_target="session",
                notifications_enabled=False,
            )
            db.add(task)
            db.commit()
            db.refresh(task)

            calendar_result: dict = {
                "requested": bool(req.mirror_to_calendar),
                "status": "skipped",
                "event_uid": None,
                "calendar_href": None,
                "error": None,
            }
            if req.mirror_to_calendar:
                event_body = spec.calendar_event_body(task.id)
                if event_body is None:
                    calendar_result = {
                        "requested": True,
                        "status": "failed",
                        "event_uid": None,
                        "calendar_href": None,
                        "error": "Schedule has no upcoming run to anchor a calendar event",
                    }
                else:
                    calendar_result = await provider_wait(
                        _sync_cookbook_task_calendar, task, event_body,
                    )
                    if calendar_result.get("event_uid") and calendar_result.get("status") in ("created", "existing"):
                        _store_calendar_link(
                            db, task,
                            str(calendar_result["event_uid"]),
                            str(calendar_result.get("calendar_href") or ""),
                        )

            task_dict = _task_to_dict(task)
            return {
                **task_dict,
                "task": task_dict,
                "calendar": calendar_result,
            }
        finally:
            db.close()

    @router.post("/{task_id}/sync-calendar")
    async def sync_cookbook_task_calendar(request: Request, task_id: str):
        """Idempotently mirror an existing cookbook_serve task to the Cookbook calendar."""
        from services.cookbook.schedule import calendar_event_body_from_task

        user = _owner(request)
        db = SessionLocal()
        try:
            task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
            if not task:
                raise HTTPException(404, "Task not found")
            if task.owner != user:
                raise HTTPException(403, "Forbidden")
            if task.task_type != "action" or task.action != "cookbook_serve":
                raise HTTPException(400, "Only cookbook_serve tasks can be mirrored to the Cookbook calendar")

            event_body = calendar_event_body_from_task(
                task.id,
                task.name or "Serve: model",
                task.prompt,
                schedule=task.schedule or "",
                scheduled_time=task.scheduled_time,
                scheduled_day=task.scheduled_day,
                cron_expression=task.cron_expression,
                tz_name=task.timezone,
                next_run=task.next_run,
            )
            calendar_result = await provider_wait(
                _sync_cookbook_task_calendar, task, event_body,
            )
            if calendar_result.get("event_uid") and calendar_result.get("status") in ("created", "existing"):
                _store_calendar_link(
                    db, task,
                    str(calendar_result["event_uid"]),
                    str(calendar_result.get("calendar_href") or ""),
                )
            task_dict = _task_to_dict(task)
            return {
                **task_dict,
                "task": task_dict,
                "calendar": calendar_result,
            }
        finally:
            db.close()

    @router.get("/notifications")
    async def get_notifications(request: Request):
        """Return and clear pending task-run notifications for the
        current user. Anonymous callers get nothing (prevents
        cross-tenant drain — see review CRIT-B)."""
        user = _notification_owner(request)
        if not user:
            return {"notifications": []}
        notes = task_scheduler.pop_notifications(owner=user)
        return {"notifications": notes}

    @router.get("/notification-logs")
    async def get_notification_logs(request: Request, limit: int = _NOTIFICATION_LOGS_DEFAULT_LIMIT):
        """Return persisted task notifications without consuming them."""
        user = _notification_owner(request)
        if not user:
            return {"notifications": []}
        limit = max(1, min(int(limit or _NOTIFICATION_LOGS_DEFAULT_LIMIT), _NOTIFICATION_LOGS_MAX_LIMIT))
        db = SessionLocal()
        try:
            rows = (db.query(NotificationLog)
                    .filter(NotificationLog.owner == user)
                    .order_by(NotificationLog.timestamp.desc())
                    .limit(limit)
                    .all())
            return {"notifications": [
                {
                    "id": row.id,
                    "task_name": row.task_name,
                    "task_id": row.task_id,
                    "status": row.status,
                    "body": row.body,
                    "timestamp": row.timestamp.isoformat() + "Z" if row.timestamp else None,
                }
                for row in rows
            ]}
        finally:
            db.close()

    @router.post("/notification-logs")
    async def create_notification_log(request: Request):
        """Persist an in-app toast so Settings can show notification history."""
        user = _notification_owner(request)
        if not user:
            raise HTTPException(401, "Authentication required")
        body = await request.json()
        message = str(body.get("body") or "").strip()[:2000]
        if not message:
            raise HTTPException(400, "Notification body required")
        row = NotificationLog(
            id=str(uuid.uuid4()), owner=user,
            task_name=str(body.get("title") or "Odysseus")[:200],
            status=TASK_RUN_STATUS_ERROR if body.get("status") == TASK_RUN_STATUS_ERROR else TASK_RUN_STATUS_SUCCESS,
            body=message,
        )
        db = SessionLocal()
        try:
            db.add(row); db.commit()
            return {"success": True}
        finally:
            db.close()

    @router.post("/{task_id}/clear-cache")
    async def clear_task_cache(request: Request, task_id: str):
        """Clear derived cache for one built-in task."""
        user = _owner(request)
        db = SessionLocal()
        try:
            task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
            if not task:
                raise HTTPException(404, "Task not found")
            if user and task.owner != user:
                raise HTTPException(403, "Access denied")
            action = task.action or ""
        finally:
            db.close()

        cache_tables = {
            "summarize_emails": ("email_summaries",),
            "draft_email_replies": ("email_ai_replies",),
            "email_auto_translate": ("email_translations",),
            "extract_email_events": ("email_calendar_extractions",),
            "learn_sender_signatures": ("sender_signatures",),
            "check_email_urgency": ("email_tags", "email_urgency_alerts"),
        }
        tables = cache_tables.get(action)
        if not tables:
            raise HTTPException(400, "This task has no clearable cache")

        import sqlite3
        from pathlib import Path
        from routes.email_helpers import SCHEDULED_DB, OWNER_SCOPED_EMAIL_CACHE_TABLES, _email_cache_owner_clause

        cleared = {}
        conn = sqlite3.connect(SCHEDULED_DB)
        try:
            for table in tables:
                try:
                    if table == "email_calendar_extractions":
                        # Settlements represent side effects, not disposable
                        # inference cache. Clearing them would replay effects.
                        owner_clause, owner_params = _email_cache_owner_clause(user) if user else ("1=1", ())
                        before = conn.execute(
                            f"SELECT COUNT(*) FROM email_calendar_extractions "
                            f"WHERE ({owner_clause}) AND settlement_json IS NULL",
                            owner_params,
                        ).fetchone()[0]
                        conn.execute(
                            f"DELETE FROM email_calendar_extractions "
                            f"WHERE ({owner_clause}) AND settlement_json IS NULL",
                            owner_params,
                        )
                    elif table == "email_tags" and user:
                        before = conn.execute(
                            "SELECT COUNT(*) FROM email_tags WHERE owner = ? OR owner = ''",
                            (user,),
                        ).fetchone()[0]
                        conn.execute("DELETE FROM email_tags WHERE owner = ? OR owner = ''", (user,))
                    elif table in OWNER_SCOPED_EMAIL_CACHE_TABLES and user:
                        owner_clause, owner_params = _email_cache_owner_clause(user)
                        before = conn.execute(
                            f"SELECT COUNT(*) FROM {table} WHERE {owner_clause}",
                            owner_params,
                        ).fetchone()[0]
                        conn.execute(f"DELETE FROM {table} WHERE {owner_clause}", owner_params)
                    else:
                        before = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                        conn.execute(f"DELETE FROM {table}")
                    cleared[table] = int(before or 0)
                except sqlite3.OperationalError:
                    cleared[table] = 0
            conn.commit()
        finally:
            conn.close()

        removed_files = 0
        if action == "check_email_urgency":
            cache_dir = Path(EMAIL_URGENCY_CACHE_DIR)
            if cache_dir.exists():
                for child in cache_dir.glob("*.json"):
                    try:
                        child.unlink()
                        removed_files += 1
                    except Exception:
                        pass
            owner_slug = "".join(c if (c.isalnum() or c in "-_.@") else "_" for c in (user or "default"))
            for state_path in [Path(DATA_DIR) / f"email_urgency_state_{owner_slug}.json"]:
                try:
                    if state_path.exists():
                        state_path.unlink()
                        removed_files += 1
                except Exception:
                    pass

        return {"ok": True, "action": action, "cleared": cleared, "files": removed_files}

    @router.get("/{task_id}")
    async def get_task(request: Request, task_id: str):
        user = _owner(request)
        db = SessionLocal()
        try:
            task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
            if not task:
                raise HTTPException(404, "Task not found")
            if user and task.owner != user:
                raise HTTPException(403, "Access denied")
            return _task_to_dict(task)
        finally:
            db.close()

    @router.put("/{task_id}")
    async def update_task(request: Request, task_id: str, req: TaskUpdate):
        user = _owner(request)
        db = SessionLocal()
        try:
            task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
            if not task:
                raise HTTPException(404, "Task not found")
            if user and task.owner != user:
                raise HTTPException(403, "Access denied")

            next_task_type = req.task_type if req.task_type is not None else task.task_type
            next_action = req.action if req.action is not None else task.action
            next_prompt = req.prompt if req.prompt is not None else task.prompt
            _require_admin_for_task_action(user, next_task_type, next_action)
            _require_person_for_default_changing_cookbook_serve(
                request, next_task_type, next_action, next_prompt
            )

            if req.name is not None:
                task.name = req.name
            if req.prompt is not None:
                task.prompt = req.prompt
            if req.task_type is not None:
                task.task_type = req.task_type
            if req.action is not None:
                task.action = req.action
            if any(value is not None for value in (req.prompt, req.task_type, req.action)):
                task.request_authority_json = await read_request(
                    _seal_request_task_authority,
                    request, task.prompt, task.task_type, task.action, user)
            if req.precheck_command is not None:
                task.precheck_command, task.precheck_authority_json = _precheck_fields(
                    request, user, req.precheck_command)
            if req.webhook_pass_payload is not None:
                task.webhook_pass_payload = bool(req.webhook_pass_payload)
            if req.output_target is not None:
                task.output_target = req.output_target
            if req.model is not None:
                if req.model:
                    from src.model_policy import require_model_allowed_for_owner
                    require_model_allowed_for_owner(
                        user,
                        req.model,
                        auth_manager=getattr(getattr(request, "app", None), "state", None)
                        and getattr(request.app.state, "auth_manager", None),
                    )
                task.model = req.model or None
            if req.endpoint_url is not None:
                try:
                    # An empty override restores the existing default-model workflow.
                    task.endpoint_url = (
                        resolve_owner_registered_endpoint_url(db, req.endpoint_url, user)
                        if req.endpoint_url else None
                    )
                except ValueError as exc:
                    raise HTTPException(400, str(exc)) from exc
            if req.trigger_type is not None:
                # Generate webhook token when switching to webhook trigger
                if req.trigger_type == "webhook" and not task.webhook_token:
                    task.webhook_token = secrets.token_urlsafe(_WEBHOOK_TOKEN_BYTES)
                task.trigger_type = req.trigger_type
            if req.trigger_event is not None:
                task.trigger_event = req.trigger_event
            if req.trigger_count is not None:
                task.trigger_count = req.trigger_count
            if req.then_task_id is not None:
                task.then_task_id = _validate_then_task_id(db, req.then_task_id, user, current_task_id=task.id)
            if req.notifications_enabled is not None:
                task.notifications_enabled = bool(req.notifications_enabled)
            if req.character_id is not None:
                # Empty string clears the persona; non-empty stores the id.
                task.character_id = req.character_id or None
            if req.cron_expression is not None:
                next_schedule = req.schedule if req.schedule is not None else task.schedule
                if req.cron_expression or next_schedule == "rrule":
                    if next_schedule == "rrule":
                        rule_problem = rrule_error(req.cron_expression)
                        if rule_problem:
                            raise HTTPException(400, rule_problem)
                    elif not is_valid_cron(req.cron_expression):
                        raise HTTPException(400, "Invalid cron expression")
                task.cron_expression = req.cron_expression or None
            elif req.schedule == "rrule" and rrule_error(task.cron_expression or ""):
                raise HTTPException(400, "A recurrence rule is required for an rrule schedule")

            # Recompute next_run if schedule changed
            schedule_changed = False
            if req.schedule is not None:
                task.schedule = req.schedule
                schedule_changed = True
            if req.scheduled_time is not None:
                task.scheduled_time = req.scheduled_time
                schedule_changed = True
            if req.scheduled_day is not None:
                task.scheduled_day = req.scheduled_day
                schedule_changed = True
            if req.scheduled_date is not None:
                try:
                    task.scheduled_date = datetime.fromisoformat(
                        req.scheduled_date.replace("Z", "+00:00")
                    ).replace(tzinfo=None)
                except ValueError:
                    raise HTTPException(400, "Invalid scheduled_date format")
                schedule_changed = True

            if req.cron_expression is not None:
                schedule_changed = True
            # Omitting timezone keeps the task's current zone (NULL stays
            # legacy UTC); sending it, even as "", replaces it.
            if "timezone" in req.model_fields_set:
                try:
                    task.timezone = normalize_task_timezone(req.timezone)
                except ValueError as exc:
                    raise HTTPException(400, str(exc)) from exc
                schedule_changed = True

            if schedule_changed and task.status == TASK_STATUS_ACTIVE and (task.trigger_type or "schedule") == "schedule":
                task.next_run = compute_next_run(
                    task.schedule, task.scheduled_time,
                    task.scheduled_day, task.scheduled_date,
                    cron_expression=task.cron_expression,
                    tz_name=_resolve_task_timezone(db, task),
                )

            db.commit()
            db.refresh(task)
            return _task_to_dict(task)
        finally:
            db.close()

    @router.delete("/{task_id}")
    async def delete_task(request: Request, task_id: str):
        user = _owner(request)
        db = SessionLocal()
        try:
            task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
            if not task:
                raise HTTPException(404, "Task not found")
            if user and task.owner != user:
                raise HTTPException(403, "Access denied")
            # Cascade: cookbook_serve tasks may have a linked calendar
            # event (created via the "Create event in calendar" toggle
            # in the schedule modal). If so, delete the calendar event
            # too so the calendar doesn't end up holding a phantom event
            # for a task that no longer exists.
            # It calls this server's own calendar API, so the event loop must
            # stay free to answer it.
            await provider_wait(_maybe_cascade_calendar_event, task)
            db.delete(task)
            db.commit()
            return {"ok": True}
        finally:
            db.close()

    @router.post("/{task_id}/pause")
    async def pause_task(request: Request, task_id: str):
        user = _owner(request)
        db = SessionLocal()
        try:
            task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
            if not task:
                raise HTTPException(404, "Task not found")
            if user and task.owner != user:
                raise HTTPException(403, "Access denied")
            task.status = TASK_STATUS_PAUSED
            db.commit()
            return {"ok": True, "status": TASK_STATUS_PAUSED}
        finally:
            db.close()

    @router.post("/{task_id}/resume")
    async def resume_task(request: Request, task_id: str):
        user = _owner(request)
        db = SessionLocal()
        try:
            task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
            if not task:
                raise HTTPException(404, "Task not found")
            if user and task.owner != user:
                raise HTTPException(403, "Access denied")
            _require_admin_for_task_action(user, task.task_type, task.action)
            task.status = TASK_STATUS_ACTIVE
            if (task.trigger_type or "schedule") == "schedule":
                task.next_run = compute_next_run(
                    task.schedule, task.scheduled_time,
                    task.scheduled_day, task.scheduled_date,
                    cron_expression=task.cron_expression,
                    tz_name=_resolve_task_timezone(db, task),
                )
            db.commit()
            return {"ok": True, "status": TASK_STATUS_ACTIVE, "next_run": task.next_run.isoformat() + "Z" if task.next_run else None}
        finally:
            db.close()

    @router.post("/{task_id}/revert")
    async def revert_task(request: Request, task_id: str):
        """Reset a built-in (housekeeping) task to its default config."""
        user = _owner(request)
        db = SessionLocal()
        try:
            task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
            if not task:
                raise HTTPException(404, "Task not found")
            if user and task.owner != user:
                raise HTTPException(403, "Access denied")
            defs = HOUSEKEEPING_DEFAULTS.get(task.action) if task.action else None
            if not defs:
                raise HTTPException(400, "Not a built-in task")
            task.name = defs["name"]
            task.schedule = defs["schedule"]
            task.scheduled_time = defs["scheduled_time"]
            task.scheduled_day = None
            task.scheduled_date = None
            task.cron_expression = defs["cron_expression"]
            task.timezone = None  # built-in defaults are UTC
            task.trigger_type = defs.get("trigger_type", "schedule")
            task.trigger_event = defs.get("trigger_event")
            task.trigger_count = defs.get("trigger_count")
            task.trigger_counter = 0
            task.prompt = None
            task.model = None
            task.endpoint_url = None
            task.status = TASK_STATUS_PAUSED if defs.get("ship_paused") else TASK_STATUS_ACTIVE
            task.next_run = None
            if task.trigger_type == "schedule":
                task.next_run = compute_next_run(
                    defs["schedule"], defs["scheduled_time"], None, None,
                    cron_expression=defs["cron_expression"],
                )
            db.commit()
            db.refresh(task)
            return {"ok": True, "task": _task_to_dict(task)}
        finally:
            db.close()

    @router.post("/{task_id}/run")
    async def run_task_now(request: Request, task_id: str, force: bool = False):
        user = _owner(request)
        db = SessionLocal()
        try:
            task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
            if not task:
                raise HTTPException(404, "Task not found")
            if user and task.owner != user:
                raise HTTPException(403, "Access denied")
            _require_admin_for_task_action(user, task.task_type, task.action)
        finally:
            db.close()
        started = await task_scheduler.run_task_now(task_id, force=force)
        if not started:
            raise HTTPException(409, "Task is already running")
        return {"ok": True, "message": "Task triggered" + (" in parallel" if force else "")}

    @router.post("/{task_id}/stop")
    async def stop_task_now(request: Request, task_id: str):
        user = _owner(request)
        db = SessionLocal()
        try:
            task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
            if not task:
                raise HTTPException(404, "Task not found")
            if user and task.owner != user:
                raise HTTPException(403, "Access denied")
        finally:
            db.close()
        stopped = await task_scheduler.stop_task(task_id)
        if not stopped:
            raise HTTPException(404, "Task is not running")
        return {"ok": True, "message": "Task stopped"}

    @router.get("/runs/recent")
    async def list_recent_runs(request: Request, limit: int = _RECENT_RUNS_LIMIT, max_result_chars: int = _RECENT_RUNS_RESULT_CHARS):
        """Recent task runs across ALL tasks for this owner. Drives the Activity view."""
        user = _owner(request)
        limit = max(1, min(limit, 200))
        max_result_chars = max(_MIN_RESULT_CHARS, min(max_result_chars, _MAX_RESULT_CHARS))
        db = SessionLocal()
        try:
            q = db.query(TaskRun, ScheduledTask).join(
                ScheduledTask, TaskRun.task_id == ScheduledTask.id
            )
            if user:
                # Strict owner scope — was previously OR'ing in `owner IS NULL`
                # rows for "legacy single-user" back-compat, but that leaks any
                # legacy/migrated task's full result text to every authenticated
                # user. _migrate_assign_legacy_owner runs on startup to claim
                # legacy rows for the admin, so the OR-NULL path is no longer
                # needed for any sane deploy.
                q = q.filter(ScheduledTask.owner == user)
            # Pull a little extra before de-duping. When auth is bypassed on a
            # local browser session, legacy/default tasks from multiple owners
            # can be visible together; the built-in urgent-email scanner then
            # produces several identical "no email accounts configured" rows in
            # the same minute. Keep the task records intact, but collapse those
            # duplicate Activity rows for display.
            rows = q.order_by(TaskRun.started_at.desc()).limit(limit * _RUN_SCAN_MULTIPLIER).all()
            deduped = []
            seen_urgency_rows = set()
            for r, t in rows:
                if (t.action or "") == "check_email_urgency":
                    ts = r.started_at.replace(second=0, microsecond=0) if r.started_at else None
                    text = (r.result or r.error or "").strip()
                    key = (ts, r.status or "", text)
                    if key in seen_urgency_rows:
                        continue
                    seen_urgency_rows.add(key)
                deduped.append((r, t))
                if len(deduped) >= limit:
                    break

            def _clip_run(r: TaskRun) -> dict:
                d = _run_to_dict(r)
                for key in ("result", "error"):
                    val = d.get(key)
                    if isinstance(val, str) and len(val) > max_result_chars:
                        d[key] = val[:max_result_chars].rstrip() + "\n\n[Activity preview truncated]"
                return d

            return {
                "has_more": len(rows) > len(deduped),
                "runs": [
                    {
                        **_clip_run(r),
                        "task_name": _display_task_name(t),
                        "task_type": t.task_type or "llm",
                        "action": t.action,
                        # Model + endpoint the task ran on, so the Activity
                        # view's "Open in chat" can reuse the same model.
                        "model": r.model or t.model or "",
                        "endpoint_url": _resolve_run_endpoint(db, t, r),
                        "session_id": t.session_id or "",
                        "research_id": _run_research_id(t),
                        # Where the task delivered its result — the Activity tab
                        # uses this to filter notification rows in/out.
                        "output_target": t.output_target or "session",
                    }
                    for r, t in deduped
                ]
            }
        finally:
            db.close()

    @router.get("/{task_id}/runs")
    async def list_runs(request: Request, task_id: str, limit: int = _RUNS_PAGE_SIZE, offset: int = 0):
        user = _owner(request)
        db = SessionLocal()
        try:
            task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
            if not task:
                raise HTTPException(404, "Task not found")
            if user and task.owner != user:
                raise HTTPException(403, "Access denied")
            runs = db.query(TaskRun).filter(TaskRun.task_id == task_id)\
                .order_by(TaskRun.started_at.desc())\
                .offset(offset).limit(limit).all()
            total = db.query(TaskRun).filter(TaskRun.task_id == task_id).count()
            return {"runs": [_run_to_dict(r) for r in runs], "total": total}
        finally:
            db.close()

    @router.get("/meta/output-targets")
    async def list_output_targets(request: Request):
        """List available output targets — only delivery/send tools, not all MCP tools."""
        from src.mcp_manager import McpManager
        from src.tool_security import owner_is_admin_or_single_user

        may_use_external = owner_is_admin_or_single_user(_owner(request))
        targets = [
            {"value": "session", "label": "Session", "description": "Save result to a chat session"},
            {"value": "notification", "label": "Notification", "description": "Push a browser notification with the result (also saved to the session for history)"},
            {"value": "email", "label": "Email me", "description": "Send result through your configured SMTP account, once you approve it"},
        ]
        # Only include tools whose NAME clearly indicates an outbound delivery
        # action — match by verb in the tool name, not by any mention of "email"
        # in the description (which falsely picked up search_email, list_email,
        # etc.). Also exclude read/search/list tools whose names happen to start
        # with a delivery verb.
        _DELIVERY_VERBS = ("send", "notify", "post", "publish", "draft", "dispatch", "deliver")
        _NON_DELIVERY = (
            "search", "list", "get", "find", "read", "fetch", "view",
            "tag", "label", "move", "archive", "delete", "mark", "schedule",
        )
        try:
            from src.agent_runtime.authority import is_internal_tool_request
            from src.auth_helpers import effective_user
            from src.tool_permissions import denied_tools
            from src.tool_utils import get_mcp_manager
            mcp = get_mcp_manager()
            if mcp:
                denied = (
                    denied_tools(effective_user(request) or "", mcp)
                    if is_internal_tool_request(request)
                    else {}
                )
                for tool in mcp.get_all_tools():
                    name_lower = tool.get("name", "").lower()
                    if any(x in name_lower for x in _NON_DELIVERY):
                        continue
                    if not any(v in name_lower for v in _DELIVERY_VERBS):
                        continue
                    if not may_use_external and not McpManager.is_builtin(tool["server_id"]):
                        continue
                    if tool["name"] in denied.get(tool["server_id"], ()):
                        continue
                    targets.append({
                        "value": tool["qualified_name"],
                        "label": f"{tool['server_name']} → {tool['name']}",
                        "description": tool.get("description", ""),
                    })
        except Exception:
            pass
        return {"targets": targets}

    @router.get("/meta/actions")
    async def list_actions(request: Request):
        """List available built-in actions."""
        user = _owner(request)
        from src.builtin_actions import BUILTIN_ACTION_INFO
        return {"actions": [
            {"name": name, "description": desc}
            for name, desc in BUILTIN_ACTION_INFO.items()
            if name not in _ADMIN_ONLY_ACTIONS or _is_admin(user)
        ]}

    @router.get("/meta/events")
    async def list_events(request: Request):
        """List available event triggers."""
        _owner(request)
        return {"events": [
            {"name": "session_created", "description": "Fires when a new chat session is created"},
            {"name": "message_sent", "description": "Fires when a user sends a message"},
            {"name": "document_created", "description": "Fires when a document is created"},
            {"name": "memory_added", "description": "Fires when a memory is added"},
            {"name": "research_completed", "description": "Fires when a research report completes"},
            {"name": "email_received", "description": "Fires when new inbox mail is observed"},
            {"name": "skill_added", "description": "Fires when a new skill is created"},
        ]}

    @router.post("/{task_id}/webhook/{token}")
    async def webhook_trigger(task_id: str, token: str, request: Request = None):
        """Unauthenticated endpoint — the token IS the auth.

        200 when the run starts now. When the task is already running the
        trigger is queued and the answer is 202 {queued: true, position}
        (this used to be a 409 that lost the event). A repeat delivery within
        the debounce window answers 200 {duplicate: true}. 409 remains only
        when queueing is turned off (task_webhook_queue_max = 0).

        The body is read (size-capped) to dedupe deliveries. When the task
        has webhook_pass_payload on, it is also passed to the run as
        untrusted data (capped at task_webhook_payload_max_chars)."""
        db = SessionLocal()
        try:
            task = db.query(ScheduledTask).filter(
                ScheduledTask.id == task_id,
                ScheduledTask.webhook_token == token,
                ScheduledTask.status == TASK_STATUS_ACTIVE,
            ).first()
            if not task:
                raise HTTPException(404, "Not found")
            pass_payload = bool(getattr(task, "webhook_pass_payload", False))
            if (
                is_admin_only_task_action(task.task_type, task.action)
                and not owner_has_admin_task_privileges(task.owner)
            ):
                task.status = TASK_STATUS_PAUSED
                task.next_run = None
                db.commit()
                raise HTTPException(403, f"Action '{task.action}' requires admin privileges")
        finally:
            db.close()
        from fastapi.responses import JSONResponse
        from src import task_webhook_queue as wq

        if request is not None:
            body = await _read_capped_body(request, wq.MAX_BODY_BYTES)
            headers = request.headers
        else:  # direct calls (tests, internal callers)
            body, headers = b"", {}
        payload = wq.payload_text(body) if pass_payload else None
        if payload:
            offer = await task_scheduler.trigger_from_webhook(
                task_id, wq.dedupe_key(headers, body), payload=payload)
        else:
            offer = await task_scheduler.trigger_from_webhook(
                task_id, wq.dedupe_key(headers, body))
        if offer.status == wq.BUSY:
            raise HTTPException(409, "Task is already running")
        if offer.status == wq.DUPLICATE:
            return {
                "ok": True,
                "duplicate": True,
                "queued": offer.position > 0,
                "position": offer.position,
                "message": "Duplicate webhook delivery ignored",
            }
        if offer.status == wq.QUEUED:
            return JSONResponse(status_code=202, content={
                "ok": True,
                "queued": True,
                "position": offer.position,
                "message": "Task is running; trigger queued",
            })
        return {"ok": True, "message": "Task triggered via webhook"}

    @router.post("/{task_id}/webhook-regenerate", dependencies=[Depends(person_only)])
    async def regenerate_webhook(request: Request, task_id: str):
        user = _owner(request)
        db = SessionLocal()
        try:
            task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
            if not task:
                raise HTTPException(404, "Task not found")
            if user and task.owner != user:
                raise HTTPException(403, "Access denied")
            task.webhook_token = secrets.token_urlsafe(_WEBHOOK_TOKEN_BYTES)
            db.commit()
            return {"ok": True, "webhook_token": task.webhook_token}
        finally:
            db.close()

    # --- PARSE NATURAL LANGUAGE → TASK DRAFT (AI) ---
    @router.post("/parse")
    async def parse_task(request: Request) -> Dict[str, Any]:
        """Turn a free-form description ("every weekday at 7am research the top
        AI news and summarize it") into a structured task draft the frontend
        can pre-fill the form with. Returns a draft only — the user reviews and
        saves it, so a misread schedule never goes live unreviewed."""
        from src.endpoint_resolver import resolve_endpoint
        from src.llm_core import llm_call_async
        from src.text_helpers import strip_think as _strip_think
        import json as _json, re as _re
        from datetime import datetime as _dt

        body = await request.json()
        desc = (body.get("description") or "").strip()
        if not desc:
            return {"success": False, "message": "Nothing to parse"}
        user = _owner(request)

        now = _dt.now()
        # Give the model the current date/time + weekday so relative phrasing
        # ("tomorrow", "every Monday", "in an hour") resolves correctly.
        ctx = now.strftime("%Y-%m-%d %H:%M (%A)")
        sys = (
            "You convert a user's description of a recurring or one-off task into "
            "STRICT JSON for a task scheduler. The current local date/time is "
            f"{ctx}. Output ONLY a JSON object, no prose, no markdown fences.\n\n"
            "Schema (omit fields you can't infer):\n"
            "{\n"
            '  "task_type": "llm" | "research",  // "research" if it asks to research/investigate/find out; else "llm"\n'
            '  "name": "short 3-6 word title",\n'
            '  "prompt": "the instruction the AI should run on schedule (or the research question)",\n'
            '  "schedule": "daily" | "weekly" | "monthly" | "once" | "cron",\n'
            '  "scheduled_time": "HH:MM",        // 24h LOCAL time\n'
            '  "scheduled_day": 0,               // weekly: 0=Mon..6=Sun; monthly: 1..31\n'
            '  "scheduled_date": "YYYY-MM-DDTHH:MM",  // only for "once"\n'
            '  "cron_expression": "m h dom mon dow",  // only if schedule is "cron"\n'
            '  "output_target": "session" | "email" | "notification"  // use email when the user asks to email the result\n'
            "}\n\n"
            "Rules: default schedule to 'daily' if a time is given without a frequency. "
            "Default scheduled_time to '09:00' if none is stated. For 'every weekday' "
            "use cron '0 H * * 1-5'. Keep the prompt actionable and self-contained."
        )
        try:
            url, model, headers = resolve_endpoint("utility", owner=user or None)
            if not url:
                url, model, headers = resolve_endpoint("default", owner=user or None)
            if not (url and model):
                return {"success": False, "message": "No model endpoint configured"}
            raw = await llm_call_async(
                url=url, model=model,
                messages=[{"role": "system", "content": sys},
                          {"role": "user", "content": desc[:1000]}],
                temperature=_DRAFT_TEMPERATURE, max_tokens=_DRAFT_MAX_TOKENS, headers=headers, timeout=background_llm_timeout(_DRAFT_TIMEOUT_SECONDS, url),
            )
            text = _strip_think(raw or "", prose=False, prompt_echo=False).strip()
            if text.startswith("```"):
                text = text.strip("`")
                if text.lower().startswith("json"):
                    text = text[4:].lstrip()
            # Pull the first {...} block in case the model added stray text.
            m = _re.search(r"\{.*\}", text, _re.S)
            draft = _json.loads(m.group(0) if m else text)
            if not isinstance(draft, dict):
                raise ValueError("not an object")
            # Whitelist + light validation so the frontend gets clean fields.
            out: Dict[str, Any] = {}
            if draft.get("task_type") in ("llm", "research"):
                out["task_type"] = draft["task_type"]
            else:
                out["task_type"] = "llm"
            for k in ("name", "prompt", "cron_expression", "scheduled_date"):
                if isinstance(draft.get(k), str) and draft[k].strip():
                    out[k] = draft[k].strip()
            if draft.get("schedule") in ("daily", "weekly", "monthly", "once", "cron"):
                out["schedule"] = draft["schedule"]
            else:
                out["schedule"] = "daily"
            st = draft.get("scheduled_time")
            if isinstance(st, str) and _re.match(r"^\d{1,2}:\d{2}$", st.strip()):
                out["scheduled_time"] = st.strip()
            if isinstance(draft.get("scheduled_day"), int):
                out["scheduled_day"] = draft["scheduled_day"]
            if draft.get("output_target") in ("session", "email", "notification"):
                out["output_target"] = draft["output_target"]
            out["trigger_type"] = "schedule"
            if not out.get("prompt"):
                return {"success": False, "message": "Could not extract a task instruction"}
            return {"success": True, "draft": out}
        except HTTPException as e:
            # llm_core raises HTTPException with curated upstream text.
            logger.error(f"parse_task failed: {e.detail}")
            return {"success": False, "message": str(e.detail)}
        except Exception as e:
            # Anything else (JSON/parse/runtime errors) can carry internals;
            # log it and keep the client message generic.
            logger.error(f"parse_task failed: {e}")
            return {"success": False, "message": f"Could not draft a task ({type(e).__name__})"}

    return router

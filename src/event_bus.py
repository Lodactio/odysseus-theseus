"""
event_bus.py

Lightweight event bus for triggering automation tasks based on events
like session creation, message sends, etc.
"""

import asyncio
import json
import logging
import os
from datetime import datetime
from typing import Optional

from src.constants import AUTH_FILE

logger = logging.getLogger(__name__)

_task_scheduler = None


def _event_automation_enabled_for_owner(owner: Optional[str]) -> bool:
    """Synthetic fixture activity must not auto-fire durable user tasks."""
    return not str(owner or "").strip().casefold().startswith("sft_")


def set_task_scheduler(scheduler):
    """Wire up the scheduler reference (called from app.py on startup)."""
    global _task_scheduler
    _task_scheduler = scheduler


def get_task_scheduler():
    """Return the current task scheduler instance."""
    return _task_scheduler


def fire_event(event_name: str, owner: Optional[str] = None):
    """Fire an event — increments counters and triggers tasks that hit threshold.

    Safe to call from both sync and async contexts.
    """
    try:
        loop = asyncio.get_running_loop()
        # Let the request that emitted the event finish before automation can
        # start model work on the same event loop. Otherwise a document create
        # can appear to hang while an event-triggered task is running.
        # Keep the handoff outside the response flush window. Event-triggered
        # tasks may still perform synchronous work before their first await.
        loop.call_later(1.0, lambda: loop.create_task(_handle_event(event_name, owner)))
    except RuntimeError:
        # No running loop — run in a new one (shouldn't happen in FastAPI)
        asyncio.run(_handle_event(event_name, owner))


def _resolve_event_owner(owner: Optional[str]) -> Optional[str]:
    """Resolve ownerless app events to the primary configured user.

    Some event sources run from localhost/internal code paths where request
    middleware is not present, so they cannot pass a username. Treating that as
    "all owners" made built-in tasks run once per account. Instead, route those
    events to the first admin account, matching the legacy-owner migration.
    """
    owner = (owner or "").strip()
    if owner:
        return owner

    try:
        auth_path = AUTH_FILE
        with open(auth_path, "r", encoding="utf-8") as f:
            users = (json.load(f).get("users") or {})
        for username, data in users.items():
            if data.get("is_admin") is True:
                return username
        if users:
            return next(iter(users))
    except Exception:
        logger.debug("Could not resolve ownerless event owner", exc_info=True)
    return None


def _advance_trigger_counter(db, task_id: str):
    """Count one event toward a task's threshold with atomic SQL updates.

    Events can be handled concurrently (sync routes run ``_handle_event`` in
    their own thread), so a Python read-modify-write could lose counts or fire
    a task twice. Each UPDATE checks and changes the stored counter in one
    statement. Returns ``(fired, counter)``; ``fired`` is ``None`` when the
    task is gone or no longer an active event task.
    """
    from sqlalchemy import func
    from core.database import ScheduledTask

    counter = func.coalesce(ScheduledTask.trigger_counter, 0)
    threshold = func.coalesce(ScheduledTask.trigger_count, 1)
    row = (
        ScheduledTask.id == task_id,
        ScheduledTask.trigger_type == "event",
        ScheduledTask.status == "active",
    )
    # Two attempts cover another handler moving the counter across the
    # threshold between the two statements below.
    for _ in range(2):
        fired = db.query(ScheduledTask).filter(*row, counter + 1 >= threshold).update(
            {ScheduledTask.trigger_counter: 0, ScheduledTask.next_run: datetime.utcnow()},
            synchronize_session=False,
        )
        if fired:
            db.commit()
            return True, 0
        counted = db.query(ScheduledTask).filter(*row, counter + 1 < threshold).update(
            {ScheduledTask.trigger_counter: counter + 1},
            synchronize_session=False,
        )
        db.commit()
        if counted:
            value = db.query(ScheduledTask.trigger_counter).filter(ScheduledTask.id == task_id).scalar()
            return False, value or 0
        if db.query(ScheduledTask.id).filter(*row).first() is None:
            return None, 0
    return None, 0

async def _handle_event(event_name: str, owner: Optional[str] = None):
    """Process an event: increment counters, fire tasks that hit their threshold."""
    from core.database import SessionLocal, ScheduledTask

    resolved_owner = _resolve_event_owner(owner)
    if not _event_automation_enabled_for_owner(resolved_owner):
        return
    db = SessionLocal()
    try:
        filters = [
            ScheduledTask.trigger_type == "event",
            ScheduledTask.trigger_event == event_name,
            ScheduledTask.status == "active",
        ]
        if resolved_owner:
            filters.append(ScheduledTask.owner == resolved_owner)
        else:
            filters.append(ScheduledTask.owner == None)  # noqa: E711

        tasks = db.query(ScheduledTask).filter(*filters).all()
        if not tasks:
            return

        pending = [(task.id, task.name, task.trigger_count or 1) for task in tasks]
        for task_id, task_name, threshold in pending:
            fired, counter = _advance_trigger_counter(db, task_id)
            if fired is None:
                continue
            if fired:
                # The trigger was persisted (counter reset, next_run = now)
                # before handing off to the in-memory scheduler. If the process
                # restarts while the task is queued behind a model call,
                # `next_run <= now` makes the trigger survive reboot instead
                # of losing the event after the counter has already reset.
                if _task_scheduler:
                    logger.info(f"Event '{event_name}' triggered task '{task_name}' (every {threshold})")
                    await _task_scheduler.run_task_now(task_id)
                else:
                    logger.warning(f"Event triggered task '{task_name}' but no scheduler available")
            else:
                logger.debug(f"Event '{event_name}': task '{task_name}' counter {counter}/{threshold}")

    except Exception:
        logger.exception(f"Error handling event '{event_name}'")
    finally:
        db.close()

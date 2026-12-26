"""Canonical server-side Cookbook schedule definition and calendar mirroring.

Replaces the browser-side UTC conversion, cron synthesis, multi-step calendar
event creation, and silent PUT back-link in ``static/js/cookbookSchedule.js``.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Optional

from src.task_scheduler import compute_next_run, normalize_task_timezone

logger = logging.getLogger(__name__)

WEEKDAY_ORDER: tuple[str, ...] = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
WEEKDAY_SET: frozenset[str] = frozenset(WEEKDAY_ORDER)
WEEKDAY_ONLY_SET: frozenset[str] = frozenset(("MO", "TU", "WE", "TH", "FR"))
WEEKDAY_TO_PYTHON: dict[str, int] = {code: idx for idx, code in enumerate(WEEKDAY_ORDER)}
WEEKDAY_TO_CRON: dict[str, int] = {
    "SU": 0,
    "MO": 1,
    "TU": 2,
    "WE": 3,
    "TH": 4,
    "FR": 5,
    "SA": 6,
}

COOKBOOK_CALENDAR_NAME = "Cookbook"
COOKBOOK_CALENDAR_COLOR = "#3b82f6"
_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_TASK_MARKER_PREFIX = "cookbook_task_id:"


def _parse_hhmm(value: str, field_name: str) -> tuple[int, int]:
    text = str(value or "").strip()
    match = _HHMM_RE.match(text)
    if not match:
        raise ValueError(f"{field_name} must be HH:MM (24-hour)")
    return int(match.group(1)), int(match.group(2))


def normalize_weekdays(days: Iterable[str]) -> tuple[str, ...]:
    """Validate and order RFC 5545 weekday codes (MO..SU) canonically."""
    if not days:
        raise ValueError("Pick at least one day")
    seen: set[str] = set()
    for raw in days:
        code = str(raw or "").strip().upper()
        if code not in WEEKDAY_SET:
            raise ValueError(f"Unknown weekday code '{raw}'")
        seen.add(code)
    if not seen:
        raise ValueError("Pick at least one day")
    return tuple(code for code in WEEKDAY_ORDER if code in seen)


@dataclass(frozen=True)
class CookbookScheduleSpec:
    name: str
    prompt_dict: dict[str, Any]
    schedule: str
    scheduled_time: Optional[str]
    scheduled_day: Optional[int]
    cron_expression: Optional[str]
    timezone: Optional[str]
    days: tuple[str, ...]
    start_time: str
    end_time: str
    duration_minutes: int
    rrule: str
    next_run: Optional[datetime]

    def prompt_json(self) -> str:
        return json.dumps(self.prompt_dict)

    def calendar_event_body(self, task_id: str) -> Optional[dict[str, Any]]:
        """Derive the optional calendar event payload from this single spec."""
        if self.next_run is None:
            return None
        dtstart = self.next_run
        dtend = dtstart + timedelta(minutes=self.duration_minutes)
        body: dict[str, Any] = {
            "summary": self.name,
            "dtstart": dtstart.isoformat() + "Z",
            "dtend": dtend.isoformat() + "Z",
            "all_day": False,
            "description": (
                f"Auto-mirrored from Cookbook schedule task {task_id}.\n"
                "Edit/delete the task in the Tasks tab — this event will follow.\n"
                f"{_TASK_MARKER_PREFIX} {task_id}"
            ),
            "rrule": self.rrule,
            "color": COOKBOOK_CALENDAR_COLOR,
        }
        if self.timezone:
            body["tzid"] = self.timezone
        return body


def build_cookbook_schedule_spec(
    *,
    preset: str = "",
    repo_id: str = "",
    host: str = "",
    start_time: str,
    end_time: str,
    days: Iterable[str],
    tz_name: Optional[str] = None,
    after: Optional[datetime] = None,
) -> CookbookScheduleSpec:
    """Build a canonical task + calendar schedule spec using local wall-clock time."""
    sh, sm = _parse_hhmm(start_time, "start_time")
    eh, em = _parse_hhmm(end_time, "end_time")
    norm_days = normalize_weekdays(days)
    norm_tz = normalize_task_timezone(tz_name)

    duration = (eh * 60 + em) - (sh * 60 + sm)
    if duration <= 0:
        duration += 24 * 60

    start_hhmm = f"{sh:02d}:{sm:02d}"
    end_hhmm = f"{eh:02d}:{em:02d}"

    # Determine canonical task schedule and matching RFC 5545 RRULE together so
    # they cannot drift (e.g. TU/TH always yields both cron 2,4 and BYDAY=TU,TH).
    if len(norm_days) == 7:
        schedule = "daily"
        scheduled_time: Optional[str] = start_hhmm
        scheduled_day: Optional[int] = None
        cron_expression: Optional[str] = None
        rrule = "FREQ=DAILY"
    elif frozenset(norm_days) == WEEKDAY_ONLY_SET:
        schedule = "cron"
        scheduled_time = None
        scheduled_day = None
        cron_expression = f"{sm} {sh} * * 1-5"
        rrule = "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"
    elif len(norm_days) == 1:
        only_day = norm_days[0]
        schedule = "weekly"
        scheduled_time = start_hhmm
        scheduled_day = WEEKDAY_TO_PYTHON[only_day]
        cron_expression = None
        rrule = f"FREQ=WEEKLY;BYDAY={only_day}"
    else:
        cron_days = ",".join(str(WEEKDAY_TO_CRON[d]) for d in norm_days)
        schedule = "cron"
        scheduled_time = None
        scheduled_day = None
        cron_expression = f"{sm} {sh} * * {cron_days}"
        rrule = f"FREQ=WEEKLY;BYDAY={','.join(norm_days)}"

    clean_repo = str(repo_id or "").strip()
    clean_preset = str(preset or "").strip()
    if not clean_preset and clean_repo:
        clean_preset = clean_repo.rsplit("/", 1)[-1]
    full_name = clean_preset or clean_repo or "model"

    prompt_dict: dict[str, Any] = {
        "preset": full_name,
        "repo_id": clean_repo,
        "host": str(host or "").strip(),
        "end_after_min": duration,
        "schedule_local_time": start_hhmm,
        "schedule_end_time": end_hhmm,
        "schedule_days": list(norm_days),
        "schedule_timezone": norm_tz or "UTC",
        "schedule_rrule": rrule,
    }

    next_run = compute_next_run(
        schedule,
        scheduled_time,
        scheduled_day,
        None,
        after=after,
        cron_expression=cron_expression,
        tz_name=norm_tz,
    )

    return CookbookScheduleSpec(
        name=f"Serve: {full_name}",
        prompt_dict=prompt_dict,
        schedule=schedule,
        scheduled_time=scheduled_time,
        scheduled_day=scheduled_day,
        cron_expression=cron_expression,
        timezone=norm_tz,
        days=norm_days,
        start_time=start_hhmm,
        end_time=end_hhmm,
        duration_minutes=duration,
        rrule=rrule,
        next_run=next_run,
    )


def calendar_event_body_from_task(
    task_id: str,
    task_name: str,
    prompt_text: Optional[str],
    *,
    schedule: str,
    scheduled_time: Optional[str],
    scheduled_day: Optional[int],
    cron_expression: Optional[str],
    tz_name: Optional[str],
    next_run: Optional[datetime],
) -> dict[str, Any]:
    """Reconstruct a calendar event body from a persisted Cookbook schedule task."""
    cfg: dict[str, Any] = {}
    if prompt_text:
        try:
            parsed = json.loads(prompt_text)
            if isinstance(parsed, dict):
                cfg = parsed
        except Exception:
            cfg = {}

    duration = int(cfg.get("end_after_min") or 60)
    if duration <= 0:
        duration = 60

    rrule = str(cfg.get("schedule_rrule") or "").strip()
    if not rrule:
        days = cfg.get("schedule_days")
        if isinstance(days, list) and days:
            norm_days = normalize_weekdays(days)
            rrule = "FREQ=DAILY" if len(norm_days) == 7 else f"FREQ=WEEKLY;BYDAY={','.join(norm_days)}"
        elif schedule == "daily":
            rrule = "FREQ=DAILY"
        elif schedule == "weekly" and scheduled_day is not None and 0 <= int(scheduled_day) < 7:
            rrule = f"FREQ=WEEKLY;BYDAY={WEEKDAY_ORDER[int(scheduled_day)]}"
        else:
            rrule = "FREQ=WEEKLY"

    effective_tz = tz_name or cfg.get("schedule_timezone") or None
    if effective_tz == "UTC":
        effective_tz = None

    anchor = next_run
    if anchor is None:
        anchor = compute_next_run(
            schedule,
            scheduled_time,
            scheduled_day,
            None,
            cron_expression=cron_expression,
            tz_name=effective_tz,
        )
    if anchor is None:
        anchor = datetime.now(timezone.utc).replace(tzinfo=None)

    dtend = anchor + timedelta(minutes=duration)
    body: dict[str, Any] = {
        "summary": task_name,
        "dtstart": anchor.isoformat() + "Z",
        "dtend": dtend.isoformat() + "Z",
        "all_day": False,
        "description": (
            f"Auto-mirrored from Cookbook schedule task {task_id}.\n"
            "Edit/delete the task in the Tasks tab — this event will follow.\n"
            f"{_TASK_MARKER_PREFIX} {task_id}"
        ),
        "rrule": rrule,
        "color": COOKBOOK_CALENDAR_COLOR,
    }
    if effective_tz:
        body["tzid"] = effective_tz
    return body


def mirror_cookbook_event_idempotent(
    *,
    task_id: str,
    event_body: dict[str, Any],
    existing_event_uid: str = "",
    existing_calendar_href: str = "",
    list_calendars: Callable[[], list[dict[str, Any]]],
    create_calendar: Callable[[str, str], dict[str, Any]],
    list_events: Callable[[str], list[dict[str, Any]]],
    create_event: Callable[[dict[str, Any]], dict[str, Any]],
) -> dict[str, Any]:
    """Ensure exactly one mirrored Cookbook calendar event exists for ``task_id``.

    Uses injectable callables so the idempotency and partial-failure contract
    can be tested without HTTP or a running browser.
    """
    marker = f"{_TASK_MARKER_PREFIX} {task_id}"
    try:
        cals = list_calendars() or []
        cookbook_cal = next(
            (c for c in cals if (c.get("name") or "").strip().lower() == COOKBOOK_CALENDAR_NAME.lower()),
            None,
        )
        if not cookbook_cal:
            created_cal = create_calendar(COOKBOOK_CALENDAR_NAME, COOKBOOK_CALENDAR_COLOR) or {}
            cal_href = str(created_cal.get("id") or created_cal.get("href") or "")
        else:
            cal_href = str(cookbook_cal.get("href") or cookbook_cal.get("id") or "")

        if existing_event_uid:
            return {
                "requested": True,
                "status": "existing",
                "event_uid": existing_event_uid,
                "calendar_href": existing_calendar_href or cal_href or None,
                "error": None,
            }

        if cal_href:
            for ev in list_events(cal_href) or []:
                desc = str(ev.get("description") or "")
                if marker in desc:
                    uid = str(ev.get("uid") or ev.get("id") or "")
                    if "::" in uid:
                        uid = uid.split("::", 1)[0]
                    if uid:
                        return {
                            "requested": True,
                            "status": "existing",
                            "event_uid": uid,
                            "calendar_href": cal_href,
                            "error": None,
                        }

        payload = dict(event_body)
        if cal_href:
            payload["calendar_href"] = cal_href
        created_ev = create_event(payload) or {}
        event_uid = str(created_ev.get("uid") or created_ev.get("id") or "")
        if not event_uid:
            return {
                "requested": True,
                "status": "failed",
                "event_uid": None,
                "calendar_href": cal_href or None,
                "error": "Calendar service did not return an event ID",
            }
        return {
            "requested": True,
            "status": "created",
            "event_uid": event_uid,
            "calendar_href": cal_href or None,
            "error": None,
        }
    except Exception as exc:
        logger.warning("Cookbook calendar sync failed for task %s: %s", task_id, exc)
        return {
            "requested": True,
            "status": "failed",
            "event_uid": None,
            "calendar_href": None,
            "error": str(exc),
        }

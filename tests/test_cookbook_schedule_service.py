"""Browser-free tests for the canonical server-side Cookbook schedule service."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from services.cookbook.schedule import (
    build_cookbook_schedule_spec,
    calendar_event_body_from_task,
    mirror_cookbook_event_idempotent,
)
from src.task_scheduler import compute_next_run


def test_tuesday_thursday_schedule_keeps_days_and_wall_clock_across_dst():
    # Saturday before US spring-forward DST (2026-03-08 02:00 EST -> 03:00 EDT).
    before_dst_save_time = datetime(2026, 2, 28, 18, 0, 0)  # UTC
    spec = build_cookbook_schedule_spec(
        preset="Qwen3-8B",
        repo_id="org/Qwen3-8B",
        host="local",
        start_time="09:30",
        end_time="11:00",
        days=["TH", "TU"],  # intentionally unordered
        tz_name="America/New_York",
        after=before_dst_save_time,
    )

    assert spec.days == ("TU", "TH")
    assert spec.schedule == "cron"
    assert spec.cron_expression == "30 9 * * 2,4"
    assert spec.rrule == "FREQ=WEEKLY;BYDAY=TU,TH"
    assert spec.timezone == "America/New_York"
    assert spec.duration_minutes == 90

    # First run: Tuesday 2026-03-03 09:30 EST == 14:30 UTC (NOT Saturday save time).
    assert spec.next_run == datetime(2026, 3, 3, 14, 30, 0)
    ev = spec.calendar_event_body("task-123")
    assert ev is not None
    assert ev["dtstart"] == "2026-03-03T14:30:00Z"
    assert ev["dtend"] == "2026-03-03T16:00:00Z"
    assert ev["tzid"] == "America/New_York"
    assert ev["rrule"] == "FREQ=WEEKLY;BYDAY=TU,TH"
    assert "cookbook_task_id: task-123" in ev["description"]

    # After DST transition (2026-03-08): next Tue is 2026-03-10 09:30 EDT == 13:30 UTC.
    after_dst_run = compute_next_run(
        spec.schedule,
        spec.scheduled_time,
        spec.scheduled_day,
        None,
        after=datetime(2026, 3, 6, 15, 0, 0),
        cron_expression=spec.cron_expression,
        tz_name=spec.timezone,
    )
    assert after_dst_run == datetime(2026, 3, 10, 13, 30, 0)


def test_daily_weekday_weekly_and_overnight_duration():
    ref = datetime(2026, 3, 2, 8, 0, 0)
    daily = build_cookbook_schedule_spec(
        preset="m", start_time="22:00", end_time="06:00",
        days=["MO", "TU", "WE", "TH", "FR", "SA", "SU"], tz_name="UTC", after=ref,
    )
    assert daily.schedule == "daily"
    assert daily.rrule == "FREQ=DAILY"
    assert daily.duration_minutes == 8 * 60

    weekdays = build_cookbook_schedule_spec(
        preset="m", start_time="09:00", end_time="17:00",
        days=["MO", "TU", "WE", "TH", "FR"], tz_name="UTC", after=ref,
    )
    assert weekdays.schedule == "cron"
    assert weekdays.cron_expression == "0 9 * * 1-5"
    assert weekdays.rrule == "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"

    weekly = build_cookbook_schedule_spec(
        preset="m", start_time="10:15", end_time="11:15",
        days=["WE"], tz_name="UTC", after=ref,
    )
    assert weekly.schedule == "weekly"
    assert weekly.scheduled_day == 2
    assert weekly.rrule == "FREQ=WEEKLY;BYDAY=WE"


def test_invalid_inputs_rejected():
    with pytest.raises(ValueError, match="HH:MM"):
        build_cookbook_schedule_spec(start_time="25:00", end_time="10:00", days=["MO"])
    with pytest.raises(ValueError, match="at least one day"):
        build_cookbook_schedule_spec(start_time="09:00", end_time="10:00", days=[])
    with pytest.raises(ValueError, match="Unknown weekday"):
        build_cookbook_schedule_spec(start_time="09:00", end_time="10:00", days=["XX"])
    with pytest.raises(ValueError):
        build_cookbook_schedule_spec(
            start_time="09:00", end_time="10:00", days=["MO"], tz_name="Mars/Olympus_Mons"
        )


def test_calendar_mirror_is_idempotent_and_reports_partial_failure():
    events_store: list[dict] = []
    create_calls = 0

    def list_calendars():
        return [{"href": "cal-cookbook", "name": "Cookbook"}]

    def create_calendar(name, color):
        raise AssertionError("should reuse existing Cookbook calendar")

    def list_events(cal_href):
        assert cal_href == "cal-cookbook"
        return list(events_store)

    def create_event(payload):
        nonlocal create_calls
        create_calls += 1
        ev = {**payload, "uid": f"ev-{create_calls}"}
        events_store.append(ev)
        return ev

    spec = build_cookbook_schedule_spec(
        preset="Qwen3-8B",
        start_time="09:30",
        end_time="10:30",
        days=["TU", "TH"],
        tz_name="America/New_York",
        after=datetime(2026, 2, 28, 18, 0, 0),
    )
    body = spec.calendar_event_body("task-42")
    assert body is not None

    first = mirror_cookbook_event_idempotent(
        task_id="task-42",
        event_body=body,
        list_calendars=list_calendars,
        create_calendar=create_calendar,
        list_events=list_events,
        create_event=create_event,
    )
    assert first["status"] == "created"
    assert first["event_uid"] == "ev-1"
    assert create_calls == 1

    # Retrying even when task.prompt didn't save the UID finds the marker and
    # avoids creating a duplicate event.
    retry = mirror_cookbook_event_idempotent(
        task_id="task-42",
        event_body=body,
        list_calendars=list_calendars,
        create_calendar=create_calendar,
        list_events=list_events,
        create_event=create_event,
    )
    assert retry["status"] == "existing"
    assert retry["event_uid"] == "ev-1"
    assert create_calls == 1

    # Failure is returned explicitly for partial-failure reporting.
    def failing_create(_payload):
        raise RuntimeError("calendar unavailable")

    failed = mirror_cookbook_event_idempotent(
        task_id="task-99",
        event_body=spec.calendar_event_body("task-99") or {},
        list_calendars=list_calendars,
        create_calendar=create_calendar,
        list_events=list_events,
        create_event=failing_create,
    )
    assert failed["requested"] is True
    assert failed["status"] == "failed"
    assert failed["event_uid"] is None
    assert "calendar unavailable" in (failed["error"] or "")


def test_calendar_event_body_from_persisted_task_preserves_rrule_and_tz():
    spec = build_cookbook_schedule_spec(
        preset="Qwen3-8B",
        start_time="09:30",
        end_time="10:30",
        days=["TU", "TH"],
        tz_name="America/New_York",
        after=datetime(2026, 2, 28, 18, 0, 0),
    )
    rebuilt = calendar_event_body_from_task(
        "task-42",
        spec.name,
        spec.prompt_json(),
        schedule=spec.schedule,
        scheduled_time=spec.scheduled_time,
        scheduled_day=spec.scheduled_day,
        cron_expression=spec.cron_expression,
        tz_name=spec.timezone,
        next_run=spec.next_run,
    )
    assert rebuilt["rrule"] == "FREQ=WEEKLY;BYDAY=TU,TH"
    assert rebuilt["tzid"] == "America/New_York"
    assert rebuilt["dtstart"] == "2026-03-03T14:30:00Z"
    assert rebuilt["dtend"] == "2026-03-03T15:30:00Z"

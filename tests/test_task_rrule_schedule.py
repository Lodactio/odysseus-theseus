"""RFC 5545 recurrence rules for scheduled tasks (schedule == "rrule").

The rule text (floating DTSTART + RRULE) is stored in cron_expression and is
a wall clock in the task's zone, like the other zoned schedules.
"""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from tests.helpers.import_state import clear_fake_database_modules

clear_fake_database_modules()

import core.database as cdb
import routes.task_routes as task_routes
from src.task_recurrence import (
    MAX_PREVIEW_RUNS,
    cron_error,
    next_rrule_run,
    parse_task_rrule,
    rrule_error,
)
from src.task_scheduler import compute_next_run, schedule_can_end

NY = "America/New_York"


def _local(dt_naive_utc, zone=NY):
    return dt_naive_utc.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(zone))


# ---- rule parsing -----------------------------------------------------------

def test_valid_rules_parse():
    assert rrule_error("DTSTART:20261221T083000\nRRULE:FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,WE") is None
    assert rrule_error("RRULE:FREQ=MONTHLY;BYDAY=2TU;COUNT=3") is None
    assert rrule_error("FREQ=MONTHLY;BYMONTHDAY=-1") is None


@pytest.mark.parametrize("text, needle", [
    ("", "required"),
    ("DTSTART:20261221T083000", "RRULE is required"),
    ("RRULE:FREQ=SECONDLY", "more often than hourly"),
    ("RRULE:FREQ=DAILY;BYSECOND=5", "more often than hourly"),
    ("RRULE:FREQ=MINUTELY;INTERVAL=5", "more often than hourly"),
    ("RRULE:FREQ=HOURLY;BYMONTH=2,4;BYMONTHDAY=31", "never has that day"),
    ("RRULE:FREQ=FORTNIGHTLY", "FREQ must be"),
    ("RRULE:FREQ=DAILY;COUNT=2;UNTIL=20270101", "not both"),
    ("RRULE:FREQ=DAILY;UNTIL=20270101T000000Z", "local date"),
    ("DTSTART;TZID=Europe/Berlin:20261221T083000\nRRULE:FREQ=DAILY", "no TZID"),
    ("RRULE:FREQ=DAILY;COUNT=0", "COUNT"),
    ("RRULE:FREQ=DAILY;INTERVAL=x", "INTERVAL"),
    ("EXDATE:20261222T083000\nRRULE:FREQ=DAILY", "Unsupported line"),
    ("RRULE:FREQ=DAILY;BYDAY=XX", "Invalid recurrence rule"),
    ("RRULE:FREQ=DAILY;" + "X" * 1000, "longer than"),
])
def test_invalid_rules_have_readable_errors(text, needle):
    err = rrule_error(text)
    assert err and needle in err


@pytest.mark.parametrize("problem", [
    rrule_error("RRULE:FREQ=WEEKLY;BYDAY=XX"),
    rrule_error("DTSTART:20261399T083000\nRRULE:FREQ=DAILY"),
    cron_error("61 * * * *"),
    cron_error("bogus * * * *"),
])
def test_library_exception_text_never_reaches_the_form(problem):
    assert problem and not any(word in problem for word in ("XX", "61", "bogus", "strptime", "[", "'"))


def test_cron_error_messages():
    assert cron_error("30 8 * * 1-5") is None
    assert "5 fields" in cron_error("* * * *")
    assert "Invalid cron" in cron_error("61 * * * *")
    assert cron_error("") == "Cron expression is required"


# ---- next-run computation ---------------------------------------------------

def test_biweekly_several_weekdays_in_zone():
    rule = "DTSTART:20261221T083000\nRRULE:FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,WE"
    runs, after = [], datetime(2026, 12, 20, 0, 0)
    for _ in range(4):
        after = compute_next_run("rrule", None, after=after, cron_expression=rule, tz_name=NY)
        runs.append(_local(after))
    assert [(r.month, r.day, r.hour, r.minute) for r in runs] == [
        (12, 21, 8, 30), (12, 23, 8, 30), (1, 4, 8, 30), (1, 6, 8, 30)]


def test_monthly_nth_weekday_and_last_day():
    nth = "DTSTART:20270101T090000\nRRULE:FREQ=MONTHLY;BYDAY=2TU"
    first = compute_next_run("rrule", None, after=datetime(2027, 1, 1), cron_expression=nth, tz_name=NY)
    assert _local(first).date().isoformat() == "2027-01-12"
    last = "DTSTART:20270101T090000\nRRULE:FREQ=MONTHLY;BYMONTHDAY=-1"
    feb = compute_next_run("rrule", None, after=datetime(2027, 2, 1), cron_expression=last, tz_name=NY)
    assert _local(feb).date().isoformat() == "2027-02-28"


def test_rule_keeps_wall_clock_across_dst():
    rule = "DTSTART:20260301T090000\nRRULE:FREQ=DAILY"
    before = compute_next_run("rrule", None, after=datetime(2026, 3, 7, 0, 0), cron_expression=rule, tz_name=NY)
    after = compute_next_run("rrule", None, after=datetime(2026, 3, 8, 15, 0), cron_expression=rule, tz_name=NY)
    assert before == datetime(2026, 3, 7, 14, 0)
    assert after == datetime(2026, 3, 9, 13, 0)


def test_nonexistent_wall_clock_moves_to_first_valid_instant():
    # 02:30 does not exist in New York on 2026-03-08; run at 03:00 EDT.
    rule = "DTSTART:20260301T023000\nRRULE:FREQ=DAILY"
    nxt = next_rrule_run(rule, datetime(2026, 3, 8, 5, 0), ZoneInfo(NY))
    assert nxt == datetime(2026, 3, 8, 7, 0)
    assert _local(nxt).hour == 3 and _local(nxt).minute == 0


def test_ambiguous_wall_clock_takes_the_earlier_instant_once():
    # 01:30 happens twice on 2026-11-01 in New York; run once, at 01:30 EDT.
    rule = "DTSTART:20261025T013000\nRRULE:FREQ=DAILY"
    first = next_rrule_run(rule, datetime(2026, 11, 1, 0, 0), ZoneInfo(NY))
    assert first == datetime(2026, 11, 1, 5, 30)
    second = next_rrule_run(rule, first, ZoneInfo(NY))
    assert second == datetime(2026, 11, 2, 6, 30)


def test_old_hourly_rule_keeps_its_phase():
    rule = "DTSTART:19700101T001500\nRRULE:FREQ=HOURLY;INTERVAL=5"
    after = datetime(2026, 12, 21, 0, 0)
    first = compute_next_run("rrule", None, after=after, cron_expression=rule, tz_name="UTC")
    hours = (first - datetime(1970, 1, 1, 0, 15)).total_seconds() / 3600
    assert hours % 5 == 0 and 0 < (first - after).total_seconds() <= 5 * 3600


def test_count_and_until_end_the_series():
    counted = "DTSTART:20270104T090000\nRRULE:FREQ=DAILY;COUNT=2"
    assert compute_next_run("rrule", None, after=datetime(2027, 1, 5, 12), cron_expression=counted) is None
    until = "DTSTART:20270104T090000\nRRULE:FREQ=DAILY;UNTIL=20270105T235959"
    assert compute_next_run("rrule", None, after=datetime(2027, 1, 4, 12), cron_expression=until) == datetime(2027, 1, 5, 9)
    assert compute_next_run("rrule", None, after=datetime(2027, 1, 5, 12), cron_expression=until) is None
    assert schedule_can_end("rrule") and schedule_can_end("once") and not schedule_can_end("daily")


def test_legacy_rule_without_zone_is_a_utc_wall_clock():
    rule = "DTSTART:20270104T090000\nRRULE:FREQ=DAILY"
    assert compute_next_run("rrule", None, after=datetime(2027, 1, 10, 10), cron_expression=rule) == datetime(2027, 1, 11, 9)


def test_invalid_rule_gives_no_next_run():
    assert compute_next_run("rrule", None, after=datetime(2027, 1, 1), cron_expression="nonsense") is None


def test_impossible_date_is_rejected():
    # February 30th never happens; dateutil would search up to the year 9999.
    assert "never has that day" in rrule_error("RRULE:FREQ=YEARLY;BYMONTH=2;BYMONTHDAY=30")
    assert rrule_error("RRULE:FREQ=YEARLY;BYMONTH=2;BYMONTHDAY=29") is None


# ---- routes -----------------------------------------------------------------

@pytest.fixture
def routes_db(monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'tasks.db'}", connect_args={"check_same_thread": False})
    cdb.Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(task_routes, "SessionLocal", factory)
    yield factory
    engine.dispose()


def _endpoint(method, path):
    router = task_routes.setup_task_routes(MagicMock())
    for route in router.routes:
        if getattr(route, "path", None) == path and method in getattr(route, "methods", set()):
            return route.endpoint
    raise RuntimeError(f"{method} {path} not found")


def _req(user="alice"):
    return SimpleNamespace(state=SimpleNamespace(current_user=user), headers={})


FUTURE_RULE = "DTSTART:20990104T083000\nRRULE:FREQ=WEEKLY;BYDAY=MO,FR;COUNT=4"


@pytest.mark.asyncio
async def test_preview_lists_next_runs_and_stops_at_count():
    preview = _endpoint("POST", "/api/tasks/schedule-preview")
    out = await preview(_req(), task_routes.SchedulePreview(
        schedule="rrule", cron_expression=FUTURE_RULE, timezone="Europe/Berlin", count=10))
    assert out["valid"] and out["error"] is None
    assert out["next_runs"] == [
        "2099-01-05T07:30:00Z", "2099-01-09T07:30:00Z", "2099-01-12T07:30:00Z", "2099-01-16T07:30:00Z"]
    assert out["timezone"] == "Europe/Berlin"


@pytest.mark.asyncio
async def test_preview_reports_errors_inline_without_raising():
    preview = _endpoint("POST", "/api/tasks/schedule-preview")
    bad_cron = await preview(_req(), task_routes.SchedulePreview(schedule="cron", cron_expression="* * *"))
    assert not bad_cron["valid"] and "5 fields" in bad_cron["error"]
    bad_rule = await preview(_req(), task_routes.SchedulePreview(schedule="rrule", cron_expression="RRULE:FREQ=SECONDLY"))
    assert not bad_rule["valid"] and "more often than hourly" in bad_rule["error"]
    bad_zone = await preview(_req(), task_routes.SchedulePreview(schedule="daily", timezone="Nowhere/Here"))
    assert not bad_zone["valid"]
    past = await preview(_req(), task_routes.SchedulePreview(schedule="once", scheduled_date="2000-01-01T00:00:00Z"))
    assert not past["valid"] and "passed" in past["error"]


@pytest.mark.asyncio
async def test_preview_caps_the_count_and_covers_cron():
    preview = _endpoint("POST", "/api/tasks/schedule-preview")
    out = await preview(_req(), task_routes.SchedulePreview(
        schedule="cron", cron_expression="*/5 * * * *", count=10_000))
    assert len(out["next_runs"]) == MAX_PREVIEW_RUNS
    assert len(set(out["next_runs"])) == MAX_PREVIEW_RUNS


@pytest.mark.asyncio
async def test_preview_refuses_api_tokens(monkeypatch):
    preview = _endpoint("POST", "/api/tasks/schedule-preview")
    monkeypatch.setattr("src.auth_helpers.is_delegated_credential", lambda request: True)
    with pytest.raises(HTTPException) as exc:
        await preview(_req(), task_routes.SchedulePreview(schedule="daily"))
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_create_and_update_rrule_task(routes_db):
    create = _endpoint("POST", "/api/tasks")
    update = _endpoint("PUT", "/api/tasks/{task_id}")
    out = await create(_req(), task_routes.TaskCreate(
        name="Rule", prompt="p", schedule="rrule", scheduled_time="08:30",
        cron_expression=FUTURE_RULE, timezone="Europe/Berlin"))
    assert out["schedule"] == "rrule"
    assert out["next_run"] == "2099-01-05T07:30:00Z"
    with pytest.raises(HTTPException) as exc:
        await update(_req(), out["id"], task_routes.TaskUpdate(cron_expression="RRULE:FREQ=SECONDLY"))
    assert exc.value.status_code == 400 and "more often than hourly" in exc.value.detail
    moved = await update(_req(), out["id"], task_routes.TaskUpdate(
        cron_expression="DTSTART:20990104T090000\nRRULE:FREQ=DAILY"))
    assert moved["next_run"] == "2099-01-04T08:00:00Z"
    # Switching an existing rule task to cron validates the cron text.
    with pytest.raises(HTTPException):
        await update(_req(), out["id"], task_routes.TaskUpdate(schedule="cron", cron_expression="nope"))


@pytest.mark.asyncio
async def test_create_rejects_bad_rule_and_missing_rule(routes_db):
    create = _endpoint("POST", "/api/tasks")
    for rule in ("RRULE:FREQ=SECONDLY", None):
        with pytest.raises(HTTPException) as exc:
            await create(_req(), task_routes.TaskCreate(
                name="Bad", prompt="p", schedule="rrule", cron_expression=rule))
        assert exc.value.status_code == 400


@pytest.mark.asyncio
async def test_switching_to_rrule_without_a_rule_is_refused(routes_db):
    create = _endpoint("POST", "/api/tasks")
    update = _endpoint("PUT", "/api/tasks/{task_id}")
    out = await create(_req(), task_routes.TaskCreate(name="Daily", prompt="p", schedule="daily"))
    with pytest.raises(HTTPException) as exc:
        await update(_req(), out["id"], task_routes.TaskUpdate(schedule="rrule"))
    assert exc.value.status_code == 400

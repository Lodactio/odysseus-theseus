"""Check calendar guidance through the actual tool transports and result checks."""
import json
from datetime import date

import jsonschema
import pytest

from src import agent_loop as loop
from src.tool_parsing import parse_tool_blocks
from src.tool_schemas import FUNCTION_TOOL_SCHEMAS, function_call_to_tool_block


def test_calendar_example_has_bounded_query_in_both_transports(monkeypatch):
    monkeypatch.setattr(loop, "get_builtin_overrides", lambda: {})
    name = "manage_calendar"
    schema, = [s["function"] for s in FUNCTION_TOOL_SCHEMAS if s["function"]["name"] == name]
    prompt = loop._assemble_prompt({name})
    assert schema["description"] in prompt
    assert schema["description"] not in loop._assemble_prompt({name}, {name})
    block, = parse_tool_blocks(prompt)
    assert block.tool_type == name
    args = json.loads(block.content)
    jsonschema.validate(args, schema["parameters"])
    assert args["action"] == "list_events" and args["query"]
    assert args["start"] < args["end"]
    native = function_call_to_tool_block(name, json.dumps(args))
    assert native.tool_type == name and json.loads(native.content) == args


def test_calendar_relative_range_uses_supplied_local_day_and_preserves_target():
    args, changed = loop._normalize_calendar_list_range_args(
        {"action": "list_events", "start": "tomorrow", "query": "Planning", "calendar": "Work"},
        today=date(2028, 2, 28),
    )
    assert changed
    assert args == {
        "action": "list_events", "start": "2028-02-29", "end": "2028-03-01",
        "query": "Planning", "calendar": "Work",
    }


@pytest.mark.parametrize("status", [{"exit_code": 1}, {"approval_required": True}, {"blocked": True}])
def test_calendar_confirmation_requires_matching_success_then_readback(status):
    def event(action, **result):
        return {"tool": "manage_calendar", "command": json.dumps({"action": action}), **result}

    expected = {"update_event"}
    history = [event("list_calendars"), event("list_events"), event("update_event", **status)]
    assert not loop._has_successful_calendar_action_evidence(history, expected)
    history.append(event("update_event", exit_code=0))
    assert loop._has_successful_calendar_action_evidence(history, expected)
    assert not loop._has_calendar_mutation_then_verification(history, expected)
    history.append(event("list_events", exit_code=0))
    assert loop._has_calendar_mutation_then_verification(history, expected)


async def test_event_alarm_removal_through_native_arguments(monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    import core.database as db
    from src.tools.calendar import do_manage_calendar

    engine = create_engine("sqlite://")
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(db, "SessionLocal", sessions)

    async def run(**args):
        call = function_call_to_tool_block("manage_calendar", json.dumps(args))
        result = await do_manage_calendar(call.content, owner="calendar-test")
        assert result["exit_code"] == 0, result
        return result

    try:
        db.Base.metadata.create_all(engine)
        created = await run(action="create_event", summary="Visit", dtstart="2126-02-03T13:00:00",
                            reminder_minutes=15, event_type="health")
        assert created["reminder_minutes"] == 15
        await run(action="update_event", uid=created["uid"], reminder_minutes=0)
        with sessions() as session:
            event = session.get(db.CalendarEvent, created["uid"])
            assert event.reminder_minutes is None
            assert event.event_type == "health"
            assert session.query(db.Note).count() == 0
    finally:
        engine.dispose()

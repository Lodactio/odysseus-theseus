"""Exercise task examples and identity binding across both tool transports."""
import json
from datetime import datetime

import jsonschema
import pytest

from src import agent_loop as loop
from src.agent_tools import coding_tools
from src.tool_parsing import parse_tool_blocks
from src.tool_schemas import FUNCTION_TOOL_SCHEMAS, function_call_to_tool_block
from src.tools.system import do_manage_tasks
from tests.helpers.database import disposable_database


def _example(name, monkeypatch):
    monkeypatch.setattr(loop, "get_builtin_overrides", lambda: {})
    schema, = [s["function"] for s in FUNCTION_TOOL_SCHEMAS if s["function"]["name"] == name]
    prompt = loop._assemble_prompt({name})
    assert schema["description"] in prompt
    assert schema["description"] not in loop._assemble_prompt({name}, {name})
    block, = parse_tool_blocks(prompt)
    assert block.tool_type == name
    args = json.loads(block.content)
    jsonschema.validate(args, schema["parameters"])
    native = function_call_to_tool_block(name, json.dumps(args))
    assert native.tool_type == name and json.loads(native.content) == args
    return block.content


@pytest.mark.asyncio
async def test_scheduled_example_and_single_match_followup(monkeypatch, tmp_path):
    import core.database as database

    content = _example("manage_tasks", monkeypatch)
    monkeypatch.setattr("src.task_scheduler._utcnow", lambda: datetime(2026, 10, 4))
    with disposable_database(tmp_path) as factory:
        monkeypatch.setattr(database, "SessionLocal", factory)
        created = await do_manage_tasks(content, owner="alice")
        assert created["exit_code"] == 0
        task_id = created["task_id"]
        with factory() as db:
            task = db.get(database.ScheduledTask, task_id)
            assert task.next_run == datetime(2026, 10, 5, 14)
            task.name = "Digest (Backup)"
            db.commit()
        result = await do_manage_tasks('{"action":"list"}', owner="alice")
        assert loop._single_task_id_from_manage_tasks_list(result) == task_id
        assert loop._single_task_id_from_manage_tasks_list(result["response"]) == task_id
        result["response"] = "Found 1 tasks:\n1. Digest (wrong-id) — active"
        assert loop._single_task_id_from_manage_tasks_list(result) == task_id
        assert not loop._single_task_id_from_manage_tasks_list(dict(result, exit_code=1))
        for rows in ([], None, [{"id": "bad)id"}], [{"id": "a"}, {"id": "b"}]):
            assert not loop._single_task_id_from_manage_tasks_list(dict(result, task_rows=rows))


def test_ambiguous_legacy_task_identity_never_starts_a_mutation():
    raw = "Found 1 tasks:\n1. Digest (Backup) — active (real-id) — paused"
    assert not loop._single_task_id_from_manage_tasks_list(raw)


@pytest.mark.asyncio
async def test_coding_example_rejects_two_active_items_without_overwriting(monkeypatch, tmp_path):
    monkeypatch.setattr(coding_tools, "_TODO_DIR", str(tmp_path))
    tool = coding_tools.TodoWriteTool()
    ctx = {"session_id": "example"}
    content = _example("todowrite", monkeypatch)
    assert (await tool.execute(content, ctx))["exit_code"] == 0
    invalid = json.loads(content)
    invalid["todos"][1]["status"] = "in_progress"
    assert (await tool.execute(json.dumps(invalid), ctx))["exit_code"] == 1
    assert json.loads((tmp_path / "example.json").read_text()) == json.loads(content)

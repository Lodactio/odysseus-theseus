"""Exercise the rendered checklist example through both transports and SQLite."""
import asyncio
import json

import jsonschema

from src import agent_loop as loop
from src.tool_parsing import parse_tool_blocks
from src.tool_schemas import FUNCTION_TOOL_SCHEMAS, function_call_to_tool_block
from src.tools.notes import do_manage_notes
from tests.test_note_agent_edit_scope import db  # noqa: F401  (isolated database fixture)


def test_checklist_example_creates_real_items_and_preserves_revision(db, monkeypatch):
    monkeypatch.setattr(loop, "get_builtin_overrides", lambda: {})
    name = "manage_notes"
    schema, = [s["function"] for s in FUNCTION_TOOL_SCHEMAS if s["function"]["name"] == name]
    prompt = loop._assemble_prompt({name})
    assert schema["description"] in prompt
    assert schema["description"] not in loop._assemble_prompt({name}, {name})
    block, = parse_tool_blocks(prompt)
    args = json.loads(block.content)
    jsonschema.validate(args, schema["parameters"])
    native = function_call_to_tool_block(name, json.dumps(args))
    assert block.tool_type == native.tool_type == name
    assert json.loads(native.content) == args
    created = asyncio.run(do_manage_notes(native.content, owner="alice"))
    assert created["exit_code"] == 0
    note_id = created["note_id"]

    def call(action, **fields):
        payload = dict(action=action, id=note_id, **fields)
        jsonschema.validate(payload, schema["parameters"])
        return asyncio.run(do_manage_notes(json.dumps(payload), owner="alice"))

    viewed = call("view")
    assert "[ ] 0: Charger" in viewed["results"]
    revision = viewed["body_revision"]
    assert call("toggle_item", index=0, body_revision=revision, done=True)["exit_code"] == 0
    assert call("toggle_item", index=0, body_revision=revision, done=False)["exit_code"] != 0
    assert "[x] 0: Charger" in call("view")["results"]

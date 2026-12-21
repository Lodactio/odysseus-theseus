"""Public examples must survive both transports and reach the intended owner."""

import json
from unittest.mock import Mock

import jsonschema
import pytest

from src import agent_loop, ai_interaction
from src.tool_parsing import parse_tool_blocks
from src.tool_schemas import FUNCTION_TOOL_SCHEMAS, function_call_to_tool_block
from src.tools.system import do_manage_skills


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["manage_memory", "manage_skills"])
async def test_personal_library_examples(name, monkeypatch, tmp_path):
    monkeypatch.setattr(agent_loop, "get_builtin_overrides", lambda: {})
    monkeypatch.setattr("src.constants.DATA_DIR", str(tmp_path))
    schema, = [s["function"] for s in FUNCTION_TOOL_SCHEMAS if s["function"]["name"] == name]
    prompt = agent_loop._assemble_prompt({name})
    assert schema["description"] in prompt
    block, = parse_tool_blocks(prompt)
    assert block.tool_type == name
    args = json.loads(block.content)
    jsonschema.validate(args, schema["parameters"])
    native = function_call_to_tool_block(name, block.content)
    assert native.tool_type == name

    if name == "manage_memory":
        manager = Mock(spec=["load"])
        manager.load.return_value = [{"id": "pref-12345678", "text": "Preferred units are metric."}]
        monkeypatch.setattr(ai_interaction, "_memory_manager", manager)
        execute = ai_interaction.do_manage_memory
        expected = "pref-12345678"
    else:
        execute = do_manage_skills
        for owner in ("alice", "bob"):
            result = await execute(json.dumps({
                "action": "add", "name": f"{owner}-check", "description": "Check",
                "procedure": ["Verify the result."],
            }), owner=owner)
            assert "error" not in result
        expected = "alice-check"

    for call in (block, native):
        result = await execute(call.content, owner="alice")
        assert expected in result["results"]
        assert "bob-check" not in result["results"]
    if name == "manage_memory":
        assert manager.load.call_count == 2
        manager.load.assert_called_with(owner="alice")


@pytest.mark.parametrize("domain", ["memory", "skills"])
def test_library_routing_tracks_enabled_tools(domain, monkeypatch):
    monkeypatch.setattr(agent_loop, "get_builtin_overrides", lambda: {})
    name = f"manage_{domain}"
    rule = agent_loop._DOMAIN_RULES[domain]
    assert rule in agent_loop._minimal_native_tool_prompt({name})
    assert rule not in agent_loop._minimal_native_tool_prompt(set())
    for compact in (False, True):
        assert rule in agent_loop._assemble_prompt({name}, compact=compact)
        assert rule not in agent_loop._assemble_prompt({name}, {name}, compact=compact)

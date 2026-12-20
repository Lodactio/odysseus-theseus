"""Offline examples and evidence recovery for web and research turns."""
import json

import jsonschema
import pytest

from src import agent_loop as loop
from src.tool_parsing import parse_tool_blocks
from src.tool_schemas import FUNCTION_TOOL_SCHEMAS, function_call_to_tool_block


@pytest.mark.parametrize("name", ["web_search", "web_fetch", "trigger_research", "manage_research"])
def test_web_examples_match_native_calls_and_obey_selection(monkeypatch, name):
    monkeypatch.setattr(loop, "get_builtin_overrides", lambda: {})
    schema, = [s["function"] for s in FUNCTION_TOOL_SCHEMAS if s["function"]["name"] == name]
    prompt = loop._assemble_prompt({name})
    assert schema["description"] in prompt
    assert schema["description"] not in loop._assemble_prompt({name}, {name})
    example, = parse_tool_blocks(prompt)
    assert example.tool_type == name
    args = json.loads(example.content)
    jsonschema.validate(args, schema["parameters"])
    native = function_call_to_tool_block(name, example.content)
    assert native.tool_type == name and json.loads(native.content) == args
    compact = loop._assemble_prompt({name}, compact=True)
    assert "Cite the exact supporting URLs" in compact
    assert not parse_tool_blocks(compact)


@pytest.mark.parametrize("event", [
    {"tool": "private_browser", "output": "session_info", "exit_code": 0},
    {"tool": "web_fetch", "output": "  \n", "exit_code": 0},
    {"tool": "web_fetch", "output": None},
    {"tool": "web_fetch", "output": "access denied", "blocked": True},
    {"tool": "web_fetch", "output": "failed", "exit_code": 1},
])
def test_unavailable_search_needs_an_actual_passage(event):
    def recover(events):
        return loop._unoffered_web_search_should_synthesize(
            ["web_search"], accepted_tools=[], tool_events=events,
        )

    assert not recover([event])
    assert recover([event, {"tool": "web_fetch", "output": "The station opened in May.", "exit_code": 0}])

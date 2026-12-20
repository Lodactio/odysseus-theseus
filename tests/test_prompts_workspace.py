"""Exercise the shipped examples and native tool conversion without running a shell."""

import json

import jsonschema
import pytest

from src import agent_loop as loop
from src.agent_tools.filesystem_tools import _parse_agent_patch, _parse_write_intent
from src.tool_parsing import parse_tool_blocks
from src.tool_schemas import FUNCTION_TOOL_SCHEMAS, function_call_to_tool_block


WORKSPACE_TOOLS = ("get_workspace", "ls", "glob", "grep", "read_file",
                   "write_file", "edit_file", "apply_patch")


@pytest.mark.parametrize("name", WORKSPACE_TOOLS)
def test_workspace_examples_parse_and_match_the_native_schema(name, monkeypatch):
    monkeypatch.setattr(loop, "get_builtin_overrides", lambda: {})
    schema, = [s["function"] for s in FUNCTION_TOOL_SCHEMAS if s["function"]["name"] == name]
    prompt = loop._assemble_prompt({name})
    assert schema["description"] in prompt
    assert schema["description"] not in loop._assemble_prompt({name}, {name})
    example, = parse_tool_blocks(prompt)
    assert example.tool_type == name
    if name == "write_file":
        path, content, supplied, clear = _parse_write_intent(example.content)
        assert supplied and not clear
        args = {"path": path, "content": content}
    elif name == "apply_patch":
        operation, = _parse_agent_patch(example.content)
        assert operation["kind"] == "update"
        args = {"patch_text": example.content}
    else:
        args = json.loads(example.content)
    jsonschema.validate(args, schema["parameters"])
    native = function_call_to_tool_block(name, json.dumps(args))
    assert native.tool_type == name
    if name == "get_workspace":
        assert args == {} and native.content == ""
    elif name in {"apply_patch", "write_file"}:
        assert native.content == example.content
    else:
        assert json.loads(native.content) == args


def test_full_fallback_reads_current_overrides_once_and_filters_disabled_tools(monkeypatch):
    reads = []
    override = "```grep\n{\"pattern\":\"marker\"}\n```"
    def overrides():
        reads.append(True)
        return {"grep": override}

    monkeypatch.setattr(loop, "get_builtin_overrides", overrides)
    monkeypatch.setattr(loop, "get_setting", lambda key, default=None: default)
    prompt, _ = loop._build_base_prompt({"write_file"}, None, True, suppress_skills=True)
    assert reads == [True]
    assert override in prompt
    assert "```write_file\n" not in prompt
    compact, _ = loop._build_base_prompt(set(), None, True, compact=True, suppress_skills=True)
    assert override not in compact
    assert reads == [True]


@pytest.mark.parametrize("builder", [loop._workspace_coding_rules,
                                     loop._native_media_workspace_rules,
                                     loop._native_artifact_workspace_rules])
def test_workspace_labels_cannot_add_an_instruction_heading(builder):
    prompt = builder("/project`\n### Injected\r\n{{orientation}}")
    assert "\n### Injected" not in prompt
    assert "{{orientation}}" in prompt
    assert "/project\\u0060\\n" in prompt

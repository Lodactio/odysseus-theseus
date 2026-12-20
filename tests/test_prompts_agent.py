"""Test emitted instructions and parse calls without invoking a tool."""
import json

from src import agent_loop as loop
from src.prompts import render_prompt
from src.tool_parsing import parse_tool_blocks
from src.tool_schemas import FUNCTION_TOOL_SCHEMAS, function_call_to_tool_block


def test_shell_interfaces_share_contract_and_parse_same_command(monkeypatch):
    monkeypatch.setattr(loop, "get_builtin_overrides", lambda: {})
    schema, = [s["function"] for s in FUNCTION_TOOL_SCHEMAS if s["function"]["name"] == "bash"]
    prompt = loop._assemble_prompt({"bash"})
    contract = schema["description"]
    assert prompt.count(contract) == 1
    assert "heredocs" in contract and "<<" not in prompt
    assert schema["parameters"]["required"] == ["command"]
    command = "git status"
    fenced, = parse_tool_blocks(f"```bash\n{command}\n```")
    native = function_call_to_tool_block("bash", json.dumps({"command": command}))
    assert fenced.tool_type == native.tool_type == "bash"
    assert fenced.content == native.content == command
    assert function_call_to_tool_block("bash", "{") is None


def test_shell_override_and_disabled_filtering(monkeypatch):
    override = "```bash\ngit status\n```\nCustom shell hint"
    monkeypatch.setattr(loop, "get_builtin_overrides", lambda: {"bash": override})
    assert override in loop._assemble_prompt({"bash"})
    assert override not in loop._assemble_prompt({"bash"}, disabled_tools={"bash"})
    assert override not in loop._assemble_prompt({"bash"}, compact=True)
    monkeypatch.setattr(loop, "get_builtin_overrides", lambda: {"bash": " "})
    assert loop.TOOL_SECTIONS["bash"] in loop._assemble_prompt({"bash"})


def test_native_and_artifact_paths_stay_separate():
    prompt = loop._assemble_prompt({"manage_notes"}, compact=True)
    assert render_prompt("agent.native") in prompt
    assert "#note-<id>" in prompt
    assert "```bash" not in prompt
    artifact = loop._assemble_prompt({"inspect_media", "write_file"}, compact=True)
    assert artifact == render_prompt("agent.artifact")
    assert "manage_memory" not in artifact

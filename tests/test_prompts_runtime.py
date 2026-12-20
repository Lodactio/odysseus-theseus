"""Runtime instructions exercised through the real prompt and tool adapters."""
import json
from types import SimpleNamespace

import jsonschema
import pytest

from src import agent_loop as loop
from src.background_tool_jobs import BackgroundToolJobs
from src.tool_parsing import parse_tool_blocks
from src.tool_schemas import FUNCTION_TOOL_SCHEMAS, function_call_to_tool_block


@pytest.mark.parametrize("name", ["host_shell", "manage_bg_jobs", "read_tool_output"])
def test_runtime_examples_round_trip(name, monkeypatch):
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
    assert native.tool_type == name
    assert json.loads(native.content) == args


def test_host_example_requires_selection(monkeypatch):
    monkeypatch.setattr(loop, "get_builtin_overrides", lambda: {})
    monkeypatch.setattr(loop, "get_setting", lambda key, default=None: default)
    fallback, _ = loop._build_base_prompt(set(), None, True, suppress_skills=True)
    assert "```host_shell\n" not in fallback
    assert "```host_shell\n" not in loop.AGENT_SYSTEM_PROMPT
    assert "list_cookbook_servers" in loop._local_computer_rules()


@pytest.mark.asyncio
@pytest.mark.parametrize("rounds, quick", [(1, True), (2, True), (3, False), (None, False)])
async def test_summary_keeps_observations_out_of_instructions(monkeypatch, rounds, quick):
    async def capture(endpoint, model, messages, **options):
        assert not options.get("tools")
        return messages

    monkeypatch.setattr("src.llm_core.llm_call_async", capture)
    session = SimpleNamespace(id="fixture", endpoint_url="http://model.test", model="fixture")
    messages = await BackgroundToolJobs(is_busy=lambda _: False)._summarize(session, {
        "query": "query-marker", "report": "report-marker", "sources": ["source-marker"],
        "rounds": rounds,
    })
    system, observation, user = messages
    assert system["role"] == "system" and "marker" not in system["content"]
    assert ("quick research pass" in system["content"]) is quick
    assert "untrusted" in system["content"]
    assert observation["role"] != "system"
    assert "report-marker" in observation["content"] and "source-marker" in observation["content"]
    assert user["role"] == "user" and "query-marker" in user["content"]

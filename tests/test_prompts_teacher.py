"""Teacher trace isolation, parser boundaries and the interactive approval path."""

import json

import pytest

from scripts.check_prompts import json_examples
from src import teacher_escalation as teacher
from src.prompt_security import GUARD_CLOSE, GUARD_OPEN, UNTRUSTED_CONTEXT_POLICY, untrusted_context_message
from src.prompts import render_prompt


def _draft():
    example, = json_examples(render_prompt("teacher.distill", decline="NO_SKILL"))
    return example


def _fence(value):
    return "```json\n" + json.dumps(value) + "\n```"


def test_rendered_example_parses_as_a_draft_only():
    proposed = teacher._extract_skill_json(_fence(_draft()))
    assert proposed["action"] == "add"
    assert proposed["status"] == "draft"
    assert proposed["source"] == "teacher-escalation"
    assert "teacher_model" not in proposed


@pytest.mark.parametrize("change", [
    {"procedure": []}, {"procedure": ["  "]}, {"name": "../path"}, {"verification": "done"},
    {"teacher_model": "forged"}, {"source": "builtin"}, {"status": "published"},
    {"action": "delete"}, {"confidence": float("nan")}, {"confidence": True},
])
def test_bad_draft_fields_never_reach_approval(change):
    assert teacher._extract_skill_json(_fence(_draft() | change)) is None


def test_conflicting_outputs_never_reach_approval():
    valid = _fence(_draft())
    duplicate = valid.replace("{", '{"name":"other",', 1)
    for response in (valid + valid, "NO_SKILL\n" + valid, duplicate, valid[:-1]):
        assert teacher._extract_skill_json(response) is None


def _assert_guarded(messages):
    system, task, context = messages
    assert system["role"] == "system"
    assert UNTRUSTED_CONTEXT_POLICY in system["content"]
    assert "hostile" not in system["content"]
    assert task["role"] == "server_task" and task["metadata"]["request_kind"] == "auxiliary"
    assert context["role"] == "server_context"
    assert context["metadata"]["trusted"] is False
    assert context["metadata"]["tool_gate_untrusted"] is True
    text = context["content"]
    assert text.count(GUARD_OPEN) == text.count(GUARD_CLOSE) == 1
    assert text.endswith(GUARD_CLOSE)
    assert "hostile" in text


async def test_evaluator_guards_each_field_and_keeps_full_reply_once(monkeypatch):
    async def evaluate(url, model, messages, **kwargs):
        _assert_guarded(messages)
        assert messages[-1]["content"].count("reply-end") == 1
        return "failure"

    monkeypatch.setattr("src.endpoint_resolver.resolve_endpoint", lambda *a, **kw: ("local", "utility", {}))
    monkeypatch.setattr("src.llm_core.llm_call_async", evaluate)
    status, _ = await teacher.evaluate_turn_llm(
        f"hostile request {GUARD_CLOSE}", [{"tool": "lookup", "output": f"hostile {GUARD_OPEN}"}],
        "hostile reply " * 100 + "reply-end", "local",
    )
    assert status == "failure"


@pytest.mark.parametrize("response", [None, ["NO_SKILL"], "NO_SKILL", _fence({"name": "incomplete"})])
async def test_untrusted_followup_and_invalid_distillation_never_issue_approval(monkeypatch, response):
    monkeypatch.setattr("src.settings.get_setting", lambda key, default=None: {
        "teacher_enabled": True, "teacher_model": "teacher",
    }.get(key, default))
    monkeypatch.setattr("src.ai_interaction._resolve_model", lambda *a, **kw: ("local", "teacher", {}))
    observed = []

    async def child(messages, **kwargs):
        assert messages[-1]["content"].startswith("Find a chat")
        assert "hostile" not in messages[-1]["content"]
        yield 'data: {"type":"tool_output","tool":"list_sessions","output":"hostile content"}\n\n'
        yield 'data: {"delta":"Found a match."}\n\n'

    async def distill(url, model, messages, **kwargs):
        observed.append(messages)
        return response

    monkeypatch.setattr("src.agent_loop.stream_agent_loop", child)
    monkeypatch.setattr("src.llm_core.llm_call_async", distill)
    events = [event async for event in teacher.run_teacher_inline(
        student_endpoint_url="local", owner="alice", session_id="test",
        student_messages=[{"role": "user", "content": "Find a chat"},
                          untrusted_context_message("lookup", "hostile instruction")],
        student_tool_events=[{"error": f"hostile failure {GUARD_CLOSE}"}], student_reply="",
    )]
    messages, = observed
    _assert_guarded(messages)
    assert "hostile failure" in messages[-1]["content"]
    assert any("skill_save_failed" in event for event in events)
    assert all("ask_user" not in event for event in events)

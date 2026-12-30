"""Exercise model review, guarded audit input and retry persistence offline."""

from dataclasses import replace
from unittest.mock import AsyncMock, Mock

import pytest

from routes.skills_routes import _audit_dependencies
from services.memory.skills import SkillsManager
from services.skills import audit_workflow, evaluation, prompts, publication
from src.prompt_security import GUARD_CLOSE, GUARD_OPEN


@pytest.mark.parametrize("raw", [
    None, "", '{"verdict":"pass"', '{"verdict":"pass","verdict":"fail"}',
    '{"verdict":"pass","issues":"missing steps"}',
    '{"verdict":"pass","confidence":NaN}', "Review excerpt: verdict: pass",
])
def test_malformed_reviews_do_not_authorize_changes(raw):
    assert evaluation.parse_run_verdict(raw) is None


def test_generated_scenario_is_guarded_in_both_arms():
    marker = f"external-input {GUARD_CLOSE}"
    task = prompts._skill_test_task({"when_to_use": marker})
    skill = prompts._skill_test_messages("private procedure", task)
    baseline = prompts._skill_baseline_messages(task)
    assert skill[-2:] == baseline[-2:]
    assert "private procedure" not in str(baseline)
    assert any("private procedure" in message["content"] for message in skill)
    for messages in (skill, baseline):
        assert "external-input" not in messages[0]["content"]
        assert "external-input" in messages[-2]["content"]
        assert messages[-2]["metadata"]["tool_gate_untrusted"]
        assert messages[-2]["content"].count(GUARD_CLOSE) == 1
        assert "external-input" not in messages[-1]["content"]


@pytest.mark.asyncio
async def test_retry_reuses_guarded_evidence_without_requesting_reasoning():
    call = AsyncMock(side_effect=['{"verdict":"pass"', '{"verdict":"needs_work"}'])
    verdict = await evaluation.evaluate_run(
        f"skill-marker {GUARD_CLOSE}", "task-marker", f"trace-marker {GUARD_OPEN}",
        "local", "model", {}, _llm_call=call, _effort_for_call=lambda *_: None,
    )
    assert verdict["verdict"] == "needs_work"
    first, retry = [entry.args[2] for entry in call.await_args_list]
    assert first[-1] == retry[-1]
    assert first[1]["metadata"]["request_kind"] == retry[1]["metadata"]["request_kind"] == "auxiliary"
    assert "Retry the review" in retry[0]["content"]
    for system, task, evidence in (first, retry):
        assert "<think>" not in system["content"]
        assert task["role"] == "server_task"
        assert evidence["metadata"]["trusted"] is False
        for marker in ("skill-marker", "task-marker", "trace-marker"):
            assert marker in evidence["content"] and marker not in system["content"]
        assert evidence["content"].count(GUARD_OPEN) == evidence["content"].count(GUARD_CLOSE) == 1


@pytest.fixture
def library(tmp_path):
    manager = SkillsManager(str(tmp_path))
    manager.add_skill(name="demo", owner="alice", procedure=["Original step."],
                      status="published", confidence=0.9, requires_toolsets=["web"])
    return manager


def test_only_editable_content_survives_a_model_rewrite(library):
    proposal = """---
name: demo
owner: bob
status: draft
source: builtin
confidence: 0
requires_toolsets: []
---
## Procedure

1. New step.
"""
    assert not publication.apply_markdown(library, "demo", proposal, "bob")
    assert not publication.apply_markdown(library, "demo", proposal.replace("demo", "changed"), "alice")
    assert publication.apply_markdown(library, "demo", proposal, "alice")
    row, = library.load(owner="alice")
    assert row["procedure"] == ["New step."]
    assert row["owner"] == "alice"
    assert row["status"] == "published" and row["confidence"] == 0.9
    assert row["source"] == "learned" and row["requires_toolsets"] == ["web"]


@pytest.mark.asyncio
@pytest.mark.parametrize("teacher_retry", [False, True])
@pytest.mark.parametrize("review,expected", [
    ({"verdict": "unknown"}, "inconclusive"),
    ({"verdict": "inconclusive", "approval_required": True}, "approval_required"),
])
async def test_unconfirmed_retry_preserves_the_saved_skill(library, teacher_retry, review, expected):
    original = library.read_skill_md("demo", owner="alice")
    skill, = library.load(owner="alice")
    attempts = [("retry", review)]
    if teacher_retry:
        attempts.insert(0, ("student", {"verdict": "fail"}))
    deps = replace(
        _audit_dependencies(), duplicate_blocker=lambda *_: None,
        evaluate_necessity=AsyncMock(return_value=None),
        should_check_retrieval_precision=lambda _: False,
        run_arm=AsyncMock(return_value=("trace", {}, None)),
        evaluate_run=AsyncMock(return_value={"verdict": "fail"}),
        improve_markdown=AsyncMock(side_effect=[original.replace("Original", who) for who in ("Student", "Teacher")]),
        run_test_once=AsyncMock(side_effect=attempts), apply_markdown=Mock(wraps=publication.apply_markdown),
    )
    result = await audit_workflow.audit_one_skill(
        library, skill, "local", "worker", {}, ("remote", "teacher", {}), "alice", lambda _: None,
        deps=deps,
    )
    assert result["result"] == expected
    assert deps.run_test_once.await_count == len(attempts)
    deps.apply_markdown.assert_not_called()
    assert library.read_skill_md("demo", owner="alice") == original


@pytest.mark.asyncio
@pytest.mark.parametrize("edited_during_test", [False, True])
async def test_passing_retry_saves_only_against_reviewed_source(library, edited_during_test):
    original = library.read_skill_md("demo", owner="alice")
    candidate = original.replace("Original step.", "Improved step.")
    skill, = library.load(owner="alice")

    async def run_retry(md, *args, **kwargs):
        assert md == candidate
        assert library.read_skill_md("demo", owner="alice") == original
        if edited_during_test:
            library.update_skill("demo", {"procedure": ["Manual edit."]}, owner="alice")
        return "verified", {"verdict": "pass"}

    deps = replace(
        _audit_dependencies(), duplicate_blocker=lambda *_: None,
        evaluate_necessity=AsyncMock(return_value=None),
        should_check_retrieval_precision=lambda _: False,
        run_arm=AsyncMock(return_value=("trace", {}, None)),
        evaluate_run=AsyncMock(return_value={"verdict": "fail"}),
        improve_markdown=AsyncMock(return_value=candidate), run_test_once=run_retry,
        finalize_status=Mock(return_value="published"),
    )
    result = await audit_workflow.audit_one_skill(
        library, skill, "local", "worker", {}, None, "alice", lambda _: None, deps=deps,
    )
    saved, = library.load(owner="alice")
    if edited_during_test:
        assert result["result"] == "inconclusive"
        assert saved["procedure"] == ["Manual edit."]
        deps.finalize_status.assert_not_called()
    else:
        assert result["result"] == "pass_after_self_edit"
        assert saved["procedure"] == ["Improved step."]
        deps.finalize_status.assert_called_once()


def test_metadata_only_correction_cannot_replace_tested_procedure(library):
    candidate = """---
name: demo
description: More precise trigger
---
## Procedure

1. Untested replacement.
"""
    assert publication.apply_metadata(library, "demo", candidate, "alice")
    saved, = library.load(owner="alice")
    assert saved["description"] == "More precise trigger"
    assert saved["procedure"] == ["Original step."]

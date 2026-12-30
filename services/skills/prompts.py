"""Identical audit tasks and explicitly untrusted skill context."""

from src.prompts import PromptAssembler, render_messages


class _SkillScenario(str):
    """Skill-derived task text, distinct from a direct manual test request."""


def _skill_test_task(skill: dict) -> str:
    """Build the one shared task used by both sides of an audit comparison."""
    if not isinstance(skill, dict):
        skill = {}
    context = skill.get("when_to_use") or skill.get("description") or skill.get("name") or ""
    return _SkillScenario(str(context).strip() or "(general)")


def _skill_baseline_task(skill: dict) -> str:
    """Backward-compatible alias; both audit arms must receive identical text."""
    return _skill_test_task(skill)


def _arm_messages(task: str, md: str | None) -> list[dict]:
    assembler = PromptAssembler()
    if md is None:
        slots = [assembler.slot("skills.eval_baseline")]
    else:
        slots = [
            assembler.slot("skills.eval_test"),
            assembler.slot("skills.eval_procedure", procedure=md),
        ]
    if isinstance(task, _SkillScenario):
        slots.extend([
            assembler.slot("skills.eval_fixture", scenario=task),
            assembler.slot("skills.eval_request"),
        ])
    if isinstance(task, _SkillScenario):
        messages = render_messages(
            assembler.assemble(slots), mode="auxiliary", merge_system=True,
            auxiliary_task_slots=["skills.eval_request"],
        )
    else:
        messages = render_messages(assembler.assemble(slots), merge_system=True)
        for message in messages:
            if (message.get("metadata") or {}).get("trusted") is False:
                message["role"] = "server_context"
        messages.append({"role": "user", "content": task})
    return messages


def _skill_test_messages(md: str, task: str) -> list[dict]:
    return _arm_messages(task, md)


def _skill_baseline_messages(task: str) -> list[dict]:
    return _arm_messages(task, None)

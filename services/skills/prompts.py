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
    messages = render_messages(assembler.assemble(slots), merge_system=True)
    if not isinstance(task, _SkillScenario):
        messages.append({"role": "user", "content": task})
    return messages


def _skill_test_messages(md: str, task: str) -> list[dict]:
    return _arm_messages(task, md)


def _skill_baseline_messages(task: str) -> list[dict]:
    return _arm_messages(task, None)

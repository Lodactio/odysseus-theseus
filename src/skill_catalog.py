"""Shared presentation of the eligible skills returned by SkillsManager."""

from collections.abc import Iterable, Mapping

from services.memory.skill_lifecycle import SKILL_STATUS_DRAFT
from src.prompt_security import untrusted_context_message
from src.prompts import render_prompt


def format_skill_catalog(entries: Iterable[Mapping]) -> str:
    """Format editable rows for skill_context_message, never for the system role."""
    categories = {}
    for entry in entries:
        category = " ".join((entry.get("category") or "").split()) or "general"
        categories.setdefault(category, []).append(entry)
    if not categories:
        return ""

    # Only the static introduction is a trusted template. The complete result
    # (including the introduction) travels inside the caller's existing guard.
    lines = [render_prompt("skills.catalog"), ""]
    for category in sorted(categories):
        lines.append(f"* {category}")
        for entry in sorted(categories[category], key=lambda item: item["name"]):
            name = " ".join(entry["name"].split())
            description = " ".join((entry.get("description") or "").split())
            badge = " (draft)" if entry.get("status") == SKILL_STATUS_DRAFT else ""
            detail = f" — {description}" if description else ""
            lines.append(f"  * {name}{badge}{detail}")
    return "\n".join(lines)


def skill_context_message(catalog: str, *, matched: str | None = None) -> dict:
    """Keep distinct source labels for preface dropping and agent tool gates."""
    if matched is None:
        return untrusted_context_message("available skills index", catalog)
    return untrusted_context_message("skills", "\n\n".join(filter(None, (catalog, matched))))

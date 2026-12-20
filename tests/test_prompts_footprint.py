"""Assembled prompt diagnostics must retain source identity without content."""

from src.prompt_footprint import format_footprint, prompt_footprint
from src.prompts import PromptAssembler


def test_repeated_slots_aggregate_by_module_without_content(monkeypatch):
    import src.prompt_footprint as footprint

    def unexpected_classification(*args, **kwargs):
        raise AssertionError("assembled payload fell back to legacy prefix matching")

    monkeypatch.setattr(footprint, "classify_message", unexpected_classification)
    assembler = PromptAssembler()
    slots = [
        assembler.slot("email.source", slot_id=str(index), email_message=body)
        for index, body in enumerate(("private 你好", "second message"))
    ]
    payload = assembler.assemble(slots)
    parts = prompt_footprint(payload, tools=[{"name": "lookup"}])
    assert parts["email.source"] == {
        "messages": 2,
        "bytes": sum(len(slot.content.encode()) for slot in slots),
        "tokens": payload.prefixes[-1].estimated_tokens,
    }
    assert parts["tool_schemas"]["messages"] == 1
    assert "private" not in format_footprint(parts)

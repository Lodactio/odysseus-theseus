"""Email prompt assembly shared by interactive routes and scheduled actions."""

from src.prompts import PromptAssembler, render_messages


EMAIL_URGENCY_CATEGORY_TAGS = frozenset({
    "bills", "receipt", "travel", "calendar", "action-needed",
})
URGENCY_SCHEMA = {
    "type": "object",
    "required": ["score", "tags", "spam", "reason"],
    "properties": {
        "score": {"type": "integer", "minimum": 0, "maximum": 3},
        "tags": {
            "type": "array",
            "items": {"type": "string", "enum": sorted(EMAIL_URGENCY_CATEGORY_TAGS)},
            "maxItems": 4,
            "uniqueItems": True,
        },
        "spam": {"type": "boolean"},
        "reason": {"type": "string", "maxLength": 200},
    },
    "additionalProperties": False,
}


def translation_messages(*, sender: str, subject: str, body: str, target_language: str, auto: bool):
    assembler = PromptAssembler()
    return render_messages(assembler.assemble([
        assembler.slot("email.translate"),
        assembler.slot("email.source", email_message=f"From: {sender}\nSubject: {subject}\n\n{body}"),
        assembler.slot(
            "email.translate_request",
            mode="enabled" if auto else "disabled",
            target_language=target_language,
        ),
    ]), mode="auxiliary", merge_system=True,
        auxiliary_task_slots=["email.translate_request"],
        auxiliary_task_origins={"email.translate_request": {
            "mode": "user_configuration", "target_language": "user_configuration",
        }})


def style_messages(samples: list[str]):
    assembler = PromptAssembler()
    return render_messages(assembler.assemble([
        assembler.slot("email.style"),
        assembler.slot("email.source", email_message="\n\n---EMAIL---\n\n".join(samples)),
    ]), mode="auxiliary", merge_system=True)


def signature_messages(sender: str, bodies: list[str]):
    assembler = PromptAssembler()
    joined = "\n\n---NEXT EMAIL---\n\n".join(bodies)
    return render_messages(assembler.assemble([
        assembler.slot("email.signature"),
        assembler.slot("email.source", email_message=f"From: {sender}\n\n{joined}"),
    ]), mode="auxiliary", merge_system=True)


def urgency_messages(item: dict, rules: str):
    assembler = PromptAssembler()
    source = (
        f"From: {item.get('from', '')}\nSubject: {item.get('subject', '')}\n"
        f"Snippet:\n{item.get('body', '')}"
    )
    slots = [
        assembler.slot("email.urgency", allowed_tags=", ".join(sorted(EMAIL_URGENCY_CATEGORY_TAGS))),
        assembler.slot("email.source", email_message=source),
    ]
    if rules:
        slots.append(assembler.slot("email.urgency_preferences", rules=rules))
    return render_messages(assembler.assemble(slots), mode="auxiliary", merge_system=True)

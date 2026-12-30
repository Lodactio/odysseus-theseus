"""Per-message email triage for the background poller.

The poller labels each new message for two features: classification (tags and
a spam verdict) and calendar extraction (new events). Each used to be its own
model call. This module adds, following Inbox Zero's pipeline idea:

* deterministic rules that decide a label before any model is asked
  (``deterministic_spam_verdict``), and
* one combined structured call that returns every requested label as a JSON
  object (``build_combined_triage_messages`` / ``parse_combined_triage``).

A part of the combined answer that is missing or malformed is reported as
``None`` so the caller falls back to that feature's own call. The single-call
prompts are built here too, so both paths share the same instructions.
Summaries and reply drafts produce text, not labels, and stay separate.
"""

from __future__ import annotations

import email.utils
import json
import re

from src.prompts import PromptAssembler, render_messages

from .email_helpers import _strip_think

# Setting that turns the combined call on (default) or back into one call per
# feature.
COMBINED_SETTING = "email_triage_combined"

CLASSIFY_ALLOWED_TAGS = frozenset({
    "work", "personal", "urgent", "action-needed", "finance", "bills",
    "receipt", "legal", "travel", "newsletter", "marketing", "notification",
    "security", "social", "shopping", "calendar", "support",
})
_CLASSIFY_MAX_TAGS = 3
_REASON_MAX_CHARS = 200

CLASSIFY_SCHEMA = {
    "type": "object",
    "required": ["tags", "spam", "reason"],
    "additionalProperties": False,
    "properties": {
        "tags": {"type": "array", "minItems": 1, "maxItems": _CLASSIFY_MAX_TAGS,
                 "items": {"type": "string", "enum": sorted(CLASSIFY_ALLOWED_TAGS)}},
        "spam": {"type": "boolean"},
        "reason": {"type": "string", "maxLength": _REASON_MAX_CHARS},
    },
}


def _classification_slot(assembler: PromptAssembler):
    return assembler.slot(
        "email.classify", allowed_tags=", ".join(sorted(CLASSIFY_ALLOWED_TAGS)),
        max_tags=str(_CLASSIFY_MAX_TAGS),
    )


def _triage_messages(assembler: PromptAssembler, instructions: list, text: str) -> list[dict]:
    payload = assembler.assemble([
        *instructions,
        assembler.slot("email.source", email_message=text),
        assembler.slot("email.triage_request"),
    ])
    return render_messages(payload, mode="auxiliary", merge_system=True,
                           auxiliary_task_slots=["email.triage_request"])


def classification_messages(text: str) -> list[dict]:
    assembler = PromptAssembler()
    return _triage_messages(assembler, [_classification_slot(assembler)], text)


def calendar_messages(text: str) -> list[dict]:
    assembler = PromptAssembler()
    return _triage_messages(assembler, [assembler.slot("email.calendar")], text)


def urgency_messages(text: str) -> list[dict]:
    assembler = PromptAssembler()
    return _triage_messages(assembler, [assembler.slot("email.poll_urgency")], text)


def classification_system_prompt() -> str:
    return classification_messages("")[0]["content"]


def calendar_system_prompt() -> str:
    return calendar_messages("")[0]["content"]


def calendar_email_text(*, folder: str, is_sent: bool, sender: str, subject: str,
                        date: str, body: str) -> str:
    return (
        f"EMAIL_FOLDER: {folder} ({'sent by user' if is_sent else 'received'})\n"
        f"From: {sender}\nSubject: {subject}\nDate: {date}\n\n"
        f"{body}"
    )


# ── Deterministic rules ───────────────────────────────────────────────────

_AUTH_FAIL_RE = re.compile(r"\b(?:dmarc|spf|dkim)\s*=\s*(?:fail|softfail|permerror)\b", re.I)


def known_contact_addresses(owner: str | None) -> set[str]:
    """Lower-cased addresses from the owner's contacts.

    The CardDAV book is shared admin data, so (as for reply context) only an
    admin or single-user owner may use it. Any failure yields an empty set:
    the model then decides as before.
    """
    try:
        from src.tool_security import owner_is_admin_or_single_user
        if not owner_is_admin_or_single_user(owner or None):
            return set()
    except Exception:
        if owner:
            return set()
    try:
        from routes.contacts_routes import _fetch_contacts
        contacts = _fetch_contacts() or []
    except Exception:
        return set()
    out: set[str] = set()
    for contact in contacts:
        if not isinstance(contact, dict):
            continue
        raw = contact.get("emails")
        addrs = [str(a or "") for a in raw] if isinstance(raw, list) else []
        if contact.get("email"):
            addrs.append(str(contact.get("email")))
        out.update(a.strip().lower() for a in addrs if a and a.strip())
    return out


def deterministic_spam_verdict(msg, *, sender_addr: str, folder: str, is_self_mail: bool,
                               known_senders: set[str] | frozenset[str] = frozenset()):
    """Return ``(False, reason)`` when rules settle that a message is not spam.

    ``None`` means the rules cannot decide and the model is asked. Only "not
    spam" is ever decided here: bulk headers alone (List-Unsubscribe) are also
    on receipts and shipping notices, which the prompt keeps out of spam.
    """
    folder_l = (folder or "").lower()
    if is_self_mail or folder_l.startswith("sent") or "sent" in folder_l:
        return False, "own message"
    addr = (sender_addr or "").strip().lower()
    if addr and addr in known_senders:
        auth = " ".join(str(v) for v in (msg.get_all("Authentication-Results") or []))
        if not _AUTH_FAIL_RE.search(auth):
            return False, "sender is a saved contact"
    return None


# ── Shared normalisation ──────────────────────────────────────────────────

def _coerce_bool(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"true", "yes", "1", "spam"}
    return bool(value)


def normalize_classification(parsed: dict, *, is_automated: bool) -> tuple[list[str], bool, str]:
    """Return ``(tags, is_spam, reason)`` from a parsed classification object."""
    raw_tags = parsed.get("tags") or []
    if isinstance(raw_tags, str):
        raw_tags = [raw_tags]
    if not isinstance(raw_tags, list):
        raw_tags = []
    tags = [t.strip().lower().replace("_", "-") for t in raw_tags if isinstance(t, str)]
    tags = ["marketing" if t == "promo" else t for t in tags]
    tags = [t for t in tags if t in CLASSIFY_ALLOWED_TAGS][:_CLASSIFY_MAX_TAGS]
    if is_automated:
        tags = [t for t in tags if t != "urgent"]
    is_spam = _coerce_bool(parsed.get("spam"))
    reason = str(parsed.get("reason") or "")[:_REASON_MAX_CHARS]
    return tags, is_spam, reason


# ── Combined call ─────────────────────────────────────────────────────────

def build_combined_triage_messages(*, classify: bool, calendar: bool, folder: str, is_sent: bool,
                                   sender: str, subject: str, date: str, body: str) -> list[dict]:
    """Messages for one call that returns every requested label as JSON."""
    assembler = PromptAssembler()
    instructions = []
    keys = []
    if classify:
        keys.append('"classification"')
        instructions.append(_classification_slot(assembler))
    if calendar:
        keys.append('"events"')
        instructions.append(assembler.slot("email.calendar"))
    instructions.append(assembler.slot("email.triage", keys=", ".join(keys)))
    text = calendar_email_text(folder=folder, is_sent=is_sent, sender=sender,
                               subject=subject, date=date, body=body)
    return _triage_messages(assembler, instructions, text)


def _strip_fences(text: str) -> str:
    return re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.MULTILINE).strip()


def _json_objects(text: str):
    """Every complete JSON object embedded in ``text``, in order."""
    decoder = json.JSONDecoder()
    for idx, ch in enumerate(text):
        if ch != "{":
            continue
        try:
            parsed, _end = decoder.raw_decode(text[idx:])
        except ValueError:
            continue
        if isinstance(parsed, dict):
            yield parsed


def parse_combined_triage(raw: str, *, classify: bool, calendar: bool) -> dict:
    """Parse a combined answer into ``{"classification": dict|None, "events": list|None}``.

    A requested part that is absent or has the wrong shape is ``None``, so the
    caller makes that feature's own call instead.
    """
    result = {"classification": None, "events": None}
    text = _strip_fences(_strip_think(raw or ""))
    if not text:
        return result
    best = None
    for obj in _json_objects(text):
        if ("classification" in obj) or ("events" in obj):
            best = obj  # keep the last top-level answer
    if best is None:
        return result
    if classify:
        cls = best.get("classification")
        if isinstance(cls, dict) and "spam" in cls and isinstance(cls.get("tags", []), (list, str)):
            result["classification"] = cls
    if calendar:
        events = best.get("events")
        if isinstance(events, list):
            result["events"] = events
    return result


def sender_address(from_header: str) -> str:
    try:
        return email.utils.parseaddr(from_header or "")[1]
    except Exception:
        return ""

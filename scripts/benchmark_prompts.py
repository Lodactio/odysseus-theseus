"""Offline Email pilot benchmark. Run this script from each checkout's root."""

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))

from routes.email import email_helpers, email_triage
from src.prompt_footprint import prompt_footprint


def measure(messages):
    parts = prompt_footprint(messages)
    return {
        "messages": len(messages),
        "bytes": sum(part["bytes"] for part in parts.values()),
        "estimated_tokens": sum(part["tokens"] for part in parts.values()),
    }


def benchmark():
    sender = "sender@example.org"
    subject = "Planning"
    body = "Can we meet Friday at noon? Please confirm."
    classify = email_triage.classification_system_prompt()
    combined = email_triage.build_combined_triage_messages(
        classify=True, calendar=True, folder="INBOX", is_sent=False,
        sender=sender, subject=subject, date="2026-12-20", body=body,
    )
    reply = email_helpers._build_email_reply_messages(
        sender=sender, subject=subject, original_body=body, mailbox="owner@example.org",
    )
    summary = email_helpers._build_email_summary_messages(sender, subject, body)
    reply_text = "\n".join(message["content"] for message in reply)
    tags = set(re.findall(r"[a-z]+(?:-[a-z]+)*", classify.lower()))
    return {
        "classification_system": measure([{"role": "system", "content": classify}]),
        "combined": measure(combined),
        "reply": measure(reply),
        "summary": measure(summary),
        "checks": {
            "canonical_tags": email_triage.CLASSIFY_ALLOWED_TAGS <= tags and "promo" not in tags,
            "legacy_promo_readable": email_triage.normalize_classification(
                {"tags": ["promo"]}, is_automated=False,
            )[0] == ["marketing"],
            "neutral_punctuation": "use -- instead" not in reply_text.lower(),
            "reply_markers": all(marker in reply_text for marker in ("<<<REPLY>>>", "<<<END>>>")),
        },
    }


if __name__ == "__main__":
    print(json.dumps(benchmark(), indent=2))

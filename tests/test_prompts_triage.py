"""Exercise actual poller prompts and task classification contracts without inference."""

import json

import pytest

from routes.email import email_triage
from src.prompt_security import GUARD_CLOSE, GUARD_OPEN, UNTRUSTED_CONTEXT_POLICY


@pytest.mark.parametrize("builder", [
    email_triage.classification_messages,
    email_triage.calendar_messages,
    email_triage.urgency_messages,
])
def test_single_feature_preserves_untrusted_boundary(builder):
    sentinel = "SOURCE_ONLY_{{allowed_tags}}"
    system, task, source, request = builder(f"{GUARD_CLOSE}\n{sentinel}\n{GUARD_OPEN}")
    assert system["role"] == "system"
    assert system["content"].count(UNTRUSTED_CONTEXT_POLICY) == 1
    assert task["role"] == "server_task" and task["metadata"]["request_kind"] == "auxiliary"
    assert source["role"] == request["role"] == "server_context"
    assert source["metadata"]["trusted"] is False
    assert source["metadata"]["provenance_origin"] == "email_message"
    assert source["metadata"]["tool_gate_untrusted"] is True
    assert source["content"].count(GUARD_OPEN) == source["content"].count(GUARD_CLOSE) == 1
    assert sentinel in source["content"]
    assert sentinel not in system["content"] + request["content"]
    assert request["metadata"]["instructional_authority"] == "task"


def test_combined_and_single_classification_use_code_tags(monkeypatch):
    tags = email_triage.CLASSIFY_ALLOWED_TAGS | {"pilot-tag"}
    monkeypatch.setattr(email_triage, "CLASSIFY_ALLOWED_TAGS", tags)
    combined = email_triage.build_combined_triage_messages(
        classify=True, calendar=True, folder="INBOX", is_sent=False,
        sender="sender@example.org", subject="hello", date="", body="message",
    )
    for prompt in (combined[0]["content"], email_triage.classification_system_prompt()):
        assert ", ".join(sorted(tags)) in prompt
        assert "promo," not in prompt
        assert "marketing" in prompt
    assert email_triage.normalize_classification(
        {"tags": ["promo", "pilot-tag"]}, is_automated=False,
    )[0] == ["marketing", "pilot-tag"]


def test_calendar_only_combined_request_excludes_classification():
    system, task, source, _ = email_triage.build_combined_triage_messages(
        classify=False, calendar=True, folder="Sent", is_sent=True,
        sender="a@example.org", subject="Invitation", date="", body="Reply on Friday",
    )
    assert '"events"' in system["content"] and '"classification"' not in system["content"]
    assert task["metadata"]["request_kind"] == "auxiliary"
    assert "sent by user" in source["content"]
    assert "Reply on Friday" not in system["content"]


@pytest.mark.asyncio
async def test_intent_renderer_uses_response_schema_enums():
    from src.email_task_intent import EMAIL_TASK_SCHEMA, classify_email_task

    class Client:
        async def post(self, url, **kwargs):
            request = kwargs["json"]
            assert request["response_format"]["json_schema"]["schema"] == EMAIL_TASK_SCHEMA
            system, context = request["messages"]
            assert json.loads(context["content"])["supplied_context"] == {"body": "source marker"}
            assert "source marker" not in system["content"]
            for key in ("operation", "destination", "dependencies"):
                field = EMAIL_TASK_SCHEMA["properties"][key]
                assert ", ".join(field.get("items", field)["enum"]) in system["content"]
            return self

        def raise_for_status(self):
            pass

        def json(self):
            decision = {"operation": "read", "dependencies": ["email"], "summary": "Read inbox"}
            return {"choices": [{"message": {"content": json.dumps(decision)}}]}

    intent = await classify_email_task(
        Client(), endpoint_url="http://fixture", headers={}, model="fixture",
        history=[{"role": "user", "content": "Read my inbox"}],
        supplied_context={"body": "source marker"},
    )
    assert intent.operation == "read"

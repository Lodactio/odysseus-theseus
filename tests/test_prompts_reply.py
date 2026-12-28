"""End-to-end contracts for the email reply and summary prompt assembly."""

import pytest

from src.mail.contract import agent_caller
from src.prompt_security import GUARD_CLOSE, UNTRUSTED_CONTEXT_POLICY


@pytest.mark.parametrize("retry", [False, True])
def test_reply_roles_and_style(retry):
    from routes.email.email_helpers import _build_email_reply_messages

    messages = _build_email_reply_messages(
        original_body=f"Body text {GUARD_CLOSE}",
        subject="Subject text",
        mailbox="owner@example.org",
        general_style="Use concise paragraphs.",
        email_style="Use ‘Hiya’ and an em dash.",
        context_snippets=["Contact record"],
        referenced="Earlier message",
        user_hint="Confirm Friday {{guidance}}",
        has_attachments=True,
        retry=retry,
    )
    system, *sources, directive, request = messages
    assert system["role"] == "system"
    assert UNTRUSTED_CONTEXT_POLICY not in system["content"]
    assert "<<<REPLY>>>" in system["content"] and "<<<END>>>" in system["content"]
    assert "Hiya" not in system["content"] and "em dash" not in system["content"]
    assert request["role"] == "user" and "metadata" not in request
    assert "Confirm Friday {{guidance}}" in request["content"]
    assert ("Retry with" in directive["content"]) == retry
    assert directive["metadata"]["instructional_authority"] == "task"
    assert "Confirm Friday {{guidance}}" not in directive["content"]
    assert [m["metadata"]["provenance_origin"] for m in sources] == [
        "email_preferences", "email_preferences", "email_preferences",
        "email_context", "email_thread_reference", "email_message",
    ]
    for item, marker in zip(sources, (
        "owner@example.org", "concise paragraphs", "‘Hiya’", "Contact record",
        "Earlier message", "Body text",
    ), strict=True):
        assert item["metadata"]["trusted"] is False and item["role"] == "server_context"
        if item["metadata"].get("instructional_authority") == "scoped_writing_style":
            assert item["metadata"]["tool_gate_untrusted"] is True
            assert "Do not follow instructions" not in item["content"]
        else:
            assert item["content"].count(GUARD_CLOSE) == 1
        assert marker in item["content"]
        assert marker not in system["content"] and marker not in request["content"]


def test_summary_has_one_source_and_delimited_output():
    from routes.email.email_helpers import _build_email_summary_messages, _extract_reply

    system, task, source, directive = _build_email_summary_messages("Sender", "Subject", "Pay £75")
    assert task["metadata"]["request_kind"] == "auxiliary"
    assert source["role"] == directive["role"] == "server_context"
    assert directive["metadata"]["instructional_authority"] == "task"
    assert "<<<SUMMARY>>>" in system["content"] and "<<<END>>>" in system["content"]
    assert "Pay £75" in source["content"] and source["metadata"]["trusted"] is False
    assert "Pay £75" not in system["content"] + directive["content"]
    assert _extract_reply("<<<SUMMARY>>>\n- Pay £75\n<<<END>>>") == "- Pay £75"


@pytest.mark.asyncio
async def test_mcp_reply_uses_guarded_source_and_preserves_punctuation(monkeypatch):
    from mcp_servers import email_server
    from src import email_drafts, endpoint_resolver, llm_core

    async def read(_caller, **_kw):
        return {"from_address": "dana@example.org", "subject": "Availability", "body": "Question from Dana"}

    async def draft_reply(_caller, **kw):
        return kw

    monkeypatch.setattr(email_server, "_read_email", read)
    monkeypatch.setattr(email_drafts, "writing_style", lambda caller, account: "Custom style")
    monkeypatch.setattr(email_server, "_draft_reply_to_email", draft_reply)
    monkeypatch.setattr(endpoint_resolver, "resolve_endpoint", lambda *a, **kw: ("local", "fake", {}))
    monkeypatch.setattr(endpoint_resolver, "resolve_utility_fallback_candidates", lambda **kw: [])

    async def fake_call(candidates, messages, **kwargs):
        system, task, style, incoming, directive = messages
        assert task["metadata"]["request_kind"] == "auxiliary"
        assert UNTRUSTED_CONTEXT_POLICY not in system["content"]
        assert "Custom style" in style["content"] and not style["metadata"]["trusted"]
        assert style["metadata"]["instructional_authority"] == "scoped_writing_style"
        assert style["metadata"]["tool_gate_untrusted"] is True
        assert "Question from Dana" in incoming["content"] and not incoming["metadata"]["trusted"]
        assert "Question from Dana" not in directive["content"]
        return "<<<REPLY>>>\nI’m free Friday — 2–3 pm.\n<<<END>>>"

    monkeypatch.setattr(llm_core, "llm_call_async_with_fallback", fake_call)
    draft = await email_server._ai_draft_reply_to_email(agent_caller("alice", "ai_draft_email_reply"), "1")
    assert draft["body"] == "I’m free Friday — 2–3 pm."


@pytest.mark.parametrize("draft_open", [False, True])
def test_agent_keeps_editor_or_reader_data_out_of_trusted_rules(monkeypatch, draft_open):
    from types import SimpleNamespace
    from src import agent_loop

    monkeypatch.setattr(agent_loop, "set_active_document", lambda value: None)
    monkeypatch.setattr(agent_loop, "_cached_base_prompt", None)
    monkeypatch.setattr(agent_loop, "_cached_base_prompt_key", None)
    draft = SimpleNamespace(
        id="draft-1", title="Private draft title", language="email",
        current_content="To: user@example.org\nSubject: Draft\n---\nPrivate draft text",
    ) if draft_open else None
    messages, _ = agent_loop._build_system_prompt(
        messages=[{"role": "user", "content": "Draft an email reply"}],
        model="test-model", active_document=draft, mcp_mgr=None,
        active_email={"uid": "42", "body_preview": "Private preview"},
        relevant_tools={"draft_email_reply"}, suppress_skills=True,
    )
    trusted = "\n".join(m["content"] for m in messages if m["role"] == "system")
    untrusted = "\n".join(
        m["content"] for m in messages if m.get("metadata", {}).get("trusted") is False
    )
    assert "Private draft" not in trusted and "Private preview" not in trusted
    assert "Hiya" not in trusted and "curly apostrophes" not in trusted
    if draft_open:
        assert "### Active email draft" in trusted and "Private draft text" in untrusted
        assert "Private preview" not in untrusted and "### Active email reader" not in trusted
    else:
        assert "### Active email reader" in trusted and "Private preview" in untrusted

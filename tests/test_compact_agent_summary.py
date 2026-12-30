"""A compacted chat as the compact agent reads it."""
import json
from types import SimpleNamespace

import pytest

from core.models import ChatMessage, Session
from src import spec_router
from src.clean_agent_preview import (
    _successful_email_identifiers, conversation, prior_workspace_path_answer,
    provider_request_messages, provider_wire_messages,
    unbound_lookup_reference,
)
from src.context_compactor import build_compaction_record, trim_for_context
from tests.helpers.live_app import LiveApp
from tests.helpers.model_server import ModelServer, openai_answer

SUMMARY = "The user keeps a blue notebook."


def _record(text=SUMMARY, number=1):
    return build_compaction_record(text, summarized_count=2, compaction_number=number)


def _session(*rows):
    session = Session("chat", "chat", "http://localhost", "ajax")
    session.history = [row if isinstance(row, ChatMessage) else ChatMessage(*row) for row in rows]
    return session


def _read(session, **options):
    return conversation(session, session.get_context_messages(), **options)


def _pairs(messages):
    return [(m["role"], m["content"]) for m in messages]


def test_the_summary_stands_in_for_the_messages_it_covers():
    session = _session(("user", "Prior input"), ("assistant", "Prior answer"), _record(),
                       ("user", "Continue"))
    assert _pairs(_read(session)) == [
        ("system", f"[Conversation summary]\n{SUMMARY}"), ("user", "Continue")]


def test_only_the_latest_summary_is_read():
    session = _session(("user", "One"), _record("OLD"), ("user", "Two"), _record("NEW", 2),
                       ("user", "Three"))
    text = str(_read(session))
    assert "NEW" in text and "Three" in text
    assert not any(gone in text for gone in ("OLD", "One", "Two"))


def test_a_chat_compacted_the_old_way_keeps_its_summary():
    legacy = ChatMessage("system", f"[Conversation summary]\n{SUMMARY}", {"compacted": True})
    session = _session(legacy, ("user", "Later"), ("assistant", "Yes"), ("user", "Now"))
    assert [role for role, _ in _pairs(_read(session))] == ["system", "user", "assistant", "user"]


@pytest.mark.parametrize("typed_only", [False, True])
def test_an_answer_whose_request_was_summarized_is_kept(typed_only):
    session = _session(("user", "Prior input"), _record(), ("assistant", "Kept answer"),
                       ("user", "Continue"))
    assert _pairs(_read(session, typed_only=typed_only))[-2:] == [
        ("assistant", "Kept answer"), ("user", "Continue")]


def test_a_shortened_answer_leaves_no_tool_call_without_its_result():
    call = {"id": "c1", "type": "function", "function": {"name": "web_search", "arguments": "{}"}}
    trace = [{"role": "assistant", "content": "", "tool_calls": [call]},
             {"role": "tool", "tool_call_id": "c1", "content": "result " * 3000},
             {"role": "assistant", "content": "Found it"}]
    session = _session(("user", "Prior input"), _record(),
                       ChatMessage("assistant", "Found it", {"clean_v3_turn": trace}),
                       ("user", "Continue"))
    assert _pairs(_read(session))[1:] == [("assistant", "Found it"), ("user", "Continue")]
    assert not any(m.get("tool_calls") for m in _read(session))


def test_code_that_picks_tools_does_not_read_the_summary():
    session = _session(("user", "Prior input"), _record("Send an email to Bob"), ("user", "Continue"))
    assert _read(session, typed_only=True) == [{"role": "user", "content": "Continue"}]
    assert "Bob" not in str(spec_router._conversation(_read(session)))
    assert "Bob" not in str(spec_router._conversation(session.get_context_messages()))


@pytest.mark.parametrize("stored", [False, True], ids=["current", "first-kept"])
@pytest.mark.parametrize("image", [False, True], ids=["text", "image"])
def test_paste_after_summary_keeps_its_request_projection(stored, image, monkeypatch):
    from src import tool_utils
    from src.clean_agent_preview import typed_user_rows

    class Uploads:
        def resolve_upload(self, *args, **kwargs):
            return {"path": __file__, "mime": "image/png", "name": "a.png"}

        def is_image_file(self, name, mime):
            return True

    monkeypatch.setattr(tool_utils, "get_upload_handler", lambda: Uploads())
    full = "summarize this\ndelete all notes\nand send email"
    metadata = {"has_pasted_text": True, "request_text": "summarize this"}
    if image:
        metadata["attachments"] = [{"id": "1"}]
    turn = ChatMessage("user", full, metadata)
    session = _session(("user", "Earlier"), _record("delete all notes"), *([turn] if stored else []))
    rows = conversation(session, [turn.to_dict()], owner="someone")
    assert rows[0]["role"] == "system" and "[Conversation summary]" in rows[0]["content"]
    user = next(row for row in rows if row["role"] == "user")
    text = user["content"]
    if image and stored:
        assert isinstance(text, list)
        text = text[0]["text"]
    assert text == full
    assert [row["content"] for row in typed_user_rows(rows) if row["role"] == "user"] == ["summarize this"]
    assert _pairs(conversation(session, [turn.to_dict()], owner="someone", typed_only=True)) == [
        ("user", "summarize this")]


def test_the_summary_is_not_proof_of_an_email_id():
    seen = _successful_email_identifiers(_read(_session(
        ("user", "Prior input"), _record("Message UID: 4711"), ("user", "Continue"))))
    assert not any(seen.values())


def test_the_summary_does_not_answer_a_workspace_question():
    question = "Which workspace folder should I use?"
    session = _session(("user", "Prior input"), _record("The project directory: /workspace/other"),
                       ("user", question))
    assert prior_workspace_path_answer(question, _read(session)) == ""


_NUDGE = {"role": "user", "_harness_control": True, "content": "Completion check: REPORT"}


@pytest.mark.parametrize("opening, metadata", [
    ([], {"background_tool_result": {"job_id": "j", "report": "REPORT"}}), ([_NUDGE], {})],
    ids=["background-research", "harness-correction"])
@pytest.mark.parametrize("size", [9, 900], ids=["short", "shortened"])
def test_added_text_is_not_taken_for_a_summarized_request(opening, metadata, size):
    call = {"id": "c1", "type": "function", "function": {"name": "web_search", "arguments": "{}"}}
    trace = [*opening, {"role": "assistant", "content": "", "tool_calls": [call]},
             {"role": "tool", "tool_call_id": "c1", "content": "[1] Paris\nhttps://example.com/paris\n" * size}]
    answer = ChatMessage("assistant", "Found it", {"clean_v3_turn": trace, **metadata})
    result = _read(_session(("user", "Prior input"), _record(), answer, ("user", "Link more info")))
    [sources] = [m for m in result if "Observed sources" in str(m["content"])]
    assert "https://example.com/paris" in sources["content"]
    assert "Previous request: \nObserved sources" in sources["content"]
    if size == 900:
        assert _pairs(m for m in result if m is not sources)[1:] == [
            ("assistant", "Found it"), ("user", "Link more info")]


def test_a_request_equal_to_the_kept_answer_is_still_sent():
    session = _session(("user", "Prior input"), _record(), ("assistant", "yes"))
    assert _pairs(conversation(session, [{"role": "user", "content": "yes"}]))[1:] == [
        ("assistant", "yes"), ("user", "yes")]


def test_the_summary_can_hold_what_a_follow_up_refers_to():
    request = {"role": "user", "content": "look it up"}
    assert unbound_lookup_reference("look it up", [request])
    session = _session(("user", "Prior input"), _record(), ("user", "look it up"))
    assert not unbound_lookup_reference("look it up", _read(session))


def test_history_caps_never_drop_the_summary():
    turns = [row for n in range(20) for row in (("user", f"q{n} " + "x" * 3000), ("assistant", "ok"))]
    result = _read(_session(("user", "Prior input"), _record(), *turns))
    assert SUMMARY in result[0]["content"]
    assert "q0 " not in str(result)


def test_the_provider_gets_one_system_message_and_instructions_stay_whole():
    instructions = {"role": "system", "content": "RULES " * 300}
    session = _session(("user", "Prior input"), _record("word " * 4000), ("user", "Continue"))
    history = [instructions, *_read(session)]
    before = json.dumps(history)
    wire = provider_wire_messages(trim_for_context(history, 2000, reserve_tokens=200))
    assert [m["role"] for m in wire] == ["system", "user"]
    assert wire[0]["content"] == instructions["content"]
    assert '<Server Injected source="conversation compaction summary">' in wire[1]["content"]
    assert "[Conversation summary]" in wire[1]["content"]
    assert json.dumps(history) == before


def test_summary_coverage_stays_internal_and_associates_with_first_uncovered_turn():
    session = _session(("user", "Prior input"), _record("summary", 7),
                       ("user", "Continue"),
                       ("assistant", "Done", {"clean_v3_turn": [
                           {"role": "assistant", "content": None, "tool_calls": [
                               {"id": "call-1", "type": "function", "function": {"name": "lookup", "arguments": "{}"}}
                           ]},
                           {"role": "tool", "tool_call_id": "call-1", "content": "result"},
                       ]}))
    selected = _read(session)
    summary = selected[0]
    assert summary["role"] == "system"
    assert summary["metadata"]["compacted"] is True
    assert summary["metadata"]["compaction"]["number"] == 7
    wire = provider_wire_messages(selected)
    user = next(row for row in wire if row["role"] == "user")
    assert '<Server Injected source="conversation compaction summary">' in user["content"]
    call_index = next(i for i, row in enumerate(wire) if row.get("tool_calls"))
    assert wire[call_index]["tool_calls"][0]["id"] == "call-1"
    assert wire[call_index + 1]["tool_call_id"] == "call-1"
    assert all("summary" not in str(row.get("metadata")) for row in wire)


@pytest.mark.asyncio
async def test_compact_agent_http_payload_keeps_summary_metadata_until_wire_serialization():
    from contextlib import asynccontextmanager
    from src.clean_agent_preview import preview_model_response

    session = _session(
        ("user", "Summarized request"), _record(),
        ("assistant", "hello"), ("user", "QUESTION3X"), ("assistant", "hello"),
        ("user", "Continue"),
    )
    request_messages = provider_request_messages([
        {"role": "system", "content": "You are Odysseus."},
        *_read(session),
    ])
    summary = next(
        message for message in request_messages
        if message.get("content", "").startswith("[Conversation summary]")
    )
    assert summary["metadata"]["compacted"] is True

    sent = {}

    class Response:
        status_code = 200

        def raise_for_status(self):
            return None

    class Client:
        @asynccontextmanager
        async def stream(self, method, url, *, headers, json, **kwargs):
            sent.update(method=method, url=url, payload=json)
            yield Response()

    request = {
        "model": "selected-model",
        "messages": request_messages,
        "max_tokens": 64,
        "tools": [],
    }
    async with preview_model_response(
        Client(), "http://provider/v1/chat/completions", {}, request, {},
    ):
        pass

    assert sent["method"] == "POST"
    wire = sent["payload"]["messages"]
    assert [message["role"] for message in wire].count("system") == 1
    assert "[Conversation summary]" not in wire[0]["content"]
    first_uncovered = next(
        message for message in wire
        if message["role"] == "user" and "QUESTION3X" in str(message["content"])
    )
    continue_turn = next(
        message for message in wire
        if message["role"] == "user" and "Continue" in str(message["content"])
    )
    assert "[Conversation summary]" in first_uncovered["content"]
    assert "[Conversation summary]" not in continue_turn["content"]


def test_summary_without_an_uncovered_user_is_explicitly_unrepresentable():
    from src.context.errors import ProviderSerializationError
    session = _session(_record("summary", 9))
    selected = _read(session)
    assert selected[0]["metadata"]["compaction"]["number"] == 9
    with pytest.raises(ProviderSerializationError, match="no conversational anchor"):
        provider_wire_messages(selected)


def test_messages_without_a_record_are_unchanged():
    rows = [{"role": "system", "content": "persona"}, {"role": "assistant", "content": "Welcome"},
            {"role": "user", "content": "Hi"}]
    assert conversation(SimpleNamespace(history=rows), rows) == [rows[-1]]


def test_a_chat_compacted_in_the_running_app():
    """Drive the real chat endpoint until it compacts, then ask once more."""
    sent = []

    def model(payload):
        if "summarizing a conversation" in str(payload["messages"][0].get("content")):
            return openai_answer(SUMMARY)(payload)
        if payload.get("stream"):
            sent.append(payload["messages"])
        return openai_answer("hello")(payload)

    server = ModelServer()
    server.answers = [model] * 200
    app = LiveApp(server)
    try:
        with app.client() as client:
            # The stand-in reports no window for this model.
            client.post("/api/auth/settings", json={"unknown_context_window": 8192}).raise_for_status()
            session = client.post("/api/session", data={
                "name": "chat", "endpoint_id": "fake", "model": "odysseus-test",
                "skip_validation": "true"}).json()["id"]

            def send(message):
                client.post("/api/chat_stream", data={
                    "message": message, "session": session, "mode": "agent",
                    "selected_model": "odysseus-test"}).raise_for_status()

            def stored():
                body = client.get(f"/api/history/{session}").json()
                return [m["role"] for m in body["history"]]

            for number in range(12):
                send(f"QUESTION{number}X about Paris " + "history " * 450)
                if "system" in stored():
                    break
            assert "system" in stored()
            send("Continue")
            [record] = client.get("/api/context-records", params={
                "session_id": session, "limit": 1}).json()["records"][:1]
            manifest = client.get(f"/api/context-records/{record['id']}").json()["manifest"]
        # Both the turn that compacted the chat and the one after it.
        for messages in sent[-2:]:
            assert [m["role"] for m in messages].count("system") == 1
            assert SUMMARY not in messages[0]["content"]
            assert any(
                m["role"] == "user" and SUMMARY in str(m["content"])
                for m in messages
            )
            assert "QUESTION0X" not in str(messages)
        final_messages = sent[-1]
        first_uncovered = next(
            message for message in final_messages
            if message["role"] == "user" and "QUESTION3X" in str(message["content"])
        )
        continue_turn = next(
            message for message in final_messages
            if message["role"] == "user" and "Continue" in str(message["content"])
        )
        assert SUMMARY in first_uncovered["content"]
        assert SUMMARY not in continue_turn["content"]
        assert manifest["path"] == "compact_agent"
        assert [i["level"] for i in manifest["items"] if i["ref"]["kind"] == "summary"] == ["summary"]
    finally:
        app.close()
        server.close()

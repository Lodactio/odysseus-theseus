"""The record of a model request must match the bytes the server received,
and recording must not change those bytes.

A stand-in model server keeps every body. The checks read those bodies on
their own, without the code under test.
"""
import asyncio
from dataclasses import replace
from datetime import datetime
import hashlib
import json

import pytest

import src.llm_core as llm_core
from src.agent_loop import stream_agent_loop
from src.agent_runtime.authority import RequestAuthority
from src.agent_runtime.runtime_selection import COMPACT_PREVIEW_MODE
from src.context.recorder import Recorder
from src.context.types import ContextRequest, Purpose
from src.context_records import RecordStore
from src.execution.caller import Caller, CallerKind
from src.tool_policy import ToolPolicy
from src.tool_schemas import FUNCTION_TOOL_SCHEMAS
from src.turn_contract import resolve_full_inventory_contract
from tests.helpers.model_server import ModelServer, anthropic_answer, events, openai_answer, too_big

OWNER, CHAT = "ada", "chat-1"


@pytest.fixture
def server(monkeypatch):
    # The client belongs to one event loop, and each test runs its own.
    monkeypatch.setattr(llm_core, "_http_client", None)
    monkeypatch.setattr(llm_core, "_dead_hosts", {})
    stand_in = ModelServer()
    yield stand_in
    stand_in.close()


@pytest.fixture
def recorder(tmp_path):
    store = RecordStore(str(tmp_path / "records.db"))
    yield Recorder(store, redact=lambda text: text)
    store.close()


def _run_for(recorder, *, save_text=False):
    return recorder.run(ContextRequest(
        purpose=Purpose.CHAT_REPLY,
        caller=Caller(user=OWNER, kind=CallerKind.APP, chat_id=CHAT)), save_text=save_text)


def _records(recorder):
    """Every saved record, oldest first."""
    assert recorder.flush(10)
    entries = recorder.sink.list(OWNER, CHAT)
    return [recorder.sink.load(OWNER, entry["id"]) for entry in reversed(entries)]


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _assert_matches(record, body, offered):
    """``offered`` are texts the request could have held, in full or not at all."""
    manifest = record["manifest"]
    assert manifest["body_sha256"] == hashlib.sha256(body).hexdigest()
    assert manifest["body_bytes"] == len(body)
    payload = json.loads(body)
    assert len(manifest["parts"]) == len(payload["messages"]) + bool(payload.get("system"))
    sent = "\0".join(_strings(payload))
    included = {item["ref"]["version"] for item in manifest["items"]}
    left_out = {item["ref"]["version"] for item in manifest.get("left_out", ())}
    for text in offered:
        assert (_sha(text) in included, _sha(text) in left_out) == (text in sent, text not in sent), text[:40]


def _history(turns, words=200):
    messages = [{"role": "system", "content": "You are a careful guide to old cities."}]
    for turn in range(turns):
        messages.append({"role": "user", "content": f"Question {turn}: " + f"streets{turn} " * words,
                         "metadata": {"_db_id": f"row-{turn}"}})
        messages.append({"role": "assistant", "content": f"Answer {turn}: " + f"stones{turn} " * words})
    messages.append({"role": "user", "content": "And what should I see first tomorrow morning?"})
    return messages


def _texts(messages):
    return [message["content"] for message in messages]


async def _chat(server, messages, run, **options):
    if run is not None:
        run.offer(messages)
        run.begin("chat")
        options["context_run"] = run
    return [chunk async for chunk in llm_core.stream_llm_with_fallback(
        [(f"{server.url}/v1/chat/completions", "fake", {})], messages, max_tokens=256, **options)]


async def _native_agent(server, messages, run):
    return [chunk async for chunk in stream_agent_loop(
        f"{server.url}/v1/chat/completions", "fake", messages, max_rounds=3,
        relevant_tools={"read_file"}, owner=OWNER, session_id=CHAT, context_length=32000,
        request_authority=RequestAuthority.admitted_empty(owner=OWNER, session_id=CHAT),
        context_run=run)]


async def _compact_agent(server, messages, run):
    schemas = [item for item in FUNCTION_TOOL_SCHEMAS if item["function"]["name"] in {"read_file", "bash"}]
    contract = resolve_full_inventory_contract(schemas=schemas, policy=ToolPolicy())
    contract = replace(contract, selection_mode=COMPACT_PREVIEW_MODE)
    return [chunk async for chunk in stream_agent_loop(
        f"{server.url}/v1/chat/completions", "odysseus-test", messages, max_rounds=3,
        turn_contract=contract, tool_policy=ToolPolicy(), owner=OWNER, session_id=CHAT,
        disabled_tools=set(), context_length=32000,
        request_authority=RequestAuthority.admitted_empty(owner=OWNER, session_id=CHAT),
        context_run=run)]


PATHS = {"chat": _chat, "agent": _native_agent, "compact_agent": _compact_agent}


def _answers(path):
    """Agents get a tool round first. All of them are refused once for size."""
    # The compact agent answers with a file it read, so its call is a wrong one.
    arguments = {"path": "/nowhere/notes.txt"} if path == "agent" else {}
    tool = [] if path == "chat" else [openai_answer(tool=("read_file", arguments))]
    return [too_big(4000), *tool, openai_answer()]


@pytest.mark.parametrize("path", PATHS)
def test_a_refused_and_retried_request_matches_its_record(path, server, recorder):
    messages = _history(6)
    server.answers = _answers(path)
    asyncio.run(PATHS[path](server, messages, _run_for(recorder)))

    records = _records(recorder)
    assert len(records) == len(server.bodies) >= (2 if path == "chat" else 3)
    # The compact agent writes its own instructions and drops the chat's.
    for record, body in zip(records, server.bodies):
        _assert_matches(record, body, _texts(messages)[1:])
        assert record["manifest"]["path"] == path
    refused, retried = records[:2]
    assert refused["result"] == {"usage": {"reported": False, "input_meaning": "unknown"},
                                 "status": 400, "fit": "does_not_fit"}
    assert retried["manifest"]["fit"] == "reduced"
    assert {item["why"] for item in retried["manifest"]["left_out"]} >= {"space"}
    first, second = (json.loads(body) for body in server.bodies[:2])
    # The compact agent has only instructions and the question here. Neither is
    # cut, so its retry asks for a shorter answer instead.
    assert len(server.bodies[1]) < len(server.bodies[0]) or second["max_tokens"] < first["max_tokens"]


@pytest.mark.parametrize("path", PATHS)
def test_recording_does_not_change_the_requests(path, server, recorder, monkeypatch):
    # Prompts state the time.
    import src.clean_agent_preview as compact
    import src.user_time as user_time
    now = datetime.now().astimezone()

    class StoppedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(compact, "datetime", StoppedClock)
    monkeypatch.setattr(user_time, "datetime", StoppedClock)
    monkeypatch.setattr(user_time, "now_user_local", lambda *args, **kwargs: now)

    def send(run):
        server.bodies, server.answers = [], _answers(path)
        chunks = asyncio.run(PATHS[path](server, _history(6), run))
        llm_core._http_client = None
        return server.bodies, len(chunks)

    without = send(None)
    assert send(_run_for(recorder)) == without
    assert send(_run_for(recorder, save_text=True)) == without
    assert len(_records(recorder)) == 2 * len(without[0])


def test_every_round_of_an_agent_run_has_its_own_record(server, recorder):
    server.answers = _answers("agent")[1:]
    asyncio.run(_native_agent(server, _history(1), _run_for(recorder, save_text=True)))

    records = _records(recorder)
    manifests = [record["manifest"] for record in records]
    assert [(m["round"], m["sequence"]) for m in manifests] == [(1, 1), (2, 2)]
    assert len({m["run_id"] for m in manifests}) == 1
    second_round = json.loads(server.bodies[1])["messages"]
    assert any("notes.txt" in text for text in _strings(second_round))
    first_offer = json.loads(records[0]["full_text"])["offered_messages"]
    second_inspection = json.loads(records[1]["full_text"])
    assert second_inspection["offered_messages"] == first_offer
    assert any("notes.txt" in text for text in _strings(second_inspection["latest_offered_messages"]))


def test_compact_agent_offers_updated_candidates_on_later_rounds(server, recorder):
    server.answers = _answers("compact_agent")[1:]
    asyncio.run(_compact_agent(server, _history(1), _run_for(recorder, save_text=True)))

    records = _records(recorder)
    assert len(records) >= 2
    first = json.loads(records[0]["full_text"])
    second = json.loads(records[1]["full_text"])
    assert first["offered_messages"] == second["offered_messages"]
    assert any(message.get("role") == "tool" for message in second["latest_offered_messages"])


def _anthropic(server, monkeypatch):
    monkeypatch.setattr(llm_core, "_detect_provider", lambda url: "anthropic")
    return f"{server.url}/v1/messages"


async def _stream(url, messages, run):
    run.begin("chat")
    return [chunk async for chunk in llm_core.stream_llm(url, "fake", messages, context_run=run)]


def test_anthropic_input_tokens_are_labelled_as_excluding_the_cache(server, recorder, monkeypatch):
    server.answers = [anthropic_answer(
        start={"input_tokens": 12, "cache_read_input_tokens": 900, "cache_creation_input_tokens": 40,
               "output_tokens": 1},
        end={"output_tokens": 7})]
    messages = _history(1)
    asyncio.run(_stream(_anthropic(server, monkeypatch), messages, _run_for(recorder)))

    [record] = _records(recorder)
    _assert_matches(record, server.bodies[0], _texts(messages))
    usage = record["result"]["usage"]
    assert usage.pop("raw") == {"input_tokens": 12, "cache_read_input_tokens": 900,
                                "cache_creation_input_tokens": 40, "output_tokens": 7}
    assert usage == {"reported": True, "input_meaning": "excludes_cached", "input_tokens": 12,
                     "output_tokens": 7, "cache_read_tokens": 900, "cache_write_tokens": 40}


def test_anthropic_usage_survives_a_stream_that_breaks_off(server, recorder, monkeypatch):
    server.answers = [lambda payload: events([
        {"type": "message_start", "message": {"model": "claude", "usage": {"input_tokens": 12}}}], done=False)]
    asyncio.run(_stream(_anthropic(server, monkeypatch), _history(1), _run_for(recorder)))
    usage = _records(recorder)[0]["result"]["usage"]
    assert (usage["reported"], usage["input_tokens"], usage.get("output_tokens")) == (True, 12, None)


@pytest.mark.parametrize("stream", [True, False])
def test_openai_prompt_tokens_are_labelled_as_including_the_cache(stream, server, recorder):
    server.answers = [openai_answer(usage={
        "prompt_tokens": 950, "completion_tokens": 7, "prompt_tokens_details": {"cached_tokens": 900}})]
    run = _run_for(recorder)
    url = f"{server.url}/v1/chat/completions"
    if stream:
        asyncio.run(_stream(url, _history(1), run))
    else:
        asyncio.run(llm_core.llm_call_async(url, "fake", _history(1), context_run=run))

    usage = _records(recorder)[0]["result"]["usage"]
    assert usage["input_meaning"] == "includes_cached"
    assert (usage["input_tokens"], usage["output_tokens"], usage["cache_read_tokens"]) == (950, 7, 900)
    assert "cache_write_tokens" not in usage


def test_missing_usage_is_not_reported_as_zero(server, recorder, monkeypatch):
    asyncio.run(_stream(f"{server.url}/v1/chat/completions", _history(1), _run_for(recorder)))
    monkeypatch.setattr(llm_core, "_http_client", None)
    asyncio.run(_stream(_anthropic(server, monkeypatch), _history(1), _run_for(recorder)))

    assert [record["result"]["usage"] for record in _records(recorder)] == [
        {"reported": False, "input_meaning": "unknown"}] * 2


class _BrokenSink:
    def save(self, record):
        raise OSError("disk full")

    finish = save


def test_a_reply_arrives_when_the_record_cannot_be_saved(server):
    recorder = Recorder(_BrokenSink(), redact=lambda text: text)
    chunks = asyncio.run(_chat(server, _history(1), _run_for(recorder)))
    assert any('"hello"' in chunk for chunk in chunks)
    assert recorder.flush(10)


def test_full_text_is_kept_only_when_asked_for(server, recorder):
    messages = _history(1)
    asyncio.run(_chat(server, messages, _run_for(recorder)))
    llm_core._http_client = None
    asyncio.run(_chat(server, messages, _run_for(recorder, save_text=True)))

    without, with_text = _records(recorder)
    assert without["full_text"] is None
    for text in _texts(messages):
        assert text[:20] not in json.dumps(without)
    assert json.loads(with_text["full_text"])["request"] == json.loads(server.bodies[1])

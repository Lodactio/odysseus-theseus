"""Who can read records of model requests, how long they stay, and what they hold."""
import json
import random
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import src.context_records as context_records
from routes import context_record_routes
from src.chat_processor import ChatProcessor, MemoryUse
from src.context import wire
from src.context.builder import FoundItem
from src.context.recorder import Recorder, SavedRecord
from src.context.types import (
    ContextRequest, ItemRef, LeftOutWhy, Purpose, Reason, SourceReport, SourceState,
)
from src.context_records import RecordStore
from src.execution.caller import Caller, CallerKind

ROOT = Path(__file__).resolve().parents[1]
DAY = 86_400


@pytest.fixture
def settings(monkeypatch):
    values = {}
    monkeypatch.setattr("src.settings.get_setting", lambda key, default=None: values.get(key, default))
    return values


@pytest.fixture
def store(tmp_path, settings):
    records = RecordStore(str(tmp_path / "records.db"))
    yield records
    records.close()


def _record(record_id, *, owner="ada", chat="chat-1", age_days=0.0, started=None, trace=None):
    sent_at = time.time() - age_days * DAY
    manifest = {"path": "chat", "round": 1, "sequence": 1, "request": {}, "body_bytes": 10,
                "fit": "complete", "coverage": "unknown"}
    return SavedRecord(
        id=record_id, owner=owner, chat_id=chat, run_id="run", manifest=manifest,
        run_started_at=sent_at if started is None else started, sent_at=sent_at,
        trace=trace or {"id": record_id})


def _ids(store, owner="ada", chat="chat-1"):
    return [entry["id"] for entry in store.list(owner, chat)]


# ── Reading ──

@pytest.fixture
def web(store, monkeypatch):
    monkeypatch.setattr(context_record_routes, "store", store)
    app = FastAPI()

    @app.middleware("http")
    async def sign_in(request, call_next):
        request.state.current_user = request.headers.get("x-user")
        return await call_next(request)

    app.include_router(context_record_routes.setup_context_record_routes())
    return TestClient(app)


def test_another_user_cannot_read_a_record(store, web):
    store.save(_record("r1"))

    def read(user):
        headers = {"x-user": user}
        listed = web.get("/api/context-records", params={"session_id": "chat-1"}, headers=headers)
        return [r["id"] for r in listed.json()["records"]], web.get(
            "/api/context-records/r1", headers=headers).status_code

    assert read("ada") == (["r1"], 200)
    assert read("grace") == ([], 404)


def test_a_signed_out_caller_is_refused(store, web, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    store.save(_record("r1", owner=""))
    assert web.get("/api/context-records/r1").status_code == 401


# ── Deleting and renaming ──

def test_a_request_that_outlives_its_chat_leaves_no_record(store):
    store.save(_record("r1"))
    store.save(_record("other", chat="chat-2"))
    store.forget_chats(["chat-1"])
    store.save(_record("late"))
    assert _ids(store) == []
    assert _ids(store, chat="chat-2") == ["other"]


def test_a_deleted_account_leaves_nothing_for_the_next_one_with_its_name(store):
    before = time.time() - 1
    store.save(_record("r1"))
    store.forget_owner("Ada")
    store.save(_record("late", started=before))
    store.save(_record("new", started=time.time() + 1))
    assert _ids(store) == ["new"]


def test_records_follow_a_renamed_account(store):
    before = time.time() - 1
    store.save(_record("r1"))
    store.rename_owner("ada", "lovelace")
    store.save(_record("late", started=before))
    assert _ids(store) == []
    assert sorted(_ids(store, "lovelace")) == ["late", "r1"]


def test_clearing_an_unused_name_before_a_rename_keeps_running_work(store):
    before = time.time() - 1
    store.forget_owner("lovelace")
    store.rename_owner("ada", "lovelace")
    store.save(_record("late", started=before))
    assert _ids(store, "lovelace") == ["late"]


# ── Keeping ──

def test_old_records_go_and_details_go_first(store, settings):
    settings.update(context_record_days=10, context_record_trace_days=3)
    for name, age in (("new", 0), ("week", 7), ("month", 30)):
        store.save(_record(name, age_days=age))
    store.prune()
    assert _ids(store) == ["new", "week"]
    assert store.load("ada", "new")["trace"] == {"id": "new"}
    assert store.load("ada", "week")["trace"] is None


def test_the_oldest_records_go_when_space_runs_out(store, settings):
    settings["context_record_max_mb"] = 1
    noise = random.Random(1)
    for number in range(4):
        trace = {"noise": "".join(chr(noise.randrange(0x4e00, 0x9fff)) for _ in range(150_000))}
        store.save(_record(f"r{number}", age_days=(4 - number) / 100, trace=trace))
    kept = _ids(store)
    assert kept and kept[0] == "r3" and "r0" not in kept
    with sqlite3.connect(store.path) as db:
        assert db.execute("SELECT SUM(size) FROM context_records").fetchone()[0] <= 1024 * 1024


def test_nothing_is_recorded_when_the_setting_is_off(settings):
    start = dict(owner="ada", chat_id="c", purpose=Purpose.CHAT_REPLY, kind=CallerKind.APP)
    assert context_records.start_run(**start) is not None
    settings["context_record_enabled"] = False
    assert context_records.start_run(**start) is None


def test_saved_text_has_its_secrets_removed(store):
    recorder = Recorder(store, redact=context_records.recorder.redact)
    secret = "sk-" + "a1B2" * 12
    _send(recorder, [{"role": "user", "content": f"My key is {secret}"}], save_text=True)
    text = store.load("ada", _ids(store)[0])["full_text"]
    assert "My key is" in text and secret not in text


def test_opt_in_inspector_separates_history_selection_rendering_and_payload(store, web):
    from src.llm_core import _sanitize_llm_messages
    from src.prompt_security import untrusted_context_message

    recorder = Recorder(store, redact=context_records.recorder.redact)
    request = ContextRequest(purpose=Purpose.CHAT_REPLY,
                             caller=Caller(user='ada', kind=CallerKind.APP, chat_id='chat-1'))
    run = recorder.run(request, save_text=True)
    secret = 'sk-' + 'a1B2' * 12
    history = [{'role': 'user', 'content': [
        {'type': 'text', 'text': f'Explain {secret} data:audio/wav;base64,Vk9JQ0U='},
        {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,QUJDRA=='}},
        {'type': 'input_audio', 'input_audio': {'data': 'U0VDUkVUX0FVRElP', 'format': 'wav'}},
    ]}]
    context = untrusted_context_message('active editor document', 'Selected material')
    context['metadata']['association'] = 'following_user'
    offered = [context, *history]
    pdf = {'type': 'document', 'source': {'type': 'base64', 'media_type': 'application/pdf',
                                          'data': 'U0VDUkVUX1BERg=='}}
    run.original([*history, {'role': 'user', 'content': [pdf]}])
    run.offer(offered)
    run.offer(history)
    run.begin('chat')
    run.prepared(offered)
    rendered = _sanitize_llm_messages(offered)
    run.rendered(rendered)
    run.sent(SimpleNamespace(content=json.dumps({
        'model': 'm', 'messages': rendered, 'document': pdf,
        'other_media': {'file_data': 'U0VDUkVUX0ZJTEU=', 'b64_json': 'U0VDUkVUX0lNQUdF',
                        'inlineData': {'mimeType': 'application/pdf', 'data': 'R0VNSU5J'}},
    }).encode()))
    assert recorder.flush(10)

    record_id = _ids(store)[0]
    inspected = web.get(f'/api/context-records/{record_id}', headers={'x-user': 'ada'}).json()
    full_text = inspected['full_text']
    assert web.get(f'/api/context-records/{record_id}', headers={'x-user': 'grace'}).status_code == 404
    assert secret not in full_text and 'QUJDRA==' not in full_text and 'Vk9JQ0U=' not in full_text
    assert 'U0VDUkVUX0FVRElP' not in full_text
    assert all(item not in full_text for item in ('U0VDUkVUX1BERg==', 'U0VDUkVUX0ZJTEU=',
                                                   'U0VDUkVUX0lNQUdF', 'R0VNSU5J'))
    saved = json.loads(full_text)
    assert saved['original_history'][0]['role'] == 'user'
    assert saved['offered_messages'][0]['metadata']['association'] == 'following_user'
    assert saved['latest_offered_messages'][0]['role'] == 'user'
    assert saved['prepared_messages'][0]['metadata']['source'] == 'active editor document'
    injected = next(item for item in inspected['manifest']['items'] if item['source'] == 'active editor document')
    assert injected['association'] == 'following_user' and injected['tokens'] > 0
    assert 'Server Injected' in saved['rendered_messages'][0]['content'][-1]['text']
    assert saved['request']['messages'][0]['role'] == 'user'

    without_text = recorder.run(request, save_text=False)
    without_text.original(history)
    without_text.offer(offered)
    without_text.begin('chat')
    without_text.prepared(offered)
    without_text.rendered(rendered)
    without_text.sent(SimpleNamespace(content=json.dumps({'model': 'm', 'messages': rendered}).encode()))
    assert recorder.flush(10)
    assert store.load('ada', _ids(store)[0])['full_text'] is None


# ── What a record says ──

def _send(recorder, messages, *, prepare=lambda run: None, save_text=False):
    run = recorder.run(ContextRequest(
        purpose=Purpose.CHAT_REPLY, caller=Caller(user="ada", kind=CallerKind.APP, chat_id="chat-1")),
        save_text=save_text)
    prepare(run)
    run.begin("chat")
    run.prepared(messages)
    wire_messages = [{"role": m["role"], "content": m["content"]} for m in messages]
    run.sent(SimpleNamespace(content=json.dumps({"model": "m", "messages": wire_messages}).encode()))
    assert recorder.flush(10)


def test_a_found_item_is_included_only_if_its_text_was_sent(store):
    label = "retrieved documents"

    def found(part, text):
        return FoundItem(ItemRef("library_file", "/docs/a.md", part, part), text, label, label, Reason.RELEVANT)

    whole, cut, gone = "Lisbon has quiet museums. " * 3, "Porto has loud ones. " * 9, "Faro has none at all. " * 9
    carrier = f"Source: {label}\n{whole}\n{cut[:70]}"
    _send(Recorder(store, redact=str), [
        {"role": "user", "content": carrier, "metadata": {"source": label, "trusted": False}}],
        prepare=lambda run: run.found([found("1", whole), found("2", cut), found("3", gone)]))

    manifest = store.load("ada", _ids(store)[0])["manifest"]
    items = {i["ref"]["part"]: i for i in manifest["items"] if i["ref"]["kind"] == "library_file"}
    assert {part: item["level"] for part, item in items.items()} == {"1": "full", "2": "excerpt"}
    assert (items["2"]["bytes"], items["2"]["original_bytes"]) == (70, len(cut))
    [left_out] = manifest["left_out"]
    # Nothing said why it is missing, so the record doesn't guess.
    assert (left_out["ref"]["part"], left_out["why"]) == ("3", "unknown")
    assert manifest["has_untrusted_text"] is True


def test_search_queries_are_kept_only_with_the_full_text(store):
    def prepare(run):
        run.source(SourceReport("web search results", SourceState.SEARCHED), query="quiet museums")

    recorder = Recorder(store, redact=str)
    _send(recorder, [{"role": "user", "content": "Where to?"}], prepare=prepare)
    _send(recorder, [{"role": "user", "content": "Where to?"}], prepare=prepare, save_text=True)
    with_text, without = [store.load("ada", record_id) for record_id in _ids(store)]
    assert "quiet museums" not in json.dumps(without)
    assert "quiet museums" in with_text["full_text"]


def test_a_full_queue_marks_the_next_record_as_incomplete(store, monkeypatch):
    import src.context.recorder as module
    release = threading.Event()
    recorder = Recorder(store, redact=str)
    run = recorder.run(ContextRequest(
        purpose=Purpose.CHAT_REPLY, caller=Caller(user="ada", kind=CallerKind.APP, chat_id="chat-1")))
    run._later(release.wait)
    monkeypatch.setattr(module, "_MAX_WAITING_EVENTS", 0)
    run.stage("trim", [{"role": "user", "content": "a"}], [], why=LeftOutWhy.SPACE)
    monkeypatch.undo()
    run.begin("chat")
    run.sent(SimpleNamespace(content=b'{"messages": []}'))
    release.set()
    assert recorder.flush(10)
    assert store.load("ada", _ids(store)[0])["manifest"]["incomplete"] is True


# ── What the chat reports as found ──

class _Library:
    healthy = True

    def __init__(self, results=(), error=None):
        self.results, self.error = list(results), error

    def search(self, *_args, **_kwargs):
        if self.error:
            raise self.error
        return self.results


def _passage(**extra):
    return {"id": "x", "document": "Lisbon has quiet museums.", "similarity": 0.9,
            "metadata": {"source": "/docs/a.md", "chunk_id": 4}, **extra}


@pytest.mark.parametrize("library, state, found", [
    (_Library([_passage()]), SourceState.SEARCHED, 1),
    (_Library([_passage(search_type="keyword_fallback")]), SourceState.DEGRADED, 1),
    # The library returns nothing both when it finds nothing and when it fails.
    (_Library(), SourceState.UNKNOWN, 0),
    (_Library(error=RuntimeError("password=hunter2")), SourceState.UNAVAILABLE, 0),
])
def test_the_library_reports_how_its_search_went(library, state, found):
    use = MemoryUse()
    processor = ChatProcessor(memory_manager=None, personal_docs_manager=SimpleNamespace(rag_manager=library))
    processor.build_context_preface(
        "Which museums are quiet?", SimpleNamespace(endpoint_url="", model="m", headers={}),
        use_memory=False, memory_use=use)
    [(report, _query)] = use.sources
    assert report.state is state
    assert [item.ref for item in use.found] == [
        ItemRef("library_file", "/docs/a.md", wire.digest("Lisbon has quiet museums."), "4")] * found
    assert "hunter2" not in repr(report)


# ── Boundaries ──

def test_token_estimates_match_the_ones_used_for_trimming():
    from src.model_context import estimate_text_tokens
    for text in ("", "plain words", "naïve café", "東京の静かな美術館", "mixed 東京 text \U0001f600", "\ud800 broken"):
        assert wire.text_tokens(text) == estimate_text_tokens(text)


def test_the_context_package_needs_no_feature_code():
    script = (
        "import sys, src.context.types, src.context.wire, src.context.builder, src.context.recorder\n"
        "print([m for m in sys.modules if m.startswith(('src.', 'routes', 'core', 'services', 'sqlalchemy'))"
        " and not m.startswith(('src.context', 'src.execution', 'src.information'))])")
    result = subprocess.run([sys.executable, "-c", script], cwd=ROOT, capture_output=True, text=True, check=True)
    assert result.stdout.strip() == "[]"


# ── Role attribution and source labels ──

def _build_manifest(prepared, wire_messages, *, run_id="run-1"):
    from src.context.builder import RunState, view_of
    from src.context.types import Target

    state = RunState(run_id, ContextRequest(
        purpose=Purpose.CHAT_REPLY,
        caller=Caller(user="ada", kind=CallerKind.APP, chat_id="chat-1"),
    ))
    views = [view_of(m) for m in prepared]
    state.offer(views)
    state.prepared = views
    body = json.dumps({"model": "m", "messages": wire_messages}).encode()
    manifest, _trace, _payload = state.build("m-1", body, 1.0, Target())
    return manifest


def test_identical_user_and_assistant_text_maps_to_matching_roles():
    repeated = "Please repeat this exact sentence verbatim."
    prepared = [
        {"role": "user", "content": repeated, "metadata": {"_db_id": "u1"}},
        {"role": "assistant", "content": repeated, "metadata": {"_db_id": "a1"}},
    ]
    wire_messages = [
        {"role": "user", "content": repeated},
        {"role": "assistant", "content": repeated},
    ]

    manifest = _build_manifest(prepared, wire_messages)
    by_id = {item.ref.id: item for item in manifest.items}
    assert manifest.left_out == ()
    assert by_id["u1"].parts == (0,)
    assert manifest.parts[by_id["u1"].parts[0]].role == "user"
    assert by_id["a1"].parts == (1,)
    assert manifest.parts[by_id["a1"].parts[0]].role == "assistant"


def test_missing_assistant_or_tool_is_not_attributed_to_wrong_role():
    repeated = "Shared text across different roles in one request."
    # Assistant repeats user text, but only the user message is on the wire.
    manifest = _build_manifest(
        [
            {"role": "user", "content": repeated, "metadata": {"_db_id": "u1"}},
            {"role": "assistant", "content": repeated, "metadata": {"_db_id": "a1"}},
        ],
        [{"role": "user", "content": repeated}],
    )
    assert [item.ref.id for item in manifest.items] == ["u1"]
    assert [item.ref.id for item in manifest.left_out] == ["a1"]

    # Tool result shares text with a user message and call_id with assistant,
    # but no tool wire part is present (checks call_ids and find_text fallback).
    manifest_tool = _build_manifest(
        [
            {"role": "assistant", "content": "Calling tool.", "tool_calls": [
                {"id": "call-1", "type": "function", "function": {"name": "ping", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "call-1", "content": repeated},
            {"role": "user", "content": repeated, "metadata": {"_db_id": "u2"}},
        ],
        [
            {"role": "assistant", "content": "Calling tool.", "tool_calls": [
                {"id": "call-1", "type": "function", "function": {"name": "ping", "arguments": "{}"}}]},
            {"role": "user", "content": repeated},
        ],
    )
    assert [item.ref.kind for item in manifest_tool.left_out] == ["tool_result"]

    # Empty tool result must not match assistant tool_call sharing the same call_id.
    manifest_empty_tool = _build_manifest(
        [
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "call-2", "type": "function", "function": {"name": "noop", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "call-2", "content": ""},
        ],
        [{"role": "assistant", "content": "", "tool_calls": [
            {"id": "call-2", "type": "function", "function": {"name": "noop", "arguments": "{}"}}]}],
    )
    assert [item.ref.kind for item in manifest_empty_tool.left_out] == ["tool_result"]

    # Image-only assistant message must not match a user image message.
    img = {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}}
    manifest_img = _build_manifest(
        [
            {"role": "user", "content": [img], "metadata": {"_db_id": "u3"}},
            {"role": "assistant", "content": [img], "metadata": {"_db_id": "a3"}},
        ],
        [{"role": "user", "content": [img]}],
    )
    assert [item.ref.id for item in manifest_img.items] == ["u3"]
    assert [item.ref.id for item in manifest_img.left_out] == ["a3"]


def test_anthropic_tool_result_in_user_part_still_matches():
    manifest = _build_manifest(
        [
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "toolu_1", "type": "function", "function": {"name": "lookup", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "toolu_1", "content": "found 42"},
        ],
        [
            {"role": "assistant", "content": [
                {"type": "tool_use", "id": "toolu_1", "name": "lookup", "input": {}}]},
            {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "toolu_1", "content": "found 42"}]},
        ],
    )
    assert manifest.left_out == ()
    by_kind = {item.ref.kind: item for item in manifest.items}
    assert by_kind["message"].parts == (0,)
    assert by_kind["tool_result"].parts == (1,)


def test_datetime_context_source_label_is_preserved_in_metadata_only_records(store):
    from src.llm_core import _sanitize_llm_messages
    from src.user_time import current_datetime_context_message

    recorder = Recorder(store, redact=context_records.recorder.redact)
    request = ContextRequest(
        purpose=Purpose.CHAT_REPLY,
        caller=Caller(user="ada", kind=CallerKind.APP, chat_id="chat-1"),
    )
    dt_msg = current_datetime_context_message()
    user_msg = {"role": "user", "content": "What day is it tomorrow?", "metadata": {"_db_id": "u-dt"}}
    prepared = [dt_msg, user_msg]
    rendered = _sanitize_llm_messages(prepared)

    run = recorder.run(request, save_text=False)
    run.offer(prepared)
    run.begin("chat")
    run.prepared(prepared)
    run.sent(SimpleNamespace(content=json.dumps({"model": "m", "messages": rendered}).encode()))
    assert recorder.flush(10)

    loaded = store.load("ada", _ids(store)[0])
    assert loaded["full_text"] is None
    sources = {item["source"] for item in loaded["manifest"]["items"] if item["ref"]["kind"] == "context"}
    assert sources == {"current date and time"}

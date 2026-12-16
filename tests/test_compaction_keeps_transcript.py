"""Compaction records a summary but never deletes stored messages.

The model sees system messages + the latest summary + messages after it; the
stored transcript (UI, export, search, recall) keeps every message, also after
a restart.
"""

import json
import os
import uuid
from datetime import datetime, timedelta

import pytest

import core.database as cdb
import core.models as core_models
import core.session_manager as session_manager_module
import src.context_compactor as cc
from core.models import ChatMessage, Session, compaction_view
from tests.helpers.sqlite_db import make_temp_sqlite


BASE_TIME = datetime(2026, 1, 1, 12, 0, 0)


@pytest.fixture
def manager_db(monkeypatch):
    SessionLocal, engine, tmpfile = make_temp_sqlite(cdb.Base.metadata)
    monkeypatch.setattr(session_manager_module, "SessionLocal", SessionLocal)
    manager = session_manager_module.SessionManager.__new__(
        session_manager_module.SessionManager
    )
    manager.sessions = {}
    manager.upload_handler = None
    monkeypatch.setattr(core_models, "_SESSION_MANAGER_INSTANCE", manager)
    try:
        yield manager, SessionLocal
    finally:
        engine.dispose()
        tmpfile.close()
        try:
            os.unlink(tmpfile.name)
        except OSError:
            pass


@pytest.fixture
def fake_summary(monkeypatch):
    calls = []

    async def _summary(url, model, messages, **kwargs):
        calls.append(messages[1]["content"])
        return f"summary {len(calls)}"

    monkeypatch.setattr(cc, "resolve_endpoint", lambda *a, **k: (None, None, None))
    monkeypatch.setattr(cc, "effort_for_call", lambda *a, **k: None)
    monkeypatch.setattr(cc, "llm_call_async", _summary)
    monkeypatch.setattr(cc, "auto_compact_threshold_percent", lambda: 1)
    return calls


def _seed(SessionLocal, rows, *, step=timedelta(seconds=1)):
    """rows: (role, content, metadata) tuples, stored in order."""
    session_id = "compact-" + uuid.uuid4().hex
    db = SessionLocal()
    try:
        db.add(cdb.Session(
            id=session_id, owner="alice", name="Compaction", model="m",
            endpoint_url="http://localhost:1", archived=False, message_count=len(rows),
        ))
        for index, (role, content, metadata) in enumerate(rows):
            db.add(cdb.ChatMessage(
                id=f"row-{index:03d}", session_id=session_id, role=role, content=content,
                meta_data=json.dumps(metadata) if metadata else None,
                timestamp=BASE_TIME + step * index,
            ))
        db.commit()
    finally:
        db.close()
    return session_id


def _turns(count):
    return [
        ("user" if i % 2 == 0 else "assistant", f"message {i} " + "x" * 200, None)
        for i in range(count)
    ]


def _stored(SessionLocal, session_id):
    db = SessionLocal()
    try:
        return [
            (row.role, row.content, json.loads(row.meta_data) if row.meta_data else {})
            for row in db.query(cdb.ChatMessage)
            .filter(cdb.ChatMessage.session_id == session_id)
            .order_by(cdb.ChatMessage.timestamp)
            .all()
        ]
    finally:
        db.close()


def _restart(manager):
    manager.sessions = {}


async def _compact(session):
    messages = [{"role": "system", "content": "preset"}] + session.get_context_messages()
    return await cc.maybe_compact(session, "http://e", "m", messages, context_length=200)


def _contents(messages):
    return [m["content"] if isinstance(m, dict) else m.content for m in messages]


# --- model view -------------------------------------------------------------

def test_view_without_record_is_the_history():
    history = [ChatMessage("user", "a"), ChatMessage("assistant", "b")]
    assert compaction_view(history) == history


def test_view_shows_earlier_system_messages_latest_record_and_after():
    primer = ChatMessage("system", "primer")
    old_record = cc.build_compaction_record("old", summarized_count=2)
    new_record = cc.build_compaction_record("new", summarized_count=3, compaction_number=2)
    history = [
        primer, ChatMessage("user", "a"), ChatMessage("assistant", "b"), old_record,
        ChatMessage("user", "c"), ChatMessage("assistant", "d"), new_record,
        ChatMessage("user", "e"),
    ]
    view = compaction_view(history)
    assert [m.content for m in view] == ["primer", new_record.content, "e"]
    assert all(any(v is h for h in history) for v in view)


def test_legacy_record_leaves_history_unchanged():
    legacy = ChatMessage(
        "system", "[Conversation summary]\nold", {"compacted": True, "summarized_count": 4},
    )
    history = [legacy, ChatMessage("user", "a"), ChatMessage("assistant", "b")]
    assert compaction_view(history) == history


# --- auto compaction against the database -----------------------------------

async def test_auto_compaction_keeps_rows_and_survives_restart(manager_db, fake_summary):
    manager, SessionLocal = manager_db
    session_id = _seed(SessionLocal, _turns(8))
    session = manager.get_session(session_id)
    before = _stored(SessionLocal, session_id)

    compacted, _ctx, was_compacted = await _compact(session)
    assert was_compacted is True

    stored = _stored(SessionLocal, session_id)
    assert len(stored) == 9
    assert [r[:2] for r in stored if not r[2].get("compacted")] == [r[:2] for r in before]
    # Covered: preset system is not stored; 8 stored turns -> older half = 4.
    record_row = stored[4]
    assert record_row[2]["compacted"] is True
    assert record_row[2]["compaction"]["covers_through_id"] == "row-003"
    assert record_row[1] == "[Conversation summary]\nsummary 1"

    view = _contents(session.get_context_messages())
    assert view == [record_row[1]] + [content for _r, content, _m in before[4:]]
    # The prompt sent this turn matches what later turns rebuild from storage
    # (only the summary's heading wording differs, as before this change).
    sent = _contents(compacted)
    assert sent[0] == "preset" and sent[1].endswith("\nsummary 1")
    assert sent[2:] == view[1:]

    _restart(manager)
    reloaded = manager.get_session(session_id)
    assert len(reloaded.history) == 9
    assert _contents(reloaded.get_context_messages()) == view


async def test_second_compaction_folds_previous_summary(manager_db, fake_summary):
    manager, SessionLocal = manager_db
    session_id = _seed(SessionLocal, _turns(8))
    session = manager.get_session(session_id)
    await _compact(session)
    for i in range(8, 12):
        manager.add_message(session_id, ChatMessage(
            "user" if i % 2 == 0 else "assistant", f"message {i} " + "x" * 200,
        ))

    _compacted, _ctx, was_compacted = await _compact(session)
    assert was_compacted is True
    assert fake_summary[1].startswith("PREVIOUS SUMMARY: [Conversation summary]\nsummary 1")

    stored = _stored(SessionLocal, session_id)
    assert len(stored) == 14  # 12 turns + 2 records, nothing deleted
    view = session.get_context_messages()
    records = [m for m in view if (m.get("metadata") or {}).get("compacted")]
    assert len(records) == 1
    assert records[0]["content"].endswith("summary 2")
    assert records[0]["metadata"]["compaction"]["number"] == 2

    _restart(manager)
    assert _contents(manager.get_session(session_id).get_context_messages()) == _contents(view)


async def test_legacy_compacted_session_loads_and_compacts_again(manager_db, fake_summary):
    manager, SessionLocal = manager_db
    legacy = ("system", "[Conversation summary]\nlegacy", {"compacted": True, "summarized_count": 6})
    session_id = _seed(SessionLocal, [legacy] + _turns(8))
    session = manager.get_session(session_id)
    assert _contents(session.get_context_messages())[0] == "[Conversation summary]\nlegacy"
    assert len(session.get_context_messages()) == 9

    await _compact(session)
    assert "PREVIOUS SUMMARY: [Conversation summary]\nlegacy" in fake_summary[0]
    assert len(_stored(SessionLocal, session_id)) == 10
    view = _contents(session.get_context_messages())
    assert view[0] == "[Conversation summary]\nsummary 1"
    assert "[Conversation summary]\nlegacy" not in view


async def test_deferred_plan_applies_at_the_stored_boundary(manager_db, fake_summary):
    manager, SessionLocal = manager_db
    session_id = _seed(SessionLocal, _turns(8))
    session = manager.get_session(session_id)
    state = {}
    messages = [{"role": "system", "content": "preset"}] + session.get_context_messages()
    await cc.maybe_compact(
        session, "http://e", "m", messages, context_length=200,
        persist=False, compaction_state=state,
    )
    assert len(_stored(SessionLocal, session_id)) == 8
    # A turn lands before the winning route commits; the boundary is by id.
    manager.add_message(session_id, ChatMessage("user", "late"))
    assert cc.apply_compaction_state(session, state) is True
    stored = _stored(SessionLocal, session_id)
    assert len(stored) == 10
    assert stored[4][2]["compacted"] is True
    assert stored[-1][1] == "late"


def test_insert_keeps_order_when_neighbours_are_one_microsecond_apart(manager_db):
    manager, SessionLocal = manager_db
    session_id = _seed(SessionLocal, _turns(4), step=timedelta(microseconds=1))
    record = cc.build_compaction_record("tight", summarized_count=2)
    assert manager.insert_message_at(session_id, 2, record) is True
    _restart(manager)
    contents = [m.content for m in manager.get_session(session_id).history]
    assert contents[2] == "[Conversation summary]\ntight"
    assert contents[1].startswith("message 1") and contents[3].startswith("message 2")


def test_session_without_manager_gets_record_in_memory(monkeypatch):
    monkeypatch.setattr(core_models, "_SESSION_MANAGER_INSTANCE", None)
    session = Session(id="s", name="n", endpoint_url="u", model="m", history=[
        ChatMessage("user", "a"), ChatMessage("assistant", "b"),
        ChatMessage("user", "c"), ChatMessage("assistant", "d"),
    ])
    cc._update_session_history(session, 2, "mem", system_msg_count=0)
    assert [m.content for m in session.history][:2] == ["a", "b"]
    assert len(session.history) == 5
    assert [m["content"] for m in session.get_context_messages()] == [
        "[Conversation summary]\nmem", "c", "d",
    ]

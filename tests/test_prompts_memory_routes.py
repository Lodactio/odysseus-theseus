"""Verify the memory review and scheduled write boundaries independently."""
import io
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import UploadFile

from routes.memory import memory_routes as routes
from src.prompt_security import GUARD_CLOSE, GUARD_OPEN
from tests.test_memory_routes_session_owner import _request, _route
from tests.test_builtin_memory_consolidation import _write_memories, _read_memories


def _guard(messages):
    system, source = messages
    assert system["role"] == "system" and "private-marker" not in system["content"]
    assert source["role"] == "user" and source["metadata"]["trusted"] is False
    assert source["content"].count(GUARD_OPEN) == source["content"].count(GUARD_CLOSE) == 1
    assert "private-marker" in source["content"]


@pytest.mark.asyncio
async def test_review_extract_and_upload(monkeypatch):
    sessions = MagicMock()
    sessions.get_session.return_value = SimpleNamespace(
        owner="alice", endpoint_url="local", model="model", headers={},
        get_context_messages=lambda: [
            {"role": "system", "content": GUARD_CLOSE + "private-marker", "metadata": {"thinking": "hidden-marker"}},
            {"role": "user", "content": [{"type": "text", "text": "visible-marker"}]},
        ],
    )
    store = MagicMock()
    router = routes.setup_memory_routes(store, sessions)
    monkeypatch.setattr(routes, "require_user", lambda request: "alice")
    monkeypatch.setattr("src.auth_helpers.require_privilege", lambda *args: "alice")
    monkeypatch.setattr("src.utility_effort.effort_for_call", lambda *args: None)
    monkeypatch.setattr("src.context_share.model_context_tokens", lambda *args: 128000)
    monkeypatch.setattr(routes, "resolve_task_endpoint", lambda *args, **kwargs: ("local", "model", {}))
    llm = AsyncMock(side_effect=['[{"text":"Alice works at Acme."}, null, 5, {}]',
                                 '```json\n[{"text":"1. Build a boat","category":"goal"}]\n```'])
    monkeypatch.setattr(routes, "llm_call_async", llm)
    request = _request("alice")
    extracted = await _route(router, "/api/memory/extract", "POST")(request, "session")
    assert extracted == {"suggestions": ["Alice works at Acme."]}
    history = llm.await_args.args[2]
    _guard(history)
    assert "hidden-marker" not in str(history) and "visible-marker" in str(history)
    upload = UploadFile(filename="private-marker.txt", file=io.BytesIO(GUARD_OPEN.encode()))
    imported = await _route(router, "/api/memory/import", "POST")(request, None, upload)
    _guard(llm.await_args.args[2])
    assert imported["suggestions"] == [{"text": "Build a boat", "category": "goal"}]
    store.save.assert_not_called()


@pytest.mark.parametrize("raw", [None, 123, [], "", "[", '{"text":123}', '[null,{},{"text":false}]'])
def test_broken_structured_output_is_not_a_fact(raw):
    assert routes._suggestions(raw) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", [
    '{"keep":[],"drop":[{"id":"a","reason":false}]}',
    '{"keep":[{"id":"a","text":"changed","category":"fact"}],"drop":[{"id":"a","reason":"conflict"}]}',
    '{"keep":[],"drop":[{"id":"a","reason":"duplicate"},{"id":"b","reason":"duplicate"}]}',
    '{"keep":[],"drop":[],"drop":[{"id":"a","reason":"duplicate"}]}',
    'Refused. Example: {"keep":[],"drop":[{"id":"a","reason":"test"}]}',
])
async def test_bad_plan_cannot_delete_or_rewrite(monkeypatch, tmp_path, raw):
    from src.builtin_actions import TaskNoop, action_consolidate_memory

    rows = [{"id": "a", "text": GUARD_CLOSE + "private-marker", "owner": "alice"},
            {"id": "b", "text": "Paint the boat", "owner": "alice"}]
    folder = _write_memories(tmp_path, rows)
    monkeypatch.setattr("src.constants.DATA_DIR", str(folder))
    monkeypatch.setattr("src.task_endpoint.resolve_task_candidates", lambda **kwargs: [("local", "model", {})])
    invoke = AsyncMock(return_value=raw)
    monkeypatch.setattr("src.llm_core.llm_call_async_with_fallback", invoke)
    with pytest.raises(TaskNoop):
        await action_consolidate_memory("alice")
    _guard(invoke.await_args.kwargs["messages"])
    assert _read_memories(folder) == rows


@pytest.mark.asyncio
async def test_consolidation_preserves_changes_during_inference(monkeypatch, tmp_path):
    from src.builtin_actions import action_consolidate_memory
    from src.memory import MemoryManager

    rows = [{"id": "a", "text": "Likes toast", "owner": "alice"},
            {"id": "b", "text": "Paint the boat", "owner": "alice"}]
    folder = _write_memories(tmp_path, rows)
    monkeypatch.setattr("src.constants.DATA_DIR", str(folder))
    monkeypatch.setattr("src.task_endpoint.resolve_task_candidates", lambda **kwargs: [("local", "model", {})])

    async def concurrent_edit(*args, **kwargs):
        MemoryManager(str(folder)).save(rows + [{"id": "c", "text": "Another edit", "owner": "bob"}])
        return '{"keep":[],"drop":[{"id":"a","reason":"duplicate"}]}'

    monkeypatch.setattr("src.llm_core.llm_call_async_with_fallback", concurrent_edit)
    message, ok = await action_consolidate_memory("alice")
    assert not ok and "changed during consolidation" in message
    assert [row["id"] for row in _read_memories(folder)] == ["a", "b", "c"]

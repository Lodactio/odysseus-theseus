"""Backup import must dedup memories against the importing user only.

Comparing with every account's memories silently skipped one whose text matched
another user's, so the importing user lost their own data.
"""
import asyncio
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

import routes.backup_routes as br
from src.memory import MemoryStoreUnreadable


class _Req:
    def __init__(self, body):
        self._body = body

    async def json(self):
        return self._body


def _import(monkeypatch, memories, body, user="alice"):
    monkeypatch.setattr(br, "require_admin", lambda request: None)
    monkeypatch.setattr(br, "get_current_user", lambda request: user)
    skills = MagicMock()
    skills.load_all.return_value = []
    router = br.setup_backup_routes(memories, MagicMock(), skills)
    endpoint = next(r.endpoint for r in router.routes if r.path == "/api/import" and "POST" in r.methods)
    return asyncio.run(endpoint(_Req(body)))


def _texts(store, owner):
    return [entry["text"] for entry in store.memories.load(owner)]


def test_user_can_import_memory_matching_another_users_text(memory_store, monkeypatch):
    memory_store.memories.add("buy milk", owner="bob")
    _import(monkeypatch, memory_store.memories, {"memories": [{"text": "Buy Milk"}, "bad", {"text": 5}, {"text": " "}]})
    assert _texts(memory_store, "alice") == ["Buy Milk"]
    assert _texts(memory_store, "bob") == ["buy milk"]


def test_users_own_duplicate_is_still_skipped(memory_store, monkeypatch):
    memory_store.memories.add("buy milk", owner="alice")
    _import(monkeypatch, memory_store.memories, {"memories": [{"text": "Buy Milk"}, {"text": "New"}, {"text": "new"}]})
    assert _texts(memory_store, "alice") == ["buy milk", "New"]


def test_an_imported_memory_belongs_to_whoever_imports_it(memory_store, monkeypatch):
    """An export from another install names its accounts, which mean nothing here."""
    _import(monkeypatch, memory_store.memories, {"memories": [
        {"id": "m1", "text": "from elsewhere", "owner": "bob", "uses": 3, "pinned": True, "timestamp": 1700000000}]})
    entry, = memory_store.memories.load("alice")
    assert (entry["id"], entry["uses"], entry["pinned"], entry["timestamp"]) == ("m1", 3, True, 1700000000)
    assert _texts(memory_store, "bob") == []


def test_an_unavailable_store_is_said_and_not_written(monkeypatch):
    memories = MagicMock()
    memories.load.side_effect = MemoryStoreUnreadable("locked")
    with pytest.raises(HTTPException) as error:
        _import(monkeypatch, memories, {"memories": [{"text": "x"}]})
    assert error.value.status_code == 503
    memories.add_many.assert_not_called()

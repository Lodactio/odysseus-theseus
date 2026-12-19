"""Outgoing webhooks deliver only their owner's events.

Event payloads carry chat text, so an admin's hook must not receive another
account's chat.message. Legacy ownerless hooks and ownerless events count as
the primary admin's. With login off there is one operator, so nothing is
filtered.
"""
import asyncio
import os
import sys
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from tests.helpers.import_state import clear_module, preserve_import_state

with patch.dict(os.environ, {"DATABASE_URL": "sqlite:///:memory:"}), \
        preserve_import_state("src.database", "core.database"):
    clear_module("src.database")
    _core_database = sys.modules.get("core.database")
    if _core_database is not None and not getattr(_core_database, "__file__", None):
        clear_module("core.database")
    import src.webhook_manager as wm
    from core.database import Base, Webhook


@pytest.fixture
def hooks(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    engine = create_engine(f"sqlite:///{tmp_path / 'hooks.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(wm, "SessionLocal", factory)
    monkeypatch.setattr(wm, "_primary_admin", lambda: "admin")
    with factory() as db:
        for hook_id, owner in (("admin-hook", "admin"), ("alice-hook", "alice"), ("legacy-hook", None)):
            db.add(Webhook(id=hook_id, name=hook_id, url="https://example.com/h",
                           events="chat.message", is_active=True, owner=owner))
        db.commit()

    manager = wm.WebhookManager()
    delivered = []

    async def record(webhook_id, url, secret, event, payload):
        delivered.append(webhook_id)

    monkeypatch.setattr(manager, "_deliver", record)

    def fire(owner):
        delivered.clear()

        async def run():
            await manager.fire("chat.message", {"message": "secret"}, owner=owner)
            await asyncio.gather(*list(manager._bg_tasks))

        asyncio.run(run())
        return sorted(delivered)

    return fire


def test_user_event_reaches_only_that_users_hook(hooks):
    assert hooks("alice") == ["alice-hook"]


def test_admin_event_reaches_admin_and_legacy_hooks(hooks):
    assert hooks("admin") == ["admin-hook", "legacy-hook"]


def test_ownerless_event_counts_as_primary_admins(hooks):
    assert hooks(None) == ["admin-hook", "legacy-hook"]


def test_unknown_user_event_reaches_no_hook(hooks):
    assert hooks("mallory") == []


def test_login_off_delivers_every_event_to_every_hook(hooks, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "false")
    assert hooks("__odysseus_local__") == ["admin-hook", "alice-hook", "legacy-hook"]

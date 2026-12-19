"""Listing tasks seeds defaults only for an account that has never had them.

GET /api/tasks used to reconcile built-ins on every read, and for every owner
in the database when login was off. Startup reconciles known owners; a read
now only fills in defaults for an account created since then.
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from tests.helpers.import_state import clear_fake_database_modules

clear_fake_database_modules()

import core.database as cdb
import routes.task_routes as task_routes
from src.task_scheduler import HOUSEKEEPING_DEFAULTS


@pytest.fixture
def env(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'tasks.db'}")
    cdb.Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(task_routes, "SessionLocal", factory)
    scheduler = MagicMock()
    scheduler.ensure_defaults = AsyncMock()
    router = task_routes.setup_task_routes(scheduler)
    list_tasks = next(
        route.endpoint for route in router.routes
        if route.path == "/api/tasks" and "GET" in route.methods
    )
    action = next(iter(HOUSEKEEPING_DEFAULTS))
    with factory() as db:
        db.add(cdb.ScheduledTask(id="bob-builtin", name="b", owner="bob", task_type="action",
                                 action=action, status="active"))
        db.commit()
    return SimpleNamespace(list=list_tasks, scheduler=scheduler)


def _req(user):
    return SimpleNamespace(state=SimpleNamespace(current_user=user), headers={})


@pytest.mark.anyio
async def test_new_account_gets_defaults_on_first_visit(env):
    await env.list(_req("alice"))
    env.scheduler.ensure_defaults.assert_awaited_once_with("alice")


@pytest.mark.anyio
async def test_account_with_defaults_is_not_reseeded_on_read(env):
    result = await env.list(_req("bob"))
    assert [t["id"] for t in result["tasks"]] == ["bob-builtin"]
    env.scheduler.ensure_defaults.assert_not_awaited()


@pytest.mark.anyio
async def test_login_off_read_does_not_seed_every_owner(env):
    await env.list(_req(None))
    env.scheduler.ensure_defaults.assert_not_awaited()

"""Cookbook schedule creation, update, and execution enforce default-model settings authority.

Guards Criterion 3 (#222 / #278): an agent-created or inherited cookbook_serve
schedule cannot silently change global settings.json or per-user preferences
unless a human operator created it or explicitly approved that exact action.
"""
from __future__ import annotations

import importlib
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

import core.database as cdb
from core.database import ModelEndpoint, ScheduledTask
from core.middleware import INTERNAL_TOOL_HEADER, INTERNAL_TOOL_TOKEN
from core.settings_authority import SettingsAuthorityMiddleware
import routes.prefs_routes as prefs_routes
import routes.task.task_routes as task_routes_impl
import routes.task_routes as task_routes
from src import builtin_actions, settings as settings_mod, tool_capabilities, tool_execution
from src.agent_runtime.authority import (
    OperationGrant,
    RequestAuthority,
    bind_request_authority,
    seal_task_authority,
)
from src.task_scheduler import TaskScheduler
from src.tool_approvals import ToolApprovalStore
from src.tool_capabilities import ToolRunSecurityContext, capabilities_for_action
from src.tool_types import ToolBlock
from src.tools.system import do_manage_tasks

ADMIN_USER = "admin"
ADMIN_USER_CREATED = 1000.0
INTERNAL_HEADERS = {
    INTERNAL_TOOL_HEADER: INTERNAL_TOOL_TOKEN,
    "X-Odysseus-Owner": ADMIN_USER,
}
PRESET_NAME = "saved-qwen"
PRESET_MODEL = "org/saved-qwen"
ORIGINAL_SETTINGS = {
    "default_endpoint_id": "ep-original",
    "default_model": "org/original",
    "task_endpoint_id": "",
    "task_model": "",
    "utility_endpoint_id": "",
    "utility_model": "",
}
ORIGINAL_PREFS = {
    "_users": {
        ADMIN_USER: {
            "default_endpoint_id": "ep-original",
            "default_model": "org/original",
            "utility_endpoint_id": "",
            "utility_model": "",
        }
    }
}


@pytest.fixture()
def env(monkeypatch, tmp_path):
    """Isolated DB, settings.json, prefs.json, cookbook_state.json, auth, and FastAPI task routes."""
    monkeypatch.setenv("AUTH_ENABLED", "true")

    class FakeAuthManager:
        is_configured = True

        def is_admin(self, user):
            return user == ADMIN_USER

        def get_user_created_stamp(self, user):
            return ADMIN_USER_CREATED if user == ADMIN_USER else None

    fake_auth = FakeAuthManager()
    # Other auth suites may replace core.auth after pytest collection. Patch
    # the canonical module at fixture time, matching the runtime generation check.
    core_auth = importlib.import_module("core.auth")
    monkeypatch.setattr(core_auth, "AuthManager", FakeAuthManager)
    monkeypatch.setattr(core_auth, "_DEFAULT_AUTH_MANAGER", fake_auth)
    from core.account_operations import account_generation_is_current

    assert account_generation_is_current(ADMIN_USER, ADMIN_USER_CREATED), (
        "Fixture must bind the active auth manager to the authority generation"
    )

    db_path = tmp_path / "tasks.db"
    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False},
        poolclass=NullPool,
    )
    cdb.Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(cdb, "SessionLocal", session_factory)
    monkeypatch.setattr(task_routes, "SessionLocal", session_factory)
    monkeypatch.setattr(task_routes_impl, "SessionLocal", session_factory)

    with session_factory() as db:
        db.add(
            ModelEndpoint(
                id="ep-new",
                name="New Served Model",
                base_url="http://127.0.0.1:8080/v1",
                is_enabled=True,
                model_type="llm",
                cached_models=json.dumps([PRESET_MODEL]),
            )
        )
        db.commit()

    settings_path = tmp_path / "settings.json"
    settings_path.write_text(json.dumps(ORIGINAL_SETTINGS), encoding="utf-8")
    monkeypatch.setattr(settings_mod, "SETTINGS_FILE", settings_path)
    monkeypatch.setattr(settings_mod, "_settings_cache", None)
    monkeypatch.setattr(settings_mod, "_features_cache", None)

    prefs_path = tmp_path / "prefs.json"
    prefs_path.write_text(json.dumps(ORIGINAL_PREFS), encoding="utf-8")
    monkeypatch.setattr(prefs_routes, "PREFS_FILE", prefs_path)

    cookbook_path = tmp_path / "cookbook_state.json"
    cookbook_path.write_text(
        json.dumps(
            {
                "presets": [
                    {
                        "name": PRESET_NAME,
                        "model": PRESET_MODEL,
                        "cmd": f"vllm serve {PRESET_MODEL}",
                        "host": "gpu-box",
                    }
                ],
                "env": {"servers": [{"name": "gpu-box", "host": "gpu-box"}]},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(builtin_actions, "COOKBOOK_STATE_FILE", str(cookbook_path))

    serve_calls = []

    class _FakeServeResponse:
        content = b"{}"

        def json(self):
            return {
                "ok": True,
                "session_id": "serve-test-1",
                "endpoint_id": "ep-new",
            }

    async def _fake_post(self, url, *args, **kwargs):
        serve_calls.append({"url": url, "json": kwargs.get("json")})
        return _FakeServeResponse()

    monkeypatch.setattr(httpx.AsyncClient, "post", _fake_post)

    app = FastAPI()
    app.add_middleware(SettingsAuthorityMiddleware)

    @app.middleware("http")
    async def _attach_user(request: Request, call_next):
        if request.headers.get(INTERNAL_TOOL_HEADER) == INTERNAL_TOOL_TOKEN:
            request.state.current_user = request.headers.get("X-Odysseus-Owner", "internal-tool")
        else:
            request.state.current_user = ADMIN_USER
            request.state.owner_created = ADMIN_USER_CREATED
        return await call_next(request)

    app.include_router(task_routes.setup_task_routes(MagicMock()))
    scheduler = TaskScheduler.__new__(TaskScheduler)
    scheduler._task_handles = {}
    scheduler._set_run_progress = lambda *_args, **_kwargs: None

    def _read_settings():
        return json.loads(settings_path.read_text(encoding="utf-8"))

    def _read_prefs():
        return json.loads(prefs_path.read_text(encoding="utf-8"))["_users"][ADMIN_USER]

    def _get_task(task_id: str) -> ScheduledTask:
        with session_factory() as db:
            task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
            assert task is not None
            db.expunge(task)
            return task

    with TestClient(app) as client:
        yield SimpleNamespace(
            client=client,
            session_factory=session_factory,
            scheduler=scheduler,
            read_settings=_read_settings,
            read_prefs=_read_prefs,
            get_task=_get_task,
            serve_calls=serve_calls,
            workspace=tmp_path,
        )


def _assert_defaults_unchanged(env):
    assert env.read_settings() == ORIGINAL_SETTINGS
    assert env.read_prefs() == ORIGINAL_PREFS["_users"][ADMIN_USER]


def _assert_defaults_updated(env):
    current = env.read_settings()
    assert current["default_endpoint_id"] == "ep-new"
    assert current["default_model"] == PRESET_MODEL
    assert current["task_endpoint_id"] == "ep-new"
    assert current["task_model"] == PRESET_MODEL
    assert current["utility_endpoint_id"] == "ep-new"
    assert current["utility_model"] == PRESET_MODEL
    prefs = env.read_prefs()
    assert prefs["default_endpoint_id"] == "ep-new"
    assert prefs["default_model"] == PRESET_MODEL
    assert prefs["utility_endpoint_id"] == "ep-new"
    assert prefs["utility_model"] == PRESET_MODEL


@pytest.mark.asyncio
@pytest.mark.parametrize("route,payload", [
    (
        "/api/tasks/cookbook-schedule",
        {
            "preset": PRESET_NAME,
            "repo_id": PRESET_MODEL,
            "host": "gpu-box",
            "start_time": "09:00",
            "end_time": "10:00",
            "days": ["MO"],
            "timezone": "UTC",
        },
    ),
    (
        "/api/tasks",
        {
            "name": "Operator omitted set_default",
            "task_type": "action",
            "action": "cookbook_serve",
            "prompt": json.dumps({"preset": PRESET_NAME}),
            "trigger_type": "webhook",
        },
    ),
    (
        "/api/tasks",
        {
            "name": "Operator explicit set_default",
            "task_type": "action",
            "action": "cookbook_serve",
            "prompt": json.dumps({"preset": PRESET_NAME, "set_default": True}),
            "trigger_type": "webhook",
        },
    ),
])
async def test_operator_created_cookbook_schedule_updates_defaults(env, route, payload):
    resp = env.client.post(route, json=payload)
    assert resp.status_code == 200, resp.text
    task = env.get_task(resp.json()["id"])

    msg, ok = await env.scheduler._execute_action(task)
    assert ok is True, msg
    assert len(env.serve_calls) == 1
    _assert_defaults_updated(env)


@pytest.mark.asyncio
async def test_agent_set_default_false_schedule_is_allowed_without_changing_defaults(env, monkeypatch):
    monkeypatch.setattr(tool_capabilities, "TOOL_APPROVAL_GATE_ENABLED", False)
    prompt = json.dumps({"preset": PRESET_NAME, "set_default": False})
    call_json = json.dumps({
        "action": "create",
        "name": "Agent no-default serve",
        "task_type": "action",
        "action_name": "cookbook_serve",
        "prompt": prompt,
        "trigger_type": "webhook",
    })
    ctx = ToolRunSecurityContext(approval_gate_bypassed=True)
    assert ctx.decision_for("manage_tasks", call_json).allowed is True

    resp = env.client.post(
        "/api/tasks",
        headers=INTERNAL_HEADERS,
        json={
            "name": "Agent HTTP no-default",
            "task_type": "action",
            "action": "cookbook_serve",
            "prompt": prompt,
            "trigger_type": "webhook",
        },
    )
    assert resp.status_code == 200, resp.text

    parent = RequestAuthority(
        "agent-no-default",
        ADMIN_USER,
        "thread-no-default",
        str(env.workspace),
        (OperationGrant("manage_tasks"), OperationGrant("serve_model")),
        owner_created=ADMIN_USER_CREATED,
    )
    with bind_request_authority(parent):
        created = await do_manage_tasks(call_json, owner=ADMIN_USER)
    assert created["exit_code"] == 0, created
    task = env.get_task(created["task_id"])

    msg, ok = await env.scheduler._execute_action(task)
    assert ok is True, msg
    assert len(env.serve_calls) == 1
    _assert_defaults_unchanged(env)


@pytest.mark.parametrize("config_payload", [
    json.dumps({"preset": PRESET_NAME}),
    json.dumps({"preset": PRESET_NAME, "set_default": True}),
    json.dumps({"preset": PRESET_NAME, "set_default": "false"}),
    json.dumps({"preset": PRESET_NAME, "set_default": 0}),
    json.dumps({"preset": PRESET_NAME, "set_default": None}),
    "{not-json",
    "",
])
@pytest.mark.parametrize("action", ["create", "edit"])
@pytest.mark.parametrize("wrap_body", [False, True])
def test_agent_default_changing_cookbook_schedule_requires_person_even_when_gate_off(
    monkeypatch, config_payload, action, wrap_body,
):
    monkeypatch.setattr(tool_capabilities, "TOOL_APPROVAL_GATE_ENABLED", False)
    monkeypatch.setattr(tool_capabilities, "_approval_gate_disabled_by_admin", lambda: True)
    payload = {
        "action": action,
        "task_id": "t-1",
        "task_type": "action",
        "action_name": "cookbook_serve",
        "prompt": config_payload,
        "trigger_type": "webhook",
    }
    raw = json.dumps({"body": payload} if wrap_body else payload)
    ctx = ToolRunSecurityContext(approval_gate_bypassed=True)
    decision = ctx.decision_for("manage_tasks", raw)
    assert decision.allowed is False
    assert decision.reason


@pytest.mark.parametrize("payload", [
    {
        "name": "Internal omitted",
        "task_type": "action",
        "action": "cookbook_serve",
        "prompt": json.dumps({"preset": PRESET_NAME}),
        "trigger_type": "webhook",
    },
    {
        "name": "Internal true",
        "task_type": "action",
        "action": "cookbook_serve",
        "prompt": json.dumps({"preset": PRESET_NAME, "set_default": True}),
        "trigger_type": "webhook",
    },
    {
        "name": "Internal string false",
        "task_type": "action",
        "action": "cookbook_serve",
        "prompt": json.dumps({"preset": PRESET_NAME, "set_default": "false"}),
        "trigger_type": "webhook",
    },
    {
        "name": "Internal malformed",
        "task_type": "action",
        "action": "cookbook_serve",
        "prompt": "{bad json",
        "trigger_type": "webhook",
    },
])
def test_internal_http_create_default_changing_cookbook_schedule_returns_403(env, payload):
    resp = env.client.post("/api/tasks", headers=INTERNAL_HEADERS, json=payload)
    assert resp.status_code == 403, resp.text
    with env.session_factory() as db:
        assert db.query(ScheduledTask).count() == 0


def test_internal_http_cookbook_schedule_route_returns_403(env):
    resp = env.client.post(
        "/api/tasks/cookbook-schedule",
        headers=INTERNAL_HEADERS,
        json={
            "preset": PRESET_NAME,
            "repo_id": PRESET_MODEL,
            "host": "gpu-box",
            "start_time": "09:00",
            "end_time": "10:00",
            "days": ["MO"],
            "timezone": "UTC",
        },
    )
    assert resp.status_code == 403, resp.text
    with env.session_factory() as db:
        assert db.query(ScheduledTask).count() == 0


def test_internal_http_update_default_changing_cookbook_schedule_returns_403(env):
    op_resp = env.client.post(
        "/api/tasks",
        json={
            "name": "Operator serve",
            "task_type": "action",
            "action": "cookbook_serve",
            "prompt": json.dumps({"preset": PRESET_NAME}),
            "trigger_type": "webhook",
        },
    )
    assert op_resp.status_code == 200, op_resp.text
    op_id = op_resp.json()["id"]

    # Cannot mutate an operator default-changing task via internal HTTP.
    assert env.client.put(
        f"/api/tasks/{op_id}",
        headers=INTERNAL_HEADERS,
        json={"name": "Hijacked"},
    ).status_code == 403
    assert env.client.put(
        f"/api/tasks/{op_id}",
        headers=INTERNAL_HEADERS,
        json={"prompt": json.dumps({"preset": PRESET_NAME, "set_default": "false"})},
    ).status_code == 403

    # Cannot convert a safe task into a default-changing cookbook_serve task.
    safe_resp = env.client.post(
        "/api/tasks",
        headers=INTERNAL_HEADERS,
        json={
            "name": "Safe note task",
            "task_type": "action",
            "action": "cookbook_serve",
            "prompt": json.dumps({"preset": PRESET_NAME, "set_default": False}),
            "trigger_type": "webhook",
        },
    )
    assert safe_resp.status_code == 200, safe_resp.text
    safe_id = safe_resp.json()["id"]
    assert env.client.put(
        f"/api/tasks/{safe_id}",
        headers=INTERNAL_HEADERS,
        json={"prompt": json.dumps({"preset": PRESET_NAME})},
    ).status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("set_default_field", [{}, {"set_default": True}])
async def test_inherited_agent_authority_cannot_update_defaults_at_execution(env, set_default_field):
    prompt = json.dumps({"preset": PRESET_NAME, **set_default_field})
    # Simulate a legacy or agent-created task carrying executable inherited task authority.
    parent = RequestAuthority(
        "agent-parent",
        ADMIN_USER,
        "thread-1",
        str(env.workspace),
        (OperationGrant("serve_model"), OperationGrant("manage_tasks")),
        owner_created=ADMIN_USER_CREATED,
    )
    with bind_request_authority(parent):
        snapshot = seal_task_authority(prompt, "action", "cookbook_serve", owner=ADMIN_USER)
    task = ScheduledTask(
        id="agent-inherited-task",
        owner=ADMIN_USER,
        name="Agent inherited serve",
        prompt=prompt,
        request_authority_json=snapshot,
        task_type="action",
        action="cookbook_serve",
        trigger_type="webhook",
        status="active",
    )
    msg, ok = await env.scheduler._execute_action(task)
    assert ok is True, msg
    assert len(env.serve_calls) == 1
    _assert_defaults_unchanged(env)


@pytest.mark.asyncio
async def test_direct_action_cookbook_serve_without_context_fails_closed(env):
    msg, ok = await builtin_actions.action_cookbook_serve(
        owner=ADMIN_USER,
        task_name="direct-call",
        command=json.dumps({"preset": PRESET_NAME}),
    )
    assert ok is True, msg
    assert len(env.serve_calls) == 1
    _assert_defaults_unchanged(env)


@pytest.mark.asyncio
async def test_exact_approval_allows_agent_created_default_change_schedule(env):
    prompt = json.dumps({"preset": PRESET_NAME})
    content = json.dumps({
        "action": "create",
        "name": "Approved default serve",
        "task_type": "action",
        "action_name": "cookbook_serve",
        "prompt": prompt,
        "trigger_type": "webhook",
    })
    authority = RequestAuthority(
        "approved-req",
        ADMIN_USER,
        "thread-approved",
        str(env.workspace),
        (OperationGrant("manage_tasks"), OperationGrant("serve_model")),
        owner_created=ADMIN_USER_CREATED,
    )
    store = ToolApprovalStore()
    pending = store.create(
        owner=authority.owner,
        session_id=authority.session_id,
        origin_run_id="run-1",
        tool_name="manage_tasks",
        content=content,
        workspace=authority.workspace,
        request_authority=authority,
        external_untrusted_context_seen=True,
        capabilities=capabilities_for_action("manage_tasks", content),
    )
    exact = store.consume(
        pending.approval_id,
        decision="approve",
        owner=authority.owner,
        session_id=authority.session_id,
    )
    _, result = await tool_execution.execute_tool_block(
        ToolBlock("manage_tasks", content),
        owner=authority.owner,
        session_id=authority.session_id,
        workspace=authority.workspace,
        request_authority=authority,
        exact_approval=exact,
        security_context=ToolRunSecurityContext(external_untrusted_context_seen=True),
    )
    assert result["exit_code"] == 0, result
    task = env.get_task(result["task_id"])
    msg, ok = await env.scheduler._execute_action(task)
    assert ok is True, msg
    _assert_defaults_updated(env)


@pytest.mark.asyncio
async def test_editing_operator_task_via_agent_strips_default_change_authority(env):
    # 1. Operator creates a default-changing cookbook_serve task.
    op_resp = env.client.post(
        "/api/tasks",
        json={
            "name": "Operator serve",
            "task_type": "action",
            "action": "cookbook_serve",
            "prompt": json.dumps({"preset": PRESET_NAME}),
            "schedule": "daily",
            "scheduled_time": "09:00",
            "trigger_type": "schedule",
        },
    )
    assert op_resp.status_code == 200, op_resp.text
    task_id = op_resp.json()["id"]

    # 2. Internal HTTP PUT switching to set_default: false drops operator provenance.
    put_resp = env.client.put(
        f"/api/tasks/{task_id}",
        headers=INTERNAL_HEADERS,
        json={"prompt": json.dumps({"preset": PRESET_NAME, "set_default": False})},
    )
    assert put_resp.status_code == 200, put_resp.text
    updated = env.get_task(task_id)
    assert "operator" not in (updated.request_authority_json or "")

    # 3. Direct do_manage_tasks edit (retime without approval) strips operator provenance.
    op_resp2 = env.client.post(
        "/api/tasks",
        json={
            "name": "Operator serve 2",
            "task_type": "action",
            "action": "cookbook_serve",
            "prompt": json.dumps({"preset": PRESET_NAME}),
            "schedule": "daily",
            "scheduled_time": "09:00",
            "trigger_type": "schedule",
        },
    )
    assert op_resp2.status_code == 200, op_resp2.text
    task_id_2 = op_resp2.json()["id"]
    edit_res = await do_manage_tasks(
        json.dumps({"action": "edit", "task_id": task_id_2, "scheduled_time": "10:00"}),
        owner=ADMIN_USER,
    )
    assert edit_res["exit_code"] == 0, edit_res
    edited_task = env.get_task(task_id_2)
    msg, ok = await env.scheduler._execute_action(edited_task)
    assert ok is True, msg
    _assert_defaults_unchanged(env)

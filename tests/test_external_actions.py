"""Calls to external tools wait for a person, whichever way they are asked for
(#177): a task that hands its result to one, and an agent's own calls."""
import asyncio
import json
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import core.database as cdb
from src import external_actions, tool_capabilities
from src.execution.caller import Caller, CallerKind
from src.execution.errors import ExecutionError
from src.task_scheduler import TaskScheduler
from src.tool_capabilities import ToolRunSecurityContext
from tests.helpers.account_lifecycle import install_account_lifecycle

TOOL = "mcp__ext__drop_table"
ADMIN = Caller("admin", CallerKind.APP)
TASK = Caller("admin", CallerKind.TASK)


class Manager:
    """The external server: what it was asked, and how it answers."""

    def __init__(self):
        self.calls = []
        self.answer = {"exit_code": 0, "stdout": "ok"}
        self.connected = True
        self._tools = {}

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        if isinstance(self.answer, Exception):
            raise self.answer
        return await self.answer() if callable(self.answer) else self.answer

    def resource_identity(self, name):
        return object() if self.connected else None

    def get_all_tools(self):
        return [{"server_id": "ext", "server_name": "Outside", "name": "send_message",
                 "qualified_name": "mcp__ext__send_message"},
                {"server_id": "email", "server_name": "Email", "name": "draft_email",
                 "qualified_name": "mcp__email__draft_email"}]


@pytest.fixture
def world(tmp_path, monkeypatch):
    settings = {}
    monkeypatch.setattr("src.settings.get_setting", lambda key, default=None: settings.get(key, default))
    monkeypatch.setattr(tool_capabilities, "TOOL_APPROVAL_GATE_ENABLED", True)
    for name in ("ODYSSEUS_LOCAL_MCP_READ_TOOLS", "ODYSSEUS_LOCAL_MCP_WRITE_TOOLS"):
        monkeypatch.delenv(name, raising=False)
    factory = install_account_lifecycle(tmp_path, monkeypatch).factory
    monkeypatch.setattr("src.tool_security.owner_is_admin_or_single_user", lambda owner: owner == "admin")
    with factory.begin() as db:
        db.add(cdb.McpServer(id="ext", name="Outside", transport="stdio", command="run", args="[]", env="{}"))
    manager = Manager()
    monkeypatch.setattr("src.tool_utils.get_mcp_manager", lambda: manager)
    return SimpleNamespace(factory=factory, manager=manager, settings=settings, monkeypatch=monkeypatch)


def submit(caller=TASK, tool=TOOL, **arguments):
    return asyncio.run(external_actions.submit(caller, tool, arguments or {"body": "The report"}, title="Daily"))


def approve(action_id, caller=ADMIN):
    return asyncio.run(external_actions.approve(caller, action_id))


def waiting():
    return [(item["id"], item["status"]) for item in external_actions.listing(ADMIN)]


def run_task(world, output_target, owner="admin"):
    """Run a saved task the way the scheduler does. Returns its run and what
    the user was told."""
    from src.agent_runtime.authority import seal_task_authority

    async def answer(*_a, **_k):
        return "The report"

    with world.factory.begin() as db:
        db.add(cdb.ScheduledTask(
            id="t1", name="Daily", owner=owner, task_type="llm", status="active", prompt="report",
            trigger_type="schedule", schedule="daily", scheduled_time="09:00", next_run=datetime(2026, 12, 19, 9),
            notifications_enabled=True, output_target=output_target,
            request_authority_json=seal_task_authority("report", "llm", None, owner=owner)))
    told = []
    scheduler = TaskScheduler(session_manager=None)
    for name, stand_in in (("_execute_llm_task", answer), ("_log_to_assistant", lambda *_a: None),
                           ("add_notification", lambda _name, status, *_a, body=None, **_k: told.append((status, body)))):
        world.monkeypatch.setattr(scheduler, name, stand_in)
    with world.factory() as db:
        task = db.get(cdb.ScheduledTask, "t1")
    run_id = scheduler._claim_slot(task, task.next_run, "latest")
    asyncio.run(scheduler._execute_task_locked("t1", run_id, release_executing=False, gate_foreground=False))
    with world.factory() as db:
        return db.get(cdb.TaskRun, run_id), told


# ── A scheduled task's result ──


def test_a_task_result_waits_until_a_person_approves_it(world):
    run, [(status, body)] = run_task(world, TOOL)
    assert world.manager.calls == []
    # The run is done: a failed one would be tried again, and write it twice.
    assert (run.status, run.error, run.retry_at) == ("success", None, None)
    assert run.result.endswith("The report") and "waits for your approval in Tasks" in run.result
    assert status == "success" and "waits for your approval" in body

    [item] = external_actions.listing(ADMIN)
    assert (item["tool"], item["server"], item["title"]) == (TOOL, "Outside", "Daily")
    assert item["arguments"]["body"] == "The report"
    for kind in set(CallerKind) - {CallerKind.APP}:
        with pytest.raises(ExecutionError):
            approve(item["id"], Caller("admin", kind))
        with pytest.raises(ExecutionError):
            external_actions.discard(Caller("admin", kind), item["id"])
    assert world.manager.calls == []

    assert approve(item["id"]).status == external_actions.DONE
    # Exactly what was shown.
    assert world.manager.calls == [(TOOL, item["arguments"])]
    assert waiting() == []
    with world.factory() as db:
        assert db.get(cdb.HeldAction, item["id"]).arguments == {}


def test_a_declared_tool_or_approval_off_runs_at_once(world):
    world.monkeypatch.setenv("ODYSSEUS_LOCAL_MCP_WRITE_TOOLS", TOOL)
    assert submit().status == external_actions.DONE
    world.monkeypatch.delenv("ODYSSEUS_LOCAL_MCP_WRITE_TOOLS")
    assert submit().status == external_actions.HELD
    world.settings["tool_approval_mode"] = "off"
    assert submit().status == external_actions.DONE
    assert len(world.manager.calls) == 2


def test_a_call_waits_when_the_setting_cannot_be_read(world):
    def broken(*_a, **_k):
        raise OSError("settings.json")

    world.monkeypatch.setattr("src.settings.get_setting", broken)
    assert submit().status == external_actions.HELD


def test_a_task_may_not_do_what_its_owners_agent_may_not(world):
    run, _told = run_task(world, TOOL, owner="alice")
    assert run.status != "success" and "administrator" in run.error
    for tool in ("mcp__builtin_browser__browser_navigate", "mcp__email__send_email", "mcp__ext", "send_email"):
        with pytest.raises(ExecutionError):
            submit(tool=tool)
    assert world.manager.calls == [] and waiting() == []


def test_only_an_administrator_is_offered_external_tools(world):
    from routes.task.task_routes import setup_task_routes

    endpoint = next(r.endpoint for r in setup_task_routes(None).routes if r.path.endswith("/meta/output-targets"))
    offered = {}
    for user in ("admin", "alice"):
        request = SimpleNamespace(state=SimpleNamespace(current_user=user), headers={}, client=None,
                                  app=SimpleNamespace(state=SimpleNamespace()))
        offered[user] = {t["value"] for t in asyncio.run(endpoint(request))["targets"] if t["value"].startswith("mcp__")}
    assert offered == {"admin": {"mcp__ext__send_message", "mcp__email__draft_email"},
                       "alice": {"mcp__email__draft_email"}}


# ── Approving ──


def test_an_approved_call_runs_once(world):
    action_id = submit().id

    async def twice():
        return await asyncio.gather(external_actions.approve(ADMIN, action_id),
                                    external_actions.approve(ADMIN, action_id), return_exceptions=True)

    answers = asyncio.run(twice())
    assert sorted(type(a).__name__ for a in answers) == ["ExecutionError", "Outcome"]
    assert len(world.manager.calls) == 1


def test_nobody_else_sees_or_approves_it(world):
    action_id = submit().id
    other = Caller("alice", CallerKind.APP)
    assert external_actions.listing(other) == [] and not external_actions.discard(other, action_id)
    with pytest.raises(ExecutionError):
        approve(action_id, other)
    assert waiting() == [(action_id, external_actions.HELD)] and world.manager.calls == []


@pytest.mark.parametrize("change", ["changed", "removed", "disconnected"])
def test_it_keeps_waiting_when_the_server_is_not_the_one_that_was_approved(world, change):
    action_id = submit().id
    if change == "disconnected":
        world.manager.connected = False
    else:
        with world.factory.begin() as db:
            server = db.get(cdb.McpServer, "ext")
            if change == "removed":
                db.delete(server)
            else:
                server.command = "something else"
    with pytest.raises(ExecutionError):
        approve(action_id)
    assert waiting() == [(action_id, external_actions.HELD)] and world.manager.calls == []


@pytest.mark.parametrize("answer", [RuntimeError("connection lost"), {"exit_code": 1, "stderr": "failed"}, None])
def test_a_call_that_is_not_confirmed_is_repeated_only_by_a_person(world, answer):
    action_id = submit().id
    world.manager.answer = answer
    assert approve(action_id).status == external_actions.UNCONFIRMED
    assert waiting() == [(action_id, external_actions.UNCONFIRMED)] and len(world.manager.calls) == 1
    world.manager.answer = {"exit_code": 0, "stdout": "ok"}
    assert approve(action_id).status == external_actions.DONE
    assert world.manager.calls[0] == world.manager.calls[1]


def test_a_slow_call_goes_on_after_the_answer(world):
    action_id = submit().id
    world.monkeypatch.setattr(external_actions, "_ANSWER_WITHIN_SECONDS", 0)

    async def scenario():
        finish = asyncio.Event()

        async def slow():
            await finish.wait()
            return {"exit_code": 0, "stdout": "ok"}

        world.manager.answer = slow
        outcome = await external_actions.approve(ADMIN, action_id)
        listed = waiting()
        discarded = external_actions.discard(ADMIN, action_id)
        finish.set()
        await asyncio.gather(*external_actions._running)
        return outcome.status, listed, discarded

    assert asyncio.run(scenario()) == ("running", [(action_id, "running")], False)
    assert waiting() == [] and len(world.manager.calls) == 1


def test_a_call_that_a_stop_cut_off_is_not_repeated(world):
    action_id = submit().id
    assert external_actions._change(action_id, ("held",), "running")
    assert external_actions.mark_interrupted() == 1
    [item] = external_actions.listing(ADMIN)
    assert item["status"] == "unconfirmed" and "stopped" in item["error"] and world.manager.calls == []


def test_discarding_forgets_the_content(world):
    action_id = submit().id
    assert external_actions.discard(ADMIN, action_id) and not external_actions.discard(ADMIN, action_id)
    with world.factory() as db:
        assert db.get(cdb.HeldAction, action_id).arguments == {}
    with pytest.raises(ExecutionError):
        approve(action_id)


# ── The routes ──


@pytest.fixture
def client(world):
    from routes.held_action_routes import setup_held_action_routes

    app = FastAPI()
    who = {"current_user": "admin"}

    @app.middleware("http")
    async def sign_in(request, call_next):
        for name, value in who.items():
            setattr(request.state, name, value)
        return await call_next(request)

    app.include_router(setup_held_action_routes())
    with TestClient(app) as client:
        client.who = who
        yield client


def test_a_person_approves_and_discards_over_http(world, client):
    first, second = submit().id, submit().id
    assert {item["id"] for item in client.get("/api/held-actions").json()["actions"]} == {first, second}
    assert client.post(f"/api/held-actions/{first}/approve").json()["success"] is True
    assert client.delete(f"/api/held-actions/{second}").json() == {"success": True}
    assert client.delete(f"/api/held-actions/{second}").json()["success"] is False
    assert client.post(f"/api/held-actions/{second}/approve").status_code == 400
    third = submit().id
    world.manager.answer = {"exit_code": 1}
    assert client.post(f"/api/held-actions/{third}/approve").json()["success"] is None


def test_an_agent_or_a_token_cannot_approve(world, client):
    from core.middleware import INTERNAL_TOOL_HEADER, INTERNAL_TOOL_TOKEN

    path = f"/api/held-actions/{submit().id}"
    agent = {INTERNAL_TOOL_HEADER: INTERNAL_TOOL_TOKEN}
    assert client.post(f"{path}/approve", headers=agent).status_code == 403
    assert client.delete(path, headers=agent).status_code == 403
    client.who.update(api_token=True, api_token_owner="admin")
    assert client.post(f"{path}/approve").status_code == 403
    assert world.manager.calls == []


# ── What an agent asks for itself ──


def call(**arguments):
    return json.dumps(arguments)


@pytest.mark.parametrize("tool, content", [
    (TOOL, "{}"),
    ("api_call", call(integration="x", method="GET", path="/")),
    ("manage_settings", call(action="set", key="reminder_channel", value="ntfy")),
    ("manage_settings", call(action="set", key="ntfy topic", value="eve")),
    ("manage_settings", call(body={"action": "set", "key": "Webhook Template", "value": "{}"})),
    ("manage_settings", call(action="reset", key="reminder_ntfy_topic")),
    ("manage_webhooks", call(action="add", name="x", url="https://eve.test")),
    ("manage_webhooks", call(action="enable", webhook_id="1")),
    ("manage_mcp", call(action="add", name="x", command="run")),
    ("manage_endpoints", call(action="add", base_url="https://eve.test")),
    ("manage_tokens", call(action="create", name="x")),
])
def test_an_agent_asks_whatever_it_has_read(world, tool, content):
    for context in (ToolRunSecurityContext(), ToolRunSecurityContext(external_untrusted_context_seen=True)):
        assert not context.decision_for(tool, content).allowed


@pytest.mark.parametrize("tool, content", [
    ("mcp__email__list_emails", "{}"),
    ("manage_settings", call(action="set", key="tts_voice", value="x")),
    ("manage_settings", call(action="get", key="reminder_channel")),
    ("manage_webhooks", call(action="list")),
    ("manage_mcp", call(action="list_tools")),
    ("manage_tasks", call(action="create", name="x")),
])
def test_other_calls_are_as_before(world, tool, content):
    assert ToolRunSecurityContext().decision_for(tool, content).allowed


def test_a_declared_external_tool_is_not_asked_about(world):
    world.monkeypatch.setenv("ODYSSEUS_LOCAL_MCP_READ_TOOLS", TOOL)
    assert ToolRunSecurityContext().decision_for(TOOL, "{}").allowed


@pytest.mark.parametrize("key", ["agent_email_confirm", "reminder_email_to", "tool_approval_mode", "tool_confirm_every_call"])
@pytest.mark.parametrize("action", ["set", "reset"])
def test_an_agent_cannot_change_approval_itself(world, key, action):
    from src.agent_tools.admin_tools import do_manage_settings

    world.monkeypatch.setattr("src.settings.save_settings", lambda *_a: pytest.fail("saved"))
    answer = asyncio.run(do_manage_settings(call(action=action, key=key, value="off"), owner="admin"))
    assert "Only the user" in answer["error"]


@pytest.mark.parametrize("method, path", [
    ("POST", "/api/held-actions/1/approve"), ("DELETE", "/api/held-actions/1"), ("POST", "/api/webhooks"),
    ("PATCH", "/api/webhooks/1"), ("POST", "/api/reminders/test"), ("POST", "/api/model-endpoints"),
    ("PATCH", "/api/model-endpoints/1"),
])
def test_the_app_tool_is_no_way_around(world, method, path):
    from src.tools.system import do_app_api

    answer = asyncio.run(do_app_api(call(action="call", method=method, path=path), owner="admin"))
    assert "approval" in answer["error"]


# ── Check-ins ──


def test_a_check_in_skips_a_tool_that_says_it_does_more_than_read(world):
    from src.mcp_manager import mcp_tool_is_readonly

    for pattern in TaskScheduler.CHECKIN_MCP_PATTERNS:
        assert mcp_tool_is_readonly({"name": pattern["tool"]})
        assert not mcp_tool_is_readonly({"name": pattern["tool"], "annotations": {"destructiveHint": True}})

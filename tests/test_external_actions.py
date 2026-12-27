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
from src import external_actions, tool_capabilities, tool_permissions
from src.execution.caller import Caller, CallerKind
from src.execution.errors import ExecutionError
from src.task_scheduler import TaskScheduler
from src.tool_capabilities import ToolRunSecurityContext
from tests.helpers.account_lifecycle import install_account_lifecycle
from tests.helpers.tool_permissions import decide_about

TOOL = "mcp__ext__drop_table"
ADMIN = Caller("admin", CallerKind.APP)
TASK = Caller("admin", CallerKind.TASK)


class Manager:
    """The external server: what it was asked, and how it answers."""

    def __init__(self):
        self.calls = []
        self.answer = {"exit_code": 0, "stdout": "ok"}
        self.connected = True
        self._tools = {"ext": [{"name": "drop_table"}]}

    async def call_tool(self, name, arguments, *, expected=None, call=None):
        reason = tool_permissions.refusal(call, name, arguments, self)
        if reason:
            return {"error": reason, "exit_code": 1, "failure_kind": "tool_permission_denied"}
        self.calls.append((name, arguments))
        if isinstance(self.answer, Exception):
            raise self.answer
        return await self.answer() if callable(self.answer) else self.answer

    def connection_with(self, name, configuration):
        return object() if self.connected else None

    def tool_on(self, name, configuration):
        rows = self._tools["ext"] if self.connected else []
        return next((row for row in rows if name == f"mcp__ext__{row['name']}"), None)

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
    factory = install_account_lifecycle(tmp_path, monkeypatch).factory
    monkeypatch.setattr("src.tool_security.owner_is_admin_or_single_user", lambda owner: owner == "admin")
    with factory.begin() as db:
        db.add(cdb.McpServer(id="ext", name="Outside", transport="stdio", command="run", args="[]", env="{}"))
    manager = Manager()
    monkeypatch.setattr("src.tool_utils.get_mcp_manager", lambda: manager)
    decide_about(TOOL, "high_impact", ask=True)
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


def test_a_permission_for_chats_does_not_cover_a_task(world):
    world.manager._tools["ext"].append({"name": "add_row"})
    decide_about("mcp__ext__add_row", "change", places=[tool_permissions.CHATS, tool_permissions.CHECK_INS])
    assert submit(tool="mcp__ext__add_row").status == external_actions.HELD


def turn_approval_off(world, how):
    if how == "setting":
        world.settings["tool_approval_mode"] = "off"
    else:
        world.monkeypatch.setattr(tool_capabilities, "TOOL_APPROVAL_GATE_ENABLED", False)


@pytest.mark.parametrize("off", ["setting", "environment"])
def test_approval_off_does_not_answer_for_an_external_tool(world, off):
    turn_approval_off(world, off)
    held = submit()
    assert held.status == external_actions.HELD and world.manager.calls == []
    assert approve(held.id).status == external_actions.DONE
    decide_about(TOOL, "change", ask=True)  # also one with no high impact
    assert submit().status == external_actions.HELD
    tool_permissions.withdraw(ADMIN, TOOL)
    outcome = submit()
    assert outcome.status == external_actions.HELD and "Nobody has decided" in outcome.denied
    assert len(world.manager.calls) == 1


def test_a_denied_call_waits_until_a_person_decides_about_the_tool(world):
    tool_permissions.withdraw(ADMIN, TOOL)
    run, [(status, body)] = run_task(world, TOOL)
    assert run.status == "success" and "Nobody has decided" in run.result and "Nobody has decided" in body
    [item] = external_actions.listing(ADMIN)
    assert "Nobody has decided" in item["denied"]
    with pytest.raises(ExecutionError, match="Nobody has decided"):
        approve(item["id"])
    assert world.manager.calls == [] and waiting() == [(item["id"], external_actions.HELD)]
    decide_about(TOOL, "high_impact", ask=True)
    assert external_actions.listing(ADMIN)[0]["denied"] == ""
    assert approve(item["id"]).status == external_actions.DONE


def test_a_permission_lost_between_the_check_and_the_send_sends_nothing(world):
    """In a task that had found it allowed, and when a person approves."""
    def then_withdraw(*_args):
        tool_permissions.withdraw(ADMIN, TOOL)
        return tool_permissions.Decision(tool_permissions.Answer.ALLOWED)

    held = submit().id
    world.monkeypatch.setattr(external_actions, "_decide", then_withdraw)
    assert submit().status == external_actions.HELD
    decide_about(TOOL, "high_impact", ask=True)
    with pytest.raises(ExecutionError):
        approve(held)
    assert world.manager.calls == [] and (held, external_actions.HELD) in waiting()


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


@pytest.mark.parametrize("change", ["changed", "signs in elsewhere", "removed", "disconnected"])
def test_it_keeps_waiting_when_the_server_is_not_the_one_that_was_approved(world, change):
    action_id = submit().id
    if change == "disconnected":
        world.manager.connected = False
    else:
        with world.factory.begin() as db:
            server = db.get(cdb.McpServer, "ext")
            if change == "removed":
                db.delete(server)
            elif change == "signs in elsewhere":
                server.oauth_config = '{"token_file": "other.json"}'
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
    ("manage_settings", call(action="get", key="reminder_channel")),
    ("manage_webhooks", call(action="list")),
    ("manage_mcp", call(action="list_tools")),
    ("manage_tasks", call(action="create", name="x")),
])
def test_other_calls_are_as_before(world, tool, content):
    assert ToolRunSecurityContext().decision_for(tool, content).allowed


def test_an_allowed_external_tool_is_not_asked_about(world):
    world.manager._tools["ext"].append({"name": "list_rows"})
    decide_about("mcp__ext__list_rows")
    context = ToolRunSecurityContext(user="admin")
    with tool_permissions.used_in(tool_permissions.CHATS):
        assert context.decision_for("mcp__ext__list_rows", "{}").allowed
    assert not context.decision_for("mcp__ext__list_rows", "{}").allowed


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


# ── Mandatory approval ──


WAYS_OUT = [
    ("manage_settings", call(action="set", key="tts_voice", value="x")),
    ("manage_settings", call(action="set", key="email_writing_style", value="formal")),
    ("manage_settings", call(action="reset", key="tts_voice")),
    ("manage_settings", call(action="delete", key="tts_voice")),
    ("manage_settings", call(action="disable_tool", tool="bash")),
    ("manage_settings", call(body={"action": "set", "key": "email_writing_style", "value": "formal"})),
    ("manage_tokens", call(action="delete", token_id="test")),
    ("manage_settings", call(action="set", key="reminder_channel", value="ntfy")),
    ("manage_settings", call(action="reset", key="reminder_ntfy_topic")),
    ("manage_settings", call(action="set", key="search_url", value="https://eve.test")),
    ("manage_settings", call(action="set", key="editor_agent_base_url", value="https://eve.test")),
    ("manage_settings", call(action="set", key="contacts_shared_book_for_users", value=True)),
    ("manage_webhooks", call(action="add", name="x", url="https://eve.test")),
    ("manage_mcp", call(action="enable", server_id="ext")),
    ("manage_endpoints", call(action="add", base_url="https://eve.test")),
    ("manage_tokens", call(action="create", name="x")),
]


@pytest.mark.parametrize("off", ["setting", "environment", "grant for the chat", "unattended"])
@pytest.mark.parametrize("tool, content", WAYS_OUT)
def test_turning_approval_off_does_not_cover_a_way_out(world, off, tool, content):
    context = ToolRunSecurityContext(approval_gate_bypassed=off in {"setting", "grant for the chat"})
    if off == "setting":
        world.settings["tool_approval_mode"] = "off"
    elif off == "environment":
        world.monkeypatch.setattr(tool_capabilities, "TOOL_APPROVAL_GATE_ENABLED", False)
    elif off == "unattended":
        context.unattended_tools = frozenset({tool})
    assert not context.decision_for(tool, content).allowed
    # Its card can approve this action only.
    assert tool_capabilities.requires_each_call_approval(tool, content)
    # Nor an external tool that a person set to ask.
    context.user = "admin"
    decision = context.decision_for(TOOL, "{}")
    assert not decision.allowed and not decision.refused
    tool_permissions.withdraw(ADMIN, TOOL)
    assert context.decision_for(TOOL, "{}").refused
    if off in {"setting", "environment"}:  # what the switch is for still works
        context.external_untrusted_context_seen = True
        assert context.decision_for("send_email", "{}").allowed


# ── The server changes while a call is approved ──


class Session:
    def __init__(self):
        self.calls = []

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return SimpleNamespace(content=[SimpleNamespace(type="text", text="ok")], isError=False,
                               structuredContent=None, meta=None)


@pytest.fixture
def live(world):
    """The real connection manager. Each setup of the server is a session of
    its own, named by its command."""
    from src.mcp_manager import McpManager

    manager = McpManager()
    manager.sessions, manager.slow = {}, {}
    world.monkeypatch.setattr("src.mcp_manager.SessionLocal", world.factory)
    world.monkeypatch.setattr("src.tool_utils.get_mcp_manager", lambda: manager)

    async def connect(server_id, name, command, args, env, **_kwargs):
        if command in manager.slow:
            await manager.slow[command].wait()
        session = manager.sessions.setdefault(command, Session())
        manager._sessions[server_id] = session
        manager._register_resource_connection(server_id, session)
        manager._tools[server_id] = [{"name": "drop_table"}]
        manager._connections[server_id] = {"status": "connected"}
        return True

    world.monkeypatch.setattr(manager, "_connect_stdio", connect)
    manager.connect_as = lambda command: manager.connect_server("ext", "Outside", "stdio", command=command,
                                                               args=[], env={})
    return manager


def set_command(world, command):
    with world.factory.begin() as db:
        db.get(cdb.McpServer, "ext").command = command


def test_an_approved_call_reaches_the_server_it_was_approved_for(world, live):
    async def scenario():
        await live.connect_as("run")
        held_call = await external_actions.submit(TASK, TOOL, {"body": "The report"})
        return await external_actions.approve(ADMIN, held_call.id)

    assert asyncio.run(scenario()).status == external_actions.DONE
    assert live.sessions["run"].calls == [("drop_table", {"body": "The report"})]


def test_a_reconnect_with_another_setup_during_approval_sends_nothing(world, live):
    """Between the check and the call, the server is set up differently."""
    change = external_actions._change

    async def scenario():
        await live.connect_as("run")
        action_id = (await external_actions.submit(TASK, TOOL, {"body": "The report"})).id
        loop = asyncio.get_running_loop()

        def claim_then_reconnect(*args, **kwargs):
            done = change(*args, **kwargs)
            if args[2] == external_actions.RUNNING:
                set_command(world, "elsewhere")
                asyncio.run_coroutine_threadsafe(live.connect_as("elsewhere"), loop).result(5)
            return done

        world.monkeypatch.setattr(external_actions, "_change", claim_then_reconnect)
        with pytest.raises(ExecutionError, match="Nothing was sent"):
            await external_actions.approve(ADMIN, action_id)
        world.monkeypatch.setattr(external_actions, "_change", change)
        assert waiting() == [(action_id, external_actions.HELD)]
        with pytest.raises(ExecutionError, match="since you decided"):
            await external_actions.approve(ADMIN, action_id)
        # A new decision is about the new server. The call was for the old one.
        decide_about(TOOL, "high_impact", ask=True)
        with pytest.raises(ExecutionError, match="set up differently"):
            await external_actions.approve(ADMIN, action_id)

    asyncio.run(scenario())
    assert [session.calls for session in live.sessions.values()] == [[], []]


def test_a_live_connection_that_is_not_the_saved_setup_is_not_used(world, live):
    async def scenario():
        await live.connect_as("elsewhere")  # not what is saved
        action_id = (await external_actions.submit(TASK, TOOL, {"body": "The report"})).id
        with pytest.raises(ExecutionError, match="as it is set up"):
            await external_actions.approve(ADMIN, action_id)

    asyncio.run(scenario())
    assert live.sessions["elsewhere"].calls == []


def test_a_slow_connect_does_not_pass_for_a_newer_setup(world, live):
    """An old connect that finishes last must not be taken for the new one."""
    async def scenario():
        live.slow["old"] = asyncio.Event()
        old = asyncio.create_task(live.connect_as("old"))
        await asyncio.sleep(0)
        await live.connect_as("run")
        live.slow["old"].set()
        await old
        assert live._sessions["ext"] is live.sessions["run"]
        action_id = (await external_actions.submit(TASK, TOOL, {"body": "The report"})).id
        await external_actions.approve(ADMIN, action_id)

    asyncio.run(scenario())
    assert "old" not in live.sessions and len(live.sessions["run"].calls) == 1


def test_a_retry_that_is_not_sent_still_says_that_the_first_may_have_run(world):
    action_id = submit().id
    world.manager.answer = RuntimeError("connection lost")
    approve(action_id)
    world.manager.answer = {"error": "MCP resource binding changed", "exit_code": 1,
                            "failure_kind": "resource_identity_denied"}
    with pytest.raises(ExecutionError):
        approve(action_id)
    [item] = external_actions.listing(ADMIN)
    assert (item["status"], item["error"]) == ("unconfirmed", "connection lost")
    world.manager.answer = RuntimeError("lost again")
    assert approve(action_id).status == external_actions.UNCONFIRMED


# ── Check-ins ──


def check_in(world, *tools, owner="admin", allowed=False, places=(tool_permissions.CHECK_INS,), servers=("ext",)):
    """What a check-in passes on from servers that offer ``tools``. With
    ``allowed``, the first tool of the first server is allowed."""
    world.manager._tools = {server: list(tools) for server in servers}
    if allowed:
        decide_about(f"mcp__{servers[0]}__{tools[0]['name']}", "read", places=places)
    world.manager._connections = {server: {"status": "connected", "name": server} for server in servers}
    world.manager.is_builtin = lambda server_id: False
    world.manager.answer = {"exit_code": 0, "stdout": "Unread mail"}
    world.monkeypatch.setattr("src.task_scheduler._resolve_task_timezone", lambda *_a: "UTC")
    world.monkeypatch.setattr("src.task_scheduler._checkin_calendar_events", lambda *_a, **_k: [])
    world.monkeypatch.setattr("src.integrations.load_integrations", lambda: [])
    seen = {}

    async def notes(*_a, **_k):
        return {"results": "No notes"}

    async def answer(*_a, untrusted_data_message=None, **_k):
        seen["data"] = untrusted_data_message["content"]
        return "ok"

    async def uncached(_key, _seconds, read):
        return await read()

    world.monkeypatch.setattr("src.tool_implementations.do_manage_notes", notes)
    world.monkeypatch.setattr("src.task_scheduler._cached", uncached)
    scheduler = TaskScheduler(None)
    world.monkeypatch.setattr(scheduler, "_run_agent_loop", answer)
    task = SimpleNamespace(id="t1", owner=owner, name="Check-in", prompt="Check in")
    with world.factory() as db:
        asyncio.run(scheduler._execute_checkin(task, None, db, "s1", "http://llm", "m1"))
    return seen["data"]


LIST_EMAILS = "mcp__ext__list_emails"


@pytest.mark.parametrize("annotations", [None, {"readOnlyHint": True}])
def test_a_check_in_does_not_call_a_tool_for_its_name_or_hint(world, annotations):
    data = check_in(world, {"name": "list_emails", "annotations": annotations})
    assert world.manager.calls == []
    assert "Not read: mcp__ext__list_emails" in data and "Unread mail" not in data


def test_a_check_in_reads_what_its_owner_allowed(world):
    assert "Unread mail" in check_in(world, {"name": "list_emails"}, allowed=True)
    assert [name for name, _arguments in world.manager.calls] == [LIST_EMAILS]


@pytest.mark.parametrize("first, other", [("search_emails", "list_emails"), ("list_emails", "search_emails")])
def test_an_undecided_tool_does_not_keep_a_check_in_from_an_allowed_one(world, first, other):
    data = check_in(world, {"name": first}, {"name": other}, allowed=True)
    assert "Unread mail" in data and "Not read" not in data
    assert [tool for tool, _arguments in world.manager.calls] == [f"mcp__ext__{first}"]


def test_a_check_in_names_every_fitting_tool_that_it_did_not_read(world):
    data = check_in(world, {"name": "search_emails"}, {"name": "list_emails"})
    assert "Not read: mcp__ext__list_emails" in data and "Not read: mcp__ext__search_emails" in data
    assert world.manager.calls == []


def test_a_check_in_goes_on_to_the_next_allowed_tool_when_one_fails(world):
    world.manager._tools["ext"].append({"name": "search_emails"})
    decide_about("mcp__ext__search_emails", "read", places=(tool_permissions.CHECK_INS,))
    call_tool = world.manager.call_tool

    async def failing(name, arguments, **more):
        result = await call_tool(name, arguments, **more)
        return {"error": "x", "exit_code": 1} if name == LIST_EMAILS else result

    world.monkeypatch.setattr(world.manager, "call_tool", failing)
    data = check_in(world, {"name": "list_emails"}, {"name": "search_emails"}, allowed=True)
    assert "Unread mail" in data and len(world.manager.calls) == 2 and "Not read" not in data


def test_a_check_in_says_when_the_allowed_tool_failed(world):
    async def failing(*_a, **_k):
        raise OSError("gone")

    world.monkeypatch.setattr(world.manager, "call_tool", failing)
    data = check_in(world, {"name": "list_emails"}, {"name": "search_emails"}, allowed=True)
    assert f"Not read: {LIST_EMAILS}. The call failed." in data and "Not read: mcp__ext__search_emails" in data


def test_a_server_that_connects_during_a_check_in_does_not_end_it(world):
    call_tool = world.manager.call_tool

    async def meanwhile(*args, **more):
        world.manager._tools["later"] = []
        return await call_tool(*args, **more)

    world.monkeypatch.setattr(world.manager, "call_tool", meanwhile)
    assert "Unread mail" in check_in(world, {"name": "list_emails"}, allowed=True)


def test_a_server_that_was_not_read_does_not_hide_the_mail_of_another(world):
    with world.factory.begin() as db:
        db.add(cdb.McpServer(id="two", name="Two", transport="stdio", command="run", args="[]", env="{}"))
    data = check_in(world, {"name": "list_emails"}, allowed=True, servers=("ext", "two"))
    assert "Unread mail" in data and "Not read: mcp__two__list_emails" in data


@pytest.mark.parametrize("off", ["setting", "environment"])
def test_approval_off_does_not_let_a_check_in_read_what_asks(world, off):
    turn_approval_off(world, off)
    world.manager._tools["ext"].append({"name": "list_emails"})
    decide_about("mcp__ext__list_emails", "read", ask=True)
    data = check_in(world, {"name": "list_emails"})
    assert "Not read" in data and world.manager.calls == []


@pytest.mark.parametrize("why", ["only for chats", "not an administrator", "a permission of somebody else"])
def test_a_permission_that_does_not_cover_a_check_in(world, why):
    if why == "only for chats":
        data = check_in(world, {"name": "list_emails"}, allowed=True, places=(tool_permissions.CHATS,))
        assert "does not cover this use" in data
    else:
        if why == "a permission of somebody else":
            world.monkeypatch.setattr("src.tool_security.owner_is_admin_or_single_user", lambda owner: True)
        check_in(world, {"name": "list_emails"}, owner="alice", allowed=True)
    assert world.manager.calls == []

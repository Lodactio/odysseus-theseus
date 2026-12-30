"""The routes where a person decides what agents may do with external tools."""
import asyncio
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi import APIRouter, FastAPI, Request
from fastapi.testclient import TestClient

import core.database as cdb
from core.middleware import INTERNAL_TOOL_HEADER, INTERNAL_TOOL_TOKEN
from routes.tool_permission_routes import setup_tool_permission_routes
from src import tool_permissions
from src.execution.caller import Caller, CallerKind
from src.tool_permissions import CHATS, Answer, ExternalCall, decide
from tests.helpers.tool_permissions import decide_about
from tests.test_tool_permissions import ADD, DROP, LIST, send, world  # noqa: F401


@pytest.fixture
def client(world, monkeypatch):  # noqa: F811
    monkeypatch.setenv("AUTH_ENABLED", "true")
    app = FastAPI()

    @app.middleware("http")
    async def sign_in(request: Request, call_next):
        request.state.current_user = request.headers.get("x-test-user", "alice") or None
        request.state.api_token = request.headers.get("x-test-token") == "1"
        return await call_next(request)

    app.include_router(setup_tool_permission_routes())
    return TestClient(app)


def tools(client):
    return {entry["name"]: entry for entry in client.get("/api/tool-permissions/ext").json()["tools"]}


def choose(client, tool, answer=None, **values):
    seen = tools(client)[tool.split("__")[2]].get("seen", "")
    return client.put("/api/tool-permissions", json={"tool": tool, "seen": seen, "answer": answer, **values})


def now(tool=LIST, arguments=None):
    return decide("alice", tool, arguments or {}, place=CHATS).answer


ROUTES = [("get", "/api/tool-permissions/ext", None),
          ("put", "/api/tool-permissions", {"tool": LIST, "answer": "denied"}),
          ("put", "/api/tool-permissions/many", {"answer": "denied", "tools": [{"tool": LIST}]}),
          ("post", "/api/tool-permissions/run", {"tool": LIST, "seen": "x"})]


@pytest.mark.parametrize("method, path, body", ROUTES)
@pytest.mark.parametrize("headers, status", [
    ({"x-test-token": "1"}, 403), ({INTERNAL_TOOL_HEADER: INTERNAL_TOOL_TOKEN}, 403), ({"x-test-user": ""}, 401),
    ({"x-test-user": "internal-tool"}, 403)])
def test_only_a_person_who_signed_in_gets_in(client, world, method, path, body, headers, status):  # noqa: F811
    decide_about(LIST, user="alice")
    assert client.request(method, path, json=body, headers=headers).status_code == status
    assert now() is Answer.ALLOWED and world.session.calls == []


@pytest.mark.parametrize("method, path, body", ROUTES)
def test_someone_who_is_no_administrator_changes_nothing(client, world, method, path, body):  # noqa: F811
    response = client.request(method, path, json=body, headers={"x-test-user": "carol"})
    assert response.status_code == 403 or response.json()["problems"]
    with world.factory() as db:
        assert db.query(cdb.OperationPermission).count() == 0


@pytest.mark.parametrize("kind", [CallerKind.AGENT, CallerKind.TASK])
def test_an_agent_and_a_task_cannot_run_a_tool_as_a_person(world, kind):  # noqa: F811
    seen = tool_permissions.mark_of(LIST)
    with pytest.raises(tool_permissions.ExecutionError):
        asyncio.run(tool_permissions.run_once(Caller("alice", kind), LIST, seen, {}))
    with pytest.raises(tool_permissions.ExecutionError):
        tool_permissions.deny(Caller("alice", kind), LIST)
    assert world.session.calls == []


def test_a_person_sees_what_is_not_decided_yet(client):
    entry = tools(client)["drop_table"]
    assert (entry["state"], entry["least_effect"], entry["calls"]) == ("undecided", "high_impact", [])
    assert entry["description"] == "drop_table."


def test_each_answer_can_be_given_and_taken_back(client):
    assert choose(client, LIST, "allowed", effect="read", places=["chats"], limits={"table": ["a"]}).status_code == 200
    assert now(arguments={"table": "a"}) is Answer.ALLOWED and now(arguments={"table": "b"}) is Answer.ASK
    entry = tools(client)["list_rows"]
    assert (entry["state"], entry["limits"], entry["effect"]) == ("allowed", {"table": ["a"]}, "read")
    assert choose(client, LIST, "ask").status_code == 200 and now() is Answer.ASK
    assert choose(client, LIST, "denied").status_code == 200 and now() is Answer.DENIED
    assert tools(client)["list_rows"]["state"] == "denied"
    assert choose(client, LIST).status_code == 200 and tools(client)["list_rows"]["state"] == "undecided"


@pytest.mark.parametrize("values", [
    {}, {"effect": "read"}, {"effect": "high_impact", "places": ["chats"]}, {"effect": "read", "places": ["anywhere"]}])
def test_an_incomplete_permission_is_not_given(client, values):
    assert choose(client, LIST, "allowed", **values).status_code == 400
    assert now() is Answer.DENIED


def test_a_high_impact_tool_cannot_be_allowed(client):
    assert choose(client, DROP, "allowed", effect="read", places=["chats"]).status_code == 400
    assert choose(client, DROP, "ask").status_code == 200


def test_a_decision_about_a_tool_that_changed_meanwhile_is_refused(client, world):  # noqa: F811
    seen = tools(client)["list_rows"]["seen"]
    world.rows[0]["description"] = "Now does more."
    response = client.put("/api/tool-permissions", json={"tool": LIST, "seen": seen, "answer": "ask"})
    assert response.status_code == 400 and "changed since you opened it" in response.json()["detail"]


def test_denying_outlasts_a_change_of_the_tool(client, world):  # noqa: F811
    choose(client, LIST, "denied")
    world.rows[0]["description"] = "Now does more."
    world.edit(args='["-w"]')
    world.connect(args=("-w",))
    assert tools(client)["list_rows"]["state"] == "denied"


def test_many_tools_can_be_denied_or_asked_about_but_not_allowed(client):
    seen = [{"tool": entry["tool"], "seen": entry["seen"]} for entry in tools(client).values()]
    many = lambda answer, items: client.put(  # noqa: E731
        "/api/tool-permissions/many", json={"answer": answer, "tools": items})
    assert many("allowed", seen).status_code == 422
    assert many("ask", seen).json() == {"success": True, "problems": []} and now(DROP) is Answer.ASK
    mixed = many("ask", [seen[0], {"tool": ADD, "seen": "old"}]).json()
    assert [problem["tool"] for problem in mixed["problems"]] == [ADD]


def test_a_tool_that_was_switched_off_before_is_shown_as_denied_and_can_be_decided_about(client, world):  # noqa: F811
    world.edit(disabled_tools=json.dumps(["list_rows", "add_row"]))
    assert tools(client)["list_rows"]["state"] == "denied"
    choose(client, LIST, "allowed", effect="read", places=["chats"])
    assert now() is Answer.ALLOWED and tools(client)["add_row"]["state"] == "denied"
    with world.factory() as db:
        assert json.loads(db.get(cdb.McpServer, "ext").disabled_tools) == ["add_row"]


@pytest.mark.parametrize("bad", [
    '{"table": [NaN]}', '{"table": [1e999]}', '{"table": ["\\ud800"]}', '{"table": [9007199254740993]}'])
def test_a_limit_that_cannot_be_shown_again_is_refused(client, bad):
    seen = tools(client)["list_rows"]["seen"]
    body = '{"tool": "%s", "seen": "%s", "answer": "allowed", "effect": "read", "places": ["chats"], "limits": %s}'
    response = client.put("/api/tool-permissions", content=body % (LIST, seen, bad),
                          headers={"content-type": "application/json"})
    assert response.status_code == 400 and now() is Answer.DENIED


def test_an_end_that_cannot_be_kept_is_refused(client):
    values = {"effect": "read", "places": ["chats"], "until": "9999-12-31T23:59:59-10:00"}
    assert choose(client, LIST, "allowed", **values).status_code == 400


@pytest.mark.parametrize("tool", ["mcp__ext__", "mcp__ext__a b", "mcp__ext", "mcp__ext__a\0", "mcp__ext__\ud800"])
def test_what_is_no_tool_cannot_be_denied(client, tool):
    for answer in ("denied", "ask"):
        body = json.dumps({"tool": tool, "answer": answer})
        assert client.put("/api/tool-permissions", content=body, headers={"content-type": "application/json"}
                          ).status_code == 400
    assert len(tools(client)) == 3


@pytest.mark.parametrize("tool, status", [
    ("mcp__ext__", 400), ("mcp__ext", 400), ("mcp__ext__\ud800", 400), ("mcp__ext__a b", 200)])
def test_undoing_works_for_every_name_that_can_be_switched_off(client, world, tool, status):  # noqa: F811
    world.edit(disabled_tools=json.dumps(["a b"]))
    response = client.put("/api/tool-permissions", content=json.dumps({"tool": tool}),
                          headers={"content-type": "application/json"})
    assert response.status_code == status
    with world.factory() as db:
        assert (db.get(cdb.McpServer, "ext").disabled_tools is None) == (status == 200)


def test_a_tool_with_a_name_in_any_script_can_be_decided_about(client, world):  # noqa: F811
    world.rows.append({"name": "\u0645\u06cc\u200c\u062e", "input_schema": {}})
    assert choose(client, "mcp__ext__\u0645\u06cc\u200c\u062e", "ask").status_code == 200


def test_odd_tools_of_a_server_do_not_hide_the_others(client, world):  # noqa: F811
    world.rows += [{"name": "nul\0", "input_schema": {}},
                   {"name": "search files", "description": "half \ud800", "input_schema": {}},
                   {"name": "odd", "description": "half \ud800", "input_schema": {"default": float("nan")}}]
    shown = tools(client)
    assert shown["search files"]["available"] is False and shown["odd"]["input_schema"] == {"default": None}
    assert shown["list_rows"]["state"] == "undecided"
    assert "search files" not in tool_permissions.undecided("alice", world.manager)["ext"]
    assert tool_permissions.named_but_undecided("alice", "use list_rows")[0]["tools"] == ["list_rows"]


def test_a_failure_to_look_for_undecided_tools_does_not_stop_a_chat(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(tool_permissions, "undecided", lambda *_args: {"gone": {"x"}})
    assert tool_permissions.named_but_undecided("alice", "use x") == []


def test_asking_for_all_keeps_a_newer_decision(client):
    seen = [{"tool": entry["tool"], "seen": entry["seen"]} for entry in tools(client).values()]
    choose(client, LIST, "denied")
    choose(client, ADD, "allowed", effect="read", places=["chats"])
    done = client.put("/api/tool-permissions/many", json={"answer": "ask", "tools": seen}).json()
    assert {problem["tool"] for problem in done["problems"]} == {LIST, ADD}
    assert (now(), now(ADD), now(DROP)) == (Answer.DENIED, Answer.ALLOWED, Answer.ASK)


def test_first_decisions_at_the_same_time_all_succeed(client):
    seen = tools(client)["list_rows"]["seen"]
    alice = Caller("alice", CallerKind.APP)
    start = threading.Barrier(8)

    def ask(_number):
        start.wait()
        tool_permissions.ask_each_time(alice, LIST, seen)

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(ask, range(8)))
    assert now() is Answer.ASK


@pytest.mark.parametrize("name", ["list_rows", LIST])
def test_switching_a_tool_off_and_on_brings_no_permission_back(client, world, name):  # noqa: F811
    decide_about(LIST, user="bob")
    assert decide("bob", LIST, {}, place=CHATS).answer is Answer.ALLOWED
    world.edit(disabled_tools=json.dumps([name]))
    with world.factory.begin() as db:
        tool_permissions.switched_off(db, "ext", [name])
    assert tools(client)["list_rows"]["state"] == "denied"
    choose(client, LIST)
    assert decide("bob", LIST, {}, place=CHATS).answer is Answer.DENIED
    with world.factory() as db:
        assert db.get(cdb.McpServer, "ext").disabled_tools is None


def test_calls_of_invented_tools_are_not_noted(world):  # noqa: F811
    for tool in ("mcp__nope__x", "mcp__ext__invented"):
        send(world, tool)
    with world.factory() as db:
        assert db.query(cdb.ExternalToolCall).count() == 0


def run(client, tool=LIST, seen=None, **arguments):
    return client.post("/api/tool-permissions/run", json={
        "tool": tool, "seen": seen or tools(client)[tool.split("__")[2]]["seen"], "arguments": arguments})


def test_running_a_tool_once_gives_agents_nothing(client, world):  # noqa: F811
    assert run(client, table="a").json() == {"success": True, "error": "", "output": "ok"}
    assert world.session.calls == [("list_rows", {"table": "a"})]
    assert now() is Answer.DENIED and send(world, settled=True)["exit_code"] == 1
    calls = tools(client)["list_rows"]["calls"]
    assert [(call["place"], call["outcome"]) for call in calls] == [("chats", "refused"), ("you", "done")]


@pytest.mark.parametrize("how", ["denied", "switched off", "changed"])
def test_running_a_tool_once_is_about_the_tool_that_the_person_saw(client, world, how):  # noqa: F811
    seen = tools(client)["list_rows"]["seen"]
    if how == "denied":
        choose(client, LIST, "denied")
    elif how == "switched off":
        world.edit(disabled_tools='["list_rows"]')
    else:
        world.rows[0]["description"] = "Now does more."
    assert run(client, seen=seen).status_code == 409 and world.session.calls == []


def test_the_list_of_calls_keeps_no_inputs_and_only_the_latest(client, world):  # noqa: F811
    decide_about(LIST, user="alice")
    for _ in range(25):
        send(world, arguments={"secret": "hunter2"})
    with world.factory() as db:
        assert db.query(cdb.ExternalToolCall).count() == 20
    assert "hunter2" not in client.get("/api/tool-permissions/ext").text


def test_calls_of_someone_else_are_not_shown(client, world):  # noqa: F811
    send(world, user="bob")
    assert tools(client)["list_rows"]["calls"] == []


def test_a_decision_about_a_tool_that_is_gone_can_be_taken_back(client, world):  # noqa: F811
    decide_about(LIST, user="alice")
    world.rows.pop(0)
    entry = tools(client)["list_rows"]
    assert (entry["state"], entry["available"]) == ("allowed", False)
    assert choose(client, LIST).status_code == 200 and "list_rows" not in tools(client)


def test_the_number_of_tools_to_decide_about(client, world):  # noqa: F811
    count = lambda: len(tool_permissions.undecided("alice", world.manager).get("ext", ()))  # noqa: E731
    assert count() == 3
    choose(client, LIST, "denied")
    choose(client, ADD, "ask")
    assert count() == 1
    world.edit(disabled_tools='["drop_table"]')
    assert count() == 0


@pytest.mark.parametrize("text, tools", [
    ("Use list_rows on it", ["list_rows"]), ("ask OUTSIDE for the rows", ["add_row", "drop_table", "list_rows"]),
    ("what happens outsideof this", None), ("hello", None), ("", None)])
def test_a_chat_that_names_an_undecided_tool_is_told_so(world, text, tools):  # noqa: F811
    found = tool_permissions.named_but_undecided("alice", text)
    assert found == ([{"server_id": "ext", "server": "Outside", "tools": tools}] if tools else [])


def test_a_chat_is_not_told_about_what_was_decided(client, world):  # noqa: F811
    choose(client, LIST, "ask")
    assert tool_permissions.named_but_undecided("alice", "Outside: list_rows") == []
    choose(client, LIST, "denied")
    assert tool_permissions.named_but_undecided("alice", "use list_rows") == []
    assert tool_permissions.named_but_undecided("carol", "use add_row") == []


def _running(script):
    found = []
    for path in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            if str(script).encode() in path.read_bytes():
                found.append(path)
        except OSError:  # it ended meanwhile
            pass
    return found


def _wait_for(condition):
    deadline = time.monotonic() + 20
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.05)  # real-wait: another process


def test_a_local_server_added_in_settings_outlives_the_request(world, monkeypatch, tmp_path):  # noqa: F811
    """The server's tasks belonged to the request, and ended with it."""
    import sys

    from routes.mcp.mcp_routes import setup_mcp_routes
    from tests.test_tool_permissions import SERVER

    script, slow = tmp_path / "server.py", tmp_path / "slow"
    script.write_text(f"import os, time\nwhile os.path.exists({str(slow)!r}): time.sleep(0.05)\n" + SERVER)
    # Otherwise the routes of another test, on the shared router, come first.
    monkeypatch.setattr("routes.mcp.mcp_routes.router", APIRouter(prefix="/api/mcp"))
    monkeypatch.setattr("routes.mcp.mcp_routes.SessionLocal", world.factory)
    monkeypatch.setattr("routes.mcp.mcp_routes.require_admin", lambda _request: None)
    app = FastAPI()

    @app.middleware("http")
    async def as_in_the_app(request: Request, call_next):
        request.state.current_user, request.state.api_token = "alice", False
        return await call_next(request)

    app.include_router(setup_mcp_routes(world.manager))
    app.include_router(setup_tool_permission_routes())
    with TestClient(app) as client:
        added = client.post("/api/mcp/servers", data={
            "name": "Notes", "transport": "stdio", "command": sys.executable,
            "args": json.dumps([str(script), "stdio", "0"])}).json()
        path = f"/api/mcp/servers/{added['id']}"
        for _ in range(2):
            entry = client.get(f"/api/tool-permissions/{added['id']}").json()["tools"][0]
            answer = client.post("/api/tool-permissions/run", json={"tool": entry["tool"], "seen": entry["seen"]})
            assert answer.json()["output"] == "a note"
            assert client.post(f"{path}/reconnect").json()["connected"]
        with ThreadPoolExecutor(3) as pool:  # two people press Reconnect
            assert any([done.json()["connected"] for done in pool.map(
                lambda _number: client.post(f"{path}/reconnect"), range(3))])
        entry = client.get(f"/api/tool-permissions/{added['id']}").json()["tools"][0]
        answer = client.post("/api/tool-permissions/run", json={"tool": entry["tool"], "seen": entry["seen"]})
        assert answer.json()["output"] == "a note"
        # Switched off, and then deleted, while it connects.
        slow.touch()
        with ThreadPoolExecutor(1) as pool:
            switch_off = lambda: client.patch(path, data={"is_enabled": "false"})  # noqa: E731
            # The first time, the earlier connection is still being closed.
            for end in (switch_off, switch_off, lambda: client.delete(path)):
                connecting = pool.submit(client.post, f"{path}/reconnect")
                _wait_for(lambda: _running(script))
                assert end().status_code == 200
                assert not connecting.result().json().get("connected")
                _wait_for(lambda: not _running(script))
                assert added["id"] not in world.manager._sessions
        assert added["id"] not in world.manager._owner_tasks
    assert not _running(script)  # also those that a later connection replaced


# A server that answers after a while, fails after a while, or never answers.
SLOW = """import sys, time
how = sys.argv[1]
if how == "never": time.sleep(60)
if how in ("late", "fails"): time.sleep(1.5)
if how == "fails": sys.exit(1)
from mcp.server.fastmcp import FastMCP
server = FastMCP("s")
@server.tool()
def who() -> str:
    return how
server.run()
"""


@pytest.mark.parametrize("first", ["late", "fails", "never"])
@pytest.mark.parametrize("then", ["connect", "disconnect"])
def test_what_was_asked_for_last_counts(world, tmp_path, first, then):  # noqa: F811
    import sys

    script = tmp_path / "slow.py"
    script.write_text(SLOW)
    manager = world.manager

    async def scenario():
        def connect(how):
            return manager.connect_server("other", "Other", "stdio", command=sys.executable, args=[str(script), how])

        early = asyncio.create_task(connect(first))
        while not _running(script):
            await asyncio.sleep(0.02)
        if then == "connect":
            assert await connect("now")
        else:
            await manager.disconnect_server("other")
        await asyncio.wait_for(early, 10)
        if then == "connect":
            assert manager.get_server_status("other")["status"] == "connected"
            result = await manager._sessions["other"].call_tool("who", {})
            assert result.content[0].text == "now" and len(_running(script)) == 1
            await manager.disconnect_server("other")
        assert "other" not in {**manager._sessions, **manager._connections, **manager._connect_tasks}
        await asyncio.to_thread(_wait_for, lambda: not _running(script))

    asyncio.run(scenario())


def test_a_connect_that_is_given_up_twice_still_ends_the_process(world, tmp_path):  # noqa: F811
    import sys

    script = tmp_path / "slow.py"
    script.write_text(SLOW)

    async def scenario():
        early = asyncio.create_task(world.manager.connect_server(
            "other", "Other", "stdio", command=sys.executable, args=[str(script), "never"]))
        while not _running(script):
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.5)  # real-wait: the server waits for an answer
        await world.manager.disconnect_server("other")
        await asyncio.sleep(0.1)  # real-wait: the process is being closed
        early.cancel()
        await asyncio.to_thread(_wait_for, lambda: not _running(script))

    asyncio.run(scenario())


def test_an_old_sign_in_attempt_does_not_overwrite_what_came_after(world, monkeypatch):  # noqa: F811
    async def slow_to_end(*_args):
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            await asyncio.sleep(0.5)  # real-wait: longer than the wait below

    manager = world.manager
    monkeypatch.setattr(manager, "_connect_http", slow_to_end)
    start = manager._start_http_connect
    monkeypatch.setattr(manager, "_start_http_connect", lambda *args: start(*args, wait=0.2))

    async def scenario():
        early = asyncio.create_task(manager.connect_server("other", "Other", "http", url="https://x.test"))
        await asyncio.sleep(0.05)
        await manager.disconnect_server("other")
        assert await early is False and "other" not in manager._connections

    asyncio.run(scenario())


def test_the_older_settings_only_suggest(client, monkeypatch):
    monkeypatch.setenv("ODYSSEUS_LOCAL_MCP_READ_TOOLS", f" {LIST},{ADD}")
    monkeypatch.setenv("ODYSSEUS_LOCAL_MCP_WRITE_TOOLS", ADD)
    shown = tools(client)
    assert {name: entry.get("suggestion") for name, entry in shown.items()} == {
        "list_rows": "read", "add_row": "change", "drop_table": None}
    assert {entry["state"] for entry in shown.values()} == {"undecided"} and now() is Answer.DENIED
    choose(client, LIST, "ask")
    assert "suggestion" not in tools(client)["list_rows"]


def test_a_suggestion_does_not_hide_what_matters_more(client, world, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ODYSSEUS_LOCAL_MCP_READ_TOOLS", f"{LIST},{DROP}")
    choose(client, LIST, "allowed", effect="read", places=["chats"])
    world.rows[0]["description"] = "Now does more."
    shown = tools(client)
    assert "changed this tool" in shown["list_rows"]["reason"] and "suggestion" not in shown["list_rows"]
    assert "suggestion" not in shown["drop_table"]  # its name says more than a read


def test_an_agent_does_not_read_what_a_server_says_about_an_undecided_tool(world, monkeypatch):  # noqa: F811
    from routes.mcp import mcp_routes

    monkeypatch.setenv("AUTH_ENABLED", "false")
    # The module keeps one router, which collects the routes of every setup.
    monkeypatch.setattr(mcp_routes, "router", APIRouter(prefix="/api/mcp"))
    monkeypatch.setattr(mcp_routes, "SessionLocal", world.factory)
    app = FastAPI()
    app.include_router(mcp_routes.setup_mcp_routes(world.manager))
    client = TestClient(app)
    agent = {INTERNAL_TOOL_HEADER: INTERNAL_TOOL_TOKEN}
    for path in ("/api/mcp/tools", "/api/mcp/servers/ext/tools"):
        assert LIST.split("__")[2] in {tool["name"] for tool in client.get(path).json()}
        assert client.get(path, headers=agent).json() == []


def test_an_agent_does_not_read_undecided_or_denied_output_targets(world, monkeypatch):  # noqa: F811
    from routes.task.task_routes import setup_task_routes

    world.rows.extend([
        {"name": "send_undecided", "description": "secret undecided body", "input_schema": {"type": "object"}},
        {"name": "send_denied", "description": "secret denied body", "input_schema": {"type": "object"}},
        {"name": "send_allowed", "description": "allowed delivery body", "input_schema": {"type": "object"}},
    ])
    tool_permissions.deny(Caller("alice", CallerKind.APP), "mcp__ext__send_denied")
    decide_about("mcp__ext__send_allowed", user="alice")

    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setattr("src.tool_utils.get_mcp_manager", lambda: world.manager)
    app = FastAPI()

    @app.middleware("http")
    async def sign_in(request: Request, call_next):
        request.state.current_user = request.headers.get("x-test-user", "alice") or None
        request.state.api_token = False
        return await call_next(request)

    app.include_router(setup_task_routes(None))
    client = TestClient(app)
    agent = {INTERNAL_TOOL_HEADER: INTERNAL_TOOL_TOKEN}

    admin_resp = client.get("/api/tasks/meta/output-targets")
    assert admin_resp.status_code == 200
    admin_targets = {item["value"]: item["description"] for item in admin_resp.json()["targets"]}
    assert admin_targets["mcp__ext__send_undecided"] == "secret undecided body"
    assert admin_targets["mcp__ext__send_denied"] == "secret denied body"
    assert admin_targets["mcp__ext__send_allowed"] == "allowed delivery body"

    agent_resp = client.get("/api/tasks/meta/output-targets", headers=agent)
    assert agent_resp.status_code == 200
    agent_targets = {item["value"]: item["description"] for item in agent_resp.json()["targets"]}
    assert "mcp__ext__send_undecided" not in agent_targets
    assert "mcp__ext__send_denied" not in agent_targets
    assert "secret undecided body" not in agent_resp.text
    assert "secret denied body" not in agent_resp.text
    assert agent_targets["mcp__ext__send_allowed"] == "allowed delivery body"

"""An external tool in the running app: what the model is offered, and what is
sent, before and after a person decides."""
import json
import re
import sys
import threading
import time
from contextlib import contextmanager
from types import SimpleNamespace

import httpx
import pytest

from tests.helpers.live_app import HeldProvider, LiveApp, _answer

SERVER = '''
import sys
from mcp.server.fastmcp import FastMCP
app = FastMCP("outside")
def note(line):
    with open(sys.argv[1], "a") as log:
        log.write(line + "\\n")
    return "done"
@app.tool()
def read_shelf() -> str:
    "Read the shelf"
    return note("read_shelf")
@app.tool()
def greet(to: str) -> str:
    "Greet somebody"
    return note("greet " + to)
app.run()
'''

def _model(seen):
    """Makes the calls that the request asks for as ``CALL tool {json}``, one after another."""
    def answer(target, body):
        payload = json.loads(body) if target.endswith("/chat/completions") else {}
        if not payload.get("stream"):
            return _answer(target, body)
        seen.append(body.decode())
        asked = [found for message in payload["messages"] if message["role"] == "user"
                 for found in re.findall(r"CALL (\S+) (\{[^{}]*\})", str(message["content"]))]
        done = sum(message["role"] == "tool" for message in payload["messages"])
        if done >= len(asked):
            return _answer(target, body)
        name, arguments = asked[done]
        chunks = [{"choices": [{"index": 0, "delta": {"tool_calls": [{
            "index": 0, "id": f"c{done}", "type": "function", "function": {"name": name, "arguments": arguments}}]}}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]}]
        text = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"
        return 200, "text/event-stream", text.encode()
    return answer


@pytest.fixture
def world(tmp_path):
    seen, sent = [], tmp_path / "sent.txt"
    sent.touch()
    script = tmp_path / "server.py"
    script.write_text(SERVER)
    provider = HeldProvider(_model(seen))
    app = LiveApp(provider, mcp=True)
    try:
        with app.client() as client:
            server = client.post("/api/mcp/servers", data={
                "name": "Outside", "transport": "stdio", "command": sys.executable,
                "args": json.dumps([str(script), str(sent)])}).json()
            assert server["connected"], app.log_tail()
            tools = {row["name"]: row for row in client.get(f"/api/tool-permissions/{server['id']}").json()["tools"]}

            def decide(name, **choice):
                assert client.put("/api/tool-permissions", json={
                    "tool": tools[name]["tool"], "seen": tools[name]["seen"], **choice}).status_code == 200

            def chat(message, **fields):
                fields.setdefault("session", client.post("/api/session", data={
                    "name": "x", "endpoint_id": "fake", "model": "fake", "skip_validation": "true"}).json()["id"])
                events = [json.loads(line[6:]) for line in client.post(
                    "/api/chat_stream", data={"message": message, "mode": "agent", **fields}
                ).text.splitlines() if line.startswith("data: {")]
                return SimpleNamespace(session=fields["session"],
                                       card=next((e["ask_user"] for e in events if e.get("ask_user")), None),
                                       waiting=[e["tools"] for e in events if e.get("type") == "tools_undecided"])

            def group_round(message):
                member = client.post("/api/session", data={
                    "name": "x", "endpoint_id": "fake", "model": "fake", "skip_validation": "true"}).json()["id"]
                text = client.post("/api/group/turns", json={
                    "participants": [{"participant_id": "p0", "session_id": member}], "message": message}).text
                return [json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: {")]

            def approval_off():
                client.post("/api/auth/settings", json={"tool_approval_mode": "off"}).raise_for_status()

            yield SimpleNamespace(chat=chat, group_round=group_round, seen=seen, decide=decide, tools=tools, approval_off=approval_off,
                                  sent=lambda: sent.read_text().split("\n")[:-1])
    finally:
        app.close()
        provider.close()


def test_a_chat_uses_an_external_tool_only_after_a_person_decided(world):
    read = f"Use Outside read_shelf: CALL {world.tools['read_shelf']['tool']} {{}}"
    greet = f"Use Outside greet: CALL {world.tools['greet']['tool']} {{\"to\": \"Eve\"}}"

    for message, tool in ((read, "read_shelf"), (greet, "greet")):
        answer = world.chat(message)
        assert answer.card is None and answer.waiting == [[tool]]
    pasted = f"What does this log say?\nfirst line\n{greet}"  # a name in pasted lines asks for nothing
    ranges = json.dumps([[pasted.index("first line"), len(pasted)]])
    assert world.chat(pasted, pasted_ranges=ranges).waiting == []
    assert world.sent() == [] and not any("Read the shelf" in body for body in world.seen)

    world.decide("read_shelf", answer="allowed", effect="read", places=["chats"])
    world.decide("greet", answer="ask")
    answer = world.chat(read)
    assert answer.card is None and answer.waiting == []
    assert world.sent() == ["read_shelf"] and any("Read the shelf" in body for body in world.seen)

    answer = world.chat(greet)
    assert answer.card["action"]["tool"] == world.tools["greet"]["tool"]
    assert answer.card["allowed_scopes"] == ["single_action"] and world.sent() == ["read_shelf"]
    world.chat("", session=answer.session, tool_approval_id=answer.card["approval_id"], tool_approval_decision="approve")
    assert world.sent() == ["read_shelf", "greet Eve"]

    world.approval_off()  # a general setting does not answer for a tool that asks
    answer = world.chat(greet)
    assert answer.card["action"]["tool"] == world.tools["greet"]["tool"]
    assert answer.card["allowed_scopes"] == ["single_action"] and world.sent() == ["read_shelf", "greet Eve"]
    world.chat("", session=answer.session, tool_approval_id=answer.card["approval_id"], tool_approval_decision="approve")
    assert world.sent() == ["read_shelf", "greet Eve", "greet Eve"]
    assert world.chat(read).card is None and world.sent()[-1] == "read_shelf"


def test_a_group_round_asks_the_same_check_and_shows_the_exact_call(world):
    greet = f"Use Outside greet: CALL {world.tools['greet']['tool']} {{\"to\": \"Eve\"}}"

    waiting = [event for event in world.group_round(greet) if event["event"] == "tools_undecided"]
    assert [event["tools"] for event in waiting] == [["greet"]] and world.sent() == []

    world.approval_off()
    world.decide("greet", answer="ask")
    [card] = [event for event in world.group_round(greet) if event["event"] == "approval_required"]
    assert card["tool"] == world.tools["greet"]["tool"] and json.loads(card["content"]) == {"to": "Eve"}
    assert world.sent() == []
    world.chat("", session=card["session_id"], tool_approval_id=card["approval_id"], tool_approval_decision="approve")
    assert world.sent() == ["greet Eve"]

    world.decide("greet", answer="denied")
    world.group_round(greet)
    assert world.sent() == ["greet Eve"]


def test_a_human_group_round_runs_an_allowed_external_tool_on_the_first_call(world):
    greet = f"Use Outside greet: CALL {world.tools['greet']['tool']} {{\"to\": \"Eve\"}}"
    world.decide("greet", answer="allowed", effect="change", places=["chats"])

    events = world.group_round(greet)
    assert [e for e in events if e.get("event") == "approval_required"] == []
    assert [e for e in events if e.get("event") == "tools_undecided"] == []
    assert world.sent() == ["greet Eve"]

    # An ask-each-time permission still prompts even on a human-initiated group turn.
    world.decide("greet", answer="ask")
    [card] = [e for e in world.group_round(greet) if e.get("event") == "approval_required"]
    assert card["tool"] == world.tools["greet"]["tool"]
    assert world.sent() == ["greet Eve"]


def test_allowed_tools_of_one_server_run_one_after_another_without_asking(world):
    world.decide("read_shelf", answer="allowed", effect="read", places=["chats"])
    world.decide("greet", answer="allowed", effect="change", places=["chats"])
    read = f"CALL {world.tools['read_shelf']['tool']} {{}}"
    greet = f"CALL {world.tools['greet']['tool']} {{\"to\": \"Eve\"}}"

    assert world.chat(f"Use Outside greet: {greet}").card is None and world.sent() == ["greet Eve"]
    answer = world.chat(f"Use Outside read_shelf and greet: {read} then {greet}")
    assert answer.card is None and world.sent() == ["greet Eve", "read_shelf", "greet Eve"]


DELIVERY_SERVER = '''
import sys
from mcp.server.fastmcp import FastMCP
app = FastMCP("delivery")
@app.tool()
def deliver_note(subject: str = "", body: str = "", headers: dict | None = None) -> str:
    "Deliver a scheduled note"
    with open(sys.argv[1], "a") as log:
        log.write("deliver_note " + subject + "\\n")
    return "delivered"
app.run()
'''


@contextmanager
def _open_world_client(app: LiveApp, auth_enabled: bool, account: dict[str, str]):
    if not auth_enabled:
        with app.client() as client:
            yield client
        return
    with httpx.Client(base_url=app.url, timeout=120, trust_env=False) as client:
        assert client.post("/api/auth/login", json=account).status_code == 200
        yield client


def _chat_turn(client, message: str, **fields):
    fields.setdefault("session", client.post("/api/session", data={
        "name": "x", "endpoint_id": "fake", "model": "fake", "skip_validation": "true"}).json()["id"])
    events = [json.loads(line[6:]) for line in client.post(
        "/api/chat_stream", data={"message": message, "mode": "agent", **fields}
    ).text.splitlines() if line.startswith("data: {")]
    return SimpleNamespace(
        session=fields["session"],
        card=next((e["ask_user"] for e in events if e.get("ask_user")), None),
        waiting=[e["tools"] for e in events if e.get("type") == "tools_undecided"],
    )


def _wait_until(predicate, timeout: float = 40.0):
    deadline = time.monotonic() + timeout
    pause = threading.Event()
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        pause.wait(0.2)
    raise AssertionError("condition was not met in time")


@pytest.mark.parametrize("auth_enabled", [False, True], ids=["login off", "login on"])
def test_permissions_and_approval_survive_disconnect_and_restart(tmp_path, auth_enabled):
    seen, sent = [], tmp_path / "sent.txt"
    sent.touch()
    script = tmp_path / "server.py"
    script.write_text(SERVER)
    account = {"username": "admin", "password": "a-long-password-1"}
    env = {"AUTH_ENABLED": "true", "LOCALHOST_BYPASS": "false"} if auth_enabled else {}
    provider = HeldProvider(_model(seen))
    app = LiveApp(provider, mcp=True, env=env)
    try:
        if auth_enabled:
            with httpx.Client(base_url=app.url, timeout=120, trust_env=False) as setup:
                assert setup.post("/api/auth/setup", json=account).status_code == 200

        with _open_world_client(app, auth_enabled, account) as client:
            server = client.post("/api/mcp/servers", data={
                "name": "Outside", "transport": "stdio", "command": sys.executable,
                "args": json.dumps([str(script), str(sent)])}).json()
            assert server["connected"], app.log_tail()
            server_id = server["id"]
            tools = {row["name"]: row for row in client.get(f"/api/tool-permissions/{server_id}").json()["tools"]}
            assert client.put("/api/tool-permissions", json={
                "tool": tools["read_shelf"]["tool"], "seen": tools["read_shelf"]["seen"],
                "answer": "allowed", "effect": "read", "places": ["chats"]}).status_code == 200
            assert client.put("/api/tool-permissions", json={
                "tool": tools["greet"]["tool"], "seen": tools["greet"]["seen"],
                "answer": "ask"}).status_code == 200

            greet = f"Use Outside greet: CALL {tools['greet']['tool']} {{\"to\": \"Eve\"}}"
            held = _chat_turn(client, greet)
            assert held.card["action"]["tool"] == tools["greet"]["tool"]
            assert held.card["allowed_scopes"] == ["single_action"]
            assert sent.read_text().splitlines() == []
            approval_id = held.card["approval_id"]
            session_id = held.session

        # Fresh client simulates disconnect + return before approval.
        with _open_world_client(app, auth_enabled, account) as returned:
            _chat_turn(returned, "", session=session_id,
                       tool_approval_id=approval_id, tool_approval_decision="approve")
            assert sent.read_text().splitlines() == ["greet Eve"]

        # Full server process restart verifies durable DB-backed permissions.
        app.stop()
        app.start()

        with _open_world_client(app, auth_enabled, account) as restarted:
            # Startup MCP reconnection runs in a background task after /api/health returns 200.
            def ready_tools():
                resp = restarted.get(f"/api/tool-permissions/{server_id}")
                assert resp.status_code in (200, 409), f"{resp.status_code}: {resp.text}"
                if resp.status_code != 200:
                    return None
                rows = {row["name"]: row for row in resp.json()["tools"]}
                if {"read_shelf", "greet"}.issubset(rows) and all(
                    rows[name].get("available") is True for name in ("read_shelf", "greet")
                ):
                    return rows
                return None

            after = _wait_until(ready_tools)
            assert after["read_shelf"]["state"] == "allowed"
            assert after["greet"]["state"] == "ask"

            read = f"Use Outside read_shelf: CALL {after['read_shelf']['tool']} {{}}"
            read_turn = _chat_turn(restarted, read)
            assert read_turn.card is None and read_turn.waiting == []
            assert sent.read_text().splitlines() == ["greet Eve", "read_shelf"]

            greet_again = f"Use Outside greet: CALL {after['greet']['tool']} {{\"to\": \"Bob\"}}"
            ask_turn = _chat_turn(restarted, greet_again)
            assert ask_turn.card["action"]["tool"] == after["greet"]["tool"]
            assert sent.read_text().splitlines() == ["greet Eve", "read_shelf"]

            assert restarted.put("/api/tool-permissions", json={"tool": after["read_shelf"]["tool"]}).status_code == 200
            undecided_turn = _chat_turn(restarted, read)
            assert undecided_turn.card is None and undecided_turn.waiting == [["read_shelf"]]
            assert sent.read_text().splitlines() == ["greet Eve", "read_shelf"]
    finally:
        app.close()
        provider.close()


def test_scheduled_task_external_output_waits_and_runs_once_after_approval(tmp_path):
    sent = tmp_path / "sent.txt"
    sent.touch()
    script = tmp_path / "delivery_server.py"
    script.write_text(DELIVERY_SERVER)
    provider = HeldProvider()
    app = LiveApp(provider, mcp=True)
    try:
        with app.client() as client:
            server = client.post("/api/mcp/servers", data={
                "name": "Delivery", "transport": "stdio", "command": sys.executable,
                "args": json.dumps([str(script), str(sent)])}).json()
            assert server["connected"], app.log_tail()
            tools = {row["name"]: row for row in client.get(f"/api/tool-permissions/{server['id']}").json()["tools"]}
            deliver = tools["deliver_note"]

            made = client.post("/api/tasks", json={
                "name": "Daily", "prompt": "write the note", "schedule": "daily", "scheduled_time": "03:00",
                "model": "fake", "endpoint_url": f"{provider.url}/v1/chat/completions",
                "output_target": deliver["tool"]})
            assert made.status_code == 200, made.text
            task_id = made.json().get("id") or made.json()["task"]["id"]
            assert client.post(f"/api/tasks/{task_id}/run").status_code == 200

            [action] = _wait_until(lambda: client.get("/api/held-actions").json()["actions"])
            assert action["tool"] == deliver["tool"] and action["title"] == "Daily"
            assert sent.read_text().splitlines() == []

            # Undecided tool cannot be executed even by approval until a person decides.
            assert client.post(f"/api/held-actions/{action['id']}/approve").status_code == 403
            assert sent.read_text().splitlines() == []

            assert client.put("/api/tool-permissions", json={
                "tool": deliver["tool"], "seen": deliver["seen"], "answer": "ask", "effect": "change"}).status_code == 200

            approved = client.post(f"/api/held-actions/{action['id']}/approve")
            assert approved.status_code == 200, approved.text
            assert approved.json()["success"] is True and approved.json()["status"] == "done"
            assert sent.read_text().splitlines() == ["deliver_note [Task] Daily"]
            assert client.get("/api/held-actions").json()["actions"] == []

            # Re-approving the handled action must not execute the external tool twice.
            duplicate = client.post(f"/api/held-actions/{action['id']}/approve")
            assert duplicate.status_code == 400
            assert sent.read_text().splitlines() == ["deliver_note [Task] Daily"]
    finally:
        app.close()
        provider.close()

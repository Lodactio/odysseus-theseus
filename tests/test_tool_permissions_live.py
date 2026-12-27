"""An external tool in the running app: what the model is offered, and what is
sent, before and after a person decides."""
import json
import re
import subprocess
import sys
import time

import pytest

from tests.helpers.live_app import ROOT, HeldProvider, LiveApp, _answer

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

SAVE = '''
import json, sys
from core.database import McpServer, SessionLocal
with SessionLocal.begin() as db:
    db.add(McpServer(id="outside", name="Outside", transport="stdio", command=sys.executable,
                     args=json.dumps(sys.argv[1:]), env="{}", is_enabled=True))
'''

# What Settings does, from a second connection to the same server.
DECIDE = '''
import asyncio, json, sys
from core.database import McpServer, SessionLocal
from src import tool_permissions, tool_utils
from src.execution.caller import Caller, CallerKind
from src.mcp_manager import McpManager
from tests.helpers.tool_permissions import decide_about
async def main():
    manager = McpManager()
    tool_utils.set_mcp_manager(manager)
    with SessionLocal() as db:
        server = db.get(McpServer, "outside")
    await manager.connect_server(server.id, server.name, server.transport, command=server.command,
                                 args=json.loads(server.args), env={})
    decide_about("mcp__outside__read_shelf", "read", user="")
    decide_about("mcp__outside__greet", "change", ask=True, user="")
    await manager.disconnect_all()
asyncio.run(main())
'''


def _model(seen):
    """Makes the call that the last request asks for as ``CALL tool {json}``."""
    def answer(target, body):
        payload = json.loads(body) if target.endswith("/chat/completions") else {}
        if not payload.get("stream"):
            return _answer(target, body)
        seen.append(body.decode())
        asked = [found for message in payload["messages"] if message["role"] == "user"
                 for found in re.findall(r"CALL (\S+) (\{[^{}]*\})", str(message["content"]))]
        if not asked or any(message["role"] == "tool" for message in payload["messages"]):
            return _answer(target, body)
        name, arguments = asked[-1]
        chunks = [{"choices": [{"index": 0, "delta": {"tool_calls": [{
            "index": 0, "id": "c1", "type": "function", "function": {"name": name, "arguments": arguments}}]}}]},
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
        def run(code, *args):
            subprocess.run([sys.executable, "-c", code, *args], cwd=ROOT, env=app._env, check=True, timeout=120)

        app.stop()
        run(SAVE, str(script), str(sent))
        app.start()
        with app.client() as client:
            deadline = time.monotonic() + 60
            while client.get("/api/mcp/servers").json()[0]["status"] != "connected":
                assert time.monotonic() < deadline, app.log_tail()
                time.sleep(0.2)  # real-wait: another process connects

            def chat(message, **fields):
                fields.setdefault("session", client.post("/api/session", data={
                    "name": "x", "endpoint_id": "fake", "model": "fake", "skip_validation": "true"}).json()["id"])
                events = [json.loads(line[6:]) for line in client.post(
                    "/api/chat_stream", data={"message": message, "mode": "agent", **fields}
                ).text.splitlines() if line.startswith("data: {")]
                return fields["session"], next((e["ask_user"] for e in events if e.get("ask_user")), None)

            def approval_off():
                client.post("/api/auth/settings", json={"tool_approval_mode": "off"}).raise_for_status()

            yield chat, seen, lambda: sent.read_text().split("\n")[:-1], lambda: run(DECIDE), approval_off
    finally:
        app.close()
        provider.close()


def test_a_chat_uses_an_external_tool_only_after_a_person_decided(world):
    chat, seen, sent, decide, approval_off = world
    read = "Use Outside read_shelf: CALL mcp__outside__read_shelf {}"
    greet = 'Use Outside greet: CALL mcp__outside__greet {"to": "Eve"}'

    for message in (read, greet):
        assert chat(message)[1] is None
    assert sent() == [] and not any("Read the shelf" in body for body in seen)

    decide()
    assert chat(read)[1] is None
    assert sent() == ["read_shelf"] and any("Read the shelf" in body for body in seen)

    session, card = chat(greet)
    assert card["action"]["tool"] == "mcp__outside__greet" and card["allowed_scopes"] == ["single_action"]
    assert sent() == ["read_shelf"]
    chat("", session=session, tool_approval_id=card["approval_id"], tool_approval_decision="approve")
    assert sent() == ["read_shelf", "greet Eve"]

    approval_off()  # a general setting does not answer for a tool that asks
    session, card = chat(greet)
    assert card["action"]["tool"] == "mcp__outside__greet" and card["allowed_scopes"] == ["single_action"]
    assert sent() == ["read_shelf", "greet Eve"]
    chat("", session=session, tool_approval_id=card["approval_id"], tool_approval_decision="approve")
    assert sent() == ["read_shelf", "greet Eve", "greet Eve"]
    assert chat(read)[1] is None and sent()[-1] == "read_shelf"

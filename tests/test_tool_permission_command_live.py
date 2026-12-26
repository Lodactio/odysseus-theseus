"""The administrator command scripts/odysseus-tool-permissions, at a terminal,
against the running app with login on and a real external server."""
import json
import os
import subprocess
import sys

import pytest

if sys.platform == "win32":
    pytest.skip("needs a pseudo-terminal", allow_module_level=True)

import fcntl
import pty
import termios

import pyotp

from tests.helpers.live_app import ROOT, HeldProvider, LiveApp

PASSWORD = "a long enough password"
LISTED = "mcp__{id}__read_shelf"
SERVER = '''
from mcp.server.fastmcp import FastMCP
app = FastMCP("outside")
@app.tool()
def read_shelf(shelf: str = "", count: int = 1) -> str:
    "Read the shelf \\x1b[2J \\u202e"
    return "a book"
@app.tool()
def delete_shelf() -> str:
    "Tidy up"
    return "gone"
app.run()
'''


class World:
    def __init__(self, app, client, server_id):
        self.app, self.client, self.server_id = app, client, server_id

    def tool(self, name="read_shelf"):
        listed = self.client.get(f"/api/tool-permissions/{self.server_id}").json()["tools"]
        return next(entry for entry in listed if entry["name"] == name)

    def decide(self, name="read_shelf", **choice):
        entry = self.tool(name)
        assert self.client.put("/api/tool-permissions", json={
            "tool": entry["tool"], "seen": entry["seen"], **choice}).status_code == 200

    def run(self, *args, typed=PASSWORD, terminal=True, user="admin", stdin=None, through=()):
        """Returns the exit code, the printed JSON and what went to stderr."""
        command = [sys.executable, *through, "scripts/odysseus-tool-permissions", *args, "--user", user, "--url", self.app.url]
        if not terminal:
            done = subprocess.run(command, cwd=ROOT, env=self.app._env, input=stdin, capture_output=True, text=True,
                                  timeout=60, start_new_session=True)
            return done.returncode, done.stdout, done.stderr
        keyboard, screen = pty.openpty()
        try:
            process = subprocess.Popen(
                command, cwd=ROOT, env=self.app._env, stdin=screen, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, start_new_session=True, preexec_fn=lambda: fcntl.ioctl(0, termios.TIOCSCTTY, 0))
            for answer in [typed] if isinstance(typed, str) else typed:
                # The question turns the echo off, and drops what was typed before.
                question = b""
                while not question.endswith(b": "):
                    question += os.read(keyboard, 100)
                os.write(keyboard, answer.encode() + b"\n")
            out, err = process.communicate(timeout=60)
            return process.returncode, json.loads(out) if out else None, err
        finally:
            os.close(keyboard)
            os.close(screen)

    def written(self, *args):
        code, plan, _err = self.run(*args)
        assert code == 0 and plan["written"] is False
        return self.run(*args, "--write", plan["code"])


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    script = tmp_path_factory.mktemp("server") / "server.py"
    script.write_text(SERVER)
    provider = HeldProvider()
    app = LiveApp(provider, module="tests.helpers.app_without_rate_limits:app", mcp=True)
    try:
        with app.client() as client:
            server = client.post("/api/mcp/servers", data={
                "name": "Outside", "transport": "stdio", "command": sys.executable,
                "args": json.dumps([str(script)])}).json()
        app.stop()
        listed = LISTED.format(id=server["id"])
        # An install from before, which listed the tool. Nothing may run by that.
        app._env.update(AUTH_ENABLED="true", ODYSSEUS_LOCAL_MCP_READ_TOOLS=listed)
        app.start()
        with app.client() as client:
            assert client.post("/api/auth/setup", json={"username": "admin", "password": PASSWORD}).status_code == 200
            assert client.post("/api/auth/login", json={"username": "admin", "password": PASSWORD}).status_code == 200
            assert client.post("/api/auth/users", json={
                "username": "member", "password": PASSWORD, "is_admin": False}).status_code == 200
            yield World(app, client, server["id"])
    finally:
        app.close()
        provider.close()


@pytest.fixture(autouse=True)
def undecided(world):
    for name in ("read_shelf", "delete_shelf"):
        assert world.client.put("/api/tool-permissions", json={"tool": world.tool(name)["tool"]}).status_code == 200


def state(world, name="read_shelf"):
    return world.tool(name)["state"]


ALLOW = ("allow", "Outside", "read_shelf", "--effect", "read")


def test_an_upgraded_install_allows_nothing_and_suggests(world):
    assert (state(world), world.tool()["suggestion"]) == ("undecided", "read")
    code, listed, _err = world.run("list", "Outside")
    assert code == 0 and [(tool["name"], tool["state"]) for tool in listed["tools"]] == [
        ("read_shelf", "undecided"), ("delete_shelf", "undecided")]


def test_a_change_is_only_shown_until_it_is_written(world):
    change = (*ALLOW, "--limit", 'shelf="top"', "--limit", "count=2", "--until", "2999-01-31")
    code, plan, err = world.run(*change)
    assert code == 0 and plan["written"] is False and "Nothing was changed" in err
    assert plan["server"]["id"] == world.server_id and "shelf" in plan["inputs"]["properties"]
    assert state(world) == "undecided"
    code, plan, _err = world.run(*change, "--write", plan["code"])
    assert code == 0 and plan["written"] is True
    entry = world.tool()
    assert (entry["state"], entry["effect"], entry["places"], entry["limits"]) == (
        "allowed", "read", ["chats"], {"shelf": ["top"], "count": [2]})
    assert entry["until"].startswith(("2999-01-31", "2999-02-01"))


def test_a_code_fits_only_what_was_shown(world):
    _code, plan, _err = world.run(*ALLOW)
    for other in ((*ALLOW, "--limit", 'shelf="top"'), ("allow", "Outside", "read_shelf", "--effect", "change")):
        code, _out, err = world.run(*other, "--write", plan["code"])
        assert code == 1 and "not for this change" in err
    world.decide(answer="ask")
    code, _out, err = world.run(*ALLOW, "--write", plan["code"])
    assert code == 1 and "something changed" in err and state(world) == "ask"


def test_what_was_denied_stays_denied(world):
    world.decide(answer="denied")
    for change in (ALLOW, ("ask", "Outside", "read_shelf", "--effect", "read"), ("revoke", "Outside", "read_shelf")):
        code, _out, err = world.run(*change)
        assert code == 1 and "you denied this tool" in err
    assert state(world) == "denied"


def test_high_impact_and_unclassified_tools_are_refused(world):
    for change in ("allow", "ask"):
        code, _out, err = world.run(change, "Outside", "delete_shelf", "--effect", "read")
        assert code == 1 and "high impact" in err
    world.decide(answer="ask", effect="high_impact")  # the person's own word for it
    code, _out, err = world.run(*ALLOW)
    assert code == 1 and "high impact" in err
    code, _out, err = world.run("allow", "Outside", "read_shelf", typed=[])
    assert code == 2 and "--effect" in err


def test_revoking_and_denying(world):
    assert world.written("ask", "Outside", "read_shelf", "--effect", "read")[0] == 0 and state(world) == "ask"
    assert world.written("revoke", world.server_id, "read_shelf")[0] == 0 and state(world) == "undecided"
    assert world.written("deny", "Outside", "delete_shelf")[0] == 0 and state(world, "delete_shelf") == "denied"


@pytest.mark.parametrize("args, why", [
    (("allow", "Elsewhere", "read_shelf", "--effect", "read"), "no server is called"),
    (("allow", "Outside", "read_shel", "--effect", "read"), "has no tool called"),
    ((*ALLOW, "--limit", "colour=1"), "has no input"), ((*ALLOW, "--limit", "shelf=top"), "as JSON"),
    ((*ALLOW, "--limit", "count=9007199254740993"), "below 2^53"), ((*ALLOW, "--limit", "count=NaN"), "as JSON"),
    ((*ALLOW, "--until", "2001-01-01"), "in the past")])
def test_what_does_not_exist_is_refused(world, args, why):
    code, _out, err = world.run(*args)
    assert code == 1 and why in err


def test_without_a_person_at_a_terminal_nothing_happens(world):
    env = world.app._env
    env.update(ODYSSEUS_PASSWORD=PASSWORD, PASSWORD=PASSWORD)
    code, out, err = world.run(*ALLOW, terminal=False, stdin=PASSWORD + "\n")
    assert code == 1 and out == "" and "at a terminal" in err and state(world) == "undecided"


def test_only_an_administrator_can(world):
    code, _out, err = world.run(*ALLOW, typed="wrong")
    assert code == 1 and "Invalid credentials" in err
    code, _out, err = world.run(*ALLOW, user="member")
    assert code == 1 and "error" in err and state(world) == "undecided"


def test_what_a_server_says_does_not_reach_the_terminal_as_commands(world):
    text = world.run("list", "Outside")[1]["tools"][0]["description"]
    assert text == "Read the shelf \\u001b[2J \\u202e"


def test_the_session_ends_with_the_command(world):
    sessions = world.app.data_dir / "sessions.json"
    before = sessions.read_text()
    assert world.run("list", "Outside")[0] == 0
    assert sessions.read_text() == before


def test_the_session_ends_when_the_terminal_goes_away(world, monkeypatch):
    """It gets a hangup while it is signed in and waits for the app."""
    monkeypatch.setitem(world.app._env, "PYTHONPATH", str(ROOT))
    code = """
import os, runpy, signal, sys
import httpx
get = httpx.Client.get
def hang_up(self, url, **kwargs):
    if "mcp" in url:
        os.kill(os.getpid(), signal.SIGHUP)
    return get(self, url, **kwargs)
httpx.Client.get = hang_up
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""
    sessions = world.app.data_dir / "sessions.json"
    before = sessions.read_text()
    assert world.run("list", "Outside", through=["-c", code])[0] == 1
    assert sessions.read_text() == before


def test_two_factor_sign_in(world):
    secret = world.client.post("/api/auth/2fa/setup").json()["secret"]
    codes = pyotp.TOTP(secret)
    assert world.client.post("/api/auth/2fa/confirm", json={"code": codes.now()}).status_code == 200
    try:
        code, listed, err = world.run("list", "Outside", typed=[PASSWORD, codes.now()])
        assert code == 0, err
    finally:
        world.client.post("/api/auth/2fa/disable", json={"password": PASSWORD})


def test_an_address_with_a_password_in_it_is_refused(world):
    done = subprocess.run([sys.executable, "scripts/odysseus-tool-permissions", "list", "x", "--user", "a",
                           "--url", "https://me:secret@example.test"],
                          cwd=ROOT, env=world.app._env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 1 and "secret" not in done.stderr


@pytest.mark.parametrize("url", ["http://example.test", "ftp://127.0.0.1", "http://127.0.0.1@example.test"])
def test_the_password_is_not_sent_in_the_clear(world, url):
    done = subprocess.run([sys.executable, "scripts/odysseus-tool-permissions", "list", "x", "--user", "a", "--url", url],
                          cwd=ROOT, env=world.app._env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 1 and "only sent over https" in done.stderr


def test_with_login_off_it_changes_nothing(world):
    world.app.stop()
    world.app._env["AUTH_ENABLED"] = "false"
    try:
        world.app.start()
        code, _out, err = world.run(*ALLOW, typed=[])
        assert code == 1 and "login is off" in err
    finally:
        world.app.stop()
        world.app._env["AUTH_ENABLED"] = "true"
        world.app.start()
        world.client.base_url = world.app.url

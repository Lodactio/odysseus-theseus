"""A model-driven process cannot reach this server's own HTTP port."""
import asyncio
import os
import socket
import subprocess
import sys

import pytest

from src import bg_jobs, browser_identity, builtin_mcp, containment, port_guard, tool_execution
from src.agent_runtime.resources import ResourceIdentityError
from src.agent_tools import subprocess_tools
from src.tool_types import ToolBlock
from tests.runtime_evidence_helpers import server_authorized_executor

needs_landlock = pytest.mark.skipif(not port_guard.available(), reason="kernel without Landlock network rules")

CONNECT = """
import socket, sys
for port in map(int, sys.argv[1:]):
    try:
        socket.create_connection(("127.0.0.1", port), timeout=5).close()
        print(port, "open")
    except PermissionError:
        print(port, "refused by the kernel")
"""


@pytest.fixture
def listener():
    """A TCP server of this process, as uvicorn's is in the app."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        yield server.getsockname()[1]


@pytest.fixture
def other_server():
    """A server of another process, as the user's own local services are."""
    code = ("import socket\ns = socket.create_server(('127.0.0.1', 0))\n"
            "print(s.getsockname()[1], flush=True)\nwhile True: s.accept()")
    process = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    try:
        yield int(process.stdout.readline())
    finally:
        process.kill()
        process.wait()
        process.stdout.close()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
def test_the_ports_are_the_ones_this_process_listens_on(listener, other_server, monkeypatch):
    monkeypatch.setenv("APP_PORT", "7123")
    ports = port_guard.app_ports()
    assert listener in ports and 7123 in ports
    assert other_server not in ports


def test_a_malformed_configured_port_falls_back_to_the_default(monkeypatch):
    from src.constants import DEFAULT_APP_PORT
    monkeypatch.setenv("APP_PORT", "not a port")
    assert DEFAULT_APP_PORT in port_guard.app_ports()


@needs_landlock
@pytest.mark.skipif(not containment._bwrap_available(), reason="needs bubblewrap")
def test_a_contained_command_reaches_other_servers_but_not_this_one(tmp_path, monkeypatch, listener, other_server):
    monkeypatch.setattr(containment, "_store_path", lambda: tmp_path / "grants.json")
    workspace = tmp_path / "work"
    workspace.mkdir()
    grant = containment.acquire(subprocess_tools._owned_spec(str(workspace), dict(os.environ), 30), owner="test")
    assert containment.APP_PORT in grant.enforced
    result = asyncio.run(containment.run(
        grant, [sys.executable, "-I", "-c", CONNECT, str(listener), str(other_server)], argv=True))
    assert result.stdout.splitlines() == [f"{listener} refused by the kernel", f"{other_server} open"], result.stderr


@needs_landlock
def test_the_launcher_blocks_the_port_for_everything_it_starts(listener, other_server):
    command, args = port_guard.guarded_command(sys.executable, [
        "-c", "import subprocess, sys; subprocess.run([sys.executable, '-c', *sys.argv[1:]])",
        CONNECT, str(listener), str(other_server)])
    result = subprocess.run([command, *args], capture_output=True, text=True, timeout=30)
    assert result.stdout.splitlines() == [f"{listener} refused by the kernel", f"{other_server} open"], result.stderr


LOGIN_ON = {"AUTH_ENABLED": "true", "LOCALHOST_BYPASS": "false"}
LOGIN_OFF = [{"AUTH_ENABLED": "false", "LOCALHOST_BYPASS": "false"},
             {"AUTH_ENABLED": "true", "LOCALHOST_BYPASS": "true"}]


@pytest.fixture
def old_kernel(tmp_path, monkeypatch):
    """A host with a working sandbox and no way to refuse a port."""
    monkeypatch.setattr(containment, "_store_path", lambda: tmp_path / "grants.json")
    monkeypatch.setattr(port_guard, "available", lambda: False)
    monkeypatch.setattr(containment, "MECHANISMS", (
        containment.Mechanism("bubblewrap", 30, lambda: True, containment._bwrap_provides),))


def _set_login(monkeypatch, environment):
    for name, value in environment.items():
        monkeypatch.setenv(name, value)


def test_a_kernel_without_the_rules_is_reported_while_login_protects_the_port(tmp_path, monkeypatch, old_kernel):
    _set_login(monkeypatch, LOGIN_ON)
    grant = containment.acquire(containment.agent_spec(str(tmp_path), {}, 5), owner="test")
    assert containment.APP_PORT not in grant.enforced
    assert containment.APP_PORT in grant.degraded
    assert containment._child_limits_preexec(grant) is None
    assert port_guard.guarded_command("npx", ["-y", "x"]) == ("npx", ["-y", "x"])
    assert port_guard.spawn_hook("The browser") is None


@pytest.mark.parametrize("login", LOGIN_OFF)
def test_nothing_starts_when_login_is_off_and_the_port_cannot_be_blocked(tmp_path, monkeypatch, old_kernel, login):
    _set_login(monkeypatch, login)
    with pytest.raises(containment.ContainmentUnavailable) as refused:
        containment.acquire(containment.agent_spec(str(tmp_path), {}, 5), owner="test")
    assert refused.value.missing == {containment.APP_PORT}
    answer = containment.unavailable_tool_result(refused.value, tool="bash")
    assert "command not executed" in answer["error"] and "Turn login on" in answer["error"]
    with pytest.raises(port_guard.PortUnprotected, match="Turn login on"):
        port_guard.guarded_command("npx", ["-y", "x"])
    with pytest.raises(ResourceIdentityError, match="Turn login on"):
        asyncio.run(browser_identity.run_client(["/bin/true"], env={}, cwd="/"))


@pytest.mark.parametrize("tool, content", [
    ("bash", "echo hello"), ("bash", "#!bg\necho hello"), ("python", "print('hello')")])
async def test_the_agent_is_told_why_its_command_did_not_run(tmp_path, monkeypatch, old_kernel, tool, content):
    from src.agent_runtime import process_resources

    _set_login(monkeypatch, LOGIN_OFF[0])
    workspace = tmp_path / "work"
    workspace.mkdir()
    monkeypatch.setattr(process_resources, "_LAUNCH_DIR", tmp_path / "launches")
    monkeypatch.setattr(bg_jobs, "_JOBS_DIR", tmp_path / "jobs")
    monkeypatch.setattr(bg_jobs, "_STORE", tmp_path / "jobs.json")
    monkeypatch.setattr(tool_execution, "_owner_is_admin", lambda owner: True)
    monkeypatch.setattr(bg_jobs.subprocess, "Popen", lambda *a, **k: pytest.fail("a job was started"))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", lambda *a, **k: pytest.fail("a command was started"))
    _, result = await server_authorized_executor(tool_execution.execute_tool_block)(
        ToolBlock(tool, content), session_id="chat", owner="alice", workspace=str(workspace),
        security_context=tool_execution.NO_TOOL_SECURITY_CONTEXT)
    assert result["containment"]["executed"] is False
    assert result["containment"]["unenforced_required"] == [containment.APP_PORT]
    assert "Turn login on" in result["error"]


@pytest.mark.parametrize("login", LOGIN_OFF)
def test_login_off_changes_nothing_where_the_port_can_be_blocked(tmp_path, monkeypatch, login):
    _set_login(monkeypatch, login)
    monkeypatch.setattr(port_guard, "available", lambda: True)
    monkeypatch.setattr(containment, "_store_path", lambda: tmp_path / "grants.json")
    monkeypatch.setattr(containment, "MECHANISMS", (
        containment.Mechanism("bubblewrap", 30, lambda: True, containment._bwrap_provides),))
    grant = containment.acquire(containment.agent_spec(str(tmp_path), {}, 5), owner="test")
    assert containment.APP_PORT in grant.enforced and grant.contained


def test_a_caller_cannot_drop_the_port_block(tmp_path):
    spec = containment.agent_spec(str(tmp_path), {}, 5, blocked_tcp_ports=())
    assert spec.blocked_tcp_ports == port_guard.app_ports()


def _started_built_in_servers(monkeypatch, tmp_path):
    started = {}

    class Manager:
        async def connect_server(self, *, server_id, command, args, **_):
            started[server_id] = [command, *args]
            return False

    monkeypatch.setattr(builtin_mcp, "MCP_DISABLED", False)
    monkeypatch.setattr(builtin_mcp, "_NODE_SERVERS_START_DELAY_SECONDS", 0)
    monkeypatch.setattr(builtin_mcp, "BROWSER_MCP_REQUIRE_CACHE", False)
    monkeypatch.setenv("ODYSSEUS_BROWSER_MCP_CACHE", str(tmp_path))

    async def register():
        await builtin_mcp.register_builtin_servers(Manager())
        await asyncio.gather(*builtin_mcp._BG_TASKS, return_exceptions=True)

    asyncio.run(register())
    return started


def test_the_built_in_browser_does_not_start_when_the_port_cannot_be_blocked(monkeypatch, tmp_path, old_kernel):
    _set_login(monkeypatch, LOGIN_OFF[0])
    assert "builtin_browser" not in _started_built_in_servers(monkeypatch, tmp_path)


def test_the_built_in_browser_starts_under_the_port_block(monkeypatch, tmp_path):
    monkeypatch.setattr(port_guard, "available", lambda: True)
    launch = _started_built_in_servers(monkeypatch, tmp_path)["builtin_browser"]
    assert launch[:2] == [sys.executable, "-I"] and launch[2] == os.path.abspath(port_guard.__file__)
    assert launch[4] == "--" and any("@playwright/mcp" in arg for arg in launch[5:])

"""A model-driven process cannot reach this server's own HTTP port."""
import asyncio
import os
import socket
import subprocess
import sys

import pytest

from src import builtin_mcp, containment, port_guard
from src.agent_tools import subprocess_tools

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


def test_a_kernel_without_the_rules_is_reported_and_not_hidden(tmp_path, monkeypatch):
    monkeypatch.setattr(containment, "_store_path", lambda: tmp_path / "grants.json")
    monkeypatch.setattr(port_guard, "available", lambda: False)
    monkeypatch.setattr(containment, "MECHANISMS", (
        containment.Mechanism("bubblewrap", 30, lambda: True, containment._bwrap_provides),))
    grant = containment.acquire(containment.agent_spec(str(tmp_path), {}, 5), owner="test")
    assert containment.APP_PORT not in grant.enforced
    assert containment.APP_PORT in grant.degraded
    assert containment._child_limits_preexec(grant) is None
    assert port_guard.guarded_command("npx", ["-y", "x"]) == ("npx", ["-y", "x"])


def test_a_caller_cannot_drop_the_port_block(tmp_path):
    spec = containment.agent_spec(str(tmp_path), {}, 5, blocked_tcp_ports=())
    assert spec.blocked_tcp_ports == port_guard.app_ports()


def test_the_built_in_browser_starts_under_the_port_block(monkeypatch, tmp_path):
    started = {}

    class Manager:
        async def connect_server(self, *, server_id, command, args, **_):
            started[server_id] = [command, *args]
            return False

    monkeypatch.setattr(port_guard, "available", lambda: True)
    monkeypatch.setattr(builtin_mcp, "MCP_DISABLED", False)
    monkeypatch.setattr(builtin_mcp, "_NODE_SERVERS_START_DELAY_SECONDS", 0)
    monkeypatch.setattr(builtin_mcp, "BROWSER_MCP_REQUIRE_CACHE", False)
    monkeypatch.setenv("ODYSSEUS_BROWSER_MCP_CACHE", str(tmp_path))

    async def register():
        await builtin_mcp.register_builtin_servers(Manager())
        await asyncio.gather(*builtin_mcp._BG_TASKS, return_exceptions=True)

    asyncio.run(register())
    launch = started["builtin_browser"]
    assert launch[:2] == [sys.executable, "-I"] and launch[2] == os.path.abspath(port_guard.__file__)
    assert launch[4] == "--" and any("@playwright/mcp" in arg for arg in launch[5:])

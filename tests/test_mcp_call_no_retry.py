"""MCP tool calls are never repeated automatically, and every server has a call timeout."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import src.mcp_manager as mcp_manager
from src.mcp_manager import McpManager
from src.tool_permissions import ExternalCall
from tests.helpers.tool_permissions import permit_everything


def _ok_result(text="ok"):
    return SimpleNamespace(content=[SimpleNamespace(text=text)], isError=False)


@pytest.fixture
def manager(monkeypatch):
    value = McpManager()
    monkeypatch.setattr(value, "_dispatch_block_reason", lambda *a: None)
    permit_everything(monkeypatch)
    return value


def _connect(manager, server_id, call_tool):
    session = SimpleNamespace(call_tool=call_tool)
    manager._sessions[server_id] = session
    manager._tools[server_id] = [{"name": "write"}]
    return session


def _set_timeout(monkeypatch, value):
    import src.settings as settings
    monkeypatch.setattr(settings, "get_setting", lambda key, default=None: value
                        if key == "mcp_call_timeout_seconds" else default)


def test_failed_builtin_call_restarts_server_but_is_not_repeated(manager, monkeypatch):
    _set_timeout(monkeypatch, 0)
    first = _connect(manager, "memory", AsyncMock(side_effect=RuntimeError("pipe closed")))
    replacement = SimpleNamespace(call_tool=AsyncMock(return_value=_ok_result()))

    async def reconnect(server_id):
        manager._sessions[server_id] = replacement
        return True

    manager._reconnect_builtin = AsyncMock(side_effect=reconnect)

    result = asyncio.run(manager.call_tool("mcp__memory__write", {"k": "v"}))

    assert result["exit_code"] == 1
    assert "restarted" in result["error"]
    assert "not repeated" in result["error"]
    assert "unknown" in result["error"]
    first.call_tool.assert_awaited_once()
    manager._reconnect_builtin.assert_awaited_once_with("memory")
    replacement.call_tool.assert_not_awaited()

    # The restarted server serves the next call normally.
    nxt = asyncio.run(manager.call_tool("mcp__memory__write", {"k": "v"}))
    assert nxt["exit_code"] == 0 and nxt["stdout"] == "ok"


def test_failed_builtin_call_reports_failed_restart(manager, monkeypatch):
    _set_timeout(monkeypatch, 0)
    _connect(manager, "memory", AsyncMock(side_effect=RuntimeError("boom")))
    manager._reconnect_builtin = AsyncMock(return_value=False)

    result = asyncio.run(manager.call_tool("mcp__memory__write", {}))

    assert result["exit_code"] == 1
    assert "could not be restarted" in result["error"]
    assert "not repeated" in result["error"]


def test_failed_external_call_is_not_reconnected_or_repeated(manager, monkeypatch):
    _set_timeout(monkeypatch, 0)
    session = _connect(manager, "custom", AsyncMock(side_effect=RuntimeError("remote error")))
    manager._reconnect_builtin = AsyncMock()

    result = asyncio.run(manager.call_tool("mcp__custom__write", {}, call=ExternalCall("admin")))

    assert result == {"error": "remote error", "exit_code": 1}
    session.call_tool.assert_awaited_once()
    manager._reconnect_builtin.assert_not_awaited()


def test_timed_out_call_is_abandoned_not_repeated(manager, monkeypatch):
    _set_timeout(monkeypatch, 5)
    session = _connect(manager, "memory", AsyncMock(return_value=_ok_result()))
    manager._reconnect_builtin = AsyncMock()
    seen = {}

    async def fake_wait_for(coro, timeout):
        seen["timeout"] = timeout
        coro.close()
        raise asyncio.TimeoutError

    monkeypatch.setattr(mcp_manager.asyncio, "wait_for", fake_wait_for)

    result = asyncio.run(manager.call_tool("mcp__memory__write", {}))

    assert seen["timeout"] == 5.0
    assert result["exit_code"] == 1
    assert "timed out after 5s" in result["error"]
    assert "not repeated" in result["error"] and "unknown" in result["error"]
    manager._reconnect_builtin.assert_not_awaited()
    session.call_tool.assert_not_awaited()


def test_zero_timeout_means_no_limit(manager, monkeypatch):
    _set_timeout(monkeypatch, 0)
    _connect(manager, "custom", AsyncMock(return_value=_ok_result("done")))

    async def fail_wait_for(*a, **k):
        raise AssertionError("no timeout expected")

    monkeypatch.setattr(mcp_manager.asyncio, "wait_for", fail_wait_for)

    result = asyncio.run(manager.call_tool("mcp__custom__write", {}, call=ExternalCall("admin")))
    assert result["stdout"] == "done"


@pytest.mark.parametrize("raw, expected", [
    (None, mcp_manager.DEFAULT_MCP_CALL_TIMEOUT_SECONDS),
    ("abc", mcp_manager.DEFAULT_MCP_CALL_TIMEOUT_SECONDS),
    (-3, mcp_manager.DEFAULT_MCP_CALL_TIMEOUT_SECONDS),
    (float("nan"), mcp_manager.DEFAULT_MCP_CALL_TIMEOUT_SECONDS),
    (0, None),
    ("600", 600.0),
    (10 ** 9, 86400.0),
])
def test_mcp_call_timeout_setting_is_validated(monkeypatch, raw, expected):
    _set_timeout(monkeypatch, raw)
    assert mcp_manager.mcp_call_timeout() == expected


def test_browser_keeps_its_own_limit_unless_global_is_lower(manager, monkeypatch):
    _connect(manager, mcp_manager.BROWSER_MCP_SERVER_ID, AsyncMock(return_value=_ok_result()))
    seen = []

    async def fake_wait_for(coro, timeout):
        seen.append(timeout)
        coro.close()
        raise asyncio.TimeoutError

    monkeypatch.setattr(mcp_manager.asyncio, "wait_for", fake_wait_for)
    monkeypatch.delenv("ODYSSEUS_BROWSER_MCP_CALL_TIMEOUT_S", raising=False)

    _set_timeout(monkeypatch, 1800)
    result = asyncio.run(manager.call_tool("mcp__builtin_browser__write", {}))
    assert "timed out after 90s and was not retried" in result["error"]

    _set_timeout(monkeypatch, 30)
    asyncio.run(manager.call_tool("mcp__builtin_browser__write", {}))
    assert seen == [90.0, 30.0]

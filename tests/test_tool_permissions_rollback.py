"""Database schema additivity and rollback safety for #278 external tool permissions.

Scope: proves that #278 creates only additive SQLite tables alongside existing
tables (`sessions`, `scheduled_tasks`, `mcp_servers`), that dropping those three
tables preserves pre-#278 rows intact, that restarting the app cleanly recreates
them, and that legacy `disabled_tools` and `ODYSSEUS_LOCAL_MCP_*` settings never
grant external tool access. It does not boot a previous Git commit binary in CI.
"""
import json
import sqlite3
import sys
from contextlib import closing

from tests.helpers.live_app import HeldProvider, LiveApp
from tests.test_tool_permissions_live import SERVER, _wait_until

ADDITIVE_TABLES = ("held_actions", "operation_permissions", "external_tool_calls")
EXISTING_TABLES = ("sessions", "scheduled_tasks", "mcp_servers")


def _table_names(db_path) -> set[str]:
    with closing(sqlite3.connect(db_path)) as conn:
        return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def test_additive_tables_survive_drop_and_restart_without_weakening_defaults(tmp_path):
    sent = tmp_path / "sent.txt"
    sent.touch()
    script = tmp_path / "server.py"
    script.write_text(SERVER)
    provider = HeldProvider()
    app = LiveApp(provider, mcp=True)
    db_path = app.data_dir / "app.db"
    try:
        with app.client() as client:
            session_id = client.post("/api/session", data={
                "name": "pre-existing", "endpoint_id": "fake", "model": "fake", "skip_validation": "true",
            }).json()["id"]
            made = client.post("/api/tasks", json={
                "name": "KeepMe", "prompt": "hello", "schedule": "daily", "scheduled_time": "03:00",
                "model": "fake", "endpoint_url": f"{provider.url}/v1/chat/completions",
            })
            assert made.status_code == 200, made.text
            task_id = made.json().get("id") or made.json()["task"]["id"]
            server = client.post("/api/mcp/servers", data={
                "name": "Outside", "transport": "stdio", "command": sys.executable,
                "args": json.dumps([str(script), str(sent)]),
            }).json()
            assert server["connected"], app.log_tail()
            server_id = server["id"]
            assert client.patch(
                f"/api/mcp/servers/{server_id}/tools",
                json={"disabled": ["read_shelf"]},
            ).status_code == 200
            tools = {row["name"]: row for row in client.get(f"/api/tool-permissions/{server_id}").json()["tools"]}
            assert tools["read_shelf"]["state"] == "denied"
            assert tools["greet"]["state"] == "undecided"
            greet_tool = tools["greet"]["tool"]
            read_tool = tools["read_shelf"]["tool"]

        app.stop()

        tables = _table_names(db_path)
        assert set(EXISTING_TABLES).issubset(tables)
        assert set(ADDITIVE_TABLES).issubset(tables)

        # Simulate rolling back to a pre-#278 schema by dropping only the additive tables.
        with closing(sqlite3.connect(db_path)) as conn:
            for table in ADDITIVE_TABLES:
                conn.execute(f"DROP TABLE {table}")
            conn.commit()
            assert conn.execute("SELECT id FROM sessions WHERE id = ?", (session_id,)).fetchone() == (session_id,)
            assert conn.execute("SELECT name FROM scheduled_tasks WHERE id = ?", (task_id,)).fetchone() == ("KeepMe",)
            row = conn.execute("SELECT name, disabled_tools FROM mcp_servers WHERE id = ?", (server_id,)).fetchone()
            assert row == ("Outside", json.dumps(["read_shelf"]))

        remaining = _table_names(db_path)
        assert set(EXISTING_TABLES).issubset(remaining)
        assert set(ADDITIVE_TABLES).isdisjoint(remaining)

        # Restart with legacy env grants set; additive tables recreate cleanly and nothing is granted.
        app._env["ODYSSEUS_LOCAL_MCP_READ_TOOLS"] = read_tool
        app._env["ODYSSEUS_LOCAL_MCP_WRITE_TOOLS"] = greet_tool
        app.start()

        restarted_tables = _table_names(db_path)
        assert set(ADDITIVE_TABLES).issubset(restarted_tables)

        with app.client() as client:
            assert any(t["id"] == task_id for t in client.get("/api/tasks").json()["tasks"])
            # Startup MCP reconnection runs in a background task after /api/health returns 200.
            def ready_tools():
                resp = client.get(f"/api/tool-permissions/{server_id}")
                if resp.status_code != 200:
                    return None
                rows = {row["name"]: row for row in resp.json()["tools"]}
                if {"read_shelf", "greet"}.issubset(rows) and all(
                    rows[name].get("available") is True for name in ("read_shelf", "greet")
                ):
                    return rows
                return None

            reloaded = _wait_until(ready_tools)
            assert reloaded["read_shelf"]["state"] == "denied"
            assert "suggestion" not in reloaded["read_shelf"]
            assert reloaded["greet"]["state"] == "undecided"
            assert reloaded["greet"]["suggestion"] == "change"
        assert sent.read_text().splitlines() == []
    finally:
        app.close()
        provider.close()

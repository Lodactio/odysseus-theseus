"""I2: the scheduled-stop loop skips every terminal status the state route knows."""
import json
from pathlib import Path

import pytest

from src import cookbook_serve_lifecycle as lifecycle
from src.cookbook_states import COOKBOOK_TERMINAL_STATUSES


def test_terminal_set_contents():
    assert COOKBOOK_TERMINAL_STATUSES == {
        "stopped", "done", "completed", "crashed", "error", "failed", "ended", "killed",
    }


def test_state_route_uses_the_shared_terminal_set():
    source = (Path(__file__).resolve().parent.parent / "routes" / "cookbook_routes.py").read_text(encoding="utf-8")
    assert "_task_status in COOKBOOK_TERMINAL_STATUSES" in source


@pytest.mark.asyncio
@pytest.mark.parametrize("status", sorted(COOKBOOK_TERMINAL_STATUSES))
async def test_tick_does_not_stop_terminal_tasks(tmp_path, monkeypatch, status):
    state_path = tmp_path / "cookbook_state.json"
    state_path.write_text(json.dumps({"tasks": [
        {"id": "t1", "type": "serve", "status": status, "_scheduledStopAtMs": 0},
    ]}), encoding="utf-8")
    attempts = []

    async def fake_stop_serve(session_id, remote_host="", ssh_port=""):
        attempts.append(session_id)
        return True

    monkeypatch.setattr(lifecycle, "COOKBOOK_STATE_FILE", str(state_path))
    monkeypatch.setattr(lifecycle, "_stop_serve", fake_stop_serve)

    await lifecycle._tick()

    assert attempts == []

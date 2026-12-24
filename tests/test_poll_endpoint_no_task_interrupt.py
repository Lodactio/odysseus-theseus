"""Regression tests for polling endpoints and foreground task interruption."""

import asyncio
import importlib

import pytest


@pytest.fixture(autouse=True)
def pause_on(monkeypatch):
    monkeypatch.setenv("BACKGROUND_TASK_FOREGROUND_GATE", "true")


def _reload_gate():
    import src.interactive_gate as ig

    importlib.reload(ig)
    return ig


@pytest.mark.parametrize("override, setting, expected", [
    (None, False, False),
    (None, True, True),
    ("", True, True),
    ("true", False, True),
    ("false", True, False),
])
def test_pause_is_a_setting_that_the_environment_overrides(monkeypatch, override, setting, expected):
    import src.settings

    ig = _reload_gate()
    if override is None:
        monkeypatch.delenv("BACKGROUND_TASK_FOREGROUND_GATE")
    else:
        monkeypatch.setenv("BACKGROUND_TASK_FOREGROUND_GATE", override)
    monkeypatch.setattr(src.settings, "load_settings", lambda: {ig.PAUSE_SETTING: setting})

    assert ig.pause_enabled() is expected
    assert ig.should_track_interactive_request("/api/calendar/events") is expected


def test_pause_is_off_by_default():
    from src.settings import DEFAULT_SETTINGS

    assert DEFAULT_SETTINGS["pause_background_while_active"] is False


def test_tasks_runs_recent_is_passive():
    ig = _reload_gate()

    assert not ig.should_track_interactive_request(
        "/api/tasks/runs/recent", "GET"
    )


def test_tasks_runs_recent_does_not_affect_other_task_paths():
    ig = _reload_gate()

    # A neighboring mutating path must remain interactive.
    assert ig.should_track_interactive_request(
        "/api/tasks/runs/recent/something", "POST"
    )


def test_heartbeat_does_not_stop_background_tasks_when_gate_disabled(monkeypatch):
    ig = _reload_gate()
    monkeypatch.setenv("BACKGROUND_TASK_FOREGROUND_GATE", "false")

    stop_calls = []

    async def fake_stop_background_tasks_for_foreground(*, reason):
        stop_calls.append(reason)

    result = asyncio.run(
        ig.maybe_stop_background_tasks_for_heartbeat(
            fake_stop_background_tasks_for_foreground
        )
    )

    assert result is False
    assert stop_calls == []


def test_heartbeat_stops_background_tasks_when_gate_enabled(monkeypatch):
    ig = _reload_gate()
    monkeypatch.setenv("BACKGROUND_TASK_FOREGROUND_GATE", "true")

    stop_calls = []

    async def fake_stop_background_tasks_for_foreground(*, reason):
        stop_calls.append(reason)

    result = asyncio.run(
        ig.maybe_stop_background_tasks_for_heartbeat(
            fake_stop_background_tasks_for_foreground
        )
    )

    assert result is True
    assert stop_calls == ["browser heartbeat"]

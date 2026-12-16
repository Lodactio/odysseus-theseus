"""Characterize the existing round and native output-budget boundaries."""

import pytest

from routes.chat_routes import _effective_agent_rounds, _effective_native_output_tokens
from src.agent_tools import MAX_AGENT_ROUNDS
from src.settings import DEFAULT_SETTINGS


def _native(**overrides):
    return {
        "surface": "odysseus-native",
        "terminal_agent": True,
        "unattended_mode": True,
        **overrides,
    }


@pytest.mark.parametrize("raw, expected", [
    (None, 20), (0, 20), ("invalid", 20), (-1, 1), (1, 1),
    ("35", 35), (200, 200), (201, 200),
])
def test_configured_round_budget(raw, expected):
    assert _effective_agent_rounds(raw, None, 20) == expected


def test_native_round_budget_precedes_progress_driven_workspace_mode():
    assert _effective_agent_rounds(
        35, _native(max_agent_rounds=500), 20, workspace_agent_intent=True,
    ) == 200
    assert _effective_agent_rounds(
        35, _native(max_agent_rounds="invalid"), 20, workspace_agent_intent=True,
    ) == 35


def test_workspace_and_interactive_tui_round_budget():
    tui = {"surface": "odysseus-tui"}
    assert _effective_agent_rounds(100, tui, 20, message="hello") == 20
    assert _effective_agent_rounds(100, tui, 20, workspace_agent_intent=True) is None
    assert _effective_agent_rounds(100, None, 20, workspace_agent_intent=True) is None


@pytest.mark.parametrize("requested, expected", [
    (None, 1024), ("invalid", 1024), (1, 256),
    (256, 256), (4096, 4096), (32768, 32768), (40000, 32768),
])
def test_unattended_native_output_budget(requested, expected):
    assert _effective_native_output_tokens(
        1024, _native(max_output_tokens=requested),
    ) == expected


def test_interactive_native_output_request_keeps_preset():
    assert _effective_native_output_tokens(
        1024, _native(unattended_mode=False, max_output_tokens=40000),
    ) == 1024


def test_legacy_round_cap_export_matches_default_setting():
    assert MAX_AGENT_ROUNDS == DEFAULT_SETTINGS["agent_max_rounds"] == 20

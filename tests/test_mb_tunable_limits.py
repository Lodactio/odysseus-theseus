"""The five values made tunable after Magic Begone: settings win, defaults hold."""
import pytest


@pytest.fixture
def fake_settings(monkeypatch):
    from src import settings

    values = {}
    monkeypatch.setattr(settings, "get_setting", lambda key, default=None: values.get(key, default))
    return values


def test_tool_output_scales_with_context_window(fake_settings):
    from src import tool_output_limit as t

    assert t.resolve_tool_output_chars(0) == t.MAX_OUTPUT_CHARS
    assert t.resolve_tool_output_chars(8_000) == t.MAX_OUTPUT_CHARS
    assert t.resolve_tool_output_chars(1_000_000) == 80_000


def test_tool_output_setting_overrides_scaling(fake_settings):
    from src import tool_output_limit as t

    fake_settings["tool_output_max_chars"] = 250_000
    assert t.resolve_tool_output_chars(8_000) == 250_000
    fake_settings["tool_output_max_chars"] = 10
    assert t.resolve_tool_output_chars(8_000) == t.MIN_EXPLICIT_TOOL_OUTPUT_CHARS


def test_bound_limit_reaches_truncate(fake_settings):
    from src import tool_output_limit as t
    from src.tool_utils import _truncate

    token = t.bind_tool_output_limit(1_000_000)
    try:
        assert t.tool_output_chars() == 80_000
        assert len(_truncate("x" * 50_000)) == 50_000
    finally:
        t.reset_tool_output_limit(token)
    assert t.tool_output_chars() == t.MAX_OUTPUT_CHARS
    assert len(_truncate("x" * 50_000)) < 50_000


def test_email_reply_temperature_setting(fake_settings):
    from src.email_reply_stream import DEFAULT_EMAIL_REPLY_TEMPERATURE, email_reply_temperature

    assert email_reply_temperature() == DEFAULT_EMAIL_REPLY_TEMPERATURE
    fake_settings["email_reply_temperature"] = 1.1
    assert email_reply_temperature() == 1.1
    fake_settings["email_reply_temperature"] = 9
    assert email_reply_temperature() == 2.0


def test_email_summary_budget_setting(fake_settings):
    from routes.email.email_helpers import DEFAULT_EMAIL_SUMMARY_MAX_TOKENS, email_summary_max_tokens

    assert email_summary_max_tokens() == DEFAULT_EMAIL_SUMMARY_MAX_TOKENS
    fake_settings["email_summary_max_tokens"] = 100_000
    assert email_summary_max_tokens() == 100_000


def test_memory_recall_count_pref_then_setting(fake_settings, monkeypatch):
    import routes.prefs_routes as prefs
    from src.chat_processor import memory_recall_count
    from src.constants import MEMORY_RECALL_COUNT

    monkeypatch.setattr(prefs, "_load_for_user", lambda owner: {})
    assert memory_recall_count("alice") == MEMORY_RECALL_COUNT
    fake_settings["memory_recall_count"] = 12
    assert memory_recall_count("alice") == 12
    monkeypatch.setattr(prefs, "_load_for_user", lambda owner: {"memory_recall_count": 30})
    assert memory_recall_count("alice") == 30
    monkeypatch.setattr(prefs, "_load_for_user", lambda owner: {"memory_recall_count": 0})
    assert memory_recall_count("alice") == 0


def test_artifact_nudge_cap_reads_the_setting():
    from pathlib import Path

    source = Path("src/agent_loop.py").read_text(encoding="utf-8")
    assert '_ARTIFACT_COMPLETION_NUDGES_SETTING = "agent_artifact_completion_nudges"' in source
    assert "_artifact_completion_nudges < _MAX_ARTIFACT_COMPLETION_NUDGES" not in source

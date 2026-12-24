"""Timeouts and limits that follow user settings (limits audit steps 3 and 4).

Covers src/llm_timeouts.py, the request-timeout middleware allowance in app.py,
the first-token watchdog, agent command timeouts, the native preview limits and
tool-output caps, research time budgets and the email synthesis ceiling.
"""
from pathlib import Path

import pytest

import src.llm_timeouts as lt
from src.settings import DEFAULT_SETTINGS
from tests.helpers.app_import_state import bind_app_upload_handler, preserve_upload_handler

ROOT = Path(__file__).resolve().parent.parent
LOCAL = "http://127.0.0.1:8080/v1"
HOSTED = "https://api.openai.com/v1"


@pytest.fixture
def settings(monkeypatch):
    """Patch src.settings.get_setting with a dict of overrides."""
    values = {}
    import src.settings as settings_mod

    real = settings_mod.get_setting

    def fake(key, default=None):
        if key in values:
            return values[key]
        return real(key, default)

    monkeypatch.setattr(settings_mod, "get_setting", fake)
    monkeypatch.delenv(lt.REQUEST_TIMEOUT_ENV, raising=False)
    monkeypatch.delenv(lt.FIRST_TOKEN_TIMEOUT_ENV, raising=False)
    return values


def test_new_settings_have_todays_defaults():
    assert DEFAULT_SETTINGS["request_timeout_seconds"] == 45
    assert DEFAULT_SETTINGS["first_token_timeout_seconds"] == 60
    assert DEFAULT_SETTINGS["quick_llm_timeout_seconds"] == 30
    assert DEFAULT_SETTINGS["background_llm_timeout_seconds"] == 180
    assert DEFAULT_SETTINGS["local_llm_timeout_multiplier"] == 2.0
    assert DEFAULT_SETTINGS["agent_command_timeout_seconds"] == 120


def test_llm_timeouts_keep_the_old_value_as_floor(settings):
    assert lt.quick_llm_timeout(15, HOSTED) == 30
    assert lt.quick_llm_timeout(40, HOSTED) == 40
    assert lt.background_llm_timeout(60, HOSTED) == 180
    assert lt.background_llm_timeout(240, HOSTED) == 240
    settings["background_llm_timeout_seconds"] = 600
    assert lt.background_llm_timeout(240, HOSTED) == 600


def test_local_endpoints_get_the_multiplier(settings):
    assert lt.quick_llm_timeout(15, LOCAL) == 60
    assert lt.background_llm_timeout(0, LOCAL) == 360
    settings["local_llm_timeout_multiplier"] = 3.5
    assert lt.quick_llm_timeout(0, LOCAL) == 105
    # Out-of-range and malformed values are clamped or fall back.
    settings["local_llm_timeout_multiplier"] = 0.1
    assert lt.local_llm_timeout_multiplier() == 1.0
    settings["local_llm_timeout_multiplier"] = "fast"
    assert lt.local_llm_timeout_multiplier() == 2.0
    # No URL counts as not local.
    assert lt.quick_llm_timeout(0, None) == 30


def test_first_candidate_url():
    assert lt.first_candidate_url([("", "m", {}), (LOCAL, "m", {})]) == LOCAL
    assert lt.first_candidate_url([]) is None
    assert lt.first_candidate_url(None) is None


def test_stream_read_timeout_never_shrinks(settings):
    assert lt.stream_read_timeout(90) == 300
    settings["agent_stream_timeout_seconds"] = 60
    assert lt.stream_read_timeout(90) == 90
    assert lt.stream_read_timeout(600) == 600


def test_request_timeout_setting_and_env_override(settings, monkeypatch):
    assert lt.request_timeout_seconds() == 45
    settings["request_timeout_seconds"] = 90
    assert lt.request_timeout_seconds() == 90
    monkeypatch.setenv(lt.REQUEST_TIMEOUT_ENV, "20")
    assert lt.request_timeout_seconds() == 20


def test_middleware_gives_long_llm_routes_their_llm_timeout(settings):
    with preserve_upload_handler():
        import app

        bind_app_upload_handler(app)
        assert app._request_timeout_for("/api/notes") == 45
        # 60 s compact floor < 180 background, x2 multiplier, +30 margin.
        assert app._request_timeout_for("/api/session/abc/compact") == 180 * 2 + 30
        assert app._request_timeout_for("/api/email/summarize") == 240 * 2 + 30
        assert app._request_timeout_for("/api/email/translate") == 240 * 2 + 30
        assert app._request_timeout_for("/api/email/extract-style") == 180 * 2 + 30
        # The AI reply may retry once.
        assert app._request_timeout_for("/api/email/ai-reply") == 2 * (180 * 2 + 30)
        assert app._request_timeout_for("/api/tasks/parse") == 180 * 2 + 30
        assert app._request_timeout_for("/api/calendar/quick-parse") == 30 * 2 + 30
        settings["background_llm_timeout_seconds"] = 600
        assert app._request_timeout_for("/api/sessions/auto-sort") == 600 * 2 + 30
        # A larger request timeout still wins.
        settings["request_timeout_seconds"] = 5000
        assert app._request_timeout_for("/api/session/abc/compact") == 5000


def test_waits_with_their_own_timeouts_outlast_the_request_timeout(settings):
    with preserve_upload_handler():
        import app

        bind_app_upload_handler(app)
        for path in (
            "/api/stt/transcribe", "/api/tts/synthesize", "/api/search", "/api/search/query",
            "/api/document/abc/extract-pdf-text", "/api/memory/import", "/api/skills/import-from-url",
        ):
            assert app._has_own_timeouts(path), path
        for path in ("/api/notes", "/api/document/abc", "/api/memory", "/api/skills"):
            assert not app._has_own_timeouts(path), path


def test_first_token_timeout_follows_setting(settings, monkeypatch):
    from src import llm_core

    private = "http://192.168.1.20:8000/v1"
    assert llm_core._first_token_timeout(private, 300) == 60
    settings["first_token_timeout_seconds"] = 150
    assert llm_core._first_token_timeout(private, 300) == 150
    assert llm_core._first_token_timeout(private, 600) == 300
    settings["first_token_timeout_seconds"] = 0
    assert llm_core._first_token_timeout(private, 300) == 0
    monkeypatch.setenv(lt.FIRST_TOKEN_TIMEOUT_ENV, "45")
    assert llm_core._first_token_timeout(private, 300) == 45
    assert llm_core._first_token_timeout(HOSTED, 300) == 45


def test_agent_command_timeouts_follow_setting(settings):
    from src.agent_tools import subprocess_tools as st

    assert st.bash_timeout_seconds() == 120
    assert st.python_timeout_seconds() == 3600
    assert st.host_shell_max_timeout_seconds() == 120
    settings["agent_command_timeout_seconds"] = 900
    assert st.bash_timeout_seconds() == 900
    assert st.python_timeout_seconds() == 3600
    assert st.host_shell_max_timeout_seconds() == 900
    settings["agent_command_timeout_seconds"] = 7200
    assert st.python_timeout_seconds() == 7200


def test_native_preview_follows_agent_limits():
    from src.clean_agent_preview import UNLIMITED_TOOL_CALL_LIMIT, native_execution_limits

    assert native_execution_limits(120, 50) == (120, 50)
    assert native_execution_limits(20, 0) == (20, UNLIMITED_TOOL_CALL_LIMIT)


def test_preview_tool_results_follow_tool_output_setting(settings):
    from src.clean_agent_preview import preview_tool_result_text

    settings["tool_output_max_chars"] = 3000
    output = preview_tool_result_text({"output": "x" * 5000}, "bash", {})
    assert output.startswith("x" * 3000)
    assert "truncated at 3000 characters" in output
    settings["tool_output_max_chars"] = 20000
    output = preview_tool_result_text({"output": "x" * 15000}, "bash", {})
    assert output == "x" * 15000


def test_preview_read_timeout_follows_stream_setting(settings):
    from src.clean_agent_preview import preview_http_timeout

    assert preview_http_timeout().read == 300
    settings["agent_stream_timeout_seconds"] = 1200
    assert preview_http_timeout().read == 1200
    assert preview_http_timeout(native_workspace_enabled=True).read == 1200


@pytest.mark.asyncio
async def test_email_reply_stream_follows_stream_setting(settings, monkeypatch):
    from src import email_reply_stream, llm_core

    seen = {}

    async def fake_stream(url, model, messages, **kwargs):
        seen["timeout"] = kwargs["timeout"]
        yield 'data: {"delta": "<<<REPLY>>>Hi<<<END>>>"}'

    async def emit(_event):
        return None

    monkeypatch.setattr(llm_core, "stream_llm", fake_stream)
    settings["agent_stream_timeout_seconds"] = 60
    await email_reply_stream.stream_reply([(HOSTED, "m", {})], [], emit)
    assert seen["timeout"] == 120
    settings["agent_stream_timeout_seconds"] = 500
    await email_reply_stream.stream_reply([(HOSTED, "m", {})], [], emit)
    assert seen["timeout"] == 500


def test_research_budgets_follow_run_timeout(settings):
    import inspect

    from src import research_handler as rh
    from src import task_scheduler
    from src.tools import research as research_tool

    assert rh.default_max_time(rh.MAX_RUN_TIMEOUT_SECONDS) > 3600
    assert rh.default_max_time(None) == rh.MAX_RUN_TIMEOUT_SECONDS
    assert not hasattr(research_tool, "_CHAT_RESEARCH_MAX_TIME_SECONDS")
    assert not hasattr(task_scheduler, "_SCHEDULED_RESEARCH_MAX_SECONDS")
    source = inspect.getsource(task_scheduler.TaskScheduler._execute_research_task)
    assert "max_time=default_max_time(run_timeout)" in source


def test_research_route_has_no_fixed_time_default():
    from routes.research import research_routes

    source = Path(research_routes.__file__).read_text(encoding="utf-8")
    assert "max_time: Optional[int] = Field(default=None" in source


def test_email_synthesis_ceiling_is_the_email_summary_setting(settings):
    from src import agent_loop

    assert agent_loop._email_synthesis_max_tokens() == DEFAULT_SETTINGS["email_summary_max_tokens"]
    settings["email_summary_max_tokens"] = 3000
    assert agent_loop._email_synthesis_max_tokens() == 3000
    assert not hasattr(agent_loop, "_EMAIL_SYNTHESIS_MAX_TOKENS")


def test_timeout_settings_are_validated_on_save():
    source = (ROOT / "routes" / "auth_routes.py").read_text(encoding="utf-8")
    for key in (
        "request_timeout_seconds", "first_token_timeout_seconds", "quick_llm_timeout_seconds",
        "background_llm_timeout_seconds", "agent_stream_timeout_seconds",
        "agent_command_timeout_seconds", "local_llm_timeout_multiplier",
    ):
        assert f'"{key}"' in source
    assert "PROVIDER_WAIT_SETTING: PROVIDER_WAIT_RANGE" in source


def test_timeouts_card_is_in_the_tools_panel():
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    tools = html[html.index('data-settings-panel="tools"'):html.index('data-settings-panel="system"')]
    assert 'data-settings-section="timeouts"' in tools
    for element_id in (
        "set-requestTimeout", "set-firstTokenTimeout", "set-streamTimeout", "set-quickLlmTimeout",
        "set-backgroundLlmTimeout", "set-localLlmMultiplier", "set-agentCommandTimeout",
        "set-providerWaitThreads",
    ):
        assert f'id="{element_id}"' in tools
    registry = (ROOT / "static" / "js" / "settings" / "registry.js").read_text(encoding="utf-8")
    assert "id: 'timeouts'" in registry
    agent_js = (ROOT / "static" / "js" / "settings" / "agent.js").read_text(encoding="utf-8")
    for key in (
        "request_timeout_seconds", "first_token_timeout_seconds", "agent_stream_timeout_seconds",
        "quick_llm_timeout_seconds", "background_llm_timeout_seconds",
        "local_llm_timeout_multiplier", "agent_command_timeout_seconds", "provider_wait_threads",
    ):
        assert f"'{key}'" in agent_js

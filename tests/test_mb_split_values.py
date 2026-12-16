"""Each split value settled in Magic Begone has one owner that every site reads."""


def test_email_reply_temperature_is_shared():
    import mcp_servers.email_server as server
    import routes.email.email_pollers as pollers
    import routes.email.email_routes as routes
    import src.email_reply_stream as stream

    values = {stream._REPLY_TEMPERATURE, routes._REPLY_TEMPERATURE,
              pollers._REPLY_TEMPERATURE, server._AI_REPLY_TEMPERATURE}
    assert values == {stream.EMAIL_REPLY_TEMPERATURE}


def test_email_summary_budget_is_shared():
    import routes.email.email_helpers as helpers
    import routes.email.email_pollers as pollers
    import routes.email.email_routes as routes

    assert routes._SUMMARY_MAX_TOKENS == pollers._SUMMARY_MAX_TOKENS == helpers.EMAIL_SUMMARY_MAX_TOKENS


def test_research_report_budget_follows_the_setting_default():
    import src.deep_research as deep
    import src.research_handler as handler
    from src.settings import DEFAULT_SETTINGS

    expected = DEFAULT_SETTINGS["research_max_tokens"]
    assert deep.DEFAULT_MAX_REPORT_TOKENS == handler._DEFAULT_MAX_REPORT_TOKENS == expected


def test_image_generation_fails_closed_without_a_stored_setting(monkeypatch):
    import asyncio
    from src import ai_interaction, settings

    monkeypatch.setattr(settings, "load_settings", lambda: {})
    result = asyncio.run(ai_interaction.do_generate_image("a red square"))
    assert "disabled" in str(result.get("error", "")).lower()


def test_memory_recall_count_is_shared():
    import src.chat_processor as chat
    import src.memory as memory
    import src.memory_provider as provider
    import src.memory_vector as vector
    from src.constants import MEMORY_RECALL_COUNT

    assert {chat._HYBRID_RETRIEVE_DEFAULT_K, chat.ChatProcessor.MEMORY_CONTEXT_LIMIT,
            memory._DEFAULT_MAX_RELEVANT, provider._DEFAULT_TOP_K,
            vector._DEFAULT_TOP_K} == {MEMORY_RECALL_COUNT}


def test_path_unquote_passes_are_shared():
    import src.agent_runtime.owned_resources as owned
    import src.tools.system as system
    from src.constants import MAX_PATH_UNQUOTE_PASSES

    assert owned._MAX_PATH_UNQUOTE_PASSES == system._MAX_PATH_UNQUOTE_PASSES == MAX_PATH_UNQUOTE_PASSES == 3


def test_background_job_output_cap_matches_foreground():
    import src.bg_jobs as jobs
    from src.constants import MAX_OUTPUT_CHARS

    assert jobs._MAX_OUTPUT_CHARS == MAX_OUTPUT_CHARS


def test_artifact_nudge_cap_has_one_name():
    from pathlib import Path

    source = Path("src/agent_loop.py").read_text(encoding="utf-8")
    assert "_MAX_UNCHANGED_RESULT_COMPLETION_NUDGES" not in source

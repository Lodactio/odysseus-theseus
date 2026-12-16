"""S7: web_search output is compacted only for router/small-context models."""

from src import agent_loop


def test_large_model_keeps_full_web_search_output():
    assert agent_loop._should_compact_web_search_for_model(False, 128000) is False
    # Unknown context window: keep the full output.
    assert agent_loop._should_compact_web_search_for_model(False, 0) is False


def test_router_models_are_compacted():
    assert agent_loop._should_compact_web_search_for_model(True, 128000) is True


def test_small_context_models_are_compacted():
    small = agent_loop._SMALL_CONTEXT_WINDOW_TOKENS
    assert agent_loop._should_compact_web_search_for_model(False, small) is True
    assert agent_loop._should_compact_web_search_for_model(False, 4096) is True
    assert agent_loop._should_compact_web_search_for_model(False, small + 1) is False

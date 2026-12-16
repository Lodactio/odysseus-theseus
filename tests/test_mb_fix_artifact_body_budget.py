"""S10: artifact-body recovery uses the run's output budget, floored at 2048."""

import inspect

from src import agent_loop


def test_run_budget_above_floor_is_used():
    assert agent_loop._artifact_body_synthesis_max_tokens(8192) == 8192


def test_floor_applies_to_small_or_missing_budget():
    floor = agent_loop._ARTIFACT_BODY_SYNTHESIS_MIN_TOKENS
    assert floor == 2048
    assert agent_loop._artifact_body_synthesis_max_tokens(1024) == floor
    assert agent_loop._artifact_body_synthesis_max_tokens(0) == floor
    assert agent_loop._artifact_body_synthesis_max_tokens(None) == floor


def test_recovery_call_site_uses_helper_and_context_fit():
    source = inspect.getsource(agent_loop.stream_agent_loop)
    assert "_artifact_body_synthesis_max_tokens(max_tokens)" in source
    assert "_ARTIFACT_BODY_SYNTHESIS_MAX_TOKENS" not in source

"""S6: fallback synthesis calls follow the agent stream timeout."""

import inspect

from src import agent_loop


def test_fallback_synthesis_timeout_follows_stream_timeout():
    assert agent_loop._fallback_synthesis_timeout_seconds(300) == 300
    assert agent_loop._fallback_synthesis_timeout_seconds(900) == 900


def test_fallback_synthesis_timeout_keeps_floor():
    floor = agent_loop._SYNTHESIS_MIN_TIMEOUT_SECONDS
    assert agent_loop._fallback_synthesis_timeout_seconds(30) == floor
    assert agent_loop._fallback_synthesis_timeout_seconds(0) == floor
    assert agent_loop._fallback_synthesis_timeout_seconds(None) == floor


def test_no_fixed_60s_synthesis_timeout_remains():
    assert not hasattr(agent_loop, "_SYNTHESIS_TIMEOUT_SECONDS")
    source = inspect.getsource(agent_loop.stream_agent_loop)
    assert "timeout=_SYNTHESIS_TIMEOUT_SECONDS" not in source
    # salvage + round-exhaustion + web-search summary + email synthesis
    assert source.count("timeout=_final_synthesis_timeout") == 3
    assert "timeout=_fallback_synthesis_timeout_seconds(agent_stream_timeout)" in source

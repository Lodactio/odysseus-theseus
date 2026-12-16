"""S5: the managed-stream first-token watchdog scales with the stream timeout."""

from src import llm_core

_PRIVATE = "http://100.118.44.115:18403/v1"


def _managed(monkeypatch):
    monkeypatch.setattr(llm_core, "_is_managed_stream_endpoint", lambda u: u == _PRIVATE)
    monkeypatch.delenv("ODYSSEUS_FIRST_TOKEN_TIMEOUT", raising=False)


def test_default_stream_timeout_keeps_60s(monkeypatch):
    _managed(monkeypatch)
    assert llm_core._first_token_timeout(_PRIVATE, 300) == 60


def test_raised_stream_timeout_scales_watchdog(monkeypatch):
    _managed(monkeypatch)
    assert llm_core._first_token_timeout(_PRIVATE, 600) == 120
    assert llm_core._first_token_timeout(_PRIVATE, 1800) == 360


def test_lower_stream_timeout_keeps_floor_capped_by_stream_timeout(monkeypatch):
    _managed(monkeypatch)
    assert llm_core._first_token_timeout(_PRIVATE, 120) == 60
    assert llm_core._first_token_timeout(_PRIVATE, 30) == 30


def test_env_override_still_wins(monkeypatch):
    _managed(monkeypatch)
    monkeypatch.setenv("ODYSSEUS_FIRST_TOKEN_TIMEOUT", "45")
    assert llm_core._first_token_timeout(_PRIVATE, 1800) == 45


def test_hosted_endpoint_has_no_watchdog(monkeypatch):
    _managed(monkeypatch)
    assert llm_core._first_token_timeout("https://api.openai.com/v1", 1800) == 0

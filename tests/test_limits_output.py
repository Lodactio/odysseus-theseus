"""Audit steps 1 and 2: model max output and the reasoning reserve."""
import pytest


@pytest.fixture
def fake_settings(monkeypatch):
    from src import settings

    values = {}
    monkeypatch.setattr(settings, "get_setting", lambda key, default=None: values.get(key, default))
    return values


@pytest.fixture
def catalog(monkeypatch):
    import src.model_output_limit as m

    m._catalog_cache.clear()
    entries = {}
    monkeypatch.setattr(m, "_fetch_catalog", lambda url, headers: dict(entries))
    yield entries
    m._catalog_cache.clear()


def test_entry_fields():
    from src.model_output_limit import max_output_from_entry as f

    assert f({"id": "a", "max_completion_tokens": 100}) == 100
    assert f({"id": "a", "top_provider": {"max_completion_tokens": 200}}) == 200
    assert f({"id": "a", "outputTokenLimit": 300}) == 300
    # Anthropic Models API shape.
    assert f({"id": "claude", "max_input_tokens": 1_000_000, "max_tokens": 128_000}) == 128_000
    # A bare max_tokens elsewhere can mean the context window: ignored.
    assert f({"id": "a", "max_tokens": 32_000}) is None


def test_anthropic_no_limit_uses_model_maximum(fake_settings, catalog):
    from src import llm_core

    catalog["claude-x"] = 64_000
    url = "https://api.anthropic.com/v1"
    assert llm_core._anthropic_max_tokens(url, "claude-x", 0, {}) == 64_000
    assert llm_core._anthropic_max_tokens(url, "claude-x", 100_000, {}) == 64_000
    assert llm_core._anthropic_max_tokens(url, "claude-x", 2_000, {}) == 2_000


def test_anthropic_unreported_uses_default_setting(fake_settings, catalog):
    from src import llm_core
    from src.settings import DEFAULT_SETTINGS

    url = "https://api.anthropic.com/v1"
    assert llm_core._anthropic_max_tokens(url, "claude-y", 0, {}) == DEFAULT_SETTINGS["default_max_output_tokens"]
    fake_settings["default_max_output_tokens"] = 50_000
    assert llm_core._anthropic_max_tokens(url, "claude-y", 0, {}) == 50_000


def test_local_endpoints_skip_the_catalog(catalog):
    from src.model_output_limit import reported_max_output_tokens

    catalog["m"] = 10
    assert reported_max_output_tokens("http://127.0.0.1:8080/v1", "m") is None


def test_reasoning_reserve(fake_settings):
    from src.reasoning_reserve import with_reasoning_reserve

    assert with_reasoning_reserve(64) == 64 + 8192
    assert with_reasoning_reserve(64, thinking_off_honoured=True) == 64
    assert with_reasoning_reserve(0) == 0
    fake_settings["reasoning_token_reserve"] = 0
    assert with_reasoning_reserve(64) == 64


def test_reserve_fits_the_context(fake_settings, monkeypatch, catalog):
    from src import llm_core

    monkeypatch.setattr(llm_core, "get_context_length", lambda url, model: 4096)
    msgs = [{"role": "user", "content": "hi"}]
    out = llm_core._output_budget_with_reserve("openai", "https://api.example.com/v1", "m", 64, msgs, None)
    assert 64 < out < 4096
    # Thinking switched off where the provider honours it: no reserve.
    out = llm_core._output_budget_with_reserve("openrouter", "https://openrouter.ai/api/v1", "m", 64, msgs, "off")
    assert out == 64


def test_trim_reserve(fake_settings):
    from src.reasoning_reserve import output_reserve_for_trim

    assert output_reserve_for_trim(4096, 128_000) == 4096 + 8192
    assert output_reserve_for_trim(0, 8192) == 2048
    assert output_reserve_for_trim(0, 1000) == 512

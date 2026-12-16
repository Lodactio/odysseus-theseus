"""S4/B2: local Qwen native models keep the caller's output budget."""

import pytest

from src import llm_core

_URL = "http://192.168.1.21:8070/v1/chat/completions"


@pytest.mark.parametrize("model", ["qwen36-27b-mlx", "qwen38-27b-mlx"])
def test_explicit_max_tokens_is_preserved(model):
    payload = {"model": model, "max_tokens": 8192}
    llm_core._apply_local_generation_stability(payload, _URL, model)
    assert payload["max_tokens"] == 8192


def test_explicit_max_completion_tokens_is_not_overridden():
    payload = {"model": "qwen36-27b-mlx", "max_completion_tokens": 6000}
    llm_core._apply_local_generation_stability(payload, _URL, "qwen36-27b-mlx")
    assert payload["max_completion_tokens"] == 6000
    assert "max_tokens" not in payload


def test_missing_budget_uses_default():
    payload = {"model": "qwen36-27b-mlx"}
    llm_core._apply_local_generation_stability(payload, _URL, "qwen36-27b-mlx")
    assert payload["max_tokens"] == llm_core._QWEN_NATIVE_MAX_TOKENS

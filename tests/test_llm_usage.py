"""Token counts of one piece of work (src/llm_usage.py)."""
import asyncio

import httpx
import pytest

from src.llm_usage import collect_usage, record


@pytest.mark.parametrize("usage,expected", [
    # OpenAI: the cached tokens are part of prompt_tokens.
    ({"prompt_tokens": 100, "completion_tokens": 5, "prompt_tokens_details": {"cached_tokens": 80}},
     (100, 5, 80, 0)),
    # Anthropic: they are counted beside input_tokens.
    ({"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 80, "cache_creation_input_tokens": 20},
     (110, 5, 80, 20)),
    ({"prompt_tokens": 100, "completion_tokens": 5, "prompt_cache_hit_tokens": 60}, (100, 5, 60, 0)),
    # A usage event of the model client, which already counts all input.
    ({"input_tokens": 110, "output_tokens": 5, "cache_read_tokens": 80, "cache_write_tokens": 20}, (110, 5, 80, 20)),
])
def test_providers_count_input_the_same_way(usage, expected):
    with collect_usage() as total:
        record({"usage": usage})
    assert (total.input_tokens, total.output_tokens, total.cache_read_tokens, total.cache_write_tokens) == expected


def test_a_call_without_counts_is_not_hidden():
    with collect_usage() as total:
        record({"choices": []})
        record({"usage": {"prompt_tokens": 3, "completion_tokens": 1}})
        record(None)
    assert (total.model_calls, total.calls_without_usage, total.input_tokens) == (3, 2, 3)
    record({"usage": {"prompt_tokens": 3}})  # nobody collects
    assert total.model_calls == 3


@pytest.mark.asyncio
async def test_model_calls_are_added_also_from_started_tasks(monkeypatch):
    from src import llm_core

    def answer(request):
        return httpx.Response(200, json={
            "choices": [{"message": {"content": "ok"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 2, "prompt_tokens_details": {"cached_tokens": 4}}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        monkeypatch.setattr(llm_core, "_get_http_client", lambda: client)

        async def ask(text):
            return await llm_core.llm_call_async(
                "http://usage-model.test/v1/chat/completions", "m", [{"role": "user", "content": text}])

        with collect_usage() as total:
            await asyncio.gather(ask("one"), ask("two"))
        await ask("three")
    assert (total.model_calls, total.input_tokens, total.output_tokens, total.cache_read_tokens) == (2, 20, 4, 8)

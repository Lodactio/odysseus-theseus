"""Cached input must be counted once, reported separately and priced at cache rates (#139)."""

import json
from pathlib import Path
import re
import shutil
import subprocess

import pytest

from routes.chat_routes import _annotate_chat_cost
from src import agent_loop, llm_core, model_pricing
from src.harness.usage import cache_counts_from_provider, usage_from_provider

ROOT = Path(__file__).resolve().parents[1]
ANTHROPIC = "https://api.anthropic.com/v1/messages"
OPENAI = "https://api.openai.com/v1/chat/completions"


class _Response:
    status_code = 200

    def __init__(self, events):
        self._events = events

    async def aiter_lines(self):
        for event in self._events:
            if event.get("type"):
                yield f"event: {event['type']}"
            yield "data: " + json.dumps(event)
        yield "data: [DONE]"

    async def aread(self):
        return b""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False


def _serve(monkeypatch, *replies):
    """Answer successive model requests with these event lists (last one repeats)."""
    queue = list(replies)

    class _Client:
        def stream(self, *_args, **_kwargs):
            return _Response(queue.pop(0) if len(queue) > 1 else queue[0])

    monkeypatch.setattr(llm_core, "_get_http_client", lambda: _Client())
    monkeypatch.setattr(llm_core, "_is_host_dead", lambda _url: False)


def _anthropic(start, delta, text="Hi"):
    return [
        {"type": "message_start", "message": {"model": "claude-sonnet-4-6", "usage": start}},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": delta},
        {"type": "message_stop"},
    ]


async def _usage(url, model):
    events = []
    async for chunk in llm_core.stream_llm(
        url, model, [{"role": "user", "content": "hi"}], headers={"Authorization": "Bearer k"},
    ):
        for line in chunk.splitlines():
            if line.startswith("data: {"):
                event = json.loads(line[6:])
                if event.get("type") == "usage":
                    events.append(event["data"])
    assert len(events) == 1
    return {k: v for k, v in events[0].items() if k.endswith("_tokens")}


CACHED = {"input_tokens": 50, "cache_read_input_tokens": 20_000, "cache_creation_input_tokens": 300}


@pytest.mark.asyncio
@pytest.mark.parametrize("start, delta, expected", [
    (CACHED, {"output_tokens": 7},
     {"input_tokens": 20_350, "output_tokens": 7, "cache_read_tokens": 20_000, "cache_write_tokens": 300}),
    # The final event's counts are cumulative: they replace the first ones.
    (CACHED, {"input_tokens": 60, "cache_read_input_tokens": 21_000, "output_tokens": 7},
     {"input_tokens": 21_360, "output_tokens": 7, "cache_read_tokens": 21_000, "cache_write_tokens": 300}),
    ({"input_tokens": 50, "cache_read_input_tokens": 0}, {"output_tokens": 7},
     {"input_tokens": 50, "output_tokens": 7, "cache_read_tokens": 0}),
    ({"input_tokens": 50}, {"output_tokens": 7}, {"input_tokens": 50, "output_tokens": 7}),
])
async def test_anthropic_input_is_the_full_prompt(monkeypatch, start, delta, expected):
    _serve(monkeypatch, _anthropic(start, delta))
    assert await _usage(ANTHROPIC, "claude-sonnet-4-6") == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("extra, cache", [
    ({}, {}),
    ({"prompt_tokens_details": None}, {}),
    ({"prompt_tokens_details": {"cached_tokens": 900}}, {"cache_read_tokens": 900}),
    ({"prompt_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 800}},
     {"cache_read_tokens": 0, "cache_write_tokens": 800}),
    # LiteLLM repeats Anthropic's fields beside an already complete prompt_tokens.
    ({"cache_read_input_tokens": 900, "cache_creation_input_tokens": 50},
     {"cache_read_tokens": 900, "cache_write_tokens": 50}),
])
async def test_openai_style_input_is_not_counted_twice(monkeypatch, extra, cache):
    _serve(monkeypatch, [
        {"choices": [{"delta": {"content": "Hi"}}]},
        {"choices": [], "usage": {"prompt_tokens": 1000, "completion_tokens": 5, **extra}},
    ])
    assert await _usage(OPENAI, "gpt-4o") == {"input_tokens": 1000, "output_tokens": 5, **cache}


def test_harness_usage_gives_input_one_meaning():
    responses_api = usage_from_provider({
        "input_tokens": 12_000, "output_tokens": 1,
        "input_tokens_details": {"cached_tokens": 4000, "cache_write_tokens": 7000},
    })
    assert (responses_api.input_tokens, responses_api.cache_read_tokens, responses_api.cache_write_tokens) == (12_000, 4000, 7000)
    anthropic = usage_from_provider({**CACHED, "output_tokens": 1})
    assert (anthropic.input_tokens, anthropic.cache_read_tokens, anthropic.cache_write_tokens) == (20_350, 20_000, 300)
    # Reading an already normalized payload must not add the cache again.
    assert usage_from_provider(anthropic.to_dict()).input_tokens == 20_350
    assert cache_counts_from_provider({"prompt_tokens": 5}) == (None, None)


COST_CASES = [
    # model, input, output, read, write, USD
    ("claude-sonnet-4-6", 20_350, 1000, 20_000, 300, (50 * 3 + 20_000 * 0.3 + 300 * 3.75 + 1000 * 15) / 1e6),
    ("gpt-4o", 1000, 0, 900, None, (100 * 2.5 + 900 * 1.25) / 1e6),
    ("gpt-4o", 1000, 0, None, None, 1000 * 2.5 / 1e6),
    # No known cache rate: the ordinary input price, not a guessed discount.
    ("mistral-large", 1000, 0, 900, None, 1000 * 2 / 1e6),
]


@pytest.mark.parametrize("model, inp, out, read, write, usd", COST_CASES)
def test_estimate_prices_each_part_of_the_input(model, inp, out, read, write, usd):
    assert model_pricing.estimate_cost_usd(
        model, inp, out, "https://api.example.com/v1", cache_read_tokens=read, cache_write_tokens=write,
    ) == pytest.approx(usd)


def test_plain_chat_estimate_uses_cache_counts():
    metrics = {"model": "claude-sonnet-4-6", "input_tokens": 20_350, "output_tokens": 1000,
               "cache_read_tokens": 20_000, "cache_write_tokens": 300}
    _annotate_chat_cost(metrics, type("Session", (), {"endpoint_url": ANTHROPIC})())
    assert metrics["cost_usd"] == pytest.approx(COST_CASES[0][5])


@pytest.mark.asyncio
@pytest.mark.parametrize("prompt", ["hi", "Explain how prompt caching works in detail, please."])
async def test_agent_metrics_carry_cached_input(monkeypatch, prompt):
    _serve(monkeypatch, _anthropic(CACHED, {"output_tokens": 1000}, text="Here is the full answer."))
    metrics = None
    async for chunk in agent_loop.stream_agent_loop(
        ANTHROPIC, "claude-sonnet-4-6", [{"role": "user", "content": prompt}],
        headers={"x-api-key": "k"}, context_length=200_000,
    ):
        for line in chunk.splitlines():
            if line.startswith("data: {"):
                event = json.loads(line[6:])
                if event.get("type") == "metrics":
                    metrics = event["data"]
    buckets = metrics["usage_buckets"]
    assert buckets
    assert metrics["input_tokens"] == 20_350 * len(buckets)
    assert metrics["cache_read_tokens"] == 20_000 * len(buckets)
    assert metrics["cache_write_tokens"] == 300 * len(buckets)
    assert all(b["cache_read_tokens"] == 20_000 for b in buckets)
    assert metrics["cost_usd"] == pytest.approx(COST_CASES[0][5] * len(buckets), abs=1e-6)


@pytest.mark.asyncio
@pytest.mark.parametrize("prompt", ["hi", "Explain how prompt caching works in detail, please."])
@pytest.mark.parametrize("missing", ["input_tokens", "output_tokens"])
async def test_agent_estimates_the_count_a_provider_left_out(monkeypatch, prompt, missing):
    start, delta = dict(CACHED), {"output_tokens": 1000}
    del (start if missing == "input_tokens" else delta)[missing]
    _serve(monkeypatch, _anthropic(start, delta, text="Here is the full answer."))
    metrics = None
    async for chunk in agent_loop.stream_agent_loop(
        ANTHROPIC, "claude-sonnet-4-6", [{"role": "user", "content": prompt}],
        headers={"x-api-key": "k"}, context_length=200_000,
    ):
        for line in chunk.splitlines():
            if line.startswith("data: {"):
                event = json.loads(line[6:])
                if event.get("type") == "metrics":
                    metrics = event["data"]
    assert metrics["usage_source"] == "estimated"
    for bucket in metrics["usage_buckets"]:
        assert bucket["usage_source"] == "estimated"
        assert bucket[missing] > 0
        # The provider did report the cache counts, and pricing needs them.
        assert bucket["cache_read_tokens"] == 20_000
    assert metrics[missing] == sum(b[missing] for b in metrics["usage_buckets"])
    assert metrics["cost_usd"] > 0


def test_rounds_that_report_no_cache_do_not_invent_zeros():
    def bucket(cache, source="real"):
        return agent_loop._usage_bucket(
            round_num=1, model="m", endpoint_id=None, endpoint_label=None, endpoint_cost_tracked=True,
            input_tokens=100, output_tokens=1, usage_source=source, cache_usage=cache,
        )
    assert "cache_read_tokens" not in agent_loop._usage_bucket_summary([bucket({}), bucket({"cache_read_tokens": 9}, "estimated")])
    mixed = agent_loop._usage_bucket_summary([bucket({"cache_read_tokens": 40}), bucket({}), bucket({"cache_read_tokens": 50})])
    assert mixed["cache_read_tokens"] == 90
    assert "cache_write_tokens" not in mixed


_CHAT_RENDERER = (ROOT / "static/js/chatRenderer.js").read_text(encoding="utf-8")  # source-read: runs the shipped pricing code under node


def _js(pattern):
    match = re.search(pattern, _CHAT_RENDERER, re.MULTILINE | re.DOTALL)
    assert match, pattern
    return match.group(0).replace("export ", "", 1)


@pytest.mark.skipif(shutil.which("node") is None, reason="node binary not on PATH")
def test_browser_estimate_matches_the_server():
    cases = [[m, i, o, {"cache_read_tokens": r, "cache_write_tokens": w}] for m, i, o, r, w, _ in COST_CASES]
    script = "\n".join([
        (ROOT / "static/js/model/matchKey.js").read_text(encoding="utf-8").replace("export ", ""),  # source-read: runs the shipped code under node
        _js(r"^const MODEL_INFO = \{.*?^\};"),
        _js(r"^const CACHE_PRICING = \{.*?^\};"),
        "const MODEL_PRICING = MODEL_INFO;",
        _js(r"^export function getModelCost\(.*?^\}"),
        _js(r"^function _billableCost\(.*?^\}"),
        _js(r"^function _metricsBillableCost\(.*?^\}"),
        f"const cases = {json.dumps(cases)};",
        "const bucket = ([model, input_tokens, output_tokens, cache]) => ({model, input_tokens, output_tokens, endpoint_cost_tracked: true, ...cache});",
        "console.log(JSON.stringify({rates: CACHE_PRICING,",
        "  costs: cases.map(c => getModelCost(...c)),",
        "  flat: cases.map(c => _metricsBillableCost(bucket(c), c[0], c[1], c[2], null)),",
        "  rounds: _metricsBillableCost({usage_buckets: cases.map(bucket)}, 'x', 0, 0, null)}));",
    ])
    proc = subprocess.run(["node", "--input-type=module"], input=script, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout)
    expected = [case[5] for case in COST_CASES]
    assert result["costs"] == pytest.approx(expected)
    assert result["flat"] == pytest.approx(expected)
    assert result["rounds"] == pytest.approx(sum(expected))
    assert {k: tuple(v) for k, v in result["rates"].items()} == model_pricing.CACHE_PRICING
    assert set(model_pricing.CACHE_PRICING) <= set(model_pricing.MODEL_PRICING)

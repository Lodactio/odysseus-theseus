"""Each model gets its own published price, the same in the browser and on the server."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from src import model_pricing

ROOT = Path(__file__).resolve().parent.parent
URL = "https://api.example.com/v1"
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node binary not on PATH")


def _node(expression):
    renderer = (ROOT / "static/js/chatRenderer.js").read_text(encoding="utf-8")  # source-read: runs the shipped pricing code under node
    parts = [(ROOT / "static/js/model/matchKey.js").read_text(encoding="utf-8").replace("export ", "")]  # source-read: runs the shipped code under node
    prices = (ROOT / "static/js/model/prices.js").read_text(encoding="utf-8")  # source-read: runs the shipped table under node
    parts.append(prices.replace("export default", "const MODEL_INFO ="))
    parts.append("const MODEL_PRICING = MODEL_INFO; const _currentEndpointUrl = () => null;")
    for name in ("getModelCost", "isLocalEndpoint", "isSubscriptionEndpoint", "isCostTrackedEndpoint", "isCostPartial"):
        pattern = rf"^export function {name}\(.*?^\}}"
        parts.append(re.search(pattern, renderer, re.MULTILINE | re.DOTALL).group(0).replace("export ", "", 1))
    parts.append(f"console.log(JSON.stringify({expression}));")
    proc = subprocess.run(["node", "--input-type=module"], input="\n".join(parts),
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


# Published USD per million input and output tokens, December 2026.
PRICED = [
    ("claude-opus-4-6", 5, 25), ("claude-opus-4-8", 5, 25), ("claude-haiku-4-5", 1, 5),
    ("claude-opus-5-6", 4, 20), ("claude-sonnet-5-6", 2, 10), ("claude-haiku-5-5", 0.1, 0.5),
    ("claude-fable-5-2", 8, 40), ("gpt-5.6-sol", 5, 30), ("gpt-5.4-nano", 0.2, 1.25), ("gpt-5.1", 1.25, 10),
    # The same model as the providers and gateways spell it.
    ("anthropic/claude-opus-4.6", 5, 25), ("claude-haiku-4-5-20251001", 1, 5), ("claude-opus-4-0", 15, 75),
    ("us.anthropic.claude-3-5-sonnet-20241022-v2:0", 3, 15), ("claude-opus-5-6[1m]", 4, 20),
    ("openai/gpt-5.1-2025-11-13", 1.25, 10), ("gpt-5.2-chat-latest", 1.75, 14),
    # Other vendors still match by substring.
    ("meta-llama/llama-3.3-70b-instruct", 0.2, 0.2),
]
# Models with no price must not borrow one from a shorter name.
UNPRICED = ["claude-opus-4-9", "claude-sonnet-6", "gpt-5.7", "gpt-5.4-ultra", "gpt-6", "o3-ultra",
            "ft:gpt-4o-mini-2024-07-18:org::id", "claude-opus-4.6-fast"]


def _price(model):
    key = model_pricing.match_price_key(model, model_pricing.MODEL_PRICING)
    return model_pricing.MODEL_PRICING[key] if key else None


@pytest.mark.parametrize("model, price_in, price_out", PRICED)
def test_model_has_its_published_price(model, price_in, price_out):
    assert _price(model) == (price_in, price_out)


@pytest.mark.parametrize("model", UNPRICED)
def test_unlisted_model_has_no_price(model):
    assert _price(model) is None


@needs_node
def test_browser_matching_matches_the_server():
    names = [case[0] for case in PRICED] + UNPRICED
    keys = _node(f"{json.dumps(names)}.map(n => matchPriceKey(n, Object.keys(MODEL_INFO)))")
    assert keys == [model_pricing.match_price_key(n, model_pricing.MODEL_PRICING) for n in names]


def _request(model, input_tokens, **extra):
    return {"model": model, "input_tokens": input_tokens, "output_tokens": 1000, **extra}


# Haiku 5.5 charges more only for a request whose own prompt passes 100,000.
AT_LIMIT = (100_000 * 0.1 + 1000 * 0.5) / 1e6
OVER_LIMIT = (100_001 * 0.5 + 1000 * 2.5) / 1e6
TURNS = [
    ([_request("claude-haiku-5-5", 100_000)], AT_LIMIT),
    ([_request("claude-haiku-5-5", 100_001)], OVER_LIMIT),
    # Two small requests stay on the low price although together they pass it.
    ([_request("claude-haiku-5-5", 100_000)] * 2, 2 * AT_LIMIT),
    # Each request keeps its own model; an unbilled or unpriced one adds nothing.
    ([_request("claude-haiku-5-5", 100_001), _request("claude-haiku-5-5", 100_000),
      _request("claude-haiku-5-5", 100_000, endpoint_cost_tracked=False),
      _request("some-unknown-model", 100_000)], OVER_LIMIT + AT_LIMIT),
    # Cached tokens count toward the limit and keep their share of the price.
    ([_request("gpt-5.6-sol", 300_000, cache_read_tokens=200_000)],
     (100_000 * 10 + 200_000 * 1.0 + 1000 * 45) / 1e6),
]


@pytest.mark.parametrize("requests, usd", TURNS)
def test_each_request_is_priced_on_its_own_size(requests, usd):
    total = sum(r["input_tokens"] for r in requests)
    assert model_pricing.estimate_cost_usd(
        requests[0]["model"], total, 1000 * len(requests), URL, usage_buckets=requests,
    ) == pytest.approx(usd)


@needs_node
def test_browser_prices_each_request_like_the_server():
    costs = _node(f"{json.dumps([t[0] for t in TURNS])}.map(b => getModelCost(b[0].model, 0, 0, {{usage_buckets: b}}))")
    assert costs == pytest.approx([t[1] for t in TURNS])


PARTIAL = [
    ([_request("claude-sonnet-5-6", 10), _request("some-unknown-model", 10)], True),
    ([_request("claude-sonnet-5-6", 10)], False),
    # Unbilled and unused requests leave nothing out.
    ([_request("some-unknown-model", 10, endpoint_cost_tracked=False)], False),
    ([_request("some-unknown-model", 0) | {"output_tokens": 0}], False),
]


@pytest.mark.parametrize("requests, partial", PARTIAL)
def test_total_that_leaves_out_a_request_is_marked_partial(requests, partial):
    assert model_pricing.is_partial_estimate(requests[0]["model"], requests, URL) is partial


@needs_node
def test_browser_marks_the_same_totals_partial():
    marks = _node(f"{json.dumps([p[0] for p in PARTIAL])}.map(b => isCostPartial({{usage_buckets: b}}, b[0].model, '{URL}'))")
    assert marks == [p[1] for p in PARTIAL]

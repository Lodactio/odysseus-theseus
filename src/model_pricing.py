"""Server-side USD cost estimation for LLM turns.

Uses the webui's price table (static/js/model/prices.js) and mirrors its matching
(static/js/model/matchKey.js) so the TUI and API surfaces can show $ spend
without a browser. Reported costs from the provider (OpenRouter `usage.cost`)
are always preferred; this module is the fallback estimator.

Unknown models return None — we never guess a price. Local / self-hosted /
subscription endpoints are free by definition (see is_local_endpoint /
is_subscription_endpoint).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import urlsplit

# The browser imports the same table. See its header for the fields.
_PRICE_TABLE = Path(__file__).resolve().parents[1] / "static" / "js" / "model" / "prices.js"


def _load_prices() -> dict[str, dict]:
    source = _PRICE_TABLE.read_text(encoding="utf-8")
    return json.loads(source.split("\nexport default ", 1)[1].rsplit(";", 1)[0])


_PRICES = _load_prices()
# Per-1M-token USD (input, output).
MODEL_PRICING: dict[str, tuple[float, float]] = {
    key: (row["input"], row["output"]) for key, row in _PRICES.items()
}
# (over, input, output) for requests with more than `over` input tokens.
LONG_CONTEXT_PRICING: dict[str, tuple[int, float, float]] = {
    key: (row["long"]["over"], row["long"]["input"], row["long"]["output"])
    for key, row in _PRICES.items() if "long" in row
}
# Cached input (read, write) as multiples of the input price.
CACHE_PRICING: dict[str, tuple[float, float]] = {
    key: tuple(row["cache"]) for key, row in _PRICES.items() if "cache" in row
}

_CGNAT_RE = re.compile(r"^100\.(\d+)\.")
_PRIVATE_172_RE = re.compile(r"^172\.(1[6-9]|2\d|3[01])\.")


def match_model_key(name: str, keys) -> str | None:
    """Most specific (longest) key that is a substring of `name` (case-blind)."""
    n = (name or "").lower()
    best: str | None = None
    for key in keys:
        if key in n and (best is None or len(key) > len(best)):
            best = key
    return best


# Claude and OpenAI price each version and size on its own, so these keys only
# match their own model. Other vendors' keys still match by substring.
_EXACT_PREFIXES = ("claude-", "gpt-", "o1", "o3", "o4")
_ROUTE_PREFIX_RE = re.compile(r"^(?:[a-z-]+\.)?(?:anthropic|openai)\.")
# What providers and gateways add to an id without changing its price.
_SAME_PRICE_SUFFIX_RE = re.compile(
    r"(?:\[1m\]|:thinking|[-@]latest|[-@]\d{8}|-\d{4}-\d{2}-\d{2}|-v\d+(?::\d+)?)$"
)


def match_price_key(name: str, keys) -> str | None:
    """The price-table key for a model id, or None when it has no price.

    A newer or different Claude or OpenAI model (``claude-opus-4-9``,
    ``gpt-5.7``, ``gpt-5-mini``) never takes the price of a key inside its name.
    """
    model = (name or "").strip().lower()
    bare = _ROUTE_PREFIX_RE.sub("", model.rsplit("/", 1)[-1])
    while (trimmed := _SAME_PRICE_SUFFIX_RE.sub("", bare)) != bare:
        bare = trimmed
    if bare.startswith("claude-"):
        # OpenRouter writes claude-opus-4.6; Anthropic's claude-opus-4-0 is Opus 4.
        bare = re.sub(r"(?<=-4)-0$", "", bare.replace(".", "-"))
    if bare in keys:
        return bare
    key = match_model_key(model, keys)
    if key and key.startswith(_EXACT_PREFIXES):
        return None
    return key


def is_local_endpoint(url: str | None) -> bool:
    """Local / self-hosted model server → free. Missing/unparseable → local."""
    if not url:
        return True
    try:
        host = (urlsplit(str(url)).hostname or "").lower()
    except ValueError:
        return True
    if not host:
        return True
    if (
        host == "localhost"
        or host == "0.0.0.0"
        or host == "host.docker.internal"
        or host.endswith(".local")
    ):
        return True
    # Single-label hostname = internal Docker service / LAN shortname, never a
    # public API (which needs an FQDN).
    if "." not in host:
        return True
    if host.startswith("127.") or host.startswith("10.") or host.startswith("192.168."):
        return True
    if _PRIVATE_172_RE.match(host):
        return True
    m = _CGNAT_RE.match(host)  # Tailscale CGNAT 100.64-127.x
    if m and 64 <= int(m.group(1)) <= 127:
        return True
    return False


def is_subscription_endpoint(url: str | None) -> bool:
    """ChatGPT Codex subscription endpoints are paid via subscription, not per-token."""
    if not url:
        return False
    try:
        parts = urlsplit(str(url))
        path = parts.path.rstrip("/")
    except ValueError:
        return False
    return parts.hostname == "chatgpt.com" and (
        path == "/backend-api/codex" or path.startswith("/backend-api/codex/")
    )


def is_cost_tracked_endpoint(url: str | None) -> bool:
    return not is_local_endpoint(url) and not is_subscription_endpoint(url)


def estimate_cost_usd(
    model: str | None,
    input_tokens: int | float | None,
    output_tokens: int | float | None,
    endpoint_url: str | None = None,
    *,
    cache_read_tokens: int | float | None = None,
    cache_write_tokens: int | float | None = None,
    usage_buckets: list | None = None,
) -> float | None:
    """Estimated USD cost for a turn, or None when it can't be priced.

    ``input_tokens`` is the full input; the cache counts are the parts of it
    that were read from or written to the provider's prompt cache.

    ``usage_buckets`` are an agent turn's requests. When given, each is priced
    on its own model, endpoint and size instead of the turn's totals.

    None cases: unknown model (never guess), local/subscription/unknown
    endpoint, or no token counts.
    """
    if usage_buckets:
        costs = []
        for bucket in usage_buckets:
            tracked = bucket.get("endpoint_cost_tracked")
            if tracked is False:
                continue
            costs.append(estimate_cost_usd(
                bucket.get("model") or model,
                bucket.get("input_tokens"),
                bucket.get("output_tokens"),
                # A bucket marked billable answered on a public endpoint.
                "https://billable.invalid" if tracked else endpoint_url,
                cache_read_tokens=bucket.get("cache_read_tokens"),
                cache_write_tokens=bucket.get("cache_write_tokens"),
            ))
        priced = [cost for cost in costs if cost is not None]
        return sum(priced) if priced else None
    if not model:
        return None
    if not is_cost_tracked_endpoint(endpoint_url):
        return None
    try:
        in_tok = int(input_tokens or 0)
        out_tok = int(output_tokens or 0)
        read_tok = int(cache_read_tokens or 0)
        write_tok = int(cache_write_tokens or 0)
    except (TypeError, ValueError):
        return None
    key = match_price_key(model, MODEL_PRICING.keys())
    if not key:
        return None
    price_in, price_out = MODEL_PRICING[key]
    over, long_in, long_out = LONG_CONTEXT_PRICING.get(key, (None, 0.0, 0.0))
    if over is not None and in_tok > over:
        price_in, price_out = long_in, long_out
    read_rate, write_rate = CACHE_PRICING.get(key, (1.0, 1.0))
    plain_tok = max(in_tok - read_tok - write_tok, 0)
    billed_in = plain_tok + read_tok * read_rate + write_tok * write_rate
    return (billed_in * price_in + out_tok * price_out) / 1_000_000


def is_partial_estimate(model: str | None, usage_buckets: list | None, endpoint_url: str | None = None) -> bool:
    """True when ``estimate_cost_usd`` leaves out a billable request with no price."""
    for bucket in usage_buckets or []:
        tracked = bucket.get("endpoint_cost_tracked")
        if tracked is False or not (tracked or is_cost_tracked_endpoint(endpoint_url)):
            continue
        used = (bucket.get("input_tokens") or 0) > 0 or (bucket.get("output_tokens") or 0) > 0
        if used and not match_price_key(bucket.get("model") or model, MODEL_PRICING):
            return True
    return False

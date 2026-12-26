"""Server-side USD cost estimation for LLM turns.

Mirrors the webui's client-side pricing (static/js/chatRenderer.js MODEL_INFO +
static/js/model/matchKey.js) so the TUI and API surfaces can show $ spend
without a browser. Reported costs from the provider (OpenRouter `usage.cost`)
are always preferred; this module is the fallback estimator.

Unknown models return None — we never guess a price. Local / self-hosted /
subscription endpoints are free by definition (see is_local_endpoint /
is_subscription_endpoint).
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

# Per-1M-token USD prices, ported from static/js/chatRenderer.js MODEL_INFO.
# Keep in sync with the JS table (ctx window kept for parity/debugging).
MODEL_PRICING: dict[str, tuple[float, float]] = {
    # --- Anthropic ---
    "claude-fable-5-2": (8.00, 40.00),
    "claude-fable-5-1": (10.00, 50.00),
    "claude-fable-5": (10.00, 50.00),
    "claude-mythos-5-2": (8.00, 40.00),
    "claude-mythos-5-1": (10.00, 50.00),
    "claude-mythos-5": (10.00, 50.00),
    "claude-opus-5-6": (4.00, 20.00),
    "claude-opus-5-5": (4.00, 20.00),
    "claude-opus-5": (5.00, 25.00),
    "claude-opus-4-8": (5.00, 25.00),
    "claude-opus-4-7": (5.00, 25.00),
    "claude-opus-4-6": (5.00, 25.00),
    "claude-opus-4-5": (5.00, 25.00),
    "claude-opus-4-1": (15.00, 75.00),
    "claude-opus-4": (15.00, 75.00),
    "claude-sonnet-5-6": (2.00, 10.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-sonnet-5": (2.00, 10.00),
    "claude-sonnet-4-6": (3.00, 15.00),
    "claude-sonnet-4-5": (3.00, 15.00),
    "claude-sonnet-4": (3.00, 15.00),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-haiku-4-5": (1.00, 5.00),
    "claude-haiku-3-5": (0.80, 4.00),
    "claude-3-5-sonnet": (3.00, 15.00),
    "claude-3-5-haiku": (0.80, 4.00),
    "claude-3-opus": (15.00, 75.00),
    "claude-3-sonnet": (3.00, 15.00),
    "claude-3-haiku": (0.25, 1.25),
    # --- OpenAI ---
    "gpt-6.3-astra": (8.00, 40.00),
    "gpt-6.2-astra": (8.00, 40.00),
    "gpt-6-astra": (10.00, 50.00),
    "gpt-6.2-sol": (2.00, 10.00),
    "gpt-6.1-sol": (2.00, 10.00),
    "gpt-6-sol": (2.00, 10.00),
    "gpt-6.1-terra": (1.00, 5.00),
    "gpt-6-luna": (0.10, 0.50),
    "gpt-5.6": (5.00, 30.00),
    "gpt-5.6-sol": (5.00, 30.00),
    "gpt-5.6-terra": (2.00, 12.00),
    "gpt-5.6-luna": (0.20, 1.20),
    "gpt-5.5": (5.00, 30.00),
    "gpt-5.5-pro": (30.00, 180.00),
    "gpt-5.4": (2.50, 15.00),
    "gpt-5.4-pro": (30.00, 180.00),
    "gpt-5.4-mini": (0.75, 4.50),
    "gpt-5.4-nano": (0.20, 1.25),
    "gpt-5.3-codex": (1.75, 14.00),
    "gpt-5.3-chat": (1.75, 14.00),
    "gpt-5.2": (1.75, 14.00),
    "gpt-5.2-pro": (21.00, 168.00),
    "gpt-5.2-codex": (1.75, 14.00),
    "gpt-5.2-chat": (1.75, 14.00),
    "gpt-5.1": (1.25, 10.00),
    "gpt-5.1-codex": (1.25, 10.00),
    "gpt-5.1-codex-max": (1.25, 10.00),
    "gpt-5.1-codex-mini": (0.25, 2.00),
    "gpt-5.1-chat": (1.25, 10.00),
    "gpt-5": (1.25, 10.00),
    "gpt-5-mini": (0.25, 2.00),
    "gpt-5-nano": (0.05, 0.40),
    "gpt-5-pro": (15.00, 120.00),
    "gpt-5-codex": (1.25, 10.00),
    "gpt-5-chat": (1.25, 10.00),
    "gpt-4.1": (2.00, 8.00),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4.1-nano": (0.10, 0.40),
    "gpt-4o": (2.50, 10.00),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4-turbo": (10.00, 30.00),
    "o1": (15.00, 60.00),
    "o1-mini": (1.10, 4.40),
    "o1-pro": (150.00, 600.00),
    "o3": (2.00, 8.00),
    "o3-mini": (1.10, 4.40),
    "o3-pro": (20.00, 80.00),
    "o4-mini": (1.10, 4.40),
    # --- DeepSeek ---
    "deepseek-chat": (0.27, 1.10),
    "deepseek-coder": (0.27, 1.10),
    "deepseek-reasoner": (0.55, 2.19),
    "deepseek-r1": (0.55, 2.19),
    "deepseek-v3": (0.27, 1.10),
    "deepseek-v2": (0.14, 0.28),
    # --- Google ---
    "gemini-2.5-pro": (1.25, 10.00),
    "gemini-2.5-flash": (0.15, 0.60),
    "gemini-2.0-flash": (0.10, 0.40),
    "gemini-1.5-pro": (1.25, 5.00),
    "gemini-1.5-flash": (0.075, 0.30),
    "gemma-3": (0.10, 0.10),
    # --- Mistral ---
    "mistral-large": (2.00, 6.00),
    "mistral-medium": (2.00, 6.00),
    "mistral-small": (0.20, 0.60),
    "mistral-nemo": (0.15, 0.15),
    "mixtral": (0.24, 0.24),
    "codestral": (0.30, 0.90),
    "pixtral": (2.00, 6.00),
    # --- xAI ---
    "grok-4": (3.00, 15.00),
    "grok-3": (3.00, 15.00),
    "grok-2": (2.00, 10.00),
    # --- Meta ---
    "llama-4": (0.20, 0.20),
    "llama-3.3": (0.20, 0.20),
    "llama-3.2": (0.20, 0.20),
    "llama-3.1": (0.20, 0.20),
    "llama-3": (0.20, 0.20),
    # --- Qwen ---
    "qwen3": (0.30, 1.20),
    "qwen2.5": (0.30, 1.20),
    "qwq": (0.30, 1.20),
    # --- Cohere ---
    "command-a": (2.50, 10.00),
    "command-r-plus": (2.50, 10.00),
    "command-r": (0.15, 0.60),
    # --- Perplexity ---
    "sonar-pro": (3.00, 15.00),
    "sonar": (1.00, 1.00),
    # --- MiniMax ---
    "minimax": (0.70, 0.70),
    # --- Kimi / Moonshot ---
    "moonshot": (1.00, 1.00),
    "kimi": (1.00, 1.00),
    # --- Microsoft ---
    "phi-4": (0.07, 0.14),
    "phi-3": (0.07, 0.14),
    # --- Nvidia ---
    "nemotron": (0.30, 1.20),
    # --- Nous ---
    "hermes": (0.20, 0.20),
}

# Requests with more than `over` input tokens, cached ones included, are billed
# whole at these prices: (over, input, output). The cache multiples still apply.
LONG_CONTEXT_PRICING: dict[str, tuple[int, float, float]] = {
    "claude-haiku-5-5": (100_000, 0.50, 2.50),
    "gpt-6.3-astra": (272_000, 16.00, 60.00),
    "gpt-6.2-astra": (272_000, 16.00, 60.00),
    "gpt-6-astra": (272_000, 20.00, 75.00),
    "gpt-6.2-sol": (272_000, 4.00, 15.00),
    "gpt-6.1-sol": (272_000, 4.00, 15.00),
    "gpt-6-sol": (272_000, 4.00, 15.00),
    "gpt-6.1-terra": (272_000, 2.00, 7.50),
    "gpt-6-luna": (272_000, 0.20, 0.75),
    "gpt-5.6": (272_000, 10.00, 45.00),
    "gpt-5.6-sol": (272_000, 10.00, 45.00),
    "gpt-5.6-terra": (272_000, 4.00, 18.00),
    "gpt-5.6-luna": (272_000, 0.40, 1.80),
    "gpt-5.5": (272_000, 10.00, 45.00),
    "gpt-5.5-pro": (272_000, 60.00, 270.00),
    "gpt-5.4": (272_000, 5.00, 22.50),
    "gpt-5.4-pro": (272_000, 60.00, 270.00),
}

# What cached input costs, as (read, write) multiples of the model's input price.
# Same keys as MODEL_PRICING. A model without an entry pays the ordinary input
# price for cached tokens: we never guess a discount. Keep in sync with CACHE_PRICING in chatRenderer.js.
# Anthropic writes use the 5-minute rate, the only lifetime llm_core requests.
# https://platform.claude.com/docs/en/about-claude/pricing
# https://developers.openai.com/api/docs/pricing
CACHE_PRICING: dict[str, tuple[float, float]] = {
    "claude-fable-5-2": (0.025, 1.25),
    "claude-fable-5-1": (0.025, 1.25),
    "claude-fable-5": (0.10, 1.25),
    "claude-mythos-5-2": (0.025, 1.25),
    "claude-mythos-5-1": (0.025, 1.25),
    "claude-mythos-5": (0.10, 1.25),
    "claude-opus-5-6": (0.05, 1.25),
    "claude-opus-5-5": (0.05, 1.25),
    "claude-opus-5": (0.10, 1.25),
    "claude-opus-4-8": (0.10, 1.25),
    "claude-opus-4-7": (0.10, 1.25),
    "claude-opus-4-6": (0.10, 1.25),
    "claude-opus-4-5": (0.10, 1.25),
    "claude-opus-4-1": (0.10, 1.25),
    "claude-opus-4": (0.10, 1.25),
    "claude-sonnet-5-6": (0.05, 1.25),
    "claude-sonnet-5-5": (0.05, 1.25),
    "claude-sonnet-5": (0.10, 1.25),
    "claude-sonnet-4-6": (0.10, 1.25),
    "claude-sonnet-4-5": (0.10, 1.25),
    "claude-sonnet-4": (0.10, 1.25),
    "claude-haiku-5-5": (0.10, 1.25),
    "claude-haiku-4-5": (0.10, 1.25),
    "claude-haiku-3-5": (0.10, 1.25),
    "claude-3-5-sonnet": (0.10, 1.25),
    "claude-3-5-haiku": (0.10, 1.25),
    "claude-3-opus": (0.10, 1.25),
    "claude-3-sonnet": (0.10, 1.25),
    "claude-3-haiku": (0.10, 1.25),
    "gpt-6.3-astra": (0.05, 1.25),
    "gpt-6.2-astra": (0.05, 1.25),
    "gpt-6-astra": (0.10, 1.25),
    "gpt-6.2-sol": (0.05, 1.25),
    "gpt-6.1-sol": (0.05, 1.25),
    "gpt-6-sol": (0.10, 1.25),
    "gpt-6.1-terra": (0.05, 1.25),
    "gpt-6-luna": (0.10, 1.25),
    "gpt-5.6": (0.10, 1.25),
    "gpt-5.6-sol": (0.10, 1.25),
    "gpt-5.6-terra": (0.10, 1.25),
    "gpt-5.6-luna": (0.10, 1.25),
    "gpt-5.5": (0.10, 1.00),
    "gpt-5.4": (0.10, 1.00),
    "gpt-5.4-mini": (0.10, 1.00),
    "gpt-5.4-nano": (0.10, 1.00),
    "gpt-5.3-codex": (0.10, 1.00),
    "gpt-5.3-chat": (0.10, 1.00),
    "gpt-5.2": (0.10, 1.00),
    "gpt-5.2-codex": (0.10, 1.00),
    "gpt-5.2-chat": (0.10, 1.00),
    "gpt-5.1": (0.10, 1.00),
    "gpt-5.1-codex": (0.10, 1.00),
    "gpt-5.1-codex-max": (0.10, 1.00),
    "gpt-5.1-codex-mini": (0.10, 1.00),
    "gpt-5.1-chat": (0.10, 1.00),
    "gpt-5": (0.10, 1.00),
    "gpt-5-mini": (0.10, 1.00),
    "gpt-5-nano": (0.10, 1.00),
    "gpt-5-codex": (0.10, 1.00),
    "gpt-5-chat": (0.10, 1.00),
    "gpt-4.1": (0.25, 1.00),
    "gpt-4.1-mini": (0.25, 1.00),
    "gpt-4.1-nano": (0.25, 1.00),
    "gpt-4o": (0.50, 1.00),
    "gpt-4o-mini": (0.50, 1.00),
    "o1": (0.50, 1.00),
    "o1-mini": (0.50, 1.00),
    "o3": (0.25, 1.00),
    "o3-mini": (0.50, 1.00),
    "o4-mini": (0.25, 1.00),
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

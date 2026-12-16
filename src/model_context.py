"""
model_context.py

Query and cache model context window sizes from OpenAI-compatible APIs.
Provides token estimation for context usage tracking.
"""

import ipaddress
import logging
import sys
from typing import Dict, List, Optional, Tuple

from urllib.parse import urlparse

import httpx

from src.constants import OLLAMA_DEFAULT_PORT

logger = logging.getLogger(__name__)

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "0.0.0.0", "::1", "host.docker.internal"}
_PRIVATE_NETWORKS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)

# Tailscale uses the CGNAT range 100.64.0.0/10, NOT all of 100.0.0.0/8.
# A bare "100." prefix would classify public addresses (e.g. AWS ranges
# under 100.x outside the CGNAT block) as local; routes/model_routes.py
# already narrows this the same way for endpoint classification.
_TAILSCALE_CGNAT = ipaddress.ip_network("100.64.0.0/10")


def _in_tailscale_range(host: str) -> bool:
    try:
        return ipaddress.ip_address(host) in _TAILSCALE_CGNAT
    except ValueError:
        return False


def _is_private_ip_literal(host: str) -> bool:
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return any(ip in network for network in _PRIVATE_NETWORKS)


def _normalize_base_for_compare(url: str) -> str:
    url = (url or "").strip().rstrip("/")
    for suffix in ("/chat/completions", "/models", "/completions", "/v1/messages"):
        if url.endswith(suffix):
            url = url[: -len(suffix)].rstrip("/")
    return url


def _configured_endpoint_kind(url: str) -> Optional[str]:
    """Return configured endpoint kind for a chat/base URL when available."""
    target = _normalize_base_for_compare(url)
    if not target:
        return None
    if "core.database" not in sys.modules:
        return None
    try:
        from core.database import SessionLocal, ModelEndpoint
        db = SessionLocal()
        try:
            rows = db.query(ModelEndpoint).filter(ModelEndpoint.is_enabled == True).all()
            for ep in rows:
                base = _normalize_base_for_compare(getattr(ep, "base_url", "") or "")
                if not base:
                    continue
                if target != base and not target.startswith(base + "/"):
                    continue
                kind = (getattr(ep, "endpoint_kind", None) or "auto").strip().lower()
                if kind in ("local", "api", "proxy"):
                    return kind
                if getattr(ep, "api_key", None):
                    parsed = urlparse(base)
                    host = (parsed.hostname or "").lower()
                    path = (parsed.path or "").rstrip("/")
                    if parsed.port != OLLAMA_DEFAULT_PORT and "ollama" not in host and (path.endswith("/v1") or "/openai" in path):
                        return "proxy"
                return "auto"
        finally:
            db.close()
    except Exception:
        return None


def is_local_endpoint(url: str) -> bool:
    """Check if URL points to a local/private/tailscale address."""
    kind = _configured_endpoint_kind(url)
    if kind in ("api", "proxy"):
        return False
    if kind == "local":
        return True
    try:
        host = urlparse(url).hostname or ""
        return host in _LOCAL_HOSTS or _is_private_ip_literal(host) or _in_tailscale_range(host)
    except Exception:
        return False

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
# Setting that holds the window assumed when nothing reports one. Its default
# lives only in ``src.settings.DEFAULT_SETTINGS``.
UNKNOWN_CONTEXT_SETTING_KEY = "unknown_context_window"
# A saved value below this would starve every prompt; raise it to this floor.
MIN_UNKNOWN_CONTEXT_WINDOW = 1024
REQUEST_TIMEOUT = 5

# Where a context window came from (``get_context_info``).
SOURCE_OVERRIDE = "override"   # per-model admin value (Ollama num_ctx)
SOURCE_SERVER = "server"       # the serving endpoint reported it
SOURCE_CATALOG = "catalog"     # an api/proxy /models catalog listed it
SOURCE_TABLE = "table"         # KNOWN_CONTEXT_WINDOWS name match
SOURCE_UNKNOWN = "unknown"     # nothing reported: the unknown_context_window setting


class UnknownContextWindow(int):
    """The assumed window used when no source reports one.

    An ``int`` so every caller can budget with it, and its own type so code
    that must not trust it (the Ollama ``num_ctx`` builder) can tell it apart
    from a real window of the same size.
    """


def unknown_context_window() -> UnknownContextWindow:
    """The ``unknown_context_window`` setting, read at call time.

    Imported lazily so this module stays importable without settings.
    """
    from src.settings import DEFAULT_SETTINGS

    default = DEFAULT_SETTINGS[UNKNOWN_CONTEXT_SETTING_KEY]
    try:
        from src.settings import get_setting

        value = int(get_setting(UNKNOWN_CONTEXT_SETTING_KEY, default) or default)
    except Exception:
        value = default
    return UnknownContextWindow(max(MIN_UNKNOWN_CONTEXT_WINDOW, value))


# Known context windows for major API models (used as fallback when /models
# endpoint doesn't report context_length).
# Substring matching — use the shortest unique prefix so variants get caught.
KNOWN_CONTEXT_WINDOWS = {
    # --- Anthropic ---
    'claude-sonnet-4-5': 200000,
    'claude-sonnet-4-6': 200000,
    'claude-sonnet-4': 200000,
    'claude-opus-4': 200000,
    'claude-haiku-4': 200000,
    'claude-haiku-3-5': 200000,
    'claude-3-5-sonnet': 200000,
    'claude-3-5-haiku': 200000,
    'claude-3-opus': 200000,
    'claude-3-sonnet': 200000,
    'claude-3-haiku': 200000,

    # --- OpenAI ---
    'gpt-5': 400000,
    'gpt-4.1': 1047576,
    'gpt-4.1-mini': 1047576,
    'gpt-4.1-nano': 1047576,
    'gpt-4o': 128000,
    'gpt-4o-mini': 128000,
    'gpt-4-turbo': 128000,
    'gpt-4': 8192,
    'gpt-3.5-turbo': 16385,
    'o1': 200000,
    'o1-mini': 128000,
    'o1-pro': 200000,
    'o3': 200000,
    'o3-mini': 200000,
    'o4-mini': 200000,

    # --- DeepSeek ---
    'deepseek-chat': 64000,
    'deepseek-coder': 64000,
    'deepseek-reasoner': 64000,
    'deepseek-r1': 64000,
    'deepseek-v3': 64000,
    'deepseek-v2': 64000,
    'deepseek-v4': 64000,
    # Provider aliases used by configured Odysseus endpoints may omit the
    # generation name. Keep them out of the unknown/small-model fallback,
    # which otherwise trims multi-turn tool history to ~1K tokens.
    'deepseek-flash': 64000,

    # --- Google ---
    'gemini-2.5-pro': 1048576,
    'gemini-2.5-flash': 1048576,
    'gemini-2.0-flash': 1048576,
    'gemini-1.5-pro': 1048576,
    'gemini-1.5-flash': 1048576,
    'gemma-4': 262144,
    'gemma-3': 128000,
    'gemma-2': 8192,

    # --- Mistral ---
    'mistral-large': 128000,
    'mistral-medium': 32000,
    'mistral-small': 32000,
    'mistral-nemo': 128000,
    'mistral-7b': 32000,
    'mixtral': 32000,
    'codestral': 32000,
    'pixtral': 128000,

    # --- xAI ---
    'grok-4': 131072,
    'grok-3': 131072,
    'grok-2': 131072,

    # --- Meta / Llama ---
    'llama-4': 1048576,
    'llama-3.3': 131072,
    'llama-3.2': 131072,
    'llama-3.1': 131072,
    'llama-3': 131072,

    # --- Qwen ---
    'qwen3': 131072,
    'qwen2.5': 131072,
    'qwen2': 32768,
    'qwq': 32768,

    # --- Cohere ---
    'command-r-plus': 128000,
    'command-r': 128000,
    'command-a': 256000,

    # --- Perplexity ---
    'sonar-pro': 200000,
    'sonar': 128000,

    # --- MiniMax ---
    'minimax': 1000000,

    # --- Moonshot / Kimi ---
    'moonshot': 128000,
    'kimi': 128000,

    # --- Microsoft ---
    'phi-4': 16000,
    'phi-3': 128000,

    # --- Nvidia ---
    'nemotron': 131072,

    # --- Yi ---
    'yi-large': 32768,
    'yi-1.5': 16384,

    # --- 01.ai ---
    'yi-lightning': 16384,

    # --- Nous ---
    'hermes': 131072,
    'nous-hermes': 131072,

    # --- Xiaomi ---
    'mimo-v2.5-pro': 1048576,
    'mimo-v2.5': 1048576,

    # --- Open community ---
    'dolphin': 32768,
    'mythomax': 4096,
    'wizard': 32768,
    'openchat': 8192,
    'solar': 32768,
}

# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------
_context_cache: Dict[Tuple[str, str], Tuple[int, bool]] = {}
# Source of the last discovered window per (endpoint_url, model); see
# ``get_context_info``.
_context_source: Dict[Tuple[str, str], str] = {}


def _get_context_length_cached(endpoint_url: str, model: str) -> Tuple[int, bool]:
    """Return (context_length, known). ``known`` is False only when the value is
    the ``unknown_context_window`` fallback (nothing reported, not in the table)."""
    configured_kind = _configured_endpoint_kind(endpoint_url)
    is_local = is_local_endpoint(endpoint_url)
    # Key on (endpoint_url, model): the same model id can be served by two
    # different remote endpoints with different real context windows (e.g. a
    # capped proxy vs. the full provider), so caching by model id alone would
    # serve one endpoint's window for the other (issue #2603).
    cache_key = (endpoint_url, model)
    if not is_local and cache_key in _context_cache:
        ctx, known = _context_cache[cache_key]
        # The fallback is re-read so a changed setting applies at once.
        return (ctx, True) if known else (unknown_context_window(), False)

    ctx, known = _query_context_length(endpoint_url, model)
    if not known:
        ctx = unknown_context_window()
    # Only cache discovered values to allow retry on next request (configured
    # api/proxy endpoints also cache "unknown" to avoid repeat catalog fetches).
    # Local endpoints can restart with a different --max-model-len while keeping
    # the same model id, so always re-query them instead of serving stale cache.
    if not is_local and (known or configured_kind in ("api", "proxy")):
        _context_cache[cache_key] = (ctx, known)
    logger.info(f"Context length for {model}: {ctx}")
    return ctx, known


def _configured_context_window(endpoint_url: str, model: str) -> Optional[int]:
    """Admin-set Ollama ``num_ctx`` for this model, if any (Settings → Added Models).

    Checked outside the discovery cache so a saved value applies on the next call.
    Imported lazily: this module sits below ``src.model_customization``.
    """
    from src.model_customization import context_window_override
    return context_window_override(endpoint_url, model)


def get_context_length(endpoint_url: str, model: str) -> int:
    """Get the context window size for a model.

    Queries /v1/models on the endpoint and looks for context_length
    or context_window fields. Caches result per (endpoint, model).
    Falls back to the ``unknown_context_window`` setting if unavailable.
    """
    override = _configured_context_window(endpoint_url, model)
    if override:
        return override
    return _get_context_length_cached(endpoint_url, model)[0]


def get_context_length_known(endpoint_url: str, model: str) -> Tuple[int, bool]:
    """Like ``get_context_length`` but also returns whether the window was actually
    discovered (endpoint-reported or in the known-models table) rather than the
    ``unknown_context_window`` fallback. Callers that *scale* a budget off the window must not
    trust an unknown value — a fallback 128K isn't proof the model holds 128K
    (review on #4122)."""
    override = _configured_context_window(endpoint_url, model)
    if override:
        return override, True
    return _get_context_length_cached(endpoint_url, model)


def get_context_info(endpoint_url: str, model: str) -> Tuple[int, str]:
    """Context window and where it came from.

    The source is one of ``override``, ``server``, ``catalog``, ``table`` or
    ``unknown`` (the ``unknown_context_window`` setting).
    """
    override = _configured_context_window(endpoint_url, model)
    if override:
        return override, SOURCE_OVERRIDE
    ctx, known = _get_context_length_cached(endpoint_url, model)
    if not known:
        return ctx, SOURCE_UNKNOWN
    return ctx, _context_source.get((endpoint_url, model), SOURCE_SERVER)


def auto_context_info(endpoint_url: str, model: str) -> Tuple[int, str]:
    """The window the model gets when no per-model value is pinned ("Auto").

    Like ``get_context_info`` but ignores the per-model override, so a settings
    panel can show what Auto would use next to the pinned value. The source is
    ``server``, ``catalog``, ``table`` or ``unknown``.
    """
    ctx, known = _get_context_length_cached(endpoint_url, model)
    if not known:
        return ctx, SOURCE_UNKNOWN
    return ctx, _context_source.get((endpoint_url, model), SOURCE_SERVER)


def budget_context_for_model(endpoint_url: str, model: str, *, fallback: int = 0) -> int:
    """Context window to scale the agent input budget against.

    Returns the *freshly discovered* window when it was actually proven
    (endpoint-reported / known table), else 0 so auto-scaling stays conservative.
    Crucially this binds the ``known`` flag to the value it proves — callers must
    not pair this flag with a context length from a *different* lookup (a stale
    local re-query, or a caller that didn't pass one), which would budget off an
    unproven number (review on #4122). On probe error, returns ``fallback`` (the
    caller's best-known value) to preserve prior behaviour."""
    try:
        ctx, known = get_context_length_known(endpoint_url, model)
        return ctx if known else 0
    except Exception:
        return fallback


def _lookup_known(model: str) -> Optional[int]:
    """Check known context windows by substring match.

    Picks the LONGEST matching key so a short key never shadows a more specific
    one. Without this, 'o1' (200k) precedes 'o1-mini' (128k) in the table and a
    first-match return would report o1-mini's window as 200k.
    """
    name = model.lower()
    basename = name.split("/")[-1] if "/" in name else name
    basename = basename.split(":")[0]  # strip :free, :extended etc.
    best_key: Optional[str] = None
    best_ctx: Optional[int] = None
    for key, ctx in KNOWN_CONTEXT_WINDOWS.items():
        if key in basename or key in name:
            if best_key is None or len(key) > len(best_key):
                best_key, best_ctx = key, ctx
    return best_ctx


def _model_ctx_from_entry(m: dict) -> Optional[int]:
    """Extract a positive context window from one /models catalog entry.

    Checks the common top-level fields first, then a nested meta/model_extra
    object. Returns None when no positive window is reported.
    """
    if not isinstance(m, dict):
        return None
    for field in (
        "context_length",
        "context_window",
        "max_model_len",
        "max_context_length",
        "max_seq_len",
        # Anthropic /v1/models and Google's models list name it the input limit.
        "max_input_tokens",
        "inputTokenLimit",
    ):
        val = m.get(field)
        if val and isinstance(val, (int, float)) and val > 0:
            return int(val)
    meta = m.get("meta") or m.get("model_extra") or {}
    if isinstance(meta, dict):
        # n_ctx is the actual serving context (set via -c flag in llama.cpp)
        for field in ("n_ctx", "context_length", "context_window", "max_model_len"):
            val = meta.get(field)
            if val and isinstance(val, (int, float)) and val > 0:
                return int(val)
    return None


# Per-endpoint cache of the {model_id: context_length} map parsed from a
# proxy/api catalog. api/proxy endpoints skip the /models download on every
# lookup because a large catalog is expensive; caching the whole map lets us
# pay that download at most once per endpoint instead of once per model.
_catalog_ctx_cache: Dict[str, Dict[str, int]] = {}


def _proxy_catalog_context(endpoint_url: str, model: str) -> Optional[int]:
    """Context window for a model read from the endpoint's /models catalog.

    Fetches the catalog once per endpoint and caches the full id->context map,
    so an api/proxy endpoint serving a model that isn't in KNOWN_CONTEXT_WINDOWS
    (e.g. a new OpenRouter model) still reports its real window instead of the
    bare default. Returns None when the catalog can't be read or doesn't list a
    positive window for the model.
    """
    cat = _catalog_ctx_cache.get(endpoint_url)
    if cat is None:
        from src.endpoint_resolver import build_models_url
        try:
            r = httpx.get(build_models_url(endpoint_url), timeout=REQUEST_TIMEOUT)
        except Exception as e:
            logger.debug(f"Failed to fetch proxy catalog for context length: {e}")
            return None
        if not r.is_success:
            return None
        cat = {}
        try:
            for m in (r.json().get("data") or []):
                mid = m.get("id") if isinstance(m, dict) else None
                ctx = _model_ctx_from_entry(m) if mid else None
                if mid and ctx:
                    cat[mid] = ctx
        except Exception as e:
            logger.debug(f"Failed to parse proxy catalog for context length: {e}")
            return None
        _catalog_ctx_cache[endpoint_url] = cat

    if model in cat:
        return cat[model]
    # Catalog ids may carry a provider prefix (e.g. "openai/gpt-4o") while the
    # session stores the bare id; match on the trailing segment as a fallback.
    base = model.split("/")[-1]
    for mid, ctx in cat.items():
        if mid.split("/")[-1] == base:
            return ctx
    return None


def _query_context_length(endpoint_url: str, model: str) -> Tuple[int, bool]:
    """Query the model API for context length. Returns (context_length, known) where
    ``known`` is False when nothing reported a window (the caller then uses the
    ``unknown_context_window`` setting). Records the source for ``get_context_info``."""
    ctx, source = _query_context_info(endpoint_url, model)
    _context_source[(endpoint_url, model)] = source
    if source == SOURCE_UNKNOWN:
        return unknown_context_window(), False
    return ctx, True


def _query_context_info(endpoint_url: str, model: str) -> Tuple[int, str]:
    """Discover the window and its source. Order: the serving endpoint's own
    report, then the /models entry, then KNOWN_CONTEXT_WINDOWS. A reported
    window always beats the name table, larger or smaller.

    Exception: an endpoint configured as api/proxy uses the table without
    downloading its (possibly huge) catalog; the catalog is read only for
    models the table does not cover.
    """
    known = _lookup_known(model)
    api_ctx = None
    configured_kind = _configured_endpoint_kind(endpoint_url)

    # Large OpenAI-compatible proxies can make /models expensive. If the
    # endpoint is explicitly configured as API/proxy, prefer known context
    # metadata (or the default) over downloading the full catalog.
    if configured_kind in ("api", "proxy"):
        if known:
            logger.info(f"Using known context window for {model}: {known}")
            return known, SOURCE_TABLE
        # Not in the known table: read the real window from the catalog (cached
        # once per endpoint) instead of capping every unknown model at the
        # default — that under-reported large windows on aggregators like
        # OpenRouter (issue #4886).
        api_ctx = _proxy_catalog_context(endpoint_url, model)
        if api_ctx:
            logger.info(f"Proxy catalog reports context window for {model}: {api_ctx}")
            return api_ctx, SOURCE_CATALOG
        return 0, SOURCE_UNKNOWN

    # Try llama.cpp /slots endpoint first — reports actual serving context
    if is_local_endpoint(endpoint_url):
        base = endpoint_url.split("/v1")[0] if "/v1" in endpoint_url else endpoint_url.rsplit("/", 1)[0]
        try:
            r = httpx.get(f"{base}/slots", timeout=REQUEST_TIMEOUT)
            if r.is_success:
                slots = r.json()
                if isinstance(slots, list) and slots:
                    n_ctx = slots[0].get("n_ctx")
                    if n_ctx and isinstance(n_ctx, int) and n_ctx > 0:
                        logger.info(f"llama.cpp /slots reports n_ctx={n_ctx} for {model}")
                        return n_ctx, SOURCE_SERVER
        except Exception:
            pass
        # llama-server only exposes /slots when started with --slots. Its
        # /props endpoint still reports the active serving context, and is the
        # authoritative value for single-slot servers.
        try:
            r = httpx.get(f"{base}/props", timeout=REQUEST_TIMEOUT)
            if r.is_success:
                props = r.json()
                generation = props.get("default_generation_settings") if isinstance(props, dict) else None
                n_ctx = generation.get("n_ctx") if isinstance(generation, dict) else None
                if n_ctx and isinstance(n_ctx, (int, float)) and n_ctx > 0:
                    logger.info(f"llama.cpp /props reports n_ctx={int(n_ctx)} for {model}")
                    return int(n_ctx), SOURCE_SERVER
        except Exception:
            pass

    # GitHub Copilot's /models requires auth + X-GitHub-Api-Version headers that
    # aren't available here; an unauthenticated probe just 400s. All Copilot
    # picker models are major API models covered by the known-context table, so
    # rely on that instead of a doomed network call.
    from src.copilot import is_copilot_base
    if is_copilot_base(endpoint_url):
        if known:
            logger.info(f"Using known context window for {model}: {known}")
            return known, SOURCE_TABLE
        return 0, SOURCE_UNKNOWN

    from src.endpoint_resolver import build_models_url

    models_url = build_models_url(endpoint_url)
    try:
        r = httpx.get(models_url, timeout=REQUEST_TIMEOUT)
        if r.is_success:
            data = r.json()
            models_list = data.get("data") or []

            for m in models_list:
                mid = m.get("id", "")
                if mid == model or mid.split("/")[-1] == model.split("/")[-1]:
                    api_ctx = _model_ctx_from_entry(m)
                    break
    except Exception as e:
        logger.debug(f"Failed to query context length for {model}: {e}")

    # A reported window wins over the name table, larger or smaller: the
    # endpoint knows what it serves (a capped proxy, a local --max-model-len),
    # the table only knows the model family.
    if api_ctx:
        if known and api_ctx != known:
            logger.info(f"Endpoint reports {api_ctx} for {model} (table: {known}); using the reported value")
        return api_ctx, SOURCE_SERVER
    if known:
        logger.info(f"Using known context window for {model}: {known}")
        return known, SOURCE_TABLE

    return 0, SOURCE_UNKNOWN


def estimate_text_tokens(value: object) -> int:
    """Estimate tokens for one text value without undercounting Unicode."""

    text = value if isinstance(value, str) else str(value or "")
    dense = 0
    for char in text:
        if ord(char) > 127:
            dense += 1
    return dense + int((len(text) - dense) * 0.3)


# Private alias retained for callers/tests that imported the helper while it was
# internal. New code should use the public name so every context-shaping path
# shares the same Unicode-aware estimate.
_estimate_text_tokens = estimate_text_tokens


def estimate_tokens(messages: List[Dict]) -> int:
    """Rough token estimate for a list of messages.

    Uses chars * 0.3 for Latin-heavy text and approximately one token per CJK
    character. A single global character ratio severely undercounts CJK input
    and can prevent context compaction from running before provider rejection.
    Also adds ~4 tokens per message for role/formatting overhead, and counts
    assistant tool_calls (name + arguments) — a tool-only turn carries
    content=None with the real payload in tool_calls, so ignoring them made the
    estimate (and the compaction/trim gates that rely on it) blind to large
    tool arguments.
    """
    total = 0
    for msg in messages:
        total += 4  # per-message overhead (role, separators)
        content = msg.get("content", "")
        if isinstance(content, str):
            total += estimate_text_tokens(content)
        elif isinstance(content, list):
            for item in content:
                if isinstance(item, dict) and item.get("type") == "text":
                    total += estimate_text_tokens(item.get("text", ""))
        # Tool calls carry real payload too: a tool-only assistant turn is stored
        # with content=None and the actual args (e.g. a create_document body) in
        # tool_calls[].function.arguments. Ignoring them made large tool arguments
        # read as ~0 tokens, so the compaction/trim gates missed genuine overflow.
        tool_calls = msg.get("tool_calls")
        if isinstance(tool_calls, list):
            for tc in tool_calls:
                if not isinstance(tc, dict):
                    continue
                fn = tc.get("function") if isinstance(tc.get("function"), dict) else tc
                name = fn.get("name", "") or ""
                args = fn.get("arguments", "") or ""
                if not isinstance(args, str):
                    args = str(args)  # some shapes store arguments as a dict
                total += 4  # per tool-call overhead (id, type, wrapper)
                total += estimate_text_tokens(str(name) + args)
    return total

"""How many tokens a model may write in one reply.

The context window comes from ``src.model_context``. This module does the same
for the output side: it reads the model's maximum output from the endpoint's
``/models`` catalog (OpenRouter ``top_provider.max_completion_tokens``,
Anthropic ``max_tokens``, Google ``outputTokenLimit`` and the common
``max_completion_tokens`` / ``max_output_tokens`` fields) and falls back to the
``default_max_output_tokens`` setting when nothing is reported.

Nothing here guesses from a model name: an unreported limit stays unknown.
"""
from __future__ import annotations

import logging
import time
from typing import Dict, Mapping, Optional, Tuple

import httpx

logger = logging.getLogger(__name__)

DEFAULT_MAX_OUTPUT_SETTING = "default_max_output_tokens"
# Catalog fetch timeout, and how long a failed or empty catalog is remembered
# before it is fetched again.
_CATALOG_TIMEOUT_SECONDS = 5
_CATALOG_RETRY_SECONDS = 300

# endpoint -> (fetched_at, {model_id: max_output_tokens})
_catalog_cache: Dict[str, Tuple[float, Dict[str, int]]] = {}


def _positive_int(value) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and value > 0:
        return int(value)
    return None


def max_output_from_entry(entry: Mapping) -> Optional[int]:
    """Maximum output tokens reported by one ``/models`` catalog entry."""
    if not isinstance(entry, Mapping):
        return None
    for field in ("max_completion_tokens", "max_output_tokens", "output_token_limit", "outputTokenLimit"):
        found = _positive_int(entry.get(field))
        if found:
            return found
    top = entry.get("top_provider")
    if isinstance(top, Mapping):
        found = _positive_int(top.get("max_completion_tokens"))
        if found:
            return found
    # Anthropic's Models API: max_tokens is the largest max_tokens the model
    # accepts. Elsewhere a bare max_tokens can mean the context window, so only
    # trust it next to Anthropic's max_input_tokens.
    if "max_input_tokens" in entry:
        found = _positive_int(entry.get("max_tokens"))
        if found:
            return found
    return None


def _catalog_headers(endpoint_url: str, headers: Optional[Mapping]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for key, value in (headers or {}).items():
        if isinstance(key, str) and isinstance(value, str) and key.lower() != "content-type":
            out[key] = value
    if "anthropic.com" in (endpoint_url or "").lower():
        auth = next((v for k, v in out.items() if k.lower() == "authorization"), "")
        if auth.startswith("Bearer ") and not any(k.lower() == "x-api-key" for k in out):
            out["x-api-key"] = auth[7:]
        out.setdefault("anthropic-version", "2023-06-01")
    return out


def _fetch_catalog(endpoint_url: str, headers: Optional[Mapping]) -> Dict[str, int]:
    from src.endpoint_resolver import build_models_url

    found: Dict[str, int] = {}
    try:
        response = httpx.get(
            build_models_url(endpoint_url),
            headers=_catalog_headers(endpoint_url, headers),
            timeout=_CATALOG_TIMEOUT_SECONDS,
        )
        if response.is_success:
            for entry in (response.json().get("data") or []):
                model_id = entry.get("id") if isinstance(entry, Mapping) else None
                limit = max_output_from_entry(entry) if model_id else None
                if model_id and limit:
                    found[model_id] = limit
    except Exception as exc:  # discovery is best effort
        logger.debug("Max output lookup failed for %s: %s", endpoint_url, exc)
    return found


def reported_max_output_tokens(endpoint_url: str, model: str, headers: Optional[Mapping] = None) -> Optional[int]:
    """The model's maximum output as the endpoint reports it, or None."""
    if not endpoint_url or not model:
        return None
    from src.model_context import is_local_endpoint

    if is_local_endpoint(endpoint_url):
        # Local servers report a context window, not an output cap; the
        # context fit in llm_core already bounds their output.
        return None
    now = time.monotonic()
    cached = _catalog_cache.get(endpoint_url)
    if cached is None or (not cached[1] and now - cached[0] > _CATALOG_RETRY_SECONDS):
        cached = (now, _fetch_catalog(endpoint_url, headers))
        _catalog_cache[endpoint_url] = cached
    catalog = cached[1]
    if model in catalog:
        return catalog[model]
    base = model.split("/")[-1]
    for model_id, limit in catalog.items():
        if model_id.split("/")[-1] == base:
            return limit
    return None


def default_max_output_tokens() -> int:
    """The ``default_max_output_tokens`` setting."""
    from src.settings import DEFAULT_SETTINGS, get_setting

    fallback = DEFAULT_SETTINGS[DEFAULT_MAX_OUTPUT_SETTING]
    try:
        value = int(get_setting(DEFAULT_MAX_OUTPUT_SETTING, fallback) or 0)
    except (TypeError, ValueError):
        return fallback
    return value if value > 0 else fallback


def max_output_tokens(endpoint_url: str, model: str, headers: Optional[Mapping] = None) -> int:
    """The model's reported maximum output, else the default setting."""
    return reported_max_output_tokens(endpoint_url, model, headers) or default_max_output_tokens()


def bound_output_tokens(endpoint_url: str, model: str, requested: int, headers: Optional[Mapping] = None) -> int:
    """Lower a positive budget to the model's reported maximum output.

    A non-positive budget (provider default) and an unreported maximum leave
    the request as it is.
    """
    try:
        requested = int(requested or 0)
    except (TypeError, ValueError):
        return requested
    if requested <= 0:
        return requested
    reported = reported_max_output_tokens(endpoint_url, model, headers)
    return min(requested, reported) if reported else requested

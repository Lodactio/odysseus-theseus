"""How many tokens a model may write in one reply.

The context window comes from ``src.model_context``. This module does the same
for the output side: it reads the model's maximum output from the endpoint's
``/models`` catalog (OpenRouter ``top_provider.max_completion_tokens``,
Anthropic ``max_tokens``, Google ``outputTokenLimit`` and the common
``max_completion_tokens`` / ``max_output_tokens`` fields) and falls back to the
``default_max_output_tokens`` setting when nothing is reported.

Nothing here guesses from a model name: an unreported limit stays unknown.

Layers, highest first (``resolve_max_output_tokens``): the curated
``model_limit_overrides`` overlay (see ``src.model_context.force_override``),
the endpoint's report (read through the vendor capability reader, then the
common fields), the ``default_max_output_tokens`` setting.
"""
from __future__ import annotations

import logging
import time
from typing import Dict, Mapping, Optional, Tuple

import httpx

logger = logging.getLogger(__name__)

DEFAULT_MAX_OUTPUT_SETTING = "default_max_output_tokens"

# Where a resolved max output came from.
SOURCE_FORCE_OVERRIDE = "force_override"
SOURCE_CATALOG = "catalog"
SOURCE_DEFAULT = "default"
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


def _reader_max_outputs(payload, endpoint_url: str) -> Dict[str, int]:
    """``{model_id: max output}`` that the vendor's capability reader reports."""
    if not isinstance(payload, Mapping):
        return {}
    try:
        from src.model_capability_readers import limits_by_model

        limits = limits_by_model(payload, base_url=endpoint_url)
    except Exception as exc:
        logger.debug("Capability reader failed for %s: %s", endpoint_url, exc)
        return {}
    out: Dict[str, int] = {}
    for model_id, values in limits.items():
        found = _positive_int(values.get("output_tokens"))
        if found:
            out[model_id] = found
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
            payload = response.json()
            found.update(_reader_max_outputs(payload, endpoint_url))
            for entry in ((payload.get("data") if isinstance(payload, Mapping) else None) or []):
                model_id = entry.get("id") if isinstance(entry, Mapping) else None
                if not model_id or model_id in found:
                    continue
                limit = max_output_from_entry(entry)
                if limit:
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


def _forced_max_output(model: str) -> Optional[int]:
    try:
        from src.model_context import force_override

        return force_override(model, "max_output_tokens")
    except Exception:
        return None


def resolve_max_output_tokens(endpoint_url: str, model: str, headers: Optional[Mapping] = None):
    """The model's maximum output as a ``src.model_capabilities.ResolvedLimit``.

    Layers: the curated overlay, the endpoint's report, the default setting.
    """
    from src import model_capabilities as mc

    forced = _forced_max_output(model)
    if forced:
        return mc.ResolvedLimit(forced, SOURCE_FORCE_OVERRIDE, mc.CONFIDENCE_EXPLICIT)
    reported = reported_max_output_tokens(endpoint_url, model, headers)
    if reported:
        return mc.ResolvedLimit(reported, SOURCE_CATALOG, mc.CONFIDENCE_PROVIDER_REPORTED)
    return mc.ResolvedLimit(default_max_output_tokens(), SOURCE_DEFAULT, mc.CONFIDENCE_UNKNOWN)


def _known_max_output(endpoint_url: str, model: str, headers: Optional[Mapping]) -> Optional[int]:
    """Curated overlay, else the endpoint's report, else None."""
    return _forced_max_output(model) or reported_max_output_tokens(endpoint_url, model, headers)


def max_output_tokens(endpoint_url: str, model: str, headers: Optional[Mapping] = None) -> int:
    """The model's maximum output (curated or reported), else the default setting."""
    return resolve_max_output_tokens(endpoint_url, model, headers).value


def bound_output_tokens(endpoint_url: str, model: str, requested: int, headers: Optional[Mapping] = None) -> int:
    """Lower a positive budget to the model's maximum output (curated overlay,
    else reported).

    A non-positive budget (provider default) and an unknown maximum leave the
    request as it is.
    """
    try:
        requested = int(requested or 0)
    except (TypeError, ValueError):
        return requested
    if requested <= 0:
        return requested
    known = _known_max_output(endpoint_url, model, headers)
    return min(requested, known) if known else requested

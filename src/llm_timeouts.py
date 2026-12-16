"""Timeouts that depend on how fast the model or the machine is.

Every value here is a user setting (Settings > Agent Tools > Timeouts) with a
default equal to what the code used before it was a setting. Environment
variables that existed before still win over the setting.

LLM calls come in two kinds:

- quick: short classifier, title and query calls (``quick_llm_timeout_seconds``)
- background: summaries, drafts, merges, extraction and other longer calls
  (``background_llm_timeout_seconds``)

A call passes its old fixed timeout as ``floor``, so the default never makes a
call shorter than it was. Calls to a local endpoint are multiplied by
``local_llm_timeout_multiplier``, because local models are usually slower.
"""
from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)

# Setting keys and the defaults they had as fixed values.
QUICK_KEY = "quick_llm_timeout_seconds"
BACKGROUND_KEY = "background_llm_timeout_seconds"
LOCAL_MULTIPLIER_KEY = "local_llm_timeout_multiplier"
REQUEST_KEY = "request_timeout_seconds"
FIRST_TOKEN_KEY = "first_token_timeout_seconds"
AGENT_STREAM_KEY = "agent_stream_timeout_seconds"
AGENT_COMMAND_KEY = "agent_command_timeout_seconds"

DEFAULT_QUICK_SECONDS = 30
DEFAULT_BACKGROUND_SECONDS = 180
DEFAULT_LOCAL_MULTIPLIER = 2.0
DEFAULT_REQUEST_SECONDS = 45
DEFAULT_FIRST_TOKEN_SECONDS = 60
DEFAULT_AGENT_STREAM_SECONDS = 300
DEFAULT_AGENT_COMMAND_SECONDS = 120

# Accepted ranges. A value outside is clamped, a value that is not a number
# falls back to the default. Upper bounds only stop typos (24 hours).
MIN_LLM_SECONDS = 5
MAX_SECONDS = 86400
MIN_REQUEST_SECONDS = 10
MIN_AGENT_COMMAND_SECONDS = 5
MIN_LOCAL_MULTIPLIER = 1.0
MAX_LOCAL_MULTIPLIER = 10.0

# Environment overrides kept from before these were settings.
REQUEST_TIMEOUT_ENV = "REQUEST_HARD_TIMEOUT"
FIRST_TOKEN_TIMEOUT_ENV = "ODYSSEUS_FIRST_TOKEN_TIMEOUT"

# Extra seconds a long route gets above its LLM timeout, for the work around
# the call (loading the session, saving the result).
REQUEST_ALLOWANCE_MARGIN_SECONDS = 30


def _setting(key: str, default):
    try:
        from src.settings import get_setting

        return get_setting(key, default)
    except Exception:
        return default


def _number(key: str, default: float, lo: float, hi: float) -> float:
    raw = _setting(key, default)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return float(default)
    if value != value:  # NaN
        return float(default)
    return max(lo, min(value, hi))


def quick_llm_timeout_seconds() -> float:
    return _number(QUICK_KEY, DEFAULT_QUICK_SECONDS, MIN_LLM_SECONDS, MAX_SECONDS)


def background_llm_timeout_seconds() -> float:
    return _number(BACKGROUND_KEY, DEFAULT_BACKGROUND_SECONDS, MIN_LLM_SECONDS, MAX_SECONDS)


def local_llm_timeout_multiplier() -> float:
    return _number(LOCAL_MULTIPLIER_KEY, DEFAULT_LOCAL_MULTIPLIER, MIN_LOCAL_MULTIPLIER, MAX_LOCAL_MULTIPLIER)


def _is_local(url) -> bool:
    if not url or not isinstance(url, str):
        return False
    try:
        from src.model_context import is_local_endpoint

        return bool(is_local_endpoint(url))
    except Exception:
        return False


def _scaled(base: float, floor, url) -> float:
    try:
        floor_value = float(floor or 0)
    except (TypeError, ValueError):
        floor_value = 0.0
    value = max(base, floor_value)
    if _is_local(url):
        value *= local_llm_timeout_multiplier()
    return float(value)


def quick_llm_timeout(floor: float = 0, url: str | None = None) -> float:
    """Timeout for a short LLM call: the setting or ``floor``, whichever is
    longer, times the local multiplier for a local endpoint."""
    return _scaled(quick_llm_timeout_seconds(), floor, url)


def background_llm_timeout(floor: float = 0, url: str | None = None) -> float:
    """Timeout for a longer LLM call, built like ``quick_llm_timeout``."""
    return _scaled(background_llm_timeout_seconds(), floor, url)


def agent_stream_timeout_seconds() -> float:
    """The ``agent_stream_timeout_seconds`` setting (seconds between stream reads)."""
    return _number(AGENT_STREAM_KEY, DEFAULT_AGENT_STREAM_SECONDS, MIN_LLM_SECONDS, MAX_SECONDS)


def stream_read_timeout(floor: float = 0) -> float:
    """A stream read timeout that follows ``agent_stream_timeout_seconds`` but
    never drops below ``floor``, the fixed value the caller used before."""
    try:
        floor_value = float(floor or 0)
    except (TypeError, ValueError):
        floor_value = 0.0
    return max(agent_stream_timeout_seconds(), floor_value)


def request_timeout_seconds() -> float:
    """Hard timeout for one non-streaming HTTP request.

    ``REQUEST_HARD_TIMEOUT`` in the environment overrides the setting.
    """
    raw = os.getenv(REQUEST_TIMEOUT_ENV, "").strip()
    if raw:
        try:
            value = float(raw)
            if value > 0:
                return value
        except ValueError:
            logger.warning("Ignoring invalid %s=%r", REQUEST_TIMEOUT_ENV, raw)
    return _number(REQUEST_KEY, DEFAULT_REQUEST_SECONDS, MIN_REQUEST_SECONDS, MAX_SECONDS)


def long_request_allowance(kind: str, floor: float = 0) -> float:
    """Hard timeout for a request whose handler makes one ``kind`` LLM call.

    The handler does not know yet which endpoint it will call, so the local
    multiplier is always applied: the request may run as long as the slowest
    allowed LLM call plus a margin, and never less than the request timeout.
    """
    base = quick_llm_timeout_seconds() if kind == "quick" else background_llm_timeout_seconds()
    try:
        floor_value = float(floor or 0)
    except (TypeError, ValueError):
        floor_value = 0.0
    llm = max(base, floor_value) * local_llm_timeout_multiplier()
    return max(request_timeout_seconds(), llm + REQUEST_ALLOWANCE_MARGIN_SECONDS)


def first_token_timeout_seconds() -> float | None:
    """First-token watchdog base for local streams, in seconds.

    Returns the ``ODYSSEUS_FIRST_TOKEN_TIMEOUT`` value when set (an override
    that is not scaled), else None so the caller scales the setting. Use
    ``first_token_setting_seconds`` for the setting itself.
    """
    raw = os.getenv(FIRST_TOKEN_TIMEOUT_ENV, "").strip()
    if not raw:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        return 0.0


def first_token_setting_seconds() -> float:
    """The ``first_token_timeout_seconds`` setting; 0 turns the watchdog off."""
    return _number(FIRST_TOKEN_KEY, DEFAULT_FIRST_TOKEN_SECONDS, 0, MAX_SECONDS)


def agent_command_timeout_seconds() -> float:
    """Default timeout for the agent's bash and host shell commands."""
    return _number(AGENT_COMMAND_KEY, DEFAULT_AGENT_COMMAND_SECONDS, MIN_AGENT_COMMAND_SECONDS, MAX_SECONDS)


def first_candidate_url(candidates) -> str | None:
    """URL of the first ``(url, model, headers)`` candidate of a fallback chain.

    Fallback chains try their candidates in order; the first one decides
    whether the call counts as local.
    """
    try:
        for candidate in candidates or ():
            if candidate and candidate[0]:
                return str(candidate[0])
    except Exception:
        return None
    return None

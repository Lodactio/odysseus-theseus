"""Whether a failed model request should move on to the next candidate.

The route fallback chains in ``src.llm_core`` try an ordered list of
(url, model, headers) candidates. A failure from one candidate is sorted into
a *cause*, and a fixed table says whether that cause switches to the next
candidate or stops the chain with the error:

==================  ======  ==================================================
cause               switch  why
==================  ======  ==================================================
auth                yes     bad or expired key on this provider (401/403)
quota               yes     account out of credit (402, quota markers)
rate_limit          yes     this provider is throttling (429)
overload            yes     provider busy or failing (408, 425, 5xx, 529)
unreachable         yes     connect/transport failure, dead-host cooldown
not_found           yes     this provider does not serve the model (404)
unsupported         yes     400/422 rejecting a parameter or feature that
                            another provider may accept
context_overflow    no*     prompt does not fit; the next provider fails the
                            same way unless it has a larger window (413 too)
invalid_request     no**    400/422 the next provider would reject as well
content_filter      no      provider safety refusal; the request must change
unknown             yes     anything unclassified (the old behaviour)
==================  ======  ==================================================

\\* ``context_overflow`` switches only when the caller says the next
candidate has a larger known context window.
\\*\\* ``invalid_request`` switches when the ``failover_on_invalid_request``
setting is on.

The table only decides *which* errors may switch. Two rules sit outside it
and stay with the callers: a stream whose output already reached the caller
never switches (that would duplicate output), and a caller-supplied status
allowlist (the foreground Chat/Agent policy) still has to admit the status.

Status kinds come from ``src.llm_retry.classify_status``; this module adds
only the body-text distinctions the retry layer does not need.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Mapping, Optional, Tuple

import httpx

from src import llm_retry

logger = logging.getLogger(__name__)

FAILOVER_ON_INVALID_REQUEST_KEY = "failover_on_invalid_request"
DEFAULT_FAILOVER_ON_INVALID_REQUEST = False

AUTH = "auth"
QUOTA = "quota"
RATE_LIMIT = "rate_limit"
OVERLOAD = "overload"
UNREACHABLE = "unreachable"
NOT_FOUND = "not_found"
UNSUPPORTED = "unsupported"
CONTEXT_OVERFLOW = "context_overflow"
INVALID_REQUEST = "invalid_request"
CONTENT_FILTER = "content_filter"
UNKNOWN = "unknown"

# cause -> switch to the next candidate? (see the module docstring)
FAILOVER_TABLE: Mapping[str, bool] = {
    AUTH: True,
    QUOTA: True,
    RATE_LIMIT: True,
    OVERLOAD: True,
    UNREACHABLE: True,
    NOT_FOUND: True,
    UNSUPPORTED: True,
    CONTEXT_OVERFLOW: False,
    INVALID_REQUEST: False,
    CONTENT_FILTER: False,
    UNKNOWN: True,
}

_AUTH_STATUSES = frozenset({401, 403})
_REQUEST_STATUSES = frozenset({400, 422})
_AVAILABILITY_STATUSES = frozenset({408, 425})
_PAYLOAD_TOO_LARGE = 413

# Lower-case body markers. Order of checks in ``classify_cause`` matters more
# than the lists: content filter and context overflow win over the rest.
_CONTENT_FILTER_MARKERS = (
    "content_filter",
    "content filter",
    "content_policy",
    "content policy",
    "content management policy",
    "responsibleaipolicyviolation",
    "safety system",
    "prohibited_content",
    "blocked by safety",
    "blocked due to safety",
)
_AUTH_MARKERS = (
    "invalid api key",
    "invalid_api_key",
    "invalid x-api-key",
    "api key not valid",
    "incorrect api key",
    "authentication_error",
    "authentication failed",
    "unauthorized",
)
_NOT_FOUND_MARKERS = (
    "model_not_found",
    "model not found",
    "unknown model",
    "no such model",
    "invalid model",
    "is not a valid model",
    "model does not exist",
    "does not exist",
)
# A 400/422 that names a parameter or feature this provider lacks. Another
# provider (or the per-candidate request a factory builds for it) may accept
# it, so these keep falling through as before.
_UNSUPPORTED_MARKERS = (
    "unsupported",
    "not supported",
    "does not support",
    "doesn't support",
    "unrecognized request argument",
    "unrecognized field",
    "unknown parameter",
    "unknown_parameter",
    "unknown field",
    "unknown argument",
    "unexpected keyword",
    "extra inputs are not permitted",
    "extra_forbidden",
    "additional properties are not allowed",
    "not allowed for this model",
    "not available for this model",
)

# Status embedded in the sync ``llm_call`` error text: "Upstream <url> -> 400: ...".
_EMBEDDED_STATUS = re.compile(r"->\s*(\d{3})\s*:")


def _setting(key: str, default):
    try:
        from src.settings import get_setting

        return get_setting(key, default)
    except Exception:
        return default


def failover_on_invalid_request() -> bool:
    value = _setting(FAILOVER_ON_INVALID_REQUEST_KEY, DEFAULT_FAILOVER_ON_INVALID_REQUEST)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def _int_status(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, float):
        if value != value or not value.is_integer():
            return None
        value = int(value)
    try:
        status = int(value)
    except (TypeError, ValueError):
        return None
    return status if 100 <= status <= 599 else None


def _from_sse_chunk(chunk: str) -> Tuple[Optional[int], str]:
    for line in chunk.split("\n"):
        if not line.startswith("data: "):
            continue
        try:
            data = json.loads(line[6:])
        except (TypeError, ValueError):
            return None, chunk
        if isinstance(data, dict):
            return _from_mapping(data)
        return None, str(data)
    return None, chunk


def _from_mapping(data: Mapping) -> Tuple[Optional[int], str]:
    status = None
    for key in ("status", "status_code", "http_status"):
        status = _int_status(data.get(key))
        if status is not None:
            break
    parts = []
    for key in ("text", "error", "message", "detail", "type", "code"):
        value = data.get(key)
        if isinstance(value, Mapping):
            parts.extend(str(value.get(k) or "") for k in ("message", "type", "code"))
        elif value is not None and not isinstance(value, bool):
            parts.append(str(value))
    return status, " ".join(p for p in parts if p)


def error_signals(error: Any) -> Tuple[Optional[int], str, bool]:
    """(HTTP status or None, error text, transport failure?) for any error shape.

    Accepts an exception (``HTTPException`` and friends, httpx errors), an SSE
    ``event: error`` chunk, or a mapping with ``status`` and text fields.
    """
    if isinstance(error, str):
        status, text = _from_sse_chunk(error)
        return status, text, False
    if isinstance(error, Mapping):
        status, text = _from_mapping(error)
        return status, text, False
    if isinstance(error, (httpx.TransportError, ConnectionError, TimeoutError)):
        return None, str(error), True
    status = _int_status(getattr(error, "status_code", None))
    detail = getattr(error, "detail", None)
    text = str(detail) if detail is not None else str(error)
    # Sync ``llm_call`` wraps every upstream error as 502 with the real status
    # in the text; the real status decides.
    embedded = _EMBEDDED_STATUS.search(text)
    if embedded:
        status = _int_status(embedded.group(1)) or status
    return status, text, False


def _has(text: str, markers) -> bool:
    return any(marker in text for marker in markers)


def _is_context_overflow(text: str) -> bool:
    try:
        from src.generation_budget import parse_context_error

        return parse_context_error(text) is not None
    except Exception:
        return False


def classify_cause(status: Optional[int], text: str = "", transport: bool = False) -> str:
    """Sort a failure into one of the causes of ``FAILOVER_TABLE``."""
    lower = (text or "").lower()
    if transport:
        return UNREACHABLE
    client_side = status is None or 400 <= status < 500
    if client_side and _has(lower, _CONTENT_FILTER_MARKERS):
        return CONTENT_FILTER
    if status == _PAYLOAD_TOO_LARGE or _is_context_overflow(lower):
        return CONTEXT_OVERFLOW
    if status is None:
        return UNKNOWN
    kind = llm_retry.classify_status(status, lower)
    if kind == llm_retry.QUOTA:
        return QUOTA
    if kind == llm_retry.RATE_LIMIT:
        return RATE_LIMIT
    if kind == llm_retry.OVERLOAD or status in _AVAILABILITY_STATUSES or status >= 500:
        return OVERLOAD
    if status in _AUTH_STATUSES:
        return AUTH
    if status == 404:
        return NOT_FOUND
    if status in _REQUEST_STATUSES:
        # Some providers answer a bad key or a missing model with 400.
        if _has(lower, _AUTH_MARKERS):
            return AUTH
        if _has(lower, _NOT_FOUND_MARKERS):
            return NOT_FOUND
        if _has(lower, _UNSUPPORTED_MARKERS):
            return UNSUPPORTED
        return INVALID_REQUEST
    return UNKNOWN


def should_fail_over(error: Any, *, larger_window_available: bool = False) -> Tuple[bool, str]:
    """Whether ``error`` should move a fallback chain to its next candidate.

    Returns ``(switch, reason)``; ``reason`` names the cause and status, e.g.
    ``"auth (HTTP 401)"``, for logs. ``larger_window_available`` lets a
    context overflow switch when the next candidate has a larger window.
    """
    status, text, transport = error_signals(error)
    cause = classify_cause(status, text, transport)
    switch = FAILOVER_TABLE.get(cause, True)
    if cause == CONTEXT_OVERFLOW and larger_window_available:
        switch = True
    elif cause == INVALID_REQUEST and failover_on_invalid_request():
        switch = True
    reason = cause if status is None else f"{cause} (HTTP {status})"
    return switch, reason


def is_context_overflow(error: Any) -> bool:
    status, text, transport = error_signals(error)
    return classify_cause(status, text, transport) == CONTEXT_OVERFLOW


def overflow_context_limit(error: Any) -> Optional[int]:
    """Context limit the provider reported in a context-overflow error, if any."""
    _status, text, _transport = error_signals(error)
    try:
        from src.generation_budget import parse_context_error

        details = parse_context_error(text)
    except Exception:
        return None
    return details.context_limit if details is not None else None

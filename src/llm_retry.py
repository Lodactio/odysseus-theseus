"""When and how long to wait before retrying a failed LLM request.

Failures are sorted into kinds, and each kind has its own rule:

- overload: HTTP 502, 503, 504, 529 and transport failures (connect errors,
  timeouts, dropped connections). Retried with exponential backoff: the base
  delay doubles each attempt up to the maximum delay, with random jitter so
  many clients do not retry in lockstep. A local server that answers 503 while
  it loads a model falls here and is retried.
- rate limit: HTTP 429. Starts from a longer delay, because the limit window
  has to pass, and gets at most ``RATE_LIMIT_MAX_ATTEMPTS`` attempts.
- quota: HTTP 402 and errors that say the account is out of credit or quota.
  Never retried: waiting does not refill an account.
- fatal: every other status (400, 401, 403, 404, 422, ...). Never retried.

A ``Retry-After`` (or ``retry-after-ms``) header is honoured when it asks for
no more than the maximum delay. When it asks for longer, the request fails at
once so the caller can switch model instead of waiting.

A request whose output already reached the caller is never retried; the
streaming callers check that before they ask for a delay.

Settings (all optional; out-of-range values are clamped):

- ``llm_retry_max_attempts``: total attempts, first included.
- ``llm_retry_base_delay_seconds``: first overload delay.
- ``llm_retry_max_delay_seconds``: cap on any delay, and the longest
  ``Retry-After`` that is waited for.
- ``llm_rate_limit_retry_delay_seconds``: first delay after a 429.

Retry layers: ``llm_call_async`` owns the retries of one route. Route fallback
chains (``llm_call_async_with_fallback`` and friends) call it once per
candidate, so a chain of N routes makes up to N x attempts requests in total,
but each route is a different upstream. The shared httpx client does not retry
on its own, and no provider SDK client is used on these paths.
"""
from __future__ import annotations

import asyncio
import email.utils
import logging
import random
import time
from dataclasses import dataclass, field
from typing import Callable, Mapping, Optional

logger = logging.getLogger(__name__)

MAX_ATTEMPTS_KEY = "llm_retry_max_attempts"
BASE_DELAY_KEY = "llm_retry_base_delay_seconds"
MAX_DELAY_KEY = "llm_retry_max_delay_seconds"
RATE_LIMIT_DELAY_KEY = "llm_rate_limit_retry_delay_seconds"

DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_BASE_DELAY_SECONDS = 2.0
DEFAULT_MAX_DELAY_SECONDS = 30.0
DEFAULT_RATE_LIMIT_DELAY_SECONDS = 15.0

MIN_ATTEMPTS, MAX_ATTEMPTS = 1, 10
MIN_DELAY_SECONDS, MAX_DELAY_SECONDS = 0.0, 600.0

# Not settings: the share of each delay that is randomised (+/- 25 %), and how
# many attempts a 429 gets at most (still bounded by the attempts setting).
JITTER_FRACTION = 0.25
RATE_LIMIT_MAX_ATTEMPTS = 2

OVERLOAD = "overload"
RATE_LIMIT = "rate_limit"
QUOTA = "quota"
FATAL = "fatal"

OVERLOAD_STATUSES = frozenset({502, 503, 504, 529})
QUOTA_STATUSES = frozenset({402})
# Body text that marks a 429 (or 403) as an exhausted account rather than a
# short rate limit. Lower case.
_QUOTA_MARKERS = (
    "insufficient_quota",
    "billing_hard_limit",
    "credit balance is too low",
    "insufficient credits",
    "insufficient_credits",
    "payment required",
    "billing_not_active",
)


def _setting(key: str, default):
    try:
        from src.settings import get_setting

        return get_setting(key, default)
    except Exception:
        return default


def _number(key: str, default: float, lo: float, hi: float) -> float:
    try:
        value = float(_setting(key, default))
    except (TypeError, ValueError):
        return float(default)
    if value != value:  # NaN
        return float(default)
    return max(lo, min(value, hi))


async def sleep(seconds: float) -> None:
    """Wait between attempts. Tests replace this (or ``asyncio.sleep``)."""
    await asyncio.sleep(seconds)


def classify_status(status: int, body: str = "") -> str:
    """Sort an HTTP failure into overload, rate_limit, quota or fatal."""
    text = (body or "").lower()
    if status in QUOTA_STATUSES:
        return QUOTA
    if status in (429, 403) and any(marker in text for marker in _QUOTA_MARKERS):
        return QUOTA
    if status == 429:
        return RATE_LIMIT
    if status in OVERLOAD_STATUSES:
        return OVERLOAD
    return FATAL


def parse_retry_after(headers: Optional[Mapping], now: Optional[float] = None) -> Optional[float]:
    """Seconds the server asks to wait, from ``retry-after-ms`` or ``Retry-After``.

    ``Retry-After`` may be a number of seconds or an HTTP date. Returns None
    when no usable header is present.
    """
    if not headers:
        return None
    try:
        lowered = {str(k).lower(): v for k, v in headers.items()}
    except Exception:
        return None
    raw_ms = lowered.get("retry-after-ms")
    if raw_ms is not None:
        try:
            value = float(str(raw_ms).strip()) / 1000.0
            if value == value and value >= 0:
                return value
        except ValueError:
            pass
    raw = lowered.get("retry-after")
    if raw is None:
        return None
    raw = str(raw).strip()
    try:
        value = float(raw)
        return value if value == value and value >= 0 else None
    except ValueError:
        pass
    try:
        when = email.utils.parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError):
        return None
    if when is None:
        return None
    current = time.time() if now is None else now
    return max(0.0, when.timestamp() - current)


@dataclass
class RetryPolicy:
    max_attempts: int = DEFAULT_MAX_ATTEMPTS
    base_delay: float = DEFAULT_BASE_DELAY_SECONDS
    max_delay: float = DEFAULT_MAX_DELAY_SECONDS
    rate_limit_delay: float = DEFAULT_RATE_LIMIT_DELAY_SECONDS
    jitter: float = JITTER_FRACTION
    # Source of jitter in [0, 1); None means random.random (looked up per call).
    rand: Optional[Callable[[], float]] = field(default=None, repr=False)

    @classmethod
    def from_settings(cls, max_attempts: Optional[int] = None, **overrides) -> "RetryPolicy":
        """The policy from settings. ``max_attempts`` from a caller wins."""
        attempts = int(_number(MAX_ATTEMPTS_KEY, DEFAULT_MAX_ATTEMPTS, MIN_ATTEMPTS, MAX_ATTEMPTS))
        if max_attempts is not None:
            try:
                attempts = max(MIN_ATTEMPTS, int(max_attempts))
            except (TypeError, ValueError):
                pass
        max_delay = _number(MAX_DELAY_KEY, DEFAULT_MAX_DELAY_SECONDS, MIN_DELAY_SECONDS, MAX_DELAY_SECONDS)
        return cls(
            max_attempts=attempts,
            base_delay=_number(BASE_DELAY_KEY, DEFAULT_BASE_DELAY_SECONDS, MIN_DELAY_SECONDS, MAX_DELAY_SECONDS),
            max_delay=max_delay,
            rate_limit_delay=_number(
                RATE_LIMIT_DELAY_KEY, DEFAULT_RATE_LIMIT_DELAY_SECONDS, MIN_DELAY_SECONDS, MAX_DELAY_SECONDS
            ),
            **overrides,
        )

    def attempts_for(self, kind: str) -> int:
        if kind in (QUOTA, FATAL):
            return 1
        if kind == RATE_LIMIT:
            return min(self.max_attempts, RATE_LIMIT_MAX_ATTEMPTS)
        return self.max_attempts

    def backoff(self, kind: str, attempt: int) -> float:
        """Jittered exponential delay after failed attempt number ``attempt`` (1-based)."""
        base = self.rate_limit_delay if kind == RATE_LIMIT else self.base_delay
        cap = max(0.0, self.max_delay)
        delay = min(base * (2 ** max(0, attempt - 1)), cap)
        if self.jitter > 0 and delay > 0:
            r = self.rand() if self.rand is not None else random.random()
            delay *= 1.0 + self.jitter * (2.0 * r - 1.0)
        return max(0.0, min(delay, cap))

    def delay_after(
        self,
        kind: str,
        attempt: int,
        retry_after: Optional[float] = None,
        output_delivered: bool = False,
    ) -> Optional[float]:
        """Seconds to wait before the next attempt, or None to give up.

        ``attempt`` is the 1-based number of the attempt that just failed.
        """
        if output_delivered:
            return None
        if attempt >= self.attempts_for(kind):
            return None
        if retry_after is not None:
            if retry_after > self.max_delay:
                logger.info(
                    "Not retrying: server asked to wait %.0fs, more than the %.0fs maximum",
                    retry_after, self.max_delay,
                )
                return None
            return retry_after
        return self.backoff(kind, attempt)

    def delay_after_status(
        self,
        status: int,
        attempt: int,
        body: str = "",
        headers: Optional[Mapping] = None,
    ) -> Optional[float]:
        """Seconds to wait after an HTTP error response, or None to give up."""
        kind = classify_status(status, body)
        retry_after = parse_retry_after(headers) if kind in (RATE_LIMIT, OVERLOAD) else None
        return self.delay_after(kind, attempt, retry_after)

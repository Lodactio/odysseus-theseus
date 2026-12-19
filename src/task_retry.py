"""Retry policy for failed scheduled task runs.

Adapted from Procrastinate's ``RetryStrategy`` (procrastinate/retry.py,
``get_retry_decision``), Copyright (c) 2019-2021 PeopleDoc, (c) 2021-2023
Joachim Jablon, Eric Lemoine, (c) 2024- Joachim Jablon, Kai Schlamp, MIT
License (see licenses/procrastinate-MIT-LICENSE.txt). The shape is kept: stop
once the attempts are used up, retry only errors of the retryable kinds, then
compute the wait. Changed here: the wait is exponential from a base delay with
a cap and random jitter, and "retryable" is the app's own LLM error
classification (src/llm_failover.py) instead of a list of exception types.

Only errors that are plausibly transient are retried: a timeout or dropped
connection, an HTTP 5xx or 529 (overload), and a 429 rate limit. A quota,
auth, policy, validation or "model not found" error, and any error without
such a signal, fails at once as before.

Settings (src/settings.py, documented in docs/theseus/CONFIGURATION.md):

- ``task_retry_max_attempts``: retries after the first attempt (0 = off).
- ``task_retry_base_seconds``: the first retry's delay; it doubles each retry.
- ``task_retry_max_seconds``: cap on any one delay.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Callable, Optional

MAX_ATTEMPTS_KEY = "task_retry_max_attempts"
BASE_SECONDS_KEY = "task_retry_base_seconds"
MAX_SECONDS_KEY = "task_retry_max_seconds"

DEFAULT_MAX_ATTEMPTS = 0
DEFAULT_BASE_SECONDS = 60
DEFAULT_MAX_SECONDS = 3600

MAX_RETRIES = 10
MIN_DELAY_SECONDS, MAX_DELAY_SECONDS = 1, 86400

# Share of each delay that is randomised (+/- 25 %), as in src/llm_retry.py,
# so many failing tasks do not all retry in the same second. Not a setting.
JITTER_FRACTION = 0.25


def _int_setting(settings: Optional[dict], key: str, default: int, lo: int, hi: int) -> int:
    try:
        if settings is None:
            from src.settings import load_settings
            settings = load_settings()
        value = int(settings.get(key, default))
    except Exception:
        value = default
    return max(lo, min(value, hi))


def is_retryable_error(error: BaseException) -> bool:
    """Whether a task run's exception is plausibly transient."""
    try:
        from src import llm_failover
        status, text, transport = llm_failover.error_signals(error)
        cause = llm_failover.classify_cause(status, text, transport)
    except Exception:
        return False
    return cause in (llm_failover.UNREACHABLE, llm_failover.OVERLOAD, llm_failover.RATE_LIMIT)


@dataclass
class TaskRetryStrategy:
    """When and how long to wait before running a failed task again.

    ``max_attempts`` counts retries after the first attempt; 0 turns retries
    off. ``attempt`` passed to ``retry_in`` is the attempt that just failed,
    counted from 1.
    """

    max_attempts: int = DEFAULT_MAX_ATTEMPTS
    base_seconds: int = DEFAULT_BASE_SECONDS
    max_seconds: int = DEFAULT_MAX_SECONDS
    jitter: float = JITTER_FRACTION
    # Source of jitter in [0, 1); None means random.random.
    rand: Optional[Callable[[], float]] = field(default=None, repr=False)
    retryable: Callable[[BaseException], bool] = field(default=is_retryable_error, repr=False)

    @classmethod
    def from_settings(cls, settings: Optional[dict] = None, **overrides) -> "TaskRetryStrategy":
        if settings is None:
            try:
                from src.settings import load_settings
                settings = load_settings()
            except Exception:
                settings = {}
        return cls(
            max_attempts=_int_setting(settings, MAX_ATTEMPTS_KEY, DEFAULT_MAX_ATTEMPTS, 0, MAX_RETRIES),
            base_seconds=_int_setting(settings, BASE_SECONDS_KEY, DEFAULT_BASE_SECONDS,
                                      MIN_DELAY_SECONDS, MAX_DELAY_SECONDS),
            max_seconds=_int_setting(settings, MAX_SECONDS_KEY, DEFAULT_MAX_SECONDS,
                                     MIN_DELAY_SECONDS, MAX_DELAY_SECONDS),
            **overrides,
        )

    def retry_in(self, error: BaseException, attempt: int) -> Optional[float]:
        """Seconds until the next attempt, or None when the run should not be retried."""
        attempt = max(1, int(attempt or 1))
        if self.max_attempts <= 0 or attempt > self.max_attempts:
            return None
        if not self.retryable(error):
            return None
        cap = max(self.base_seconds, self.max_seconds)
        wait = min(float(cap), float(self.base_seconds) * (2 ** (attempt - 1)))
        if self.jitter:
            r = (self.rand or random.random)()
            wait *= 1.0 + self.jitter * (2.0 * r - 1.0)
        return max(float(MIN_DELAY_SECONDS), min(wait, float(cap)))

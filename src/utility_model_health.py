"""Health of the models that run background (utility-chain) work.

Titles, summaries, translations, tidy actions and other side jobs go through
the ordered candidate chains in ``llm_call_async_with_fallback`` /
``llm_call_with_fallback``. When a model in such a chain keeps failing, the
jobs used to degrade silently. This module keeps a small in-memory record per
route and owner so a failing model is noticed, logged once, tried last for a
while, and reported to the user.

Rules:

- A deterministic failure (HTTP 401, 402, 403, 404, or an out-of-quota error)
  isolates the route at once: retrying cannot fix a bad key, a missing model
  or an empty account.
- Other failures (timeouts, 5xx, rate limits, dropped connections) are counted
  over the last ``utility_health_window`` real calls. ``warn`` failures in the
  window make the route *degraded*; ``isolate`` failures make it *isolated*.
- Request-shaped errors (400, 413, 422: prompt too long, bad parameter) say
  nothing about the model's health and are not counted.
- An isolated route is moved to the end of the chain, never removed (a
  single-model chain still runs). Once ``utility_health_retry_seconds`` have
  passed it returns to its configured position; its next real call decides:
  success makes it healthy again, failure isolates it for another period.
- Only real requests change the state: an attempt short-circuited by the
  dead-host cooldown, or a cancelled one, is not recorded. Reading the state
  never changes it.
- State lives in this process only and is not persisted.

Each state change logs one line (warning when it gets worse, info when it
recovers) and, when it gets worse, queues one in-app notification for the
route's owner per failure episode.
"""
from __future__ import annotations

import hashlib
import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Deque, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

WINDOW_KEY = "utility_health_window"
WARN_FAILURES_KEY = "utility_health_warn_failures"
ISOLATE_FAILURES_KEY = "utility_health_isolate_failures"
RETRY_SECONDS_KEY = "utility_health_retry_seconds"

DEFAULT_WINDOW = 10
DEFAULT_WARN_FAILURES = 3
DEFAULT_ISOLATE_FAILURES = 5
DEFAULT_RETRY_SECONDS = 60.0

MIN_WINDOW, MAX_WINDOW = 1, 100
MIN_RETRY_SECONDS, MAX_RETRY_SECONDS = 1.0, 86400.0

HEALTHY = "healthy"
DEGRADED = "degraded"
ISOLATED = "isolated"
_RANK = {HEALTHY: 0, DEGRADED: 1, ISOLATED: 2}

# Outcome classes.
DETERMINISTIC = "deterministic"
RUNTIME = "runtime"
IGNORED = "ignored"

_DETERMINISTIC_STATUSES = frozenset({401, 402, 403, 404})
_REQUEST_SHAPED_STATUSES = frozenset({400, 413, 422})


def _setting(key: str, default):
    try:
        from src.settings import get_setting

        return get_setting(key, default)
    except Exception:
        return default


def _int_setting(key: str, default: int, lo: int, hi: int) -> int:
    try:
        value = int(float(_setting(key, default)))
    except (TypeError, ValueError, OverflowError):
        value = default
    return max(lo, min(value, hi))


def _float_setting(key: str, default: float, lo: float, hi: float) -> float:
    try:
        value = float(_setting(key, default))
    except (TypeError, ValueError):
        return default
    if value != value:  # NaN
        return default
    return max(lo, min(value, hi))


@dataclass(frozen=True)
class Thresholds:
    window: int = DEFAULT_WINDOW
    warn_failures: int = DEFAULT_WARN_FAILURES
    isolate_failures: int = DEFAULT_ISOLATE_FAILURES
    retry_seconds: float = DEFAULT_RETRY_SECONDS

    @classmethod
    def from_settings(cls) -> "Thresholds":
        window = _int_setting(WINDOW_KEY, DEFAULT_WINDOW, MIN_WINDOW, MAX_WINDOW)
        isolate = _int_setting(ISOLATE_FAILURES_KEY, DEFAULT_ISOLATE_FAILURES, 1, window)
        warn = _int_setting(WARN_FAILURES_KEY, DEFAULT_WARN_FAILURES, 1, isolate)
        retry = _float_setting(
            RETRY_SECONDS_KEY, DEFAULT_RETRY_SECONDS, MIN_RETRY_SECONDS, MAX_RETRY_SECONDS
        )
        return cls(window=window, warn_failures=warn, isolate_failures=isolate, retry_seconds=retry)


def _status_of(error: BaseException) -> Optional[int]:
    status = getattr(error, "status_code", None)
    if isinstance(status, bool) or status is None:
        return None
    try:
        return int(status)
    except (TypeError, ValueError):
        return None


def classify_failure(error: BaseException) -> str:
    """Sort a failed attempt into DETERMINISTIC, RUNTIME or IGNORED."""
    status = _status_of(error)
    if status is None:
        return RUNTIME
    if status in _DETERMINISTIC_STATUSES:
        return DETERMINISTIC
    if status in _REQUEST_SHAPED_STATUSES:
        return IGNORED
    if status == 429:
        try:
            from src import llm_retry

            if llm_retry.classify_status(status, str(getattr(error, "detail", "") or "")) == llm_retry.QUOTA:
                return DETERMINISTIC
        except Exception:
            pass
    return RUNTIME


def _error_class(error: BaseException) -> str:
    status = _status_of(error)
    name = type(error).__name__
    return f"{name} (HTTP {status})" if status is not None else name


def _route_base(url: str) -> str:
    """Scheme, host and path only: never userinfo, query or fragment."""
    try:
        s = urlsplit(url or "")
    except ValueError:
        return ""
    if not s.scheme or not s.hostname:
        return ""
    host = s.hostname
    if s.port:
        host = f"{host}:{s.port}"
    return f"{s.scheme}://{host}{s.path}".rstrip("/")


@dataclass
class _Record:
    owner: str
    url: str
    model: str
    outcomes: Deque[bool] = field(default_factory=deque)  # True = failure
    state: str = HEALTHY
    reason: str = ""
    last_error_class: str = ""
    last_failure_at: Optional[float] = None
    last_success_at: Optional[float] = None
    retry_at: Optional[float] = None
    changed_at: Optional[float] = None
    notified_rank: int = 0  # highest state already notified in this episode


Notifier = Callable[[str, str, str, str, str], None]


class UtilityModelHealth:
    """Thread-safe health registry. ``clock`` and ``thresholds`` are injectable."""

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        thresholds: Optional[Callable[[], Thresholds]] = None,
        notifier: Optional[Notifier] = None,
    ):
        self._clock = clock
        self._wall_clock = wall_clock
        self._thresholds = thresholds or Thresholds.from_settings
        self._notifier = notifier
        self._lock = threading.Lock()
        self._records: Dict[Tuple[str, str, str], _Record] = {}

    @staticmethod
    def _key(owner: Optional[str], url: str, model: str) -> Tuple[str, str, str]:
        return (owner or "", _route_base(url) or (url or ""), model or "")

    def reset(self) -> None:
        with self._lock:
            self._records.clear()

    # -- outcomes ---------------------------------------------------------

    def record_success(self, owner: Optional[str], url: str, model: str) -> None:
        self._record(owner, url, model, None)

    def record_failure(self, owner: Optional[str], url: str, model: str, error: BaseException) -> None:
        self._record(owner, url, model, error)

    def _record(self, owner, url, model, error) -> None:
        if not url or not model:
            return
        kind = classify_failure(error) if error is not None else None
        if kind == IGNORED:
            return
        limits = self._thresholds()
        now = self._clock()
        key = self._key(owner, url, model)
        with self._lock:
            rec = self._records.get(key)
            if rec is None:
                rec = _Record(owner=key[0], url=key[1], model=key[2])
                self._records[key] = rec
            previous = rec.state
            if kind is None:
                rec.last_success_at = now
                if rec.state == ISOLATED:
                    # The retry call worked: start a fresh window.
                    rec.outcomes.clear()
                rec.outcomes.append(False)
                rec.retry_at = None
            else:
                rec.last_failure_at = now
                rec.last_error_class = _error_class(error)
                rec.outcomes.append(True)
            while len(rec.outcomes) > limits.window:
                rec.outcomes.popleft()
            failures = sum(rec.outcomes)

            if kind == DETERMINISTIC:
                new_state, reason = ISOLATED, f"deterministic failure: {rec.last_error_class}"
            elif kind == RUNTIME and (rec.state == ISOLATED or failures >= limits.isolate_failures):
                new_state = ISOLATED
                reason = (
                    f"failed again on retry: {rec.last_error_class}"
                    if rec.state == ISOLATED
                    else f"{failures} failures in the last {len(rec.outcomes)} calls"
                )
            elif failures >= limits.warn_failures:
                new_state = DEGRADED
                reason = f"{failures} failures in the last {len(rec.outcomes)} calls"
            else:
                new_state, reason = HEALTHY, ""
            rec.state, rec.reason = new_state, reason
            if new_state == ISOLATED and kind is not None:
                rec.retry_at = now + limits.retry_seconds
            notify = False
            if new_state != previous:
                rec.changed_at = now
                if new_state == HEALTHY:
                    rec.notified_rank = 0
                elif _RANK[new_state] > rec.notified_rank:
                    rec.notified_rank = _RANK[new_state]
                    notify = True
            snapshot = (rec.owner, rec.url, rec.model, new_state, reason)
        if new_state != previous:
            self._announce(previous, *snapshot, notify=notify, retry_seconds=limits.retry_seconds)

    def _announce(self, previous, owner, url, model, state, reason, *, notify, retry_seconds) -> None:
        if _RANK[state] > _RANK[previous]:
            extra = f"; tried last for {retry_seconds:.0f}s" if state == ISOLATED else ""
            logger.warning(
                "[utility-health] %s @ %s %s -> %s (%s)%s",
                model, url, previous, state, reason, extra,
            )
        else:
            logger.info("[utility-health] %s @ %s %s -> %s", model, url, previous, state)
        if notify and self._notifier is not None:
            try:
                self._notifier(owner, url, model, state, reason)
            except Exception:
                logger.debug("[utility-health] notification failed", exc_info=True)

    # -- ordering ---------------------------------------------------------

    def is_isolated(self, owner: Optional[str], url: str, model: str) -> bool:
        """True while the route is isolated and its retry time has not come."""
        now = self._clock()
        with self._lock:
            rec = self._records.get(self._key(owner, url, model))
            return bool(
                rec and rec.state == ISOLATED and rec.retry_at is not None and now < rec.retry_at
            )

    def order(self, owner: Optional[str], candidates: Sequence) -> List:
        """Stable reorder: isolated routes (before their retry time) go last."""
        cands = list(candidates)
        if not self._records:
            return cands
        ready, held = [], []
        for cand in cands:
            try:
                url, model = cand[0], cand[1]
            except (TypeError, IndexError):
                ready.append(cand)
                continue
            (held if self.is_isolated(owner, url, model) else ready).append(cand)
        return ready + held

    # -- read-only view ---------------------------------------------------

    def snapshot(self, owner: Optional[str] = None) -> List[dict]:
        """Current records, newest change first. ``owner`` filters when given."""
        now = self._clock()
        wall_now = self._wall_clock()

        def _wall(ts):
            return None if ts is None else round(wall_now - (now - ts), 3)

        with self._lock:
            rows = [
                {
                    "owner": rec.owner,
                    "endpoint": rec.url,
                    "model": rec.model,
                    "state": rec.state,
                    "reason": rec.reason,
                    "last_error_class": rec.last_error_class,
                    "failures_in_window": sum(rec.outcomes),
                    "calls_in_window": len(rec.outcomes),
                    "last_failure_at": _wall(rec.last_failure_at),
                    "last_success_at": _wall(rec.last_success_at),
                    "changed_at": _wall(rec.changed_at),
                    "retry_at": _wall(rec.retry_at) if rec.state == ISOLATED else None,
                    "tried_last": bool(
                        rec.state == ISOLATED and rec.retry_at is not None and now < rec.retry_at
                    ),
                }
                for rec in self._records.values()
                if owner is None or rec.owner == (owner or "")
            ]
        rows.sort(key=lambda r: r["changed_at"] or 0, reverse=True)
        return rows


def _notify_owner(owner: str, url: str, model: str, state: str, reason: str) -> None:
    """Queue one in-app notification through the task scheduler's queue."""
    from src.event_bus import get_task_scheduler

    scheduler = get_task_scheduler()
    if scheduler is None:
        return
    host = urlsplit(url).hostname or url
    if state == ISOLATED:
        title = f"Utility model unavailable: {model}"
        body = (
            f"{model} on {host} is failing ({reason}). Background jobs such as titles, "
            "summaries and translations try other models first for now. Check the "
            "endpoint in Settings > Models."
        )
    else:
        title = f"Utility model unreliable: {model}"
        body = (
            f"{model} on {host} keeps failing ({reason}). Background jobs such as "
            "titles and summaries may be slow or missing."
        )
    task_id = "utility-health-" + hashlib.sha256(f"{url}|{model}".encode()).hexdigest()[:12]
    scheduler.add_notification(
        task_name=title, status="error", task_id=task_id, owner=owner or None, body=body
    )


health = UtilityModelHealth(notifier=_notify_owner)

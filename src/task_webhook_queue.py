"""Per-task queue for inbound webhook triggers.

Before this queue a webhook that arrived while its task was running got a
409 and the event was lost. Now the trigger waits in a small in-memory queue
and starts when the current run finishes.

Rules:

* Dedupe: a trigger whose key (delivery-id header, else a hash of the body)
  was already accepted for the same task within the debounce window is
  collapsed into the earlier one. A window of 0 turns dedupe off.
* Cap: at most ``task_webhook_queue_max`` triggers wait per task. On overflow
  the oldest waiting trigger is dropped and logged. A cap of 0 turns queueing
  off, which restores the old 409 answer.
* The queue lives in process memory. A restart forgets waiting triggers, the
  same as it forgets in-flight runs.

The caller (``TaskScheduler``) holds its executing lock around ``offer`` and
``pop_next`` so "is it running?" and "enqueue" are one step.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from typing import Callable, Deque, Dict, Optional

logger = logging.getLogger(__name__)

QUEUE_MAX_KEY = "task_webhook_queue_max"
DEFAULT_QUEUE_MAX = 10
MAX_QUEUE_MAX = 100

DEBOUNCE_KEY = "task_webhook_debounce_seconds"
DEFAULT_DEBOUNCE_SECONDS = 30.0
MAX_DEBOUNCE_SECONDS = 3600.0

# Security guards (fixed): how much of a webhook body is read for the dedupe
# hash, how long a delivery-id header may be, and how many recent keys one
# task remembers, so a flood of distinct payloads cannot grow memory.
MAX_BODY_BYTES = 256 * 1024
MAX_DELIVERY_ID_CHARS = 200
MAX_RECENT_KEYS_PER_TASK = 256

# Delivery-id headers sent by common webhook senders, checked in this order.
DELIVERY_ID_HEADERS = (
    "x-github-delivery",
    "x-gitlab-event-uuid",
    "x-gitea-delivery",
    "x-gogs-delivery",
    "x-delivery-id",
    "x-webhook-id",
    "idempotency-key",
)

STARTED = "started"
QUEUED = "queued"
DUPLICATE = "duplicate"
BUSY = "busy"  # task is running and queueing is off (cap 0)


def _setting(key: str, default):
    try:
        from src.settings import get_setting

        return get_setting(key, default)
    except Exception:
        return default


def _clamped_number(key: str, default: float, lo: float, hi: float) -> float:
    raw = _setting(key, default)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return float(default)
    if value != value:  # NaN
        return float(default)
    return max(lo, min(value, hi))


def queue_max() -> int:
    return int(_clamped_number(QUEUE_MAX_KEY, DEFAULT_QUEUE_MAX, 0, MAX_QUEUE_MAX))


def debounce_seconds() -> float:
    return _clamped_number(DEBOUNCE_KEY, DEFAULT_DEBOUNCE_SECONDS, 0.0, MAX_DEBOUNCE_SECONDS)


def dedupe_key(headers, body: bytes) -> str:
    """Delivery-id header when the sender gives one, else a hash of the body.

    ``headers`` is any case-insensitive mapping with ``get`` (Starlette's
    ``Headers``) or a plain dict with lower-case keys."""
    for name in DELIVERY_ID_HEADERS:
        value = headers.get(name) if headers is not None else None
        if value:
            value = str(value).strip()[:MAX_DELIVERY_ID_CHARS]
            if value:
                return f"id:{name}:{value}"
    digest = hashlib.sha256(body[:MAX_BODY_BYTES] if body else b"").hexdigest()
    return f"sha256:{digest}"


@dataclass(frozen=True)
class WebhookOffer:
    status: str          # STARTED | QUEUED | DUPLICATE | BUSY
    position: int = 0    # 1-based place in the queue when QUEUED (or a queued duplicate)
    dropped: int = 0     # how many older triggers the cap pushed out


@dataclass
class _Entry:
    key: str
    enqueued_at: float


class WebhookTriggerQueue:
    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        max_queued: Optional[Callable[[], int]] = None,
        debounce: Optional[Callable[[], float]] = None,
    ):
        self._clock = clock
        self._max_queued = max_queued or queue_max
        self._debounce = debounce or debounce_seconds
        self._queues: Dict[str, Deque[_Entry]] = {}
        self._recent: Dict[str, "OrderedDict[str, float]"] = {}
        self._lock = threading.RLock()

    def _prune_recent(self, task_id: str, now: float, window: float) -> "OrderedDict[str, float]":
        recent = self._recent.get(task_id)
        if recent is None:
            recent = OrderedDict()
            self._recent[task_id] = recent
        while recent:
            _key, seen_at = next(iter(recent.items()))
            if now - seen_at < window:
                break
            recent.popitem(last=False)
        return recent

    def offer(self, task_id: str, key: str, *, busy: bool) -> WebhookOffer:
        """Decide what to do with one trigger. Does not start anything."""
        with self._lock:
            now = self._clock()
            window = self._debounce()
            queue = self._queues.get(task_id)

            if window > 0:
                recent = self._prune_recent(task_id, now, window)
                if key in recent:
                    position = 0
                    if queue:
                        for idx, entry in enumerate(queue):
                            if entry.key == key:
                                position = idx + 1
                                break
                    return WebhookOffer(DUPLICATE, position=position)

            if busy:
                cap = self._max_queued()
                if cap <= 0:
                    return WebhookOffer(BUSY)
                if queue is None:
                    queue = deque()
                    self._queues[task_id] = queue
                queue.append(_Entry(key=key, enqueued_at=now))
                dropped = 0
                while len(queue) > cap:
                    old = queue.popleft()
                    dropped += 1
                    logger.warning(
                        "Webhook queue for task %s is full (cap %d); dropped oldest trigger %s",
                        task_id, cap, old.key[:80],
                    )
                result = WebhookOffer(QUEUED, position=len(queue), dropped=dropped)
            else:
                result = WebhookOffer(STARTED)

            if window > 0:
                recent = self._recent[task_id]
                recent[key] = now
                recent.move_to_end(key)
                while len(recent) > MAX_RECENT_KEYS_PER_TASK:
                    recent.popitem(last=False)
            return result

    def pop_next(self, task_id: str) -> Optional[_Entry]:
        with self._lock:
            queue = self._queues.get(task_id)
            if not queue:
                self._queues.pop(task_id, None)
                return None
            entry = queue.popleft()
            if not queue:
                self._queues.pop(task_id, None)
            return entry

    def clear(self, task_id: str) -> int:
        """Forget waiting triggers for a task (user pressed Stop)."""
        with self._lock:
            queue = self._queues.pop(task_id, None)
            return len(queue) if queue else 0

    def pending(self, task_id: str) -> int:
        with self._lock:
            queue = self._queues.get(task_id)
            return len(queue) if queue else 0

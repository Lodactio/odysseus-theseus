"""How many pieces of work one mailbox may have running at once.

Each piece holds a mail thread and usually one connection. Without a limit, a
mailbox whose provider stopped answering would end up holding every mail
thread, and nobody else's mail would load. Work over the limit waits here, on
the event loop, before it takes a thread.
"""
from __future__ import annotations

import asyncio
import threading
from collections import deque
from concurrent.futures import Future
from contextlib import contextmanager
from typing import Callable, Hashable


class Slots:
    """Places per key, given out in the order they were asked for."""

    def __init__(self, limit: Callable[[], int]):
        self._limit = limit
        self._running: dict[Hashable, int] = {}
        self._waiting: dict[Hashable, deque[Future]] = {}
        self._lock = threading.Lock()

    def running(self, key: Hashable) -> int:
        with self._lock:
            return self._running.get(key, 0)

    def _ask(self, key: Hashable) -> Future:
        place: Future = Future()
        with self._lock:
            self._waiting.setdefault(key, deque()).append(place)
        self._give_out(key)
        return place

    def _give_out(self, key: Hashable) -> None:
        limit = self._limit()
        given = []
        with self._lock:
            queue = self._waiting.get(key)
            while queue and self._running.get(key, 0) < limit:
                place = queue.popleft()
                if place.set_running_or_notify_cancel():
                    self._running[key] = self._running.get(key, 0) + 1
                    given.append(place)
            if not queue:
                self._waiting.pop(key, None)
        # Outside the lock: this wakes the waiting code.
        for place in given:
            place.set_result(None)

    def release(self, key: Hashable) -> None:
        with self._lock:
            left = self._running.get(key, 0) - 1
            if left > 0:
                self._running[key] = left
            else:
                self._running.pop(key, None)
        self._give_out(key)

    async def wait(self, key: Hashable) -> None:
        """Take a place without blocking the event loop."""
        place = self._ask(key)
        try:
            await asyncio.wrap_future(place)
        except asyncio.CancelledError:
            if not place.cancel():
                self.release(key)  # Given just as the caller went away.
            raise

    @contextmanager
    def hold(self, key: Hashable):
        """Take a place, blocking this thread. Never call it while holding a
        place that the holders of ``key`` could be waiting for."""
        self._ask(key).result()
        try:
            yield
        finally:
            self.release(key)

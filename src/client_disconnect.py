"""Stop work when the browser that asked for it goes away."""

from __future__ import annotations

import asyncio
from typing import Coroutine, Optional, TypeVar

from fastapi import Request

T = TypeVar("T")


async def _gone(request: Request) -> None:
    # Listening is needed: behind this app's middleware,
    # ``request.is_disconnected()`` never turns true.
    while (await request.receive())["type"] != "http.disconnect":
        pass


async def unless_disconnected(request: Request, work: Coroutine[object, object, T]) -> Optional[T]:
    """The result of ``work``, or None when the client left first.

    ``work`` is then cancelled. Read the body of the request before you call
    this, because it reads what the client sends next.
    """
    task = asyncio.ensure_future(work)
    gone = asyncio.ensure_future(_gone(request))
    try:
        await asyncio.wait({task, gone}, return_when=asyncio.FIRST_COMPLETED)
        if task.done() or gone.exception() is not None:
            return await task
        return None
    finally:
        for left in (task, gone):
            left.cancel()
        await asyncio.gather(task, gone, return_exceptions=True)

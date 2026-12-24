"""Wait for another server without blocking the event loop.

Theseus serves every request from one event loop. A blocking call made
directly in an ``async`` function (a model server, a search engine, a speech
API) stops all of them until it returns. Wrap such a call:

    text = await provider_wait(stt_service.transcribe, audio)

New code that talks to a provider should use ``httpx.AsyncClient`` instead;
this is for synchronous functions that are also called from worker threads.

The threads are anyio's, the same ones FastAPI uses for ``def`` routes, but
provider waits have their own allowance (``provider_wait_threads``). They do
not take slots from ``def`` routes or from ``asyncio.to_thread``, whose default
pool can be as small as five threads: a provider that hangs must not use up the
threads that local work needs.

A thread helps with waiting, not with long computation in pure Python.
"""
from __future__ import annotations

from functools import partial
from typing import Any, Callable, TypeVar

import anyio.to_thread
from anyio.lowlevel import RunVar

T = TypeVar("T")

SETTING = "provider_wait_threads"
RANGE = (1, 1000)

# One allowance per event loop.
_limiter: RunVar[anyio.CapacityLimiter] = RunVar("provider_wait_limiter")


def provider_wait_threads() -> int:
    """How many provider calls may wait at the same time; the rest queue."""
    from src.settings import DEFAULT_SETTINGS, get_setting

    default = int(DEFAULT_SETTINGS[SETTING])
    try:
        value = int(get_setting(SETTING, default))
    except Exception:
        return default
    low, high = RANGE
    return max(low, min(value, high))


def _current_limiter() -> anyio.CapacityLimiter:
    threads = provider_wait_threads()
    try:
        limiter = _limiter.get()
    except LookupError:
        limiter = anyio.CapacityLimiter(threads)
        _limiter.set(limiter)
    if limiter.total_tokens != threads:
        limiter.total_tokens = threads
    return limiter


async def provider_wait(call: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """Run the blocking ``call`` in a thread and await its result.

    The call sees the caller's context variables. Cancelling the caller returns
    at once; the abandoned call ends on its own timeout and its result is
    dropped.
    """
    return await anyio.to_thread.run_sync(
        partial(call, *args, **kwargs),
        abandon_on_cancel=True,
        limiter=_current_limiter(),
    )

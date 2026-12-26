"""Where a request is classified when an async caller needs it.

Classification is pure Python, so it holds the interpreter lock: more threads
do not finish it sooner, and each one running it takes time from the event
loop. One worker keeps that to a single competitor however many long messages
arrive at once; they wait their turn.
"""

import asyncio
import contextvars
from concurrent.futures import ThreadPoolExecutor
from functools import partial

_WORKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="request-reading")


async def read_request(func, /, *args, **kwargs):
    """``asyncio.to_thread`` on the one request-reading worker."""
    call = partial(contextvars.copy_context().run, func, *args, **kwargs)
    return await asyncio.get_running_loop().run_in_executor(_WORKER, call)

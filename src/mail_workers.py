"""Threads for blocking mail work, shared by the web app and the agent's tools.

A mail provider that stops answering holds its caller until the connection
times out. On the event loop that would freeze all of Theseus, and on the
default thread pool it could use up the threads other features need, so mail
has a pool of its own. ``mail_worker_threads`` sets its size.

``CACHE_HOOKS`` lets the two sides drop each other's recent lists after a
change without importing each other.
"""

from __future__ import annotations

import asyncio
import contextvars
import functools
import threading
from concurrent.futures import ThreadPoolExecutor

WORKER_THREADS_RANGE = (1, 256)

# "mail_changed" ()                        set by the web app, called after an agent change
# "invalidate_list" (account_id, folder)   set by the agent's tools, called after a web change
# "sent_saved" (owner, account_id, folder, uid, raw)
#                                          set by the web app, called by the scheduled-send poller
CACHE_HOOKS: dict = {"mail_changed": None, "invalidate_list": None, "sent_saved": None}

_pool: ThreadPoolExecutor | None = None
_pool_size = 0
_pool_lock = threading.Lock()


def worker_threads() -> int:
    from src.settings import DEFAULT_SETTINGS, get_setting

    default = DEFAULT_SETTINGS["mail_worker_threads"]
    try:
        value = int(get_setting("mail_worker_threads", default))
    except Exception:
        value = default
    low, high = WORKER_THREADS_RANGE
    return max(low, min(value, high))


def _submit(call):
    """Queue ``call``, on a new pool when the setting has changed. Work already
    on the old pool finishes there."""
    global _pool, _pool_size
    size = worker_threads()
    with _pool_lock:
        if _pool is None or size != _pool_size:
            if _pool is not None:
                _pool.shutdown(wait=False)
            _pool, _pool_size = ThreadPoolExecutor(size, thread_name_prefix="mail"), size
        return _pool.submit(call)


def submit_mail(func, /, *args, context: contextvars.Context | None = None, **kwargs):
    """Start blocking work on a mail thread; returns its Future. ``context``
    is what it runs in, a copy of the caller's by default."""
    context = context or contextvars.copy_context()
    return _submit(functools.partial(context.run, func, *args, **kwargs))


async def run_mail(func, /, *args, **kwargs):
    """Run blocking mail work on a mail thread and return its result.

    Like ``asyncio.to_thread``: context variables are copied, and cancelling
    the caller does not stop work that has started. A mail thread must not
    wait for another ``run_mail`` call, or a full pool would deadlock.

    Work that talks to a mail server goes through ``src.mail.interface``
    instead, which first waits for one of the mailbox's places.
    """
    return await asyncio.wrap_future(submit_mail(func, *args, **kwargs))

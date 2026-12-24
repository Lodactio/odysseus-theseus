"""Lists the mail server answered a moment ago, for every caller together.

A normal page load gets one of these at once. When it is older than
``email_list_cache_seconds`` it is still shown, and a newer one is fetched
behind it.

A list can be under way while a message is read, moved or deleted. It then
describes the mailbox from before that change, so it must not be kept, and
must not write to the saved rows either. Every change moves the *epoch* on,
and work that started in an earlier epoch is only shown, never saved.
"""
from __future__ import annotations

import os
import threading
import time
from contextlib import contextmanager
from typing import NamedTuple, Optional

from src.mail.contract import AccountProblem, ListRequest, MessageList
from src.mail.server.index import Box

SECONDS_RANGE = (0, 3600)
_KEPT = 96


class Key(NamedTuple):
    box: Box
    request: ListRequest


class _Entry(NamedTuple):
    answer: MessageList
    asked: float  # when the mail server was asked, not when it answered


_lock = threading.RLock()
_epoch = 0
_entries: dict[Key, _Entry] = {}
_renewing: set[Key] = set()
_failures: dict[Box, AccountProblem] = {}


def seconds() -> float:
    """How long an answer counts as new. ``EMAIL_LIST_CACHE_TTL_SECONDS`` is
    the older name, from when the agent had lists of its own."""
    from src.settings import DEFAULT_SETTINGS, get_setting

    default = DEFAULT_SETTINGS["email_list_cache_seconds"]
    for value in (os.environ.get("EMAIL_LIST_CACHE_TTL_SECONDS"), get_setting("email_list_cache_seconds", default)):
        try:
            return max(SECONDS_RANGE[0], min(float(value), SECONDS_RANGE[1]))
        except (TypeError, ValueError):
            continue
    return default


def epoch() -> int:
    with _lock:
        return _epoch


@contextmanager
def unless_changed(since: int):
    """Hold off changes, and say whether there was none since ``since``."""
    with _lock:
        yield _epoch == since


@contextmanager
def changing(account: Optional[str] = None, folder: Optional[str] = None):
    """Wrap a change to the saved rows. Ends the recent lists of the account
    and folder it is about, of all of them when not named."""
    global _epoch
    with _lock:
        try:
            yield
        finally:
            _epoch += 1
            drop(account, folder)


def drop(account: Optional[str] = None, folder: Optional[str] = None) -> None:
    with _lock:
        for key in [key for key in _entries if account in (None, key.box.account)
                    and folder in (None, key.request.folder)]:
            del _entries[key]


def get(key: Key) -> tuple[Optional[MessageList], bool]:
    """The last answer, and whether it is still new."""
    limit = seconds()
    with _lock:
        entry = _entries.get(key)
    if entry is None:
        return None, False
    return entry.answer, time.monotonic() - entry.asked < limit


def put(key: Key, answer: MessageList, asked: float) -> None:
    """Keep an answer, unless the mail server was asked again later and that
    answer came first. Call it inside :func:`unless_changed`."""
    with _lock:
        old = _entries.pop(key, None)
        _entries[key] = old if old is not None and old.asked > asked else _Entry(answer, asked)
        while len(_entries) > _KEPT:
            del _entries[next(iter(_entries))]


def begin_renewal(key: Key) -> bool:
    """False when somebody is already fetching a newer answer."""
    with _lock:
        if key in _renewing:
            return False
        _renewing.add(key)
        return True


def end_renewal(key: Key) -> None:
    with _lock:
        _renewing.discard(key)


def note_failure(box: Box, failure: Optional[AccountProblem]) -> None:
    """Remember why the mail server could not be asked, or that it could."""
    with _lock:
        if failure is None:
            _failures.pop(box, None)
        else:
            _failures[box] = failure


def last_failure(box: Box) -> Optional[AccountProblem]:
    with _lock:
        return _failures.get(box)


def clear() -> None:
    """Forget everything, as a restart does. For tests."""
    with changing():
        _failures.clear()
        _renewing.clear()

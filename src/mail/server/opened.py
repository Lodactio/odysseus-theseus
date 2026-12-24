"""Messages that were opened a while ago, for every caller together.

A message does not change once it has arrived, so its copy is as good as the
provider's. It is only forgotten when its UID may mean another message.
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict
from dataclasses import replace
from typing import NamedTuple, Optional

from src.mail.contract import FROM_RECENT, OpenedMessage
from src.mail.server import index
from src.mail.server.index import Box

_KEPT = 256
_SECONDS = 30 * 60


class _Entry(NamedTuple):
    opened: OpenedMessage
    until: float


_lock = threading.Lock()
_entries: "OrderedDict[tuple[Box, str, str], _Entry]" = OrderedDict()
# How many times a folder was renumbered. A message that was fetched before
# must not be saved after, when its UID already names another one.
_generation = 0


def generation() -> int:
    with _lock:
        return _generation


def forget(box: Box, folder: str) -> None:
    """The folder's UIDs mean other messages now. The saved rows are already
    gone (``index.renumbered``)."""
    global _generation
    with _lock:
        _generation += 1
        for key in [key for key in _entries if key[:2] == (box, folder)]:
            del _entries[key]


def get(box: Box, folder: str, uid: str) -> Optional[OpenedMessage]:
    key = (box, folder, uid)
    with _lock:
        entry = _entries.get(key)
        if entry is not None and entry.until > time.monotonic():
            return replace(entry.opened, source=FROM_RECENT)
        since = _generation
    found = index.opened_message(box, folder, uid)
    if found is not None:
        _remember(key, found, since)
    return found


def put(box: Box, opened: OpenedMessage, since: int) -> None:
    """Save a message that was fetched when :func:`generation` was ``since``."""
    message = opened.message
    if not _remember((box, message.folder, message.uid), opened, since):
        return
    index.save_opened(box, opened)
    if opened.attachments is not None:
        index.save_attachments(box, message, opened.attachments)


def _remember(key, opened: OpenedMessage, since: int) -> bool:
    with _lock:
        if _generation != since:
            return False
        _entries.pop(key, None)
        _entries[key] = _Entry(replace(opened, mark_failed=False, problem=None), time.monotonic() + _SECONDS)
        while len(_entries) > _KEPT:
            _entries.popitem(last=False)
        return True


def clear() -> None:
    """Forget what is in memory, as a restart does. For tests."""
    with _lock:
        _entries.clear()

"""Learn which listed items a model actually received.

A chat turn names the memories and library documents behind a reply. Trimming,
compaction and fallback routes can all drop a context message after it was
built, so a message carries what it would add to those lists, and the code that
sends requests reports the messages of each request the model answered.
"""
from __future__ import annotations

from typing import Any, Callable, Iterable, Sequence, Tuple

from src.prompt_security import _escape_guard_markers

_KEY = "carries"


class _Carries(dict):
    """Callbacks riding in a message's metadata, one per listed item.

    An empty dict to anything that serializes the metadata, and the same object
    in every copy of the message, so a rebuilt request still reports here.
    """

    def __init__(self, items: Sequence[Tuple[str, Callable[[], None]]]) -> None:
        super().__init__()
        self.items_carried = list(items)

    def __copy__(self) -> "_Carries":
        return self

    def __deepcopy__(self, memo: dict) -> "_Carries":
        return self


def carry(message: dict, items: Iterable[Tuple[str, Callable[[], None]]]) -> None:
    """``items`` pairs the text each item put in ``message`` with its callback."""
    message["metadata"] = {
        **(message.get("metadata") or {}),
        _KEY: _Carries([(_escape_guard_markers(text), received) for text, received in items]),
    }


def carried_metadata(message: dict) -> dict:
    """The metadata a rebuilt copy of ``message`` needs to still report, if any."""
    carried = (message.get("metadata") or {}).get(_KEY)
    return {_KEY: carried} if isinstance(carried, _Carries) else {}


def _text(content: Any) -> str:
    if isinstance(content, list):
        return "".join(str(part.get("text") or "") for part in content if isinstance(part, dict))
    return str(content or "")


def received(messages: Sequence[Any]) -> None:
    """The model answered a request made of ``messages``.

    An item counts when its text is still there: a truncated message only
    carries what survived.
    """
    for message in messages or ():
        metadata = message.get("metadata") if isinstance(message, dict) else None
        carried = metadata.get(_KEY) if isinstance(metadata, dict) else None
        if not isinstance(carried, _Carries):
            continue
        content = _text(message.get("content"))
        for text, report in carried.items_carried:
            if text in content:
                report()

"""Text views of a chat message for code that reads what was said.

A message's ``content`` is the inference payload. For a turn with an image it
is a list of provider blocks that carries the file as base64, and for a turn
with a document it also holds the extracted document. Code that classifies,
searches or quotes a message must not serialise that payload: use one of the
views here instead.
"""

from __future__ import annotations

import re
from typing import Any

from src.attachment_refs import DATA_URL_RE

# Metadata key holding the text the user typed. It is stored on turns with
# attachments, where ``content`` also contains text that the server added.
REQUEST_TEXT_KEY = "request_text"


def _field(message: Any, name: str) -> Any:
    if isinstance(message, dict):
        return message.get(name)
    return getattr(message, name, None)


def content_text(content: Any) -> str:
    """Return the text of ``content`` without media blocks or inline data URLs."""
    if content is None:
        return ""
    if isinstance(content, (list, tuple)):
        parts = (
            block if isinstance(block, str)
            else block.get("text") if isinstance(block, dict)
            else None
            for block in content
        )
        text = "\n".join(part for part in parts if isinstance(part, str) and part)
    elif isinstance(content, dict):
        text = content.get("text")
        text = text if isinstance(text, str) else ""
    else:
        text = str(content)
    if ";base64," in text:
        text = DATA_URL_RE.sub("", text)
    return text


def request_text(message: Any) -> str:
    """Return what the user asked in a stored message.

    Prefers the typed text recorded on turns with attachments, so an attached
    file's contents are not read as the user's request. Older turns have no
    such record and fall back to the text of the message.
    """
    metadata = _field(message, "metadata")
    if isinstance(metadata, dict):
        typed = metadata.get(REQUEST_TEXT_KEY)
        if isinstance(typed, str):
            return content_text(typed)
    return content_text(_field(message, "content"))


# A line that reads as source code or log output rather than as a sentence.
# Indented list items are left alone: they are how people lay out requests.
_PASTED_LINE = re.compile(
    r"^(?![ \t]*(?:[-*\u2022]|\d+[.)])[ \t])(?:"
    r"(?: {2,}|\t)\S"
    r"|.*(?:[{}\[(;]|\):|=>)[ \t]*$"
    r"|[ \t]*[\])}]"
    r"|(?:def|class|import|const|let|var|function|return|raise|export|async)\b"
    r"|from [\w.]+ import\b"
    r"|(?:#|//|/\*|@\w)"
    r"|[\w.]+(?:\[[^\]]*\])?[ \t]*[-+*/]?=[ \t]"
    r"|[\w.]+\(.*\)[ \t]*$"
    r"|Traceback \(|\d{4}-\d\d-\d\d[ T]\d\d:\d\d"
    r")"
)
# Shorter runs are left in place: a few code-like lines are often the request.
_PASTED_RUN_LINES = 8


_FENCE_LINE = re.compile(r"[ \t]*(```|~~~)")


def _without_long_fences(text: str) -> str:
    """Replace long fenced blocks. One pass, so unclosed fences cost nothing."""
    kept: list[str] = []
    block: list[str] = []
    fence = ""
    for line in text.split("\n"):
        opened = _FENCE_LINE.match(line)
        if not fence:
            if opened:
                fence, block = opened[1], [line]
            else:
                kept.append(line)
            continue
        block.append(line)
        if line.strip() == fence:
            # A short block is often the command to run.
            kept.extend(["[pasted block]"] if len(block) > _PASTED_RUN_LINES + 1 else block)
            fence = ""
    if fence:
        kept.extend(block)
    return "\n".join(kept)


def without_pasted_blocks(text: str) -> str:
    """The message without pasted code and logs, for reading what it asks for.

    Long fenced blocks, and long runs of mostly code-like lines, are material
    the request is about. Their words and paths are not requests of their own. The
    model still receives the whole message.
    """
    text = _without_long_fences(str(text or ""))
    lines = text.split("\n")
    pasted = [bool(_PASTED_LINE.match(line)) for line in lines]
    drop = set()
    start = 0
    while start < len(lines):
        if not pasted[start]:
            start += 1
            continue
        # Extend while code-like lines keep coming; up to two other lines in a
        # row do not end the run, and blank lines do not count.
        end, gap, hits = start, 0, 0
        for index in range(start, len(lines)):
            if pasted[index]:
                end, gap, hits = index, 0, hits + 1
            elif lines[index].strip():
                gap += 1
                if gap > 2:
                    break
        length = sum(1 for line in lines[start:end + 1] if line.strip())
        if length >= _PASTED_RUN_LINES and hits * 5 >= length * 3:
            # A plain line inside the run may be the person speaking between
            # two pastes, so only the code-like lines and the blanks go.
            drop.update(
                index for index in range(start, end + 1)
                if pasted[index] or not lines[index].strip()
            )
        start = end + 1
    if not drop:
        return text
    kept = []
    for index, line in enumerate(lines):
        if index not in drop:
            kept.append(line)
        elif index - 1 not in drop:
            kept.append("[pasted block]")
    return "\n".join(kept)

"""Text views of a chat message for code that reads what was said.

A message's ``content`` is the inference payload. For a turn with an image it
is a list of provider blocks that carries the file as base64, and for a turn
with a document it also holds the extracted document. Code that classifies,
searches or quotes a message must not serialise that payload: use one of the
views here instead.
"""

from __future__ import annotations

import json
from typing import Any, Iterable

from src.attachment_refs import DATA_URL_RE

# Metadata key holding the text the user typed. It is stored on turns with
# attachments, where ``content`` also contains text that the server added.
REQUEST_TEXT_KEY = "request_text"
# Set on a turn where the composer marked pasted text. Its request text is only
# what was not pasted, and reads as "" when that record is missing.
PASTED_KEY = "has_pasted_text"
PASTED_RANGES_KEY = "pasted_ranges"
# Subranges from queue items containing no typed text. They must never be
# restored as short arguments merely because another queue item was typed.
PASTED_BLOCK_RANGES_KEY = "pasted_block_ranges"
# A short one-line paste inside a typed sentence is what that sentence is about,
# such as an address or a file name. A fixed bound, like other security limits.
PASTED_ARGUMENT_CHARS = 200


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


def message_metadata(message: Any) -> dict:
    """Return a message's metadata, whether it is stored as a dict or as JSON."""
    metadata = _field(message, "metadata")
    if isinstance(metadata, str):
        try:
            metadata = json.loads(metadata)
        except ValueError:
            return {}
    return metadata if isinstance(metadata, dict) else {}


def request_text(message: Any) -> str:
    """Return what the user asked in a stored message.

    Prefers the typed text recorded on turns with attachments, so an attached
    file's contents are not read as the user's request. A turn with attachments
    and no such record, stored before it existed or edited since, has no text
    that is known to be typed, so it returns "". Other turns return the text of
    the message.
    """
    metadata = message_metadata(message)
    typed = metadata.get(REQUEST_TEXT_KEY)
    if isinstance(typed, str):
        return content_text(typed)
    if metadata.get("attachments") or metadata.get(PASTED_KEY):
        return ""
    return content_text(_field(message, "content"))


def parse_pasted_ranges(value: Any) -> list[list[int]]:
    """Return the composer's pasted ranges, ordered and merged.

    ``value`` is a JSON list of [start, end] offsets in UTF-16 units, as the
    browser counts them. Anything else reads as no ranges.
    """
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return []
    if not isinstance(value, list):
        return []
    merged: list[list[int]] = []
    for start, end in sorted(
        pair for pair in value
        if isinstance(pair, list) and len(pair) == 2
        and all(type(n) is int for n in pair) and 0 <= pair[0] < pair[1]
    ):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return merged


def shift_pasted_ranges(ranges: list[list[int]], original: Any) -> list[list[int]]:
    """Return ``ranges`` of ``original`` as ranges of ``original.strip()``."""
    if not ranges or not isinstance(original, str):
        return ranges
    text = original.replace("\r\n", "\n")
    lead = text[:len(text) - len(text.lstrip())]
    units = len(lead.encode("utf-16-le", "surrogatepass")) // 2
    return [[max(0, start - units), end - units] for start, end in ranges if end > units]


def typed_text(text: Any, ranges: list[list[int]], blocked_ranges: list[list[int]] | None = None) -> str | None:
    """Return ``text`` without what was pasted into it, or None if nothing was.

    Ranges can only take text away, so a client cannot use them to add to what
    the request says.
    """
    if not ranges or not isinstance(text, str):
        return None
    # The browser counts a line break as one unit and sends it as two.
    units = text.replace("\r\n", "\n").encode("utf-16-le", "surrogatepass")

    def piece(start: int, end: int | None = None) -> str:
        return units[start * 2:None if end is None else end * 2].decode("utf-16-le", "ignore")

    kept: list[str] = []
    pasted: list[tuple[int, str, bool, bool]] = []
    position = 0
    blocks = parse_pasted_ranges(blocked_ranges)
    block_index = 0
    for start, end in ranges:
        if start * 2 >= len(units):
            break
        kept.append(piece(position, start))
        original_line = piece(start, end).strip()
        argument = len(original_line) <= PASTED_ARGUMENT_CHARS and "\n" not in original_line
        # Separate protected portions even when the ordinary parser merged
        # adjacent pastes. Blocked ranges can remove text, never add it.
        while block_index < len(blocks) and blocks[block_index][1] <= start:
            block_index += 1
        cursor, index = start, block_index
        while index < len(blocks) and blocks[index][0] < end:
            blocked_start, blocked_end = blocks[index]
            if cursor < blocked_start:
                pasted.append((len(kept), piece(cursor, blocked_start), False, argument))
                kept.append("\n")
            left, right = max(cursor, blocked_start), min(end, blocked_end)
            if left < right:
                pasted.append((len(kept), piece(left, right), True, argument))
                kept.append("\n")
                cursor = right
            if blocked_end >= end:
                break
            index += 1
        if cursor < end:
            pasted.append((len(kept), piece(cursor, end), False, argument))
            kept.append("\n")
        position = end
    if not pasted:
        return None
    kept.append(piece(position))
    if "".join(kept).strip():
        for index, part, blocked, argument in pasted:
            if not blocked and argument:
                kept[index] = part
    typed = "".join(kept).strip()
    return None if typed == piece(0).strip() else typed


def instruction_text(message: Any) -> str:
    """Return the words of a message that can ask for something.

    As :func:`content_text`, except that pasted text is left out of a turn
    where the composer marked it.
    """
    if message_metadata(message).get(PASTED_KEY):
        return request_text(message)
    return content_text(_field(message, "content"))


def typed_history(history: Iterable | None, *, current: str | None = None) -> list[dict]:
    """Return the user's own requests from a history, oldest first.

    Code that decides what the agent may do reads this, never the stored
    messages: only trusted user turns, and only the text the user typed. A turn
    whose typed text is unknown stays, empty, so a follow-up does not reach past
    it to an older request. ``current`` is the request being answered, whose
    own stored row is kept as it stands.
    """
    rows = []
    for message in history or ():
        metadata = message_metadata(message)
        if (_field(message, "role") != "user" or metadata.get("trusted") is False
                or metadata.get("tool_gate_untrusted")):
            continue
        content = content_text(_field(message, "content"))
        if content != current or metadata.get(PASTED_KEY):
            content = request_text(message)
        rows.append({"role": "user", "content": content})
    return rows

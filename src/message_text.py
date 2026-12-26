"""Text views of a chat message for code that reads what was said.

A message's ``content`` is the inference payload. For a turn with an image it
is a list of provider blocks that carries the file as base64, and for a turn
with a document it also holds the extracted document. Code that classifies,
searches or quotes a message must not serialise that payload: use one of the
views here instead.
"""

from __future__ import annotations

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
    file's contents are not read as the user's request. A turn with attachments
    and no such record, stored before it existed or edited since, has no text
    that is known to be typed, so it returns "". Other turns return the text of
    the message.
    """
    metadata = _field(message, "metadata")
    if isinstance(metadata, dict):
        typed = metadata.get(REQUEST_TEXT_KEY)
        if isinstance(typed, str):
            return content_text(typed)
        if metadata.get("attachments"):
            return ""
    return content_text(_field(message, "content"))

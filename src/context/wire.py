"""Read back what a request body says to the model.

Works on the bytes that were sent, so a manifest describes the request itself
and not what some earlier step meant to send. Understands the four shapes
Theseus sends: OpenAI-style, Anthropic, native Ollama and OpenAI Responses.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from typing import Any, Iterator, Mapping

from src.context.types import (
    InputMeaning, ProviderUsage, WirePart, WireTool,
)

_IMAGE_TYPES = frozenset({"image_url", "input_image", "image"})
_USAGE_DEPTH = 3


def text_bytes(text: str) -> bytes:
    return text.encode("utf-8", errors="surrogatepass")


def digest(text: str) -> str:
    return hashlib.sha256(text_bytes(text)).hexdigest()


def text_tokens(text: str) -> int:
    """The estimate of ``src.model_context.estimate_text_tokens``, without its
    loop over every character."""
    ascii_count = len(text.encode("ascii", errors="ignore"))
    return len(text) - ascii_count + int(ascii_count * 0.3)


@dataclass
class ReadPart:
    """A wire part with its texts, which never leave the recorder."""

    where: str
    role: str
    texts: list[str] = field(default_factory=list)
    call_ids: set[str] = field(default_factory=set)
    images: int = 0
    image_bytes: int = 0

    def report(self) -> WirePart:
        joined = "\n".join(self.texts)
        return WirePart(
            where=self.where, role=self.role, bytes=len(text_bytes(joined)),
            tokens=text_tokens(joined), sha256=digest(joined),
            images=self.images, image_bytes=self.image_bytes,
        )


def _json_text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def image_size(block: Mapping[str, Any]) -> int:
    """Characters of image data or address in one image block."""
    url = block.get("image_url")
    if isinstance(url, Mapping):
        url = url.get("url")
    if isinstance(url, str):
        return len(url)
    source = block.get("source")
    if isinstance(source, Mapping):
        return len(str(source.get("data") or source.get("url") or ""))
    return 0


def _read_content(part: ReadPart, content: Any) -> None:
    if isinstance(content, str):
        if content:
            part.texts.append(content)
        return
    if not isinstance(content, list):
        return
    for block in content:
        if isinstance(block, str):
            part.texts.append(block)
        if not isinstance(block, Mapping):
            continue
        for key in ("tool_use_id", "id"):
            if isinstance(block.get(key), str):
                part.call_ids.add(block[key])
        kind = block.get("type")
        if kind in _IMAGE_TYPES:
            part.images += 1
            part.image_bytes += image_size(block)
        elif kind == "tool_use":
            part.texts.append(_json_text(block.get("input") or {}))
        elif kind == "tool_result":
            _read_content(part, block.get("content"))
        elif isinstance(block.get("text"), str):
            part.texts.append(block["text"])


def read_message(where: str, message: Mapping[str, Any]) -> ReadPart:
    part = ReadPart(where=where, role=str(message.get("role") or message.get("type") or ""))
    _read_content(part, message.get("content"))
    for key in ("reasoning_content", "arguments", "output"):
        if isinstance(message.get(key), str) and message[key]:
            part.texts.append(message[key])
    for key in ("tool_call_id", "call_id"):
        if isinstance(message.get(key), str):
            part.call_ids.add(message[key])
    for call in message.get("tool_calls") or ():
        if not isinstance(call, Mapping):
            continue
        if isinstance(call.get("id"), str):
            part.call_ids.add(call["id"])
        function = call.get("function")
        if isinstance(function, Mapping):
            part.texts.append(_json_text(function.get("arguments") or {}))
    images = message.get("images")
    if isinstance(images, list):
        part.images += len(images)
        part.image_bytes += sum(len(image) for image in images if isinstance(image, str))
    return part


def read_parts(payload: Mapping[str, Any]) -> list[ReadPart]:
    parts = []
    for where in ("instructions", "system"):
        if payload.get(where):
            part = ReadPart(where=where, role="system")
            _read_content(part, payload[where])
            parts.append(part)
    for where in ("messages", "input"):
        entries = payload.get(where)
        if isinstance(entries, str):
            entries = [{"role": "user", "content": entries}]
        for message in entries or ():
            if isinstance(message, Mapping):
                parts.append(read_message(where, message))
    return parts


def read_tools(payload: Mapping[str, Any]) -> list[WireTool]:
    tools = []
    for tool in payload.get("tools") or ():
        if not isinstance(tool, Mapping):
            continue
        function = tool.get("function")
        named = function if isinstance(function, Mapping) else tool
        text = json.dumps(tool, ensure_ascii=False, separators=(",", ":"))
        tools.append(WireTool(
            name=str(named.get("name") or tool.get("type") or ""),
            bytes=len(text_bytes(text)), tokens=text_tokens(text),
        ))
    return tools


def without_images(value: Any) -> Any:
    """A copy with image data replaced by its length."""
    if isinstance(value, Mapping):
        if value.get("type") in _IMAGE_TYPES:
            return {"type": value["type"], "left_out_characters": image_size(value)}
        return {
            key: (
                [{"left_out_characters": len(str(image))} for image in item]
                if key == "images" and isinstance(item, list) else without_images(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [without_images(item) for item in value]
    return value


# ── Usage ────────────────────────────────────────────────────────────────

_MEANINGS = {
    "anthropic": InputMeaning.EXCLUDES_CACHED,
    "openai": InputMeaning.INCLUDES_CACHED,
    # Native Ollama does not document how its count treats a reused prompt.
    "ollama": InputMeaning.UNKNOWN,
}


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _numbers(raw: Mapping[str, Any], prefix: str = "", depth: int = 0) -> Iterator[tuple[str, Any]]:
    for key, value in raw.items():
        name = f"{prefix}{key}"
        if _is_number(value):
            yield name, value
        elif isinstance(value, Mapping) and depth < _USAGE_DEPTH:
            yield from _numbers(value, f"{name}.", depth + 1)


def _first_count(numbers: Mapping[str, Any], *names: str) -> int | None:
    for name in names:
        value = numbers.get(name)
        if value is not None and value >= 0 and value == int(value):
            return int(value)
    return None


def read_usage(raw: Any, api: str) -> ProviderUsage:
    """``raw`` is the provider's own usage object, or None if it sent none."""
    try:
        numbers = dict(_numbers(raw)) if isinstance(raw, Mapping) else {}
        usage = ProviderUsage(
            reported=bool(numbers),
            input_meaning=_MEANINGS.get(api, InputMeaning.UNKNOWN) if numbers else InputMeaning.UNKNOWN,
            input_tokens=_first_count(numbers, "input_tokens", "prompt_tokens", "prompt_eval_count"),
            output_tokens=_first_count(numbers, "output_tokens", "completion_tokens", "eval_count"),
            cache_read_tokens=_first_count(
                numbers, "cache_read_input_tokens", "prompt_tokens_details.cached_tokens",
                "input_tokens_details.cached_tokens", "prompt_cache_hit_tokens"),
            cache_write_tokens=_first_count(
                numbers, "cache_creation_input_tokens", "prompt_tokens_details.cache_write_tokens"),
            raw=numbers,
        )
        json.dumps(numbers, allow_nan=False)
        return usage
    except (ValueError, OverflowError):
        return ProviderUsage(reported=False)

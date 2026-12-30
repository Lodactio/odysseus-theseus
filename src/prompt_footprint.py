"""Per-part size footprint of a model request, for logs and diagnostics.

The footprint names the parts a request is built from (system prompt, preset,
recalled memory, retrieved documents, skills, tool schemas, history, the
current user message, ...) and reports each part's size in UTF-8 bytes and
estimated tokens. It never carries any text, so it is safe to log on every
request: it shows where the prompt budget goes without leaking content.

Assembled requests use their prompt IDs directly. Legacy parts are recognised from the message shape the prompt builders already use:
role, the ``metadata.source`` label that ``untrusted_context_message`` sets,
the agent loop's ``_agent_injected`` markers, and a few fixed prefixes
(compaction summary, date/time context). Unknown labelled context counts as
``other_context`` rather than being guessed into a named part.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Optional

if TYPE_CHECKING:
    from src.prompts import AssembledPayload

logger = logging.getLogger(__name__)

# Part names, in the order a prompt is normally assembled. Logs and snapshots
# keep this order so two footprints read side by side.
PART_ORDER = (
    "system",
    "persona_preset",
    "summary",
    "memory",
    "rag",
    "web",
    "notes",
    "attachments",
    "document",
    "skills",
    "tool_descriptions",
    "runtime",
    "other_context",
    "history",
    "tool_results",
    "current_user",
    "tool_schemas",
)

LOG_SETTING_KEY = "log_prompt_part_sizes"
# Off: the footprint is logged at DEBUG (computed only when DEBUG is enabled).
# On: it is logged at INFO on every request.
DEFAULT_LOG_AT_INFO = False

_DATETIME_PREFIX = "[Context — current date/time"
_SUMMARY_PREFIXES = ("[Conversation summary", "Conversation Summary")

# metadata.source label (lower-case) -> part. Checked with startswith, first
# match wins, so longer/more specific prefixes come first.
_SOURCE_PARTS = (
    ("persona memory", "persona_preset"),
    ("saved memory", "memory"),
    ("retrieved documents", "rag"),
    ("web search results", "web"),
    ("web page", "web"),
    ("prefetched search context", "web"),
    ("research context", "web"),
    ("injected research context", "web"),
    ("selected notes", "notes"),
    ("youtube transcript", "attachments"),
    ("current chat uploaded files", "attachments"),
    ("active editor document", "document"),
    ("document writing style", "document"),
    ("active email", "document"),
    ("email writing style", "document"),
    ("available skills index", "skills"),
    ("skills", "skills"),
    ("mcp tools", "tool_descriptions"),
    ("integrations", "tool_descriptions"),
    ("backend runtime context", "runtime"),
    ("client runtime context", "runtime"),
    ("agents.md", "runtime"),
    ("tool execution results", "tool_results"),
    ("tool visual evidence", "tool_results"),
    ("recent tool context", "tool_results"),
    ("successful ", "tool_results"),
    ("model-generated visual working notes", "tool_results"),
)


def _source_label(message: Dict[str, Any]) -> str:
    metadata = message.get("metadata")
    if not isinstance(metadata, dict) or metadata.get("trusted") is not False:
        return ""
    return str(metadata.get("source") or "").strip().lower()


def _is_direct_user(message: Dict[str, Any]) -> bool:
    if message.get("role") != "user" or message.get("_agent_injected"):
        return False
    if message.get("_harness_control"):
        return False
    if _source_label(message):
        return False
    return not _text_of(message).startswith(_DATETIME_PREFIX)


def _text_of(message: Dict[str, Any]) -> str:
    """Model-visible text of one message (content plus tool-call payloads)."""
    content = message.get("content")
    parts: List[str] = []
    if isinstance(content, str):
        parts.append(content)
    elif isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text") or ""))
    tool_calls = message.get("tool_calls")
    if isinstance(tool_calls, list):
        for call in tool_calls:
            if not isinstance(call, dict):
                continue
            fn = call.get("function") if isinstance(call.get("function"), dict) else call
            args = fn.get("arguments", "")
            parts.append(str(fn.get("name") or "") + (args if isinstance(args, str) else str(args)))
    return "".join(parts)


def _image_count(message: Dict[str, Any]) -> int:
    content = message.get("content")
    if not isinstance(content, list):
        return 0
    return sum(
        1
        for item in content
        if isinstance(item, dict)
        and str(item.get("type") or "").lower() in {"image", "image_url", "input_image"}
    )


def classify_message(
    message: Dict[str, Any],
    *,
    is_current_user: bool = False,
    preset_text: Optional[str] = None,
) -> str:
    """Name the prompt part one message belongs to."""
    role = message.get("role")
    text = _text_of(message)
    if role == "system":
        metadata = message.get("metadata")
        if (isinstance(metadata, dict) and metadata.get("compacted") is True) or text.lstrip().startswith(_SUMMARY_PREFIXES):
            return "summary"
        if preset_text and text == preset_text:
            return "persona_preset"
        return "system"
    if role == "tool":
        return "tool_results"
    label = _source_label(message)
    if label:
        for prefix, part in _SOURCE_PARTS:
            if label.startswith(prefix):
                return part
        return "other_context"
    if role == "user" and text.startswith(_DATETIME_PREFIX):
        return "runtime"
    if is_current_user:
        return "current_user"
    if message.get("_agent_injected") == "context":
        return "other_context"
    return "history"


def _estimate_tokens(text: str) -> int:
    try:
        from src.model_context import estimate_text_tokens

        value = estimate_text_tokens(text)
        if isinstance(value, int):
            return value
    except Exception:
        pass
    return (len(text) * 3) // 10


def prompt_footprint(
    messages: Iterable[Dict[str, Any]] | AssembledPayload,
    tools: Optional[List[Dict[str, Any]]] = None,
    *,
    preset_text: Optional[str] = None,
) -> Dict[str, Dict[str, int]]:
    """Return ``{part: {"messages", "bytes", "tokens"[, "images"]}}``.

    Only parts that are present appear, in ``PART_ORDER``. ``tokens`` uses the
    same rough estimator as context shaping; ``bytes`` is exact UTF-8 size of
    the model-visible text. Image blocks are counted, not sized.
    """
    # Avoid importing the registry on legacy paths, including minimal clients.
    slots = getattr(messages, "slots", None)
    assembled = isinstance(slots, (tuple, list))
    items = [] if assembled else [m for m in (messages or []) if isinstance(m, dict)]
    current_idx = -1
    for idx in range(len(items) - 1, -1, -1):
        if _is_direct_user(items[idx]):
            current_idx = idx
            break
    totals: Dict[str, Dict[str, int]] = {}
    if assembled:
        for slot in slots:
            bucket = totals.setdefault(slot.prompt_id, {"messages": 0, "bytes": 0, "tokens": 0})
            bucket["messages"] += 1
            bucket["bytes"] += len(slot.content.encode("utf-8", "replace"))
            bucket["tokens"] += slot.estimated_tokens
    for idx, message in enumerate(items):
        part = classify_message(
            message,
            is_current_user=(idx == current_idx),
            preset_text=preset_text,
        )
        text = _text_of(message)
        bucket = totals.setdefault(part, {"messages": 0, "bytes": 0, "tokens": 0})
        bucket["messages"] += 1
        bucket["bytes"] += len(text.encode("utf-8", "replace"))
        bucket["tokens"] += _estimate_tokens(text)
        images = _image_count(message)
        if images:
            bucket["images"] = bucket.get("images", 0) + images
    if tools:
        try:
            encoded = json.dumps(tools, ensure_ascii=False, separators=(",", ":"))
        except (TypeError, ValueError):
            encoded = str(tools)
        totals["tool_schemas"] = {
            "messages": len(tools),
            "bytes": len(encoded.encode("utf-8", "replace")),
            "tokens": _estimate_tokens(encoded),
        }
    if assembled:
        return totals
    return {part: totals[part] for part in PART_ORDER if part in totals}


def format_footprint(footprint: Dict[str, Dict[str, int]]) -> str:
    """Compact one-line rendering: ``part=bytes/~tokens`` plus totals."""
    total_bytes = sum(v.get("bytes", 0) for v in footprint.values())
    total_tokens = sum(v.get("tokens", 0) for v in footprint.values())
    fields = [
        f"{part}={values.get('bytes', 0)}B/~{values.get('tokens', 0)}t"
        + (f"/{values['images']}img" if values.get("images") else "")
        for part, values in footprint.items()
    ]
    fields.append(f"total={total_bytes}B/~{total_tokens}t")
    return " ".join(fields)


def _log_at_info() -> bool:
    try:
        from src.settings import get_setting

        raw = get_setting(LOG_SETTING_KEY, DEFAULT_LOG_AT_INFO)
    except Exception:
        return DEFAULT_LOG_AT_INFO
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        return raw.strip().lower() in {"1", "true", "yes", "on"}
    return bool(raw) if raw is not None else DEFAULT_LOG_AT_INFO


def log_prompt_footprint(
    path: str,
    messages: Iterable[Dict[str, Any]] | AssembledPayload,
    tools: Optional[List[Dict[str, Any]]] = None,
    *,
    preset_text: Optional[str] = None,
    log: Optional[logging.Logger] = None,
    **labels: Any,
) -> Optional[Dict[str, Dict[str, int]]]:
    """Log one structured footprint line for a model request; never the text.

    Logged at INFO when the ``log_prompt_part_sizes`` setting is on, else at
    DEBUG. Nothing is computed when the chosen level is disabled. Returns the
    footprint when one was computed. Never raises.
    """
    target = log or logger
    try:
        level = logging.INFO if _log_at_info() else logging.DEBUG
        if not target.isEnabledFor(level):
            return None
        footprint = prompt_footprint(messages, tools, preset_text=preset_text)
        label_text = " ".join(f"{key}={value}" for key, value in labels.items() if value is not None)
        target.log(
            level,
            "[prompt-parts] path=%s %s%s",
            path,
            (label_text + " ") if label_text else "",
            format_footprint(footprint),
        )
        return footprint
    except Exception:
        target.debug("prompt footprint logging failed", exc_info=True)
        return None

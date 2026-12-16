"""
This module intentionally imports NOTHING from the project (except
src.constants which imports nothing from src). Adding a project import here
will reintroduce the circular dependency that this module exists to break.
"""

import json
import re
from contextvars import ContextVar
from typing import Callable, Optional

from src.constants import MAX_OUTPUT_CHARS

# Tool output cap bound for the current agent run (see src/tool_output_limit.py,
# which sets it from the model's context window and the settings).
TOOL_OUTPUT_LIMIT: ContextVar[Optional[int]] = ContextVar("tool_output_chars", default=None)

_mcp_manager = None
_upload_handler = None

# ---------------------------------------------------------------------------
# MCP Manager singleton
# ---------------------------------------------------------------------------

def set_mcp_manager(manager):
    """Set the global MCP manager instance."""
    global _mcp_manager
    _mcp_manager = manager

def get_mcp_manager():
    """Get the global MCP manager instance."""
    return _mcp_manager


# ---------------------------------------------------------------------------
# Shared upload lifecycle handler
# ---------------------------------------------------------------------------

def set_upload_handler(handler):
    """Register the process's UploadHandler without importing app modules."""
    global _upload_handler
    _upload_handler = handler


def get_upload_handler():
    """Return the shared UploadHandler used by route and agent writers."""
    return _upload_handler

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
# Share of the preview kept from the start of a cut result; the rest comes
# from the end, where errors and summaries usually are.
TRUNCATE_HEAD_SHARE = 0.6
# Part of the cap left free for the heading and fences that format_tool_result
# wraps around a result that a tool already cut, so it is not cut twice.
TRUNCATE_WRAPPER_RESERVE_SHARE = 0.05
# Below this many preview characters, keep only the head.
_MIN_HEAD_TAIL_PREVIEW = 400
# A cut edge moves to the nearest line break if one is this close.
_LINE_SNAP_CHARS = 200
# JSON digest (structure preview) of an oversized JSON result.
JSON_DIGEST_MAX_KEYS = 12
JSON_DIGEST_ARRAY_SAMPLES = 2
JSON_DIGEST_STRING_CHARS = 240
JSON_DIGEST_MAX_DEPTH = 4
# Do not parse JSON larger than this just to preview it (security guard).
JSON_DIGEST_MAX_PARSE_CHARS = 8_000_000
_DIGEST_PRIORITY_KEY = re.compile(r"error|fail|status|code|recover|reason|message", re.I)
_RESULT_ID_RE = re.compile(r"\btr_[0-9a-f]{20}\b")
READ_TOOL_NAME = "read_tool_output"

_tool_output_retainer: Optional[Callable[[str], Optional[str]]] = None


def set_tool_output_retainer(retainer: Optional[Callable[[str], Optional[str]]]) -> None:
    """Register the function that keeps a cut result and returns its id.

    src/tool_output_store.py registers itself; this module cannot import it.
    """
    global _tool_output_retainer
    _tool_output_retainer = retainer


def _retain(text: str) -> Optional[str]:
    retainer = _tool_output_retainer
    if retainer is None:
        return None
    try:
        return retainer(text)
    except Exception:
        return None


def _line_of(text: str, index: int) -> int:
    return text.count("\n", 0, index) + 1


def _digest_json(value, depth: int = 0, *, max_keys: int = JSON_DIGEST_MAX_KEYS,
                 samples: int = JSON_DIGEST_ARRAY_SAMPLES,
                 max_depth: int = JSON_DIGEST_MAX_DEPTH):
    """A small copy of ``value`` that shows its shape.

    Objects keep at most ``max_keys`` keys (error/status-like keys first),
    arrays keep ``samples`` items plus a count, long strings are cut and
    report their length, and nesting stops at ``max_depth``.
    """
    if isinstance(value, dict):
        keys = list(value.keys())
        if depth >= max_depth:
            return f"[object with {len(keys)} keys]"
        priority = [k for k in keys if _DIGEST_PRIORITY_KEY.search(str(k))]
        rest = [k for k in keys if k not in priority]
        chosen = priority + rest[:max(0, max_keys - len(priority))]
        out = {str(k): _digest_json(value[k], depth + 1, max_keys=max_keys,
                                    samples=samples, max_depth=max_depth)
               for k in chosen}
        if len(keys) > len(chosen):
            out["..."] = f"{len(keys) - len(chosen)} more keys"
        return out
    if isinstance(value, list):
        if depth >= max_depth:
            return f"[array of {len(value)} items]"
        out = [_digest_json(item, depth + 1, max_keys=max_keys, samples=samples,
                            max_depth=max_depth) for item in value[:samples]]
        if len(value) > samples:
            out.append(f"... {len(value) - samples} more items (array length {len(value)})")
        return out
    if isinstance(value, str) and len(value) > JSON_DIGEST_STRING_CHARS:
        return value[:JSON_DIGEST_STRING_CHARS] + f"... ({len(value)} chars)"
    return value


def json_digest_text(text: str, budget: int) -> Optional[str]:
    """A structure preview of ``text`` if it is JSON and one fits ``budget``."""
    stripped = text.strip()
    if (not stripped or stripped[0] not in "{[" or budget <= 0
            or len(stripped) > JSON_DIGEST_MAX_PARSE_CHARS):
        return None
    try:
        value = json.loads(stripped)
    except (ValueError, RecursionError):
        return None
    if not isinstance(value, (dict, list)):
        return None
    for max_keys, samples, max_depth in (
        (JSON_DIGEST_MAX_KEYS, JSON_DIGEST_ARRAY_SAMPLES, JSON_DIGEST_MAX_DEPTH),
        (6, 1, 3),
        (6, 1, 2),
    ):
        try:
            rendered = json.dumps(
                _digest_json(value, max_keys=max_keys, samples=samples, max_depth=max_depth),
                ensure_ascii=False, indent=1, default=str,
            )
        except (TypeError, ValueError, RecursionError):
            return None
        if len(rendered) <= budget:
            return rendered
    return None


def _cut_note(text: str, result_id: Optional[str], *, shown: str, omitted: str,
              nested_ids: list) -> str:
    lines = text.count("\n") + (0 if text.endswith("\n") else 1)
    note = (f"[tool output truncated: {len(text):,} chars, {lines:,} lines in total; "
            f"{shown}; omitted {omitted}.")
    if nested_ids:
        note += " The omitted part names retained results " + ", ".join(nested_ids) + "."
    if result_id:
        note += (f" Full output retained as result_id {result_id}: call {READ_TOOL_NAME} with "
                 f'{{"result_id": "{result_id}", "offset": <char offset>}} or '
                 f'{{"result_id": "{result_id}", "start_line": <line>, "line_count": <n>}} '
                 "to read the rest.]")
    else:
        note += " The full output was not kept; rerun with narrower output (filter, grep, head/tail) if more is needed.]"
    return note


def _truncate(text: str, limit: Optional[int] = None) -> str:
    """
    Fit text into *limit* characters for the model.

    Text within the limit is returned unchanged. Longer text is kept whole
    by the registered retainer (src/tool_output_store.py) when an agent
    request is active, and replaced by a preview: a structure digest for
    JSON, otherwise the head and the tail, with a note giving the total size,
    what was left out and the result id to read the rest with
    ``read_tool_output``.

    Callers treat the result as text, so always return a string: coerce a
    non-string (None -> "", otherwise str(...)) instead of returning it raw,
    which would just move the crash downstream.
    """
    if limit is None:
        limit = TOOL_OUTPUT_LIMIT.get() or MAX_OUTPUT_CHARS
    if not isinstance(text, str):
        text = "" if text is None else str(text)
    if len(text) <= limit:
        return text

    result_id = _retain(text)
    total = len(text)
    # Size the note with a worst-case id and placeholder numbers.
    probe = _cut_note(text, result_id or ("tr_" + "0" * 20), shown="x" * 120,
                      omitted="x" * 60, nested_ids=[])
    budget = limit - int(limit * TRUNCATE_WRAPPER_RESERVE_SHARE) - len(probe)

    digest = json_digest_text(text, budget) if budget > 0 else None
    if digest is not None:
        note = _cut_note(text, result_id, shown="showing a JSON structure digest (keys, sample items, shortened strings)",
                         omitted="the remaining items and string content",
                         nested_ids=sorted(set(_RESULT_ID_RE.findall(text)) - {result_id}))
        return digest + "\n" + note

    if budget < _MIN_HEAD_TAIL_PREVIEW:
        # Tiny caps (explicit small limits): the head only, as before.
        head_end = min(limit, total)
        omitted_part = text[head_end:]
        note = _cut_note(
            text, result_id,
            shown=f"showing chars 0-{head_end:,} (lines 1-{_line_of(text, head_end):,})",
            omitted=f"chars {head_end:,}-{total:,}",
            nested_ids=sorted(set(_RESULT_ID_RE.findall(omitted_part)) - {result_id}),
        )
        return text[:head_end] + "\n" + note

    head_end = int(budget * TRUNCATE_HEAD_SHARE)
    tail_start = total - (budget - head_end)
    newline = text.rfind("\n", max(0, head_end - _LINE_SNAP_CHARS), head_end)
    if newline > 0:
        head_end = newline + 1
    newline = text.find("\n", tail_start, tail_start + _LINE_SNAP_CHARS)
    if newline != -1 and newline + 1 < total:
        tail_start = newline + 1
    omitted_part = text[head_end:tail_start]
    head_last_line = _line_of(text, max(head_end - 1, 0))
    tail_first_line = _line_of(text, tail_start)
    note = _cut_note(
        text, result_id,
        shown=(f"showing chars 0-{head_end:,} (lines 1-{head_last_line:,}) and "
               f"{tail_start:,}-{total:,} (lines {tail_first_line:,}-{_line_of(text, total):,})"),
        omitted=f"chars {head_end:,}-{tail_start:,} ({len(omitted_part):,} chars)",
        nested_ids=sorted(set(_RESULT_ID_RE.findall(omitted_part)) - {result_id}),
    )
    head = text[:head_end]
    return head + ("" if head.endswith("\n") else "\n") + note + "\n" + text[tail_start:]


def _parse_tool_args(content):
    """Parse a tool-call argument blob.

    Accepts either a JSON string or an already-decoded dict. Unwraps the
    common `{"body": {...}}` envelope that smaller models emit when they
    read tool descriptions like "Body is JSON: {...}" literally and
    pass `body` as a field name rather than treating it as a noun.

    Returns a dict on success, raises ValueError on bad JSON.
    """
    if isinstance(content, str):
        try:
            args = json.loads(content) if content.strip() else {}
            if not isinstance(args, dict):
                args = {}
        except (json.JSONDecodeError, TypeError) as e:
            raise ValueError(str(e))
    elif isinstance(content, dict):
        args = content
    else:
        args = {}
    # Unwrap {"body": {...}} envelope, but only if `body` is the sole key
    # and points at a dict. We don't want to clobber a legitimate `body`
    # field on tools where it's a real arg (e.g. send_email body text).
    if (
        isinstance(args, dict)
        and len(args) == 1
        and "body" in args
        and isinstance(args["body"], dict)
        and "action" in args["body"]  # extra safety: only unwrap if the inner dict looks like a tool call
    ):
        args = args["body"]
    return args

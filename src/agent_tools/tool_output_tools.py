"""``read_tool_output``: page through a tool result that was cut for the model.

A result longer than the tool-output cap reaches the model as head, tail and
a note with a ``result_id`` (see ``src.tool_utils._truncate``); the full text
is kept by ``src.tool_output_store``. This tool returns one page of it, by
character offset or by line range.

Scope: results are looked up only in the active request's owner/chat scope,
so a run can read only the results of its own chat (or of its own request
when it has no chat). Read-only; registered in src/tool_capabilities.py.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, Iterable, List, Optional

from src import tool_output_store
from src.tool_output_limit import tool_output_chars
from src.tool_utils import TRUNCATE_WRAPPER_RESERVE_SHARE

TOOL_NAME = "read_tool_output"
# Room for this tool's own header line and the formatter's wrapping, so a
# page is never cut (and stored) again.
_PAGE_HEADER_RESERVE = 600
_MIN_PAGE_CHARS = 500


def max_page_chars() -> int:
    limit = tool_output_chars()
    return max(_MIN_PAGE_CHARS, limit - int(limit * TRUNCATE_WRAPPER_RESERVE_SHARE) - _PAGE_HEADER_RESERVE)


def _int_arg(args: dict, *names: str):
    for name in names:
        if name in args and args[name] not in (None, ""):
            try:
                return int(args[name])
            except (TypeError, ValueError):
                raise ValueError(f"{name} must be an integer")
    return None


def _parse_args(content: Any) -> dict:
    if isinstance(content, dict):
        return content
    raw = str(content or "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        # Fence form: "<result_id> [offset]"
        parts = raw.split()
        parsed = {"result_id": parts[0]}
        if len(parts) > 1:
            parsed["offset"] = parts[1]
    return parsed if isinstance(parsed, dict) else {}


def _line_starts(text: str) -> list[int]:
    starts = [0]
    index = text.find("\n")
    while index != -1:
        if index + 1 < len(text):
            starts.append(index + 1)
        index = text.find("\n", index + 1)
    return starts


def read_page(args: dict) -> Dict[str, Any]:
    result_id = str(args.get("result_id") or args.get("id") or "").strip()
    if not result_id:
        return {"error": f"{TOOL_NAME}: result_id is required (from a truncated tool output note).",
                "exit_code": 1}
    try:
        offset = _int_arg(args, "offset")
        length = _int_arg(args, "length", "max_chars")
        start_line = _int_arg(args, "start_line", "line")
        line_count = _int_arg(args, "line_count", "lines")
    except ValueError as error:
        return {"error": f"{TOOL_NAME}: {error}", "exit_code": 1}

    stored = tool_output_store.load(result_id)
    if stored is None:
        return {
            "error": (f"{TOOL_NAME}: no retained output '{result_id}' in this chat. Results are kept for "
                      f"{tool_output_store.store_ttl_minutes()} minutes after their last read and only "
                      "for the chat that produced them; rerun the tool if you still need it."),
            "exit_code": 1,
        }
    text = stored.text
    total = len(text)
    page_max = max_page_chars()
    starts = _line_starts(text)
    total_lines = len(starts)

    if start_line is not None:
        first = min(max(start_line, 1), total_lines)
        begin = starts[first - 1]
        if line_count is not None and line_count > 0:
            last = min(first + line_count - 1, total_lines)
            end = starts[last] if last < total_lines else total
        else:
            end = total
        if end - begin > page_max:
            end = begin + page_max
            cut = text.rfind("\n", begin, end)
            if cut > begin:
                end = cut + 1
    else:
        begin = min(max(offset or 0, 0), total)
        size = page_max if length is None or length <= 0 else min(length, page_max)
        end = min(begin + size, total)

    page = text[begin:end]
    from bisect import bisect_right
    first_line = bisect_right(starts, begin)
    last_line = bisect_right(starts, max(end - 1, begin))
    header = (f"[{TOOL_NAME} {result_id}: chars {begin:,}-{end:,} of {total:,} "
              f"(lines {first_line:,}-{last_line:,} of {total_lines:,}).")
    if end < total:
        header += f' More remains: next offset {end} (start_line {last_line + 1}).]'
    else:
        header += " End of output.]"
    return {"output": header + "\n" + page, "exit_code": 0,
            "result_id": result_id, "next_offset": end if end < total else None}


class ReadToolOutputTool:
    async def execute(self, content: str, ctx: dict) -> dict:
        return read_page(_parse_args(content))


# The phrase src.tool_utils._cut_note writes when it kept the full output.
_RETAINED_NOTE_RE = re.compile(r"Full output retained as result_id tr_[0-9a-f]{20}\b")


def _message_texts(message: Any) -> Iterable[str]:
    if not isinstance(message, dict):
        return ()
    content = message.get("content")
    if isinstance(content, str):
        return (content,)
    if isinstance(content, list):
        return tuple(part.get("text") for part in content
                     if isinstance(part, dict) and isinstance(part.get("text"), str))
    return ()


def conversation_has_retained_output(messages: Optional[Iterable[Any]]) -> bool:
    """Whether any message carries a cut-result note with a result id."""
    for message in messages or ():
        for text in _message_texts(message):
            if _RETAINED_NOTE_RE.search(text):
                return True
    return False


def offer_read_tool_output(schemas: Optional[List[dict]], messages: Optional[Iterable[Any]],
                           disabled_tools: Optional[Iterable[str]] = None) -> Optional[List[dict]]:
    """Add the ``read_tool_output`` schema once a result in the chat was cut.

    Tool selection happens per turn, before any output exists, so the tool
    would otherwise rarely be offered when it is needed. Only adds to a
    non-empty native tool list (a route that sends no tools stays without),
    and never when the tool is disabled or already present.
    """
    if not schemas:
        return schemas
    if TOOL_NAME in set(disabled_tools or ()):
        return schemas
    if any((schema.get("function") or {}).get("name", schema.get("name")) == TOOL_NAME
           for schema in schemas):
        return schemas
    if not conversation_has_retained_output(messages):
        return schemas
    from src.tool_schemas import FUNCTION_TOOL_SCHEMAS

    extra = [schema for schema in FUNCTION_TOOL_SCHEMAS
             if (schema.get("function") or {}).get("name") == TOOL_NAME]
    return list(schemas) + extra

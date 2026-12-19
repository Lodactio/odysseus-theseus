"""Anchored and section edits on a note's Markdown body.

The agent tool's `append`, `replace_text` and `section_edit` actions change
part of a note without the model sending the whole body back, and `view`
shows the heading outline these edits address. Pure text functions here; the
write itself (scope, revision tokens, versions, trash, search index) stays in
`src.tools.notes`, on the same path as `update`.

Headings are ATX headings (`#` to `######`, up to three spaces of indent)
outside fenced code. A section is its heading line plus every line up to the
next heading of the same or a higher level (fewer `#`), or the end of the
note. Setext headings (underlined with `===` / `---`) are not addressed.

Stdlib only, like `core.notes_markdown`.
"""

import re
from typing import Dict, List, Optional, Tuple

from core.notes_markdown import _iter_lines_outside_fences, parse_task_lines

_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*$")
_CLOSING_HASHES_RE = re.compile(r"(?:^|[ \t]+)#+$")

SECTION_MODES = ("replace", "append", "delete")


class NoteEditError(ValueError):
    """An edit that cannot be applied; the message is shown to the agent."""


def _heading_text(raw: str) -> str:
    return _CLOSING_HASHES_RE.sub("", (raw or "").strip()).strip()


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip().casefold()


def _newline(content: str) -> str:
    return "\r\n" if "\r\n" in content else "\n"


def _lines(content: str) -> Tuple[List[str], bool]:
    """The body's lines and whether it ended with a newline."""
    text = (content or "").replace("\r\n", "\n")
    trailing = text.endswith("\n")
    lines = text.split("\n")
    if trailing:
        lines.pop()
    return lines, trailing


def _join(lines: List[str], trailing: bool, newline: str) -> str:
    out = newline.join(lines)
    if trailing and lines:
        out += newline
    return out


def outline(content: Optional[str]) -> List[Dict]:
    """The note's headings in order: {level, text, line} with `line` 1-based."""
    out: List[Dict] = []
    for lineno, raw in _iter_lines_outside_fences(content or ""):
        m = _HEADING_RE.match(raw)
        if m:
            out.append({"level": len(m.group(1)), "text": _heading_text(m.group(2) or ""), "line": lineno + 1})
    return out


def format_outline(entries: List[Dict]) -> str:
    return "\n".join(f"  line {e['line']}: {'#' * e['level']} {e['text']}" for e in entries)


def append_text(content: Optional[str], text: str) -> str:
    """`text` after the body, on a new line."""
    body = content or ""
    if not body.strip():
        return text
    return body + text if body.endswith("\n") else body + _newline(body) + text


def replace_text(content: Optional[str], find: str, replace: str, replace_all: bool = False) -> Tuple[str, int]:
    """Replace the exact string `find`; it must occur once unless `replace_all`."""
    body = content or ""
    if not find:
        raise NoteEditError("replace_text needs a non-empty `find` string.")
    count = body.count(find)
    if count == 0:
        raise NoteEditError("The `find` text was not found in the note (0 matches). It must match the stored "
                            "body exactly, including spaces and punctuation; view the note and copy it.")
    if count > 1 and not replace_all:
        raise NoteEditError(f"The `find` text matches {count} times; it must match exactly once. Include more "
                            "surrounding text to make it unique, or set replace_all to true to change every match.")
    return body.replace(find, replace), count


def _find_section(entries: List[Dict], heading: str, level: Optional[int]) -> Tuple[int, Dict]:
    query = (heading or "").strip()
    m = re.match(r"^(#{1,6})[ \t]+(.*)$", query)
    if m:
        # "## Shopping": the hashes name the level when none was given.
        level = level or len(m.group(1))
        query = m.group(2)
    query = _norm(_heading_text(query))
    if not query:
        raise NoteEditError("section_edit needs the `heading` text of the section to change.")
    matches = [(i, e) for i, e in enumerate(entries)
               if _norm(e["text"]) == query and (level is None or e["level"] == level)]
    if not matches:
        known = "; ".join(f"{'#' * e['level']} {e['text']}" for e in entries[:30]) or "none"
        raise NoteEditError(f"No heading '{heading}'{f' at level {level}' if level else ''} in this note. "
                            f"Headings: {known}.")
    if len(matches) > 1:
        where = ", ".join(f"line {e['line']} (level {e['level']})" for _, e in matches)
        raise NoteEditError(f"{len(matches)} headings match '{heading}': {where}. Pass heading_level, or rename "
                            "one heading first with replace_text.")
    return matches[0]


def section_edit(content: Optional[str], heading: str, mode: str, text: str = "",
                 level: Optional[int] = None) -> str:
    """Replace, append to or delete the body of the section under `heading`.

    The heading line itself stays. The section's body ends at the next
    heading of the same or a higher level, so subsections are part of it.
    """
    if mode not in SECTION_MODES:
        raise NoteEditError(f"section_edit mode must be one of: {', '.join(SECTION_MODES)}.")
    body = content or ""
    entries = outline(body)
    index, entry = _find_section(entries, heading, level)
    lines, trailing = _lines(body)
    start = entry["line"]  # first body line (0-based), just after the heading
    end = len(lines)
    for later in entries[index + 1:]:
        if later["level"] <= entry["level"]:
            end = later["line"] - 1
            break
    old = lines[start:end]
    new_text_lines = _lines(text)[0] if text else []
    if mode == "replace":
        new = list(new_text_lines)
    elif mode == "append":
        kept = list(old)
        while kept and not kept[-1].strip():
            kept.pop()
        new = kept + new_text_lines
    else:
        new = []
    if end < len(lines):
        # Keep a blank line before the next heading.
        while new and not new[-1].strip():
            new.pop()
        new.append("")
    return _join(lines[:start] + new + lines[end:], trailing, _newline(body))


def task_lines_kept(before: Optional[str], after: Optional[str]) -> bool:
    """Whether every task line of `before` is still in `after`, in order and unchanged.

    New task lines may be added anywhere; editing, ticking, reordering or
    removing an existing one is left to toggle_item and checklist_items.
    """
    old = [(t["text"], t["done"]) for t in parse_task_lines(before)]
    if not old:
        return True
    pending = iter((t["text"], t["done"]) for t in parse_task_lines(after))
    return all(any(task == candidate for candidate in pending) for task in old)

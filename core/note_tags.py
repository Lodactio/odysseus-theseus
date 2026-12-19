"""Note tags: `Note.label` holds tags separated by whitespace (`work urgent`).

Filters must match one tag, not the whole label string, so a note tagged
`work urgent` is found by `work`. The frontend reads tags the same way
(`frontend/src/features/notes/ui/noteTags.js`, `parseTags`): split on
whitespace and drop leading `#`.
"""
from __future__ import annotations

import re
from typing import List, Optional

from sqlalchemy import func, literal, or_

_LIKE_ESCAPE = "\\"


def normalize_tag(tag: Optional[str]) -> str:
    """The bare tag a filter asks for: trimmed, leading `#` removed."""
    return str(tag or "").strip().lstrip("#").strip()


def parse_tags(label: Optional[str]) -> List[str]:
    """The distinct tags in a label, in order."""
    out: List[str] = []
    for raw in re.split(r"\s+", str(label or "")):
        tag = normalize_tag(raw)
        if tag and tag not in out:
            out.append(tag)
    return out


def has_tag(label: Optional[str], tag: Optional[str]) -> bool:
    """True when `tag` is one of the tags in `label`."""
    wanted = normalize_tag(tag)
    return bool(wanted) and wanted in parse_tags(label)


def _escape_like(value: str) -> str:
    return value.replace(_LIKE_ESCAPE, _LIKE_ESCAPE * 2).replace("%", _LIKE_ESCAPE + "%").replace("_", _LIKE_ESCAPE + "_")


def label_has_tag(column, tag: Optional[str]):
    """SQL condition: `column` (a label column) carries `tag` as a whole tag.

    The label is padded with spaces (tabs and newlines folded to spaces) and
    matched against ` tag ` or ` #tag `, with LIKE wildcards in the tag escaped.
    Returns None for an empty tag, meaning no filter.
    """
    wanted = normalize_tag(tag)
    if not wanted:
        return None
    folded = func.coalesce(column, "")
    for ch in ("\t", "\n", "\r"):
        folded = func.replace(folded, ch, " ")
    padded = literal(" ") + folded + literal(" ")
    esc = _escape_like(wanted)
    return or_(
        padded.like(f"% {esc} %", escape=_LIKE_ESCAPE),
        padded.like(f"% #{esc} %", escape=_LIKE_ESCAPE),
    )


def filter_by_tag(query, column, tag: Optional[str]):
    """`query` narrowed to rows whose label carries `tag`; unchanged for an empty tag."""
    cond = label_has_tag(column, tag)
    return query if cond is None else query.filter(cond)

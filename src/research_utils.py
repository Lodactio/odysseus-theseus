# src/research_utils.py
"""Shared utilities for the deep research system.

Centralizes text cleaning, quality filtering, and other logic
used across deep_research.py, research_handler.py, and visual_report.py.
"""

import re

# ---------------------------------------------------------------------------
# Thinking / reasoning block stripping
# ---------------------------------------------------------------------------

_FENCE_OPEN_RE = re.compile(r'^[ ]{0,3}(`{3,}|~{3,})(.*)$')
_DOUBLED_HEADING_RE = re.compile(r'^([ \t]{0,3}#{1,6})[ \t]+(?:#{1,6}[ \t]+)+')
_THEMATIC_BREAK_RE = re.compile(r'^[ \t]{0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$')
_UNORDERED_LIST_START_RE = re.compile(r'^[ \t]{0,3}[*+-][ \t]+\S')
_ORDERED_INTERRUPT_RE = re.compile(r'^[ \t]{0,3}1[.)][ \t]+\S')
_ANY_LIST_ITEM_RE = re.compile(r'^[ \t]*(?:[*+-]|\d+[.)])[ \t]+\S')
_HEADING_LINE_RE = re.compile(r'^[ \t]{0,3}#{1,6}(?:[ \t]|$)')
_BLOCKQUOTE_LINE_RE = re.compile(r'^[ \t]{0,3}>')
_HTML_TAG_LINE_RE = re.compile(r'^[ \t]{0,3}</?[A-Za-z][^>]*>[ \t]*$')
_INDENTED_LINE_RE = re.compile(r'^(?: {2,}|\t)')


def normalize_report_markdown(text):
    """Normalize common local-LLM markdown defects in research reports.

    Outside CommonMark fenced code blocks (`` ``` `` or ``~~~``):
    1. Collapse duplicated ATX heading prefixes (e.g. ``## ## Title`` -> ``## Title``).
    2. Insert a blank line before unordered lists or ``1.``/``1)`` ordered lists
       that immediately follow a paragraph line, so ``python-markdown`` renders
       them as lists instead of collapsing them into ``<p>``.
    """
    if not isinstance(text, str) or not text:
        return text

    trailing_nl = text.endswith("\n")
    lines = text[:-1].split("\n") if trailing_nl else text.split("\n")

    out = []
    fence_char = None
    fence_len = 0
    in_list = False
    prev_was_fence = False

    for raw_line in lines:
        cr = "\r" if raw_line.endswith("\r") else ""
        line = raw_line[:-1] if cr else raw_line

        if fence_char is not None:
            out.append(raw_line)
            if re.match(rf'^[ ]{{0,3}}{re.escape(fence_char)}{{{fence_len},}}[ \t]*$', line):
                fence_char = None
                fence_len = 0
            in_list = False
            prev_was_fence = True
            continue

        fence_match = _FENCE_OPEN_RE.match(line)
        if fence_match:
            marker, info = fence_match.group(1), fence_match.group(2)
            if marker[0] != "`" or "`" not in info:
                fence_char = marker[0]
                fence_len = len(marker)
                out.append(raw_line)
                in_list = False
                prev_was_fence = True
                continue

        line = _DOUBLED_HEADING_RE.sub(r'\1 ', line)

        if not line.strip():
            in_list = False
            prev_was_fence = False
            out.append(raw_line)
            continue

        is_thematic_break = bool(_THEMATIC_BREAK_RE.match(line))
        if is_thematic_break or _HEADING_LINE_RE.match(line) or _BLOCKQUOTE_LINE_RE.match(line):
            in_list = False
            prev_was_fence = False
            out.append(line + cr)
            continue

        is_list_interrupt = bool(
            _UNORDERED_LIST_START_RE.match(line) or _ORDERED_INTERRUPT_RE.match(line)
        )
        if is_list_interrupt and not in_list and out:
            prev = out[-1].rstrip("\r")
            prev_stripped = prev.strip()
            if (
                prev_stripped
                and not prev_was_fence
                and not _ANY_LIST_ITEM_RE.match(prev)
                and not _INDENTED_LINE_RE.match(prev)
                and not _HEADING_LINE_RE.match(prev)
                and not _BLOCKQUOTE_LINE_RE.match(prev)
                and not _THEMATIC_BREAK_RE.match(prev)
                and not prev_stripped.startswith("|")
                and not _HTML_TAG_LINE_RE.match(prev)
            ):
                out.append("")

        out.append(line + cr)
        if _ANY_LIST_ITEM_RE.match(line):
            in_list = True
        prev_was_fence = False

    return "\n".join(out) + ("\n" if trailing_nl else "")


def strip_thinking(text):
    """Strip thinking / reasoning patterns from LLM output.

    Delegates to `src.text_helpers.strip_think` (single source of truth).
    Kept as an alias here so existing `from src.research_utils import strip_thinking`
    callers don't break. Preserves None passthrough — many callers pass an
    `Optional[str]` LLM result and expect None back when the call failed.
    """
    if text is None:
        return None
    from src.text_helpers import strip_think
    return strip_think(text, prose=False, prompt_echo=True)


# ---------------------------------------------------------------------------
# Source quality filtering
# ---------------------------------------------------------------------------

# Markers indicating extracted content is boilerplate, error text, or empty.
# If any marker is found (case-insensitive), the content is filtered out.
LOW_QUALITY_MARKERS = [
    "insufficient to answer",
    "content is insufficient",
    "no substantive data",
    "does not contain relevant",
    "not relevant to",
    "no relevant information",
    "unable to extract",
    "completely unrelated",
    "only boilerplate",
    "footer text",
    # Phrases (not bare "cookie"/"copyright") so we still catch boilerplate
    # like consent banners and footers without discarding legitimate findings
    # that merely discuss cookies or copyright as their subject.
    "cookie consent",
    "cookie banner",
    "cookie notice",
    "copyright notice",
    "copyright footer",
    "all rights reserved",
    # Common small-model extraction leakage: these are process narration, not
    # evidence from the fetched page.
    "the user wants me to extract",
    "provided source data",
    "i need to create",
    "i will create",
    "generic request",
]

_EXTRACTION_REFUSAL = re.compile(
    r"^(?:(?:(?:i am|i['’]m) )?sorry[\s,–—-]+(?:but\s+)?)?(?:"
    r"i (?:cannot|can['’]t|could not|couldn['’]t) (?:answer (?:this|the) question|"
    r"find (?:any (?:relevant )?(?:information|evidence|details)|anything (?:on|in) (?:this|the) (?:page|source)))"
    r"|nothing (?:on|in) (?:this|the) (?:page|source) (?:answers|addresses)"
    r"|i (?:do not|don['’]t) have (?:enough|sufficient) (?:information|evidence) to answer"
    r"|(?:(?:this|the)(?: provided)?|provided) (?:page|source|text|article)"
    r" does not contain (?:any )?(?:information|evidence|details) (?:about|on|for)"
    r")\b"
)


def is_low_quality(summary: str) -> bool:
    """Check if a finding summary indicates useless or irrelevant content."""
    try:
        if not isinstance(summary, str) or not summary:
            return True
        low = summary.lower().strip()
        if not low or low in {"(no content)", "no content", "(no relevant content)", "n/a"}:
            return True
        return bool(_EXTRACTION_REFUSAL.match(low.lstrip("*_` "))) or any(
            marker in low for marker in LOW_QUALITY_MARKERS
        )
    except Exception:
        return False  # fail open

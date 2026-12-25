"""Email text for a model, without the content a reader never sees.

Marketing and phishing mail hides text from the reader: preheaders kept in a
``display:none`` span, white-on-white paragraphs, zero-size fonts, zero-width
characters and invisible Unicode "tag" characters. A model reading the raw
HTML or a naive tag-strip sees all of it. That wastes tokens and is a prompt
injection channel: an instruction no human can see is still read by the model.

``html_to_text`` turns an email HTML body into plain text with the hidden
parts removed. ``sanitize_text_for_model`` strips invisible characters from
text that is about to go to a model (and converts it first when it is HTML).

The idea and the inline-style checks (display, visibility, zero font size,
the zero-width and bidi character lists, removing comments) are adapted from
Inbox Zero's content sanitizer, apps/web/utils/ai/content-sanitizer.ts,
https://github.com/elie222/inbox-zero, Copyright (c) Inbox Zero authors,
AGPL-3.0. This Python version adds checks for opacity, colour equal to the
background, zero-size boxes with hidden overflow, ``mso-hide``, the ``hidden``
and ``aria-hidden`` attributes, simple ``<style>`` class and id rules,
tracking pixels and Unicode tag characters.
"""
from __future__ import annotations

import logging
import re
from typing import NamedTuple

from bs4 import BeautifulSoup, NavigableString, Tag
from bs4.element import PreformattedString

logger = logging.getLogger(__name__)

# Shown instead of a body that could not be parsed. Its hidden parts can't be
# told from the visible ones, so none of it is passed on.
UNREADABLE_BODY = "[The HTML of this message could not be read, so its text is left out.]"

# Characters that render as nothing. Kept out of text a model reads: they
# waste tokens and can split or smuggle words past filters.
_INVISIBLE_CHARS = (
    "\u00ad"  # soft hyphen (preheader padding)
    "\u034f"  # combining grapheme joiner (preheader padding)
    "\u061c"  # Arabic letter mark
    "\u115f\u1160\u3164\uffa0"  # Hangul fillers
    "\u180e"  # Mongolian vowel separator
    "\u200b\u200c\u200d\u200e\u200f"  # zero-width space/joiners, LRM/RLM
    "\u202a\u202b\u202c\u202d\u202e"  # bidi embeddings and overrides
    "\u2060\u2061\u2062\u2063\u2064"  # word joiner, invisible operators
    "\u2066\u2067\u2068\u2069"  # bidi isolates
    "\ufeff"  # zero-width no-break space / BOM
)
_INVISIBLE_RE = re.compile(f"[{_INVISIBLE_CHARS}\U000e0000-\U000e007f]")
# Display text keeps the zero-width joiner: emoji sequences need it.
_INVISIBLE_DISPLAY_RE = re.compile(f"[{_INVISIBLE_CHARS.replace(chr(0x200d), '')}\U000e0000-\U000e007f]")

# Elements whose content is never body text.
_DROP_TAGS = (
    "head", "title", "style", "script", "noscript", "template", "meta", "link",
    "object", "embed", "iframe", "svg", "canvas", "audio", "video", "map",
)
# Elements that start a new line when rendered.
_BLOCK_TAGS = frozenset((
    "address", "article", "aside", "blockquote", "dd", "div", "dl", "dt",
    "fieldset", "figcaption", "figure", "footer", "form", "h1", "h2", "h3",
    "h4", "h5", "h6", "header", "hr", "li", "main", "nav", "ol", "p", "pre",
    "section", "table", "tr", "ul", "center",
))

_DOCUMENT_RE = re.compile(r"<!doctype|<html[\s>]|<head[\s>]|<body[\s>]", re.I)
_HTML_TAG_RE = re.compile(
    r"<(?:p|div|span|table|td|tr|br|font|a|b|i|img|style|center)\b[^>]*>", re.I,
)
_ZERO_LENGTH_RE = re.compile(r"^-?(?:0+|0*\.0+)(?:[a-z%]+)?$")
# A text size that does not depend on the element around it, other than zero.
_ABSOLUTE_SIZE_RE = re.compile(
    r"(?<![\w.-])(?=[\d.]*[1-9])(?:\d+\.?\d*|\.\d+)(?:px|pt|pc|in|cm|mm|q|rem|vw|vh)\b"
    r"|(?<![\w-])(?:xx?-small|small|medium|large|x{1,3}-large)(?![\w-])", re.I)
_NAMED_TRANSPARENT = {"transparent", "rgba(0,0,0,0)", "hsla(0,0%,0%,0)"}


def _normalize_value(value: str) -> str:
    value = value.strip()
    if value[-9:].lower() == "important" and value[:-9].rstrip().endswith("!"):
        value = value[:-9].rstrip()[:-1]
    return value.strip().strip("'\"").lower()


def _declarations(style: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for declaration in (style or "").split(";"):
        prop, sep, value = declaration.partition(":")
        if not sep:
            continue
        prop = prop.strip().lower()
        if prop:
            out[prop] = _normalize_value(value)
    return out


def _is_zero(value: str) -> bool:
    first = value.split(None, 1)[0] if value else ""
    return bool(_ZERO_LENGTH_RE.match(first))


def _colour(value: str) -> str:
    value = re.sub(r"\s+", "", value or "").lower()
    match = re.fullmatch(r"#([0-9a-f])([0-9a-f])([0-9a-f])", value)
    if match:
        value = "#" + "".join(c * 2 for c in match.groups())
    rgb = re.fullmatch(r"rgba?\((\d+),(\d+),(\d+)(?:,(1|1\.0+))?\)", value)
    if rgb:
        value = "#" + "".join(f"{min(255, int(c.lstrip('0')[:4] or 0)):02x}" for c in rgb.groups()[:3])
    return {"white": "#ffffff", "black": "#000000"}.get(value, value)


def _background(decls: dict[str, str]) -> str:
    if "background-color" in decls:
        return decls["background-color"]
    background = decls.get("background", "")
    # Only a lone colour; a shorthand with an image or gradient is unknown.
    if not background or "url(" in background or "gradient" in background:
        return ""
    return background if " " not in re.sub(r"\([^)]*\)", "", background) else ""


class _Inherited(NamedTuple):
    """What hides text but not a child that sets its own value: newsletter
    layouts put ``font-size:0`` on a wrapper and a real size on what is in it."""
    no_size: bool = False
    invisible: bool = False

    def inside(self, style: str) -> "_Inherited":
        decls = _declarations(style)
        no_size, invisible = self
        # ``font`` holds the line height too, after a slash.
        size = decls.get("font-size") or re.sub(r"/\s*\S+", "", decls.get("font", ""))
        if "font-size" in decls and _is_zero(size):
            no_size = True
        # A relative size of nothing is nothing.
        elif _ABSOLUTE_SIZE_RE.search(size):
            no_size = False
        visibility = decls.get("visibility")
        if visibility in ("hidden", "collapse"):
            invisible = True
        elif visibility == "visible":
            invisible = False
        return _Inherited(no_size, invisible)


def is_hidden_style(style: str) -> bool:
    """True when inline CSS ``style`` hides the element's own text from a reader."""
    return any(_Inherited().inside(style)) or _hides_everything(style)


def _hides_everything(style: str) -> bool:
    """True when nothing inside the element can be seen, whatever it sets."""
    decls = _declarations(style)
    if not decls:
        return False
    if decls.get("display", "").split(None, 1)[:1] == ["none"]:
        return True
    if decls.get("mso-hide") == "all":
        return True
    if "opacity" in decls:
        try:
            if float(decls["opacity"].rstrip("%")) == 0:
                return True
        except ValueError:
            pass
    overflow_hidden = decls.get("overflow") in ("hidden", "clip")
    if overflow_hidden and any(
        _is_zero(decls[prop])
        for prop in ("height", "max-height", "width", "max-width")
        if prop in decls
    ):
        return True
    colour = _colour(decls.get("color", ""))
    if colour:
        if colour in _NAMED_TRANSPARENT:
            return True
        background = _colour(_background(decls))
        if background and background == colour:
            return True
    return False


def _is_tracking_pixel(tag: Tag) -> bool:
    if tag.name != "img":
        return False
    decls = _declarations(tag.get("style", ""))
    for prop in ("width", "height"):
        raw = str(tag.get(prop) or decls.get(prop, "")).strip().lower().removesuffix("px")
        try:
            if raw and float(raw) <= 1:
                return True
        except ValueError:
            continue
    return False


def _hidden_selectors(soup: BeautifulSoup) -> tuple[set[str], set[str]]:
    """Classes and ids that top-level ``<style>`` rules hide.

    Rules inside ``@media`` and other at-rules are skipped: they apply only on
    some screens. Only plain ``.class``, ``tag.class`` and ``#id`` selectors
    are read; anything with a combinator or pseudo-class is ignored.
    """
    classes: set[str] = set()
    ids: set[str] = set()
    for style in soup.find_all("style"):
        css = re.sub(r"/\*.*?\*/", "", style.get_text() or "", flags=re.S)
        depth = 0
        start = 0
        prelude = ""
        for index, char in enumerate(css):
            if char == "{":
                if depth == 0:
                    prelude = css[start:index]
                    start = index + 1
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    body = css[start:index]
                    start = index + 1
                    if "@" not in prelude and "{" not in body and is_hidden_style(body):
                        for selector in prelude.split(","):
                            selector = selector.strip()
                            match = re.fullmatch(r"[a-z0-9]*\.([\w-]+)", selector, re.I)
                            if match:
                                classes.add(match.group(1))
                                continue
                            match = re.fullmatch(r"[a-z0-9]*#([\w-]+)", selector, re.I)
                            if match:
                                ids.add(match.group(1))
                depth = max(depth, 0)
    return classes, ids


def _is_hidden(tag: Tag, hidden_classes: set[str], hidden_ids: set[str]) -> bool:
    attrs = tag.attrs or {}
    if "hidden" in attrs:
        return True
    if str(attrs.get("aria-hidden", "")).strip().lower() == "true":
        return True
    if str(attrs.get("type", "")).lower() == "hidden" and tag.name == "input":
        return True
    if _hides_everything(str(attrs.get("style", ""))):
        return True
    if hidden_classes:
        classes = attrs.get("class") or []
        if isinstance(classes, str):
            classes = classes.split()
        if any(cls in hidden_classes for cls in classes):
            return True
    if hidden_ids and attrs.get("id") in hidden_ids:
        return True
    return _is_tracking_pixel(tag)


def strip_hidden_html(raw_html: str) -> BeautifulSoup:
    """Parse ``raw_html`` and drop every part a reader would not see."""
    soup = BeautifulSoup(raw_html or "", "html.parser")
    hidden_classes, hidden_ids = _hidden_selectors(soup)
    pending: list[tuple[Tag, _Inherited]] = [(soup, _Inherited())]
    while pending:
        node, inherited = pending.pop()
        # What is inside a dropped element goes with it and is not visited.
        for child in list(node.contents):
            if isinstance(child, Tag):
                if child.name in _DROP_TAGS or _is_hidden(child, hidden_classes, hidden_ids):
                    child.extract()
                else:
                    pending.append((child, inherited.inside(str((child.attrs or {}).get("style", "")))))
            # Comments, CDATA, declarations and processing instructions.
            elif isinstance(child, PreformattedString) or any(inherited):
                child.extract()
    return soup


def _render_text(soup: BeautifulSoup) -> str:
    parts: list[str] = []
    # Not recursive: mail can nest tags deeper than Python's recursion limit.
    # Holds what is still to do, last first: a node, or text to add as it is.
    pending: list[tuple[object, bool]] = [(soup, False)]
    while pending:
        node, in_pre = pending.pop()
        if isinstance(node, NavigableString):
            text = str(node)
            parts.append(text if in_pre else re.sub(r"[ \t\r\n\f]+", " ", text))
        elif isinstance(node, str):
            parts.append(node)
        elif isinstance(node, Tag):
            if node.name == "br":
                parts.append("\n")
                continue
            if node.name in _BLOCK_TAGS:
                parts.append("\n")
                pending.append(("\n", False))
            if node.name in ("td", "th"):
                parts.append(" ")
            in_pre = in_pre or node.name == "pre"
            pending.extend((child, in_pre) for child in reversed(node.contents))

    text = "".join(parts)
    text = re.sub(r"(?<![ \t\u00a0])[ \t\u00a0]+\n", "\n", text)
    text = re.sub(r"\n[ \t\u00a0]+", "\n", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def html_to_text(raw_html: str, *, for_model: bool = False) -> str:
    """Plain text of an email HTML body, without hidden content.

    ``for_model`` also strips the zero-width joiner, which display text keeps
    for emoji sequences.
    """
    try:
        text = _render_text(strip_hidden_html(raw_html))
    except Exception:
        logger.warning("An email's HTML body could not be parsed", exc_info=True)
        return UNREADABLE_BODY
    pattern = _INVISIBLE_RE if for_model else _INVISIBLE_DISPLAY_RE
    return pattern.sub("", text)


def strip_invisible_chars(text: str) -> str:
    """``text`` without zero-width, bidi-control and Unicode tag characters."""
    return _INVISIBLE_RE.sub("", text or "")


def looks_like_html(text: str) -> bool:
    """True for an HTML document or fragment, not plain text quoting a tag.

    Plain text mentioning ``<p>`` is left alone: converting it would fold its
    line breaks.
    """
    if not text:
        return False
    if _DOCUMENT_RE.search(text):
        return True
    return text.lstrip().startswith("<") and bool(_HTML_TAG_RE.match(text.lstrip()))


def sanitize_text_for_model(text: str) -> str:
    """Email text ready to send to a model.

    HTML is converted with hidden content removed; plain text loses its
    invisible characters. Use this on every email body, quoted thread or
    attachment excerpt before it goes into a prompt or a tool result.
    """
    if not text:
        return ""
    if looks_like_html(text):
        return html_to_text(text, for_model=True)
    return strip_invisible_chars(text)

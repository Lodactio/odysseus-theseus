"""IMAP SEARCH for non-ASCII terms over plain ``imaplib``.

``imaplib`` encodes command arguments as ASCII, so a search for "Müller"
raised ``UnicodeEncodeError``. RFC 3501 sends such strings as literals after
``CHARSET UTF-8``. ``imaplib`` sends one literal, at the end of the command,
from ``conn.literal``; so each non-ASCII term is searched once per search key
with that literal last, and the results are combined here:

* ASCII terms and extra criteria (dates) go inline in every command, so the
  server still intersects them.
* Gmail (``X-GM-EXT-1``) takes the whole query in one ``X-GM-RAW`` literal.
* A server that refuses UTF-8 (``[BADCHARSET]``) is searched again with the
  terms folded to US-ASCII, as Roundcube does.

The return value has the shape of ``conn.uid("SEARCH", ...)``: ``(status,
[b"uid uid ..."])`` with UIDs in ascending order.
"""

from __future__ import annotations

import imaplib
import unicodedata
from typing import Callable, Iterable, Sequence


def is_ascii(value: str) -> bool:
    return str(value or "").isascii()


def quote(value: str) -> str:
    return '"' + str(value or "").replace("\\", "\\\\").replace('"', '\\"') + '"'


def fold_to_ascii(value: str) -> str:
    """"Müller" -> "Muller"; characters with no ASCII form are dropped."""
    decomposed = unicodedata.normalize("NFKD", str(value or ""))
    return decomposed.encode("ascii", "ignore").decode("ascii").strip()


def _capabilities(conn) -> set[str]:
    caps = getattr(conn, "capabilities", None) or ()
    return {str(c).upper() for c in caps}


def _response_text(data) -> str:
    parts = []
    for item in data or ():
        if isinstance(item, bytes):
            parts.append(item.decode("utf-8", "replace"))
        elif item is not None:
            parts.append(str(item))
    return " ".join(parts)


class _BadCharset(Exception):
    pass


def _literal_search(conn, criteria: Sequence[str], literal: str) -> set[bytes]:
    """``UID SEARCH CHARSET UTF-8 <criteria...> {literal}``."""
    conn.literal = literal.encode("utf-8")
    try:
        status, data = conn.uid("SEARCH", "CHARSET", "UTF-8", *criteria)
    except imaplib.IMAP4.error as exc:
        if "BADCHARSET" in str(exc).upper():
            raise _BadCharset() from exc
        raise
    finally:
        # imaplib clears it once used; clear it on every path regardless.
        conn.literal = None
    if status != "OK":
        if "BADCHARSET" in _response_text(data).upper():
            raise _BadCharset()
        raise imaplib.IMAP4.error(f"SEARCH failed: {_response_text(data)}")
    return {uid for chunk in data or () if isinstance(chunk, bytes) for uid in chunk.split()}


def _as_search_response(uids: Iterable[bytes]):
    ordered = sorted(set(uids), key=lambda u: int(u) if u.isdigit() else 0)
    return "OK", [b" ".join(ordered)]


def search_terms(
    conn,
    terms: Sequence[str],
    *,
    keys: Sequence[str],
    ascii_criteria: Callable[[list[str]], str],
    extra_criteria: Sequence[str] = (),
    gmail_raw: str | None = None,
):
    """UID SEARCH where every term must match at least one of ``keys``.

    ``ascii_criteria(terms)`` builds the caller's usual all-ASCII criteria
    string (including ``extra_criteria``); it is used for ASCII-only queries
    and for the US-ASCII fallback. ``keys`` are the per-term search keys
    (``"FROM"``, ``"HEADER Content-Type"``...) used for non-ASCII terms."""
    terms = [t for t in (str(t or "") for t in terms) if t]
    if all(is_ascii(t) for t in terms):
        return conn.uid("SEARCH", None, ascii_criteria(terms))
    try:
        if gmail_raw and "X-GM-EXT-1" in _capabilities(conn):
            return _as_search_response(
                _literal_search(conn, [*extra_criteria, "X-GM-RAW"], gmail_raw)
            )
        inline = [*extra_criteria]
        ascii_terms = [t for t in terms if is_ascii(t)]
        for term in ascii_terms:
            q = quote(term)
            expr = f"{keys[0]} {q}"
            for key in keys[1:]:
                expr = f"OR ({expr}) ({key} {q})"
            inline.append(f"({expr})")
        result: set[bytes] | None = None
        for term in terms:
            if is_ascii(term):
                continue
            matches: set[bytes] = set()
            for key in keys:
                matches |= _literal_search(conn, [*inline, key], term)
            result = matches if result is None else (result & matches)
            if not result:
                break
        return _as_search_response(result or ())
    except _BadCharset:
        folded = [f for f in (fold_to_ascii(t) for t in terms) if f]
        if not folded:
            return "OK", [b""]
        return conn.uid("SEARCH", None, ascii_criteria(folded))

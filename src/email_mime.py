"""Shared MIME parsing and building for the web email routes and MCP server.

One home for the rules that decide which part of a message is its body, which
parts are attachments (and their indexes), and how an outgoing message is
built. Readers accept messages parsed with either the legacy ``compat32``
policy or ``email.policy.default``; outgoing messages are built with the
standard library's ``EmailMessage`` API so address headers are structured.
"""

from __future__ import annotations

import email
import email.header
import email.utils
import os
import re
import uuid
from email import policy as _policy
from email.headerregistry import Address
from email.message import EmailMessage
from pathlib import Path
from typing import Iterable, Optional

# 7bit keeps every body base64/quoted-printable, so the serialized message is
# pure ASCII: ``smtplib.sendmail`` with a ``str`` and servers without 8BITMIME
# both accept it. Header values are RFC 2047 encoded on output.
OUTBOUND_POLICY = _policy.default.clone(cte_type="7bit")

_NEEDS_QUOTES_RE = re.compile(r'[()<>@,:;".\[\]\\]')  # RFC 5322 "specials"

_FILE_EXT_RE = re.compile(r"\.[A-Za-z0-9]{1,8}$")


def parse(raw: bytes) -> EmailMessage:
    """Parse raw RFC 5322 bytes into a modern ``EmailMessage``."""
    return email.message_from_bytes(raw or b"", policy=_policy.default)


def decode_text_part(part) -> str:
    payload = part.get_payload(decode=True)
    if not payload:
        return ""
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except (LookupError, ValueError):
        # Broken senders can label valid UTF-8 with an unsupported codec.
        return payload.decode("utf-8", errors="replace")


def decode_header(raw) -> str:
    """Decode an RFC 2047 header value to text."""
    if not raw:
        return ""
    try:
        # make_header concatenates per RFC 2047: no spurious space between an
        # encoded-word and adjacent plain text, and the whitespace between two
        # adjacent encoded-words is dropped.
        return str(email.header.make_header(email.header.decode_header(str(raw))))
    except Exception:
        # Malformed header or unknown charset: lossy per-part decode.
        decoded = []
        for data, charset in email.header.decode_header(str(raw)):
            if isinstance(data, bytes):
                try:
                    decoded.append(data.decode(charset or "utf-8", errors="replace"))
                except (LookupError, ValueError):
                    decoded.append(data.decode("utf-8", errors="replace"))
            else:
                decoded.append(data)
        return "".join(decoded)


def decode_addresses(raw) -> str:
    """An address header as text that :func:`address_pairs` can still read. An
    encoded name may hold a comma, which has to be quoted once it is decoded."""
    text = decode_header(raw)
    if "=?" not in str(raw or ""):
        return text
    pairs = address_pairs(str(raw))
    if not pairs or any("=?" in address or "@" not in address for _name, address in pairs):
        return text  # Encoded as a whole, against RFC 2047.
    written = []
    for name, address in pairs:
        name = clean_header_value(decode_header(name))
        if _NEEDS_QUOTES_RE.search(name):
            name = '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'
        written.append(f"{name} <{address}>" if name else address)
    return ", ".join(written)


# ── Body selection ──────────────────────────────────────────────────────────


def _body_leaves(msg, *, into_attached_messages: bool):
    """Leaf parts in document order. Attached messages (``message/*``) are
    their own documents: their parts are not the outer message's body."""
    stack = [msg]
    while stack:
        part = stack.pop()
        maintype = part.get_content_maintype()
        if part.is_multipart():
            if maintype == "message" and part is not msg and not into_attached_messages:
                continue
            children = part.get_payload() or []
            stack.extend(reversed(children))
            continue
        yield part


def _is_attachment(part) -> bool:
    return part.get_content_disposition() == "attachment"


def _body_text_parts(msg, subtype: str, *, into_attached_messages: bool):
    want = f"text/{subtype}"
    for part in _body_leaves(msg, into_attached_messages=into_attached_messages):
        if part.get_content_type() == want and not _is_attachment(part):
            yield part


def _html_to_text(raw_html: str) -> str:
    # Hidden content (preheaders, display:none, white-on-white, comments,
    # <style>/<script>) is dropped: the reader never sees it and a model must
    # not either (src/email_content_sanitizer.py).
    from src.email_content_sanitizer import html_to_text

    return html_to_text(raw_html)


def extract_html(msg) -> Optional[str]:
    """Raw HTML body of ``msg``, ignoring the bodies of attached messages."""
    if not msg.is_multipart():
        if msg.get_content_type() == "text/html":
            return decode_text_part(msg) or None
        return None
    for into in (False, True):
        # Only a message whose sole content is an attached message falls back
        # to that message's HTML, so the reader is not blank.
        for part in _body_text_parts(msg, "html", into_attached_messages=into):
            text = decode_text_part(part)
            if text:
                return text
        if _has_own_body(msg):
            return None
    return None


def _has_own_body(msg) -> bool:
    return any(
        part.get_content_maintype() == "text" and not _is_attachment(part)
        for part in _body_leaves(msg, into_attached_messages=False)
    )


def extract_text(msg) -> str:
    """Plain-text body of ``msg``: every inline text/plain part joined, or the
    first HTML part as text. Attached (forwarded) messages are not the body.

    Some mail programs send a plain part that holds only blank space."""
    if not msg.is_multipart():
        text = decode_text_part(msg)
        if text and msg.get_content_type() == "text/html":
            text = _html_to_text(text)
        return (text or "").strip()
    into = not _has_own_body(msg)
    text_parts = [t for t in (decode_text_part(p) for p in _body_text_parts(msg, "plain", into_attached_messages=into)) if t]
    if any(t.strip() for t in text_parts):
        return "\n".join(text_parts)
    for part in _body_text_parts(msg, "html", into_attached_messages=into):
        raw_html = decode_text_part(part)
        if raw_html:
            return _html_to_text(raw_html).strip()
    return ""


# ── Attachments ─────────────────────────────────────────────────────────────
#
# COMPATIBILITY CONTRACT: the reader, the download/preview/import routes and
# the frontend address attachments by the position returned here, and the
# position is cached in ``email_attachment_metadata_cache``. The order is a
# depth-first walk that lists an attached message (``message/rfc822`` with a
# filename or ``attachment`` disposition) as one file and still lists the
# attachments inside it afterwards. Do not change it without a cache-version
# bump and a frontend migration.


def attachment_parts(msg) -> list:
    """Attachment parts of ``msg``; a part's list position is its index."""
    if not msg.is_multipart():
        return []
    out = []
    for part in msg.walk():
        cd = part.get_content_disposition()
        ct = part.get_content_type()
        is_attached_email = ct == "message/rfc822" and (cd == "attachment" or part.get_filename())
        if part.is_multipart() and not is_attached_email:
            continue
        if ct in ("text/plain", "text/html") and cd != "attachment":
            continue
        out.append(part)
    return out


def attachment_filename(part, index: int) -> str:
    ct = part.get_content_type()
    filename = part.get_filename()
    if filename:
        filename = decode_header(filename)
        if ct == "message/rfc822" and not _FILE_EXT_RE.search(filename):
            filename = f"{filename}.eml"
        return filename
    ext = "eml" if ct == "message/rfc822" else (ct.split("/")[-1] if "/" in ct else "bin")
    return f"attachment_{index}.{ext}"


def attachment_payload(part) -> Optional[bytes]:
    payload = part.get_payload(decode=True)
    if payload is None and part.get_content_type() == "message/rfc822":
        try:
            payload = part.as_bytes()
        except Exception:
            payload = b""
    return payload


def attachment_content_id(part) -> str:
    return str(part.get("Content-ID") or "").strip().strip("<>")


def list_attachments(msg) -> list[dict]:
    out = []
    for idx, part in enumerate(attachment_parts(msg)):
        payload = attachment_payload(part)
        out.append({
            "index": idx,
            "filename": attachment_filename(part, idx),
            "content_type": part.get_content_type(),
            "size": len(payload) if payload is not None else 0,
            "is_inline": part.get_content_disposition() == "inline",
            "content_id": attachment_content_id(part),
        })
    return out


# Smaller pictures in a message are taken for a logo or part of a signature.
SIGNATURE_IMAGE_MAX_BYTES = 30 * 1024


def is_signature_image(filename: str, size: int) -> bool:
    """Whether the reader hides an attachment as part of a signature."""
    name = (filename or "").lower()
    if not re.search(r"\.(png|jpe?g|gif|bmp|svg|webp)$", name):
        return False
    if re.search(r"^image\d{3,}\.(png|jpe?g|gif)$", name):
        return True
    if re.search(r"^(signature|logo|sig|footer|banner)[-_\d]*\.(png|jpe?g|gif|svg)$", name):
        return True
    return 0 < (size or 0) < SIGNATURE_IMAGE_MAX_BYTES


def safe_attachment_name(filename: str) -> str:
    return re.sub(r"[^\w\s\-.]", "_", filename).strip()


def write_attachment(directory, name: str, payload: bytes) -> Path:
    """Save an extracted attachment in ``directory``, creating it, and return
    the file's path. Another request may be sending the same file, so it is
    never rewritten in place."""
    root = os.path.realpath(directory)
    target = os.path.realpath(os.path.join(root, name))
    # Written out here because CodeQL does not follow path_confinement.confine.
    if not target.startswith(os.path.join(root, "")):
        raise ValueError("attachment name escapes its folder")
    path = Path(target)
    try:
        if path.read_bytes() == payload:
            return path
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    # Not the attachment's name plus a suffix: that may be too long.
    temporary = path.with_name(f".{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_bytes(payload)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return path


# ── Outgoing messages ───────────────────────────────────────────────────────


def clean_header_value(value) -> str:
    """Header text with CR/LF unfolded: the modern API refuses line breaks in
    an assigned value (they would inject headers)."""
    if value is None:
        return ""
    return re.sub(r"[\r\n]+[ \t]*", " ", str(value)).strip()


def address_pairs(*fields: str) -> list[tuple[str, str]]:
    """``(display name, address)`` pairs from To/Cc/Bcc strings, parsed with
    the address grammar so a quoted ``"Smith, John"`` stays one entry."""
    raw = [clean_header_value(f) for f in fields if f]
    return [(name, addr) for name, addr in email.utils.getaddresses(raw) if addr]


def envelope_recipients(*fields: str) -> list[str]:
    """Bare SMTP envelope addresses from To/Cc/Bcc strings, so a quoted
    ``"Smith, John" <john@corp.example>`` is one recipient. Stray commas
    around a field are ignored. Raises ``ValueError`` for a field that names
    no readable address, rather than sending to only some of the recipients.

    A local mail server may know users without a domain, but not next to full
    addresses: there it is part of an unquoted name (``Smith, John <...>``)."""
    out: list[str] = []
    for value in fields:
        text = clean_header_value(value).strip(", \t")
        if not text:
            continue
        found = [addr for _name, addr in address_pairs(text)]
        if not found:
            raise ValueError(f"No valid email address in recipients: {text}")
        out.extend(found)
    if any("@" in address for address in out):
        for address in out:
            if "@" not in address:
                raise ValueError(f"\"{address}\" is not a complete email address. If it is part of a name with a "
                                 "comma, put the name in quotes: \"Smith, John\" <john@example.com>")
    return out


def address_header_value(value: str):
    """A To/Cc/Bcc string as ``Address`` objects, so a non-ASCII display name
    is encoded on its own and the address stays readable to servers. Input
    the parser cannot turn into addresses is returned unchanged."""
    raw = clean_header_value(value)
    pairs = email.utils.getaddresses([raw])
    addrs = []
    for name, addr in pairs:
        if not addr:
            continue
        try:
            addrs.append(Address(display_name=name or "", addr_spec=addr))
        except (ValueError, IndexError, TypeError):
            return raw
    return addrs or raw


def build_outbound(
    *,
    from_header,
    to: str = "",
    cc: str = "",
    bcc: str = "",
    subject: str = "",
    date: str | None = None,
    text: str = "",
    html_body: str | None = None,
    attachments: Iterable[tuple[str, bytes, str]] = (),
) -> EmailMessage:
    """Build an outgoing message.

    ``text`` becomes text/plain; with ``html_body`` the body is
    multipart/alternative. ``attachments`` are ``(filename, data, mime type)``
    and wrap the body in multipart/mixed. ``from_header`` is a header string or
    an ``(display name, address)`` pair."""
    msg = EmailMessage(policy=OUTBOUND_POLICY)
    if isinstance(from_header, tuple):
        name, addr = (clean_header_value(v) for v in from_header)
        try:
            msg["From"] = Address(display_name=name, addr_spec=addr) if name else addr
        except (ValueError, IndexError, TypeError):
            msg["From"] = addr
    else:
        msg["From"] = address_header_value(from_header)
    if to:
        msg["To"] = address_header_value(to)
    if cc:
        msg["Cc"] = address_header_value(cc)
    if bcc:
        msg["Bcc"] = address_header_value(bcc)
    msg["Subject"] = clean_header_value(subject)
    if date:
        msg["Date"] = date
    msg.set_content(text or "", subtype="plain", charset="utf-8")
    if html_body is not None:
        msg.add_alternative(html_body, subtype="html", charset="utf-8")
    for filename, data, ctype in attachments or ():
        maintype, _, subtype = (ctype or "application/octet-stream").partition("/")
        msg.add_attachment(
            data,
            maintype=maintype or "application",
            subtype=subtype or "octet-stream",
            filename=filename,
        )
    return msg


def message_id_for(from_address) -> str:
    """A Message-ID whose domain is the sender's own.

    Some receiving providers accept SMTP delivery but silently discard mail
    whose Message-ID carries a local-only domain (``odysseus.local``, or the
    host name ``make_msgid()`` falls back to). Without a usable domain in the
    address, the standard library default is used."""
    addr = email.utils.parseaddr(clean_header_value(from_address))[1]
    domain = addr.rsplit("@", 1)[-1].strip() if "@" in addr else ""
    if domain and not re.fullmatch(r"[A-Za-z0-9.\-\[\]:]+", domain):
        # Non-ASCII (IDN) or otherwise odd domains: punycode, or the default.
        try:
            domain = domain.encode("idna").decode("ascii")
        except UnicodeError:
            domain = ""
    return email.utils.make_msgid(domain=domain or None)

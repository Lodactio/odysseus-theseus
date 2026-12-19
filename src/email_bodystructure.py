"""Fetch only the MIME parts a request needs, using IMAP ``BODYSTRUCTURE``.

Idea from Roundcube (``rcube_message`` / ``rcube_imap_generic``, GPL-3.0+)
and Mailspring-Sync (GPL-3.0): fetch the structure first, then
``BODY.PEEK[<section>]`` per part. See
docs/theseus/research/2026-12-19-oss-email.md, recommendation 8.

The server's ``BODYSTRUCTURE`` gives the tree shape and section numbers
(RFC 3501 §6.4.5). Which part is a body and which is an attachment, and in
what order attachments are numbered, is still decided by
``src.email_mime`` (the compatibility contract the reader, downloads and the
attachment metadata cache rely on). To make that decision from the same
input as a full parse, the MIME header of every part is fetched
(``BODY.PEEK[n.MIME]``, ``BODY.PEEK[n.HEADER]`` for attached messages) and
parsed with Python's ``email`` package, then a *pruned* copy of the message
is assembled: the real headers and multipart boundaries, with the content of
only the wanted parts. Parsing that copy gives the same part tree, types,
dispositions, filenames and attachment indexes as parsing the whole message,
so the existing extract/attachment code runs on it unchanged.

Anything this module cannot map with certainty (the server's tree disagrees
with Python's view of the headers, ``message/*`` other than ``rfc822``,
``multipart/digest``, an encoded attached message, a missing section,
too many parts) raises :class:`Unsupported`; callers then fetch the whole
message as before.
"""

from __future__ import annotations

import email
import re
from dataclasses import dataclass, field

# Security guard: total bytes of body parts fetched to display one message in
# the reader, independent of the model and hardware. A larger body is cut at
# this size and the reader response says so (``body_truncated``).
READER_BODY_MAX_BYTES = 4 * 1024 * 1024
# Security guard: most MIME parts mapped for one message; beyond it the
# caller fetches the whole message instead.
MAX_PARTS = 500

_TEXT_BODY_TYPES = ("text/plain", "text/html")
_IDENTITY_ENCODINGS = ("7bit", "8bit", "binary", "")


class Unsupported(Exception):
    """The structure cannot be mapped with certainty; fetch the whole message."""


@dataclass(eq=False)
class Node:
    section: str
    """Section whose content is this entity's body ("" for a message whose
    top level is multipart)."""
    header_ref: str
    """Section of this entity's header: ``HEADER``, ``n.MIME`` or ``n.HEADER``."""
    mime_type: str
    size: int | None = None
    encoding: str = ""
    children: list["Node"] = field(default_factory=list)
    inner: "Node | None" = None
    """The encapsulated message of a ``message/rfc822`` part."""
    multipart: bool = False
    in_attached_message: bool = False
    header: bytes = b""
    parsed: email.message.Message | None = None

    def walk(self):
        """Pre-order, the same order as ``email.message.Message.walk``."""
        yield self
        for child in self.children:
            yield from child.walk()
        if self.inner is not None:
            yield from self.inner.walk()


def _text(value) -> str:
    if isinstance(value, bytes):
        return value.decode("ascii", "replace")
    return "" if value is None else str(value)


def _is_seq(value) -> bool:
    return isinstance(value, (tuple, list))


def parse_structure(bodystructure) -> Node:
    """The part tree of an IMAPClient ``BODYSTRUCTURE`` value."""
    count = [0]
    root = _parse(bodystructure, base="", header_ref="HEADER", message_top=True, inside=False, count=count)
    if root.mime_type.startswith("message/"):
        raise Unsupported("top-level message/* entity")
    return root


def _parse(bs, *, base: str, header_ref: str, message_top: bool, inside: bool, count: list) -> Node:
    count[0] += 1
    if count[0] > MAX_PARTS:
        raise Unsupported("too many parts")
    if not _is_seq(bs) or not bs:
        raise Unsupported("malformed BODYSTRUCTURE")
    if _is_seq(bs[0]):
        # Multipart: IMAPClient nests the parts in one list at the top level
        # and leaves them as leading tuples inside an encapsulated message.
        if isinstance(bs[0], list):
            parts, rest = list(bs[0]), list(bs[1:])
        else:
            split = next((i for i, item in enumerate(bs) if not _is_seq(item)), len(bs))
            parts, rest = list(bs[:split]), list(bs[split:])
        if not parts or not rest:
            raise Unsupported("multipart without parts or subtype")
        subtype = _text(rest[0]).lower()
        node = Node(section=base, header_ref=header_ref, mime_type=f"multipart/{subtype}",
                    multipart=True, in_attached_message=inside)
        for number, part in enumerate(parts, start=1):
            path = f"{base}.{number}" if base else str(number)
            node.children.append(_parse(part, base=path, header_ref=f"{path}.MIME",
                                         message_top=False, inside=inside, count=count))
        return node
    if len(bs) < 7:
        raise Unsupported("short single-part BODYSTRUCTURE")
    mime_type = f"{_text(bs[0]).lower()}/{_text(bs[1]).lower()}"
    section = (f"{base}.1" if base else "1") if message_top else base
    size = bs[6] if isinstance(bs[6], int) else None
    node = Node(section=section, header_ref=header_ref, mime_type=mime_type, size=size,
                encoding=_text(bs[5]).lower(), in_attached_message=inside)
    if mime_type == "message/rfc822":
        if len(bs) < 9:
            raise Unsupported("message/rfc822 without its structure")
        node.inner = _parse(bs[8], base=section, header_ref=f"{section}.HEADER",
                            message_top=True, inside=True, count=count)
    return node


def header_refs(root: Node) -> list[str]:
    return [node.header_ref for node in root.walk()]


def bind_headers(root: Node, headers: dict[str, bytes]) -> None:
    """Attach every part's fetched MIME header, parsed by Python, and check
    that Python and the server see the same tree."""
    for node in root.walk():
        raw = headers.get(node.header_ref.upper())
        if raw is None:
            raise Unsupported(f"missing header {node.header_ref}")
        node.header = _normalise_header(raw)
        parsed = email.message_from_bytes(node.header)
        node.parsed = parsed
        python_type = parsed.get_content_type()
        if python_type != node.mime_type:
            raise Unsupported(f"{node.header_ref}: server says {node.mime_type}, header says {python_type}")
        if python_type == "multipart/digest":
            raise Unsupported("multipart/digest changes default part types")
        if node.multipart and not parsed.get_boundary():
            raise Unsupported("multipart without boundary")
        if python_type.startswith("message/") and python_type != "message/rfc822":
            raise Unsupported(f"{python_type} is parsed specially")
        if python_type == "message/rfc822" and node.encoding not in _IDENTITY_ENCODINGS:
            raise Unsupported("encoded message/rfc822")


def _normalise_header(raw: bytes) -> bytes:
    if not raw.strip():
        return b"\r\n"
    if raw.endswith(b"\r\n\r\n") or raw.endswith(b"\n\n"):
        return raw
    return raw.rstrip(b"\r\n") + b"\r\n\r\n"


def _disposition(node: Node):
    return node.parsed.get_content_disposition() if node.parsed is not None else None


def attachment_nodes(root: Node) -> list[Node]:
    """The parts ``src.email_mime.attachment_parts`` returns, same order."""
    if not (root.multipart or root.inner is not None):
        return []
    out = []
    for node in root.walk():
        ct = node.mime_type
        cd = _disposition(node)
        is_attached_email = ct == "message/rfc822" and (cd == "attachment" or bool(node.parsed.get_filename()))
        if (node.multipart or node.inner is not None) and not is_attached_email:
            continue
        if ct in _TEXT_BODY_TYPES and cd != "attachment":
            continue
        out.append(node)
    return out


def _leaves(root: Node, *, into_attached_messages: bool):
    """``src.email_mime._body_leaves``: leaves in document order."""
    stack = [root]
    while stack:
        node = stack.pop()
        if node.inner is not None:
            if node is not root and not into_attached_messages:
                continue
            stack.append(node.inner)
            continue
        if node.multipart:
            stack.extend(reversed(node.children))
            continue
        yield node


def display_nodes(root: Node) -> list[Node]:
    """Every part ``extract_text``/``extract_html`` may read for the body."""
    if not root.multipart:
        return [root]
    own = [n for n in _leaves(root, into_attached_messages=False)
           if n.mime_type in _TEXT_BODY_TYPES and _disposition(n) != "attachment"]
    has_own_body = any(
        n.mime_type.startswith("text/") and _disposition(n) != "attachment"
        for n in _leaves(root, into_attached_messages=False)
    )
    if has_own_body:
        return own
    return [n for n in _leaves(root, into_attached_messages=True)
            if n.mime_type in _TEXT_BODY_TYPES and _disposition(n) != "attachment"]


def body_fetch_plan(nodes: list[Node], budget: int | None = None) -> tuple[dict[str, int | None], bool]:
    """``{section: byte limit or None for whole}`` within ``budget``
    (default :data:`READER_BODY_MAX_BYTES`), and whether anything had to be
    cut."""
    plan: dict[str, int | None] = {}
    cut = False
    remaining = max(0, int(READER_BODY_MAX_BYTES if budget is None else budget))
    for node in nodes:
        if node.size is not None and node.size <= remaining:
            plan[node.section] = None
            remaining -= node.size
        elif remaining > 0:
            plan[node.section] = remaining
            remaining = 0
            cut = True
        else:
            cut = True
    return plan, cut


def trim_partial(data: bytes) -> bytes:
    """Cut a partial part at its last line break, so base64 and
    quoted-printable decode whole lines only."""
    pos = data.rfind(b"\n")
    return data[: pos + 1] if pos >= 0 else data


def assemble(root: Node, bodies: dict[str, bytes]) -> bytes:
    """A copy of the message with real headers and boundaries, and the
    content only of the sections in ``bodies`` (``{section: bytes}``). A
    ``message/rfc822`` section in ``bodies`` carries its whole encapsulated
    message."""
    return _entity(root, bodies)


def _entity(node: Node, bodies: dict[str, bytes]) -> bytes:
    return node.header + _body(node, bodies)


def _body(node: Node, bodies: dict[str, bytes]) -> bytes:
    if node.multipart:
        boundary = node.parsed.get_boundary().encode("utf-8", "surrogateescape")
        out = bytearray()
        for child in node.children:
            out += b"--" + boundary + b"\r\n" + _entity(child, bodies) + b"\r\n"
        out += b"--" + boundary + b"--\r\n"
        return bytes(out)
    if node.section in bodies:
        return bodies[node.section]
    if node.inner is not None:
        return _entity(node.inner, bodies)
    return b""


def section_key(key) -> str | None:
    """``b"BODY[1.MIME]"`` or ``b"BODY[2]<0>"`` → ``"1.MIME"`` / ``"2"``."""
    if not isinstance(key, bytes):
        return None
    match = re.match(rb"BODY\[([^\]]*)\]", key.upper())
    return match.group(1).decode("ascii", "replace") if match else None

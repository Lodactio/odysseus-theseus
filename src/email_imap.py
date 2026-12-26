"""The one IMAP layer shared by the web app, the background pollers and the
agent's email MCP server.

Transport: the socket always comes from ``src.url_safety.connect_outbound_tcp``
(the "policy socket"). The mail host is resolved once and only addresses the
outbound policy approved are dialled, so DNS rebinding between check and
connect is impossible. TLS (implicit or STARTTLS) is wrapped on that socket
with a verifying context and ``server_hostname`` set to the configured host.

Protocol: the policy connection is an ``imaplib.IMAP4`` subclass, and
:class:`ImapSession` wraps it in IMAPClient (BSD-3,
https://github.com/mjs/imapclient), which parses FETCH, SELECT, LIST and
SEARCH responses into Python types. IMAPClient keeps the ``imaplib`` object as
``._imap``; :attr:`ImapSession.imap4` exposes it for the connection-test
route, which only opens, authenticates and logs out. Every command site in
the web routes, pollers, helpers and the MCP server goes through
:class:`ImapSession`.

Login and XOAUTH2 run on that ``imaplib`` object exactly as before (same wire
framing, same error text), and a failed connect or login always closes the
socket. The response line limit is per connection: the process-wide
``imaplib._MAXLINE`` is no longer changed. Replies are read through one buffer
(:class:`_BufferedReplies`) that ``read`` and ``readline`` share, because what
``imaplib`` buffers internally differs between Python versions.

Folder names are sent as given (``folder_encode`` is off): the app stores and
passes the server's own wire names, which are already modified UTF-7.
"""

from __future__ import annotations

import imaplib
import smtplib
import os
import re
import socket
import ssl
from typing import Iterable

from imapclient import IMAPClient
from imapclient.exceptions import IMAPClientError

from src.url_safety import connect_outbound_tcp

IMAPS_PORT = 993
# Security guard: bounds memory per IMAP response line, independent of the
# model. Large mailboxes answer ``UID SEARCH ALL`` with one multi-megabyte
# line, which the stdlib's 1 MB default rejects (#2883).
IMAP_MAX_LINE_BYTES = 50_000_000
# Most bytes taken from the socket at once. Not a limit on reply size.
_RECV_BYTES = 65_536

SECURITY_SSL = "ssl"
SECURITY_STARTTLS = "starttls"
SECURITY_PLAIN = "plain"

__all__ = [
    "IMAPS_PORT", "IMAP_MAX_LINE_BYTES", "IMAPClientError",
    "PolicyIMAP4", "PolicyIMAP4_SSL", "ImapSession",
    "mail_private_blocked", "PolicySMTP", "PolicySMTP_SSL", "MailDeliveryUnknown", "default_ssl_context", "security_mode",
    "open_imap4", "authenticate", "connect", "xoauth2_bytes",
]


# ── Policy ───────────────────────────────────────────────────────────────────

def mail_private_blocked(owner: str | None) -> bool:
    """Whether private/loopback/shared mail destinations are denied for *owner*.

    Link-local (cloud metadata), multicast, reserved and unspecified addresses
    are always denied (src/url_safety.py). Private ranges are where a mail
    tester or saved account becomes an internal-network probe, so they are
    only allowed for an admin or in single-user mode (AUTH_ENABLED=false), the
    same principals trusted with host-level tools. Operators of multi-user
    deployments with a LAN mail server opt in with EMAIL_ALLOW_PRIVATE_IPS=true;
    EMAIL_BLOCK_PRIVATE_IPS=true denies private ranges for everyone.
    """
    if os.getenv("EMAIL_BLOCK_PRIVATE_IPS", "").strip().lower() == "true":
        return True
    if os.getenv("EMAIL_ALLOW_PRIVATE_IPS", "").strip().lower() == "true":
        return False
    from src.tool_security import owner_is_admin_or_single_user

    return not owner_is_admin_or_single_user((owner or "").strip() or None)


class MailDeliveryUnknown(smtplib.SMTPServerDisconnected):
    """The connection was lost while the message was handed over, before the
    server answered, so it may or may not have been accepted."""


class _DeliveryOutcomeMixin:
    """Keep what is known about a delivery apart from connection noise."""

    def data(self, msg):
        try:
            return super().data(msg)
        except smtplib.SMTPResponseException:
            raise  # The server refused the message.
        except OSError as exc:
            raise MailDeliveryUnknown(str(exc)) from exc

    def __exit__(self, *args):
        try:
            super().__exit__(*args)
        except smtplib.SMTPException:
            # QUIT was refused. That says nothing about the message, and would
            # report one the server already accepted as failed.
            pass


class PolicySMTP(_DeliveryOutcomeMixin, smtplib.SMTP):
    """SMTP whose socket comes from connect_outbound_tcp (see PolicyIMAP4)."""

    def __init__(self, host="", port=0, *, block_private: bool, **kwargs):
        self._block_private = block_private
        super().__init__(host, port, **kwargs)

    def _get_socket(self, host, port, timeout):
        if timeout is not None and not timeout:
            raise ValueError("Non-blocking socket (timeout=0) is not supported")
        return connect_outbound_tcp(
            host, port, timeout=timeout, block_private=self._block_private,
            source_address=self.source_address,
        )

    def starttls(self, *, context=None):
        if context is None:
            context = default_ssl_context()
        return super().starttls(context=context)


class PolicySMTP_SSL(_DeliveryOutcomeMixin, smtplib.SMTP_SSL):
    """SMTP_SSL over a policy-checked socket; TLS SNI/verification use the hostname."""

    def __init__(self, host="", port=0, *, block_private: bool, **kwargs):
        self._block_private = block_private
        if kwargs.get("context") is None:
            kwargs["context"] = default_ssl_context()
        super().__init__(host, port, **kwargs)

    def _get_socket(self, host, port, timeout):
        sock = PolicySMTP._get_socket(self, host, port, timeout)
        return self.context.wrap_socket(sock, server_hostname=self._host)


def socket_timeout(timeout):
    return socket._GLOBAL_DEFAULT_TIMEOUT if timeout is None else timeout


def default_ssl_context() -> ssl.SSLContext:
    """Return a verifying TLS context (CA chain and hostname checks enabled).

    Python 3.13 added ``VERIFY_X509_STRICT``, which refuses certificates that
    omit extensions RFC 5280 asks for. Home mail servers with a hand-made
    private CA often do, so that one flag is cleared; signatures, expiry, the
    trust anchor and the host name are still checked."""
    context = ssl.create_default_context()
    context.verify_flags &= ~ssl.VERIFY_X509_STRICT
    return context


def security_mode(port, *, starttls: bool, implicit_tls: bool | None = None) -> str:
    """How to secure an IMAP connection.

    STARTTLS on → plain then upgrade. Otherwise implicit TLS when asked for,
    or by default on port 993; any other port is plain (local Dovecot on
    31143 and similar)."""
    if starttls:
        return SECURITY_STARTTLS
    if implicit_tls is None:
        implicit_tls = int(port or 0) == IMAPS_PORT
    return SECURITY_SSL if implicit_tls else SECURITY_PLAIN


# ── Transport ────────────────────────────────────────────────────────────────

class _BufferedReplies:
    """``read`` and ``readline`` for an ``imaplib`` connection, over one buffer.

    ``imaplib`` calls ``readline`` for each reply line and ``read`` for the
    literal (message data) a line announces, so both must take bytes from the
    same buffer. Up to Python 3.13 the stdlib pair shares ``self.file``; since
    3.14 it reads the socket directly and ``self.file`` is unsupported.
    Overriding only ``readline`` therefore loses literals on one or the other.
    Owning both keeps the line limit and works on every version.

    A timeout leaves the bytes received so far in the buffer.
    """

    max_line = IMAP_MAX_LINE_BYTES
    _reply_sock = None
    _reply_buffer = b""

    def _received(self) -> bytearray:
        """The unread bytes of the current socket.

        STARTTLS replaces ``self.sock``. Bytes that arrived before the
        handshake are dropped: anyone on the network could have added them.
        """
        if self._reply_sock is not self.sock:
            self._reply_sock = self.sock
            self._reply_buffer = bytearray()
        return self._reply_buffer

    def _receive_more(self, buffer: bytearray) -> bool:
        """Append what the socket has next; False once the server has closed."""
        chunk = self.sock.recv(_RECV_BYTES)
        buffer += chunk
        return bool(chunk)

    def read(self, size):
        """``size`` bytes, or fewer if the server closes first."""
        buffer = self._received()
        while len(buffer) < size and self._receive_more(buffer):
            pass
        data = bytes(buffer[:size])
        del buffer[:size]
        return data

    def readline(self):
        """One line, at most ``max_line`` bytes; what is left if the server
        closes first."""
        buffer = self._received()
        searched = 0
        while True:
            end = buffer.find(b"\n", searched) + 1
            if (end or len(buffer)) > self.max_line:
                raise self.error("got more than %d bytes" % self.max_line)
            if end:
                break
            searched = len(buffer)
            if not self._receive_more(buffer):
                end = len(buffer)
                break
        line = bytes(buffer[:end])
        del buffer[:end]
        return line


class PolicyIMAP4(_BufferedReplies, imaplib.IMAP4):
    """IMAP4 whose socket comes from connect_outbound_tcp.

    The mail host is resolved once and connected to only at the addresses the
    address policy approved, so DNS rebinding between check and connect is
    impossible. STARTTLS still verifies against ``self.host``.
    """

    def __init__(self, host, port, *, block_private: bool, timeout=None):
        self._block_private = block_private
        super().__init__(host, port, timeout=timeout)

    def _create_socket(self, timeout):
        if timeout is not None and not timeout:
            raise ValueError("Non-blocking socket (timeout=0) is not supported")
        return connect_outbound_tcp(
            self.host, self.port, timeout=socket_timeout(timeout), block_private=self._block_private,
        )

    def starttls(self, ssl_context=None):
        if ssl_context is None:
            ssl_context = default_ssl_context()
        return super().starttls(ssl_context=ssl_context)


class PolicyIMAP4_SSL(_BufferedReplies, imaplib.IMAP4_SSL):
    """IMAP4_SSL over a policy-checked socket; TLS SNI/verification use the hostname."""

    def __init__(self, host, port, *, block_private: bool, timeout=None, ssl_context=None):
        self._block_private = block_private
        if ssl_context is None:
            ssl_context = default_ssl_context()
        super().__init__(host, port, ssl_context=ssl_context, timeout=timeout)

    def _create_socket(self, timeout):
        sock = PolicyIMAP4._create_socket(self, timeout)
        return self.ssl_context.wrap_socket(sock, server_hostname=self.host)


def _close_quietly(conn) -> None:
    try:
        conn.shutdown()
    except Exception:
        pass


def open_imap4(
    host: str,
    port: int,
    *,
    security: str,
    timeout,
    block_private: bool,
    ssl_context: ssl.SSLContext | None = None,
):
    """Open a policy-socket ``imaplib`` connection, not yet logged in.

    ``security`` is one of ``"ssl"``, ``"starttls"`` or ``"plain"`` (see
    :func:`security_mode`). A rejected STARTTLS closes the plain socket
    before the error propagates (#3174)."""
    if security == SECURITY_STARTTLS:
        context = ssl_context if ssl_context is not None else default_ssl_context()
        conn = PolicyIMAP4(host, port, timeout=timeout, block_private=block_private)
        try:
            conn.starttls(ssl_context=context)
        except Exception:
            _close_quietly(conn)
            raise
    elif security == SECURITY_SSL:
        context = ssl_context if ssl_context is not None else default_ssl_context()
        conn = PolicyIMAP4_SSL(
            host, port, timeout=timeout, block_private=block_private, ssl_context=context,
        )
    elif security == SECURITY_PLAIN:
        conn = PolicyIMAP4(host, port, timeout=timeout, block_private=block_private)
    else:
        raise ValueError(f"unknown IMAP security mode {security!r}")
    try:
        conn.sock.settimeout(timeout)
    except Exception:
        pass
    return conn


def xoauth2_bytes(user: str, access_token: str) -> bytes:
    """Raw SASL XOAUTH2 initial response; imaplib base64-encodes it."""
    return f"user={user}\x01auth=Bearer {access_token}\x01\x01".encode()


def authenticate(conn, user: str, *, password: str | None = None, oauth_token: str | None = None):
    """LOGIN, or AUTHENTICATE XOAUTH2 when ``oauth_token`` is given.

    A failed login (an expired token, an app password refused by an MFA
    tenant, #3174) closes the connected socket before the error propagates,
    so a misconfigured account cannot leak a descriptor per retry."""
    try:
        if oauth_token is not None:
            conn.authenticate("XOAUTH2", lambda _challenge: xoauth2_bytes(user, oauth_token))
        else:
            conn.login(user, password)
    except Exception:
        _close_quietly(conn)
        raise
    return conn


# ── Session ──────────────────────────────────────────────────────────────────

class ImapSession(IMAPClient):
    """IMAPClient over an already-open policy connection.

    Every command uses UIDs. Methods named ``try_*`` return ``None`` where the
    old ``imaplib`` code checked for a non-OK status, and still raise on a
    broken connection."""

    def __init__(self, imap4: imaplib.IMAP4, *, timeout):
        self._policy_imap4 = imap4
        super().__init__(
            imap4.host,
            imap4.port,
            ssl=isinstance(imap4, imaplib.IMAP4_SSL),
            timeout=timeout,
        )
        # Keep the server's wire folder names (see module docstring).
        self.folder_encode = False
        # IMAPClient turns on imaplib's debug output; message bodies would go
        # to the log at DEBUG level. Keep imaplib as quiet as before.
        self._imap.debug = 0
        if getattr(imap4, "_tls_established", False):
            self._starttls_done = True

    def _create_IMAP4(self):
        return self._policy_imap4

    @property
    def imap4(self) -> imaplib.IMAP4:
        """The underlying ``imaplib`` connection (for raw call sites)."""
        return self._imap

    # Folders

    def select(self, folder: str, readonly: bool = False) -> dict:
        """SELECT (or EXAMINE when ``readonly``); raises if refused."""
        return self.select_folder(folder, readonly=readonly)

    def try_select(self, folder: str, readonly: bool = False) -> dict | None:
        try:
            return self.select_folder(folder, readonly=readonly)
        except IMAPClientError as exc:
            if isinstance(exc, imaplib.IMAP4.abort):
                raise
            return None

    @staticmethod
    def uidvalidity(select_info: dict | None) -> str | None:
        value = (select_info or {}).get(b"UIDVALIDITY")
        return str(value) if isinstance(value, int) else None

    def folders(self) -> list[tuple[tuple[str, ...], str]]:
        """``[(flags, name)]`` from LIST; empty when LIST fails."""
        try:
            listing = self.list_folders()
        except IMAPClientError as exc:
            if isinstance(exc, imaplib.IMAP4.abort):
                raise
            return []
        out = []
        for flags, _delim, name in listing:
            if isinstance(name, bytes):
                name = name.decode("utf-8", "replace")
            out.append((tuple(_text(f) for f in flags or ()), str(name)))
        return out

    # Search

    def try_search(self, criteria) -> list[int] | None:
        """``UID SEARCH``. A string is sent as written; a list is quoted
        item by item by IMAPClient."""
        try:
            return list(self.search(criteria))
        except IMAPClientError as exc:
            if isinstance(exc, imaplib.IMAP4.abort):
                raise
            return None

    def search_terms(self, terms, **kwargs) -> list[int] | None:
        """Free-text search that handles non-ASCII terms; see
        ``src.email_imap_search.search_terms`` for the arguments."""
        from src.email_imap_search import search_terms

        status, data = search_terms(self._imap, terms, **kwargs)
        if status != "OK":
            return None
        return _uids_from_search_data(data)

    # Fetch

    def try_fetch(self, uids, items: Iterable[str], modifiers=None) -> dict | None:
        """``UID FETCH``; ``{uid: {item: value}}`` or None when refused.
        ``modifiers`` are RFC 4466 fetch modifiers such as
        ``["CHANGEDSINCE 42"]``."""
        uids = _uid_list(uids)
        if not uids:
            return {}
        try:
            return self.fetch(uids, list(items), modifiers=list(modifiers) if modifiers else None)
        except IMAPClientError as exc:
            if isinstance(exc, imaplib.IMAP4.abort):
                raise
            return None

    def flags_for(self, uids) -> dict[int, tuple] | None:
        """``{uid: flags}`` for ``uids`` (sent as one compact UID set)."""
        from src.email_folder_sync import encode_uid_set

        uid_set = encode_uid_set(_uid_int(u) for u in _uid_list(uids) if _uid_int(u) is not None)
        if not uid_set:
            return {}
        found = self.try_fetch([uid_set], ["UID", "FLAGS"])
        return None if found is None else _flags_by_uid(found)

    def flags_changed_since(self, modseq: int, uid_set: str = "1:*") -> dict[int, tuple] | None:
        """``UID FETCH <uid_set> (FLAGS) (CHANGEDSINCE modseq)`` (RFC 7162):
        ``{uid: flags}`` of the messages whose flags changed after
        ``modseq``; None when the server refuses it."""
        found = self.try_fetch([uid_set], ["UID", "FLAGS"], modifiers=[f"CHANGEDSINCE {int(modseq)}"])
        return None if found is None else _flags_by_uid(found)

    def existing_uids(self, uids) -> set[int] | None:
        """Which of ``uids`` exist in the selected folder."""
        found = self.try_fetch(uids, ["UID"])
        return None if found is None else set(found)

    def fetch_headers(self, uids) -> dict[int, bytes] | None:
        found = self.try_fetch(uids, ["RFC822.HEADER"])
        if found is None:
            return None
        return {
            uid: raw for uid, raw in ((uid, _item(data, b"RFC822.HEADER", b"BODY[HEADER]")) for uid, data in found.items())
            if isinstance(raw, bytes)
        }

    def fetch_message(self, uid) -> bytes | None:
        """The whole message (``BODY.PEEK[]``, leaves \\Seen alone); None when
        the fetch is refused or the UID does not exist."""
        return self.message_bytes(self.try_fetch([uid], ["BODY.PEEK[]"]), uid)

    @staticmethod
    def message_bytes(found: dict | None, uid) -> bytes | None:
        """The message body for ``uid`` out of a ``try_fetch`` result."""
        if not found:
            return None
        data = found.get(_uid_int(uid))
        if data is None:
            return None
        raw = _item(data, b"BODY[]", b"RFC822")
        return raw if isinstance(raw, bytes) else None

    def fetch_section(self, uid, item: str) -> bytes | None:
        """One body section of one message, such as
        ``BODY.PEEK[HEADER.FIELDS (FROM)]`` or ``BODY.PEEK[TEXT]<0.800>``;
        None when the fetch is refused or the UID does not exist."""
        return self.section_bytes(self.try_fetch([uid], [item]), uid)

    @staticmethod
    def section_bytes(found: dict | None, uid, prefix: bytes = b"BODY[") -> bytes | None:
        """The first item of ``uid`` whose name starts with ``prefix`` (the
        server answers ``BODY.PEEK[X]`` as ``BODY[X]``), out of a
        ``try_fetch`` result."""
        data = (found or {}).get(_uid_int(uid))
        for key, value in (data or {}).items():
            if isinstance(key, bytes) and key.upper().startswith(prefix) and isinstance(value, bytes):
                return value
        return None

    def fetch_sections(self, uid, sections: dict) -> dict[str, bytes] | None:
        """``BODY.PEEK[<section>]`` for each of ``sections`` (``{section:
        None}`` for the whole section, ``{section: n}`` for its first ``n``
        bytes) of one message, in one ``UID FETCH``. Returns ``{SECTION:
        bytes}`` keyed by the upper-cased section; a section the server sent
        as NIL is left out. None when the fetch is refused."""
        from src.email_bodystructure import section_key

        items = [
            f"BODY.PEEK[{section}]" if limit is None else f"BODY.PEEK[{section}]<0.{int(limit)}>"
            for section, limit in sections.items()
        ]
        if not items:
            return {}
        found = self.try_fetch([uid], items)
        if found is None:
            return None
        out: dict[str, bytes] = {}
        for key, value in (found.get(_uid_int(uid)) or {}).items():
            section = section_key(key)
            if section is not None and isinstance(value, bytes):
                out[section] = value
        return out

    # Flags, copy, move

    def try_store(self, uids, flags, *, add: bool) -> dict | None:
        uids = _uid_list(uids)
        try:
            if add:
                return self.add_flags(uids, flags)
            return self.remove_flags(uids, flags)
        except IMAPClientError as exc:
            if isinstance(exc, imaplib.IMAP4.abort):
                raise
            return None

    def try_copy(self, uids, folder: str) -> bool:
        try:
            self.copy(_uid_list(uids), folder)
            return True
        except IMAPClientError as exc:
            if isinstance(exc, imaplib.IMAP4.abort):
                raise
            return False

    def try_move(self, uids, folder: str) -> bool:
        """``UID MOVE``; False when the server lacks MOVE or refuses it."""
        if not self.has_capability("MOVE"):
            return False
        try:
            self.move(_uid_list(uids), folder)
            return True
        except IMAPClientError as exc:
            if isinstance(exc, imaplib.IMAP4.abort):
                raise
            return False

    def can_expunge_uids(self) -> bool:
        """Whether the server offers ``UID EXPUNGE`` (UIDPLUS, RFC 4315)."""
        try:
            return self.has_capability("UIDPLUS")
        except IMAPClientError as exc:
            if isinstance(exc, imaplib.IMAP4.abort):
                raise
            return False

    def delete_uids(self, uids) -> bool:
        """Permanently remove ``uids``, and only those, from the selected folder.

        A plain EXPUNGE would also remove every other message flagged
        \\Deleted, such as one another mail client marked, so it is never
        used (#79). False when the server lacks UIDPLUS (nothing is changed)
        or refuses a step, or a message is still there afterwards; a \\Deleted
        flag set here is then taken back, so a later EXPUNGE by another client
        does not remove the message."""
        uids = _uid_list(uids)
        if not uids or not self.can_expunge_uids():
            return False
        before = self.flags_for(uids)
        if before is None or self.try_store(uids, ["\\Deleted"], add=True) is None:
            return False
        refused = False
        try:
            self.uid_expunge(uids)
        except IMAPClientError as exc:
            if isinstance(exc, imaplib.IMAP4.abort):
                raise
            refused = True
        ours = [
            uid for uid, flags in before.items()
            if "\\deleted" not in {_text(flag).lower() for flag in flags}
        ]
        kept = ours if refused else list(self.flags_for(ours) or ())
        if kept:
            self.try_store(kept, ["\\Deleted"], add=False)
        return not refused and not kept

    def append_message(self, folder: str, message: bytes, flags=("\\Seen",)) -> str | None:
        """APPEND; returns the new UID when the server reports APPENDUID."""
        response = self.append(folder, message, flags=flags)
        match = re.search(rb"APPENDUID\s+\d+\s+(\d+)", response or b"")
        return match.group(1).decode("ascii") if match else None

    # Capabilities

    def has_condstore(self) -> bool:
        """Whether the server advertises CONDSTORE (RFC 7162)."""
        try:
            return self.has_capability("CONDSTORE")
        except IMAPClientError:
            return False

    def enable_condstore(self) -> bool:
        """``ENABLE CONDSTORE`` (RFC 5161) so every later SELECT reports
        HIGHESTMODSEQ (Dovecot only does after an enabling command). Only
        legal before a folder is selected; best effort, False when the
        server lacks CONDSTORE or ENABLE or refuses it."""
        try:
            if not (self.has_capability("CONDSTORE") and self.has_capability("ENABLE")):
                return False
            if self._imap.state != "AUTH":
                return False
            return b"CONDSTORE" in [c.upper() for c in self.enable("CONDSTORE")]
        except IMAPClientError as exc:
            if isinstance(exc, imaplib.IMAP4.abort):
                raise
            return False

    def supports_idle(self) -> bool:
        """Whether the server advertises IDLE (RFC 2177). IDLE itself is not
        used yet."""
        try:
            return self.has_capability("IDLE")
        except IMAPClientError:
            return False


def connect(
    host: str,
    port: int,
    *,
    security: str,
    user: str,
    password: str | None = None,
    oauth_token: str | None = None,
    timeout,
    block_private: bool,
    ssl_context: ssl.SSLContext | None = None,
) -> ImapSession:
    """Open, secure and log in; returns an :class:`ImapSession`."""
    conn = open_imap4(
        host, port, security=security, timeout=timeout,
        block_private=block_private, ssl_context=ssl_context,
    )
    authenticate(conn, user, password=password, oauth_token=oauth_token)
    try:
        return ImapSession(conn, timeout=timeout)
    except Exception:
        _close_quietly(conn)
        raise


# ── helpers ──────────────────────────────────────────────────────────────────

def _text(value) -> str:
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)


def _item(data: dict, *keys: bytes):
    for key in keys:
        if key in data:
            return data[key]
    return None


def _uid_int(uid) -> int | None:
    text = _text(uid).strip()
    return int(text) if text.isdigit() else None


def _uid_list(uids) -> list:
    """UIDs as ints where they are numbers, else as given (left for the
    server to reject, as before)."""
    if isinstance(uids, (str, bytes, int)):
        uids = [uids]
    out = []
    for uid in uids or ():
        number = _uid_int(uid)
        out.append(number if number is not None else _text(uid))
    return out


def _flags_by_uid(found: dict) -> dict[int, tuple]:
    return {
        uid: tuple(data.get(b"FLAGS") or ())
        for uid, data in found.items()
        if isinstance(uid, int) and isinstance(data, dict) and b"FLAGS" in data
    }


def _uids_from_search_data(data) -> list[int]:
    out = []
    for chunk in data or ():
        if isinstance(chunk, bytes):
            out.extend(int(u) for u in chunk.split() if u.isdigit())
    return out

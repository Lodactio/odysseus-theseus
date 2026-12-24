"""Connections to mail providers: opening them, keeping a few open for reuse,
testing them, and limiting how many one mailbox has.

``src/email_imap.py`` is the transport under this: the sockets that may only
reach allowed addresses, TLS and logging in.
"""
from __future__ import annotations

import asyncio
import contextvars
import imaplib
import logging
import smtplib
import socket
import ssl
import threading
import time
from contextlib import contextmanager
from typing import Callable, Mapping, Optional

from src import email_imap, mail_workers
from src.constants import DEFAULT_IMAP_PORT, DEFAULT_SMTP_PORT
from src.email_limits import SMTP_TIMEOUT_SECONDS, imap_timeout_seconds
from src.execution.errors import ErrorCode
from src.mail.contract import SEND_ONLY, coerce_port, mail_error, smtp_security_mode
from src.mail.server.slots import Slots
from src.url_safety import OutboundAddressBlocked

logger = logging.getLogger(__name__)

PER_ACCOUNT_RANGE = (1, 50)
_IDLE_SECONDS = 60.0
_TEST_TIMEOUT_SECONDS = 10


def per_account_limit() -> int:
    from src.settings import DEFAULT_SETTINGS, get_setting

    default = DEFAULT_SETTINGS["email_connections_per_account"]
    try:
        value = int(get_setting("email_connections_per_account", default))
    except Exception:
        value = default
    low, high = PER_ACCOUNT_RANGE
    return max(low, min(value, high))


# ── Opening ──


def dial_imap(host: str, port: int, *, starttls: bool, timeout: Optional[float] = None,
              ssl_context=None, owner: Optional[str] = None, implicit_tls: Optional[bool] = None):
    """An IMAP connection that is secured but not logged in. ``owner`` is the
    user the outbound address policy judges the host for."""
    port = int(port or DEFAULT_IMAP_PORT)
    return email_imap.open_imap4(
        host, port,
        security=email_imap.security_mode(port, starttls=starttls, implicit_tls=implicit_tls),
        timeout=imap_timeout_seconds() if timeout is None else timeout,
        block_private=email_imap.mail_private_blocked(owner),
        ssl_context=ssl_context,
    )


def _token(config: Mapping, token: Optional[Callable]) -> Optional[str]:
    """Access token of an account connected with Google; None for a password
    account."""
    if config.get("oauth_provider") != "google":
        return None
    from src.mail.server import google

    found = (token or google.valid_token)(config.get("account_id"), config)
    if not found:
        raise mail_error(ErrorCode.NEEDS_SIGN_IN, "Google OAuth token unavailable — reconnect the account in "
                                                  "Settings → Integrations")
    return found


def open_imap(config: Mapping, timeout: Optional[float] = None, *, dial: Optional[Callable] = None,
              token: Optional[Callable] = None):
    """A logged-in ``imaplib`` connection for an account's settings.

    ``dial`` and ``token`` stand in for :func:`dial_imap` and the Google token
    lookup; the old helper names pass theirs until they are deleted."""
    if not config.get("imap_host"):
        # An empty host would silently mean this machine.
        raise mail_error(ErrorCode.INVALID_REQUEST,
                         f"IMAP is not configured for account {config.get('account_name') or 'default'!r}",
                         SEND_ONLY)
    timeout = imap_timeout_seconds() if timeout is None else timeout
    extra = {"implicit_tls": True} if config.get("imap_ssl") else {}
    connection = (dial or dial_imap)(
        config["imap_host"], config["imap_port"], starttls=bool(config.get("imap_starttls")),
        timeout=timeout, owner=config.get("owner"), **extra)
    try:
        oauth_token = _token(config, token)
    except Exception:
        hang_up(connection)
        raise
    # Closes the socket itself when the login fails (#3174).
    email_imap.authenticate(connection, config["imap_user"], password=config.get("imap_password"),
                            oauth_token=oauth_token)
    return connection


def as_session(connection, timeout: Optional[float] = None) -> email_imap.ImapSession:
    timeout = imap_timeout_seconds() if timeout is None else timeout
    try:
        return email_imap.ImapSession(connection, timeout=timeout)
    except Exception:
        hang_up(connection)
        raise


def _smtp_login(smtp, user: str, password: str, oauth_token: Optional[str]) -> None:
    if oauth_token:
        answer = email_imap.xoauth2_bytes(user, oauth_token).decode()
        smtp.ehlo()
        smtp.auth("XOAUTH2", lambda challenge=None: answer, initial_response_ok=True)
    elif user and password:
        smtp.login(user, password)


def open_smtp(config: Mapping, timeout: Optional[float] = None, *, token: Optional[Callable] = None,
              ssl_context=None):
    """A logged-in SMTP connection. The caller ends it with ``quit``."""
    host, port = config["smtp_host"], int(config.get("smtp_port") or DEFAULT_SMTP_PORT)
    security = smtp_security_mode(config)
    options = {"timeout": SMTP_TIMEOUT_SECONDS if timeout is None else timeout,
               "block_private": email_imap.mail_private_blocked(config.get("owner"))}
    if security == "ssl":
        smtp = email_imap.PolicySMTP_SSL(host, port, context=ssl_context or email_imap.default_ssl_context(), **options)
    else:
        smtp = email_imap.PolicySMTP(host, port, **options)
    try:
        if security == "starttls":
            smtp.starttls(context=ssl_context or email_imap.default_ssl_context())
        _smtp_login(smtp, config.get("smtp_user") or "", config.get("smtp_password") or "", _token(config, token))
    except Exception:
        smtp.close()  # A refused STARTTLS or login must not leak the socket (#3174).
        raise
    return smtp


def hang_up(connection) -> None:
    """Close the socket without a goodbye, which a server that has stopped
    answering would make us wait for."""
    close = getattr(connection, "shutdown", None) or getattr(connection, "close", None) or connection.logout
    try:
        close()
    except Exception:
        pass


def _log_out(connection) -> None:
    try:
        connection.logout()
    except Exception:
        pass


# ── Work per mailbox ──

SLOTS = Slots(per_account_limit)

# A mailbox is ("account", id), or ("user", name) when it has no account row.
# Work on all of a user's mailboxes is ("all", name).
Mailbox = tuple
_holding: contextvars.ContextVar[Optional[Mailbox]] = contextvars.ContextVar("mailbox_in_use", default=None)


def every_mailbox(owner: str) -> Mailbox:
    return ("all", str(owner or "").strip().lower())


async def run(mailbox: Mailbox, func, /, *args, **kwargs):
    """Run blocking work on a mail thread once ``mailbox`` has a free place.

    The place is given back when the work ends, not when the caller stops
    waiting for it: a cancelled caller's work still holds its connection."""
    await SLOTS.wait(mailbox)
    try:
        context = contextvars.copy_context()
        context.run(_holding.set, mailbox)
        work = mail_workers.submit_mail(func, *args, context=context, **kwargs)
    except BaseException:
        SLOTS.release(mailbox)
        raise
    work.add_done_callback(lambda _work: SLOTS.release(mailbox))
    return await asyncio.wrap_future(work)


@contextmanager
def one_of_many(find_mailbox: Callable[[], Mailbox]):
    """Take a place for one mailbox during work on all of a user's mailboxes.
    Does nothing elsewhere: work that already has its place must not wait for
    a second one, and background jobs are not counted."""
    holding = _holding.get()
    if holding is None or holding[0] != "all":
        yield
        return
    with background_place(find_mailbox()):
        yield


@contextmanager
def background_place(mailbox: Mailbox):
    """Take a place from a thread that is not a mail thread and holds none."""
    with SLOTS.hold(mailbox):
        token = _holding.set(mailbox)
        try:
            yield
        finally:
            _holding.reset(token)


# ── Connections kept open ──


class Pool:
    """Logged-in IMAP sessions that are kept for the next request.

    Keys are ``(account id or "", owner)``, so two users never share one. No
    server is contacted while the lock is held: one that does not answer
    would hold up every other mailbox."""

    def __init__(self):
        self._idle: dict[tuple[str, str], list[tuple[object, float]]] = {}
        self._lock = threading.Lock()

    @contextmanager
    def lease(self, account_id: Optional[str], owner: str, open_session: Callable):
        key = (account_id or "", owner or "")
        session = self._reuse(key) or self._open(open_session)
        try:
            yield session
        except BaseException:
            hang_up(session)
            raise
        self._keep(key, session)

    def _reuse(self, key):
        """The most recently used idle session that still answers."""
        self._close_old()
        with self._lock:
            idle = self._idle.get(key)
            session = idle.pop()[0] if idle else None
            if idle is not None and not idle:
                del self._idle[key]
        if session is None:
            return None
        try:
            session.noop()
            return session
        except Exception:
            hang_up(session)
            # The others are most likely dead too, and finding that out one
            # by one can take a timeout each.
            for other in self._take(lambda candidate: candidate == key):
                hang_up(other)
            return None

    @staticmethod
    def _open(open_session: Callable):
        session = open_session()
        enable = getattr(session, "enable_condstore", None)
        if enable is not None:
            # Before a folder is selected, so that every SELECT reports
            # HIGHESTMODSEQ for the incremental list sync.
            try:
                enable()
            except Exception:
                logger.debug("ENABLE CONDSTORE skipped", exc_info=True)
        return session

    def _keep(self, key, session) -> None:
        """Keep ``session`` unless its mailbox has enough open. Work that is
        running has a connection of its own, except the one returning this."""
        room = per_account_limit()
        holding = _holding.get()
        if holding is not None and holding[0] != "all":
            room -= SLOTS.running(holding) - 1
        with self._lock:
            idle = self._idle.setdefault(key, [])
            idle.append((session, time.monotonic()))
            extra = [entry[0] for entry in idle[:max(0, len(idle) - max(0, room))]]
            del idle[:len(extra)]
            if not idle:
                del self._idle[key]
        for old in extra:
            _log_out(old)

    def _take(self, wanted: Callable) -> list:
        with self._lock:
            keys = [key for key in self._idle if wanted(key)]
            return [session for key in keys for session, _ in self._idle.pop(key)]

    def _close_old(self) -> None:
        oldest = time.monotonic() - _IDLE_SECONDS
        closing = []
        with self._lock:
            for key, idle in list(self._idle.items()):
                closing += [session for session, used in idle if used < oldest]
                self._idle[key] = [entry for entry in idle if entry[1] >= oldest]
                if not self._idle[key]:
                    del self._idle[key]
        for session in closing:
            hang_up(session)

    def drop(self, account_id: Optional[str] = None, owner: Optional[str] = None) -> None:
        """Close idle sessions: a user's, an account's, or all. Sessions kept
        under a user's default account go with any of their accounts."""
        for session in self._take(lambda key: (account_id is None or key[0] in ("", account_id))
                                  and (not owner or key[1].lower() == owner.lower())):
            hang_up(session)

    def idle_count(self) -> int:
        with self._lock:
            return sum(map(len, self._idle.values()))


POOL = Pool()


def drop(account_id: Optional[str] = None, owner: Optional[str] = None) -> None:
    POOL.drop(account_id, owner)


# ── Testing an account's settings ──

# Bound at import: tests may swap out imaplib.IMAP4 itself.
_IMAP_ABORT = imaplib.IMAP4.abort
_MICROSOFT_HOSTS = ("office365.com", "outlook.com", "hotmail.com", "live.com")


def friendly_login_error(host: str, error: object) -> str:
    """A clearer message for providers with known sign-in policies."""
    raw = str(error or "")
    lower = raw.lower()
    microsoft = any(name in (host or "").lower() for name in _MICROSOFT_HOSTS)
    if ("5.7.139" in lower or "basic authentication is disabled" in lower
            or (microsoft and ("authenticate failed" in lower or "authentication unsuccessful" in lower))):
        return (
            "Microsoft no longer accepts normal mailbox passwords for "
            "Outlook/Office 365 IMAP/SMTP in most accounts. Odysseus "
            "does not support Microsoft OAuth/Graph mail yet, so Outlook "
            "accounts cannot be added with this password form."
        )
    return raw[:200]


def failure_text(protocol: str, host: str, error: BaseException) -> str:
    """What to tell the user about a failed connection test.

    A transport failure is named by its kind, never with the peer's own bytes:
    a service that is not a mail server would otherwise have its banner echoed
    back, which reveals what runs inside the network. Errors from a server
    that does speak the protocol keep their text, because the user needs it.
    """
    if isinstance(error, OutboundAddressBlocked):
        return f"{protocol} server address is not allowed by this server's network policy"
    if isinstance(error, (_IMAP_ABORT, smtplib.SMTPConnectError, smtplib.SMTPServerDisconnected)):
        return f"{protocol} server did not respond like an {protocol} server"
    if isinstance(error, ssl.SSLCertVerificationError):
        return f"{protocol} TLS certificate verification failed"
    if isinstance(error, ssl.SSLError):
        return f"{protocol} TLS handshake failed; check the port and security setting"
    if isinstance(error, (socket.timeout, TimeoutError)):
        return f"{protocol} connection timed out"
    if isinstance(error, ConnectionRefusedError):
        return f"{protocol} connection refused"
    if isinstance(error, socket.gaierror):
        return f"{protocol} server name could not be resolved"
    if isinstance(error, OSError) and not isinstance(error, smtplib.SMTPException):
        return f"{protocol} connection failed"
    return friendly_login_error(host, error)


def _wrong_google_server(protocol: str, host: str, allowed: bool) -> Optional[str]:
    """A Google token may only be sent to Google, and only encrypted."""
    expected, ways = {
        "IMAP": ("imap.gmail.com", "TLS on port 993 or STARTTLS on port 143"),
        "SMTP": ("smtp.gmail.com", "TLS on port 465 or STARTTLS on port 587"),
    }[protocol]
    if host.strip().lower().rstrip(".") != expected:
        return f"Google OAuth {protocol} requires {expected}"
    return None if allowed else f"Google OAuth {protocol} requires {ways}"


def try_settings(fields: Mapping, owner: str) -> dict:
    """Log in with unsaved or saved settings; ``{"ok", "imap", "smtp"}``."""
    context = ssl.create_default_context()
    is_google = (fields.get("oauth_provider") or "") == "google"
    found: list = []

    def token(account_id, config):
        # One lookup for both protocols.
        if not found:
            from src.mail.server import google
            found.append(google.valid_token(account_id, config))
        return found[0]

    def text(key):
        return (fields.get(key) or "").strip()

    config = {**fields, "imap_host": text("imap_host"), "imap_user": text("imap_user"),
              "smtp_host": text("smtp_host"), "owner": owner, "oauth_provider": "google" if is_google else ""}
    imap = _try_imap(config, is_google, token, context)
    smtp = _try_smtp(config, is_google, token, context) if config["smtp_host"] else None
    return {"ok": imap["ok"] and (smtp is None or smtp["ok"]), "imap": imap, "smtp": smtp}


def _failed(error: str) -> dict:
    return {"ok": False, "error": error}


def _try_imap(config: dict, is_google: bool, token, context) -> dict:
    host, starttls = config["imap_host"], bool(config.get("imap_starttls"))
    port, error = coerce_port(config.get("imap_port"), DEFAULT_IMAP_PORT)
    if error:
        return _failed(error)
    if not (host and config["imap_user"] and (config.get("imap_password") or is_google)):
        return _failed("Need IMAP host, username, and password")
    if is_google:
        error = _wrong_google_server("IMAP", host, (port, starttls) in {(993, False), (143, True)})
        if error:
            return _failed(error)
    try:
        connection = open_imap({**config, "imap_port": port}, token=token,
                               dial=lambda *a, **k: dial_imap(*a, ssl_context=context, **k))
        _log_out(connection)
        return {"ok": True}
    except Exception as exc:
        return _failed(failure_text("IMAP", host, exc))


def _try_smtp(config: dict, is_google: bool, token, context) -> dict:
    host = config["smtp_host"]
    port, error = coerce_port(config.get("smtp_port"), DEFAULT_SMTP_PORT)
    if error:
        return _failed(error)
    security = smtp_security_mode({"smtp_security": config.get("smtp_security"), "smtp_port": port})
    if is_google:
        error = _wrong_google_server("SMTP", host, (port, security) in {(465, "ssl"), (587, "starttls")})
        if error:
            return _failed(error)
    try:
        smtp = open_smtp({
            **config, "smtp_port": port, "smtp_security": security,
            "smtp_user": (config.get("smtp_user") or config["imap_user"]).strip(),
            "smtp_password": config.get("smtp_password") or config.get("imap_password") or "",
        }, _TEST_TIMEOUT_SECONDS, token=token, ssl_context=context)
    except Exception as exc:
        return _failed(failure_text("SMTP", host, exc))
    try:
        smtp.quit()
    except Exception:
        hang_up(smtp)
    return {"ok": True}

"""How Theseus verifies the certificate of a server the operator configured.

One policy for mail, CalDAV, CardDAV, model and embedding endpoints, Miniflux,
API integrations and webhooks. Every connection checks the certificate chain,
the trust anchor, expiry and the host name, and every one but a listed server
also gets OpenSSL's strict RFC 5280 checks (``VERIFY_X509_STRICT``), on Python
3.11 as on 3.13+ where they are the default.

An older or hand-made private CA often omits extensions the strict checks ask
for. An administrator can accept such a certificate for one ``host:port`` by
listing it in the ``tls_legacy_certificate_servers`` setting. The listed server
loses the strict checks and nothing else.
"""

from __future__ import annotations

import ipaddress
import ssl
from typing import Callable, Optional
from urllib.parse import urlsplit

SETTING = "tls_legacy_certificate_servers"

# OpenSSL verify codes that only the strict checks raise (x509_vfy.h, 3.x).
_STRICT_ONLY_CODES = frozenset(range(80, 95))


def parse_server(entry: object) -> tuple[str, int]:
    """``host:port`` or ``[ipv6]:port`` as ``(host, port)``. Raises ValueError.

    Exactly one server per entry: no wildcard, scheme, path or missing port."""
    text = str(entry or "").strip()
    host, separator, port = text.rpartition(":")
    if not separator or not port.isascii() or not port.isdigit() or not 0 < int(port) <= 65535:
        raise ValueError(f"'{text}' is not host:port")
    if host.startswith("[") and host.endswith("]"):
        host = str(ipaddress.IPv6Address(host[1:-1]))
    elif not host or any(c in host for c in ":/\\@*?#[]") or any(c.isspace() for c in host):
        raise ValueError(f"'{text}' is not host:port (put an IPv6 address in [brackets])")
    return _host_key(host), int(port)


def format_server(host: str, port: int) -> str:
    host = _host_key(host)
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def _host_key(host: str) -> str:
    host = str(host or "").strip().strip("[]").rstrip(".").lower()
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        pass
    try:
        return host.encode("idna").decode("ascii")
    except UnicodeError:
        return host


def allows_legacy(host: str, port: int) -> bool:
    """Whether an administrator accepted legacy certificates for this server."""
    from src.settings import get_setting

    entries = get_setting(SETTING, []) or []
    if not isinstance(entries, list):
        return False
    wanted = (_host_key(host), int(port))
    for entry in entries:
        try:
            if parse_server(entry) == wanted:
                return True
        except ValueError:
            continue
    return False


def _set_strict(context: ssl.SSLContext, strict: bool) -> ssl.SSLContext:
    if strict:
        context.verify_flags |= ssl.VERIFY_X509_STRICT
    else:
        context.verify_flags &= ~ssl.VERIFY_X509_STRICT
    return context


def context_for(host: str, port: int) -> ssl.SSLContext:
    """A verifying context for one server, over the system trust store."""
    return _set_strict(ssl.create_default_context(), not allows_legacy(host, port))


class ServerContexts:
    """The strict and the legacy context of one HTTP client, built from the
    same trust store, and the choice between them per server."""

    def __init__(self, build: Callable[[], ssl.SSLContext]) -> None:
        self._build = build
        self._legacy: Optional[ssl.SSLContext] = None
        self.strict = _set_strict(build(), True)

    def select(self, host: str, port: int) -> ssl.SSLContext:
        if not allows_legacy(host, port):
            return self.strict
        if self._legacy is None:
            self._legacy = _set_strict(self._build(), False)
        return self._legacy

    def apply_to(self, stream, host: str, port: int):
        """Make an httpcore stream to ``host:port`` start TLS under the policy."""
        start_tls = stream.start_tls

        def start_tls_under_policy(ssl_context, server_hostname=None, timeout=None):
            return start_tls(self.select(host, port), server_hostname, timeout)

        stream.start_tls = start_tls_under_policy
        return stream


def http_context_for(url: str) -> ssl.SSLContext:
    """For an HTTP client that only ever talks to ``url``'s server (redirects
    off), with httpx's usual trust: certifi, or SSL_CERT_FILE / SSL_CERT_DIR."""
    import httpx

    parts = urlsplit(url)
    port = parts.port or (80 if parts.scheme == "http" else 443)
    return _set_strict(httpx.create_ssl_context(), not allows_legacy(parts.hostname or "", port))


def httpx_options(url: str) -> dict:
    """``verify=`` for a default httpx client that only talks to ``url``'s
    server. Nothing for plain HTTP."""
    if urlsplit(str(url)).scheme.lower() != "https":
        return {}
    return {"verify": http_context_for(str(url))}


def compatibility_hint(error: BaseException, host: str, port: int) -> str:
    """What to add to a verification failure that only the strict checks cause."""
    if getattr(error, "verify_code", None) not in _STRICT_ONLY_CODES:
        return ""
    return (
        f": {error.verify_message}. If this is your own server with an older certificate, "
        f"an administrator can add {format_server(host, port)} to "
        "Settings > Integrations > Older private certificates"
    )

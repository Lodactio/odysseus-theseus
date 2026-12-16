"""Helpers for keeping sensitive data and forged control sequences out of logs.

Endpoint URLs configured by admins can embed credentials in the userinfo
(``https://user:pass@host``) or query string (``?api_key=...``). Logging them
raw leaks those secrets, so route/diagnostic logs run URLs through
``redact_url`` first. Reconstructing the URL without userinfo/query/fragment
also doubles as a sanitizer barrier for CodeQL's clear-text-logging query.

``sanitize_log_text`` and ``SanitizingFormatter`` enforce a shared sink-level
defense against CR/LF log forging, ANSI terminal escapes, C0/C1 control
characters, and common credential patterns across both console and file logs.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Optional
from urllib.parse import urlparse, urlunparse

# Bounded, disjoint patterns so log sanitization is strictly linear O(N).
_ANSI_CSI_RE = re.compile(r"\x1b\[[0-9;?]{0,32}[ -/]{0,4}[@-~]")
_ANSI_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]{0,256}(?:\x07|\x1b\\)")
_URL_USERINFO_RE = re.compile(
    r"\b([a-z][a-z0-9+.-]{1,15}://)([^\s/@'\"`]{1,256})@",
    re.IGNORECASE,
)
_SENSITIVE_QUERY_RE = re.compile(
    r"([?&](?:api[_-]?key|apikey|token|access[_-]?token|refresh[_-]?token|secret|password|passwd|auth|key)=)([^\s&'\"`#]{1,512})",
    re.IGNORECASE,
)
_BEARER_RE = re.compile(r"\b(Bearer[ \t]+)([A-Za-z0-9._~+/=-]{8,512})", re.IGNORECASE)
_SECRET_TOKEN_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{12,256}|ghp_[A-Za-z0-9]{20,256}|AIza[0-9A-Za-z_-]{20,256}|hf_[A-Za-z0-9]{20,256})"
)

# Self-contained JWS/JWT: header and payload are base64url JSON ("eyJ" = '{"').
_JWT_RE = re.compile(
    r"\beyJ[A-Za-z0-9_-]{5,4096}\.eyJ[A-Za-z0-9_-]{2,8192}\.[A-Za-z0-9_-]{0,4096}"
)
# PEM private key block (RSA, EC, OPENSSH, ENCRYPTED, ...). The body class has
# no "--" run, so the scan stops at the END line (linear time). A block cut off
# before its END line is redacted to the end of its base64 run.
_PEM_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN[A-Z0-9 ]{0,40}PRIVATE KEY-----"
    r"(?:[A-Za-z0-9+/=\s:,.\\]|-(?!-)){0,65536}"
    r"(?:-----END[A-Z0-9 ]{0,40}PRIVATE KEY-----)?"
)
# Field names that hold secrets. Up to three "word_" / "word-" prefixes are
# allowed (openai_api_key, x-api-key, client_secret, my_github_token) but the
# name must END the key, so max_tokens / token_count / passwordless stay.
_SECRET_FIELD = (
    r"(?:[A-Za-z0-9]{1,32}[_-]){0,3}"
    r"(?:api[_-]?key|access[_-]?key|secret[_-]?access[_-]?key|token|access[_-]?token|"
    r"refresh[_-]?token|id[_-]?token|auth[_-]?token|session[_-]?token|secret|client[_-]?secret|"
    r"password|passwd|private[_-]?key|authorization|cookie)"
)
# JSON / Python-repr quoted key: "api_key": "v"  'password': 'v'
_QUOTED_SECRET_FIELD_RE = re.compile(
    r"""(\\?(["'])""" + _SECRET_FIELD + r"""\\?\2\s{0,8}:\s{0,8}\\?(["']))"""
    r"""(?:(?!\3)[^\\\n]|\\(?!\3)[^\n]){1,1024}""",
    re.IGNORECASE,
)
# key=value (kwargs, env dumps, form bodies): password=v  apiKey="v w"
_KV_SECRET_FIELD_RE = re.compile(
    r"""\b(""" + _SECRET_FIELD + r"""\s{0,8}=\s{0,8})(?:"[^"\n]{0,1024}"|'[^'\n]{0,1024}'|[^\s&;,'"`]{1,1024})""",
    re.IGNORECASE,
)
# HTTP header style. Colon-separated prose ("token: 1.2s", "authorization:
# failed") is deliberately left alone: the value must look like a credential.
_AUTH_HEADER_RE = re.compile(
    r"\b((?:proxy-)?authorization[ \t]{0,8}:[ \t]{0,8})"
    r"(?:(?:Basic|Digest|Negotiate|NTLM|Token|Bot|ApiKey|AWS4-HMAC-SHA256)[ \t]{1,8}[^\s,;]{4,2048}"
    r"|[A-Za-z0-9._~+/=-]{20,2048})",
    re.IGNORECASE,
)
_COOKIE_HEADER_RE = re.compile(
    r"\b((?:set-)?cookie[ \t]{0,8}:[ \t]{0,8})[^=\s;]{1,128}=[^\r\n]{0,4096}",
    re.IGNORECASE,
)
_API_KEY_HEADER_RE = re.compile(
    r"\b(x-api-key[ \t]{0,8}:[ \t]{0,8})[^\s,;'\"]{1,1024}",
    re.IGNORECASE,
)

_SINGLE_LINE_CTRL_TABLE = str.maketrans({
    **{i: "" for i in range(0x00, 0x20)},
    **{i: "" for i in range(0x7F, 0xA0)},
    ord("\r"): "\\r",
    ord("\n"): "\\n",
    ord("\t"): " ",
})

_MULTILINE_CTRL_TABLE = str.maketrans({
    **{i: "" for i in range(0x00, 0x20)},
    **{i: "" for i in range(0x7F, 0xA0)},
    ord("\r"): "",
    ord("\n"): "\n",
    ord("\t"): "  ",
})


def redact_url(url: str) -> str:
    """Return a URL safe for logs by removing userinfo and query/fragment.

    Keeps scheme, host, port and path so logs stay useful for debugging.
    """
    try:
        parsed = urlparse(url or "")
        host = parsed.hostname or ""
        if ":" in host:  # IPv6 literal - re-bracket so host:port stays unambiguous
            host = f"[{host}]"
        if parsed.port:
            host = f"{host}:{parsed.port}"
        return urlunparse((parsed.scheme, host, parsed.path, "", "", ""))
    except Exception:
        return "<endpoint>"


def sanitize_log_text(value: Any, *, preserve_newlines: bool = False) -> str:
    """Neutralize control characters, ANSI escapes, and common secrets for logs.

    When ``preserve_newlines=False`` (default), CR/LF are escaped to literal
    ``\\r``/``\\n`` so untrusted strings cannot forge separate log records.
    When ``preserve_newlines=True`` (for tracebacks), newlines are preserved
    while stripping ANSI/CR/C0/C1 controls and redacting embedded credentials.
    """
    text = str(value) if value is not None else ""
    if not text:
        return ""
    text = _ANSI_CSI_RE.sub("", text)
    text = _ANSI_OSC_RE.sub("", text)
    text = text.replace("\x1b", "")
    text = _URL_USERINFO_RE.sub(r"\1***@", text)
    text = _SENSITIVE_QUERY_RE.sub(r"\1***", text)
    text = _PEM_PRIVATE_KEY_RE.sub("***", text)
    text = _BEARER_RE.sub(r"\1***", text)
    text = _AUTH_HEADER_RE.sub(r"\1***", text)
    text = _COOKIE_HEADER_RE.sub(r"\1***", text)
    text = _API_KEY_HEADER_RE.sub(r"\1***", text)
    text = _QUOTED_SECRET_FIELD_RE.sub(r"\1***", text)
    text = _KV_SECRET_FIELD_RE.sub(r"\1***", text)
    text = _JWT_RE.sub("***", text)
    text = _SECRET_TOKEN_RE.sub("***", text)
    if preserve_newlines:
        return text.translate(_MULTILINE_CTRL_TABLE)
    return text.translate(_SINGLE_LINE_CTRL_TABLE)


class SanitizingFormatter(logging.Formatter):
    """Logging formatter neutralizing CR/LF forging, ANSI escapes, and secrets."""

    def format(self, record: logging.LogRecord) -> str:
        # Format message cleanly without mutating the original LogRecord for other handlers.
        saved_msg = record.msg
        saved_args = record.args
        saved_exc_text = record.exc_text
        try:
            rendered = record.getMessage()
            record.msg = sanitize_log_text(rendered, preserve_newlines=False)
            record.args = None
            if record.exc_info and not record.exc_text:
                record.exc_text = self.formatException(record.exc_info)
            if record.exc_text:
                safe_tb = sanitize_log_text(record.exc_text, preserve_newlines=True)
                # Prefix continuation lines so exception text cannot forge top-level records.
                record.exc_text = "\n".join(
                    f"  | {ln}" if ln else "  |"
                    for ln in safe_tb.splitlines()
                )
            formatted = super().format(record)
            if record.stack_info:
                formatted = sanitize_log_text(formatted, preserve_newlines=True)
            return formatted
        finally:
            record.msg = saved_msg
            record.args = saved_args
            record.exc_text = saved_exc_text


def safe_error_message(
    context: str,
    exc: BaseException,
    *,
    logger: Optional[logging.Logger] = None,
    public_message: Optional[str] = None,
) -> str:
    """Log sanitized exception context server-side and return a client-safe message.

    Avoids reflecting raw exception text (which can include filesystem paths,
    internal URLs, credentials, or stack details) to external HTTP callers, and
    redacts embedded credentials and CR/LF/ANSI control sequences before logging.
    """
    if logger is not None:
        safe_ctx = sanitize_log_text(context, preserve_newlines=False)
        safe_exc = sanitize_log_text(str(exc), preserve_newlines=False)
        logger.error("%s (%s): %s", safe_ctx, type(exc).__name__, safe_exc)
    if public_message:
        return public_message
    return f"{context} ({type(exc).__name__})"

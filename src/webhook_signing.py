"""Standard Webhooks signatures for outgoing webhooks.

Implements the signing scheme of the Standard Webhooks specification
(https://www.standardwebhooks.com/, ``spec/standard-webhooks.md``). Written
here from the specification; no code was copied from the ``standardwebhooks``
library. Each delivery carries three headers:

- ``webhook-id``: a unique message id, the same on every retry of a message.
- ``webhook-timestamp``: the attempt's time in whole unix seconds.
- ``webhook-signature``: ``v1,<base64 HMAC-SHA256 of "{id}.{timestamp}.{body}">``.

How a hook's secret becomes the HMAC key:

- A secret that starts with ``whsec_`` is the specification's format: the rest
  is base64 and the decoded bytes are the key. (If the rest is not valid
  base64, the whole secret's UTF-8 bytes are used, as for a plain secret.)
- Any other secret (every secret created before this module existed) is used
  as its raw UTF-8 bytes. A receiver using the ``standardwebhooks`` library
  passes those bytes, for example ``Webhook(secret.encode())`` in Python,
  because a ``str`` secret is base64-decoded by the library.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import time
import uuid
from typing import Optional

SECRET_PREFIX = "whsec_"
SIGNATURE_VERSION = "v1"
# Receivers should reject a timestamp further than this from their clock; used
# by verify() below (the specification's suggested tolerance).
DEFAULT_TOLERANCE_SECONDS = 5 * 60


def signing_key(secret: str) -> bytes:
    """The HMAC key for a hook *secret* (see the module docstring)."""
    if secret.startswith(SECRET_PREFIX):
        try:
            key = base64.b64decode(secret[len(SECRET_PREFIX):], validate=True)
        except (binascii.Error, ValueError):
            key = b""
        if key:
            return key
    return secret.encode("utf-8")


def new_message_id() -> str:
    """A unique ``webhook-id`` value."""
    return f"msg_{uuid.uuid4().hex}"


def sign(secret: str, msg_id: str, timestamp: int, body: str) -> str:
    """The ``webhook-signature`` header value for one attempt."""
    signed = f"{msg_id}.{int(timestamp)}.{body}".encode("utf-8")
    digest = hmac.new(signing_key(secret), signed, hashlib.sha256).digest()
    return f"{SIGNATURE_VERSION},{base64.b64encode(digest).decode('ascii')}"


def signature_headers(secret: Optional[str], msg_id: str, timestamp: int, body: str) -> dict:
    """``webhook-id`` and ``webhook-timestamp`` always; ``webhook-signature``
    only when the hook has a secret."""
    headers = {"webhook-id": msg_id, "webhook-timestamp": str(int(timestamp))}
    if secret:
        headers["webhook-signature"] = sign(secret, msg_id, timestamp, body)
    return headers


def verify(secret: str, headers: dict, body: str, *, now: Optional[float] = None,
           tolerance_seconds: int = DEFAULT_TOLERANCE_SECONDS) -> bool:
    """Check a received message the way a Standard Webhooks receiver does.

    Header names are matched case-insensitively. The signature header may hold
    several space-separated ``v1,<sig>`` entries; any match is accepted.
    """
    lowered = {str(k).lower(): v for k, v in headers.items()}
    msg_id = lowered.get("webhook-id")
    ts_raw = lowered.get("webhook-timestamp")
    sig_header = lowered.get("webhook-signature")
    if not (msg_id and ts_raw and sig_header):
        return False
    try:
        ts = int(ts_raw)
    except (TypeError, ValueError):
        return False
    current = time.time() if now is None else now
    if abs(current - ts) > tolerance_seconds:
        return False
    expected = sign(secret, msg_id, ts, body)
    for candidate in str(sig_header).split():
        if hmac.compare_digest(candidate, expected):
            return True
    return False

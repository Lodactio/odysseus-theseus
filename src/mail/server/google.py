"""Google sign-in for mail accounts: starting it, finishing it, and keeping
the access token fresh."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Callable, Mapping, Optional

from src.execution.errors import ErrorCode
from src.mail.contract import account_not_found, mail_error
from src.mail.server import connections

logger = logging.getLogger(__name__)

IMAP_HOST, SMTP_HOST = "imap.gmail.com", "smtp.gmail.com"
_TOKEN_URL = "https://oauth2.googleapis.com/token"
_TIMEOUT_SECONDS = 10
_DEFAULT_LIFETIME_SECONDS = 3600
_EXPIRY_MARGIN_SECONDS = 60
_IMAPS_PORT = 993
_SMTP_PORT = 587

# Several connections of one account can find its token expired at once. One
# refreshes it, and the others wait and use the result.
_refresh_locks: dict[str, threading.Lock] = {}
_refresh_guard = threading.Lock()


# ── Token ──


def _unexpired(encrypted_token: str, expiry: str) -> Optional[str]:
    from src.secret_storage import decrypt

    try:
        if int(expiry or 0) - _EXPIRY_MARGIN_SECONDS <= time.time():
            return None
    except (TypeError, ValueError):
        return None
    return decrypt(encrypted_token or "") or None


def valid_token(account_id: str, config: Mapping, refresh: Optional[Callable] = None) -> Optional[str]:
    """An access token that has not expired, or None when Google sign-in has
    to be repeated. ``config`` holds the token as it was saved."""
    return (_unexpired(config.get("oauth_access_token") or "", config.get("oauth_token_expiry") or "")
            or (refresh or refresh_token)(account_id))


def refresh_token(account_id: str) -> Optional[str]:
    """Get a new access token from Google and save it. Returns the saved one
    when another connection has just done so."""
    if not (os.environ.get("GOOGLE_OAUTH_CLIENT_ID", "") and os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET", "")):
        return None
    asked_at = time.monotonic()
    with _refresh_guard:
        lock = _refresh_locks.setdefault(account_id, threading.Lock())
    with lock:
        return _refresh(account_id, waited_since=asked_at)


# When each account's token was last asked for here (monotonic), and whether
# Google gave one.
_last_refresh: dict[str, tuple[float, bool]] = {}


def _refresh(account_id: str, waited_since: float) -> Optional[str]:
    from core.database import EmailAccount, SessionLocal
    from src.secret_storage import decrypt, encrypt
    import httpx

    finished_at, worked = _last_refresh.get(account_id, (float("-inf"), False))
    refreshed_meanwhile = finished_at >= waited_since
    if refreshed_meanwhile and not worked:
        return None  # Google just refused; asking again would only take longer.
    worked = False
    db = SessionLocal()
    try:
        row = db.get(EmailAccount, account_id)
        if row is None or not row.oauth_refresh_token:
            return None
        if refreshed_meanwhile:
            fresh = _unexpired(row.oauth_access_token, row.oauth_token_expiry)
            if fresh:
                worked = True
                return fresh
        saved_refresh = row.oauth_refresh_token
        token = decrypt(saved_refresh or "")
        if not token:
            return None
        # Close the read before the request, which may take seconds.
        db.rollback()
        response = httpx.post(_TOKEN_URL, data={
            "client_id": os.environ.get("GOOGLE_OAUTH_CLIENT_ID", ""),
            "client_secret": os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET", ""),
            "refresh_token": token,
            "grant_type": "refresh_token",
        }, timeout=_TIMEOUT_SECONDS)
        response.raise_for_status()
        answer = response.json()
        access_token = answer["access_token"]
        expires_at = int(time.time()) + answer.get("expires_in", _DEFAULT_LIFETIME_SECONDS)
        # Not saved when the account was reconnected or removed meanwhile.
        db.query(EmailAccount).filter(
            EmailAccount.id == account_id, EmailAccount.oauth_refresh_token == saved_refresh,
        ).update({EmailAccount.oauth_access_token: encrypt(access_token),
                  EmailAccount.oauth_token_expiry: str(expires_at)}, synchronize_session=False)
        db.commit()
        worked = True
        return access_token
    except Exception as exc:
        # The type only: the request holds the client secret.
        logger.warning("Google token refresh failed for account %s (%s)", account_id, type(exc).__name__)
        return None
    finally:
        _last_refresh[account_id] = (time.monotonic(), worked)
        db.close()


# ── Sign-in ──


def make_state(account_id: str, owner: str) -> str:
    """The signed ``state`` that Google hands back, so that the answer can be
    tied to the user who started the sign-in and to no one else."""
    from src.secret_storage import _load_or_create_key

    payload = json.dumps({"a": account_id, "o": owner, "n": secrets.token_hex(16)}, separators=(",", ":"))
    signature = hmac.new(_load_or_create_key(), payload.encode(), hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(f"{payload}|{signature}".encode()).decode()


def read_state(state: str) -> Optional[dict]:
    """``{"a": account id, "o": owner, "n": nonce}``, or None when the state
    is malformed or was not signed here."""
    from src.secret_storage import _load_or_create_key

    try:
        payload, signature = base64.urlsafe_b64decode(state.encode()).decode().rsplit("|", 1)
        expected = hmac.new(_load_or_create_key(), payload.encode(), hashlib.sha256).hexdigest()
        return json.loads(payload) if hmac.compare_digest(signature, expected) else None
    except Exception:
        return None


def sign_in_url(account_id: str, owner: str, redirect_uri: str) -> str:
    client_id = os.environ.get("GOOGLE_OAUTH_CLIENT_ID", "")
    if not client_id:
        raise mail_error(ErrorCode.INVALID_REQUEST, "GOOGLE_OAUTH_CLIENT_ID not set — add it to .env")
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode({
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "https://mail.google.com/ email",
        "access_type": "offline",
        "prompt": "consent",
        "state": make_state(account_id, owner),
    })


def started_by(state: str) -> tuple[str, str]:
    """The account and the user that a sign-in was started for."""
    started = read_state(state)
    if not started:
        raise mail_error(ErrorCode.NOT_ALLOWED, "The Google sign-in was not started here", "invalid_state")
    return started.get("a", ""), started.get("o", "")


@dataclass(frozen=True)
class SignIn:
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    expiry: str
    address: str = ""
    name: str = ""


def exchange_code(code: str, redirect_uri: str) -> SignIn:
    """Trade Google's one-time code for tokens, and ask whose they are."""
    import httpx

    try:
        response = httpx.post(_TOKEN_URL, data={
            "code": code,
            "client_id": os.environ.get("GOOGLE_OAUTH_CLIENT_ID", ""),
            "client_secret": os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET", ""),
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        }, timeout=_TIMEOUT_SECONDS)
        response.raise_for_status()
        answer = response.json()
        access, refresh = answer.get("access_token", ""), answer.get("refresh_token", "")
        expiry = str(int(time.time()) + answer.get("expires_in", _DEFAULT_LIFETIME_SECONDS))
    except Exception as exc:
        # The type only: the request holds the client secret.
        logger.warning("Google token exchange failed (%s)", type(exc).__name__)
        access = refresh = expiry = ""
    if not access or not refresh:
        raise mail_error(ErrorCode.REFUSED_BY_PROVIDER, "Google did not accept the sign-in", "token_exchange_failed")

    address = name = ""
    try:
        response = httpx.get("https://www.googleapis.com/oauth2/v1/userinfo",
                             headers={"Authorization": f"Bearer {access}"}, timeout=_TIMEOUT_SECONDS)
        if response.is_success:
            profile = response.json()
            address, name = profile.get("email", ""), profile.get("name", "")
    except Exception:
        pass  # Without an address, save_sign_in refuses the sign-in.
    return SignIn(access, refresh, expiry, address, name)


def save_sign_in(account_id: str, owner: str, signed_in: SignIn) -> None:
    """Store the tokens with the account. Refused when it is somebody else's
    or when Google signed in to a different mailbox."""
    from core.database import EmailAccount, SessionLocal
    from src.mail.server.accounts import visible_to
    from src.secret_storage import encrypt

    address = signed_in.address
    db = SessionLocal()
    try:
        row = db.query(EmailAccount).filter(EmailAccount.id == account_id).first()
        if row is None:
            raise account_not_found()
        if owner and not visible_to(row, owner):
            logger.warning("Google sign-in answer for another user's account rejected")
            raise mail_error(ErrorCode.NOT_ALLOWED, "The account belongs to another user", "ownership_error")
        # The token must be for the mailbox already set on the account.
        # Otherwise signing in to another Google account would pair its token
        # with this account's user names.
        verified = address.strip().casefold() if isinstance(address, str) else ""
        logins = {value.strip().casefold() for value in (row.imap_user or "", row.smtp_user or "") if value.strip()}
        if not verified or any(login != verified for login in logins):
            logger.warning("Google sign-in for account %s was made with another mailbox", account_id)
            raise mail_error(ErrorCode.NOT_ALLOWED, "Google signed in to a different mailbox",
                             "identity_verification_failed")
        row.oauth_provider = "google"
        row.oauth_access_token = encrypt(signed_in.access_token)
        row.oauth_refresh_token = encrypt(signed_in.refresh_token)
        row.oauth_token_expiry = signed_in.expiry
        if not row.imap_host:
            row.imap_host, row.imap_port, row.imap_starttls = IMAP_HOST, _IMAPS_PORT, False
        if not row.smtp_host:
            row.smtp_host, row.smtp_port = SMTP_HOST, _SMTP_PORT
        row.imap_user = row.imap_user or address
        row.smtp_user = row.smtp_user or address
        row.from_address = row.from_address or address
        if not row.name or row.name == row.id:
            row.name = address
        if signed_in.name and not row.display_name:
            row.display_name = signed_in.name
        db.commit()
    finally:
        db.close()
    connections.drop(account_id=account_id)

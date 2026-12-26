"""Proof that a request comes from the person who runs Theseus without a login.

With login off (``AUTH_ENABLED=false``, or ``LOCALHOST_BYPASS=true`` for this
machine) there is no account to sign in to. A network address does not tell who
asks: a command of the agent, a reverse proxy and the person's browser all reach
the app from this machine. So Theseus keeps a random key in its data folder,
which the agent's sandbox and file tools cannot read, and signs links with it.
Whoever opens such a link, in a browser or another client, exchanges its
one-time code for a session cookie. Only that session is the person.

The key itself opens nothing, and there is no credential for programs in this
mode. One would act with the person's full rights, so an integration could grant
itself permissions. Programs use an API token with scopes, which needs login on.

How a request arrives plays no part, neither its address nor any forwarding
header.

Show a new link with ``python -m src.local_operator``. To sign every browser out,
delete the key file and restart.
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import hmac
import os
import re
import secrets
import sys
import threading
import time
from typing import Mapping
from urllib.parse import quote

from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse, RedirectResponse

from core.atomic_io import atomic_write_text
from core.middleware import (
    INTERNAL_TOOL_HEADER,
    INTERNAL_TOOL_TOKEN,
    get_application_route_path,
    is_cors_preflight,
    path_is_route_or_child,
    with_asgi_root_path,
)
from src.api_tokens import API_TOKEN_PREFIX, LoginNeededForTokens

COOKIE = "odysseus_local"
COOKIE_MAX_AGE_SECONDS = 365 * 24 * 60 * 60
KEY_FILE = "local_access_key"
SIGN_IN_PAGE = "/local-sign-in"
SIGN_IN_API = "/api/auth/local"

NOT_SIGNED_IN = ("In Theseus login is off, so it only answers a browser that a person signed in with a link. "
                 "Programs need login turned on.")

_KEY_BYTES = 32
# The link stays in the browser's history, so it must be worthless soon.
_LINK_SECONDS = 10 * 60
_LINK_PURPOSE = b"theseus local sign-in link v1:"
_COOKIE_PURPOSE = b"theseus local session v1:"
_BEARER = "Bearer "

# What answers without proof. A task's webhook carries its own secret in the path.
_OPEN_PATHS = frozenset({SIGN_IN_PAGE, SIGN_IN_API, "/api/health", "/api/version"})
_SIGNED = re.compile(r"(?P<body>(?P<expires>[0-9]{1,12})\.[0-9a-f]{32})\.(?P<signature>[0-9a-f]{64})")
TASK_WEBHOOK = re.compile(r"^/api/tasks/[^/]+/webhook/[^/]+/?$")


def _key_path() -> str:
    from src.constants import DATA_DIR

    return os.path.join(DATA_DIR, KEY_FILE)


@functools.lru_cache(maxsize=1)
def _read_key(path: str) -> str:
    with open(path, encoding="ascii") as handle:
        key = handle.read().strip()
    if len(key) < _KEY_BYTES:
        raise RuntimeError(f"{path} does not hold a sign-in key. Delete it and restart Theseus.")
    return key


def ensure_key() -> None:
    """Create the key at the first start. Raises when it cannot be read."""
    path = _key_path()
    if not os.path.exists(path):
        atomic_write_text(path, secrets.token_urlsafe(_KEY_BYTES) + "\n", mode=0o600, reject_symlink=True)
    _read_key.cache_clear()
    _read_key(path)


def _same(given: str, expected: str) -> bool:
    return secrets.compare_digest(given.encode("utf-8", "surrogatepass"), expected.encode())


def _signature(purpose: bytes, body: str) -> str:
    return hmac.new(_read_key(_key_path()).encode(), purpose + body.encode(), hashlib.sha256).hexdigest()


def _signed(purpose: bytes, seconds: int) -> str:
    """A random value that Theseus recognises as its own until it expires."""
    body = f"{int(time.time()) + seconds}.{secrets.token_hex(16)}"
    return f"{body}.{_signature(purpose, body)}"


def _expiry(purpose: bytes, value: str) -> int | None:
    """When ``value`` ends. None when Theseus did not sign it for ``purpose``."""
    match = _SIGNED.fullmatch(value)
    try:
        if match is None or not _same(match["signature"], _signature(purpose, match["body"])):
            return None
    except OSError:
        return None
    return int(match["expires"])


def cookie_value() -> str:
    """A new session. The key cannot be derived from it."""
    return _signed(_COOKIE_PURPOSE, COOKIE_MAX_AGE_SECONDS)


# Kept in memory only, so codes from before this start are refused as well.
_STARTED = int(time.time())
_used_codes: dict[str, int] = {}
_used_codes_lock = threading.Lock()


def redeem(code: str) -> bool:
    """Whether ``code`` is from a current sign-in link. True only once for each."""
    expires = _expiry(_LINK_PURPOSE, code)
    if expires is None:
        return False
    now = int(time.time())
    with _used_codes_lock:
        for used in [used for used, until in _used_codes.items() if until < now]:
            del _used_codes[used]
        if not max(now, _STARTED + _LINK_SECONDS) <= expires <= now + _LINK_SECONDS or code in _used_codes:
            return False
        _used_codes[code] = expires
    return True


def is_proven(cookies: Mapping[str, str]) -> bool:
    """True when the request belongs to a session that a sign-in link opened."""
    expires = _expiry(_COOKIE_PURPOSE, cookies.get(COOKIE) or "")
    return expires is not None and expires >= time.time()


def _may_pass(connection: HTTPConnection) -> bool:
    path = get_application_route_path(connection.scope)
    if path in _OPEN_PATHS or path_is_route_or_child(path, "/static") or TASK_WEBHOOK.match(path):
        return True
    if is_cors_preflight(connection.scope.get("method", ""), connection.headers):
        return True
    if _same(connection.headers.get(INTERNAL_TOOL_HEADER, ""), INTERNAL_TOOL_TOKEN):
        return True
    return is_proven(connection.cookies)


class LocalOperatorMiddleware:
    """The only way in while login is off: every other request is refused."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "lifespan" or _may_pass(HTTPConnection(scope)):
            await self.app(scope, receive, send)
        elif scope["type"] == "websocket":
            await receive()
            await send({"type": "websocket.close", "code": 1008})
        else:
            await _refusal(scope)(scope, receive, send)


def _refusal(scope):
    path = get_application_route_path(scope)
    if scope["method"] not in ("GET", "HEAD") or path_is_route_or_child(path, "/api"):
        # Sign-ins at an outside service return to an API address. A page load
        # goes to the sign-in page and then continues there.
        if HTTPConnection(scope).headers.get("sec-fetch-mode") != "navigate" or scope["method"] != "GET":
            token = HTTPConnection(scope).headers.get("authorization", "").startswith(_BEARER + API_TOKEN_PREFIX)
            detail = LoginNeededForTokens.MESSAGE if token else NOT_SIGNED_IN
            return JSONResponse({"error": "Not signed in", "detail": detail}, status_code=401)
    query = scope.get("query_string", b"").decode("latin-1")
    target = quote(path + (f"?{query}" if query else ""), safe="")
    return RedirectResponse(with_asgi_root_path(scope, f"{SIGN_IN_PAGE}?next={target}"), status_code=302)


def sign_in_link(base_url: str) -> str:
    """A new link that signs one browser in. The code is after ``#``, so it is not sent to any log."""
    return f"{base_url.rstrip('/')}{SIGN_IN_PAGE}#code={_signed(_LINK_PURPOSE, _LINK_SECONDS)}"


def _link_command() -> str:
    command = "python -m src.local_operator"
    return f"docker compose exec odysseus {command}" if os.environ.get("APP_HOST_PORT") else command


def person_base_url() -> str:
    """Where the person's browser finds Theseus, as far as Theseus can tell.

    A container only knows its own port. The compose files name the host's port
    in ``APP_HOST_PORT``.
    """
    from src.constants import internal_api_base

    host_port = os.environ.get("APP_HOST_PORT")
    return f"http://localhost:{host_port}" if host_port else internal_api_base()


def startup_hint() -> str:
    """How the person signs in. The link only goes to a terminal, never to a log file."""
    if sys.stderr is not None and sys.stderr.isatty():
        return (f"Login is off. This link signs one browser in, within {_LINK_SECONDS // 60} minutes:\n  {sign_in_link(person_base_url())}\n"
                f"For another one, run: {_link_command()}")
    return f"Login is off. For the link that signs a browser in, run: {_link_command()}"


def main(argv: list[str] | None = None) -> int:
    from dotenv import load_dotenv

    load_dotenv(encoding="utf-8-sig")
    from src.owner_identity import login_is_off

    parser = argparse.ArgumentParser(
        prog="python -m src.local_operator",
        description="Show a link that signs one browser in while login is off.")
    parser.add_argument("--url", help="the address you open Theseus at")
    given = parser.parse_args(argv).url
    url = given or person_base_url()
    if not login_is_off():
        print(url)
        print("Login is on: sign in with your account.", file=sys.stderr)
        return 0
    try:
        print(sign_in_link(url))
    except FileNotFoundError:
        print(f"{_key_path()} does not exist yet. Start Theseus first.", file=sys.stderr)
        return 1
    if not given:
        print("If you open Theseus at another address, add it: --url http://ADDRESS:PORT", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

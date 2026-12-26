"""Proof that a request comes from the person who runs Theseus without a login.

With login off (``AUTH_ENABLED=false``, or ``LOCALHOST_BYPASS=true`` for this
machine) there is no account to sign in to. A network address does not tell who
asks: a command of the agent, a reverse proxy and the person's browser all reach
the app from this machine. So Theseus keeps a random key in its data folder,
which the agent's sandbox and file tools cannot read, and a request counts as
the person only when it proves knowledge of that key:

* a browser opens a sign-in link, which works once, and then holds a cookie;
* a script sends ``Authorization: Bearer <key>``.

How a request arrives plays no part, neither its address nor any forwarding
header. A proxy that signs people in may add the ``Authorization`` header after
it did so.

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

_KEY_BYTES = 32
# The link stays in the browser's history, so it must be worthless soon.
_LINK_SECONDS = 10 * 60
_LINK_PURPOSE = b"theseus local sign-in link v1:"
_COOKIE_PURPOSE = b"theseus local browser session v1"
_BEARER = "Bearer "

# What answers without proof. A task's webhook carries its own secret in the path.
_OPEN_PATHS = frozenset({SIGN_IN_PAGE, SIGN_IN_API, "/api/health", "/api/version"})
_LINK_CODE = re.compile(r"(?P<body>(?P<expires>[0-9]{1,12})\.[0-9a-f]{32})\.(?P<signature>[0-9a-f]{64})")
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


def cookie_value() -> str:
    """What a signed-in browser holds. The key cannot be derived from it."""
    return hmac.new(_read_key(_key_path()).encode(), _COOKIE_PURPOSE, hashlib.sha256).hexdigest()


def _same(given: str, expected: str) -> bool:
    return secrets.compare_digest(given.encode("utf-8", "surrogatepass"), expected.encode())


def _key_matches(given: str) -> bool:
    try:
        return _same(given, _read_key(_key_path()))
    except OSError:
        return False


def _link_signature(body: str) -> str:
    return hmac.new(_read_key(_key_path()).encode(), _LINK_PURPOSE + body.encode(), hashlib.sha256).hexdigest()


# Kept in memory only, so codes from before this start are refused as well.
_STARTED = int(time.time())
_used_codes: dict[str, int] = {}
_used_codes_lock = threading.Lock()


def redeem(code: str) -> bool:
    """Whether ``code`` is from a current sign-in link. True only once for each."""
    match = _LINK_CODE.fullmatch(code)
    if match is None:
        return False
    body, expires, signature = match["body"], int(match["expires"]), match["signature"]
    try:
        if not _same(signature, _link_signature(body)):
            return False
    except OSError:
        return False
    now = int(time.time())
    with _used_codes_lock:
        for used in [used for used, until in _used_codes.items() if until < now]:
            del _used_codes[used]
        if not max(now, _STARTED + _LINK_SECONDS) <= expires <= now + _LINK_SECONDS or body in _used_codes:
            return False
        _used_codes[body] = expires
    return True


def is_proven(headers: Mapping[str, str], cookies: Mapping[str, str]) -> bool:
    """True when the request proves that it is the person's own."""
    cookie = cookies.get(COOKIE)
    try:
        if cookie and _same(cookie, cookie_value()):
            return True
    except OSError:
        return False
    authorization = headers.get("authorization", "")
    return authorization.startswith(_BEARER) and _key_matches(authorization[len(_BEARER):].strip())


def _may_pass(connection: HTTPConnection) -> bool:
    path = get_application_route_path(connection.scope)
    if path in _OPEN_PATHS or path_is_route_or_child(path, "/static") or TASK_WEBHOOK.match(path):
        return True
    if is_cors_preflight(connection.scope.get("method", ""), connection.headers):
        return True
    if _same(connection.headers.get(INTERNAL_TOOL_HEADER, ""), INTERNAL_TOOL_TOKEN):
        return True
    return is_proven(connection.headers, connection.cookies)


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
            detail = LoginNeededForTokens.MESSAGE if token else "Open Theseus' sign-in link in this browser first."
            return JSONResponse({"error": "Not signed in", "detail": detail}, status_code=401)
    query = scope.get("query_string", b"").decode("latin-1")
    target = quote(path + (f"?{query}" if query else ""), safe="")
    return RedirectResponse(with_asgi_root_path(scope, f"{SIGN_IN_PAGE}?next={target}"), status_code=302)


def sign_in_link(base_url: str) -> str:
    """A new link that signs one browser in. The code is after ``#``, so it is not sent to any log."""
    body = f"{int(time.time()) + _LINK_SECONDS}.{secrets.token_hex(16)}"
    return f"{base_url.rstrip('/')}{SIGN_IN_PAGE}#code={body}.{_link_signature(body)}"


def startup_hint(base_url: str) -> str:
    """How the person signs in. The link only goes to a terminal, never to a log file."""
    if sys.stderr is not None and sys.stderr.isatty():
        return (f"Login is off. This link signs one browser in, within {_LINK_SECONDS // 60} minutes:\n  {sign_in_link(base_url)}\n"
                "For another one, run: python -m src.local_operator")
    return "Login is off. For the link that signs a browser in, run: python -m src.local_operator"


def main(argv: list[str] | None = None) -> int:
    from dotenv import load_dotenv

    load_dotenv(encoding="utf-8-sig")
    from src.constants import internal_api_base
    from src.owner_identity import login_is_off

    parser = argparse.ArgumentParser(
        prog="python -m src.local_operator",
        description="Show a link that signs one browser in while login is off.")
    parser.add_argument("--url", default=internal_api_base(), help="the address you open Theseus at")
    url = parser.parse_args(argv).url
    if not login_is_off():
        print(url)
        print("Login is on: sign in with your account.", file=sys.stderr)
        return 0
    try:
        print(sign_in_link(url))
    except FileNotFoundError:
        print(f"{_key_path()} does not exist yet. Start Theseus first.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

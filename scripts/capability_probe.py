"""One harmless capability probe, run in a child of scripts/test-capabilities.

    <python> -I -B scripts/capability_probe.py <probe> [argument]

It prints one report line. Only exception class names, errno names and fixed
hints leave this process: messages can carry paths, URLs or credentials.
Standard library only, apart from the package that a probe is about.
"""
from __future__ import annotations

import errno
import json
import sys

REPORT_MARKER = "@@capability-probe "
# Socket operations give up before the parent has to kill the probe.
SOCKET_SECONDS = 3


def _pytest_import() -> dict:
    import platform
    from importlib import metadata

    import pytest

    versions = {}
    for name in ("pytest", "pytest-asyncio", "pytest-xdist", "playwright", "fastapi", "httpx", "SQLAlchemy"):
        try:
            versions[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            versions[name] = None
    return {"python": platform.python_version(), "packages": versions, "pytest": pytest.__version__}


def _sqlite_file() -> dict:
    import os
    import sqlite3
    import tempfile

    with tempfile.TemporaryDirectory() as directory:
        connection = sqlite3.connect(os.path.join(directory, "probe.db"))
        try:
            connection.execute("create table probe (value integer)")
            connection.execute("insert into probe values (1)")
            connection.commit()
            assert connection.execute("select value from probe").fetchone() == (1,)
        finally:
            connection.close()
    return {"sqlite": sqlite3.sqlite_version}


def _python_child() -> dict:
    import subprocess

    done = subprocess.run([sys.executable, "-I", "-c", "print(42)"], capture_output=True, check=True)
    assert done.stdout.strip() == b"42"
    return {}


def _async_loop() -> dict:
    import asyncio

    asyncio.run(asyncio.sleep(0))
    return {}


def _async_thread() -> dict:
    import asyncio

    async def main() -> int:
        return await asyncio.to_thread(int, "7")

    assert asyncio.run(main()) == 7
    return {}


def _asgi_app(threaded: bool):
    from fastapi import FastAPI

    app = FastAPI()
    if threaded:
        def ready():
            return {"ready": True}
    else:
        async def ready():
            return {"ready": True}
    app.get("/ready")(ready)
    return app


def _asgi_request(threaded: bool) -> dict:
    import asyncio

    import httpx

    app = _asgi_app(threaded)

    async def main() -> int:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test.invalid") as client:
            return (await client.get("/ready")).status_code

    assert asyncio.run(main()) == 200
    return {}


def _asgi_testclient() -> dict:
    from fastapi.testclient import TestClient

    assert TestClient(_asgi_app(False)).get("/ready").status_code == 200
    return {}


def _transfer(sender, receiver) -> None:
    sender.settimeout(SOCKET_SECONDS)
    receiver.settimeout(SOCKET_SECONDS)
    sender.sendall(b"ok")
    assert receiver.recv(2) == b"ok"


def _unix_socketpair() -> dict:
    import socket

    left, right = socket.socketpair()
    with left, right:
        _transfer(left, right)
    return {}


def _unix_listener() -> dict:
    import os
    import socket
    import tempfile

    # A socket path may not exceed 107 bytes, so stay directly under /tmp.
    with tempfile.TemporaryDirectory(prefix="cap-", dir="/tmp") as directory:
        path = os.path.join(directory, "s")
        with socket.socket(socket.AF_UNIX) as server, socket.socket(socket.AF_UNIX) as client:
            server.settimeout(SOCKET_SECONDS)
            client.settimeout(SOCKET_SECONDS)
            server.bind(path)
            server.listen(1)
            client.connect(path)
            accepted, _ = server.accept()
            with accepted:
                _transfer(client, accepted)
    return {}


def _loopback_http() -> dict:
    import http.client
    import http.server
    import threading

    class Handler(http.server.BaseHTTPRequestHandler):
        timeout = SOCKET_SECONDS

        def do_GET(self):
            self.send_response(204)
            self.end_headers()

        def log_message(self, *args):
            pass

    with http.server.HTTPServer(("127.0.0.1", 0), Handler) as server:
        server.timeout = SOCKET_SECONDS
        thread = threading.Thread(target=server.handle_request, daemon=True)
        thread.start()
        # http.client ignores proxy variables, so this stays on the host.
        client = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=SOCKET_SECONDS)
        try:
            client.request("GET", "/")
            assert client.getresponse().status == 204
        finally:
            client.close()
            thread.join(SOCKET_SECONDS)
    return {}


def _browser_python() -> dict:
    from importlib import metadata

    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page()
            page.set_content("<title>ready</title>")
            assert page.title() == "ready"
            version = browser.version
        finally:
            browser.close()
    return {"browser": version, "playwright": metadata.version("playwright")}


def _postgres(socket_directory: str) -> dict:
    import psycopg2

    connection = psycopg2.connect(
        host=socket_directory, user="odysseus_test", dbname="postgres", connect_timeout=SOCKET_SECONDS
    )
    try:
        with connection.cursor() as cursor:
            cursor.execute("select 1")
            assert cursor.fetchone() == (1,)
        return {"server_version": connection.server_version}
    finally:
        connection.close()


PROBES = {
    "pytest_import": _pytest_import,
    "sqlite_file": _sqlite_file,
    "python_child": _python_child,
    "async_loop": _async_loop,
    "async_thread": _async_thread,
    "asgi_async": lambda: _asgi_request(False),
    "asgi_thread": lambda: _asgi_request(True),
    "asgi_testclient": _asgi_testclient,
    "unix_socketpair": _unix_socketpair,
    "unix_listener": _unix_listener,
    "loopback_http": _loopback_http,
    "browser_python": _browser_python,
    "postgres": _postgres,
}


def describe_error(error: BaseException) -> dict:
    """What may be published about a failure."""
    message = str(error)
    hint = None
    if "Executable doesn't exist" in message:
        hint = "browser_executable_missing"
    elif "Operation not permitted" in message or "Permission denied" in message:
        hint = "reported_not_permitted"
    number = getattr(error, "errno", None)
    return {
        "type": type(error).__name__,
        "errno": errno.errorcode.get(number) if isinstance(number, int) else None,
        "hint": hint,
    }


def report(probe, *arguments) -> int:
    try:
        payload, code = {"ok": True, "facts": probe(*arguments)}, 0
    except Exception as error:  # every failure is a result of the probe
        payload, code = {"ok": False, "error": describe_error(error)}, 1
    print(REPORT_MARKER + json.dumps(payload, sort_keys=True), flush=True)
    return code


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in PROBES:
        print("unknown probe", file=sys.stderr)
        return 2
    return report(PROBES[argv[0]], *argv[1:])


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

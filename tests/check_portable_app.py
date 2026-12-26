"""Check features of the portable Windows app that PyInstaller can break silently.

    python tests/check_portable_app.py http://127.0.0.1:7011 --start dist/Odysseus/Odysseus.exe

Sets one calendar reminder and one mail reminder that are due soon and waits
until the app has delivered both. Then checks that the Email tools connect, and
that CalDAV sync and ChromaDB get as far as a stand-in server. PyInstaller leaves out modules it cannot see
being imported, so this needs the packaged program
(tests/test_packaged_imports.py checks the source).

Runs in .github/workflows/worker-processes.yml with login on, as the app is
shipped, and creates the first account. So it needs an empty data folder.
"""
import argparse
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_running_workers import wait_until_ready  # noqa: E402

DELIVERY_LIMIT = 180
SCAN_SECONDS = 10
EVENT = "Portable app event"
MAIL = "Portable app mail"


class StandIn:
    """A server that records requests and knows just enough of ChromaDB."""

    def __init__(self, host: str) -> None:
        self.seen: list[str] = []
        seen = self.seen

        class Handler(BaseHTTPRequestHandler):
            def _answer(self):
                seen.append(f"{self.command} {self.path}")
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                known = {
                    "/heartbeat": {"nanosecond heartbeat": 1},
                    "/auth/identity": {"user_id": "", "tenant": "default_tenant", "databases": ["default_database"]},
                    "/tenants/default_tenant": {"name": "default_tenant"},
                    "/databases/default_database": {
                        "id": "00000000-0000-0000-0000-000000000000",
                        "name": "default_database", "tenant": "default_tenant",
                    },
                }
                path = self.path.partition("?")[0]
                answer = next((known[end] for end in known if path.endswith(end)), {})
                status = 200 if answer else 401
                body = json.dumps(answer).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = do_PROPFIND = do_OPTIONS = do_REPORT = _answer

            def log_message(self, *_args):
                pass

        self.server = ThreadingHTTPServer((host, 0), Handler)
        self.port = self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


def _own_address() -> str:
    """This computer's network address: the app refuses CalDAV on 127.0.0.1."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect(("192.0.2.1", 9))  # sends nothing
        return probe.getsockname()[0]


def _wait_for(what: str, probe, seconds: int = DELIVERY_LIMIT):
    deadline = time.monotonic() + seconds
    pause = threading.Event()
    while True:
        value = probe()
        if value:
            return value
        if time.monotonic() > deadline:
            raise SystemExit(f"Not within {seconds} seconds: {what}")
        pause.wait(1)


def sign_in(client: httpx.Client) -> None:
    account = {"username": "portable", "password": secrets.token_urlsafe(24)}
    client.post("/api/auth/setup", json=account).raise_for_status()
    client.post("/api/auth/login", json=account).raise_for_status()


def check_reminders(client: httpx.Client) -> None:
    client.post("/api/auth/settings", json={"reminder_scan_interval_seconds": SCAN_SECONDS}).raise_for_status()
    due = datetime.now(timezone.utc) + timedelta(seconds=60)
    client.post("/api/calendar/events", json={
        "summary": EVENT,
        "dtstart": (due + timedelta(minutes=10)).isoformat(),
        "dtend": (due + timedelta(minutes=40)).isoformat(),
        "reminder_minutes": 10,
    }).raise_for_status()
    client.post("/api/email/reminders", json={
        "remind_at": due.isoformat(), "uid": "1", "subject": MAIL, "sender": "someone@example.com",
    }).raise_for_status()

    waiting = client.get("/api/reminders/upcoming").raise_for_status().json()["reminders"]
    assert {r["source"] for r in waiting} == {"calendar", "email"}, waiting

    arrived = []

    def delivered():
        # The queue the browser polls. Reading it empties it.
        rows = client.get("/api/tasks/notifications").raise_for_status().json()["notifications"]
        arrived.extend(row["task_name"] for row in rows)
        return all(any(name in title for title in arrived) for name in (EVENT, MAIL))

    _wait_for("the calendar reminder and the mail reminder", delivered)
    print("The calendar reminder and the mail reminder were delivered.")


def check_email_tools(client: httpx.Client) -> None:
    def email_tools():
        tools = client.get("/api/mcp/tools").raise_for_status().json()
        return [tool["name"] for tool in tools if tool["server_id"] == "email"]

    print(f"{len(_wait_for('the built-in Email tools', email_tools))} Email tools are connected.")


def check_chromadb(chroma: StandIn) -> None:
    # The client asks for this only after all its parts were loaded.
    _wait_for("a ChromaDB heartbeat", lambda: any("heartbeat" in request for request in chroma.seen))
    print("The ChromaDB client reached its server.")


def check_caldav(client: httpx.Client) -> None:
    address = _own_address()
    server = StandIn(address)
    client.post("/api/calendar/config", json={
        "url": f"http://{address}:{server.port}/", "username": "someone", "password": "wrong",
    }).raise_for_status()
    before = len(server.seen)
    answer = client.post("/api/calendar/sync").raise_for_status().text
    if len(server.seen) == before:
        raise SystemExit(f"CalDAV sync never reached the server: {answer}")
    print("CalDAV sync reached its server.")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("url")
    parser.add_argument("--start", metavar="PROGRAM", required=True)
    options = parser.parse_args()
    chroma = StandIn("127.0.0.1")
    app = subprocess.Popen([options.start], env={
        **os.environ, "CHROMADB_HOST": "127.0.0.1", "CHROMADB_PORT": str(chroma.port),
        "ODYSSEUS_ALLOW_PRIVATE_CALDAV": "1",
    })
    try:
        with httpx.Client(base_url=options.url, timeout=120, trust_env=False) as client:
            wait_until_ready(client, app)
            sign_in(client)
            check_chromadb(chroma)
            check_caldav(client)
            check_email_tools(client)
            check_reminders(client)
    finally:
        app.kill()
        app.wait()


if __name__ == "__main__":
    main()

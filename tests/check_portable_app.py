"""Check that reminders and the Email tools work in the portable Windows app.

    python tests/check_portable_app.py http://127.0.0.1:7011 --start dist/Odysseus/Odysseus.exe

Sets one calendar reminder and one mail reminder that are due soon and waits
until the app has delivered both. PyInstaller leaves out modules it cannot see
being imported, so this needs the packaged program
(tests/test_packaged_imports.py checks the source).

Runs in .github/workflows/worker-processes.yml with login on, as the app is
shipped, and creates the first account. So it needs an empty data folder.
"""
import argparse
import secrets
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_running_workers import wait_until_ready  # noqa: E402

DELIVERY_LIMIT = 180
SCAN_SECONDS = 10
EVENT = "Portable app event"
MAIL = "Portable app mail"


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


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("url")
    parser.add_argument("--start", metavar="PROGRAM")
    options = parser.parse_args()
    app = subprocess.Popen([options.start]) if options.start else None
    try:
        with httpx.Client(base_url=options.url, timeout=120, trust_env=False) as client:
            wait_until_ready(client)
            sign_in(client)
            check_email_tools(client)
            check_reminders(client)
    finally:
        if app is not None:
            app.kill()
            app.wait()


if __name__ == "__main__":
    main()

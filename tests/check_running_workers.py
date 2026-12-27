"""Sharpen pictures on an installed Theseus: the Docker image or the portable Windows app.

    python tests/check_running_workers.py http://localhost:7011 \
        --link-command "docker compose exec -T odysseus python -m src.local_operator"
    python tests/check_running_workers.py http://127.0.0.1:7011 --start dist/Odysseus/Odysseus.exe \
        --link-command "python -m src.local_operator"

Runs in .github/workflows/worker-processes.yml, against an app without accounts.
It signs in as a person does, with the link that the command shows.
"""
import argparse
import base64
import io
import shlex
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
from PIL import Image

START_LIMIT = 300
REQUESTS = 4


def wait_until_ready(client: httpx.Client, app: subprocess.Popen | None = None) -> None:
    deadline = time.monotonic() + START_LIMIT
    pause = threading.Event()
    while True:
        try:
            if client.get("/api/health").status_code == 200:
                return
        except httpx.HTTPError:
            pass
        if app is not None and app.poll() is not None:
            raise SystemExit(f"The app ended with code {app.returncode} before it was ready.")
        if time.monotonic() > deadline:
            raise SystemExit("The app did not start.")
        pause.wait(1)


def sign_in(client: httpx.Client, link_command: str) -> None:
    link = subprocess.run(shlex.split(link_command), check=True, stdout=subprocess.PIPE, text=True).stdout.strip()
    page, _, code = link.partition("#code=")
    assert page == str(client.base_url.join("/local-sign-in")), f"The link leads to {page}."
    client.get(page).raise_for_status()
    client.post("/api/auth/local", json={"code": code}).raise_for_status()


def check(client: httpx.Client) -> None:
    picture = io.BytesIO()
    Image.effect_noise((1600, 1200), 60).convert("RGB").save(picture, "PNG")
    body = {"image": base64.b64encode(picture.getvalue()).decode(), "amount": 50}

    def sharpen(_: int) -> tuple[int, int]:
        answer = client.post("/api/image/sharpen", json=body).raise_for_status()
        return Image.open(io.BytesIO(base64.b64decode(answer.json()["image"]))).size

    with ThreadPoolExecutor(REQUESTS) as pool:
        assert list(pool.map(sharpen, range(REQUESTS))) == [(1600, 1200)] * REQUESTS
    (state,) = client.get("/api/diagnostics/workers").raise_for_status().json()["workers"]
    assert (state["workers_started"], state["workers_ended_unexpectedly"], state["accepted"]) == (1, 0, 0), state
    print(f"{REQUESTS} pictures of {len(body['image'])} bytes, one worker process.")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("url")
    parser.add_argument("--start", metavar="PROGRAM")
    parser.add_argument("--link-command", required=True, metavar="COMMAND", help="prints a sign-in link of this app")
    options = parser.parse_args()
    app = subprocess.Popen([options.start]) if options.start else None
    try:
        with httpx.Client(base_url=options.url, timeout=120, trust_env=False) as client:
            wait_until_ready(client, app)
            sign_in(client, options.link_command)
            check(client)
    finally:
        if app is not None:
            app.kill()
            app.wait()


if __name__ == "__main__":
    main()

"""Sharpening on the running app: a lost worker, large pictures and bad connections."""
import base64
import io
import json
import os
import signal
import socket
import sys
import threading
import time
from contextlib import contextmanager
from urllib.parse import urlsplit

import httpx
import pytest
from PIL import Image

from src import process_lifecycle, process_ownership
from tests.helpers.live_app import SESSION_COOKIE, Background, HeldProvider, LiveApp

pytestmark = pytest.mark.skipif(os.name == "nt", reason="LiveApp stops the app with POSIX signals")
LIMIT = 30


def picture(size):
    # Noise does not compress, so saving the result takes seconds.
    out = io.BytesIO()
    Image.effect_noise(size, 80).convert("RGB").save(out, "PNG", compress_level=1)
    return {"image": base64.b64encode(out.getvalue()).decode(), "amount": 50}


@pytest.fixture(scope="module")
def large():
    return picture((5000, 3000))


@pytest.fixture(scope="module")
def small():
    return picture((20, 20))


@pytest.fixture(scope="module")
def provider():
    held = HeldProvider()
    yield held
    held.close()


@pytest.fixture(scope="module")
def app(provider):
    live = LiveApp(provider)
    yield live
    live.close()


def eventually(check):
    deadline = time.monotonic() + LIMIT
    pause = threading.Event()
    while not (value := check()):
        assert time.monotonic() < deadline, "it did not happen"
        pause.wait(0.02)
    return value


def diagnostics(app):
    with app.client(timeout=LIMIT) as client:
        return client.get("/api/diagnostics/workers").raise_for_status().json()["workers"][0]


def sharpen(app, body, timeout=LIMIT):
    with app.client(timeout=timeout) as client:
        return client.post("/api/image/sharpen", json=body)


@contextmanager
def settings(app, **values):
    from src.settings import DEFAULT_SETTINGS

    with app.client() as client:
        client.post("/api/auth/settings", json=values).raise_for_status()
        try:
            yield
        finally:
            client.post("/api/auth/settings",
                        json={key: DEFAULT_SETTINGS[key] for key in values}).raise_for_status()


@contextmanager
def connection(app, *headers, body=b""):
    """Send a request by hand, so that a test decides what follows, if anything."""
    address = urlsplit(app.url)
    with socket.socket() as opened:
        opened.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 65536)
        opened.settimeout(LIMIT)
        opened.connect((address.hostname, address.port))
        opened.sendall("\r\n".join(("POST /api/image/sharpen HTTP/1.1", "Host: app", f"Cookie: {SESSION_COOKIE}",
                                    *headers, "", "")).encode() + body)
        yield opened


def status_of(opened):
    return int(opened.recv(65536).split()[1])


def is_free(app):
    state = diagnostics(app)
    return not state["accepted"] and not state["accepted_bytes"] and not list(app.data_dir.glob("workers/*/*/"))


def sharpening(app, body):
    """Start a sharpen and wait until a worker is busy with it."""
    before = len(diagnostics(app)["recent_work"])
    request = Background(lambda: sharpen(app, body))
    state = eventually(lambda: (s := diagnostics(app))["accepted"] and s["workers"] and s["workers"][0]["works"]
                       and not s["waiting"] and len(s["recent_work"]) == before and s)
    return request, state["workers"][0]["pid"]


def ended(pid):
    return process_ownership.start_token(pid) is None or process_lifecycle.is_zombie(pid)


def works(app, body):
    answer = sharpen(app, body)
    return answer.status_code == 200 and Image.open(io.BytesIO(base64.b64decode(answer.json()["image"]))).size


def test_losing_the_worker_fails_one_request_and_nothing_else(app, large, small):
    request, pid = sharpening(app, large)
    with app.client() as client:
        session = client.post("/api/session", data={
            "name": "during", "endpoint_id": "fake", "model": "fake", "skip_validation": "true"}).json()["id"]
        chat = client.post("/api/chat_stream", data={"session": session, "message": "hello"})
        assert request.running
        os.kill(pid, signal.SIGKILL)
    answer = request.result()
    assert answer.status_code == 503
    assert "stopped unexpectedly" in answer.json()["detail"]
    assert chat.status_code == 200 and "hello" in chat.text
    assert works(app, small) == (20, 20)
    assert diagnostics(app)["ended_workers"][-1]["reason"] == "crashed"


def test_leaving_the_page_ends_the_worker(app, large, small):
    works(app, small)
    with pytest.raises(httpx.TimeoutException):
        sharpen(app, large, timeout=httpx.Timeout(LIMIT, read=0.5))
    state = eventually(lambda: (s := diagnostics(app))["recent_work"][-1]["outcome"] == "cancelled" and s)
    assert ended(state["recent_work"][-1]["pid"])
    assert works(app, small) == (20, 20)


def test_the_time_limit_in_settings_ends_the_worker(app, large, small):
    with settings(app, local_image_tool_timeout_seconds=1):
        answer = sharpen(app, large)
        assert answer.status_code == 504
        assert "time limit" in answer.json()["detail"]
        assert ended(diagnostics(app)["recent_work"][-1]["pid"])
    assert works(app, small) == (20, 20)


def peak_memory(app):
    with open(f"/proc/{app.pid}/status") as status:
        return next(int(line.split()[1]) for line in status if line.startswith("VmHWM")) * 1024


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
def test_large_pictures_at_once_do_not_go_through_the_memory_of_the_app(app, small):
    """Six uploads and six results, together about 200 MB."""
    out = io.BytesIO()
    Image.effect_noise((3000, 2000), 80).convert("RGB").save(out, "PNG", compress_level=0)
    body = json.dumps({"image": base64.b64encode(out.getvalue()).decode()}).encode()
    assert len(body) > 20_000_000

    def send():
        with app.client() as client, client.stream(
                "POST", "/api/image/sharpen", content=body, headers={"Content-Type": "application/json"}) as answer:
            return answer.status_code, sum(map(len, answer.iter_bytes()))

    works(app, small)
    with open(f"/proc/{app.pid}/clear_refs", "w") as reset:
        reset.write("5")
    before = peak_memory(app)
    requests = [Background(send) for _ in range(6)]
    while any(request.running for request in requests):
        assert app.answers_unrelated_request()
    assert all(status == 200 and size > 5_000_000 for status, size in (r.result() for r in requests))
    # Before pictures were streamed, this grew by about 170 MB.
    assert peak_memory(app) - before < 2 * len(body)
    eventually(lambda: is_free(app))


def test_a_request_without_a_place_is_refused_before_it_sends_its_picture(app, small):
    with connection(app, "Content-Length: 999999999") as too_large:
        assert status_of(too_large) == 413
    with settings(app, compute_queue_max_mb=1):
        with connection(app, "Content-Length: 900000", body=b"{"):
            eventually(lambda: diagnostics(app)["accepted_bytes"] == 900000)
            with connection(app, "Content-Length: 900000") as refused:
                assert status_of(refused) == 503
            assert works(app, small) == (20, 20)  # this one still fits
        eventually(lambda: is_free(app))  # the browser left in the middle of its upload
        assert diagnostics(app)["recent_work"][-1]["outcome"] == "cancelled"


def test_an_upload_of_unknown_size_is_stopped_at_the_limit(app, small):
    piece = b"80000\r\n" + b" " * 0x80000 + b"\r\n"
    with settings(app, compute_input_max_mb=1):
        with connection(app, "Transfer-Encoding: chunked", body=piece * 2 + b"1\r\n \r\n") as opened:
            assert status_of(opened) == 413
        body = json.dumps(small).encode()
        with connection(app, "Transfer-Encoding: chunked",
                        body=b"%x\r\n%s\r\n0\r\n\r\n" % (len(body), body)) as opened:
            assert status_of(opened) == 200
    eventually(lambda: is_free(app))


def test_a_browser_that_stalls_loses_its_place(app, large, small):
    with settings(app, compute_transfer_stall_seconds=1):
        with connection(app, "Content-Length: 900000", body=b"{") as uploading:
            assert status_of(uploading) == 408
        body = json.dumps(large).encode()
        with connection(app, f"Content-Length: {len(body)}", body=body):
            eventually(lambda: diagnostics(app)["recent_work"][-1]["outcome"] == "done")
            eventually(lambda: is_free(app))  # it never read its result
    assert works(app, small) == (20, 20)


def test_neither_a_restart_nor_a_crash_leaves_a_worker(app, large, small):
    data = app.data_dir / "workers"
    works(app, small)
    pid = diagnostics(app)["workers"][0]["pid"]
    app.stop()
    assert ended(pid)
    assert list(data.iterdir()) == []

    app.start()
    request, pid = sharpening(app, large)
    app.kill()
    with pytest.raises(httpx.HTTPError):
        request.result()
    eventually(lambda: ended(pid))
    assert json.loads(next(data.glob("*/app.json")).read_text())["pid"]
    app.start()
    eventually(lambda: list(data.iterdir()) == [])
    assert works(app, small) == (20, 20)

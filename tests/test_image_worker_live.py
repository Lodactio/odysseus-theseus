"""Sharpening on the running app, when its worker process is lost or stopped."""
import base64
import io
import json
import os
import signal
import threading
import time

import httpx
import pytest
from PIL import Image

from src import process_lifecycle, process_ownership
from tests.helpers.live_app import Background, HeldProvider, LiveApp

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
    with app.client() as client:
        client.post("/api/auth/settings", json={"local_image_tool_timeout_seconds": 1}).raise_for_status()
        try:
            answer = sharpen(app, large)
            assert answer.status_code == 504
            assert "time limit" in answer.json()["detail"]
            assert ended(diagnostics(app)["recent_work"][-1]["pid"])
        finally:
            client.post("/api/auth/settings", json={"local_image_tool_timeout_seconds": 600}).raise_for_status()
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

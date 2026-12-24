"""Using the app must not stop background work; a chat only goes first at the model.

Runs the real app; see ``tests/helpers/live_app.py``.
"""
import threading
import time

import pytest

from tests.helpers.live_app import Background, HeldProvider, LiveApp

CHAT = "/v1/chat/completions"
SETTLE_SECONDS = 1.0  # the pause looks for activity every 0.25 seconds
RUN_LIMIT_SECONDS = 60.0


@pytest.fixture(scope="module")
def provider():
    server = HeldProvider()
    yield server
    server.close()


@pytest.fixture(scope="module")
def app(provider):
    server = LiveApp(provider)
    yield server
    server.close()


@pytest.fixture
def client(app, provider):
    with app.client() as http:
        yield http
        provider.stop_holding()


def _start_task(client, provider, marker, **fields) -> str:
    response = client.post("/api/tasks", json={
        "name": marker, "prompt": f"Write about {marker}", "schedule": "daily",
        "scheduled_time": "03:00", "model": "fake",
        "endpoint_url": f"{provider.url}/v1", **fields,
    })
    response.raise_for_status()
    task = response.json()
    task_id = task.get("id") or task["task"]["id"]
    client.post(f"/api/tasks/{task_id}/run").raise_for_status()
    return task_id


def _runs(client, task_id) -> list[dict]:
    body = client.get(f"/api/tasks/{task_id}/runs").json()
    return body["runs"] if isinstance(body, dict) else body


def _finished_run(client, task_id) -> dict:
    deadline = time.monotonic() + RUN_LIMIT_SECONDS
    pause = threading.Event()
    while time.monotonic() < deadline:
        runs = _runs(client, task_id)
        if runs and runs[0]["status"] not in ("queued", "running"):
            assert len(runs) == 1
            return runs[0]
        pause.wait(0.1)
    raise AssertionError(f"the run did not finish: {_runs(client, task_id)}")


def _use_the_app(client) -> None:
    client.post("/api/activity/heartbeat").raise_for_status()
    client.get("/api/calendar/events", params={
        "start": "2026-12-01T00:00:00", "end": "2026-12-31T00:00:00"}).raise_for_status()
    threading.Event().wait(SETTLE_SECONDS)


def _chat(client, message):
    session = client.post("/api/session", data={
        "name": "chat", "endpoint_id": "fake", "model": "fake", "skip_validation": "true"}).json()["id"]
    return Background(lambda: client.post("/api/chat_stream", data={
        "message": message, "session": session, "mode": "chat"}))


@pytest.mark.parametrize("task_type", ["llm", "research"])
def test_opening_the_calendar_leaves_a_task_running(app, provider, client, task_type):
    marker = f"otters-{task_type}"
    provider.holding = True
    task_id = _start_task(client, provider, marker, task_type=task_type)
    held = provider.next_request(CHAT, marker)

    _use_the_app(client)

    assert [run["status"] for run in _runs(client, task_id)] == ["running"]
    held.release()
    provider.stop_holding()
    run = _finished_run(client, task_id)
    assert run["status"] == "success", (run, app.log_tail())


@pytest.mark.parametrize("task_type", ["llm", "research"])
def test_chat_goes_first_and_the_interrupted_call_is_repeated(app, provider, client, task_type):
    marker = f"badgers-{task_type}"
    provider.holding = True
    task_id = _start_task(client, provider, marker, task_type=task_type)
    interrupted = provider.next_request(CHAT, marker)

    chat = _chat(client, "Tell me about Paris")
    # The model still holds the background call, so the chat did not wait for it.
    provider.next_request(CHAT, "Paris").release()
    assert "hello" in chat.result().text

    repeated = provider.next_request(CHAT, marker)
    assert repeated.body == interrupted.body
    interrupted.release()
    repeated.release()
    provider.stop_holding()
    run = _finished_run(client, task_id)
    assert run["status"] == "success", (run, app.log_tail())


def test_stop_still_stops_a_run(app, provider, client):
    provider.holding = True
    task_id = _start_task(client, provider, "herons")
    provider.next_request(CHAT, "herons")

    client.post(f"/api/tasks/{task_id}/stop").raise_for_status()

    run = _finished_run(client, task_id)
    assert (run["status"], run["error"]) == ("aborted", "Stopped by user")


def test_pause_setting_brings_the_old_behaviour_back(app, provider, client):
    provider.holding = True
    task_id = _start_task(client, provider, "falcons")
    provider.next_request(CHAT, "falcons")
    client.post("/api/auth/settings", json={"pause_background_while_active": True}).raise_for_status()
    try:
        assert client.get("/api/calendar/events", params={
            "start": "2026-12-01T00:00:00", "end": "2026-12-31T00:00:00"}).status_code == 200
        assert _finished_run(client, task_id)["status"] == "aborted"
    finally:
        client.post("/api/auth/settings", json={"pause_background_while_active": False}).raise_for_status()

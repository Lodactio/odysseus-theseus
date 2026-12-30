"""With login off, the sign-in decides who may reach work, not whether it goes on."""
import hashlib
import hmac
import subprocess
import sys
import time

import pytest

from src.local_operator import _COOKIE_PURPOSE, COOKIE, KEY_FILE
from tests.helpers.live_app import _LOCAL_KEY, ROOT, HeldProvider, LiveApp
from tests.helpers.live_research import ResearchModel

LIMIT = 40


def _wait(call):
    deadline = time.monotonic() + LIMIT
    while time.monotonic() < deadline:
        value = call()
        if value:
            return value
        time.sleep(0.2)  # real-wait: polls the app, which runs in another process
    raise AssertionError("it did not happen in time")


def _short_session(app, seconds):
    """A browser whose sign-in ends in ``seconds``."""
    body = f"{int(time.time()) + seconds}.{'1' * 32}"
    signature = hmac.new(_LOCAL_KEY.encode(), _COOKIE_PURPOSE + body.encode(), hashlib.sha256).hexdigest()
    client = app.client(timeout=LIMIT)
    client.cookies.clear()
    client.cookies.set(COOKIE, f"{body}.{signature}")
    return client


def _chat(client, provider_url):
    answer = client.post("/api/session", data={
        "name": "chat", "endpoint_url": f"{provider_url}/v1/chat/completions", "model": "fake"})
    assert answer.status_code == 200, answer.text
    return answer.json()["id"]


def test_a_chat_goes_on_after_its_browser_left_and_its_sign_in_ended():
    provider = HeldProvider()
    app = LiveApp(provider)
    try:
        with _short_session(app, 6) as leaving:
            chat = _chat(leaving, provider.url)
            provider.holding = True
            with leaving.stream("POST", "/api/chat_stream", data={"message": "a long task", "session": chat}) as stream:
                assert stream.status_code == 200
                _wait(lambda: not provider.arrivals.empty())
            _wait(lambda: leaving.get(f"/api/chat/stream_status/{chat}").status_code == 401)
            assert leaving.get(f"/api/chat/resume/{chat}").status_code == 401
            assert leaving.post(f"/api/chat/stop/{chat}").status_code == 401

        with app.client(timeout=LIMIT) as back:
            assert back.get(f"/api/chat/stream_status/{chat}").json()["status"] == "streaming"
            with back.stream("GET", f"/api/chat/resume/{chat}", params={"since": 0}) as resumed:
                assert resumed.status_code == 200
                provider.stop_holding()
                assert "hello" in resumed.read().decode()
            messages = back.get(f"/api/history/{chat}").json()["history"]
            assert [m["role"] for m in messages] == ["user", "assistant"], messages
            assert "hello" in messages[-1]["content"]
    finally:
        app.close()
        provider.close()


def test_a_scheduled_task_goes_on_after_the_sign_in_that_made_it_ended():
    provider = HeldProvider()
    app = LiveApp(provider)
    try:
        with _short_session(app, 6) as leaving:
            made = leaving.post("/api/tasks", json={
                "name": "Report", "prompt": "write the report", "schedule": "daily", "scheduled_time": "03:00",
                "model": "fake", "endpoint_url": f"{provider.url}/v1/chat/completions"})
            assert made.status_code == 200, made.text
            task = made.json().get("id") or made.json()["task"]["id"]
            provider.holding = True
            assert leaving.post(f"/api/tasks/{task}/run").status_code == 200
            _wait(lambda: not provider.arrivals.empty())
            _wait(lambda: leaving.get(f"/api/tasks/{task}/runs").status_code == 401)

        with app.client(timeout=LIMIT) as back:
            def newest():
                runs = back.get(f"/api/tasks/{task}/runs").json()
                return (runs["runs"] if isinstance(runs, dict) else runs)[0]
            assert newest()["status"] == "running"
            provider.stop_holding()
            done = _wait(lambda: newest()["status"] != "running" and newest())
            assert done["status"] == "success" and "hello" in done["result"], done
    finally:
        app.close()
        provider.close()


@pytest.mark.parametrize("ending", ["kill", "stop"])
def test_research_goes_on_after_every_browser_was_signed_out(ending):
    model = ResearchModel()
    provider = HeldProvider(model.answer)
    app = LiveApp(provider, module="tests.helpers.live_research:app")
    try:
        with app.client() as client:
            client.post("/api/auth/settings", json={"job_claim_seconds": 10, "job_claim_renew_seconds": 1})
            model.hold_round = 2
            started = client.post("/api/research/start", json={
                "query": "Compare each topic of the topic list with facts", "max_rounds": 2})
            assert started.status_code == 200, started.text
            research = started.json()["session_id"]
            assert model.held.wait(LIMIT), app.log_tail()

        getattr(app, ending)()
        (app.data_dir / KEY_FILE).unlink()
        model.release()
        app.start()

        with app.client() as before:
            assert before.get(f"/api/research/status/{research}").status_code == 401
            link = subprocess.run([sys.executable, "-m", "src.local_operator"], cwd=ROOT, env=app._env,
                                  check=True, capture_output=True, text=True, timeout=60).stdout
            before.cookies.clear()
            code = link.strip().partition("#code=")[2]
            assert before.post("/api/auth/local", json={"code": code}).status_code == 200
            _wait(lambda: before.get(f"/api/research/status/{research}").json()["status"] == "done")
            result = before.post(f"/api/research/result-peek/{research}").json()["result"]
            assert "It covers topic 1. It covers topic 2." in result, app.log_tail()
    finally:
        model.release()
        app.close()
        provider.close()

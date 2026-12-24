"""Deep research in the real app goes on after the app was killed or restarted."""
import time

import pytest

from tests.helpers.live_app import HeldProvider, LiveApp
from tests.helpers.live_research import ResearchModel

QUESTION = "Compare each topic of the topic list with facts"


@pytest.fixture
def model():
    model = ResearchModel()
    yield model
    model.release()


@pytest.fixture
def app(model):
    provider = HeldProvider(model.answer)
    running = LiveApp(provider, module="tests.helpers.live_research:app")
    yield running
    model.release()
    running.close()
    provider.close()


def _wait(call, limit=40, pause=0.2):
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        value = call()
        if value:
            return value
        time.sleep(pause)  # real-wait: polls the app, which runs in another process
    raise AssertionError("it did not happen in time")


@pytest.mark.parametrize("ending", ["kill", "stop"])
def test_research_resumes_after_the_last_finished_round(app, model, ending):
    with app.client() as client:
        client.post("/api/auth/settings", json={"job_claim_seconds": 10, "job_claim_renew_seconds": 1})
        chat = client.post("/api/session", data={
            "name": "origin", "endpoint_url": f"{app._env['HELD_PROVIDER']}/v1/chat/completions", "model": "fake",
        }).json()["id"]
        model.hold_round = 3
        request = {"query": QUESTION, "max_rounds": 3, "origin_chat_id": chat, "repeat_key": "once"}
        started = client.post("/api/research/start", json=request)
        assert started.status_code == 200, started.text
        research = started.json()["session_id"]
        # A client that got no answer asks again.
        assert client.post("/api/research/start", json=request).json()["session_id"] == research
        assert client.post("/api/research/start", json={**request, "query": "Another one"}).status_code == 400

        assert model.held.wait(60), app.log_tail()

        def saved_round_three():
            events = client.get(f"/api/research/events/{research}").json()
            last = events["events"][-1]
            return events if last.get("round") == 3 and last.get("queries") else None
        seen = _wait(saved_round_three)

    getattr(app, ending)()
    model.release()
    app.start()

    with app.client() as client:
        status = client.get(f"/api/research/status/{research}").json()
        assert status["status"] == "running", app.log_tail()
        assert [job["session_id"] for job in client.get("/api/research/active").json()["active"]] == [research]
        _wait(lambda: client.get(f"/api/research/status/{research}").json()["status"] != "running")
        result = client.post(f"/api/research/result-peek/{research}").json()
        assert "It covers topic 1. It covers topic 2. It covers topic 3." in result["result"], app.log_tail()
        assert len(result["sources"]) == 3

        # The first two rounds were not repeated.
        assert model.count("You are a research strategist") == 1
        assert [q for q in model.searches if q.startswith("topic")] == ["topic 1", "topic 2", "topic 3", "topic 3"]
        later = client.get(f"/api/research/events/{research}", params={"after": seen["last"]}).json()
        assert later["status"] == "done"
        assert later["events"][0]["number"] == seen["last"] + 1
        assert {e["round"] for e in later["events"] if e.get("round")} == {3}

        # The chat that asked still gets its answer.
        # Polled slowly: the summary waits while someone is using the app.
        def answered():
            job, = client.get(f"/api/research/chat-jobs/{chat}").json()["jobs"]
            return job["status"] == "delivered" and job["message"]["content"]
        assert f"#research-{research}" in _wait(answered, pause=2)

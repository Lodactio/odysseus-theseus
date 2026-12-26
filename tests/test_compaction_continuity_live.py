"""Mid-run compaction in the running app: trim, fallback, save and reload.

A stand-in model asks for files over several rounds, so the agent compacts and
then trims in the middle of the run.
"""
import json
import subprocess
import sys

import pytest

from tests.helpers.live_app import LiveApp
from tests.helpers.model_server import ModelServer, events

SUMMARY = "STANDINSUMMARY"
REQUEST = "CURRENTREQUEST"
WINDOW = 16000
_ENDPOINTS = """
from core.database import ModelEndpoint, SessionLocal
db = SessionLocal()
first = db.get(ModelEndpoint, "fake")
first.supports_tools = True
db.add(ModelEndpoint(id="two", name="Two", base_url=first.base_url, cached_models='["backup"]',
                     is_enabled=True, endpoint_kind="local", supports_tools=True))
db.commit()
"""


def _json(text):
    return 200, "application/json", json.dumps({"choices": [
        {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": text}}]}).encode()


class Model:
    """Asks for ``rounds`` batches of ``calls`` files, then answers."""

    def __init__(self, workspace, rounds, calls, *, primary_fails_after=False):
        self.paths = [workspace / f"f{i}.txt" for i in range(rounds * calls)]
        for index, path in enumerate(self.paths):
            path.write_text(f"MARK{index}X " + "word " * 1500)
        self.rounds, self.calls, self.primary_fails_after = rounds, calls, primary_fails_after
        self.asked = 0
        self.working = False
        self.answered = []  # (model, payload) of each streamed reply

    def __call__(self, payload):
        if "summarizing a conversation" in str(payload["messages"][0].get("content")):
            return _json(SUMMARY)
        if not payload.get("stream"):
            return _json("title")
        if self.primary_fails_after and self.asked == self.rounds and payload["model"] == "fake":
            return 503, "application/json", b'{"error":{"message":"overloaded"}}'
        self.answered.append((payload["model"], payload))
        delta, finish = {"content": "FINALANSWER"}, "stop"
        if self.working and self.asked < self.rounds:
            first = self.asked * self.calls
            self.asked += 1
            delta, finish = {"tool_calls": [
                {"index": n, "id": f"call_{first + n}", "type": "function", "function": {
                    "name": "read_file",
                    "arguments": json.dumps({"path": str(self.paths[first + n])})}}
                for n in range(self.calls)]}, "tool_calls"
        return events([{"choices": [{"index": 0, "delta": delta}]},
                       {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]}])


def _history(client, session_id):
    body = client.get(f"/api/history/{session_id}").json()
    return [(m["role"], m["content"]) for m in body.get("history", body.get("messages", []))]


@pytest.mark.parametrize("rounds,calls,fallback", [(3, 2, False), (3, 2, True), (1, 8, False)],
                         ids=["rounds", "fallback", "one-big-batch"])
def test_compacted_run_survives_trim_save_and_reload(tmp_path, rounds, calls, fallback):
    model = Model(tmp_path, rounds, calls, primary_fails_after=fallback)
    server = ModelServer(context_length=WINDOW)
    server.answers = [model] * 200
    app = LiveApp(server)
    try:
        subprocess.run([sys.executable, "-c", _ENDPOINTS], env=app._env, check=True)
        with app.client() as client:
            if fallback:
                for key, value in (("foreground_fallback_enabled", True),
                                   ("foreground_model_fallbacks",
                                    [{"endpoint_id": "two", "model": "backup"}])):
                    client.put(f"/api/prefs/{key}", json={"value": value}).raise_for_status()
            session_id = client.post("/api/session", data={
                "name": "chat", "endpoint_id": "fake", "model": "fake",
                "skip_validation": "true"}).json()["id"]

            def send(message):
                client.post("/api/chat_stream", data={
                    "message": message, "session": session_id, "mode": "agent",
                    "workspace": str(tmp_path)}).raise_for_status()

            for turn in range(3):
                send(f"PRIOR{turn} say hello " + "chatter " * 150)
            model.working = True
            send(f"{REQUEST}: use read_file to read the files f0.txt onwards in {tmp_path} and report.")
            model.working = False

            route, last = model.answered[-1]
            sent = json.dumps(last["messages"])
            assert route == ("backup" if fallback else "fake")
            assert SUMMARY in sent and REQUEST in sent
            for index in range(rounds * calls):
                assert f"MARK{index}X" in sent
            before = _history(client, session_id)

        app.stop()
        app.start()
        with app.client() as client:
            assert _history(client, session_id) == before
            roles = [role for role, _ in before]
            assert roles.count("user") == 4 and roles.count("system") == 1
            send("NEXTTURN")
        after_reload = json.dumps(model.answered[-1][1]["messages"])
        assert SUMMARY in after_reload and REQUEST in after_reload and "NEXTTURN" in after_reload
    finally:
        app.close()
        server.close()

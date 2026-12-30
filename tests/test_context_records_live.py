"""Records of model requests, through the real app and its chat endpoint."""
import hashlib
import json

import pytest

from src.memory import memory_version
from tests.helpers.live_app import LiveApp
from tests.helpers.model_server import ModelServer, openai_answer


@pytest.fixture(scope="module")
def server():
    stand_in = ModelServer(context_length=8192)
    yield stand_in
    stand_in.close()


@pytest.fixture(scope="module")
def app(server):
    running = LiveApp(server)
    yield running
    running.close()


@pytest.fixture
def client(app, server):
    server.bodies.clear()
    server.answers.clear()
    with app.client() as http:
        yield http


def _new_chat(client, model="fake"):
    response = client.post("/api/session", data={
        "name": "chat", "endpoint_id": "fake", "model": model, "skip_validation": "true"})
    response.raise_for_status()
    return response.json()["id"]


def _send(client, session, message, **options):
    response = client.post("/api/chat_stream", data={"message": message, "session": session, **options})
    response.raise_for_status()
    assert "hello" in response.text


def _records(client, session):
    """Every record of the chat, oldest first."""
    response = client.get("/api/context-records", params={"session_id": session})
    response.raise_for_status()
    return [client.get(f"/api/context-records/{entry['id']}").json()
            for entry in reversed(response.json()["records"])]


def _sha(value):
    return hashlib.sha256(value if isinstance(value, bytes) else value.encode()).hexdigest()


def _assert_matches(record, server, messages):
    """Each message is either in the body that was sent, or listed as left out."""
    manifest = record["manifest"]
    [body] = [body for body in server.bodies if _sha(body) == manifest["body_sha256"]]
    sent = "\0".join(str(part.get("content")) for part in json.loads(body)["messages"])
    included = {item["ref"]["version"]: item for item in manifest["items"]}
    left_out = {item["ref"]["version"]: item for item in manifest.get("left_out", ())}
    for message in messages:
        assert (_sha(message) in included, _sha(message) in left_out) == (message in sent, message not in sent)
        assert (included.get(_sha(message)) or left_out[_sha(message)])["ref"]["id"]
    return {item["why"] for item in left_out.values()}


def _question(number, words):
    return f"Question {number} about Paris: " + f"history{number} " * words


@pytest.mark.parametrize("mode, model, path", [
    ("chat", "fake", "chat"), ("agent", "fake", "agent"), ("agent", "odysseus-test", "compact_agent")])
def test_each_path_records_what_was_sent(mode, model, path, client, server):
    session = _new_chat(client, model)
    message = _question(1, 20).strip()
    _send(client, session, message, mode=mode, selected_model=model)

    records = _records(client, session)
    assert records and {record["manifest"]["path"] for record in records} == {path}
    for record in records:
        _assert_matches(record, server, [message])
        # An endpoint that sends no usage has not used zero tokens.
        assert record["result"] == {"status": 200, "usage": {"reported": False, "input_meaning": "unknown"}}
        assert message not in json.dumps(record)


@pytest.mark.parametrize("mode", ["chat", "agent"])
def test_a_long_chat_records_what_was_trimmed_and_summarized(mode, client, server):
    session = _new_chat(client)
    questions, reasons = [], []
    # Each question takes over a tenth of the window, so later turns are cut.
    for number in range(6):
        questions.append(_question(number, 450).strip())
        _send(client, session, questions[-1], mode=mode)
        record = _records(client, session)[-1]
        # A summary replaces the turns it covers in the chat itself, so only
        # the turn that wrote it can list them.
        known = questions if "summarized" not in set().union(*reasons) else questions[-1:]
        reasons.append(_assert_matches(record, server, known))
    # The agent replaces the offered catalog during context selection; later
    # turns exercise actual space trimming and summarization separately.
    assert reasons[0] == ({"not_carried"} if mode == "agent" else set())
    assert {"space", "summarized"} <= set().union(*reasons)


def test_a_deleted_chat_takes_its_records_along(client):
    session = _new_chat(client)
    _send(client, session, "Tell me about Paris", mode="chat")
    [record] = _records(client, session)

    assert client.delete(f"/api/session/{session}").status_code == 200
    assert _records(client, session) == []
    assert client.get(f"/api/context-records/{record['manifest']['id']}").status_code == 404


def test_a_temporary_chat_is_not_recorded(client, server):
    session = _new_chat(client)
    _send(client, session, "Tell me about Paris", mode="chat", incognito="true")
    _send(client, session, "Tell me about Rome", mode="agent", incognito="true")
    assert len(server.bodies) >= 2
    assert _records(client, session) == []


def test_recalled_memory_is_recorded_by_id(client, server):
    memory = client.post("/api/memory/add", json={"text": "I prefer quiet museums in Lisbon."})
    memory.raise_for_status()
    session = _new_chat(client)
    _send(client, session, "Which quiet museums in Lisbon do I prefer?", mode="chat")

    [record] = _records(client, session)
    [item] = [item for item in record["manifest"]["items"] if item["ref"]["kind"] == "memory"]
    assert item["ref"]["id"] and item["ref"]["version"] == memory_version(
        "I prefer quiet museums in Lisbon.", "fact")
    assert (item["reason"], item["level"]) == ("relevant", "full")
    [source] = [s for s in record["trace"]["sources"] if s["name"] == "saved memory"]
    assert source["used"] == 1
    assert b"quiet museums" in server.bodies[0]


def test_record_settings_are_checked(client):
    changed = client.post("/api/auth/settings", json={
        "context_record_days": 0, "context_record_max_mb": 10 ** 9})
    changed.raise_for_status()
    assert changed.json()["context_record_days"] == 1
    assert changed.json()["context_record_max_mb"] == 102400
    refused = client.post("/api/auth/settings", json={"context_record_full_text": "false"})
    assert refused.status_code == 400

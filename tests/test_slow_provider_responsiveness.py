"""A slow feature must stay a slow feature, not a slow application.

Each test runs the real app, makes one feature wait for its provider, and
checks that an unrelated request is still answered meanwhile. The provider is
held by the test, so nothing here depends on timing guesses; see
``tests/helpers/live_app.py``.

Add a case here for any feature that waits for another server.
"""
import base64
import io
import json
import os
import queue

import pytest
from PIL import Image

from tests.helpers.live_app import (
    RESPONSIVE_SECONDS,
    Background,
    HeldProvider,
    LiveApp,
    longest_unrelated_wait,
    unrelated_request_report,
)

CHAT = "/v1/chat/completions"
SPEECH = "/v1/audio/speech"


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
def client(app):
    with app.client() as http:
        yield http


def _new_chat(client) -> str:
    response = client.post("/api/session", data={
        "name": "chat", "endpoint_id": "fake", "model": "fake", "skip_validation": "true",
    })
    response.raise_for_status()
    return response.json()["id"]


def _send(client, session, message="What is in this picture?", **options):
    return client.post("/api/chat_stream", data={"message": message, "session": session, **options})


def _png(width, height=48) -> bytes:
    out = io.BytesIO()
    Image.effect_noise((width, height), 60).convert("RGB").save(out, "PNG")
    return out.getvalue()


def _scan(height) -> bytes:
    """A PDF page without text, which the vision model has to read."""
    out = io.BytesIO()
    Image.effect_noise((200, height), 60).convert("RGB").save(out, "PDF")
    return out.getvalue()


@pytest.fixture(scope="module")
def uploads(app) -> dict[str, str]:
    """Upload IDs by file name; one request, because uploads are rate limited."""
    files = {
        "chat.png": (_png(64), "image/png"),
        "describe.png": (_png(65), "image/png"),
        "chat.pdf": (_scan(100), "application/pdf"),
        "read.pdf": (_scan(101), "application/pdf"),
    }
    with app.client() as client:
        response = client.post("/api/upload", files=[
            ("files", (name, data, kind)) for name, (data, kind) in files.items()])
    response.raise_for_status()
    return {row["name"]: row["id"] for row in response.json()["files"]}


def _plain_chat(client, uploads):
    session = _new_chat(client)
    return lambda: _send(client, session, "Tell me about Paris", mode="chat")


def _agent_chat(client, uploads):
    session = _new_chat(client)
    return lambda: _send(client, session, "Tell me about Paris", mode="agent")


def _chat_with_web_search(client, uploads):
    session = _new_chat(client)
    return lambda: _send(client, session, "Tell me about Paris", mode="chat", use_web="true")


def _chat_with_image_for_text_model(client, uploads):
    session = _new_chat(client)
    return lambda: _send(client, session, mode="chat", attachments=json.dumps([uploads["chat.png"]]))


def _context_usage(client, uploads):
    session = _new_chat(client)
    return lambda: client.get(f"/api/session/{session}/context")


def _describe_image(client, uploads):
    return lambda: client.get(f"/api/upload/{uploads['describe.png']}/vision?force=1")


def _chat_with_scanned_pdf(client, uploads):
    session = _new_chat(client)
    return lambda: _send(client, session, mode="chat", attachments=json.dumps([uploads["chat.pdf"]]))


def _read_scanned_pdf(client, uploads):
    response = client.post("/api/document", json={
        "title": "scan", "language": "markdown",
        "content": f'<!-- pdf_source upload_id="{uploads["read.pdf"]}" -->\n# scan\n',
    })
    response.raise_for_status()
    document = response.json()["id"]
    return lambda: client.post(f"/api/document/{document}/extract-pdf-text")


def _import_memories(client, uploads):
    session = _new_chat(client)
    return lambda: client.post("/api/memory/import", data={"session": session},
                               files={"file": ("notes.txt", b"I live in Paris.", "text/plain")})


FEATURES = {
    "chat": (_plain_chat, {"/slots", "/props", "/v1/models", CHAT}),
    "agent chat": (_agent_chat, {"/slots", "/props", "/v1/models", CHAT}),
    "chat with web search": (_chat_with_web_search, {"/search", CHAT}),
    "chat with an image, text-only model": (_chat_with_image_for_text_model, {CHAT}),
    "chat context usage": (_context_usage, {"/slots"}),
    "search page": (
        lambda c, _: lambda: c.post("/api/search", json={"query": "paris"}), {"/search"}),
    "search with one provider": (
        lambda c, _: lambda: c.post("/api/search/query", json={"query": "rome", "provider": "searxng"}),
        {"/search"}),
    "speech to text": (
        lambda c, _: lambda: c.post("/api/stt/transcribe", files={"file": ("a.webm", b"audio", "audio/webm")}),
        {"/v1/audio/transcriptions"}),
    "text to speech": (
        lambda c, _: lambda: c.post("/api/tts/synthesize", json={"text": "one"}), {SPEECH}),
    "text to speech, base64": (
        lambda c, _: lambda: c.post("/api/tts/synthesize", json={"text": "two", "format": "base64"}),
        {SPEECH}),
    "image description": (_describe_image, {CHAT}),
    "chat with a scanned PDF": (_chat_with_scanned_pdf, {CHAT}),
    "text of a scanned PDF": (_read_scanned_pdf, {CHAT}),
    "memory import": (_import_memories, {"/slots", CHAT}),
}


@pytest.mark.parametrize("feature", FEATURES)
def test_unrelated_request_is_answered_while_provider_is_silent(app, provider, client, uploads, feature):
    prepare, expected = FEATURES[feature]
    response, called, froze = unrelated_request_report(app, provider, prepare(client, uploads))

    assert response.status_code == 200, response.text[:500]
    assert expected <= set(called), f"the feature called only {sorted(set(called))}"
    assert not froze, f"the app froze while the provider held {froze}"


def test_requests_wait_for_the_provider_side_by_side(app, provider, client):
    provider.holding = True
    try:
        requests = [
            Background(lambda text=text: client.post("/api/tts/synthesize", json={"text": text}))
            for text in ("first", "second", "third")
        ]
        held = [provider.next_request(SPEECH) for _ in requests]
        assert app.answers_unrelated_request()
        for request in held:
            request.release()
        assert [r.result().status_code for r in requests] == [200, 200, 200]
    finally:
        provider.stop_holding()


def test_closing_a_chat_does_not_freeze_the_app(app, provider, client):
    session = _new_chat(client)
    provider.holding = True
    try:
        with app.client(timeout=3) as impatient:
            request = Background(lambda: _send(impatient, session, "Tell me about Paris",
                                               mode="chat", use_web="true"))
            held = provider.arrivals.get(timeout=20)
            with pytest.raises(Exception, match="timed out"):
                request.result()
        assert app.answers_unrelated_request()
        held.release()
        assert app.answers_unrelated_request()
    finally:
        provider.stop_holding()
    assert _send(client, session, "Hello again", mode="chat").status_code == 200


def test_provider_that_drops_the_connection_fails_only_its_request(app, provider, client):
    provider.holding = True
    try:
        request = Background(lambda: client.post("/api/tts/synthesize", json={"text": "dropped"}))
        provider.next_request(SPEECH).release(drop=True)
        assert request.result().status_code == 500
        assert app.answers_unrelated_request()
    finally:
        provider.stop_holding()
    assert client.post("/api/tts/synthesize", json={"text": "dropped"}).status_code == 200


def test_waiting_calls_leave_threads_for_other_features(app, provider, client):
    """asyncio's shared pool has min(32, CPUs + 4) threads. Contacts use it."""
    count = min(32, (os.cpu_count() or 1) + 4) + 1
    provider.holding = True
    try:
        requests = [
            Background(lambda n=n: client.post("/api/tts/synthesize", json={"text": f"text {n}"}))
            for n in range(count)
        ]
        held = [provider.next_request(SPEECH) for _ in requests]
        with app.client(timeout=RESPONSIVE_SECONDS) as other:
            assert other.get("/api/contacts/list").status_code == 200
        for request in held:
            request.release()
        assert {r.result().status_code for r in requests} == {200}
    finally:
        provider.stop_holding()


def test_provider_wait_threads_limits_calls_at_the_same_time(app, provider, client):
    client.post("/api/auth/settings", json={"provider_wait_threads": 1}).raise_for_status()
    provider.holding = True
    try:
        requests = [
            Background(lambda n=n: client.post("/api/tts/synthesize", json={"text": f"queued {n}"}))
            for n in range(2)
        ]
        first = provider.next_request(SPEECH)
        with pytest.raises(queue.Empty):
            provider.arrivals.get(timeout=0.5)
        assert app.answers_unrelated_request()
        first.release()
        provider.next_request(SPEECH).release()
        assert [r.result().status_code for r in requests] == [200, 200]
    finally:
        provider.stop_holding()
        client.post("/api/auth/settings", json={"provider_wait_threads": 40}).raise_for_status()


# Work the app does itself instead of waiting for another server. It still runs
# on the event loop. Moving it is part of the execution architecture work, so
# this is a strict known failure: remove the mark when it starts to pass.
local_work = pytest.mark.xfail(strict=True, raises=AssertionError,
                               reason="local computation still runs on the event loop")


def _assert_responsive(app, feature):
    took, waited = longest_unrelated_wait(app, feature)
    assert waited < took / 2, f"an unrelated request waited {waited:.1f}s of {took:.1f}s"


@local_work
def test_image_sharpening_does_not_freeze_the_app(app, client):
    # One flat colour: a small file, so that the time is spent on the sharpening
    # and not on the upload and download, which do not hold up the app.
    out = io.BytesIO()
    Image.new("RGB", (6000, 4000), "gray").save(out, "PNG")
    image = base64.b64encode(out.getvalue()).decode()
    _assert_responsive(app, lambda: client.post(
        "/api/image/sharpen", json={"image": image, "amount": 50}).raise_for_status())

"""A window too small for the instructions: nothing is sent, and the chat says why."""
import pytest

from tests.helpers.live_app import LiveApp
from tests.helpers.model_server import ModelServer


@pytest.mark.parametrize("mode", ["chat", "agent"])
def test_a_request_that_cannot_hold_the_instructions_is_not_sent(mode):
    server = ModelServer(context_length=256)
    app = LiveApp(server)
    try:
        with app.client() as client:
            session = client.post("/api/session", data={
                "name": "chat", "endpoint_id": "fake", "model": "fake",
                "skip_validation": "true"}).json()["id"]
            response = client.post("/api/chat_stream", data={
                "message": "hello there", "session": session, "mode": mode})
            assert "context window is too small" in response.text
        assert not server.bodies
    finally:
        app.close()
        server.close()

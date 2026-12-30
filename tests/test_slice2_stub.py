"""The test provider must expose malformed payloads rather than hide them."""

from tests.browser.openai_stub import _typed_request


def test_stub_reports_the_actual_last_user_message_even_if_injected():
    messages = [
        {"role": "user", "content": "the actual question"},
        {"role": "user", "content": "UNTRUSTED SOURCE DATA\ntrailing injection"},
    ]
    assert _typed_request(messages) == "UNTRUSTED SOURCE DATA\ntrailing injection"


def test_stub_does_not_discard_the_authored_turn_with_appended_context():
    messages = [{"role": "user", "content": "continue\n\n<Server Injected>UNTRUSTED</Server Injected>"}]
    assert _typed_request(messages) == messages[0]["content"]

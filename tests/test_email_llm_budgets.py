"""Email AI input and output budgets follow the model and settings, not fixed sizes."""
import pytest

from src import context_share
from src.settings import DEFAULT_SETTINGS


@pytest.fixture
def settings(monkeypatch):
    values = {}
    import src.settings as settings_mod

    real = settings_mod.get_setting

    def fake(key, default=None):
        return values[key] if key in values else real(key, default)

    monkeypatch.setattr(settings_mod, "get_setting", fake)
    return values


def _joined(messages):
    return "".join(str(m.get("content", "")) for m in messages)


def test_reply_body_keeps_todays_size_when_the_window_is_unknown():
    from routes.email.email_helpers import _DEFAULT_BODY_LIMIT, _build_email_reply_messages

    body = "x" * (_DEFAULT_BODY_LIMIT * 4)
    joined = _joined(_build_email_reply_messages(original_body=body, subject="s"))

    assert "x" * _DEFAULT_BODY_LIMIT in joined
    assert "x" * (_DEFAULT_BODY_LIMIT + 1) not in joined


def test_reply_body_grows_with_a_large_context_window():
    from routes.email.email_helpers import _DEFAULT_BODY_LIMIT, _build_email_reply_messages

    body = "x" * (_DEFAULT_BODY_LIMIT * 4)
    joined = _joined(_build_email_reply_messages(
        original_body=body, subject="s", context_tokens=context_share.REFERENCE_CONTEXT_TOKENS * 2,
    ))

    assert "x" * (_DEFAULT_BODY_LIMIT * 2) in joined
    assert "x" * (_DEFAULT_BODY_LIMIT * 2 + 1) not in joined


def test_small_window_never_drops_below_todays_size():
    from routes.email.email_helpers import email_input_chars

    assert email_input_chars(6000, 8192) == 6000
    assert email_input_chars(6000, 0) == 6000


def test_summary_body_scales_with_the_summary_model(monkeypatch):
    from routes.email import email_helpers

    captured = {}

    async def fake_call(**kwargs):
        captured.update(kwargs)
        return "<<<SUMMARY>>>\n- ok\n<<<END>>>"

    import src.llm_core as llm_core

    monkeypatch.setattr(llm_core, "llm_call_async", fake_call)
    monkeypatch.setattr(context_share, "model_context_tokens", lambda u, m: 1_000_000)
    body = "y" * 200_000

    import asyncio

    asyncio.run(email_helpers._generate_email_summary("http://m/v1", "m", "a@x", "s", body))

    sent = _joined(captured["messages"])
    assert "y" * (email_helpers._SUMMARY_BODY_MAX_CHARS * 2) in sent
    assert captured["max_tokens"] == DEFAULT_SETTINGS["email_summary_max_tokens"]


def test_reply_output_budget_comes_from_the_setting(settings):
    from routes.email.email_helpers import email_reply_max_tokens
    from routes.email.email_routes import _retry_reply_max_tokens

    assert DEFAULT_SETTINGS["email_reply_max_tokens"] == 6144
    # Defaults reproduce the old fixed budgets, except the full retry, which
    # no longer shrinks below the first attempt.
    assert email_reply_max_tokens() == 6144
    assert email_reply_max_tokens(fast=True) == 1536
    assert _retry_reply_max_tokens(True) == 2048
    assert _retry_reply_max_tokens(False) == 6144

    settings["email_reply_max_tokens"] = 16000
    assert email_reply_max_tokens() == 16000
    assert email_reply_max_tokens(fast=True) == 4000

    settings["email_reply_max_tokens"] = 10
    assert email_reply_max_tokens() == 256
    assert email_reply_max_tokens(fast=True) == 256

"""Mail limits and timeouts have one value across the web app, the background
mail jobs and the agent's mail server (issue #87)."""

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

import mcp_servers.email_server as agent_mail
from routes.email import email_helpers, email_routes
from src import agent_loop, builtin_mcp, email_limits
from src.settings import DEFAULT_SETTINGS
from tests.helpers.fake_imap_server import FakeImapServer, session_factory

ROOT = Path(__file__).resolve().parents[1]

READERS = {
    "email_style_max_tokens": email_limits.style_max_tokens,
    "email_classification_max_tokens": email_limits.classification_max_tokens,
    "email_calendar_max_tokens": email_limits.calendar_max_tokens,
    "email_urgency_max_tokens": email_limits.urgency_max_tokens,
    "email_signature_max_tokens": email_limits.signature_max_tokens,
}


@pytest.fixture
def settings(monkeypatch):
    import src.settings as settings_mod

    values = {}
    monkeypatch.setattr(
        settings_mod, "get_setting", lambda key, default=None: values.get(key, DEFAULT_SETTINGS.get(key, default)),
    )
    return values


@pytest.fixture
def no_timeout_env(monkeypatch):
    monkeypatch.delenv("ODYSSEUS_IMAP_TIMEOUT_SECONDS", raising=False)
    monkeypatch.delenv("EMAIL_SOCKET_TIMEOUT", raising=False)


def test_every_output_budget_is_read_from_its_setting(settings):
    assert set(READERS) == set(email_limits.RANGES)
    for key, read in READERS.items():
        low, high = email_limits.RANGES[key]
        assert read() == DEFAULT_SETTINGS[key], key
        settings[key] = 4321
        assert read() == 4321, key
        settings[key] = 1
        assert read() == low, key
        settings[key] = high + 1
        assert read() == high, key
        settings[key] = "many"
        assert read() == DEFAULT_SETTINGS[key], key


def test_unsubscribe_limits_are_equal_in_the_web_app_the_agent_and_its_mail_server():
    web = (
        email_routes._UNSUBSCRIBE_DEFAULT_LIMIT,
        email_routes._UNSUBSCRIBE_MAX_LIMIT,
        email_routes._UNSUBSCRIBE_MAX_SCAN,
    )
    assert web == (25, 500, 500)
    assert web == (
        agent_mail._UNSUBSCRIBE_DEFAULT_LIMIT,
        agent_mail._UNSUBSCRIBE_MAX_LIMIT,
        agent_mail._UNSUBSCRIBE_MAX_SCAN,
    )
    assert web == (
        agent_loop._UNSUBSCRIBE_SCAN_DEFAULT_LIMIT,
        agent_loop._UNSUBSCRIBE_SCAN_MAX_LIMIT,
        agent_loop._UNSUBSCRIBE_SCAN_MAX_SCAN,
    )


def test_web_app_and_agent_share_the_connection_timeouts(no_timeout_env, monkeypatch):
    assert email_limits.imap_timeout_seconds() == 30
    assert email_limits.agent_imap_timeout_seconds() == 30
    assert email_limits.agent_smtp_timeout_seconds() == email_helpers._SMTP_TIMEOUT_SECONDS == 30
    monkeypatch.setenv("ODYSSEUS_IMAP_TIMEOUT_SECONDS", "75")
    assert email_limits.imap_timeout_seconds() == 75
    assert email_limits.agent_imap_timeout_seconds() == 75


def test_the_older_agent_timeout_variable_still_wins_for_the_agent_only(no_timeout_env, monkeypatch):
    monkeypatch.setenv("ODYSSEUS_IMAP_TIMEOUT_SECONDS", "75")
    monkeypatch.setenv("EMAIL_SOCKET_TIMEOUT", "12.5")
    assert email_limits.imap_timeout_seconds() == 75
    assert email_limits.agent_imap_timeout_seconds() == 12
    assert email_limits.agent_smtp_timeout_seconds() == 12
    for bad in ("soon", "nan", "inf"):
        monkeypatch.setenv("EMAIL_SOCKET_TIMEOUT", bad)
        assert email_limits.agent_imap_timeout_seconds() == 75


def test_the_shared_timeout_variable_reaches_the_agents_mail_server(tmp_path):
    """The agent's server is a separate process that only gets listed variables."""
    assert "ODYSSEUS_IMAP_TIMEOUT_SECONDS" in builtin_mcp._BUILTIN_SERVICE_ENV["email"]
    env = {k: v for k, v in os.environ.items() if k != "EMAIL_SOCKET_TIMEOUT"}
    env.update(ODYSSEUS_IMAP_TIMEOUT_SECONDS="75", DATA_DIR=str(tmp_path))
    result = subprocess.run(
        [sys.executable, "-c", "import mcp_servers.email_server as s; print(s._IMAP_TIMEOUT_SECONDS)"],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().splitlines()[-1] == "75"


@pytest.mark.parametrize("role,name", [
    ("trash", "[Gmail]/Bin"),
    ("trash", "[Google Mail]/Trash"),
    ("archive", "All Mail"),
    ("junk", "[Google Mail]/Spam"),
    ("sent", "INBOX.Sent"),
])
def test_web_app_and_agent_find_a_role_folder_by_the_same_names(role, name):
    """On a server that sends no special-use flags, so only the name counts."""
    with FakeImapServer() as server:
        server.folders.clear()
        server.add_folder("INBOX")
        server.add_folder(name)
        conn = session_factory(server)()
        assert email_routes._resolve_mail_folder(conn, "Missing", role) == name
        assert agent_mail._resolve_folder(conn, "Missing", role) == name


def test_manual_and_scheduled_summaries_wait_equally_long(settings, monkeypatch):
    import src.llm_core as llm_core
    import src.task_endpoint as task_endpoint

    seen = []

    async def fake_call(*args, **kwargs):
        seen.append(kwargs["timeout"])
        return "<<<SUMMARY>>>\n- ok\n<<<END>>>"

    monkeypatch.setattr(llm_core, "llm_call_async", fake_call)
    monkeypatch.setattr(task_endpoint, "task_llm_call_async", fake_call)
    args = dict(url="https://api.example.com/v1", model="m", sender="a@x", subject="s", body_for_llm="b")
    asyncio.run(email_helpers._generate_email_summary(**args))
    asyncio.run(email_helpers._generate_scheduled_email_summary(**args))
    assert seen == [240, 240]


def test_a_calendar_run_lasts_at_least_as_long_as_one_model_call(settings, monkeypatch):
    import src.task_endpoint as task_endpoint
    from src import builtin_actions

    limits = []

    async def capture(coro, timeout):
        coro.close()
        limits.append(timeout)
        raise asyncio.TimeoutError

    async def run(**_kwargs):
        return "never reached"

    monkeypatch.setattr("routes.email_pollers._run_auto_summarize_once", run)
    monkeypatch.setattr(asyncio, "wait_for", capture)

    def limits_for(url):
        limits.clear()
        monkeypatch.setattr(task_endpoint, "resolve_task_candidates", lambda **_kwargs: [(url, "m", {})])
        coro = builtin_actions.action_extract_email_events("alice")
        with pytest.raises(builtin_actions.TaskNoop):
            coro.send(None)
        return list(limits)

    hosted, local = "https://api.example.com/v1", "http://127.0.0.1:11434/v1"
    assert limits_for(hosted) == [240, 210, 210]
    assert limits_for(local) == [390, 390, 390]
    settings["background_llm_timeout_seconds"] = 600
    assert limits_for(hosted) == [630, 630, 630]

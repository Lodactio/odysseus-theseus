"""The email MCP server follows the web app's private-address rule.

A non-admin owner in a multi-user install may not point the agent's mail
tools at private or loopback hosts (reading or sending), the same as the web
app's account form. Admins and single-user installs may, and so may every
owner when the operator sets EMAIL_ALLOW_PRIVATE_IPS=true.
"""
import pytest

pytest.importorskip("mcp")

import mcp_servers.email_server as es
import src.email_imap as email_imap
from src.url_safety import OutboundAddressBlocked
from tests.helpers.fake_imap_server import FakeImapServer, mcp_account_config


@pytest.fixture
def mailbox(monkeypatch):
    server = FakeImapServer()
    monkeypatch.delenv("EMAIL_ALLOW_PRIVATE_IPS", raising=False)
    monkeypatch.delenv("EMAIL_BLOCK_PRIVATE_IPS", raising=False)
    monkeypatch.setattr(es, "_fixture_email_enabled", lambda: False)
    yield server
    server.close()


def _as_owner(monkeypatch, server, owner, *, admin):
    monkeypatch.setattr(
        es, "_load_config",
        lambda account=None: mcp_account_config(server, owner=owner),
    )
    import src.tool_security as tool_security
    monkeypatch.setattr(tool_security, "owner_is_admin_or_single_user", lambda o: admin)


def test_non_admin_owner_cannot_reach_a_loopback_imap_host(mailbox, monkeypatch):
    _as_owner(monkeypatch, mailbox, "bob", admin=False)
    with pytest.raises(OutboundAddressBlocked):
        es._imap_connect()


def test_admin_or_single_user_still_reaches_a_loopback_imap_host(mailbox, monkeypatch):
    _as_owner(monkeypatch, mailbox, "alice", admin=True)
    conn = es._imap_connect()
    try:
        assert conn.noop() is not None
    finally:
        conn.logout()


def test_operator_opt_in_lets_every_owner_reach_a_lan_host(mailbox, monkeypatch):
    _as_owner(monkeypatch, mailbox, "bob", admin=False)
    monkeypatch.setenv("EMAIL_ALLOW_PRIVATE_IPS", "true")
    conn = es._imap_connect()
    conn.logout()


@pytest.mark.parametrize("security", ["ssl", "starttls", "none"])
def test_smtp_uses_the_policy_socket_with_the_owner_rule(monkeypatch, security):
    seen = {}

    class Recorder:
        def __init__(self, host, port, *, block_private, **kwargs):
            seen["block_private"] = block_private
            seen["host"] = host

        def starttls(self, **kwargs):
            pass

        def login(self, *a):
            pass

    monkeypatch.setattr(email_imap, "PolicySMTP", Recorder)
    monkeypatch.setattr(email_imap, "PolicySMTP_SSL", Recorder)
    monkeypatch.setattr(es, "_smtp_ready", lambda cfg: True)
    cfg = {
        "smtp_host": "10.0.0.5", "smtp_port": 25, "smtp_security": security,
        "smtp_user": "", "smtp_password": "", "owner": "bob",
    }
    monkeypatch.setattr(email_imap, "mail_private_blocked", lambda owner: owner == "bob")

    es._smtp_connect(cfg=cfg)

    assert seen == {"block_private": True, "host": "10.0.0.5"}

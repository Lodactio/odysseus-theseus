"""A send-only (SMTP-only) account has no inbox to read.

Opening its inbox must fail at once with a clear error instead of handing an
empty host to imaplib: `imaplib.IMAP4("", 993)` silently dials localhost:993
and shows a confusing "[Errno 111] Connection refused" on every inbox poll.
"""
import pytest

from src.execution.errors import ErrorCode, ExecutionError
from src.mail.contract import SEND_ONLY
from src.mail.server import accounts, connections
from tests.helpers.fake_imap_server import FakeImapServer
from tests.helpers.mail_accounts import account_row, install


def test_a_send_only_account_never_opens_a_connection(monkeypatch, tmp_path):
    install(monkeypatch, tmp_path, account_row(smtp_host="smtp.example.org", smtp_user="noreply@example.org"))

    def dialled(*_args, **_kwargs):
        raise AssertionError("a send-only account must not open an IMAP connection")

    monkeypatch.setattr(connections, "dial_imap", dialled)
    with pytest.raises(ExecutionError) as refused:
        connections.open_imap(accounts.config_for("alice"))
    assert (refused.value.code, refused.value.detail) == (ErrorCode.INVALID_REQUEST, SEND_ONLY)


def test_an_account_with_an_inbox_still_connects(monkeypatch, tmp_path):
    with FakeImapServer() as server:
        install(monkeypatch, tmp_path, account_row(server))
        connections.open_imap(accounts.config_for("alice")).logout()
        assert server.connections == 1

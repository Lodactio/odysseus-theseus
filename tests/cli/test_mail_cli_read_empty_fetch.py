from types import SimpleNamespace

import pytest

from tests.helpers.cli_loader import load_script
from tests.helpers.fake_imap_server import FakeImapServer
from tests.helpers.mail_accounts import account_row, install


def test_cmd_read_handles_empty_fetch_payload(monkeypatch, tmp_path, capsys):
    """IMAP answers OK with nothing when a UID is gone. That is a clean
    failure, not a traceback."""
    with FakeImapServer() as server:
        install(monkeypatch, tmp_path, account_row(server))
        cli = load_script("odysseus-mail")
        args = SimpleNamespace(account="acct", owner="alice", folder="INBOX", uid="5", html=False)
        with pytest.raises(SystemExit) as exc_info:
            cli.cmd_read(args)
    assert exc_info.value.code == 1
    assert capsys.readouterr().err == "error: Email UID 5 not found in INBOX\n"

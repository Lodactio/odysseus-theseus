"""`odysseus-mail list`: the messages that arrived last, ordered by Date."""
from types import SimpleNamespace

import pytest

from tests.cli.test_mail_cli_read_empty_fetch import _load_mail_cli
from tests.helpers.fake_imap_server import FakeImapServer
from tests.helpers.mail_accounts import account_row, install, save_rows


@pytest.fixture
def server(monkeypatch, tmp_path):
    with FakeImapServer() as srv:
        install(monkeypatch, tmp_path, account_row(srv))
        yield srv


def _add(server, date=None, subject="Item", flags=("\\Seen",)):
    raw = f"From: Sender <sender@example.com>\r\nSubject: {subject}\r\n" + (f"Date: {date}\r\n" if date else "")
    return server.add_message("INBOX", (raw + "\r\nbody\r\n").encode(), flags=flags)


def _run(monkeypatch, command="cmd_list", **arguments):
    cli = _load_mail_cli(monkeypatch)
    printed = []
    monkeypatch.setattr(cli, "emit", lambda value, _args: printed.append(value))
    getattr(cli, command)(SimpleNamespace(**{
        "account": "acct", "owner": "alice", "folder": "INBOX", "limit": 20, **arguments}))
    return printed[0]


@pytest.mark.parametrize('dates,expected', [
    (['Wed, 03 Jun 2026 12:00:00 +0000', 'Mon, 01 Jun 2026 09:00:00 +0000'], ['1', '2']),
    (['Wed, 03 Jun 2026 12:00:00 +0000', 'Wed, 03 Jun 2026 13:00:00 +0200'], ['1', '2']),
    (['Wed, 03 Jun 2026 12:00:00', 'Wed, 03 Jun 2026 11:00:00 +0000'], ['1', '2']),
    (['Wed, 03 Jun 2026 12:00:00 +0000', None, 'not a date'], ['1', '3', '2']),
    (['Wed, 03 Jun 2026 12:00:00 +0000', 'Wed, 03 Jun 2026 14:00:00 +0200'], ['2', '1']),
    (['Wed, 03 Jun 2026 12:00:00 +0000', 'Thu, 04 Jun 2026 12:00:00 +0000'], ['2', '1']),
])
def test_list_sorts_parsed_dates_without_changing_row_schema(monkeypatch, server, dates, expected):
    for date in dates:
        _add(server, date)
    rows = _run(monkeypatch)
    assert [row['uid'] for row in rows] == expected
    assert all(set(row) == {'uid', 'date', 'from_addr', 'from_name', 'subject', 'is_read', 'is_answered'} for row in rows)
    assert all(row['is_read'] and not row['is_answered'] for row in rows)
    assert (rows[0]['from_addr'], rows[0]['from_name']) == ('sender@example.com', 'Sender')


def test_list_is_limited(monkeypatch, server):
    for _ in range(3):
        _add(server)
    assert [row['uid'] for row in _run(monkeypatch, limit=1)] == ['3']


def test_folders_prints_names(monkeypatch, server):
    server.add_folder("Sent Items")
    assert sorted(_run(monkeypatch, "cmd_folders")) == ["INBOX", "Sent Items"]


def test_an_unreachable_server_gives_the_saved_list_and_a_warning(monkeypatch, tmp_path, capsys):
    install(monkeypatch, tmp_path, account_row(imap_host="127.0.0.1", imap_port=1, imap_password="x"))
    save_rows("INBOX", {"uid": "5", "subject": "Saved"})
    assert [row["subject"] for row in _run(monkeypatch)] == ["Saved"]
    assert "showing the saved list, last checked 0 minutes ago" in capsys.readouterr().err


@pytest.mark.parametrize("arguments,reason", [
    ({"folder": "Nope"}, "Folder not found: Nope"),
    ({"account": "bobs"}, "Email account not found"),
    ({"owner": None}, "authenticated owner"),
])
def test_a_list_that_cannot_be_answered_is_an_error(monkeypatch, server, capsys, arguments, reason):
    with pytest.raises(SystemExit) as stopped:
        _run(monkeypatch, **arguments)
    assert stopped.value.code == 1
    assert reason in capsys.readouterr().err

"""The agent's list over one account and over all of them."""
import pytest

from tests.helpers.fake_imap_server import FakeImapServer, fetch_uid_sets, simple_message
from tests.helpers.mail_accounts import ALICE, account_row, agent_tool, install, listed, save_rows


@pytest.fixture
def server():
    with FakeImapServer() as srv:
        yield srv


@pytest.fixture
def second():
    with FakeImapServer() as srv:
        yield srv


def _dated(subject, day):
    return simple_message(subject, message_id=f"<{subject}@x>", date=f"Tue, {day:02d} Jun 2026 10:00:00 +0000")


def test_list_fetches_visible_headers_in_one_batch(monkeypatch, tmp_path, server):
    install(monkeypatch, tmp_path, account_row(server))
    server.add_message("INBOX", _dated("Older", 1), uid=10)
    server.add_message("INBOX", _dated("Newest", 2), uid=11)

    text = agent_tool("list_emails", max_results=2)

    assert [sorted(uids) for uids in fetch_uid_sets(server)] == [[10, 11]]
    assert listed(text) == ["11", "10"] and listed(text, "Subject") == ["Newest", "Older"]


def test_list_reuses_saved_headers(monkeypatch, tmp_path, server):
    install(monkeypatch, tmp_path, account_row(server))
    server.add_message("INBOX", _dated("Live header", 1), uid=42)
    save_rows("INBOX", {"uid": "42", "message_id": "<42@example.com>", "subject": "Saved header"})

    text = agent_tool("list_emails", max_results=1)

    assert listed(text, "Subject") == ["Saved header"]
    assert not [command for command in server.commands if b"HEADER" in command]
    assert "Source" not in text  # The mail server confirmed it.


def _two_accounts(monkeypatch, tmp_path, server, second, **fields):
    install(monkeypatch, tmp_path, account_row(server, id="a1", name="A", imap_user=server.user),
            account_row(second, id="b1", name="B", is_default=False, from_address="b@example.com", **fields))
    server.add_message("INBOX", _dated("Older", 1))
    second.add_message("INBOX", _dated("Newest", 2))


def test_list_without_an_account_merges_all_newest_first(monkeypatch, tmp_path, server, second):
    _two_accounts(monkeypatch, tmp_path, server, second)
    text = agent_tool("list_emails")
    assert listed(text, "Subject") == ["Newest", "Older"]
    assert [account.split(" <")[0] for account in listed(text, "Account")] == ["B", "A"]
    assert "merged across configured accounts" in text
    assert listed(agent_tool("list_emails", max_results=1), "Subject") == ["Newest"]


def test_an_account_that_fails_is_named_and_hides_no_other(monkeypatch, tmp_path, server, second):
    _two_accounts(monkeypatch, tmp_path, server, second, imap_password="wrong")
    text = agent_tool("list_emails")
    assert listed(text, "Subject") == ["Older"]
    assert "[EMAIL ACCOUNT ERRORS: B (" in text


def test_a_failed_account_shows_its_saved_rows_with_their_age(monkeypatch, tmp_path, server, second):
    _two_accounts(monkeypatch, tmp_path, server, second, imap_password="wrong")
    save_rows("INBOX", {"uid": "7", "subject": "Saved", "date_epoch": 1.0}, box=ALICE._replace(account="b1"))
    text = agent_tool("list_emails")
    assert listed(text, "Subject") == ["Older", "Saved"]
    assert "[SAVED EMAIL: B (" in text and "last checked less than a minute ago" in text
    assert text.count("Source: cached index") == 1
    assert "[EMAIL ACCOUNT ERRORS" not in text


def test_search_covers_all_accounts_when_none_is_named(monkeypatch, tmp_path, server, second):
    _two_accounts(monkeypatch, tmp_path, server, second)
    second.add_message("INBOX", _dated("Older too", 3))
    assert set(listed(agent_tool("search_emails", query="Older"), "Subject")) == {"Older", "Older too"}
    assert listed(agent_tool("search_emails", query="Older", account="A"), "Subject") == ["Older"]

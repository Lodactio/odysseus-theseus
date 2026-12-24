import mcp_servers.email_server as es
from tests.helpers.fake_imap_server import FakeImapServer, search_commands
from tests.helpers.mail_accounts import ALICE, account_row, agent_tool, install, listed, save_rows


def test_saved_rows_of_another_user_are_never_found(monkeypatch, tmp_path):
    with FakeImapServer() as server:  # Bob's mail server is not reachable.
        install(monkeypatch, tmp_path, account_row(server),
                account_row(id="bobs", owner="bob", imap_host="127.0.0.1", imap_port=1, imap_password="x"))
        receipt = {"message_id": "<m@x>", "subject": "Your Runpod receipt", "date_epoch": 10}
        save_rows("INBOX", {"uid": "42", **receipt})
        save_rows("INBOX", {"uid": "99", **receipt}, box=ALICE._replace(owner="bob", account="bobs"))

        alice, bob = (agent_tool("search_emails", owner, query="Runpod") for owner in ("alice", "bob"))

    assert listed(alice) == ["42"] and "The mail server found nothing" in alice
    assert listed(bob) == ["99"] and "could not be reached" in bob
    assert "Source: cached index" in alice and "Source: cached index" in bob


def test_the_mail_server_is_asked_even_when_nothing_is_saved(monkeypatch, tmp_path):
    with FakeImapServer() as server:
        install(monkeypatch, tmp_path, account_row(server))
        server.add_message("INBOX", b"Subject: unrelated\r\n\r\nnothing here\r\n")
        assert agent_tool("search_emails", query="missing", folders=["INBOX"]) == 'No emails matched "missing".'
        assert search_commands(server)


def test_fixture_account_selector_accepts_display_label_with_email(monkeypatch):
    row = {
        "account": "Research Mail",
        "account_email": "alex.research@rowan.studio",
        "account_id": "research-mail",
    }

    assert es._fixture_row_matches_account(row, "Research Mail (alex.research@rowan.studio)")


def test_fixture_account_selector_accepts_primary_and_default_aliases():
    row = {
        "account": "Primary Inbox",
        "account_email": "alex@example.com",
        "account_id": "primary-inbox",
    }

    assert es._fixture_row_matches_account(row, "primary")
    assert es._fixture_row_matches_account(row, "default")

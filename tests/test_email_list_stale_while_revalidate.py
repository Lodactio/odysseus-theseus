"""Opening a folder must not wait for the mail server while there is something
to show: a list fetched a while ago, or saved rows. That is shown at once
(``sync.stale``) and renewed in the background. Only a folder that was never
listed waits.
"""
import pathlib
import threading

import pytest

from tests.helpers.fake_imap_server import FakeImapServer, simple_message
from tests.helpers.mail_accounts import (
    ALICE, account_row, finish_refreshes, install, list_folder, mail_routes, save_rows, saved_rows,
)

BOB = ALICE._replace(owner="bob", account="bobs")


@pytest.fixture
def server():
    with FakeImapServer() as srv:
        yield srv


@pytest.fixture
def routes(monkeypatch, tmp_path, server):
    # Bob's mail server does not answer: nothing listens on port 1.
    install(monkeypatch, tmp_path, account_row(server),
            account_row(id="bobs", owner="bob", imap_host="127.0.0.1", imap_port=1, imap_password="x"))
    yield mail_routes()
    finish_refreshes()


def test_saved_rows_are_shown_at_once_and_renewed_in_the_background(routes, server):
    save_rows("INBOX", {"uid": "11", "subject": "Saved"})
    server.add_message("INBOX", simple_message("On the server"), uid=12)

    first = list_folder(routes)
    assert [e["subject"] for e in first["emails"]] == ["Saved"]
    assert first["sync"]["stale"] is True and first["sync"]["source"] == "index"

    for thread in threading.enumerate():
        if thread.name == "email-list-refresh":
            thread.join(timeout=10)
    second = list_folder(routes)
    assert [e["subject"] for e in second["emails"]] == ["On the server"]
    assert not second["sync"].get("stale")


def test_a_folder_never_listed_waits_for_the_mail_server(routes, server):
    result = list_folder(routes)
    commands = [c.split(b" ")[0].upper() for c in server.commands
                if c.split(b" ")[0].upper() not in (b"CAPABILITY", b"LOGIN", b"NOOP")]
    # Read-only EXAMINE, then one UID SEARCH; nothing to fetch in an empty folder.
    assert commands[:2] == [b"EXAMINE", b"UID"]
    assert server.connections == 1
    assert result["emails"] == [] and result["total"] == 0
    assert not result.get("error") and not result["sync"].get("stale")


def test_frontend_email_library_recognizes_skip_fast_path():
    lib_path = pathlib.Path(__file__).resolve().parent.parent / "static" / "js" / "emailLibrary" / "index.js"
    email_lib_src = lib_path.read_text(encoding="utf-8")
    assert "skipFastPath: true" in email_lib_src
    assert "skipFastPath = false" in email_lib_src
    assert "!skipFastPath" in email_lib_src


def test_manual_refresh_fetches_mailbox_instead_of_returning_saved_rows(routes):
    save_rows("INBOX", {"uid": "11", "subject": "Gone from the server"})
    result = list_folder(routes, refresh=1)
    assert result["emails"] == [] and result["total"] == 0
    assert not result["sync"].get("stale")


def test_saved_rows_are_scoped_to_the_signed_in_user(routes):
    save_rows("INBOX", {"uid": "1", "subject": "alice"})
    save_rows("INBOX", {"uid": "2", "subject": "bob"}, box=BOB)
    assert [e["subject"] for e in list_folder(routes, account_id=None)["emails"]] == ["alice"]
    assert [e["subject"] for e in list_folder(routes, owner="bob", account_id=None)["emails"]] == ["bob"]
    # Naming the other user's account does not show its rows.
    assert list_folder(routes, owner="bob", account_id="acct")["emails"] == []


class _DelayedHeaderFetch(FakeImapServer):
    """Builds its answer to the list's first FLAGS FETCH (a header fetch, or
    the flags-only re-read of indexed rows) at once (the flags as they are
    then), but holds it back until ``release`` is set, so a mutation
    can complete while the old snapshot is still in flight."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fetched = threading.Event()
        self.release = threading.Event()

    def _handle(self, tag, rest, literals, state, send, rfile):
        upper = rest.upper()
        if b"FETCH" in upper and b"FLAGS" in upper and not self.fetched.is_set():
            held = []
            keep_open = super()._handle(tag, rest, literals, state, held.append, rfile)
            self.fetched.set()
            assert self.release.wait(5)
            for chunk in held:
                send(chunk)
            return keep_open
        return super()._handle(tag, rest, literals, state, send, rfile)


def test_inflight_refresh_cannot_restore_old_flags_after_mark_read(monkeypatch, tmp_path):
    """A delayed mailbox snapshot must not undo a completed owner mutation."""
    with _DelayedHeaderFetch() as server:
        server.add_message("INBOX", simple_message("Example"), uid=42)
        install(monkeypatch, tmp_path, account_row(server))
        routes = mail_routes()
        save_rows("INBOX", {"uid": "42", "subject": "Example", "date_epoch": 1})
        try:
            assert list_folder(routes)["emails"][0]["is_read"] is False
            assert server.fetched.wait(5)
            assert routes["mark_read"]("42", folder="INBOX", account_id="acct", owner="alice")["success"] is True
            assert server.flags("INBOX", 42) == {"\\Seen"}
        finally:
            server.release.set()
        finish_refreshes()
        assert saved_rows()[0].is_read is True
        assert list_folder(routes)["emails"][0]["is_read"] is True
        finish_refreshes()


def test_mark_read_keeps_other_owners_default_mailbox_unread(routes, server):
    server.add_message("INBOX", simple_message("alice"), uid=42)
    for box in (ALICE, BOB):
        save_rows("INBOX", {"uid": "42", "subject": box.owner, "date_epoch": 1}, box=box)
    assert routes["mark_read"]("42", folder="INBOX", account_id=None, owner="alice")["success"] is True
    assert server.flags("INBOX", 42) == {"\\Seen"}
    assert list_folder(routes, owner="bob", account_id=None)["emails"][0]["is_read"] is False
    assert saved_rows()[0].is_read is True

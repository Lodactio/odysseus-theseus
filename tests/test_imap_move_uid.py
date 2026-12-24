"""_imap_move must address messages by UID, not sequence number.

The auto-spam poller passes a real IMAP UID (from conn.uid("SEARCH", ...))
to _imap_move, but the function used conn.copy()/conn.store(), which operate
on message SEQUENCE NUMBERS. So a UID like 90521 was interpreted as sequence
number 90521 — moving/deleting the wrong message or silently no-oping. It
must use the UID commands.
"""

import pytest


@pytest.fixture
def email_helpers(monkeypatch, tmp_path):
    # Keep _init_scheduled_db (run at import) off the real data dir.
    monkeypatch.setenv("ODYSSEUS_DATA_DIR", str(tmp_path))
    import routes.email_helpers as eh
    return eh


@pytest.mark.parametrize("capabilities", [("IMAP4rev1", "MOVE"), ("IMAP4rev1", "UIDPLUS")])
def test_move_addresses_the_uid_not_the_sequence_number(email_helpers, monkeypatch, capabilities):
    from tests.helpers.fake_imap_server import FakeImapServer, imaplib_factory, simple_message

    with FakeImapServer(capabilities=capabilities) as server:
        server.add_folder("Spam")
        server.add_message("INBOX", simple_message("keep"), uid=7)
        server.add_message("INBOX", simple_message("spam"), uid=90521)
        monkeypatch.setattr(email_helpers, "_imap_connect", imaplib_factory(server))

        assert email_helpers._imap_move(b"90521", "Spam", src="INBOX") is True

        # Sequence number 2 is UID 90521; a sequence-number COPY/STORE of
        # "90521" would have touched nothing (or the wrong message).
        assert server.uids("INBOX") == [7]
        assert len(server.uids("Spam")) == 1
        assert not any(cmd.split(b" ")[0] in (b"COPY", b"STORE", b"MOVE") for cmd in server.commands)


def test_move_reports_failure_for_a_missing_folder(email_helpers, monkeypatch):
    from tests.helpers.fake_imap_server import FakeImapServer, imaplib_factory, simple_message

    with FakeImapServer(capabilities=("IMAP4rev1", "UIDPLUS")) as server:
        server.add_message("INBOX", simple_message("spam"), uid=3)
        monkeypatch.setattr(email_helpers, "_imap_connect", imaplib_factory(server))

        assert email_helpers._imap_move("3", "Nowhere", src="INBOX") is False
        assert server.uids("INBOX") == [3]

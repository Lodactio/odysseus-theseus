"""``scripts/odysseus-mail-check`` against a provider that works, and against
providers that go wrong in the ways it has to notice."""
import asyncio
import threading
from contextlib import contextmanager
from datetime import timedelta

import pytest

from src.mail import interface as mail
from src.mail.contract import app_caller
from tests.helpers.cli_loader import load_script
from tests.helpers.fake_imap_server import FakeImapServer
from tests.helpers.mail_accounts import account_row, finish_refreshes, install, set_approval
from tests.helpers.smtp_server import SmtpServer

ALICE = "alice@example.com"
PRIVATE = b"From: bob@example.com\r\nTo: alice@example.com\r\nSubject: Private\r\nMessage-ID: <private@x>\r\n\r\nhi\r\n"


class Arrivals(list):
    """Puts each message that the SMTP server takes in mail folders."""

    def __init__(self, imap, folders):
        super().__init__()
        self.imap, self.folders = imap, folders

    def append(self, delivery):
        super().append(delivery)
        for folder in self.folders:
            self.imap.add_message(folder, delivery.raw)


@pytest.fixture
def check(monkeypatch, tmp_path):
    """``check(folders)`` runs the program with a provider that delivers each
    message to ``folders``."""
    script = load_script("odysseus-mail-check")
    monkeypatch.setattr(script, "POLL_SECONDS", 0.02)
    monkeypatch.setattr(script, "SETTLE_SECONDS", 0)
    monkeypatch.setattr(script, "SCHEDULED_IN", timedelta(0))
    imap = FakeImapServer(capabilities=("IMAP4rev1", "MOVE", "UIDPLUS"))
    for name in ("Sent", "Trash", "Archive", "Junk", "Drafts"):
        imap.add_folder(name, flags=("\\" + name,))
    smtp = SmtpServer(refuse=[script.REFUSED_ADDRESS])
    for folder in ("INBOX", "Sent", "Archive"):
        imap.add_message(folder, PRIVATE)
    install(monkeypatch, tmp_path, account_row(imap, display_name="Alice Example", from_address=ALICE, **smtp.account))
    monkeypatch.setattr("src.constants.MAIL_ATTACHMENTS_DIR", str(tmp_path / "attachments"))
    monkeypatch.setattr("src.contact_usage.record_recipients", lambda *_a: None)
    set_approval(monkeypatch, True)

    def run(folders=("INBOX",), wait=5, theseus_runs=True):
        smtp.messages = Arrivals(imap, folders)
        account = mail.list_accounts(app_caller("alice"))[0]
        found = script.Check("alice", account, wait)
        with _theseus() if theseus_runs else contextmanager(lambda: (yield))():
            asyncio.run(found.everything())
        return {what: outcome for outcome, what in found.outcomes}

    run.imap, run.smtp, run.script = imap, smtp, script
    with imap:
        yield run
        finish_refreshes()
    smtp.close()


@contextmanager
def _theseus():
    """What the running app does for messages that are due."""
    stop = threading.Event()

    def work():
        while not stop.wait(0.02):
            mail.deliver_due()

    thread = threading.Thread(target=work)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


def failed(outcomes) -> list[str]:
    return [what for what, outcome in outcomes.items() if outcome == "FAILED"]


def subjects(imap, folder) -> list[str]:
    return [message.raw.split(b"Subject: ")[1].split(b"\r\n")[0].decode()
            for message in imap.folders[folder].messages.values()]


def test_a_good_provider_passes_and_only_test_messages_are_touched(check, capsys):
    outcomes = check()
    assert set(outcomes.values()) == {"ok"}, outcomes
    assert len(outcomes) == 23
    for folder in ("INBOX", "Sent", "Archive"):
        assert subjects(check.imap, folder) == ["Private"]
    assert all(subject.startswith("Theseus check ") for subject in subjects(check.imap, "Trash"))
    assert not mail.list_held(app_caller("alice")) and not mail.list_outbox(app_caller("alice"))
    assert {address for sent in check.smtp.messages for address in sent.recipients} == {ALICE}
    printed = capsys.readouterr().out
    assert ALICE not in printed and check.smtp.account["smtp_password"] not in printed


def test_a_second_copy_in_sent_is_noticed(check):
    outcomes = check(folders=("INBOX", "Sent"))
    assert failed(outcomes) == ["There is one copy in Sent (formatted, reply, scheduled)"]


def test_a_message_that_arrives_twice_is_noticed(check):
    assert "Send a formatted message with an attachment, which arrives once" in failed(check(folders=("INBOX", "INBOX")))


def test_a_provider_that_takes_every_address_is_not_called_a_failure(check):
    check.smtp.refuse.clear()
    outcomes = check()
    assert outcomes["A refused recipient is named, and the other one gets the message"] == "not checked"
    assert not failed(outcomes)


def test_without_approval_the_held_messages_are_not_checked(check, monkeypatch):
    set_approval(monkeypatch, False)
    outcomes = check()
    assert outcomes["The agent's reply waits for approval"] == "not checked"
    assert not failed(outcomes)


def test_nothing_is_left_waiting_when_theseus_does_not_run(check, capsys):
    outcomes = check(wait=0.2, theseus_runs=False)
    assert "The scheduled message arrives once" in failed(outcomes)
    assert "Is Theseus running?" in capsys.readouterr().out
    assert not mail.list_held(app_caller("alice")) and not mail.list_outbox(app_caller("alice"))
    assert subjects(check.imap, "INBOX") == ["Private"]


def test_it_does_not_run_as_another_user_than_theseus(check, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(check.script.constants, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(check.script.os, "geteuid", lambda: tmp_path.stat().st_uid + 1, raising=False)
    with pytest.raises(SystemExit) as stopped:
        check.script.refuse_wrong_user()
    assert stopped.value.code == 2 and "docker compose exec" in capsys.readouterr().err

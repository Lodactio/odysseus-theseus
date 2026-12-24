"""Opening messages through the mail interface: what is marked, saved and
handed over, and what happens when part of it fails."""

import asyncio
import imaplib
from email.message import EmailMessage
from pathlib import Path

import pytest

from src.email_imap import ImapSession
from src.execution.errors import ErrorCode, ExecutionError
from src.mail import contract, interface
from src.mail.contract import MessageRef
from src.mail.server import connections, messages, opened
from tests.helpers.fake_imap_server import FakeImapServer, simple_message
from tests.helpers.mail_accounts import account_row, install

ALICE, BOB = contract.app_caller("alice"), contract.app_caller("bob")


@pytest.fixture
def mailbox(monkeypatch, tmp_path):
    with FakeImapServer() as server:
        row = account_row(server)
        install(monkeypatch, tmp_path, row, account_row(server, id="bobs", owner="bob"))
        monkeypatch.setattr("src.constants.MAIL_ATTACHMENTS_DIR", str(tmp_path / "files"))
        server.row = row
        yield server
        connections.drop()


def read(uid="1", caller=ALICE, message_id="", **options):
    return asyncio.run(interface.read_message(caller, MessageRef(uid, message_id), **options))


def error(awaitable) -> ExecutionError:
    with pytest.raises(ExecutionError) as caught:
        asyncio.run(awaitable)
    return caught.value


def with_files(*files) -> bytes:
    message = EmailMessage()
    message["From"], message["Message-ID"] = "Bob <bob@x.example>", "<files@x>"
    message.set_content("see attached")
    for name, content in files:
        message.add_attachment(content, maintype="application", subtype="octet-stream", filename=name)
    return message.as_bytes()


# ── Marking as read ──


@pytest.mark.parametrize("full", [False, True])
def test_a_message_is_marked_as_read_when_asked(mailbox, full):
    mailbox.add_message("INBOX", simple_message("a"))
    assert not read(full=full).mark_failed
    assert mailbox.flags("INBOX", 1) == set()
    answer = read(full=full, mark_seen=True)
    assert mailbox.flags("INBOX", 1) == {"\\Seen"}
    assert not answer.mark_failed


@pytest.mark.parametrize("failure", [None, ConnectionResetError("gone"), imaplib.IMAP4.abort("gone")],
                         ids=["refused", "reset", "aborted"])
@pytest.mark.parametrize("saved", [False, True])
def test_a_failed_mark_still_returns_the_message(mailbox, monkeypatch, failure, saved):
    mailbox.add_message("INBOX", simple_message("a"))
    if saved:
        read()

    def store(*_args, **_kwargs):
        if failure:
            raise failure

    monkeypatch.setattr(ImapSession, "try_store", store)
    answer = read(mark_seen=True, freshness=contract.RECENT_IS_FINE)
    assert answer.message.subject == "a" and answer.body
    assert answer.mark_failed
    assert answer.source == (contract.FROM_RECENT if saved else contract.FROM_PROVIDER)
    # It is about that request only.
    assert not read(freshness=contract.RECENT_IS_FINE).mark_failed


# ── Saved copies ──


def test_a_message_that_was_opened_is_not_fetched_again(mailbox):
    mailbox.add_message("INBOX", simple_message("a"))
    first = read()
    mailbox.commands.clear()
    assert read(freshness=contract.RECENT_IS_FINE).body == first.body
    opened.clear()  # as after a restart
    again = read(freshness=contract.RECENT_IS_FINE)
    assert (again.body, again.source) == (first.body, contract.FROM_SAVED)
    assert mailbox.commands == []


def test_a_copy_without_the_attachments_is_not_enough_for_a_full_read(mailbox):
    mailbox.add_message("INBOX", with_files(("a.pdf", b"a")))
    assert read().attachments is None
    assert [a.filename for a in read(full=True, freshness=contract.RECENT_IS_FINE).attachments] == ["a.pdf"]


def test_an_unreachable_server_gives_the_saved_copy_and_says_so(mailbox):
    mailbox.add_message("INBOX", simple_message("a"))
    first = read()
    mailbox.row["imap_port"] = 1
    connections.drop()
    answer = read()
    assert (answer.body, answer.source) == (first.body, contract.FROM_SAVED)
    assert answer.problem.account_id == "acct" and answer.updated_at == first.updated_at
    assert error(interface.read_message(ALICE, MessageRef("2"))).code is ErrorCode.PROVIDER_UNREACHABLE


def test_a_message_that_is_gone_is_not_answered_with_a_copy(mailbox):
    mailbox.add_message("INBOX", simple_message("a"))
    read()
    del mailbox.folders["INBOX"].messages[1]
    assert error(interface.read_message(ALICE, MessageRef("1"))).detail == contract.MESSAGE_NOT_FOUND


def test_a_copy_is_dropped_when_the_folder_was_renumbered(mailbox):
    mailbox.add_message("INBOX", simple_message("old"))
    read()
    folder = mailbox.folders["INBOX"]
    folder.uidvalidity, folder.messages = 2, {}
    mailbox.add_message("INBOX", simple_message("new"), uid=1)
    # Marking is what reaches the server, and it must not show the old one.
    assert read(mark_seen=True, freshness=contract.RECENT_IS_FINE).message.subject == "new"
    assert read(freshness=contract.RECENT_IS_FINE).message.subject == "new"


def test_a_message_fetched_before_a_renumbering_is_not_saved_after_it(mailbox):
    mailbox.add_message("INBOX", simple_message("old"))
    answer, since = read(), opened.generation()
    box = messages.Box("alice", "acct")
    messages.index.renumbered(box, "INBOX", "2")
    opened.forget(box, "INBOX")
    opened.put(box, answer, since)
    assert opened.get(box, "INBOX", "1") is None


def test_users_do_not_share_copies(mailbox):
    mailbox.add_message("INBOX", simple_message("a"))
    read()
    assert error(interface.read_message(
        BOB, MessageRef("1"), freshness=contract.SAVED_ONLY)).detail == contract.MESSAGE_NOT_FOUND
    assert error(interface.read_message(BOB, MessageRef("1"), account_id="acct")).detail == contract.ACCOUNT_NOT_FOUND


# ── Which message ──


@pytest.mark.parametrize("uid", ["1", "", "77"], ids=["another message", "unknown", "gone"])
def test_an_outdated_uid_is_corrected_by_the_message_id(mailbox, uid):
    mailbox.add_message("INBOX", simple_message("other", message_id="<other@x>"))
    mailbox.add_message("INBOX", simple_message("wanted", message_id="<wanted@x>"))
    answer = read(uid, message_id="<wanted@x>")
    assert (answer.message.uid, answer.message.subject) == ("2", "wanted")
    assert error(interface.read_message(
        ALICE, MessageRef(uid, "<gone@x>"))).detail == contract.MESSAGE_NOT_FOUND


# ── Attachments ──


def test_the_attachments_of_two_users_are_apart(mailbox):
    mailbox.add_message("INBOX", with_files(("a.pdf", b"content")))
    paths = [Path(asyncio.run(interface.save_attachment(caller, MessageRef("1"), 0)).path) for caller in (ALICE, BOB)]
    assert paths[0] != paths[1] and paths[0].name == paths[1].name == "a.pdf"
    assert error(interface.save_attachment(
        BOB, MessageRef("1"), 0, account_id="acct")).detail == contract.ACCOUNT_NOT_FOUND


@pytest.mark.parametrize("number", [-1, 1, "0", None, 0.0])
def test_an_attachment_that_does_not_exist_is_an_error(mailbox, number):
    mailbox.add_message("INBOX", with_files(("a.pdf", b"content")))
    assert error(interface.save_attachment(ALICE, MessageRef("1"), number)).code is ErrorCode.INVALID_REQUEST


def test_reading_needs_the_permission_to_read(mailbox):
    caller = contract.token_caller("alice", ["email:draft"])
    for asked in (interface.read_message(caller, MessageRef("1")), interface.read_headers(caller, MessageRef("1")),
                  interface.save_attachment(caller, MessageRef("1"), 0), interface.find_contacts(caller, "bob"),
                  interface.save_attachments(caller, ["1"]), interface.list_attachments(caller, MessageRef("1")),
                  interface.save_inline_image(caller, MessageRef("1"), "logo"),
                  interface.save_originals(caller, ["1"], message_limit=1, total_limit=1)):
        assert error(asked).code is ErrorCode.NOT_ALLOWED
    assert mailbox.commands == []


# ── Whole messages ──


def test_originals_over_the_limit_leave_no_files(mailbox, tmp_path):
    for name in ("a", "b"):
        mailbox.add_message("INBOX", simple_message(name))
    size = len(mailbox.folders["INBOX"].messages[1].raw)

    def save(message_limit, total_limit):
        return interface.save_originals(ALICE, ["1", "2", "9", "1:*"], message_limit=message_limit,
                                        total_limit=total_limit)

    for limits in ((size - 1, 10 * size), (10 * size, size + 1)):
        assert error(save(*limits)).detail == contract.TOO_LARGE
    assert not any(b"BODY.PEEK[]" in command for command in mailbox.commands)
    saved = asyncio.run(save(10 * size, 10 * size))
    assert [Path(item.path).read_bytes() for item in saved] == [
        mailbox.folders["INBOX"].messages[uid].raw for uid in (1, 2)]


def test_a_server_that_sends_more_than_it_said_is_still_limited(mailbox, monkeypatch, tmp_path):
    mailbox.add_message("INBOX", simple_message("a"))
    monkeypatch.setattr(messages, "_sizes", lambda _session, uids: dict.fromkeys(uids, 1))
    assert error(interface.save_originals(
        ALICE, ["1"], message_limit=10, total_limit=10)).detail == contract.TOO_LARGE
    assert not [path for path in (tmp_path / "files").rglob("*") if path.is_file()]

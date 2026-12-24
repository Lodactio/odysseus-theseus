"""Flagging, moving and deleting mail, against an in-memory IMAP server.

A change must be reported as what it was: made, refused or not known. Only the
chosen messages may be touched, they are named by UID and never by sequence
number, and a message must never exist in neither folder.
"""

from __future__ import annotations

import asyncio

import pytest

from src.execution.caller import Caller, CallerKind
from src.execution.errors import ErrorCode, ExecutionError
from src.mail import contract, interface as mail
from src.mail.contract import MessageRef, app_caller
from src.mail.server import changes, connections
from tests.helpers.fake_imap_server import FakeImapServer, simple_message
from tests.helpers.mail_accounts import account_row, finish_refreshes, install, list_folder, mail_routes, saved_rows

MOVE = ("IMAP4rev1", "MOVE")
UIDPLUS = ("IMAP4rev1", "UIDPLUS")
BOTH = ("IMAP4rev1", "MOVE", "UIDPLUS")
ALICE = app_caller("alice")

# Commands that name messages by sequence number, and the one that empties a
# folder of everything marked as deleted, whoever marked it.
NEVER_SENT = {b"STORE", b"COPY", b"MOVE", b"FETCH", b"EXPUNGE"}


@pytest.fixture
def server(monkeypatch, tmp_path):
    """INBOX with the messages 7, 8, 9 and 90521. Another mail program marked
    9 as deleted."""
    with FakeImapServer(capabilities=BOTH) as server:
        install(monkeypatch, tmp_path, account_row(server))
        server.add_folder("Trash", flags=("\\Trash",))
        server.add_folder("Archive", flags=("\\Archive",))
        server.add_folder("Old Mail")
        for uid in (7, 8, 9, 90521):
            server.add_message("INBOX", simple_message(f"m{uid}", message_id=f"<m{uid}@x>"), uid=uid)
        server.set_flags("INBOX", 9, {"\\Deleted"})
        yield server
        assert not {command.split(b" ")[0] for command in server.commands} & NEVER_SENT
        finish_refreshes()


def subjects(server, folder: str) -> list[str]:
    return sorted(m.header_bytes().split(b"Subject: ")[1].split(b"\r\n")[0].decode()
                  for m in server.folders[folder].messages.values())


def verbs(server, *wanted: str) -> list[str]:
    sent = [" ".join(command.decode().split(" ")[:2]) for command in server.commands]
    return [verb for verb in sent if verb in wanted]


def set_flag(uids, flag=contract.SEEN, on=True):
    return asyncio.run(mail.set_flag(ALICE, contract.refs(uids), flag, on, "INBOX", "acct"))


def move(uids, to="Old Mail", folder="INBOX"):
    return asyncio.run(mail.move_messages(ALICE, contract.refs(uids), to, folder, "acct"))


def delete(uids, folder="INBOX"):
    return asyncio.run(mail.delete_messages(ALICE, contract.refs(uids), folder, "acct"))


def delete_for_good(uids, folder="INBOX"):
    return asyncio.run(mail.delete_messages(ALICE, contract.refs(uids), folder, "acct", permanent=True))


def uids_of(items) -> list[str]:
    return [item.uid for item in items]


# ── What each way of making a change leaves behind ──


@pytest.mark.parametrize("uids", [["90521"], ["7", "90521"]], ids=["one", "many"])
@pytest.mark.parametrize("capabilities,refuse", [
    (MOVE, {}), (BOTH, {}), (UIDPLUS, {}),
    (BOTH, {"UID MOVE": "NO [CANNOT] refused"}),
    (BOTH, {"UID MOVE": "BAD unknown"}),
    (BOTH, {"UID MOVE": "OK done"}),  # and nothing moved (#108)
], ids=["move", "both", "copy", "move-refused", "move-unknown", "move-lies"])
def test_a_move_takes_the_chosen_messages_and_no_others(server, capabilities, refuse, uids):
    server.capabilities, server.refuse = capabilities, refuse

    result = move(uids)

    assert (list(result.done), result.failed, result.unknown) == (uids, (), ())
    assert result.moved_to == "Old Mail"
    assert subjects(server, "Old Mail") == sorted(f"m{uid}" for uid in uids)
    assert [str(uid) for uid in server.uids("INBOX")] == [u for u in ("7", "8", "9", "90521") if u not in uids]
    assert server.flags("INBOX", 9) == {"\\Deleted"}


@pytest.mark.parametrize("uids", [["90521"], ["7", "90521"]], ids=["one", "many"])
def test_a_permanent_delete_removes_the_chosen_messages_and_no_others(server, uids):
    result = delete_for_good(uids)

    assert list(result.done) == uids
    assert [str(uid) for uid in server.uids("INBOX")] == [u for u in ("7", "8", "9", "90521") if u not in uids]
    assert server.uids("Trash") == []


def test_what_another_program_marks_meanwhile_is_not_removed(server):
    server.capabilities = UIDPLUS
    server.refuse["UID EXPUNGE"] = lambda _args: server.set_flags("INBOX", 8, {"\\Deleted"})

    assert delete(["7"]).done == ("7",)
    assert server.uids("INBOX") == [8, 9, 90521]


def test_a_message_that_was_marked_as_deleted_before_can_be_moved(server):
    server.capabilities = UIDPLUS
    assert delete(["9"]).done == ("9",)
    assert subjects(server, "Trash") == ["m9"]


def test_a_batch_without_move_is_expunged_once(server):
    server.capabilities = UIDPLUS
    assert delete(["7", "8"]).done == ("7", "8")
    assert verbs(server, "UID COPY", "UID EXPUNGE") == ["UID COPY", "UID EXPUNGE"]


def test_a_native_move_needs_no_copy(server):
    assert delete(["7", "8"]).done == ("7", "8")
    assert verbs(server, "UID COPY", "UID STORE", "UID EXPUNGE") == []


def test_a_server_that_moves_only_one_message_at_a_time(server):
    server.capabilities = MOVE
    server.refuse["UID MOVE"] = lambda args: "NO one at a time" if b"," in args[0] else None
    assert delete(["7", "8"]).done == ("7", "8")
    assert subjects(server, "Trash") == ["m7", "m8"]


@pytest.mark.parametrize("flag", [contract.SEEN, contract.FLAGGED, contract.ANSWERED])
def test_a_flag_is_set_and_cleared(server, flag):
    assert set_flag(["7", "90521"], flag).done == ("7", "90521")
    assert [server.flags("INBOX", uid) for uid in (7, 8, 90521)] == [{flag}, set(), {flag}]
    assert set_flag(["7"], flag, False).done == ("7",)
    assert server.flags("INBOX", 7) == set()


def test_a_flag_that_could_remove_mail_is_not_offered(server):
    with pytest.raises(ExecutionError) as error:
        set_flag(["7"], "\\Deleted")
    assert error.value.code is ErrorCode.INVALID_REQUEST
    assert server.commands == []


def test_a_long_selection_is_changed_in_parts(server, monkeypatch):
    monkeypatch.setattr(changes, "_PER_COMMAND", 2)
    assert delete(["7", "8", "9", "90521"]).done == ("7", "8", "9", "90521")
    assert verbs(server, "UID MOVE") == ["UID MOVE"] * 2
    assert server.uids("INBOX") == []


# ── Refusals ──


@pytest.mark.parametrize("status", ["NO", "BAD"])
@pytest.mark.parametrize("refused", ["UID COPY", "UID STORE", "UID EXPUNGE"])
@pytest.mark.parametrize("uids", [["7"], ["7", "8"]], ids=["one", "many"])
def test_a_refused_step_leaves_the_messages_and_says_so(server, uids, refused, status):
    server.capabilities = UIDPLUS
    server.refuse[refused] = f"{status} denied"

    result = delete(uids)

    assert result.done == () and result.unknown == ()
    assert uids_of(result.failed) == uids
    assert {item.code for item in result.failed} == {"refused_by_provider"}
    assert server.uids("INBOX") == [7, 8, 9, 90521]
    # Not left marked for whoever empties the folder next.
    assert [server.flags("INBOX", uid) for uid in (7, 8, 9)] == [set(), set(), {"\\Deleted"}]


def test_a_refused_step_does_not_take_back_anothers_mark(server):
    server.refuse["UID EXPUNGE"] = "NO denied"
    assert uids_of(delete_for_good(["7", "9"]).failed) == ["7", "9"]
    assert [server.flags("INBOX", uid) for uid in (7, 9)] == [set(), {"\\Deleted"}]


def test_an_expunge_that_only_says_it_worked_is_a_failure(server):
    server.refuse["UID EXPUNGE"] = "OK done"
    assert uids_of(delete_for_good(["7"]).failed) == ["7"]
    assert server.flags("INBOX", 7) == set()


def test_one_message_that_cannot_be_copied_does_not_hold_up_the_others(server):
    server.capabilities = UIDPLUS
    server.refuse["UID COPY"] = lambda args: "NO too large" if b"8" in args[0].split(b",") else None

    result = delete(["7", "8", "90521"])

    assert result.done == ("7", "90521")
    assert uids_of(result.failed) == ["8"]
    assert subjects(server, "Trash") == ["m7", "m90521"]
    server.refuse.clear()
    assert delete(["8"]).done == ("8",)


def test_a_refused_flag_is_a_failure(server):
    server.refuse["UID STORE"] = "NO denied"
    assert uids_of(set_flag(["7"]).failed) == ["7"]


@pytest.mark.parametrize("change,capabilities", [(delete, ("IMAP4rev1",)), (delete_for_good, MOVE)])
def test_a_server_that_cannot_remove_one_message_is_not_asked_to(server, change, capabilities):
    server.capabilities = capabilities
    with pytest.raises(ExecutionError) as error:
        change(["7"])
    assert error.value.detail == contract.NOT_SUPPORTED
    assert server.uids("INBOX") == [7, 8, 9, 90521] and server.uids("Trash") == []
    assert server.flags("INBOX", 7) == set()


def test_a_folder_that_can_only_be_read_is_reported(server):
    server.refuse["SELECT"] = "OK [READ-ONLY] done"
    with pytest.raises(ExecutionError) as error:
        set_flag(["7"])
    assert error.value.message == "INBOX can only be read"


# ── Which message, and which folder ──


@pytest.mark.parametrize("change", [set_flag, move, delete, delete_for_good])
def test_a_uid_that_is_gone_touches_no_other_message(server, change):
    result = change(["2", "junk", "5031"])
    assert result.missing == ("2", "junk", "5031") and result.done == ()
    assert verbs(server, "UID STORE", "UID MOVE", "UID COPY", "UID EXPUNGE") == []


def test_a_message_named_twice_is_changed_once(server):
    server.capabilities = UIDPLUS
    assert delete(["7", "7"]).done == ("7",)
    assert subjects(server, "Trash") == ["m7"]


def test_a_uid_that_now_names_another_message_is_corrected(server):
    ref = MessageRef("8", "<m90521@x>")
    result = asyncio.run(mail.delete_messages(ALICE, [ref], "INBOX", "acct"))
    assert result.done == ("8",)
    assert subjects(server, "Trash") == ["m90521"]


@pytest.mark.parametrize("ref", [MessageRef("7"), MessageRef("123", "<m7@x>")], ids=["uid", "message-id"])
def test_a_lookup_that_is_refused_does_not_mean_the_message_is_gone(server, ref):
    server.refuse["UID SEARCH"] = "NO busy"
    with pytest.raises(ExecutionError) as error:
        asyncio.run(mail.delete_messages(ALICE, [ref], "INBOX", "acct"))
    assert error.value.detail != contract.MESSAGE_NOT_FOUND


@pytest.mark.parametrize("to", ["Cabinet", "Robin", "Old spam reports", "Projects/Archive", ""])
@pytest.mark.parametrize("uids", [["7"], ["7", "8"]], ids=["one", "many"])
def test_a_move_to_a_folder_that_is_missing_changes_nothing(server, uids, to):
    server.add_folder("Spam", flags=("\\Junk",))
    with pytest.raises(ExecutionError) as error:
        move(uids, to)
    assert error.value.detail == contract.FOLDER_MISSING
    assert server.uids("INBOX") == [7, 8, 9, 90521]
    assert not any(server.uids(name) for name in server.folders if name != "INBOX")


@pytest.mark.parametrize("to", ["Trash", "Bin", "Deleted Items", "INBOX.Trash", "[Gmail]/Bin"])
def test_a_usual_name_finds_the_real_trash(server, to):
    del server.folders["Trash"]
    server.add_folder("[Gmail]/Papierkorb", flags=("\\Trash",))
    assert move(["7"], to).moved_to == "[Gmail]/Papierkorb"
    assert subjects(server, "[Gmail]/Papierkorb") == ["m7"]


@pytest.mark.parametrize("capabilities", [MOVE, UIDPLUS])
def test_a_move_to_the_same_folder_is_refused(server, capabilities):
    """Copying a message to its own folder and removing it could lose both."""
    server.capabilities = capabilities
    server.add_message("Trash", simple_message("old"), uid=3)
    for change in (lambda: move(["7"], "INBOX"), lambda: delete(["3"], "Trash")):
        with pytest.raises(ExecutionError) as error:
            change()
        assert error.value.detail == contract.ALREADY_THERE
    assert server.uids("INBOX") == [7, 8, 9, 90521] and server.uids("Trash") == [3]


@pytest.mark.parametrize("uids", [["7"], ["7", "8"]], ids=["one", "many"])
@pytest.mark.parametrize("capabilities", [MOVE, UIDPLUS])
def test_a_missing_trash_is_created(server, capabilities, uids):
    """#106"""
    server.capabilities = capabilities
    del server.folders["Trash"]
    result = delete(uids)
    assert (list(result.done), result.moved_to) == (uids, "Trash")
    assert subjects(server, "Trash") == [f"m{uid}" for uid in uids]


def test_a_trash_that_cannot_be_created_is_a_failure(server):
    del server.folders["Trash"]
    server.refuse["CREATE"] = "NO denied"
    assert uids_of(delete(["7"]).failed) == ["7"]
    assert 7 in server.uids("INBOX")


# ── A connection that breaks ──


def _moves(capabilities, refuse=(), trash=True):
    return capabilities, dict(refuse), trash


STAGES = {
    "flag": (set_flag, *_moves(BOTH)),
    "move": (delete, *_moves(MOVE)),
    "copy": (delete, *_moves(UIDPLUS)),
    "move-lies": (delete, *_moves(BOTH, {"UID MOVE": "OK done"})),
    "create-trash": (delete, *_moves(MOVE, trash=False)),
    "permanent": (delete_for_good, *_moves(BOTH)),
}
CHANGING = ("UID STORE", "UID MOVE", "UID COPY", "UID EXPUNGE")


@pytest.mark.parametrize("uids", [["7"], ["7", "8"]], ids=["one", "many"])
@pytest.mark.parametrize("after", [False, True], ids=["before", "after"])
@pytest.mark.parametrize("stage", STAGES)
def test_a_connection_that_breaks_at_any_command_is_never_a_success(server, stage, after, uids):
    """Every command of the change in turn, both when the server never saw it
    and when only its answer was lost."""
    change, server.capabilities, server.refuse, trash = STAGES[stage]
    before = {name: dict(folder.messages) for name, folder in server.folders.items()}

    def reset():
        connections.drop()
        server.commands.clear()
        for name, messages in before.items():
            server.add_folder(name, flags=() if name == "Old Mail" else ("\\" + name,)).messages = {
                uid: type(m)(uid, m.raw, {"\\Deleted"} if uid == 9 else set()) for uid, m in messages.items()}
            server.folders[name].uidnext = 90522
        if not trash:
            server.folders.pop("Trash", None)

    reset()
    assert list(change(uids).done) == uids
    sent = [command.decode() for command in server.commands]
    # From reading the flags on, which a permanent delete does first, the
    # change counts as under way.
    first_change = next(n for n, command in enumerate(sent, 1) if command.startswith((*CHANGING, "UID FETCH")))
    server.drop_after = after

    for server.drop_at in range(1, len(sent) + 1):
        where = f"{'after' if after else 'before'} {sent[server.drop_at - 1]!r}"
        reset()
        try:
            result = change(uids)
        except ExecutionError as error:
            assert server.drop_at < first_change, where
            assert error.code is ErrorCode.PROVIDER_UNREACHABLE, where
        else:
            assert server.drop_at >= first_change, where
            assert result.done == () and result.failed == (), where
            assert uids_of(result.unknown) == uids, where
            assert {item.code for item in result.unknown} == {"outcome_unknown"}, where
        # Nothing is tried again, and no message is in neither folder.
        assert [c.decode() for c in server.commands[:server.drop_at]] == sent[:server.drop_at], where
        assert not any(c.decode().startswith((*CHANGING, "CREATE")) for c in server.commands[server.drop_at:]), where
        if change is not delete_for_good:
            kept = subjects(server, "INBOX") + (subjects(server, "Trash") if "Trash" in server.folders else [])
            assert {"m7", "m8", "m9", "m90521"} <= set(kept), where
        assert {8, 9, 90521} - set(map(int, uids)) <= set(server.uids("INBOX")), where


def test_a_break_in_a_later_part_keeps_what_was_done(server, monkeypatch):
    monkeypatch.setattr(changes, "_PER_COMMAND", 1)

    def break_the_next(_args):
        # After this move come the SELECT and SEARCH that check it.
        server.drop_at = server.drop_at or len(server.commands) + 3

    server.refuse["UID MOVE"] = break_the_next
    result = delete(["7", "8", "90521"])

    assert result.done == ("7",)
    assert uids_of(result.unknown) == ["8"]
    assert uids_of(result.failed) == ["90521"]
    assert result.failed[0].code == "provider_unreachable"


# ── Lists ──


@pytest.mark.parametrize("change,left", [(delete, {"8", "9", "90521"}), (delete_for_good, {"8", "9", "90521"})])
def test_a_change_updates_the_saved_rows_and_the_recent_list(server, change, left):
    routes = mail_routes()
    assert len(list_folder(routes)["emails"]) == 4
    change(["7"])
    assert {row.uid for row in saved_rows()} == left
    assert {email["uid"] for email in list_folder(routes)["emails"]} == left


def test_a_flag_updates_the_saved_rows_and_the_recent_list(server):
    routes = mail_routes()
    list_folder(routes)
    set_flag(["7"])
    assert {row.uid for row in saved_rows() if row.is_read} == {"7"}
    assert {email["uid"] for email in list_folder(routes)["emails"] if email["is_read"]} == {"7"}


@pytest.mark.parametrize("refuse", [{"UID MOVE": "NO denied", "UID COPY": "NO denied"}, {"UID EXPUNGE": "NO denied"}])
def test_a_failed_change_keeps_the_saved_rows(server, refuse):
    list_folder(mail_routes())
    if "UID EXPUNGE" in refuse:
        server.capabilities = UIDPLUS
    server.refuse = refuse
    assert delete(["7"]).failed
    assert {row.uid for row in saved_rows()} == {"7", "8", "9", "90521"}


def test_after_a_lost_answer_the_next_list_asks_the_server(server):
    routes = mail_routes()
    list_folder(routes)
    server.refuse["LIST"] = lambda _args: setattr(server, "drop_at", len(server.commands) + 1)  # the move
    server.drop_after = True
    assert delete(["7"]).unknown
    server.refuse.clear()
    # The page shows the saved rows at once, but not as an up-to-date list.
    assert list_folder(routes)["sync"]["stale"]
    finish_refreshes()
    assert {email["uid"] for email in list_folder(routes)["emails"]} == {"8", "9", "90521"}


def test_a_message_found_to_be_gone_leaves_the_saved_rows(server):
    list_folder(mail_routes())
    server.expunge("INBOX", 7)
    assert delete(["7"]).missing == ("7",)
    assert {row.uid for row in saved_rows()} == {"8", "9", "90521"}


# ── Who may change what ──


def test_changing_mail_needs_the_permission(server):
    reader = Caller("alice", CallerKind.APP, frozenset({contract.READ}))
    for work in (mail.set_flag(reader, contract.refs(["7"]), contract.SEEN),
                 mail.move_messages(reader, contract.refs(["7"]), "Trash"),
                 mail.archive_messages(reader, contract.refs(["7"])),
                 mail.delete_messages(reader, contract.refs(["7"]))):
        with pytest.raises(ExecutionError) as error:
            asyncio.run(work)
        assert error.value.code is ErrorCode.NOT_ALLOWED
    assert server.commands == []


def test_another_users_mail_cannot_be_changed(server):
    with pytest.raises(ExecutionError) as error:
        asyncio.run(mail.delete_messages(app_caller("mallory"), contract.refs(["7"]), "INBOX", "acct"))
    assert error.value.detail == contract.ACCOUNT_NOT_FOUND
    assert server.commands == []


# ── What the web app answers ──


def test_the_web_answers_tell_a_lost_answer_from_a_failure(server, monkeypatch):
    monkeypatch.setattr("routes.email.email_routes._assert_owns_account", lambda *_a: None)
    routes = mail_routes()
    account = {"folder": "INBOX", "account_id": "acct", "owner": "alice"}
    server.refuse["LIST"] = lambda _args: setattr(server, "drop_at", len(server.commands) + 1)  # the move

    one = routes["delete_email"]("7", message_id=None, **account)
    assert one["success"] is False and one["outcome_unknown"] is True
    many = routes["delete_email_bulk"]({"uids": ["7", "8"], "folder": "INBOX", "account_id": "acct"}, owner="alice")
    assert many["success"] is False and many["deleted_uids"] == []
    assert many["unknown_uids"] == many["failed_uids"] == ["7", "8"]

    server.refuse = {"UID MOVE": "NO denied", "UID COPY": "NO denied"}
    one = routes["delete_email"]("7", message_id=None, **account)
    assert one == {"success": False, "error": "The mail server did not move the message"}
    many = routes["delete_email_bulk"]({"uids": ["7"], "folder": "INBOX", "account_id": "acct"}, owner="alice")
    assert many["error"] == "Failed to delete requested emails" and "unknown_uids" not in many


def test_deleting_a_message_that_is_gone_is_already_done(server):
    answer = mail_routes()["delete_email"]("123", folder="INBOX", account_id="acct", message_id=None, owner="alice")
    assert answer == {"success": True, "already_deleted": True}


# ── The spam filter ──


def test_the_spam_filter_moves_the_message_it_judged(server):
    from routes.email.email_pollers import _move_to_spam

    server.add_folder("Junk", flags=("\\Junk",))
    assert asyncio.run(_move_to_spam("alice", "acct", "8", "<m90521@x>", "Junk")) is True
    assert subjects(server, "Junk") == ["m90521"]
    assert asyncio.run(_move_to_spam("alice", "acct", "8", "", "Nowhere")) is False
    assert 8 in server.uids("INBOX")

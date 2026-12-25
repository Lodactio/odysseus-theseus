"""Flagging, moving and deleting messages.

A change is only reported as made once the provider's folder shows it: some
servers answer OK to a move and move nothing (#108). When the connection
breaks before that is known, the outcome is unknown, and nothing is repeated.

Everything here blocks, and expects its caller to hold one of the mailbox's
places (see ``src/mail/interface.py``).
"""
from __future__ import annotations

import imaplib
import logging
from typing import Callable, Iterable, Optional, Sequence

from src.email_folder_sync import encode_uid_set
from src.email_imap import ImapSession
from src.email_imap_search import quote
from src.execution.errors import ErrorCode, ExecutionError
from src.mail import contract
from src.mail.contract import ChangeResult, ClearedReminders, MessageRef, UnchangedMessage, mail_error
from src.mail.server import folders, index, lists, messages, recent
from src.mail.server.index import Box
from src.mail.server.lists import Mailbox

logger = logging.getLogger(__name__)

# UIDs in one command. Servers limit the length of a command line.
_PER_COMMAND = 200

# "Junk" may be called "Spam" here. Any other name means only that folder.
_NAMED_ROLES = frozenset({"trash", "junk", "archive"})

# Changes these UIDs of the open folder and returns those that are still as
# they were.
_Change = Callable[[Sequence[str]], Iterable[str]]


# ── The changes ──


def set_flag(mailbox: Mailbox, refs: Sequence[MessageRef], folder: str, flag: str, on: bool) -> ChangeResult:
    if flag not in contract.SETTABLE_FLAGS:
        raise mail_error(ErrorCode.INVALID_REQUEST, f"This flag cannot be set: {flag}")

    def prepare(session: ImapSession, _source: str) -> tuple[_Change, str]:
        return lambda uids: uids if session.try_store(uids, [flag], add=on) is None else (), ""

    return _apply(mailbox, refs, folder, prepare, lambda box, name, uids: index.set_flag(box, name, uids, flag, on),
                  "The mail server refused to change the message")


def move(mailbox: Mailbox, refs: Sequence[MessageRef], folder: str, to: str, role: str = "") -> ChangeResult:
    """Move messages to the folder that ``to`` or else ``role`` means. The
    Trash is created when the account has none (#106)."""
    def prepare(session: ImapSession, source: str) -> tuple[_Change, str]:
        target = _destination(session, to, role)
        if folders.saved_name(target) == source:
            # Copying it there and removing the original could remove both.
            raise mail_error(ErrorCode.INVALID_REQUEST, f"The message is already in {target}", contract.ALREADY_THERE)
        if not session.has_capability("MOVE") and not session.can_expunge_uids():
            raise mail_error(ErrorCode.REFUSED_BY_PROVIDER, "This mail server cannot move a single message "
                                                            "(it lacks MOVE and UIDPLUS)", contract.NOT_SUPPORTED)
        return lambda uids: _move(session, source, uids, target), target

    return _apply(mailbox, refs, folder, prepare, index.remove, "The mail server did not move the message")


def delete(mailbox: Mailbox, refs: Sequence[MessageRef], folder: str, permanent: bool) -> ChangeResult:
    """Move messages to the Trash or, with ``permanent``, remove them and no
    others from the server."""
    if not permanent:
        return move(mailbox, refs, folder, "", "trash")

    def prepare(session: ImapSession, source: str) -> tuple[_Change, str]:
        if not session.can_expunge_uids():
            # Only an EXPUNGE of the whole folder is left, and that would also
            # remove what another mail program marked as deleted (#79).
            raise mail_error(
                ErrorCode.REFUSED_BY_PROVIDER, "This mail server cannot permanently delete a single message (it lacks "
                "UIDPLUS). Nothing was deleted; move it to Trash instead.", contract.NOT_SUPPORTED)

        def remove(uids: Sequence[str]) -> Iterable[str]:
            session.delete_uids(uids)
            return _still_there(session, source, uids)

        return remove, ""

    return _apply(mailbox, refs, folder, prepare, index.remove, "The mail server did not delete the message")


def clear_reminders(mailbox: Mailbox, permanent: bool) -> ClearedReminders:
    """Delete the reminders that Theseus sent the user, wherever they are. A
    folder that cannot be searched or changed hides only itself."""
    searched: list[str] = []
    found: dict[str, list[str]] = {}
    # Reminders carry a header, or at least the subject when a provider took
    # that away. Those from before there was either only count when they came
    # from the user's own address.
    criteria = ['HEADER X-Odysseus-Kind "reminder"', 'SUBJECT "Reminder (Odysseus):"'] + [
        f'FROM {quote(address)} SUBJECT "Reminder:"' for address in sorted(mailbox.addresses())]
    with lists.provider_errors(), mailbox.session() as session:
        sent = folders.match(folders.listing(session), "", "sent") or folders.configured("sent")
        for folder in dict.fromkeys(("INBOX", sent, "All Mail", "[Gmail]/All Mail")):
            if session.try_select(folder) is None:
                continue
            searched.append(folder)
            uids: set[int] = set()
            for wanted in criteria:
                uids.update(session.try_search(f"({wanted})") or ())
            if uids:
                found[folder] = [str(uid) for uid in sorted(uids)]
    deleted = failed = 0
    for folder, uids in found.items():
        try:
            result = delete(mailbox, contract.refs(uids), folder, permanent)
        except ExecutionError as exc:
            logger.warning("Reminders in %s were not deleted: %s", folder, exc)
            failed += len(uids)
            continue
        deleted += len(result.done)
        # With Gmail, deleting a message in one folder removes it from the
        # next one too.
        failed += len(result.failed) + len(result.unknown) - len(result.missing)
    return ClearedReminders(deleted, failed, tuple(searched))


def _destination(session: ImapSession, to: str, role: str) -> str:
    if not role and folders.role_from_name(to) in _NAMED_ROLES:
        role = folders.role_from_name(to)
    listed = folders.listing(session)
    found = folders.match(listed, to, role)
    if found:
        return found
    if role == "trash":
        return folders.ensure(session, role)
    if folders.saved_name(to) == "INBOX" and to:
        return "INBOX"
    if listed:
        raise mail_error(ErrorCode.INVALID_REQUEST, f"Folder not found: {to or folders.configured(role)}", contract.FOLDER_MISSING)
    return to or folders.configured(role)  # The server did not list its folders.


def _move(session: ImapSession, source: str, uids: Sequence[str], target: str) -> Sequence[str]:
    """MOVE, then one more try another way for what is still there."""
    left = uids
    if session.has_capability("MOVE"):
        session.try_move(uids, target)
        left = _still_there(session, source, uids)
        if not left:
            return left
    if session.can_expunge_uids():
        copied = left if session.try_copy(left, target) else (
            # One message that cannot be copied must not hold up the others.
            [uid for uid in left if session.try_copy([uid], target)] if len(left) > 1 else [])
        if not copied:
            return left
        session.delete_uids(copied)
    elif len(uids) > 1:
        # Some servers only move messages one at a time.
        for uid in left:
            session.try_move([uid], target)
    else:
        return left
    return _still_there(session, source, uids)


def _still_there(session: ImapSession, source: str, uids: Sequence[str]) -> list[str]:
    session.select(source)  # What the connection knew of the folder may be out of date.
    present = _present(session, uids)
    return [uid for uid in uids if uid in present]


def _present(session: ImapSession, uids: Sequence[str]) -> set[str]:
    """Which of ``uids`` the open folder has. Asked with SEARCH, because not
    every server names the UID in its answer to a FETCH of nothing else."""
    found: set[str] = set()
    for part in _parts(uids):
        found.update(lists.found_uids(session.try_search(f"UID {encode_uid_set(map(int, part))}")))
    return found


def _parts(uids: Sequence[str]) -> Iterable[Sequence[str]]:
    return (uids[start:start + _PER_COMMAND] for start in range(0, len(uids), _PER_COMMAND))


# ── Making a change ──


def _apply(mailbox: Mailbox, refs: Sequence[MessageRef], folder: str,
           prepare: Callable[[ImapSession, str], tuple[_Change, str]],
           save: Callable[[Box, str, Iterable[str]], None], refusal: str) -> ChangeResult:
    """Find the messages, change them a part at a time, and keep the saved
    rows and the recent lists in step.

    What goes wrong before the first change is raised. After that it is in
    the answer, message by message."""
    box, name, target = mailbox.box, folders.saved_name(folder), ""
    asked: dict[str, list[str]] = {}  # UID in the folder -> what the caller called it
    done: list[str] = []
    failed: list[UnchangedMessage] = []
    unknown: list[UnchangedMessage] = []
    waiting: list[str] = []
    under_way: Sequence[str] = ()

    def note(names: list, uids: Iterable[str], code: ErrorCode, message: str) -> None:
        names += [UnchangedMessage(called, code.value, message) for uid in uids for called in asked[uid]]

    try:
        with mailbox.session() as session:
            name = _open(session, box, folder)
            asked, missing = _find(session, name, refs)
            if missing:
                _forget_missing(box, name, missing)
                failed += [UnchangedMessage(ref.uid or ref.message_id, ErrorCode.INVALID_REQUEST.value,
                                            "Email not found", contract.MESSAGE_NOT_FOUND) for ref in missing]
            waiting = list(asked)
            if waiting:
                change, target = prepare(session, name)
            while waiting:
                under_way, waiting = waiting[:_PER_COMMAND], waiting[_PER_COMMAND:]
                left = set(change(under_way))
                changed = [uid for uid in under_way if uid not in left]
                # Under the names they were asked for too: a stale UID must
                # not stay in a list.
                with recent.changing(box.account):
                    save(box, name, dict.fromkeys(
                        changed + [called for uid in changed for called in asked[uid] if called.isdigit()]))
                done += [called for uid in changed for called in asked[uid]]
                note(failed, [uid for uid in under_way if uid in left], ErrorCode.REFUSED_BY_PROVIDER, refusal)
                under_way = ()
    except (imaplib.IMAP4.error, OSError, ExecutionError) as exc:
        error = lists.provider_error(exc)
        if not under_way and not done and len(waiting) == len(asked):
            raise error from exc
        logger.warning("Changing mail in %s was cut short: %s", name, error)
        with recent.changing(box.account):
            pass  # The rows stay until the next list corrects them.
        note(unknown, under_way, ErrorCode.OUTCOME_UNKNOWN, contract.UNKNOWN_CHANGE)
        note(failed, waiting, error.code, "The mail server stopped answering before this message was changed")
    return ChangeResult(name, tuple(done), tuple(failed), tuple(unknown), target)


def _open(session: ImapSession, box: Box, folder: str) -> str:
    try:
        return lists.open_folder(session, box, folders.saved_name(folder), recent.epoch(), readonly=False)[0]
    except imaplib.IMAP4.readonly as exc:
        raise mail_error(ErrorCode.REFUSED_BY_PROVIDER, f"{folder} can only be read", contract.NOT_SUPPORTED) from exc


def _find(session: ImapSession, folder: str, refs: Sequence[MessageRef]) -> tuple[dict[str, list[str]], list[MessageRef]]:
    """``{UID: the names it was asked by}`` of the messages in the open
    folder, and the refs that name none. A lookup that the server refuses is
    an error, not a message that is gone."""
    refs = list(dict.fromkeys(refs))
    present = _present(session, [ref.uid for ref in refs if not ref.message_id and messages.is_uid(ref.uid)])
    asked: dict[str, list[str]] = {}
    missing = []
    for ref in refs:
        uid: Optional[str] = ref.uid if ref.uid in present else None
        if ref.message_id:
            try:
                uid = messages.locate(session, folder, ref)
            except ExecutionError as exc:
                if exc.detail != contract.MESSAGE_NOT_FOUND:
                    raise
        if uid is None:
            missing.append(ref)
        else:
            asked.setdefault(uid, []).append(ref.uid or ref.message_id)
    return asked, missing


def _forget_missing(box: Box, folder: str, missing: Sequence[MessageRef]) -> None:
    uids = [ref.uid for ref in missing if ref.uid]
    if uids:
        with recent.changing(box.account, folder):
            index.remove(box, folder, uids)

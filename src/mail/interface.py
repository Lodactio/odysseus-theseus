"""The one way in to mail: the app, the agent, tasks, API tokens and the
command line call these functions, and only these reach the mail server.

Every function takes the :class:`Caller` first, checks what it may do, and
answers with the plain data in ``src/mail/contract.py``. Failures are
``ExecutionError`` with a shared name; callers turn them into their own words.

Functions that may talk to a provider are async and wait for a free place at
that mailbox (``email_connections_per_account``) before they take a mail
thread. Functions that only use the database are plain, because renaming a
user has to finish without giving up the event loop.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import uuid
from dataclasses import asdict, replace
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Optional, Sequence

from src.email_limits import (
    UNSUBSCRIBE_DEFAULT_LIMIT, UNSUBSCRIBE_MAX_LIMIT, UNSUBSCRIBE_MAX_SCAN, agent_imap_timeout_seconds,
)
from src.execution.caller import Caller, CallerKind
from src.execution.errors import ErrorCode, ExecutionError
from src.mail import contract
from src.mail.contract import (
    Account, AttachmentFile, AttachmentList, BlockedSender, BlockResult, ChangeResult, CheckedMessage,
    ClearedReminders, Contact, DeliveryRun, Folder, ListRequest, Message, MessageList, MessageRef, OpenedMessage,
    OriginalFile, OutboxItem, OutgoingMessage, OwnedAccount, Preview, RenameReceipt, SavedDraft, SearchRequest,
    Sender, SendResult, StandInLabels, UnreadSummary, UnsubscribeMethod, UnsubscribeOffer, UnsubscribeScan, mail_error,
)
from src.mail.server import (
    accounts, blocked, changes, connections, contacts, folders, google, index, lists, messages, outbox, recent, sending,
    stand_in, unsubscribe, user_data,
)

logger = logging.getLogger(__name__)

CONNECTIONS_PER_ACCOUNT_RANGE = connections.PER_ACCOUNT_RANGE
LIST_CACHE_SECONDS_RANGE = recent.SECONDS_RANGE

# Tables in the app's database that only the mail server reads and writes.
# Renaming and removing a user skips them, see "A user's mail data" below.
OWN_TABLES = frozenset({"email_accounts"})

# Fields that only a Google sign-in may set.
_OAUTH_FIELDS = {"oauth_provider", "oauth_access_token", "oauth_refresh_token", "oauth_token_expiry"}


def _require(caller: Caller, permission: str) -> None:
    from src.owner_identity import auth_disabled

    if not caller.allows(permission):
        raise mail_error(ErrorCode.NOT_ALLOWED, f"This needs the {permission} permission", permission)
    if not caller.user and not auth_disabled():
        raise mail_error(ErrorCode.NEEDS_SIGN_IN, "Email account requires an authenticated owner")


# ── Accounts ──


def list_accounts(caller: Caller) -> list[Account]:
    """The caller's accounts, the default first, disabled ones included."""
    _require(caller, contract.READ)
    if stand_in.answers(caller.user):
        return stand_in.accounts(caller.user)
    return accounts.list_accounts(caller.user)


def find_account(caller: Caller, selector: str = "") -> Optional[Account]:
    """The account that an agent means by an id or a part of a name or an
    address, or the default when it names none. None for the one account that
    can be set up without a name; every other function takes no ``account_id``
    for that one too.

    Raises ``account_not_found``, with the names there are."""
    _require(caller, contract.READ)
    if stand_in.answers(caller.user) and not selector:
        return None  # all of the test mailbox
    usable = [account for account in list_accounts(caller) if account.enabled]
    row = accounts.choose([asdict(account) for account in usable], str(selector or ""))
    if row is not None:
        return next(account for account in usable if account.id == row["id"])
    if caller.user and not usable:
        raise contract.account_not_found("No email account is configured for the authenticated owner")
    if selector:
        names = ", ".join(f"{account.name or account.imap_user} <{account.imap_user or account.from_address or '?'}>"
                          for account in usable)
        raise contract.account_not_found(
            f"Email account not found for selector {selector!r}. Available accounts: {names}")
    return None


def account_settings(caller: Caller, account_id: Optional[str] = None) -> dict:
    """The saved settings of an account for its owner to change, without its
    passwords."""
    _require(caller, contract.MANAGE_ACCOUNTS)
    return accounts.settings_for(caller.user, account_id)


def test_labels(caller: Caller) -> dict[str, StandInLabels]:
    """What the test mailbox says the AI thinks of its messages, by UID.
    Empty for real mail, whose labels the AI features keep themselves."""
    _require(caller, contract.READ)
    return stand_in.labels(caller.user) if stand_in.answers(caller.user) else {}


def check_account(caller: Caller, account_id: str) -> None:
    """Raise ``account_not_found`` unless the caller may use this account.
    Whether somebody else has it is not revealed."""
    _require(caller, contract.READ)
    if stand_in.answers(caller.user) and stand_in.has_account(caller.user, account_id):
        return
    if account_id:
        accounts.check_access(caller.user, account_id)


def sender_address(caller: Caller, account_id: Optional[str] = None) -> str:
    """The address the caller's account sends from, or "" when it has none."""
    _require(caller, contract.READ)
    if stand_in.answers(caller.user):
        found = stand_in.accounts(caller.user)
        return next((account for account in found if account.id == account_id), found[0]).from_address if found else ""
    return accounts.config_for(caller.user, account_id)["from_address"]


async def add_account(caller: Caller, fields: Mapping[str, Any]) -> str:
    """Save a new account and return its id."""
    _require(caller, contract.MANAGE_ACCOUNTS)
    await asyncio.to_thread(accounts.check_hosts, caller.user, fields)
    return accounts.add_account(caller.user, fields)


async def change_account(caller: Caller, account_id: str, fields: Mapping[str, Any]) -> None:
    """Change the given fields. A blank password keeps the saved one."""
    _require(caller, contract.MANAGE_ACCOUNTS)
    await asyncio.to_thread(accounts.check_hosts, caller.user, fields)
    accounts.change_account(caller.user, account_id, fields)


async def check_hosts(caller: Caller, fields: Mapping[str, Any]) -> None:
    """Raise when a mail host in ``fields`` may not be used."""
    _require(caller, contract.MANAGE_ACCOUNTS)
    await asyncio.to_thread(accounts.check_hosts, caller.user, fields)


def change_default_account(caller: Caller, fields: Mapping[str, Any]) -> None:
    """Change the caller's default account, or create it. Check new hosts
    with :func:`check_hosts` first."""
    _require(caller, contract.MANAGE_ACCOUNTS)
    accounts.change_default_account(caller.user, fields)


def remove_account(caller: Caller, account_id: str) -> None:
    _require(caller, contract.MANAGE_ACCOUNTS)
    accounts.remove_account(caller.user, account_id)


def set_default_account(caller: Caller, account_id: str) -> None:
    _require(caller, contract.MANAGE_ACCOUNTS)
    accounts.set_default(caller.user, account_id)


async def test_account(caller: Caller, fields: Mapping[str, Any]) -> dict:
    """Log in to the servers in ``fields``: ``{"ok", "imap", "smtp"}``. With
    an ``account_id``, the saved settings fill in what ``fields`` leaves out."""
    _require(caller, contract.MANAGE_ACCOUNTS)
    fields = {key: value for key, value in fields.items() if key not in _OAUTH_FIELDS}
    account_id = fields.pop("account_id", None)
    mailbox = ("test", caller.user)
    if account_id:
        accounts.check_access(caller.user, account_id)
        fields = accounts.saved_test_fields(account_id, fields)
        mailbox = ("account", account_id)
    return await connections.run(mailbox, connections.try_settings, fields, caller.user)


def start_google_sign_in(caller: Caller, account_id: str, redirect_uri: str) -> str:
    """The Google page to send the user to."""
    _require(caller, contract.MANAGE_ACCOUNTS)
    accounts.check_access(caller.user, account_id)
    return google.sign_in_url(account_id, caller.user, redirect_uri)


async def finish_google_sign_in(code: str, state: str, redirect_uri: str) -> None:
    """Save the tokens for the account that ``state`` names. Google calls
    this, not a signed-in user, so the signed ``state`` stands in for the
    caller. The reason for a refusal is in the error's ``detail``."""
    account_id, owner = google.started_by(state)
    answer = await asyncio.to_thread(google.exchange_code, code, redirect_uri)
    google.save_sign_in(account_id, owner, answer)


# ── Accounts, for work that acts for all users ──
#
# The schedulers and the health check of the admin. What they do with a
# mailbox goes through the functions that take its owner's ``Caller``.


def accounts_of_all_users() -> list[OwnedAccount]:
    """Every enabled account that somebody can use, the defaults first."""
    return accounts.of_all_users()


def all_account_ids() -> set[str]:
    """The ids of every account, disabled ones included."""
    return accounts.all_ids()


def account_owner(account_id: str) -> Optional[str]:
    """Whose an account is, "" when it has no owner. None when it does not
    exist (any more)."""
    return accounts.owner_of(account_id)


def needs_user() -> bool:
    """Whether mail can only be used in the name of a user: with sign-in on,
    or once an account belongs to somebody."""
    from src.owner_identity import auth_disabled

    if not auth_disabled():
        return True
    try:
        return any(accounts.user_key(row["owner"]) for row in accounts.enabled_rows())
    except Exception as exc:
        # The type only: no address of the database, and no credentials.
        logger.warning("The mail accounts could not be read (%s)", type(exc).__name__)
        return False


def check_connection(owner: str, account_id: str, timeout: float) -> None:
    """Log in to an account's incoming server and out again, or raise. Blocks,
    and does not wait for a free place: a health check has to end in time."""
    connection = connections.open_imap(accounts.config_for(owner, account_id), timeout)
    try:
        connection.logout()
    except Exception:
        pass


# ── A user's mail data ──
#
# For user management, which has already checked that the caller is an admin.


def rename_user(caller: Caller, old: str, new: str) -> RenameReceipt:
    """Move all of a user's mail data to a new name, or raise and change
    nothing. Keep the receipt until the rest of the rename has succeeded."""
    _require(caller, contract.MANAGE_ACCOUNTS)
    return user_data.rename(old, new)


def undo_rename_user(caller: Caller, receipt: RenameReceipt) -> None:
    _require(caller, contract.MANAGE_ACCOUNTS)
    user_data.undo_rename(receipt)


def remove_user(caller: Caller, user: str) -> int:
    """Delete all of a user's mail data here; mail at the provider stays.
    Returns the number of rows deleted. Safe to repeat."""
    _require(caller, contract.MANAGE_ACCOUNTS)
    return user_data.remove(user)


# ── Folders ──


async def list_folders(caller: Caller, account_id: Optional[str] = None) -> list[Folder]:
    """The account's folders in the server's order. Raises
    ``refused_by_provider`` when the server does not list them."""
    def work(mailbox: lists.Mailbox) -> list[Folder]:
        with lists.provider_errors(), mailbox.session() as session:
            return folders.list_all(session)

    return await _work(caller, account_id, work)


async def find_folder(caller: Caller, role: str, account_id: Optional[str] = None) -> str:
    """The name of the account's ``trash``, ``archive``, ``junk``, ``sent`` or
    ``drafts`` folder. Raises ``folder_missing`` when it has none."""
    def work(mailbox: lists.Mailbox) -> Optional[str]:
        with lists.provider_errors(), mailbox.session() as session:
            return folders.match(folders.listing(session), "", role)

    found = await _work(caller, account_id, work)
    if not found:
        raise mail_error(ErrorCode.INVALID_REQUEST, f"This account has no {role} folder", contract.FOLDER_MISSING)
    return found


# ── Lists and search ──
#
# ``freshness`` is one of four in the contract: ASK_PROVIDER for an answer
# that somebody will rely on, RECENT_IS_FINE for a page that has to appear at
# once, SAVED_ONLY for what can be had without the mail server, PROVIDER_ONLY
# for work that would take an old list for the present one.
#
# When the mail server cannot be asked, the answer is what is saved here, with
# ``problems`` saying why and how old it is. A failure is only raised when
# nothing is saved, or for PROVIDER_ONLY. The test mailbox is always asked:
# that costs nothing, and its file can be changed by hand.


def _find_mailbox(caller: Caller, account_id: Optional[str]) -> lists.Mailbox:
    # The agent's own time limit is an older setting that still counts.
    timeout = agent_imap_timeout_seconds() if caller.kind is CallerKind.AGENT else None
    return lists.Mailbox.find(caller.user, account_id, timeout)


async def list_messages(caller: Caller, request: ListRequest, account_id: Optional[str] = None,
                        freshness: str = contract.ASK_PROVIDER) -> MessageList:
    """A page of a folder, the newest first."""
    _require(caller, contract.READ)
    mailbox = await asyncio.to_thread(_find_mailbox, caller, account_id)
    if freshness == contract.SAVED_ONLY and not mailbox.is_stand_in:
        return await asyncio.to_thread(lists.saved, mailbox.box, request)
    if freshness == contract.RECENT_IS_FINE and not mailbox.is_stand_in:
        answer = await asyncio.to_thread(lists.at_once, mailbox.box, request)
        if answer is not None:
            if answer.refreshing:
                _renew(mailbox, request)
            return answer
    return await connections.run(
        _place(mailbox), lists.ask, mailbox, request, or_saved=freshness != contract.PROVIDER_ONLY)


def start_afresh(caller: Caller, folder: str = "INBOX", account_id: Optional[str] = None) -> None:
    """The user asked what the mail server has now. Ends the recent lists of
    the folder and the kept connections, which may be behind the server."""
    _require(caller, contract.READ)
    with recent.changing(account_id or None, folder):
        connections.drop(account_id, caller.user)


def _place(mailbox: lists.Mailbox) -> connections.Mailbox:
    return _place_of(mailbox.owner, mailbox.box.account_id)


def _place_of(owner: str, account_id: Optional[str]) -> connections.Mailbox:
    """Whose places are used: an account's, however it was named, or those of
    the one account that has no id."""
    return ("account", account_id) if account_id else ("user", str(owner or "").strip().lower())


def _renew(mailbox: lists.Mailbox, request: ListRequest) -> None:
    """Fetch a newer list on a thread of its own, so that waiting for one of
    the mailbox's places holds up nothing else."""
    key = recent.Key(mailbox.box, request)
    if not recent.begin_renewal(key):
        return

    def work():
        try:
            with connections.background_place(_place(mailbox)):
                lists.ask(mailbox, request)
        except Exception as exc:
            logger.warning("A mail list could not be refreshed: %s", exc)
        finally:
            recent.end_renewal(key)

    threading.Thread(target=work, daemon=True, name="email-list-refresh").start()


async def search_messages(caller: Caller, request: SearchRequest, account_id: Optional[str] = None,
                          freshness: str = contract.ASK_PROVIDER) -> MessageList:
    """Messages that match every word, folder by folder."""
    _require(caller, contract.READ)
    mailbox = await asyncio.to_thread(_find_mailbox, caller, account_id)
    if freshness == contract.SAVED_ONLY and not mailbox.is_stand_in:
        return await asyncio.to_thread(lists.search_saved, mailbox.box, request)
    return await connections.run(
        _place(mailbox), lists.search, mailbox, request, or_saved=freshness != contract.PROVIDER_ONLY)


async def list_every_account(caller: Caller, request: ListRequest) -> MessageList:
    """:func:`list_messages` for all of the caller's accounts together. An
    account that fails is in ``problems`` and does not hold up the others."""
    return await _every_account(caller, request.limit, lambda account_id: list_messages(caller, request, account_id))


async def search_every_account(caller: Caller, request: SearchRequest) -> MessageList:
    return await _every_account(caller, None, lambda account_id: search_messages(caller, request, account_id))


async def _every_account(caller: Caller, limit: Optional[int], ask: Callable) -> MessageList:
    _require(caller, contract.READ)
    rows = await asyncio.to_thread(_enabled_rows, caller)
    answers = await asyncio.gather(*(ask(row["id"]) for row in rows), return_exceptions=True)
    found, problems, good = [], [], []
    for row, answer in zip(rows, answers):
        if isinstance(answer, MessageList):
            good.append(answer)
            found += answer.messages
            problems += answer.problems
        elif isinstance(answer, Exception):
            error = answer if isinstance(answer, ExecutionError) else mail_error(ErrorCode.UNAVAILABLE, str(answer))
            problems.append(contract.AccountProblem(
                row["id"], row.get("name") or row.get("imap_user") or "", error.code.value, error.message))
        else:
            raise answer  # cancelled
    found.sort(key=lambda message: message.date_epoch, reverse=True)
    return MessageList(
        tuple(found[:limit]), sum(answer.total for answer in good),
        source=(contract.FROM_SAVED if good and all(answer.source == contract.FROM_SAVED for answer in good)
                else contract.FROM_PROVIDER),
        updated_at=min((answer.updated_at for answer in good if answer.updated_at), default=""),
        provider_found_nothing=bool(good) and all(answer.provider_found_nothing for answer in good),
        problems=tuple(problems))


def _enabled_rows(caller: Caller) -> list[dict]:
    if stand_in.answers(caller.user):
        return [asdict(account) for account in stand_in.accounts(caller.user)]
    return [row for row in accounts.enabled_rows() if accounts.visible_to(row, caller.user)]


def conversation(caller: Caller, account_id: Optional[str] = None, *, thread_id: str = "", message_id: str = "",
                 limit: int = 200) -> tuple[str, list[Message]]:
    """A conversation's id and its saved messages from every folder, the
    oldest first, by its id or by the Message-ID of one of them."""
    _require(caller, contract.READ)
    return index.conversation(index.box_for(caller.user, account_id), thread_id, message_id, limit)


def unread_summary(caller: Caller, folder: str = "INBOX", account_id: Optional[str] = None) -> Optional[UnreadSummary]:
    """How many saved messages are unread, for a notification dot. None when
    nothing of the folder is saved yet."""
    _require(caller, contract.READ)
    if stand_in.answers(caller.user):
        return None  # Its rows may be older than the file.
    return index.unread(index.box_for(caller.user, account_id), folder)


def is_answered(caller: Caller, *, message_id: str = "", folder: str = "INBOX", uid: str = "") -> bool:
    """Whether a saved row in any of the caller's accounts says that the
    message was answered."""
    _require(caller, contract.READ)
    boxes = [index.box_for(caller.user, row["id"]) for row in _enabled_rows(caller)] or [index.box_for(caller.user, None)]
    return index.answered(boxes, message_id, folder, uid)


# ── Messages, attachments and contacts ──
#
# A message is named by its folder and UID. Give the Message-ID too when it is
# known: the message is then still found when the UID is out of date, and
# never mistaken for another one.
#
# Files are handed over as paths in the owner's own folders, not as bytes.


async def _work(caller: Caller, account_id: Optional[str], work: Callable, /, *args, **kwargs):
    """Run ``work(mailbox, ...)`` for reading, with one of the mailbox's places."""
    _require(caller, contract.READ)
    mailbox = await asyncio.to_thread(_find_mailbox, caller, account_id)
    return await connections.run(_place(mailbox), work, mailbox, *args, **kwargs)


async def read_message(caller: Caller, ref: MessageRef, folder: str = "INBOX", account_id: Optional[str] = None, *,
                       full: bool = False, mark_seen: bool = False, related: bool = False,
                       freshness: str = contract.ASK_PROVIDER) -> OpenedMessage:
    """Open a message. ``full`` also fetches its attachments, and ``related``
    then those of the messages before it when it has none.

    Marking it as read is part of opening it. When that fails, the message is
    returned all the same, with ``mark_failed``. RECENT_IS_FINE prefers a copy
    that was opened before; ASK_PROVIDER uses one only when the mail server
    cannot be asked, and says so in ``problem``. PROVIDER_ONLY uses none."""
    _require(caller, contract.READ)
    mailbox = await asyncio.to_thread(_find_mailbox, caller, account_id)
    if freshness in (contract.RECENT_IS_FINE, contract.SAVED_ONLY) and not mailbox.is_stand_in:
        saved = await asyncio.to_thread(messages.at_once, mailbox.box, ref, folder, full=full, related=related)
        if saved is not None and mark_seen:
            saved = await connections.run(_place(mailbox), messages.mark_saved, mailbox, saved)
        if saved is not None:
            return saved
        if freshness == contract.SAVED_ONLY:
            raise mail_error(ErrorCode.INVALID_REQUEST, "This email is not saved here", contract.MESSAGE_NOT_FOUND)
    return await connections.run(
        _place(mailbox), messages.read, mailbox, ref, folder, full=full, mark_seen=mark_seen, related=related,
        or_saved=freshness == contract.ASK_PROVIDER)


async def read_headers(caller: Caller, ref: MessageRef, folder: str = "INBOX",
                       account_id: Optional[str] = None) -> Message:
    """What a reply needs to know of a message."""
    return await _work(caller, account_id, messages.headers, ref, folder)


async def preview_messages(caller: Caller, uids: Sequence[str], folder: str = "INBOX",
                           account_id: Optional[str] = None, *, headers: Sequence[str] = (),
                           text_bytes: int = 0) -> list[Preview]:
    """The named headers and the start of the text of many messages, for work
    that sorts them. A message that does not exist is left out."""
    return await _work(caller, account_id, messages.previews, folder, uids, headers, text_bytes)


async def list_attachments(caller: Caller, ref: MessageRef, folder: str = "INBOX",
                           account_id: Optional[str] = None) -> AttachmentList:
    return await _work(caller, account_id, messages.attachment_list, ref, folder)


async def save_attachment(caller: Caller, ref: MessageRef, number: int, folder: str = "INBOX",
                          account_id: Optional[str] = None) -> AttachmentFile:
    """Save the attachment with this index, fetching no other."""
    return await _work(caller, account_id, messages.save_attachment, ref, folder, number)


async def save_inline_image(caller: Caller, ref: MessageRef, content_id: str, folder: str = "INBOX",
                            account_id: Optional[str] = None) -> AttachmentFile:
    return await _work(caller, account_id, messages.save_inline_image, ref, folder, content_id)


async def save_attachments(caller: Caller, uids: Sequence[str], folder: str = "INBOX",
                           account_id: Optional[str] = None) -> dict[str, list[AttachmentFile]]:
    """Save everything attached to these messages, except the pictures of
    signatures. The answer has no entry for a message that was not fetched."""
    return await _work(caller, account_id, messages.save_attachments, folder, uids)


async def save_originals(caller: Caller, uids: Sequence[str], folder: str = "INBOX",
                         account_id: Optional[str] = None, *, message_limit: Optional[int] = None,
                         total_limit: Optional[int] = None) -> list[OriginalFile]:
    """Save whole messages, byte for byte. Delete the files after use.

    With limits, raises ``too_large`` when one is over ``message_limit`` bytes or all are
    over ``total_limit``, and ``size_unknown`` when that cannot be told."""
    return await _work(caller, account_id, messages.save_originals, folder, uids,
                       message_limit=message_limit, total_limit=total_limit)


async def find_contacts(caller: Caller, name: str, account_id: Optional[str] = None) -> list[Contact]:
    """People in the account's recent mail whose name or address matches."""
    return await _work(caller, account_id, contacts.find, name)


# ── Changes ──
#
# What cannot be started is raised as an error, and nothing was changed. After
# that the answer says for each message whether it was done, failed or is not
# known. A change goes on when its caller stops waiting, and the saved rows and
# recent lists are updated with it.


async def _change(caller: Caller, account_id: Optional[str], work: Callable, /, *args) -> ChangeResult:
    _require(caller, contract.CHANGE)
    mailbox = await asyncio.to_thread(_find_mailbox, caller, account_id)
    return await connections.run(_place(mailbox), work, mailbox, *args)


async def set_flag(caller: Caller, refs: Sequence[MessageRef], flag: str, on: bool = True, folder: str = "INBOX",
                   account_id: Optional[str] = None) -> ChangeResult:
    """Set or clear ``SEEN``, ``FLAGGED`` or ``ANSWERED``."""
    return await _change(caller, account_id, changes.set_flag, refs, folder, flag, on)


async def move_messages(caller: Caller, refs: Sequence[MessageRef], to: str, folder: str = "INBOX",
                        account_id: Optional[str] = None) -> ChangeResult:
    """Move messages to another folder. A usual name, such as "Junk", also
    finds the folder that has that role under another name."""
    return await _change(caller, account_id, changes.move, refs, folder, to)


async def archive_messages(caller: Caller, refs: Sequence[MessageRef], folder: str = "INBOX",
                           account_id: Optional[str] = None) -> ChangeResult:
    return await _change(caller, account_id, changes.move, refs, folder, "", "archive")


async def delete_messages(caller: Caller, refs: Sequence[MessageRef], folder: str = "INBOX",
                          account_id: Optional[str] = None, *, permanent: bool = False) -> ChangeResult:
    """Move messages to the Trash, which is created when there is none. With
    ``permanent`` they are gone for good."""
    return await _change(caller, account_id, changes.delete, refs, folder, permanent)


async def clear_reminders(caller: Caller, account_id: Optional[str] = None, *,
                          permanent: bool = False) -> ClearedReminders:
    """Delete the reminder messages that Theseus sent, wherever they are."""
    return await _change(caller, account_id, changes.clear_reminders, permanent)


# ── Newsletters and unwanted senders ──


async def scan_unsubscribe(caller: Caller, folder: str = "INBOX", account_id: Optional[str] = None, *,
                           limit: int = UNSUBSCRIBE_DEFAULT_LIMIT, max_scan: int = UNSUBSCRIBE_MAX_SCAN,
                           spam: Optional[Mapping[str, str]] = None) -> UnsubscribeScan:
    """The senders in the newest messages that can be unsubscribed from.
    ``spam`` maps the UID or the Message-ID of messages that the AI judged to
    be spam to the reason. Changes nothing."""
    limit = max(1, min(int(limit or UNSUBSCRIBE_DEFAULT_LIMIT), UNSUBSCRIBE_MAX_LIMIT))
    # Somebody waits for the answer, and going through the headers of a whole
    # mailbox can take minutes.
    max_scan = max(limit, min(int(max_scan or UNSUBSCRIBE_MAX_SCAN), UNSUBSCRIBE_MAX_SCAN))
    return await _work(caller, account_id, unsubscribe.scan, folder, limit, max_scan, spam or {})


async def unsubscribe_offer(caller: Caller, ref: MessageRef, folder: str = "INBOX",
                            account_id: Optional[str] = None) -> Optional[UnsubscribeOffer]:
    """How to unsubscribe from the list that sent a message. None when the
    message does not say."""
    return await _work(caller, account_id, unsubscribe.of_message, ref, folder)


async def unsubscribe_uids(caller: Caller, sender: str, folder: str = "INBOX",
                           account_id: Optional[str] = None) -> list[str]:
    """The UIDs of every message of ``sender`` that can be unsubscribed from."""
    return await _work(caller, account_id, unsubscribe.of_sender, sender, folder)


async def unsubscribe_from(caller: Caller, offer: UnsubscribeOffer, method: UnsubscribeMethod,
                           account_id: Optional[str] = None, *, to_junk: bool = False) -> tuple[SendResult, bool]:
    """Send the message that unsubscribes and, once it is sent, move the
    newsletter to the Trash, or to Junk. Returns what became of both."""
    _require(caller, contract.CHANGE)
    if not method.executable:
        raise mail_error(ErrorCode.INVALID_REQUEST, "This newsletter can only be unsubscribed from on a web page",
                         contract.NOT_SUPPORTED)
    result = await send(caller, OutgoingMessage(
        to=method.target, subject=method.subject, body=method.body, kind="unsubscribe", ref=offer.message.uid,
        save_copy=False), account_id)
    if not result.is_sent:
        return result, False
    refs, folder = [offer.message.ref], offer.message.folder
    try:
        filed = await (move_messages(caller, refs, "Junk", folder, account_id) if to_junk else
                       delete_messages(caller, refs, folder, account_id))
    except ExecutionError as exc:
        logger.warning("An unsubscribed message was left where it was: %s", exc)
        return result, False
    return result, bool(filed.done)


def blocked_senders(caller: Caller, account: str = "") -> list[BlockedSender]:
    """The senders the user has blocked, the newest first, or those that were
    blocked for one account."""
    _require(caller, contract.READ)
    return blocked.listing(caller.user, account)


async def block_senders(caller: Caller, senders: Sequence[str], uids: Sequence[str] = (), folder: str = "INBOX",
                        account_id: Optional[str] = None, *, reason: str = "", account: str = "",
                        move_existing: bool = True) -> BlockResult:
    """Block senders, and those of the messages ``uids``. With
    ``move_existing`` these messages, or else all in the folder from the
    senders, go to Junk. ``account`` is how the user named the account."""
    _require(caller, contract.CHANGE)
    uids = list(dict.fromkeys(str(uid).strip() for uid in uids if str(uid or "").strip()))
    found = {blocked.normalized(sender) for sender in senders}
    if uids:
        try:
            previews = await preview_messages(caller, uids, folder, account_id)
        except ExecutionError as exc:
            if not found - {""}:
                raise
            logger.warning("The senders of messages to block were not found: %s", exc)
            previews = []
        found |= {blocked.normalized(preview.message.from_address) for preview in previews}
    found.discard("")
    if not found:
        raise mail_error(ErrorCode.INVALID_REQUEST, "No valid sender address found to block.", contract.BAD_RECIPIENT)
    new = {sender: await asyncio.to_thread(blocked.add, caller.user, sender, reason, account)
           for sender in sorted(found)}
    result = BlockResult(tuple(sender for sender, is_new in new.items() if is_new),
                         tuple(sender for sender, is_new in new.items() if not is_new))
    if not move_existing:
        return result
    refs = contract.refs(uids)
    try:
        refs = refs or [
            message.ref for sender in sorted(found)
            for message in (await list_messages(caller, ListRequest(folder, sender=sender, limit=_MOVED_PER_SENDER),
                                                account_id, contract.PROVIDER_ONLY)).messages
            # FROM also matches a part of an address or a name.
            if blocked.normalized(message.from_address) == sender]
        if not refs:
            return result
        moved = await move_messages(caller, refs, "Junk", folder, account_id)
    except ExecutionError as exc:
        return replace(result, not_moved=len(refs), problem=exc.message)
    kept = moved.failed + moved.unknown
    return replace(result, moved=moved.done, not_moved=len(kept), problem=kept[0].message if kept else "")


def unblock_sender(caller: Caller, sender: str, account: str = "") -> int:
    """Take a sender off the list. Returns how many entries were removed."""
    _require(caller, contract.CHANGE)
    return blocked.remove(caller.user, sender, account)


# ── Sending ──
#
# Every message is written to the outbox first and handed to the mail server
# once. ``sent``, ``failed`` and ``unknown`` in the answer mean what they say,
# and nothing repeats a message on its own, whoever sent it. The copy in Sent
# and the mark on the original of a reply are part of sending, and need no
# permission of their own.

_NO_ACCOUNT_TO_SEND = "No SMTP-capable email account configured"
# Messages of a sender that go to Junk when the sender is blocked
_MOVED_PER_SENDER = 50
# How often to look whether a message that is being sent already has arrived.
_SAME_KEY_POLL_SECONDS = 0.2

_in_background: set[asyncio.Task] = set()


def _must_be_approved(caller: Caller) -> bool:
    """Whether this caller's messages wait for a person. When the setting
    cannot be read, those of agents and tasks do."""
    if caller.kind not in (CallerKind.AGENT, CallerKind.TASK):
        return False
    from src.settings import get_setting

    try:
        return bool(get_setting("agent_email_confirm", True))
    except Exception:
        return True


def _sending_config(caller: Caller, account_id: Optional[str]) -> dict:
    try:
        return accounts.send_config_for(caller.user, account_id)
    except ExecutionError as exc:
        if account_id or exc.detail != contract.ACCOUNT_NOT_FOUND:
            raise
        raise contract.account_not_found(_NO_ACCOUNT_TO_SEND) from exc


def sending_account(caller: Caller, account_id: Optional[str] = None) -> Sender:
    """The account a message would go out from: the named one, or else the
    first of the caller's that can send."""
    _require(caller, contract.READ)
    config = _sending_config(caller, account_id)
    return Sender(config.get("account_id"), config.get("account_name") or "", sending.sender_of(config))


def check_message(caller: Caller, message: OutgoingMessage, account_id: Optional[str] = None) -> CheckedMessage:
    """Everything :func:`send` checks before it writes the message down."""
    _require(caller, contract.SEND)
    message, recipients = sending.prepared(message)
    config = _sending_config(caller, account_id)
    return CheckedMessage(sending.sender_of(config), tuple(recipients), len(sending.build(message, config).as_bytes()))


async def send(caller: Caller, message: OutgoingMessage, account_id: Optional[str] = None, *, send_key: str = "",
               at: Optional[datetime] = None, wait: bool = True) -> SendResult:
    """Send a message now or, with ``at``, at that time.

    With ``wait`` the answer is the outcome, otherwise the message goes out in
    the background. The message of an agent or a scheduled task may be
    ``agent_draft`` instead: it then waits until a person approves it.

    Give a ``send_key`` when the request itself may be repeated. The same key
    never sends a second message; it answers with what became of the first.

    What cannot be sent at all is raised as an error, and nothing is saved.
    What an agent or a task sends from the test mailbox reaches nobody."""
    _require(caller, contract.SEND)
    if caller.kind in (CallerKind.AGENT, CallerKind.TASK) and stand_in.answers(caller.user):
        message, recipients = sending.prepared(message)
        return SendResult(f"test-{uuid.uuid4().hex}", contract.HELD if _must_be_approved(caller) else contract.SENT,
                          recipients=tuple(recipients), account_id=account_id,
                          from_address=sender_address(caller, account_id))
    entry, is_new = await asyncio.to_thread(_write_down, caller, message, account_id, send_key, at, wait)
    if not is_new:
        return await _first_outcome(entry, wait)
    if entry.status == contract.SENDING:
        return await _deliver_and_tell(entry)
    if entry.status == contract.PENDING and at is None:
        # The poller finds it when this process ends before it is done.
        task = asyncio.create_task(_deliver_in_background(entry))
        _in_background.add(task)
        task.add_done_callback(_in_background.discard)
    return entry.answer()


def _write_down(caller: Caller, message: OutgoingMessage, account_id: Optional[str], send_key: str,
                at: Optional[datetime], wait: bool) -> tuple[outbox.Entry, bool]:
    first = outbox.by_key(caller.user, send_key) if send_key else None
    if first is not None:
        return first, False
    message, _recipients = sending.prepared(message)
    account = _sending_config(caller, account_id).get("account_id")
    if _must_be_approved(caller):
        status = contract.HELD
    else:
        status = contract.SENDING if wait and at is None else contract.PENDING
    send_at = (at.astimezone(timezone.utc).replace(tzinfo=None) if at.tzinfo else at).isoformat() if at else ""
    return outbox.add(caller.user, account, message, status, send_at=send_at, send_key=send_key,
                      written_by=caller.kind.value)


def _sending_place(entry: outbox.Entry) -> connections.Mailbox:
    return _place_of(entry.owner, entry.account_id)


async def _deliver_and_tell(entry: outbox.Entry) -> SendResult:
    try:
        result = await connections.run(_sending_place(entry), sending.deliver, entry, entry.claimed_at)
    except BaseException:
        # Nothing happens here when the work has begun: it has its own claim.
        await asyncio.shield(asyncio.to_thread(outbox.give_up, entry.id, entry.claimed_at, "Sending was cancelled"))
        raise
    if result is None:
        found = await asyncio.to_thread(outbox.get, entry.id)
        result = (found or entry).answer()
    if result.status == contract.FAILED:
        await asyncio.to_thread(outbox.told, entry.id)
    return result


async def _deliver_in_background(entry: outbox.Entry) -> None:
    try:
        await connections.run(_sending_place(entry), sending.deliver, entry)
    except Exception:
        logger.exception("Email %s could not be sent in the background", entry.id)


async def _first_outcome(entry: outbox.Entry, wait: bool) -> SendResult:
    """What became of the message that a send key was first used for."""
    while wait and entry.status == contract.SENDING:
        await asyncio.sleep(_SAME_KEY_POLL_SECONDS)
        entry = await asyncio.to_thread(outbox.get, entry.id) or entry
    return entry.answer()


async def save_draft(caller: Caller, message: OutgoingMessage, account_id: Optional[str] = None) -> SavedDraft:
    """Store a message in the account's Drafts folder. With ``draft_uid`` it
    replaces that draft."""
    _require(caller, contract.DRAFT)
    mailbox = await asyncio.to_thread(_find_mailbox, caller, account_id)
    return await connections.run(_place(mailbox), sending.save_draft, mailbox, message)


def list_outbox(caller: Caller) -> list[OutboxItem]:
    """Messages that wait for their time or need the user's attention."""
    _require(caller, contract.READ)
    return outbox.listing(caller.user, contract.WAITING_STATES)


def list_held(caller: Caller) -> list[OutboxItem]:
    """Messages from agents and scheduled tasks that wait for approval."""
    _require(caller, contract.READ)
    return outbox.listing(caller.user, (contract.HELD,), newest_first=True)


def cancel_message(caller: Caller, message_id: str) -> bool:
    """Remove a message that is not being sent. False when there is none."""
    _require(caller, contract.SEND)
    return _withdraw(caller, message_id, (contract.PENDING, contract.FAILED, contract.UNKNOWN))


def discard_held(caller: Caller, message_id: str) -> bool:
    _require(caller, contract.DRAFT)
    return _withdraw(caller, message_id, (contract.HELD,))


def _withdraw(caller: Caller, message_id: str, states: Sequence[str]) -> bool:
    entry = outbox.withdraw(caller.user, message_id, states)
    if entry is not None:
        sending.remove_compose_uploads(entry.message.attachments)
    return entry is not None


def approve(caller: Caller, message_id: str) -> bool:
    """Let a message that waits for approval go out. Only a person in the app, or someone
    with a shell on the machine, has the permission for this."""
    _require(caller, contract.APPROVE)
    return outbox.release(caller.user, message_id, (contract.HELD,))


def send_again(caller: Caller, message_id: str) -> bool:
    """Queue a message that failed, or whose delivery is not known. A person
    has to decide that, because it may arrive twice."""
    _require(caller, contract.SEND)
    if caller.kind in (CallerKind.AGENT, CallerKind.TASK, CallerKind.SERVICE):
        raise mail_error(ErrorCode.NOT_ALLOWED, "Only a person can send a message again", contract.SEND)
    return outbox.release(caller.user, message_id, (contract.FAILED, contract.UNKNOWN))


def deliver_due() -> DeliveryRun:
    """Send every user's messages whose time has come. For the scheduler and
    the command line, which act for the messages' owners. Several may run at
    the same time, in one process or in many: each message is sent by one.

    Blocks. Mailboxes are served side by side, so that one that does not
    answer holds up only its own mail."""
    unknown = outbox.mark_interrupted()
    sent, failed = [], []

    def work(place: connections.Mailbox, entries: Sequence[outbox.Entry]) -> None:
        for entry in entries:
            try:
                with connections.background_place(place):
                    if entry.status == contract.SENT:
                        sending.file_again(entry)
                        continue
                    result = sending.deliver(entry)
            except Exception as exc:
                logger.exception("Email %s could not be handled", entry.id)
                failed.append((entry.id, str(exc)))
                continue
            if result is None:
                continue
            if result.status == contract.SENT:
                sent.append(entry.id)
            elif result.status == contract.UNKNOWN:
                unknown.append(entry.id)
            else:
                failed.append((entry.id, result.error))

    by_place: dict[connections.Mailbox, list[outbox.Entry]] = {}
    for entry in outbox.due() + outbox.unfiled():
        by_place.setdefault(_sending_place(entry), []).append(entry)
    (first, *others) = by_place.items() or [(None, ())]
    threads = [threading.Thread(target=work, args=job, daemon=True, name="email-delivery") for job in others]
    for thread in threads:
        thread.start()
    work(*first)
    for thread in threads:
        thread.join()
    return DeliveryRun(tuple(sent), tuple(failed), tuple(unknown))

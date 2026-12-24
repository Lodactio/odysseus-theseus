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
import functools
import inspect
import logging
import threading
from contextlib import contextmanager
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence

from src.email_limits import agent_imap_timeout_seconds
from src.execution.caller import Caller, CallerKind
from src.execution.errors import ErrorCode, ExecutionError
from src.mail import contract
from src.mail.contract import (
    Account, Folder, ListRequest, Message, MessageList, RenameReceipt, SearchRequest, UnreadSummary, mail_error,
)
from src.mail.server import accounts, connections, folders, google, index, lists, recent, user_data

logger = logging.getLogger(__name__)

CONNECTIONS_PER_ACCOUNT_RANGE = connections.PER_ACCOUNT_RANGE
LIST_CACHE_SECONDS_RANGE = recent.SECONDS_RANGE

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
    return accounts.list_accounts(caller.user)


def check_account(caller: Caller, account_id: str) -> None:
    """Raise ``account_not_found`` unless the caller may use this account.
    Whether somebody else has it is not revealed."""
    _require(caller, contract.READ)
    if account_id:
        accounts.check_access(caller.user, account_id)


def sender_address(caller: Caller, account_id: Optional[str] = None) -> str:
    """The address the caller's account sends from, or "" when it has none."""
    _require(caller, contract.READ)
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
    _require(caller, contract.READ)

    def work():
        with _session(account_id, caller.user) as session:
            return folders.list_all(session)

    return await run_for_mailbox(caller, account_id, work)


async def find_folder(caller: Caller, role: str, account_id: Optional[str] = None) -> str:
    """The name of the account's ``trash``, ``archive``, ``junk``, ``sent`` or
    ``drafts`` folder. Raises ``folder_missing`` when it has none."""
    _require(caller, contract.READ)

    def work():
        with _session(account_id, caller.user) as session:
            return folders.match(folders.listing(session), "", role)

    found = await run_for_mailbox(caller, account_id, work)
    if not found:
        raise mail_error(ErrorCode.INVALID_REQUEST, f"This account has no {role} folder", contract.FOLDER_MISSING)
    return found


def _session(account_id: Optional[str], owner: str):
    return lists.Mailbox.find(owner, account_id).session()


# ── Lists and search ──
#
# ``freshness`` is one of three in the contract: ASK_PROVIDER for an answer
# that somebody will rely on, RECENT_IS_FINE for a page that has to appear at
# once, SAVED_ONLY for what can be had without the mail server.
#
# When the mail server cannot be asked, the answer is what is saved here, with
# ``problems`` saying why and how old it is. A failure is only raised when
# nothing is saved.


def _find_mailbox(caller: Caller, account_id: Optional[str]) -> lists.Mailbox:
    # The agent's own time limit is an older setting that still counts.
    timeout = agent_imap_timeout_seconds() if caller.kind is CallerKind.AGENT else None
    return lists.Mailbox.find(caller.user, account_id, timeout)


async def list_messages(caller: Caller, request: ListRequest, account_id: Optional[str] = None,
                        freshness: str = contract.ASK_PROVIDER) -> MessageList:
    """A page of a folder, the newest first."""
    _require(caller, contract.READ)
    mailbox = await asyncio.to_thread(_find_mailbox, caller, account_id)
    if freshness == contract.SAVED_ONLY:
        return await asyncio.to_thread(lists.saved, mailbox.box, request)
    if freshness == contract.RECENT_IS_FINE:
        answer = await asyncio.to_thread(lists.at_once, mailbox.box, request)
        if answer is not None:
            if answer.refreshing:
                _renew(mailbox, request)
            return answer
    return await connections.run(_place(mailbox), lists.ask, mailbox, request)


def _place(mailbox: lists.Mailbox) -> connections.Mailbox:
    return _place_of(mailbox.owner, mailbox.box.account_id)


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
    if freshness == contract.SAVED_ONLY:
        return await asyncio.to_thread(lists.search_saved, mailbox.box, request)
    return await connections.run(_place(mailbox), lists.search, mailbox, request)


async def list_every_account(caller: Caller, request: ListRequest) -> MessageList:
    """:func:`list_messages` for all of the caller's accounts together. An
    account that fails is in ``problems`` and does not hold up the others."""
    return await _every_account(caller, request.limit, lambda account_id: list_messages(caller, request, account_id))


async def search_every_account(caller: Caller, request: SearchRequest) -> MessageList:
    return await _every_account(caller, None, lambda account_id: search_messages(caller, request, account_id))


async def _every_account(caller: Caller, limit: Optional[int], ask: Callable) -> MessageList:
    _require(caller, contract.READ)
    rows = [row for row in await asyncio.to_thread(accounts.enabled_rows) if accounts.visible_to(row, caller.user)]
    answers = await asyncio.gather(*(ask(row["id"]) for row in rows), return_exceptions=True)
    messages, problems, good = [], [], []
    for row, answer in zip(rows, answers):
        if isinstance(answer, MessageList):
            good.append(answer)
            messages += answer.messages
            problems += answer.problems
        elif isinstance(answer, Exception):
            error = answer if isinstance(answer, ExecutionError) else mail_error(ErrorCode.UNAVAILABLE, str(answer))
            problems.append(contract.AccountProblem(
                row["id"], row.get("name") or row.get("imap_user") or "", error.code.value, error.message))
        else:
            raise answer  # cancelled
    messages.sort(key=lambda message: message.date_epoch, reverse=True)
    return MessageList(
        tuple(messages[:limit]), sum(answer.total for answer in good),
        source=(contract.FROM_SAVED if good and all(answer.source == contract.FROM_SAVED for answer in good)
                else contract.FROM_PROVIDER),
        updated_at=min((answer.updated_at for answer in good if answer.updated_at), default=""),
        provider_found_nothing=bool(good) and all(answer.provider_found_nothing for answer in good),
        problems=tuple(problems))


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
    return index.unread(index.box_for(caller.user, account_id), folder)


def is_answered(caller: Caller, *, message_id: str = "", folder: str = "INBOX", uid: str = "") -> bool:
    """Whether a saved row in any of the caller's accounts says that the
    message was answered."""
    _require(caller, contract.READ)
    rows = [row for row in accounts.enabled_rows() if accounts.visible_to(row, caller.user)]
    boxes = [index.box_for_row(row) for row in rows] or [index.box_for(caller.user, None)]
    return index.answered(boxes, message_id, folder, uid)


# ── Work that has not moved here yet ──
#
# Mail routes, background jobs and agent tools still open connections
# themselves, through the short functions in routes/email/email_helpers.py and
# mcp_servers/email_server.py. Those call the functions below. Each later step
# of the mail interface moves some of that work into the server, and the last
# one deletes this section.


def _mailbox(owner: str, account_id: Optional[str], rows: Optional[Callable] = None) -> connections.Mailbox:
    """Which mailbox a request is about, so that one named by id, one named
    by its address and the default share their places when they are the same.
    ``rows`` is the caller's own list of accounts, with names as selectors."""
    try:
        visible = rows() if rows else [r for r in accounts.enabled_rows() if accounts.visible_to(r, owner)]
        if account_id and not rows:
            row = next((r for r in visible if r["id"] == account_id), None)
        else:
            row = accounts.choose(visible, account_id)
    except Exception:
        row = None  # The work itself reports what is wrong.
    return _place_of(owner, row["id"] if row else None)


def _place_of(owner: str, account_id: Optional[str]) -> connections.Mailbox:
    return ("account", account_id) if account_id else ("user", str(owner or "").strip().lower())


async def run_for_mailbox(caller: Caller, account_id: Optional[str], work: Callable, /, *args,
                          _rows: Optional[Callable] = None, **kwargs):
    """Run blocking mail work on a mail thread, once its mailbox has a free
    place. The wait is on the event loop and holds no thread."""
    mailbox = await asyncio.to_thread(_mailbox, caller.user, account_id, _rows)
    return await connections.run(mailbox, work, *args, **kwargs)


async def run_for_every_mailbox(caller: Caller, work: Callable, /, *args, **kwargs):
    """Like :func:`run_for_mailbox`, for work on several of the caller's
    mailboxes. It takes each one's place in turn (:func:`one_of_many`)."""
    return await connections.run(connections.every_mailbox(caller.user), work, *args, **kwargs)


@contextmanager
def one_of_many(owner: str, account_id: Optional[str], rows: Optional[Callable] = None):
    """Wrap the part of :func:`run_for_every_mailbox` work that uses one
    mailbox. Does nothing in any other work."""
    with connections.one_of_many(lambda: _mailbox(owner, account_id, rows)):
        yield


@contextmanager
def background_place(owner: str, account_id: Optional[str]):
    """One of a mailbox's places, for a thread of the caller's own."""
    with connections.background_place(_mailbox(owner, account_id)):
        yield


def _body_account(arguments: Mapping) -> Optional[str]:
    """The account a request names, in its own parameter or in its body."""
    if "account_id" in arguments:
        return arguments["account_id"]
    body = arguments.get("data")
    return body.get("account_id") if isinstance(body, Mapping) else None


def on_mail_thread(handler):
    """Turn a blocking route handler into an async one that runs on a mail
    thread for the account it names. FastAPI sees the same parameters."""
    signature = inspect.signature(handler)

    @functools.wraps(handler)
    async def run(*args, **kwargs):
        arguments = signature.bind_partial(*args, **kwargs).arguments
        account_id = _body_account(arguments)
        owner = arguments.get("owner")
        return await run_for_mailbox(
            contract.app_caller(owner if isinstance(owner, str) else ""),
            account_id if isinstance(account_id, str) else None, handler, *args, **kwargs)

    return run


# Changes and opened messages are not made here yet. Whoever makes one says so
# with these, so that saved rows and recent lists never show the time before.


def _changed_box(owner: str, account_id: Optional[str]) -> Optional[index.Box]:
    try:
        return index.box_for(owner, account_id)
    except ExecutionError as exc:
        # The mail server has made the change, so this must not look like a
        # failure. The next list corrects the rows.
        logger.warning("Saved mail rows were not updated after a change: %s", exc)
        return None


def _saved_folder(name: Optional[str]) -> str:
    """INBOX is the one name that IMAP compares without regard to case."""
    name = str(name or "INBOX")
    return "INBOX" if name.upper() == "INBOX" else name


def note_flag(owner: str, account_id: Optional[str], folder: str, uids: Iterable, flag: str, add: bool) -> None:
    box, folder = _changed_box(owner, account_id), _saved_folder(folder)
    with recent.changing(box and box.account, folder):
        if box:
            index.set_flag(box, folder, uids, flag, add)


def note_removed(owner: str, account_id: Optional[str], folder: str, uids: Iterable) -> None:
    """These messages were deleted, or moved out of ``folder``."""
    box, folder = _changed_box(owner, account_id), _saved_folder(folder)
    with recent.changing(box and box.account, folder):
        if box:
            index.remove(box, folder, uids)


def note_saved_copy(owner: str, account_id: Optional[str], folder: str, uid: Optional[str], raw: bytes) -> None:
    """A message was just saved to ``folder`` (#86). A folder that was never
    listed is left alone, or it would seem to hold only this message."""
    box = _changed_box(owner, account_id)
    with recent.changing(box and box.account):
        if box and uid and index.uids(box, folder):
            index.save(box, [lists.from_header(box, folder, str(uid), raw, "\\Seen", len(raw))])


def forget_lists(account_id: Optional[str] = None, folder: Optional[str] = None) -> None:
    """End the recent lists of an account and folder, or of all."""
    with recent.changing(account_id or None, folder):
        pass


def note_attachments(owner: str, account_id: Optional[str], folder: str, uid: str, names: Sequence[str]) -> None:
    box = _changed_box(owner, account_id)
    if box:
        index.save_attachment_names(box, folder, uid, names)


def check_numbering(owner: str, account_id: Optional[str], folder: str, selected: dict) -> bool:
    """Whether the UIDs of a folder that was just selected mean other
    messages than before. What the server kept by UID is then gone."""
    box = _changed_box(owner, account_id)
    return bool(box) and lists.check_numbering(box, folder, selected)


def on_renumbered(hook: Callable[[str, str], None]) -> None:
    """Have ``hook(account_id, folder)`` called when that happens."""
    lists.RENUMBERED_HOOK[0] = hook


def saved_under(owner: str, account_id: Optional[str]) -> tuple[str, str]:
    """The owner and account that saved mail is kept under, for the caches of
    opened messages, which share the server's database."""
    return tuple(index.box_for(owner, account_id))


def list_now(caller: Caller, request: ListRequest, account_id: Optional[str] = None) -> MessageList:
    """:func:`list_messages` for work that already holds its mailbox's place."""
    _require(caller, contract.READ)
    return lists.ask(_find_mailbox(caller, account_id), request)


prepare_saved_mail = index.prepare
account_rows = accounts.enabled_rows
account_visible = accounts.visible_to
choose_account = accounts.choose
account_config = accounts.config_for
account_row_config = accounts.row_config
legacy_account_config = accounts.legacy_config
send_config = accounts.send_config_for
can_send = accounts.can_send
make_google_state = google.make_state
read_google_state = google.read_state
google_token = google.valid_token
refresh_google_token = google.refresh_token
dial_imap = connections.dial_imap
open_imap = connections.open_imap
as_session = connections.as_session
open_smtp = connections.open_smtp
hang_up = connections.hang_up
lease_session = connections.POOL.lease
drop_sessions = connections.drop
login_error_text = connections.friendly_login_error
configured_folder = folders.configured
folder_role_from_name = folders.role_from_name
folder_listing = folders.listing
match_folder = folders.match
resolve_folder = folders.resolve
ensure_folder = folders.ensure

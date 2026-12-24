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
from contextlib import contextmanager
from typing import Any, Callable, Mapping, Optional

from src.execution.caller import Caller
from src.execution.errors import ErrorCode
from src.mail import contract
from src.mail.contract import Account, Folder, RenameReceipt, mail_error
from src.mail.server import accounts, connections, folders, google, user_data

CONNECTIONS_PER_ACCOUNT_RANGE = connections.PER_ACCOUNT_RANGE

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
    def open_session():
        return connections.as_session(connections.open_imap(accounts.config_for(owner, account_id)))

    return connections.POOL.lease(account_id, owner, open_session)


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
    return ("account", row["id"]) if row else ("user", str(owner or "").strip().lower())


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

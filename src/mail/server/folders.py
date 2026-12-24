"""Which of an account's folders is its Trash, Archive, Sent, Junk or Drafts.

Providers name these differently. The user can name the Trash and Archive
folders in settings (``trash_folder``, ``archive_folder``) or in the
environment. Otherwise the server's own marks (RFC 6154) decide, then the
usual names.
"""
from __future__ import annotations

import imaplib
import os
import re
from typing import Optional

from src.email_folder_names import FOLDER_ROLE_CANDIDATES, FOLDER_ROLE_FLAGS
from src.email_imap import IMAPClientError, ImapSession
from src.execution.errors import ErrorCode
from src.mail.contract import Folder, mail_error

# Role -> (setting, environment variable, name when neither is set)
_CONFIGURED = {
    "trash": ("trash_folder", "TRASH_FOLDER", "Trash"),
    "archive": ("archive_folder", "ARCHIVE_FOLDER", "Archive"),
}
_DEFAULT_NAMES = {"junk": "Junk", "sent": "Sent", "drafts": "Drafts"}

_NAMES = {
    "trash": {"trash", "bin", "deleted", "deleted items", "deleted messages"},
    "junk": {"junk", "junk email", "junk e-mail", "junk mail", "spam", "bulk mail"},
    "archive": {"archive", "archives", "all mail", "archive / all mail"},
    "sent": {"sent", "sent mail", "sent items", "sent messages", "outbox"},
    "drafts": {"draft", "drafts"},
    "starred": {"starred", "favorites", "flagged"},
}
_PROVIDER_PREFIX = re.compile(r"^(\[(gmail|google mail)\]/|inbox[./])")

_LIST_NAME = re.compile(r'"([^"]*)"\s*$|(\S+)\s*$')
_LIST_FLAGS = re.compile(r"^\s*\(([^)]*)\)")


def configured(role: str) -> str:
    """The folder name to use for a role: the setting, the environment, or
    the usual name."""
    if role not in _CONFIGURED:
        return _DEFAULT_NAMES.get(role, "")
    setting, variable, usual = _CONFIGURED[role]
    from src.settings import get_setting

    return str(get_setting(setting, "") or "").strip() or os.environ.get(variable, "").strip() or usual


def saved_name(name: Optional[str]) -> str:
    """The name a folder's rows are saved under. INBOX is the one name that
    IMAP compares without regard to case."""
    name = str(name or "INBOX")
    return "INBOX" if name.upper() == "INBOX" else name


def role_from_name(name: str) -> str:
    """The role a conventional folder name stands for, or "".

    Only a whole name counts, optionally under a provider prefix
    (``[Gmail]/Bin``, ``INBOX.Trash``). Matching part of a name sent mail for
    a missing "Cabinet" or "Robin" to Trash (#80)."""
    leaf = _PROVIDER_PREFIX.sub("", (name or "").strip().lower())
    return next((role for role, names in _NAMES.items() if leaf in names), "")


def listing(connection) -> list[tuple[tuple[str, ...], str]]:
    """``[(flags, name)]`` of the account's folders; empty when the server
    does not answer the question. ``connection`` is an ``ImapSession`` or,
    for code that still has one, a plain ``imaplib`` connection."""
    try:
        if isinstance(connection, ImapSession) or hasattr(connection, "folders"):
            return connection.folders() or []
        status, lines = connection.list()
    except Exception:
        return []
    found = []
    for line in (lines or []) if status == "OK" else []:
        text = line.decode() if isinstance(line, bytes) else str(line)
        name, flags = _LIST_NAME.search(text), _LIST_FLAGS.search(text)
        if name:
            found.append((tuple(flags.group(1).split()) if flags else (), name.group(1) or name.group(2)))
    return found


def match(folders: list, preferred: str, role: str) -> Optional[str]:
    """The folder in ``folders`` that ``preferred`` or else ``role`` means."""
    names = [name for _flags, name in folders if name]
    if preferred and preferred in names:
        return preferred
    if role in _CONFIGURED and configured(role) in names:
        return configured(role)
    wanted = {flag.lower() for flag in FOLDER_ROLE_FLAGS.get(role, ())}
    for flags, name in folders:
        if name and wanted & {str(flag).lower() for flag in flags}:
            return name
    by_lower = {name.lower(): name for name in names}
    for candidate in FOLDER_ROLE_CANDIDATES.get(role, ()):
        if candidate.lower() in by_lower:
            return by_lower[candidate.lower()]
    return next((name for name in names if role and role_from_name(name) == role
                 or role == "junk" and name.lower().endswith(("/junk", "/spam"))), None)


def resolve(connection, preferred: str, role: str = "") -> str:
    """The name on this server of the folder ``preferred`` asks for.
    ``preferred`` itself when there is none, so that opening it fails with
    the name that was asked for."""
    return match(listing(connection), preferred, role) or preferred


def ensure(connection, role: str) -> str:
    """The role's folder, created under its configured name when the account
    has none and the provider allows it."""
    found = match(listing(connection), "", role)
    if found:
        return found
    name = configured(role)
    try:
        connection.create_folder(name)
    except (imaplib.IMAP4.abort, OSError):
        raise
    except Exception:
        pass  # Moving a message there reports the failure.
    return name


def list_all(session: ImapSession) -> list[Folder]:
    """Every folder the server lists, for a user to pick from."""
    try:
        found = session.list_folders()
    except IMAPClientError as exc:
        if isinstance(exc, imaplib.IMAP4.abort):
            raise
        raise mail_error(ErrorCode.REFUSED_BY_PROVIDER, "The mail server did not list its folders") from exc

    def text(value) -> str:
        return value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)

    return [Folder(text(name), tuple(text(flag) for flag in flags)) for flags, _separator, name in found if name]

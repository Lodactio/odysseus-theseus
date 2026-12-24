"""Who may ask the mail interface for what, and the shape of its answers.

Everything here is plain data, so it means the same if the mail server later
runs in a process of its own: no connections, open files, database rows or
passwords.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Iterable, Optional

from src.constants import DEFAULT_SMTP_PORT
from src.execution.caller import Caller, CallerKind
from src.execution.errors import ErrorCode, ExecutionError

AREA = "mail"

# ── Permissions ──

READ = "mail.read"
DRAFT = "mail.draft"
SEND = "mail.send"
CHANGE = "mail.change"
APPROVE = "mail.approve"  # release a message that waits for a person
MANAGE_ACCOUNTS = "mail.manage_accounts"
ALL_PERMISSIONS = frozenset({READ, DRAFT, SEND, CHANGE, APPROVE, MANAGE_ACCOUNTS})

_TOKEN_SCOPES = {"email:read": READ, "email:draft": DRAFT, "email:send": SEND}

# What each agent tool needs. A tool that is not listed gets nothing. No tool
# is given APPROVE: an agent cannot approve its own message.
AGENT_TOOL_PERMISSIONS = {
    **dict.fromkeys(("list_email_accounts", "list_emails", "search_emails", "read_email", "download_attachment",
                     "scan_email_unsubscribes", "scan_spam"), frozenset({READ})),
    **dict.fromkeys(("draft_email", "draft_email_reply", "ai_draft_email_reply"), frozenset({READ, DRAFT})),
    "send_email": frozenset({READ, SEND}),
    # These may also file the message away or mark it answered.
    **dict.fromkeys(("reply_to_email", "unsubscribe_email"), frozenset({READ, SEND, CHANGE})),
    **dict.fromkeys(("archive_email", "delete_email", "mark_email_read", "manage_email_state", "bulk_email",
                     "block_sender"), frozenset({READ, CHANGE})),
}


def app_caller(user: str) -> Caller:
    """A signed-in person, who may do everything with their own mail."""
    return Caller(user or "", CallerKind.APP, ALL_PERMISSIONS)


def token_caller(user: str, scopes: Iterable[str]) -> Caller:
    """An API token, limited to its email scopes."""
    return Caller(user or "", CallerKind.TOKEN, frozenset(_TOKEN_SCOPES[s] for s in scopes if s in _TOKEN_SCOPES))


def agent_caller(user: str, tool: str, chat_id: Optional[str] = None) -> Caller:
    """An agent making one tool call that Theseus has already allowed (see
    ``RequestAuthority``). It gets what that tool needs and nothing more."""
    return Caller(user or "", CallerKind.AGENT, AGENT_TOOL_PERMISSIONS.get(tool, frozenset()), chat_id or None)


def agent_may_run(caller: Caller, tool: str) -> bool:
    """Whether ``caller`` has everything ``tool`` needs. True for a tool that
    does not exist, which the mail tools themselves refuse by name."""
    return AGENT_TOOL_PERMISSIONS.get(tool, frozenset()) <= caller.permissions


def task_caller(user: str) -> Caller:
    """A scheduled task: it reads, files, drafts and sends its owner's mail."""
    return Caller(user or "", CallerKind.TASK, frozenset({READ, DRAFT, SEND, CHANGE}))


def command_line_caller(user: str) -> Caller:
    """Someone with a shell on the machine."""
    return Caller(user or "", CallerKind.COMMAND_LINE, ALL_PERMISSIONS)


# ── Errors that only mail has, carried in ``ExecutionError.detail`` ──

ACCOUNT_NOT_FOUND = "account_not_found"
FOLDER_MISSING = "folder_missing"
MESSAGE_NOT_FOUND = "message_not_found"
BAD_RECIPIENT = "bad_recipient"


def mail_error(code: ErrorCode, message: str, detail: Optional[str] = None) -> ExecutionError:
    return ExecutionError(code, message, area=AREA, detail=detail)


def account_not_found(message: str = "Email account not found") -> ExecutionError:
    return mail_error(ErrorCode.INVALID_REQUEST, message, ACCOUNT_NOT_FOUND)


# ── Answers ──


@dataclass(frozen=True)
class Account:
    """One mail account, without its passwords or tokens."""

    id: str
    name: str
    is_default: bool
    enabled: bool
    imap_host: str
    imap_port: int
    imap_user: str
    imap_starttls: bool
    smtp_host: str
    smtp_port: int
    smtp_security: str
    smtp_user: str
    from_address: str
    has_imap_password: bool
    has_smtp_password: bool
    oauth_provider: str
    display_name: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Folder:
    name: str
    flags: tuple[str, ...] = ()


@dataclass(frozen=True)
class RenameReceipt:
    """What renaming a user changed, so that it can be taken back exactly."""

    old: str
    new: str
    # (account id, owner before, whether it was the default before)
    accounts: tuple[tuple[str, str, bool], ...] = ()


# ── Reading a request ──


def coerce_port(value: Any, default: Optional[int]) -> tuple[Optional[int], Optional[str]]:
    """``(port, error)`` for a port from a request. A blank one is ``default``."""
    if value in (None, ""):
        return default, None
    try:
        return int(value), None
    except (TypeError, ValueError):
        return None, f"Invalid port {value!r}; must be a whole number"


def smtp_security_mode(fields: dict) -> str:
    """``ssl``, ``starttls`` or ``none``, from the setting or else the port."""
    raw = str(fields.get("smtp_security") or "").strip().lower()
    if raw in {"ssl", "starttls", "none"}:
        return raw
    return "starttls" if int(fields.get("smtp_port") or DEFAULT_SMTP_PORT) == 587 else "ssl"

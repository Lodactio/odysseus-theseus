"""Who may ask the mail interface for what, and the shape of its answers.

Everything here is plain data, so it means the same if the mail server later
runs in a process of its own: no connections, open files, database rows or
passwords.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from typing import Any, Iterable, Mapping, Optional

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
    "resolve_contact": frozenset({READ}),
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


def agent_app_caller(user: str) -> Caller:
    """An agent that uses the app's own web addresses instead of a mail tool.
    It approves nothing, and what it sends waits for approval like the rest."""
    return Caller(user or "", CallerKind.AGENT, ALL_PERMISSIONS - {APPROVE, MANAGE_ACCOUNTS})


def agent_may_run(caller: Caller, tool: str) -> bool:
    """Whether ``caller`` has everything ``tool`` needs. True for a tool that
    does not exist, which the mail tools themselves refuse by name."""
    return AGENT_TOOL_PERMISSIONS.get(tool, frozenset()) <= caller.permissions


def task_caller(user: str) -> Caller:
    """A scheduled task: it reads, files, drafts and sends its owner's mail.
    An agent may have written the task or its result, so what it sends waits
    for approval like an agent's mail."""
    return Caller(user or "", CallerKind.TASK, frozenset({READ, DRAFT, SEND, CHANGE}))


def service_caller(user: str) -> Caller:
    """Theseus carrying out what the user has set up: reminders, urgency
    alerts, away replies and the spam filter. Its mail does not wait for
    approval, so never use it where an agent or a task chooses the recipient."""
    return Caller(user or "", CallerKind.SERVICE, frozenset({READ, SEND, CHANGE}))


def command_line_caller(user: str) -> Caller:
    """Someone with a shell on the machine."""
    return Caller(user or "", CallerKind.COMMAND_LINE, ALL_PERMISSIONS)


# ── Errors that only mail has, carried in ``ExecutionError.detail`` ──

ACCOUNT_NOT_FOUND = "account_not_found"
FOLDER_MISSING = "folder_missing"
MESSAGE_NOT_FOUND = "message_not_found"
BAD_RECIPIENT = "bad_recipient"
SEND_ONLY = "send_only"  # the account has no incoming mail server
ATTACHMENT_NOT_FOUND = "attachment_not_found"
NOT_AN_IMAGE = "not_an_image"
TOO_LARGE = "too_large"
SIZE_UNKNOWN = "size_unknown"  # the provider did not say how large a message is
ALREADY_THERE = "already_there"  # a message is to be moved to the folder it is in
NOT_SUPPORTED = "not_supported"  # this mail server or folder does not allow it


def mail_error(code: ErrorCode, message: str, detail: Optional[str] = None) -> ExecutionError:
    return ExecutionError(code, message, area=AREA, detail=detail)


def account_not_found(message: str = "Email account not found") -> ExecutionError:
    return mail_error(ErrorCode.INVALID_REQUEST, message, ACCOUNT_NOT_FOUND)


# ── Answers ──


def age_seconds(updated_at: str, now: Optional[datetime] = None) -> Optional[float]:
    """How long ago an ISO time was; None when it cannot be read."""
    try:
        then = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    return max(0.0, ((now or datetime.now(timezone.utc)) - then).total_seconds())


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
class OwnedAccount:
    """An account and whose it is, for work that covers every user."""

    owner: str
    account: Account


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


# ── Lists and search ──

# How new an answer has to be.
ASK_PROVIDER = "provider"  # ask the mail server now; saved rows only if it fails
PROVIDER_ONLY = "provider only"  # the same, but a failure is an error and nothing saved stands in
RECENT_IS_FINE = "recent"  # a recent or saved answer at once, renewed in the background
SAVED_ONLY = "saved"       # what is saved here; the mail server is not asked

# Where an answer came from.
FROM_PROVIDER = "provider"
FROM_RECENT = "recent"  # the mail server's last answer
FROM_SAVED = "saved"    # rows kept from earlier lists and searches

FILTERS = frozenset({
    "all", "unread", "favorites", "unanswered", "undone", "reminders", "pending_30d", "stale_30d",
})


@dataclass(frozen=True)
class MessageRef:
    """A message named by its UID in the folder, its Message-ID, or both."""

    uid: str = ""
    message_id: str = ""


NO_SUBJECT = "(no subject)"  # shown for a message without one


@dataclass(frozen=True)
class ListRequest:
    folder: str = "INBOX"
    # ``unanswered`` is unread and not replied to, ``undone`` is not replied to.
    filter: str = "all"
    limit: int = 50
    offset: int = 0
    sender: str = ""
    with_attachments: bool = False
    # Whole days, both included, by when the message arrived at the provider.
    received_from: Optional[date] = None
    received_to: Optional[date] = None
    # Exact times by the message's own Date header, the end not included.
    sent_from: Optional[datetime] = None
    sent_before: Optional[datetime] = None
    # Only these messages. The mail server does not know the AI's tags, so a
    # caller that filters by tag says which messages have it.
    only: Optional[tuple[MessageRef, ...]] = None


@dataclass(frozen=True)
class SearchRequest:
    """Every word or "quoted phrase" of ``query`` must match."""

    query: str
    # Empty for the inbox, sent and archived mail.
    folders: tuple[str, ...] = ()
    # Search the provider's All Mail instead of the inbox where there is one.
    widen_inbox: bool = False
    limit: int = 50  # per folder
    sent_from: Optional[datetime] = None
    sent_before: Optional[datetime] = None


@dataclass(frozen=True)
class Message:
    """What a list shows of a message."""

    uid: str
    folder: str
    account_id: str = ""  # empty for the one account without a row
    message_id: str = ""
    subject: str = NO_SUBJECT
    from_name: str = ""
    from_address: str = ""
    to: str = ""
    cc: str = ""
    date: str = ""          # ISO, or empty when the header cannot be read
    date_display: str = ""  # the Date header as it was written
    date_epoch: float = 0.0
    size: int = 0
    flags: str = ""
    has_attachments: bool = False
    attachment_names: tuple[str, ...] = ()  # known once the message was opened
    in_reply_to: str = ""
    references: str = ""
    thread_id: Optional[str] = None
    thread_size: int = 1

    @property
    def ref(self) -> MessageRef:
        return MessageRef(self.uid, self.message_id)

    @property
    def is_read(self) -> bool:
        return "\\Seen" in self.flags

    @property
    def is_answered(self) -> bool:
        return "\\Answered" in self.flags

    @property
    def is_flagged(self) -> bool:
        return "\\Flagged" in self.flags

    @property
    def sender(self) -> str:
        named = self.from_name and self.from_name != self.from_address
        return f"{self.from_name} <{self.from_address}>" if named else self.from_address

    @property
    def reply_subject(self) -> str:
        subject = "" if self.subject == NO_SUBJECT else self.subject
        return subject if subject.lower().startswith("re:") else f"Re: {subject}"

    @property
    def reply_references(self) -> str:
        """The References header of a reply, with this message as the last."""
        return f"{self.references.strip()} {self.message_id}".strip()


@dataclass(frozen=True)
class AccountProblem:
    """An account the mail server could not be asked about, and why."""

    account_id: str
    account_name: str
    code: str  # an ErrorCode value
    message: str
    # When the mail server last confirmed the saved rows that stand in for its
    # answer; empty when there are none.
    saved_at: str = ""


@dataclass(frozen=True)
class MessageList:
    messages: tuple[Message, ...] = ()
    total: int = 0
    folder: str = ""
    source: str = FROM_PROVIDER
    updated_at: str = ""      # when the mail server last confirmed this
    refreshing: bool = False  # it may be out of date, and a newer one is being fetched
    saved_rows: int = 0       # how many saved rows the answer was built from
    sync_mode: str = ""       # see src/email_folder_sync.py
    # Set when the mail server answered but found nothing, and these are the
    # saved rows that match.
    provider_found_nothing: bool = False
    problems: tuple[AccountProblem, ...] = ()

    def age_seconds(self, now: Optional[datetime] = None) -> Optional[float]:
        """How old the answer is; None when that is not known."""
        return age_seconds(self.updated_at, now)


# ── Opened messages and attachments ──


@dataclass(frozen=True)
class Attachment:
    """``index`` names it in the message (``src.email_mime.attachment_parts``)."""

    index: int
    filename: str
    content_type: str = "application/octet-stream"
    size: int = 0
    is_inline: bool = False
    content_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RelatedAttachment:
    """An attachment of an earlier message in the conversation."""

    attachment: Attachment
    message: Message


@dataclass(frozen=True)
class OpenedMessage:
    message: Message
    body: str = ""
    body_html: Optional[str] = None
    body_truncated: bool = False  # cut at the reader's size guard
    # None until the whole message was fetched, or its attachments were asked
    # for. An empty tuple means that it has none.
    attachments: Optional[tuple[Attachment, ...]] = None
    # None when nobody looked for them.
    related: Optional[tuple[RelatedAttachment, ...]] = None
    # It was to be marked as read, and the provider did not do it.
    mark_failed: bool = False
    source: str = FROM_PROVIDER
    updated_at: str = ""  # when it was fetched from the provider
    # Why this is the saved copy, when the provider was asked first.
    problem: Optional[AccountProblem] = None

    def age_seconds(self, now: Optional[datetime] = None) -> Optional[float]:
        return age_seconds(self.updated_at, now)


@dataclass(frozen=True)
class AttachmentList:
    attachments: tuple[Attachment, ...]
    source: str = FROM_PROVIDER


@dataclass(frozen=True)
class AttachmentFile:
    """An attachment that was saved in the owner's own folder. It stays there,
    and saving it again gives the same path."""

    path: str
    filename: str
    size: int
    uid: str
    attachment: Attachment
    message_id: str = ""  # of the message it came with


@dataclass(frozen=True)
class OriginalFile:
    """A whole message, byte for byte. Whoever asked for it deletes it."""

    path: str
    uid: str
    size: int


@dataclass(frozen=True)
class Preview:
    """A message as far as its first few hundred bytes of text tell."""

    message: Message
    # The headers that were asked for, under their names in lower case. One
    # that the message does not have is left out.
    headers: Mapping[str, str]
    text: str


# ── Newsletters and unwanted senders ──


@dataclass(frozen=True)
class UnsubscribeMethod:
    """One way to unsubscribe that a List-Unsubscribe header offers."""

    kind: str  # "mailto" or "url"
    target: str
    subject: str = ""
    body: str = ""

    @property
    def executable(self) -> bool:
        """Whether a message can do it. A web page has to be opened by a
        person: its link may track them."""
        return self.kind == "mailto"

    def to_dict(self) -> dict[str, Any]:
        written = {"subject": self.subject, "body": self.body} if self.executable else {}
        return {"kind": self.kind, "target": self.target, **written, "executable": self.executable}


@dataclass(frozen=True)
class UnsubscribeOffer:
    """A message that can be unsubscribed from."""

    message: Message
    list_id: str
    methods: tuple[UnsubscribeMethod, ...]
    score: int  # how much it looks like a newsletter, up to 100
    reasons: tuple[str, ...]
    # Every scanned message of the sender that has such an offer.
    uids: tuple[str, ...] = ()

    @property
    def recommended(self) -> UnsubscribeMethod:
        return next((method for method in self.methods if method.executable), self.methods[0])

    def to_dict(self) -> dict[str, Any]:
        """The offer as the web app and the agent's tools name its parts."""
        message = self.message
        return {
            "uid": message.uid, "folder": message.folder, "message_id": message.message_id,
            "subject": message.subject, "from_name": message.from_name, "from_address": message.from_address,
            "list_id": self.list_id, "score": self.score, "reasons": list(self.reasons),
            "methods": [method.to_dict() for method in self.methods],
            "can_execute": any(method.executable for method in self.methods),
            "recommended_method": self.recommended.to_dict(),
        }


@dataclass(frozen=True)
class UnsubscribeScan:
    offers: tuple[UnsubscribeOffer, ...] = ()  # one per sender, the best first
    senders: int = 0   # how many there are, also beyond the limit
    messages: int = 0  # how many messages had an offer
    scanned: int = 0
    has_more: bool = False  # older messages were not looked at


@dataclass(frozen=True)
class BlockedSender:
    sender: str
    reason: str = ""
    account: str = ""
    created_at: str = ""


@dataclass(frozen=True)
class BlockResult:
    """What came of blocking senders."""

    blocked: tuple[str, ...]
    already_blocked: tuple[str, ...]
    moved: tuple[str, ...] = ()  # UIDs of messages that are in Junk now
    not_moved: int = 0
    problem: str = ""  # why those were not moved


@dataclass(frozen=True)
class StandInLabels:
    """What the test mailbox says the AI thinks of a message (see
    ``src/mail/server/stand_in.py``)."""

    tags: tuple[str, ...] = ()
    is_spam: bool = False
    spam_score: int = 0
    spam_label: str = ""
    spam_reason: str = ""
    reasons: tuple[str, ...] = ()
    summary: str = ""


# ── Changes ──

SEEN, FLAGGED, ANSWERED = "\\Seen", "\\Flagged", "\\Answered"
SETTABLE_FLAGS = frozenset({SEEN, FLAGGED, ANSWERED})

UNKNOWN_CHANGE = ("The mail server did not confirm the change. It may or may not have been made, so check before "
                  "repeating it.")


def refs(uids: Iterable) -> list[MessageRef]:
    """Messages that are only known by their UIDs."""
    return [MessageRef(str(uid)) for uid in uids]


@dataclass(frozen=True)
class UnchangedMessage:
    """A message that was not changed, or perhaps not, and why."""

    uid: str
    code: str  # an ErrorCode value
    message: str
    detail: Optional[str] = None


@dataclass(frozen=True)
class ClearedReminders:
    """What became of the reminder messages that Theseus had sent."""

    deleted: int
    failed: int
    folders: tuple[str, ...]  # those that were looked through


@dataclass(frozen=True)
class ChangeResult:
    """What became of each message. They are named by the UID that the caller
    gave, or by the Message-ID when there was none."""

    folder: str = ""
    done: tuple[str, ...] = ()
    # Certainly not changed. A message that is not in the folder has the
    # detail MESSAGE_NOT_FOUND.
    failed: tuple[UnchangedMessage, ...] = ()
    # The connection was lost partway. Never repeat these without asking.
    unknown: tuple[UnchangedMessage, ...] = ()
    moved_to: str = ""

    @property
    def missing(self) -> tuple[str, ...]:
        """The messages that are not in the folder (any more)."""
        return tuple(item.uid for item in self.failed if item.detail == MESSAGE_NOT_FOUND)


# ── Sending ──

# What becomes of a message in the outbox. Neither FAILED nor UNKNOWN is ever
# sent again unless a person asks for it.
HELD = "agent_draft"     # written by an agent or a task, waits for a person's approval
PENDING = "pending"      # goes out once its time has come
SENDING = "sending"
SENT = "sent"
FAILED = "failed"        # certainly not delivered
UNKNOWN = "unknown"      # the connection was lost; it may have been delivered
NOT_SENT = "not_sent"    # failed, and whoever sent it was told right away
CANCELLED = "cancelled"

# What the list of scheduled mail shows.
WAITING_STATES = (PENDING, SENDING, FAILED, UNKNOWN)

UNKNOWN_DELIVERY = ("Sending was interrupted, so this message may already have been delivered. "
                    "It will not be sent again automatically.")


@dataclass(frozen=True)
class OutgoingMessage:
    """A message to send. The address fields may name several people, as in a
    header."""

    to: str = ""
    subject: str = ""
    body: str = ""
    # None for a message of plain text only. It is sent as it is, so whoever
    # gives it has made it safe.
    body_html: Optional[str] = None
    cc: str = ""
    bcc: str = ""
    in_reply_to: str = ""
    references: str = ""
    attachments: tuple[str, ...] = ()  # uploads that wait in the compose folder
    # What made the message, for its X-Odysseus headers. ``ref`` is the id of
    # its place in the outbox when it is empty.
    kind: str = ""
    ref: str = ""
    headers: tuple[tuple[str, str], ...] = ()
    # Done once it is sent: mark the message it answers, by its UID, and
    # remove the draft it was written in.
    answers: Optional[MessageRef] = None
    answers_folder: str = "INBOX"
    draft_uid: str = ""
    draft_folder: str = ""
    # Keep a copy in Sent and remember the recipients. Off for mail that
    # Theseus writes by itself.
    save_copy: bool = True


@dataclass(frozen=True)
class SendResult:
    """What became of a message. ``status`` is one of the states above."""

    id: str
    status: str
    error: str = ""
    recipients: tuple[str, ...] = ()
    # Recipients the mail server refused while it accepted the others.
    refused: tuple[str, ...] = ()
    account_id: Optional[str] = None
    account_name: str = ""
    from_address: str = ""
    message_id: str = ""
    sent_folder: Optional[str] = None
    sent_uid: Optional[str] = None
    answered: bool = False  # the message it answers was marked by its UID
    send_at: str = ""

    @property
    def is_sent(self) -> bool:
        return self.status == SENT

    @property
    def may_be_sent(self) -> bool:
        """Whether sending the same again could deliver it twice."""
        return self.status in (PENDING, SENDING, SENT, UNKNOWN)


@dataclass(frozen=True)
class OutboxItem:
    """A message that waits, or that needs a person's attention."""

    id: str
    status: str
    to: str
    cc: str = ""
    bcc: str = ""
    subject: str = ""
    body: str = ""
    body_html: Optional[str] = None  # None for a message of plain text only
    attachments: tuple[str, ...] = ()  # file names
    send_at: str = ""  # UTC, ISO without a time zone
    created_at: str = ""
    account_id: Optional[str] = None
    error: str = ""


@dataclass(frozen=True)
class Sender:
    """The account a message would be sent from."""

    account_id: Optional[str]
    name: str
    address: str


@dataclass(frozen=True)
class CheckedMessage:
    """A message that could be sent like this, and was not."""

    from_address: str
    recipients: tuple[str, ...]
    size: int


@dataclass(frozen=True)
class SavedDraft:
    folder: str
    uid: Optional[str]


@dataclass(frozen=True)
class DeliveryRun:
    """What one pass over the due messages did, by their ids."""

    sent: tuple[str, ...] = ()
    failed: tuple[tuple[str, str], ...] = ()  # (id, why)
    unknown: tuple[str, ...] = ()


@dataclass(frozen=True)
class Contact:
    name: str
    address: str


@dataclass(frozen=True)
class UnreadSummary:
    unread: int
    newest_uid: int  # of the unread messages
    saved_rows: int
    updated_at: str = ""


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

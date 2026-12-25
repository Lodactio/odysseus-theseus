"""A mail server that is a file, for tests and evaluations without a provider.

With ``ODYSSEUS_EMAIL_FIXTURE=1`` and ``fixture_email_messages.json`` in the
data folder, the users that file has messages for get them instead of their
own mail. The rest of the mail server talks to :class:`Session` as it does to
any provider, so what is tried here is the code that real mail goes through.

The file is ``{"messages": [...]}``. A message has the fields of ``_message``
and ``_FLAG_FIELDS``, and may leave out all of them.
"""
from __future__ import annotations

import email
import email.policy
import email.utils
import html
import json
import logging
import os
import re
import threading
import zlib
from datetime import datetime, timezone
from email.message import EmailMessage
from email.parser import BytesHeaderParser
from pathlib import Path
from typing import Callable, Iterable, NamedTuple, Optional

from core.atomic_io import atomic_write_text
from src import constants
from src.email_imap import IMAPClientError, ImapSession
from src.mail.contract import Account, StandInLabels
from src.mail.server import blocked, folders

logger = logging.getLogger(__name__)

_LOCK = threading.RLock()  # Several requests may change the file at once.
_ACCOUNT, _ACCOUNT_NAME = "primary-inbox", "Primary Inbox"
_EVERY_ACCOUNT = "all-test-mail"  # the id of all mail in the file together
_SENDER = "Inbox Sender <updates@primary-inbox.local>"
_FOLDERS = {"INBOX": (), "Archive": ("\\Archive",), "Sent": ("\\Sent",), "Drafts": ("\\Drafts",),
            "Junk": ("\\Junk",), "Trash": ("\\Trash",)}
_ALL_MAIL = "All Mail"  # everything that is not in Trash or Junk
_SUMMARY_MAX_CHARS = 240
_REASONS = re.compile(r"Red flags for training:\s*([^.\n]+)", re.IGNORECASE)

# Flag -> the fields that say so. The first is written.
_FLAG_FIELDS = {
    "\\Seen": ("read",), "\\Answered": ("answered", "done"), "\\Flagged": ("favorite", "flagged", "starred"),
}


def _file() -> Path:
    return Path(constants.DATA_DIR) / "fixture_email_messages.json"


def is_on() -> bool:
    return os.environ.get("ODYSSEUS_EMAIL_FIXTURE") == "1" and _file().exists()


def answers(owner: str) -> bool:
    """Whether this user's mail comes from the file."""
    if not is_on():
        return False
    owner = str(owner or "").strip()
    return not owner or any(str(row.get("owner") or "").strip() == owner for row in _read())


# ── The file ──


class _Stored(NamedTuple):
    uid: int
    row: dict
    folder: str


def _payload():
    try:
        return json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning("The test mailbox could not be read")
        return {"messages": []}


def _rows_of(payload) -> list:
    rows = payload.get("messages") if isinstance(payload, dict) else payload
    return rows if isinstance(rows, list) else []


def _read() -> list[dict]:
    return [row for row in _rows_of(_payload()) if isinstance(row, dict)]


def _uid(row: dict, position: int) -> int:
    """The row's number, or its place among the owner's when it has none."""
    text = str(row.get("uid") or "")
    return int(text) if text.isascii() and text.isdigit() else position


def _owned(rows: Iterable, owner: str) -> list[tuple[int, dict]]:
    """``(UID, row)`` of the rows that ``owner`` may see."""
    mine = [row for row in rows if isinstance(row, dict)
            and (not owner or str(row.get("owner") or "").strip() in ("", owner))]
    return [(_uid(row, position), row) for position, row in enumerate(mine, start=1)]


def _account_of(row: dict) -> str:
    return str(row.get("account_id") or _ACCOUNT)


def _folder_of(row: dict, owner: str) -> str:
    name = str(row.get("folder") or "INBOX").strip()
    role = folders.role_from_name(name)
    found = "INBOX" if name.lower() == "inbox" else next(
        (known for known in _FOLDERS if role and folders.role_from_name(known) == role), name)
    if found == "INBOX" and any(entry.sender == blocked.normalized(row.get("from")) for entry in blocked.listing(owner)):
        return "Junk"
    return found


# ── Accounts and what the AI would have saved ──


def accounts(owner: str) -> list[Account]:
    found: dict[str, Account] = {}
    for _uid_, row in _owned(_read(), str(owner or "").strip()):
        account_id = _account_of(row)
        address = str(row.get("account_email") or row.get("to") or owner or "inbox@mail.local")
        found.setdefault(account_id, Account(
            id=account_id, name=str(row.get("account") or _ACCOUNT_NAME), is_default=account_id == _ACCOUNT,
            enabled=True, imap_host="", imap_port=0, imap_user=address, imap_starttls=False, smtp_host="",
            smtp_port=0, smtp_security="", smtp_user="", from_address=address, has_imap_password=False,
            has_smtp_password=False, oauth_provider="", display_name=""))
    return sorted(found.values(), key=lambda account: (not account.is_default, account.name))


def account_row(owner: str, account_id: Optional[str]) -> dict:
    """The account a request means, as a row of the accounts table. One that
    is not in the file, such as a saved account's id, means all of its mail."""
    known = accounts(owner)
    found = known[0] if len(known) == 1 and not account_id else next(
        (account for account in known if account.id == account_id), None)
    return {"id": found.id if found else _EVERY_ACCOUNT, "owner": str(owner or "").strip(),
            "name": found.name if found else _ACCOUNT_NAME}


def has_account(owner: str, account_id: str) -> bool:
    return account_id == _EVERY_ACCOUNT or account_id in {account.id for account in accounts(owner)}


def labels(owner: str) -> dict[str, StandInLabels]:
    """What the file says the AI thinks of the messages, by UID."""
    found = {}
    for uid, row in _owned(_read(), str(owner or "").strip()):
        label = str(row.get("spam_label") or "")
        reasons = [part.strip() for marked in _REASONS.findall(str(row.get("body") or "")) for part in marked.split(",")]
        found[str(uid)] = StandInLabels(
            tags=tuple(row.get("tags") or row.get("category_tags") or ()),
            is_spam=bool(row.get("spam") or row.get("is_spam_verdict") or row.get("spam_verdict")),
            spam_score=int(row.get("spam_score") or 0), spam_label=label,
            reasons=tuple(reason for reason in [label.replace("_", " "), *reasons] if reason),
            spam_reason=str(row.get("spam_reason") or label), summary=str(row.get("body") or "")[:_SUMMARY_MAX_CHARS])
    return found


# ── Messages ──


def _date(row: dict) -> Optional[datetime]:
    text = str(row.get("date") or "")
    for parse in (lambda: datetime.fromisoformat(text.replace("Z", "+00:00")),
                  lambda: email.utils.parsedate_to_datetime(text)):
        try:
            found = parse()
            return found if found.tzinfo else found.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            pass
    return None


def _message(uid: int, row: dict, owner: str) -> bytes:
    """The row as a provider would send it."""
    more = row.get("headers") if isinstance(row.get("headers"), dict) else {}
    name = re.sub(r"[^A-Za-z0-9_.-]", "-", owner or "default")
    date = _date(row)
    message = EmailMessage()
    fields = {
        "From": row.get("from") or _SENDER, "To": row.get("to") or more.get("To") or owner, "Cc": row.get("cc"),
        "Subject": row.get("subject"), "Date": email.utils.format_datetime(date) if date else row.get("date"),
        "Message-ID": row.get("message_id") or f"<inbox-{uid}-{name}@mail.local>",
        "In-Reply-To": row.get("in_reply_to"), "References": row.get("references"),
        "List-Unsubscribe": row.get("list_unsubscribe"), "List-Id": row.get("list_id"),
        "Precedence": row.get("precedence"), "Auto-Submitted": row.get("auto_submitted"),
    }
    lower = {field.lower() for field, value in fields.items() if value}
    fields.update({field: value for field, value in more.items() if str(field).lower() not in lower})
    for field, value in fields.items():
        text = re.sub(r"[\r\n]+", " ", str(value or "")).strip()
        if text:
            try:
                message[field] = text
            except (TypeError, ValueError):
                logger.debug("The header %s of test message %s was left out", field, uid)
    body = str(row.get("body") or "")
    message.set_content(body)
    message.add_alternative(
        "<html><body><p>" + html.escape(body).replace("\n", "<br>") + "</p></body></html>", subtype="html")
    for number, item in enumerate(row.get("attachments") if isinstance(row.get("attachments"), list) else ()):
        if isinstance(item, dict):
            main, _, sub = str(item.get("content_type") or "").partition("/")
            message.add_attachment(
                str(item.get("content") or "").encode("utf-8"), maintype=main if sub else "application",
                subtype=sub or "octet-stream", filename=str(item.get("filename") or f"attachment-{number}.txt"))
    return message.as_bytes(policy=email.policy.SMTP)


def _flags(row: dict) -> tuple[bytes, ...]:
    return tuple(flag.encode() for flag, fields in _FLAG_FIELDS.items() if any(row.get(field) for field in fields))


def _set_flag(row: dict, flag: str, on: bool) -> None:
    for number, field in enumerate(_FLAG_FIELDS.get(flag, ())):
        if number == 0 or field in row:
            row[field] = on


# ── Search ──

_TOKENS = re.compile(r'"((?:\\.|[^"\\])*)"|([()])|([^\s()"]+)')
_Test = Callable[["_Found"], bool]


class _Found:
    """A message while it is being searched for."""

    def __init__(self, uid: int, row: dict, raw: bytes):
        self.uid, self.flags, self.sent = uid, _flags(row), _date(row)
        self.headers = BytesHeaderParser().parsebytes(raw)
        attachments = " ".join(f"{item.get('filename')} {item.get('content')}" for item in row.get("attachments") or ()
                               if isinstance(item, dict))
        self.text = f"{raw.decode('utf-8', 'replace')} {row.get('subject')} {row.get('body')} {attachments}".lower()

    def header(self, name: str) -> str:
        from src.email_mime import decode_header

        return " ".join(decode_header(value) for value in self.headers.get_all(name, ())).lower()


def _day(text: str):
    return datetime.strptime(text, "%d-%b-%Y").date()


def _numbers(text: str) -> Callable[[int], bool]:
    """Whether a number is in a set such as ``1:3,7,9:*``."""
    ranges = []
    for part in str(text).split(","):
        first, _, last = part.partition(":")
        ranges.append((int(first), float("inf") if last == "*" else int(last or first)))
    return lambda number: any(first <= number <= last for first, last in ranges)


def _condition(tokens: list[tuple[str, bool]]) -> _Test:
    """Take one search key and its arguments off the front of ``tokens``."""
    word, quoted = tokens.pop(0)
    if word == "(" and not quoted:
        parts = []
        while tokens[0] != (")", False):
            parts.append(_condition(tokens))
        tokens.pop(0)
        return lambda found: all(part(found) for part in parts)
    key = word.upper()
    if key == "OR":
        first, second = _condition(tokens), _condition(tokens)
        return lambda found: first(found) or second(found)
    if key == "NOT":
        negated = _condition(tokens)
        return lambda found: not negated(found)
    if key == "ALL":
        return lambda found: True
    for flag in ("SEEN", "ANSWERED", "FLAGGED"):
        if key in (flag, f"UN{flag}"):
            wanted = f"\\{flag.capitalize()}".encode()
            return lambda found: (wanted in found.flags) == (key == flag)
    argument = tokens.pop(0)[0].lower()
    if key == "UID":
        chosen = _numbers(argument)
        return lambda found: chosen(found.uid)
    if key in ("FROM", "TO", "CC", "SUBJECT"):
        return lambda found: argument in found.header(key)
    if key == "HEADER":
        value = tokens.pop(0)[0].lower()
        return lambda found: value in found.header(argument)
    if key in ("TEXT", "BODY"):
        return lambda found: argument in found.text
    day = _day(argument)
    if key in ("SINCE", "SENTSINCE"):
        return lambda found: found.sent is not None and found.sent.date() >= day
    if key in ("BEFORE", "SENTBEFORE"):
        return lambda found: found.sent is not None and found.sent.date() < day
    raise ValueError(key)


def _parsed(criteria) -> _Test:
    if isinstance(criteria, str):
        tokens = [(re.sub(r"\\(.)", r"\1", words), True) if not (mark or word) else (mark or word, False)
                  for words, mark, word in _TOKENS.findall(criteria)]
    else:
        tokens = [(str(part), True) for part in criteria]
    parts = []
    while tokens:
        parts.append(_condition(tokens))
    return lambda found: all(part(found) for part in parts)


# ── The connection ──


class Session(ImapSession):
    """What :class:`ImapSession` is to a provider, for the file."""

    def __init__(self, owner: str, account_id: str):
        # No connection is opened, so nothing of the parent's is set up.
        self._owner = str(owner or "").strip()
        self._account = account_id if account_id in {account.id for account in accounts(owner)} else None
        self._folder = "INBOX"
        self._deleted: set[int] = set()

    def noop(self):
        return b"", []

    def logout(self):
        return b""

    def shutdown(self) -> None:
        pass

    def has_capability(self, capability: str) -> bool:
        return capability in ("MOVE", "UIDPLUS")

    def enable_condstore(self) -> bool:
        return False

    # Folders

    def _here(self, folder: Optional[str] = None) -> list[_Stored]:
        return self._in(folder or self._folder, _read())

    def _in(self, folder: str, rows: Iterable) -> list[_Stored]:
        stored = [_Stored(uid, row, _folder_of(row, self._owner)) for uid, row in _owned(rows, self._owner)
                  if self._account is None or _account_of(row) == self._account]
        return [item for item in stored if item.folder == folder
                or folder == _ALL_MAIL and item.folder not in ("Trash", "Junk")]

    def list_folders(self, directory="", pattern="*"):
        names = {**_FOLDERS, **{_folder_of(row, self._owner): () for _uid_, row in _owned(_read(), self._owner)
                                if _folder_of(row, self._owner) not in _FOLDERS}, _ALL_MAIL: ("\\All",)}
        return [(tuple(flag.encode() for flag in flags), b"/", name) for name, flags in names.items()]

    def select_folder(self, folder, readonly=False):
        if folder not in {name for _flags_, _separator, name in self.list_folders()}:
            raise IMAPClientError(f"There is no folder {folder}")
        self._folder = folder
        rows = _owned(_read(), self._owner)
        # Another file with the same numbers is another mailbox.
        content = json.dumps([(uid, row.get("subject"), row.get("from"), row.get("date"), row.get("body"),
                               _account_of(row)) for uid, row in rows], default=str)
        return {b"UIDVALIDITY": zlib.crc32(content.encode()) or 1, b"EXISTS": len(self._here()),
                b"UIDNEXT": max((uid for uid, _row in rows), default=0) + 1}

    def create_folder(self, folder):
        raise IMAPClientError("Folders cannot be created in the test mailbox")

    # Reading

    def search(self, criteria="ALL", charset=None):
        try:
            wanted = _parsed(criteria)
        except (IndexError, ValueError) as exc:
            raise IMAPClientError(f"The test mailbox does not know the search {criteria}") from exc
        return sorted(item.uid for item in self._here()
                      if wanted(_Found(item.uid, item.row, _message(item.uid, item.row, self._owner))))

    def search_terms(self, terms, *, ascii_criteria, **_more):
        return self.try_search(ascii_criteria([str(term) for term in terms if term]))

    def fetch(self, messages, data, modifiers=None):
        chosen = [_numbers(part) for part in messages]
        found = {}
        for item in self._here():
            if any(is_chosen(item.uid) for is_chosen in chosen):
                raw = _message(item.uid, item.row, self._owner)
                found[item.uid] = {key: value for wanted in data for key, value in self._part(item, raw, wanted)}
        return found

    def _part(self, item: _Stored, raw: bytes, wanted: str):
        header, _, text = raw.partition(b"\r\n\r\n")
        header += b"\r\n\r\n"
        name = wanted.upper()
        if name == "UID":
            yield b"UID", item.uid
        elif name == "FLAGS":
            yield b"FLAGS", _flags(item.row) + ((b"\\Deleted",) if item.uid in self._deleted else ())
        elif name == "RFC822.SIZE":
            yield b"RFC822.SIZE", len(raw)
        elif name == "RFC822.HEADER":
            yield b"RFC822.HEADER", header
        elif name == "BODY.PEEK[]":
            yield b"BODY[]", raw
        elif name.startswith("BODY.PEEK[HEADER"):
            yield b"BODY[HEADER]", header
        elif name.startswith("BODY.PEEK[TEXT]"):
            limit = re.search(r"<0\.(\d+)>$", name)
            yield b"BODY[TEXT]", text[:int(limit.group(1))] if limit else text
        else:
            # Such as BODYSTRUCTURE, without which the whole message is read.
            raise IMAPClientError(f"The test mailbox cannot return {wanted}")

    # Changes

    def _change(self, uids, change: Callable[[list, dict], None]) -> None:
        """Rewrite the file after ``change(rows, row)`` for each message."""
        chosen = {int(uid) for uid in uids}
        with _LOCK:
            payload = _payload()
            rows = _rows_of(payload)
            for item in self._in(self._folder, rows):
                if item.uid in chosen:
                    change(rows, item.row)
            atomic_write_text(str(_file()), json.dumps(payload, indent=2, ensure_ascii=False) + "\n")

    def _flag(self, uids, flags, on: bool) -> dict:
        def change(_rows, row):
            for flag in flags:
                _set_flag(row, flag, on)

        if "\\Deleted" in flags:
            (self._deleted.update if on else self._deleted.difference_update)(int(uid) for uid in uids)
        self._change(uids, change)
        return {}

    def add_flags(self, messages, flags, silent=False):
        return self._flag(messages, flags, True)

    def remove_flags(self, messages, flags, silent=False):
        return self._flag(messages, flags, False)

    def move(self, messages, folder):
        self._change(messages, lambda _rows, row: row.update(folder=folder))

    def copy(self, messages, folder):
        raise IMAPClientError("The test mailbox can only move messages")

    def uid_expunge(self, messages):
        self._change(messages, lambda rows, row: rows.remove(row))
        self._deleted.difference_update(int(uid) for uid in messages)

    def append(self, folder, msg, flags=(), msg_time=None):
        parsed = email.message_from_bytes(msg)
        from src.email_mime import extract_text

        with _LOCK:
            payload = _payload()
            uid = max((uid for uid, _row in _owned(_rows_of(payload), self._owner)), default=0) + 1
            row = {"owner": self._owner, "uid": str(uid), "folder": folder, "account_id": self._account or _ACCOUNT,
                   "from": str(parsed.get("From", "")), "to": str(parsed.get("To", "")),
                   "subject": str(parsed.get("Subject", "")), "date": str(parsed.get("Date", "")),
                   "message_id": str(parsed.get("Message-ID", "")), "body": extract_text(parsed)}
            for flag in flags:
                _set_flag(row, flag, True)
            _rows_of(payload).append(row)
            atomic_write_text(str(_file()), json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
        return f"[APPENDUID 1 {uid}] Done".encode()

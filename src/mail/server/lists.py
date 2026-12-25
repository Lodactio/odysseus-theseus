"""Lists and searches, from the mail server or from the saved rows.

Everything here blocks, and expects its caller to hold one of the mailbox's
places (see ``src/mail/interface.py``).
"""
from __future__ import annotations

import contextlib
import email
import email.utils
import imaplib
import logging
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import NamedTuple, Optional, Sequence

from src import email_folder_sync as folder_sync
from src.email_imap import ImapSession
from src.email_imap_search import quote
from src.email_mime import decode_addresses, decode_header
from src.execution.errors import ErrorCode, ExecutionError
from src.mail import contract
from src.mail.contract import (
    AccountProblem, ListRequest, Message, MessageList, SearchRequest, mail_error,
)
from src.mail.server import accounts, connections, folders, index, opened, recent, stand_in
from src.mail.server.index import Box

logger = logging.getLogger(__name__)

_WINDOW_DAYS = 30
# Attachments are not something IMAP can search for, so that many of the
# newest messages are looked through: at least this, or pages times this.
_LEAST_SCANNED, _PAGES_SCANNED = 400, 8
_ROWS_PER_FETCH = 100
_IDS_PER_SEARCH = 20
_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()

_CRITERIA = {
    "all": lambda: "",
    "unread": lambda: "UNSEEN",
    "favorites": lambda: "FLAGGED",
    "unanswered": lambda: "UNSEEN UNANSWERED",
    "undone": lambda: "UNANSWERED",
    # The header that Theseus writes, or for older ones its subject.
    "reminders": lambda: 'OR HEADER X-Odysseus-Kind "reminder" SUBJECT "Reminder (Odysseus):"',
    "pending_30d": lambda: f"UNANSWERED SINCE {_imap_day(_window_start())}",
    "stale_30d": lambda: f"UNANSWERED BEFORE {_imap_day(_window_start())}",
}

# Both sides of a conversation, the subject and the body. Some providers leave
# the names of attachments out of TEXT, so the headers that hold them count too.
_SEARCH_KEYS = ("FROM", "TO", "CC", "SUBJECT", "TEXT", "HEADER Content-Disposition", "HEADER Content-Type")

# Failures that saved rows can stand in for. Any other means that the request
# itself is wrong, or that this account may not be used.
PROVIDER_FAILED = frozenset({
    ErrorCode.PROVIDER_UNREACHABLE, ErrorCode.TIMED_OUT, ErrorCode.REFUSED_BY_PROVIDER, ErrorCode.NEEDS_SIGN_IN,
})


class Mailbox(NamedTuple):
    """An account that was looked up for the user who is asking."""

    owner: str
    box: Box
    name: str
    timeout: Optional[int] = None
    is_stand_in: bool = False  # the test mailbox, see stand_in.py

    @classmethod
    def find(cls, owner: str, account_id: Optional[str], timeout: Optional[int] = None) -> "Mailbox":
        testing = stand_in.answers(owner)
        row = (stand_in.account_row if testing else accounts.row_for)(owner, account_id) or {}
        return cls(owner, index.box_for_row(row), row.get("name") or row.get("imap_user") or "", timeout, testing)

    def session(self):
        account_id = self.box.account_id or None
        if self.is_stand_in:
            return contextlib.nullcontext(stand_in.Session(self.owner, account_id or ""))

        def open_session():
            config = accounts.config_for(self.owner, account_id)
            return connections.as_session(connections.open_imap(config, self.timeout), self.timeout)

        return connections.POOL.lease(account_id, self.owner, open_session)

    def addresses(self) -> set[str]:
        """The user's own addresses at this account, in lower case."""
        if self.is_stand_in:
            found = [account.from_address for account in stand_in.accounts(self.owner)]
        else:
            config = accounts.config_for(self.owner, self.box.account_id or None)
            found = [config.get(field) for field in ("from_address", "smtp_user", "imap_user")]
        return {email.utils.parseaddr(str(address or ""))[1].lower() for address in found} - {""}


# ── A list ──


def ask(mailbox: Mailbox, request: ListRequest, *, or_saved: bool = True) -> MessageList:
    """The mail server's answer. When it cannot give one, the saved rows with
    the reason, or that reason as an error when nothing is saved or
    ``or_saved`` is off."""
    asked, epoch = time.monotonic(), recent.epoch()
    try:
        with mailbox.session() as session:
            answer, epoch = _list(session, mailbox.box, request, epoch)
    except (imaplib.IMAP4.error, OSError, ExecutionError) as exc:
        error = provider_error(exc)
        if error.code in PROVIDER_FAILED:
            recent.note_failure(mailbox.box, problem(mailbox, error))
        answer = _saved_instead(mailbox, error, saved(mailbox.box, request)) if or_saved else None
        if answer is None:
            raise error from exc
        return answer
    recent.note_failure(mailbox.box, None)
    with recent.unless_changed(epoch) as unchanged:
        if unchanged:
            recent.put(recent.Key(mailbox.box, request), answer, asked)
    return answer


def at_once(box: Box, request: ListRequest) -> Optional[MessageList]:
    """A recent or a saved answer, marked ``refreshing`` when a newer one has
    to be fetched. None when the caller has to wait for the mail server."""
    answer, is_new = recent.get(recent.Key(box, request))
    if is_new:
        return replace(answer, source=contract.FROM_RECENT)
    if (request.sender or request.with_attachments or request.received_from or request.received_to
            or request.sent_from or request.sent_before):
        # Too seldom listed for the saved rows to be anywhere near complete.
        return None
    source = contract.FROM_RECENT
    if answer is None:
        answer, source = saved(box, request), contract.FROM_SAVED
        if not answer.total:
            return None
    # When the last attempt failed, this may stay the newest answer for long.
    failure = recent.last_failure(box)
    return replace(answer, source=source, refreshing=True,
                   problems=(replace(failure, saved_at=answer.updated_at),) if failure else ())


def saved(box: Box, request: ListRequest) -> MessageList:
    """What the saved rows hold."""
    messages, total = index.page(box, request)
    return MessageList(tuple(messages), total, request.folder, contract.FROM_SAVED,
                       updated_at=index.checked_at(box, [request.folder]), saved_rows=total)


def provider_error(exc: Exception) -> ExecutionError:
    """``exc`` under its shared name, in words that can be shown."""
    if isinstance(exc, ExecutionError):
        return exc
    if isinstance(exc, TimeoutError):
        code = ErrorCode.TIMED_OUT
    elif isinstance(exc, (imaplib.IMAP4.abort, OSError)):
        code = ErrorCode.PROVIDER_UNREACHABLE
    else:
        code = ErrorCode.REFUSED_BY_PROVIDER
    return mail_error(code, connections.failure_text("IMAP", "", exc))


@contextlib.contextmanager
def provider_errors():
    """Raise what goes wrong with the mail server under its shared name."""
    try:
        yield
    except (imaplib.IMAP4.error, OSError) as exc:
        raise provider_error(exc) from exc


def _saved_instead(mailbox: Mailbox, error: ExecutionError, answer: MessageList) -> Optional[MessageList]:
    if error.code not in PROVIDER_FAILED or not answer.total:
        return None
    return replace(answer, problems=(problem(mailbox, error, answer.updated_at),))


def problem(mailbox: Mailbox, error: ExecutionError, saved_at: str = "") -> AccountProblem:
    return AccountProblem(mailbox.box.account_id, mailbox.name, error.code.value, error.message, saved_at)


def _list(session: ImapSession, box: Box, request: ListRequest, epoch: int) -> tuple[MessageList, int]:
    folder, epoch, selected = open_folder(session, box, request.folder, epoch)
    request = replace(request, folder=folder)
    criteria = _criteria(request)
    # Without a search of its own, a list needs all of the folder's UIDs.
    sync = _synchronize(session, selected, box, folder, epoch,
                        need_uids=request.only is not None or not (criteria or request.sender))
    found = _matching(session, box, request, criteria, sync)
    order = index.newest_first(box, folder, found) or sorted(found, key=int, reverse=True)

    def load(uids: Sequence[str]) -> list[Message]:
        return _rows(session, box, folder, uids, epoch, flags_known=sync is not None and sync.flags_fresh)

    end = request.offset + request.limit
    if not (request.with_attachments or request.sent_from or request.sent_before):
        messages, total = load(order[request.offset:end]), len(order)
        read = len(messages)
    else:
        # The rest of the question can only be answered by the rows themselves.
        if request.with_attachments:
            order = order[:max(_LEAST_SCANNED, request.offset + request.limit * _PAGES_SCANNED)]
        messages, read = [], 0
        while read < len(order) and (request.with_attachments or len(messages) < end):
            rows = load(order[read:read + _ROWS_PER_FETCH])
            read = min(len(order), read + _ROWS_PER_FETCH)
            messages += [row for row in rows if _fits(row, request)]
        total = len(messages) + len(order) - read
        messages = messages[request.offset:end]
    messages.sort(key=lambda message: message.date_epoch, reverse=True)
    return MessageList(
        tuple(index.with_threads(box, messages)), total, folder, updated_at=now(), saved_rows=read,
        sync_mode=sync.mode if sync is not None else ""), epoch


def _fits(message: Message, request) -> bool:
    if getattr(request, "with_attachments", False) and not message.has_attachments:
        return False
    if request.sent_from is None and request.sent_before is None:
        return True
    # A message without a readable date cannot be placed in the range.
    return bool(message.date) and (
        (request.sent_from is None or message.date_epoch >= request.sent_from.timestamp())
        and (request.sent_before is None or message.date_epoch < request.sent_before.timestamp()))


def now() -> str:
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat() + "Z"


# ── Opening a folder ──


def open_folder(session: ImapSession, box: Box, name: str, epoch: int, *,
                readonly: bool = True) -> tuple[str, int, dict]:
    """Select a folder: its name on this server, the epoch to go on with, and
    the server's answer."""
    selected = session.try_select(name, readonly=readonly)
    if selected is None:
        # "Trash" may be called "Deleted Items" here.
        other = folders.resolve(session, name, folders.role_from_name(name))
        if other != name:
            selected = session.try_select(other, readonly=readonly)
            name = other if selected is not None else name
    if selected is None:
        raise mail_error(ErrorCode.INVALID_REQUEST, f"Folder not found: {name}", contract.FOLDER_MISSING)
    if check_numbering(box, name, selected):
        epoch = recent.epoch()
    return name, epoch, selected


def check_numbering(box: Box, folder: str, selected: dict) -> bool:
    """Compare the UIDVALIDITY of a folder that was just selected with the
    saved one. When it changed, everything kept by UID is dropped before any
    of it is used. True when that happened."""
    try:
        changed = index.renumbered(box, folder, ImapSession.uidvalidity(selected))
    except index.DatabaseError as exc:
        logger.warning("UIDVALIDITY of a folder could not be checked: %s", exc)
        return False
    if changed:
        logger.info("UIDVALIDITY changed for account=%s folder=%s; dropped cached UIDs", box.account, folder)
        with recent.changing(box.account, folder):
            pass
        opened.forget(box, folder)
    return changed


# ── Synchronizing the saved rows ──

_sync_locks: dict[tuple[Box, str], threading.Lock] = {}
_sync_locks_lock = threading.Lock()


def _synchronize(session, selected: dict, box: Box, folder: str, epoch: int, *,
                 need_uids: bool) -> Optional[folder_sync.SyncResult]:
    """Bring the saved rows up to date with the selected folder, in as few
    commands as the server allows. None when that cannot be done, or when it
    would cost more than this list needs."""
    current = folder_sync.FolderState.from_select(selected)
    if current.uidvalidity is None:
        return None
    condstore = current.highestmodseq is not None and session.has_condstore()
    with _sync_locks_lock:
        lock = _sync_locks.setdefault((box, folder), threading.Lock())
    try:
        with lock:
            stored = index.folder_state(box, folder)
            known = folder_sync.can_sync(current, stored)
            if not need_uids and not (condstore and known):
                return None
            if known and _is_older(current, stored):
                return None
            result = folder_sync.synchronize(
                session, current, stored, condstore=condstore, indexed_uids=lambda: index.uids(box, folder))
            if result is None:
                return None
            with recent.unless_changed(epoch) as unchanged:
                if unchanged:
                    index.correct(box, folder, result.flags, result.vanished)
                    index.save_folder_state(box, folder, result.state)
                    if result.new_uids or result.vanished or result.flags:
                        recent.drop(box.account, folder)
                else:
                    result.flags_fresh = False
            return result
    except index.DatabaseError as exc:
        logger.warning("Folder synchronization skipped: %s", exc)
        return None


def _is_older(current: folder_sync.FolderState, stored: folder_sync.FolderState) -> bool:
    """Whether another request has synchronized the folder since this one
    selected it."""
    return (stored.uidnext or 0) > (current.uidnext or 0) or (
        stored.highestmodseq is not None and current.highestmodseq is not None
        and stored.highestmodseq > current.highestmodseq)


# ── Which messages ──


def _window_start() -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=_WINDOW_DAYS)


def _imap_day(day) -> str:
    return f"{day.day:02d}-{_MONTHS[day.month - 1]}-{day.year:04d}"


def _criteria(request: ListRequest) -> str:
    if request.filter not in _CRITERIA:
        raise mail_error(ErrorCode.INVALID_REQUEST, f"Unknown list filter: {request.filter}")
    parts = [_CRITERIA[request.filter]()]
    if request.received_from:
        parts.append(f"SINCE {_imap_day(request.received_from)}")
    if request.received_to:
        parts.append(f"BEFORE {_imap_day(request.received_to + timedelta(days=1))}")
    parts += _sent_criteria(request)
    return " ".join(part for part in parts if part)


def _sent_criteria(request) -> list[str]:
    """IMAP compares days and ignores time zones, so the range is widened;
    :func:`_fits` then compares the exact times."""
    parts = []
    for bound, key, days in ((request.sent_from, "SENTSINCE", -1), (request.sent_before, "SENTBEFORE", 2)):
        if bound is not None:
            try:
                parts.append(f"{key} {_imap_day(bound + timedelta(days=days))}")
            except OverflowError:
                pass  # A year this far off excludes nothing.
    return parts


def found_uids(uids: Optional[list[int]]) -> list[str]:
    if uids is None:
        # A refused search is a failure, not an empty mailbox (#83).
        raise mail_error(ErrorCode.REFUSED_BY_PROVIDER, "The mail server refused the search")
    return [str(uid) for uid in uids]


def _matching(session, box: Box, request: ListRequest, criteria: str, sync) -> list[str]:
    """The UIDs of the messages the request is about, in any order."""
    if request.sender:
        def with_sender(terms):
            return f"({' '.join([criteria, *(f'FROM {quote(term)}' for term in terms)]).strip()})"

        found = found_uids(session.search_terms(
            [request.sender], keys=("FROM",), ascii_criteria=with_sender,
            extra_criteria=(criteria,) if criteria else ()))
    elif criteria:
        found = found_uids(session.try_search(f"({criteria})"))
    else:
        found = [str(uid) for uid in sync.uids] if sync is not None else found_uids(session.try_search("ALL"))
    if request.only is not None:
        wanted = _uids_of(session, box, request.folder, request.only)
        found = [uid for uid in found if uid in wanted]
    return found


def _uids_of(session, box: Box, folder: str, refs: Sequence[contract.MessageRef]) -> set[str]:
    """The UIDs of messages that are named by their Message-IDs. Asks the mail
    server only for those that neither the saved rows nor the caller knows."""
    known = index.uids_of(box, folder, [ref.message_id for ref in refs if ref.message_id])
    found, unknown = set(), []
    for ref in refs:
        if ref.message_id in known:
            found.update(known[ref.message_id])
        elif ref.uid:
            found.add(ref.uid)
        else:
            unknown.append(f"HEADER Message-ID {quote(ref.message_id)}")
    for start in range(0, len(unknown), _IDS_PER_SEARCH):
        one, *more = unknown[start:start + _IDS_PER_SEARCH]
        for other in more:
            one = f"OR ({one}) ({other})"
        found.update(found_uids(session.try_search(f"({one})")))
    return found


# ── The rows ──


def _rows(session, box: Box, folder: str, uids: Sequence[str], epoch: int, *, flags_known: bool) -> list[Message]:
    """The messages ``uids`` name, in that order. Headers never change, so
    only those that are not saved are downloaded, and flags of the others."""
    uids = list(uids)
    if not uids:
        return []
    rows = index.by_uid(box, folder, uids)
    gone: list[str] = []
    flags: dict[str, str] = {}
    if rows and not flags_known:
        current = session.flags_for(list(rows))
        for uid in list(rows) if current is not None else ():
            if int(uid) not in current:
                gone.append(uid)
                del rows[uid]
                continue
            text = folder_sync.flags_text(current[int(uid)])
            if text != rows[uid].flags:
                flags[uid] = text
                rows[uid] = replace(rows[uid], flags=text)
    missing = [uid for uid in uids if uid not in rows and uid not in gone]
    fetched = _fetch(session, box, folder, missing)
    with recent.unless_changed(epoch) as unchanged:
        if unchanged:
            index.correct(box, folder, flags, gone)
            index.save(box, fetched)
    rows.update((message.uid, message) for message in fetched)
    return [rows[uid] for uid in uids if uid in rows]


_ITEMS = ["UID", "FLAGS", "RFC822.HEADER", "RFC822.SIZE"]


def _fetch(session, box: Box, folder: str, uids: Sequence[str]) -> list[Message]:
    if not uids:
        return []
    found = fetch_each(session, uids, _ITEMS)
    messages = (from_fetch(box, folder, uid, data) for uid, data in found.items())
    return [message for message in messages if message is not None]


def fetch_each(session, uids: Sequence[str], items: Sequence[str]) -> dict:
    """``UID FETCH``, one by one when the server refuses it: a message that it
    cannot read must not hide the others."""
    found = session.try_fetch(uids, items)
    if found is None:
        found = {}
        for uid in uids if len(uids) > 1 else ():
            found.update(session.try_fetch([uid], items) or {})
        if not found:
            raise mail_error(ErrorCode.REFUSED_BY_PROVIDER, "The mail server refused to return the messages")
    return found


def from_fetch(box: Box, folder: str, uid, data: dict) -> Optional[Message]:
    """A row from the server's answer to :data:`_ITEMS`."""
    header = data.get(b"RFC822.HEADER") or data.get(b"BODY[HEADER]")
    if not uid or not header:
        return None
    try:
        return from_header(box, folder, str(uid), header, folder_sync.flags_text(data.get(b"FLAGS") or ()),
                           int(data.get(b"RFC822.SIZE") or 0))
    except Exception as exc:
        logger.warning("Message %s in a list could not be read: %s", uid, exc)
        return None


def from_header(box: Box, folder: str, uid: str, header: bytes, flags: str = "", size: int = 0) -> Message:
    return from_parsed(box, folder, uid, email.message_from_bytes(header), flags, size)


def from_parsed(box: Box, folder: str, uid: str, parsed, flags: str = "", size: int = 0) -> Message:
    name, address = email.utils.parseaddr(decode_addresses(parsed.get("From", "unknown")))
    written = str(parsed.get("Date", "") or "")
    try:
        sent = email.utils.parsedate_to_datetime(written)
        sent = sent if sent.tzinfo else sent.replace(tzinfo=timezone.utc)
        sent.timestamp()
    except (TypeError, ValueError, OverflowError):
        sent = None
    return Message(
        uid=uid, folder=folder, account_id=box.account_id,
        message_id=str(parsed.get("Message-ID", "") or "").strip(),
        subject=decode_header(parsed.get("Subject", "")) or contract.NO_SUBJECT,
        from_name=name or address, from_address=address,
        to=decode_addresses(parsed.get("To", "")), cc=decode_addresses(parsed.get("Cc", "")),
        date=sent.isoformat() if sent else "", date_display=written, date_epoch=sent.timestamp() if sent else 0.0,
        size=size, flags=flags,
        # A guess until the message is opened. multipart/related usually means
        # pictures in a signature, not a file somebody attached.
        has_attachments="multipart/mixed" in str(parsed.get("Content-Type", "") or "").lower(),
        in_reply_to=str(parsed.get("In-Reply-To", "") or "").strip(),
        references=str(parsed.get("References", "") or "").strip(),
    )


# ── Search ──


def search(mailbox: Mailbox, request: SearchRequest, *, or_saved: bool = True) -> MessageList:
    """The mail server's matches, or else the saved rows that match, with the
    reason. Without ``or_saved``, only the mail server's."""
    epoch = recent.epoch()
    # One line: a line break inside a phrase would end the IMAP command.
    query = " ".join(request.query.split())
    terms = index.search_terms(query) or [query]
    found: list[Message] = []
    try:
        with mailbox.session() as session:
            searched, total = _search(session, mailbox.box, request, query, terms, epoch, found)
    except (imaplib.IMAP4.error, OSError, ExecutionError) as exc:
        error = provider_error(exc)
        answer = _saved_instead(mailbox, error, search_saved(mailbox.box, request)) if or_saved else None
        if answer is None and found and or_saved:
            # Some folders were searched before it failed.
            answer = MessageList(tuple(found), len(found), updated_at=now(), problems=(problem(mailbox, error),))
        if answer is None:
            raise error from exc
        return answer
    if not found and or_saved:
        answer = search_saved(mailbox.box, request)
        if answer.total:
            return replace(answer, provider_found_nothing=True)
    return MessageList(tuple(index.with_threads(mailbox.box, found)), total, searched[0] if len(searched) == 1 else "",
                       updated_at=now())


def search_saved(box: Box, request: SearchRequest) -> MessageList:
    named = [] if request.widen_inbox and request.folders == ("INBOX",) else list(request.folders)
    messages, total = index.search(box, index.search_terms(request.query), named, request)
    shown = list(dict.fromkeys(message.folder for message in messages))
    return MessageList(tuple(_once(messages)), total, request.folders[0] if len(request.folders) == 1 else "",
                       contract.FROM_SAVED, updated_at=index.checked_at(box, shown), saved_rows=total)


def _once(messages: Sequence[Message]) -> list[Message]:
    """Without the copies that a message has in further folders."""
    seen: set[str] = set()
    out = []
    for message in messages:
        if message.message_id and message.message_id in seen:
            continue
        seen.add(message.message_id)
        out.append(message)
    return out


def _folders_to_search(session, request: SearchRequest) -> list[str]:
    listed = folders.listing(session)
    all_mail = [name for flags, name in listed if "\\all" in {str(flag).lower() for flag in flags}]
    if request.widen_inbox and request.folders == ("INBOX",):
        all_mail = all_mail or [name for _flags, name in listed if "all mail" in name.lower()]
        return all_mail[:1] or ["INBOX"]
    if request.folders:
        return list(dict.fromkeys(
            folders.match(listed, name, folders.role_from_name(name)) or name for name in request.folders))
    # All Mail comes last, so that mail which is also in another folder is
    # reported there, with a UID the other tools can use on that folder.
    archive = folders.match(listed, folders.configured("archive"), "archive") or folders.configured("archive")
    return list(dict.fromkeys(["INBOX", folders.match(listed, "", "sent") or "Sent", archive, *all_mail]))


def _search(session, box: Box, request: SearchRequest, query: str, terms: list[str], epoch: int,
            found: list[Message]) -> tuple[list[str], int]:
    """Add the matches to ``found``, folder by folder, so that they are not
    lost when the connection is. Returns the folders and the number of
    matches in them."""
    sent = _sent_criteria(request)

    def criteria(words: Sequence[str]) -> str:
        return "(" + " ".join([*(_any_key(word) for word in words), *sent]) + ")"

    searched, total, refused = [], 0, None
    seen: set[str] = set()
    names = _folders_to_search(session, request)
    for name in names:
        try:
            folder, epoch, _selected = open_folder(session, box, name, epoch)
            uids = found_uids(session.search_terms(
                terms, keys=_SEARCH_KEYS, ascii_criteria=criteria, extra_criteria=" ".join(sent).split(),
                gmail_raw=query))
        except ExecutionError as exc:
            # A folder that is missing or cannot be searched hides only itself.
            refused = refused or exc
            continue
        searched.append(folder)
        total += len(uids)
        newest, kept, read = sorted(uids, key=int, reverse=True), 0, 0
        while read < len(newest) and kept < request.limit:
            size = min(_ROWS_PER_FETCH, request.limit)
            for message in _rows(session, box, folder, newest[read:read + size], epoch, flags_known=False):
                # A copy of what another folder already gave does not count,
                # or All Mail would be full before its archived messages.
                if kept < request.limit and message.message_id not in seen and _fits(message, request):
                    kept += 1
                    found.append(message)
                    if message.message_id:
                        seen.add(message.message_id)
            read += size
    if not searched and refused is not None:
        raise refused if refused.detail != contract.FOLDER_MISSING else mail_error(
            ErrorCode.INVALID_REQUEST, f"Folder not found: {', '.join(names)}", contract.FOLDER_MISSING)
    return searched, total


def _any_key(term: str) -> str:
    word = quote(term)
    expression = f"{_SEARCH_KEYS[0]} {word}"
    for key in _SEARCH_KEYS[1:]:
        expression = f"OR ({expression}) ({key} {word})"
    return f"({expression})"

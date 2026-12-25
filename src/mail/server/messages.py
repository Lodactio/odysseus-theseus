"""Opening messages and saving their attachments and originals as files.

Everything here blocks, and expects its caller to hold one of the mailbox's
places (see ``src/mail/interface.py``).
"""
from __future__ import annotations

import email
import imaplib
import logging
import re
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Iterable, Iterator, Optional, Sequence

from src import email_bodystructure as structure
from src import email_mime as mime
from src.email_imap import ImapSession
from src.execution.errors import ErrorCode, ExecutionError
from src.mail import contract
from src.mail.contract import (
    Attachment, AttachmentFile, AttachmentList, Message, MessageRef, OpenedMessage, OriginalFile, Preview,
    RelatedAttachment, mail_error,
)
from src.mail.server import folders, index, lists, opened, recent
from src.mail.server.index import Box
from src.mail.server.lists import Mailbox
from src.mail_attachment_paths import attachment_scope_dir

logger = logging.getLogger(__name__)

_FAILURES = (imaplib.IMAP4.error, OSError, ExecutionError)

# Enough for the text of nearly every message, in one answer.
_PREVIEW_BYTES = 384 * 1024
# Attachments of earlier messages, for one that has none of its own.
_RELATED_SHOWN, _RELATED_IDS, _RELATED_COPIES = 12, 10, 3
# Whole messages are held in memory while they are fetched.
_BATCH_MESSAGES, _BATCH_BYTES = 20, 10 * 1024 * 1024


# ── Finding a message ──


def _not_found(uid: str, folder: str) -> ExecutionError:
    return mail_error(ErrorCode.INVALID_REQUEST, f"Email UID {uid} not found in {folder}", contract.MESSAGE_NOT_FOUND)


def is_uid(uid: str) -> bool:
    # Anything else could be a set of UIDs, such as "1:*".
    return uid.isascii() and uid.isdigit()


def locate(session: ImapSession, folder: str, ref: MessageRef) -> str:
    """The UID of the message in the selected folder. A UID that names another
    message by now, or none, is looked up by the Message-ID when that is known."""
    uid, wanted = str(ref.uid or "").strip(), " ".join(str(ref.message_id or "").split())
    if not wanted:
        if not is_uid(uid):
            raise _not_found(uid, folder)
        return uid
    if is_uid(uid):
        header = session.fetch_section(uid, "BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)]")
        found = str(email.message_from_bytes(header or b"").get("Message-ID", ""))
        if " ".join(found.split()).strip("<>") == wanted.strip("<>"):
            return uid
    matches = session.try_search(["HEADER", "Message-ID", wanted])
    if matches is None:
        raise mail_error(ErrorCode.REFUSED_BY_PROVIDER, "The mail server refused the search")
    if not matches:
        raise mail_error(ErrorCode.INVALID_REQUEST, f"Email not found with Message-ID: {wanted}",
                         contract.MESSAGE_NOT_FOUND)
    return str(matches[-1])


def _open_to_read(session: ImapSession, box: Box, folder: str) -> str:
    return lists.open_folder(session, box, folders.saved_name(folder), recent.epoch())[0]


def _open_to_mark(session: ImapSession, box: Box, folder: str) -> tuple[str, bool]:
    """The folder's name, and whether its flags can be changed. Shared
    archives and some provider folders can only be read."""
    try:
        return lists.open_folder(session, box, folders.saved_name(folder), recent.epoch(), readonly=False)[0], True
    except imaplib.IMAP4.readonly:
        pass
    except ExecutionError as exc:
        if exc.detail != contract.FOLDER_MISSING:
            raise
    return _open_to_read(session, box, folder), False


def _whole(session: ImapSession, folder: str, uid: str) -> bytes:
    found = session.try_fetch([uid], ["BODY.PEEK[]"])
    if found is None:
        raise mail_error(ErrorCode.REFUSED_BY_PROVIDER, f"The mail server refused to return email UID {uid}")
    raw = session.message_bytes(found, uid)
    if raw is None:
        raise _not_found(uid, folder)
    return raw


# ── Reading ──


def read(mailbox: Mailbox, ref: MessageRef, folder: str, *, full: bool = False, mark_seen: bool = False,
         related: bool = False, or_saved: bool = False) -> OpenedMessage:
    """Fetch a message, and mark it as read when asked to. The reader's
    ``full=False`` leaves out the attachments, which can be large.

    A message that was fetched is returned whatever happens after that: a
    failed mark is only noted in it. With ``or_saved``, the saved copy
    replaces a message that the provider could not be asked for."""
    answer: Optional[OpenedMessage] = None
    box = mailbox.box
    try:
        with mailbox.session() as session:
            name, writable = _open_to_mark(session, box, folder) if mark_seen else (
                _open_to_read(session, box, folder), False)
            since = opened.generation()
            uid = locate(session, name, ref)
            raw, cut = (_whole(session, name, uid), False) if full else _text_only(session, name, uid)
            # Before it is marked: one that cannot be read has to stay unread.
            answer = _parse(box, name, uid, raw, full, cut)
            if mark_seen:
                answer = replace(answer, mark_failed=True)
                if writable and _mark(session, box, name, uid):
                    answer = replace(answer, mark_failed=False)
            opened.put(box, answer, since)
            if related and full:
                answer = replace(answer, related=_related(session, box, answer))
                opened.put(box, answer, since)
    except _FAILURES as exc:
        error = lists.provider_error(exc)
        if answer is not None:
            logger.warning("Reading a message was cut short after it was fetched: %s", error)
            return answer
        saved = opened.get(box, folders.saved_name(folder), str(ref.uid)) if or_saved else None
        if saved is None or error.code not in lists.PROVIDER_FAILED or not _same(saved.message, ref):
            raise error from exc
        return replace(saved, source=contract.FROM_SAVED, mark_failed=mark_seen,
                       problem=lists.problem(mailbox, error, saved.updated_at))
    return answer


def _same(message: Message, ref: MessageRef) -> bool:
    return not ref.message_id or message.message_id.strip("<>") == ref.message_id.strip().strip("<>")


def at_once(box: Box, ref: MessageRef, folder: str, *, full: bool, related: bool) -> Optional[OpenedMessage]:
    """The saved copy, when it has everything that was asked for."""
    saved = opened.get(box, folders.saved_name(folder), str(ref.uid))
    if saved is None or not _same(saved.message, ref):
        return None
    if (full and (saved.attachments is None or saved.body_truncated)) or (related and saved.related is None):
        return None
    return saved


def mark_saved(mailbox: Mailbox, saved: OpenedMessage) -> Optional[OpenedMessage]:
    """Mark a message as read whose saved copy is about to be shown. None when
    the folder was renumbered, because the copy is then of another message."""
    message, marked = saved.message, False
    since = opened.generation()
    try:
        with mailbox.session() as session:
            name, writable = _open_to_mark(session, mailbox.box, message.folder)
            if opened.generation() != since:
                return None
            marked = writable and _mark(session, mailbox.box, name, message.uid)
    except _FAILURES as exc:
        logger.warning("A message was not marked as read: %s", lists.provider_error(exc))
    return replace(saved, mark_failed=not marked)


def _mark(session: ImapSession, box: Box, folder: str, uid: str) -> bool:
    if session.try_store([uid], ["\\Seen"], add=True) is None:
        logger.warning("The mail server refused to mark a message in %s as read", folder)
        return False
    with recent.changing(box.account, folder):
        index.set_flag(box, folder, [uid], "\\Seen", True)
    return True


def headers(mailbox: Mailbox, ref: MessageRef, folder: str) -> Message:
    with lists.provider_errors(), mailbox.session() as session:
        name = _open_to_read(session, mailbox.box, folder)
        uid = locate(session, name, ref)
        found = session.fetch_headers([uid])
        if found is None:
            raise mail_error(ErrorCode.REFUSED_BY_PROVIDER, f"The mail server refused to return email UID {uid}")
        if not found.get(int(uid)):
            raise _not_found(uid, name)
        return lists.from_header(mailbox.box, name, uid, found[int(uid)])


def previews(mailbox: Mailbox, folder: str, uids: Sequence[str], names: Sequence[str],
             text_bytes: int) -> list[Preview]:
    """The named headers and the start of the text of many messages, in the
    order of ``uids``. One that does not exist is left out. A failure is an
    error, so that nobody mistakes it for messages that are gone."""
    items = ["UID", "FLAGS", "RFC822.HEADER", "RFC822.SIZE", *([f"BODY.PEEK[TEXT]<0.{text_bytes}>"] if text_bytes else [])]
    wanted, found = _only_uids(uids), {}
    with lists.provider_errors(), mailbox.session() as session:
        name = _open_to_read(session, mailbox.box, folder)
        for start in range(0, len(wanted), _BATCH_MESSAGES):
            answer = lists.fetch_each(session, wanted[start:start + _BATCH_MESSAGES], items)
            for uid, data in answer.items():
                message = lists.from_fetch(mailbox.box, name, uid, data)
                if message is None:
                    continue
                header = data.get(b"RFC822.HEADER") or data.get(b"BODY[HEADER]") or b""
                parsed = email.message_from_bytes(header)
                text = session.section_bytes(answer, uid, b"BODY[TEXT]") or b""
                found[message.uid] = Preview(
                    message,
                    {field.lower(): mime.decode_header(parsed[field]) for field in names if parsed.get(field)},
                    mime.extract_text(email.message_from_bytes(header.rstrip() + b"\r\n\r\n" + text)) if text else "")
    return [found[uid] for uid in wanted if uid in found]


def _parse(box: Box, folder: str, uid: str, raw: bytes, full: bool, cut: bool) -> OpenedMessage:
    parsed = email.message_from_bytes(raw)
    attachments = _attachments(parsed) if full else index.attachments(box, folder, uid)
    return OpenedMessage(
        lists.from_parsed(box, folder, uid, parsed), mime.extract_text(parsed), mime.extract_html(parsed), cut,
        attachments, updated_at=lists.now())


def _attachments(parsed) -> tuple[Attachment, ...]:
    return tuple(Attachment(**fields) for fields in mime.list_attachments(parsed))


def _shown(attachments: Iterable[Attachment]) -> list[Attachment]:
    """Without the pictures of a signature."""
    return [item for item in attachments if not mime.is_signature_image(item.filename, item.size)]


def _text_only(session: ImapSession, folder: str, uid: str) -> tuple[bytes, bool]:
    """The message as far as the reader shows it, and whether its text was cut."""
    preview = ["BODY.PEEK[HEADER]", f"BODY.PEEK[TEXT]<0.{_PREVIEW_BYTES}>"]
    # The structure and the size come along, so that a text which the preview
    # cuts short can be completed part by part.
    found = session.try_fetch([uid], ["BODYSTRUCTURE", "RFC822.SIZE", *preview])
    if found is None:
        # Some servers refuse BODYSTRUCTURE.
        found = session.try_fetch([uid], preview)
    if found is None:
        raise mail_error(ErrorCode.REFUSED_BY_PROVIDER, f"The mail server refused to return email UID {uid}")
    if int(uid) not in found:
        raise _not_found(uid, folder)
    header = session.section_bytes(found, uid, b"BODY[HEADER]") or b""
    text = session.section_bytes(found, uid, b"BODY[TEXT]") or b""
    size = found[int(uid)].get(b"RFC822.SIZE")
    if len(text) < _PREVIEW_BYTES or (isinstance(size, int) and len(header) + len(text) >= size):
        return header + b"\r\n" + text, False
    parts = found[int(uid)].get(b"BODYSTRUCTURE")
    if parts is not None and header:
        try:
            return _text_parts(session, uid, parts, header)
        except (imaplib.IMAP4.abort, OSError):
            raise
        except Exception as exc:  # Unsupported, or an odd answer
            logger.debug("The text of UID %s is shown as far as the preview goes: %s", uid, exc)
    return header + b"\r\n" + text, True


def _structure(session: ImapSession, uid: str, parts=None, known: Optional[dict] = None):
    """The message's parts with their own headers (src/email_bodystructure.py).
    Raises ``Unsupported`` when the server's answer cannot be used."""
    if parts is None:
        found = session.try_fetch([uid], ["BODYSTRUCTURE"]) or {}
        parts = (found.get(int(uid)) or {}).get(b"BODYSTRUCTURE")
        if parts is None:
            raise structure.Unsupported("no BODYSTRUCTURE")
    root = structure.parse_structure(parts)
    headers = dict(known or {})
    missing = {ref: None for ref in structure.header_refs(root) if ref.upper() not in headers}
    if missing:
        headers.update(_sections(session, uid, missing))
    structure.bind_headers(root, headers)
    return root


def _sections(session: ImapSession, uid: str, wanted: dict) -> dict[str, bytes]:
    found = session.fetch_sections(uid, wanted)
    if found is None:
        raise structure.Unsupported("the sections were refused")
    return found


def _text_parts(session: ImapSession, uid: str, parts, header: bytes) -> tuple[bytes, bool]:
    """The message with only the parts its text is read from, and whether one
    was cut at the reader's size guard."""
    root = _structure(session, uid, parts, {"HEADER": header})
    plan, cut = structure.body_fetch_plan(structure.display_nodes(root))
    found = _sections(session, uid, plan) if plan else {}
    if any(section.upper() not in found for section in plan):
        raise structure.Unsupported("a section is missing")
    return structure.assemble(root, {
        section: found[section.upper()] if limit is None else structure.trim_partial(found[section.upper()])
        for section, limit in plan.items()}), cut


def _related(session: ImapSession, box: Box, answer: OpenedMessage) -> tuple[RelatedAttachment, ...]:
    """What was attached to the messages that this one answers, when nothing
    is attached to it. The newest come first."""
    message = answer.message
    if _shown(answer.attachments or ()):
        return ()
    ids = dict.fromkeys(re.findall(r"<[^>]+>", f"{message.references} {message.in_reply_to}"))
    ids.pop(message.message_id, None)
    found: list[RelatedAttachment] = []
    for message_id in reversed(list(ids)[-_RELATED_IDS:]):
        uids = session.try_search(["HEADER", "Message-ID", message_id]) or []
        for uid in map(str, reversed(uids[-_RELATED_COPIES:])):
            raw = session.fetch_message(uid) if uid != message.uid else None
            if not raw:
                continue
            parsed = email.message_from_bytes(raw)
            source = lists.from_parsed(box, message.folder, uid, parsed)
            found += [RelatedAttachment(item, source) for item in _shown(_attachments(parsed))]
            if len(found) >= _RELATED_SHOWN:
                return tuple(found[:_RELATED_SHOWN])
    return tuple(found)


# ── Attachments ──


def attachment_list(mailbox: Mailbox, ref: MessageRef, folder: str) -> AttachmentList:
    """The saved list when there is one: a message's attachments never change."""
    saved = index.attachments(mailbox.box, folders.saved_name(folder), str(ref.uid))
    if saved is not None:
        return AttachmentList(saved, contract.FROM_SAVED)
    return AttachmentList(read(mailbox, ref, folder, full=True).attachments or ())


def save_attachment(mailbox: Mailbox, ref: MessageRef, folder: str, number: int) -> AttachmentFile:
    return _save_one(mailbox, ref, folder, number=number)


def save_inline_image(mailbox: Mailbox, ref: MessageRef, folder: str, content_id: str) -> AttachmentFile:
    """The picture that the message's HTML shows as ``cid:<content_id>``."""
    return _save_one(mailbox, ref, folder, content_id=content_id)


def _save_one(mailbox: Mailbox, ref: MessageRef, folder: str, *, number: Optional[int] = None,
              content_id: str = "") -> AttachmentFile:
    def chosen(parts: Sequence) -> Optional[int]:
        if number is None:
            return next((i for i, part in enumerate(parts) if mime.attachment_content_id(part) == content_id), None)
        return number if isinstance(number, int) and 0 <= number < len(parts) else None

    with lists.provider_errors(), mailbox.session() as session:
        name = _open_to_read(session, mailbox.box, folder)
        uid = locate(session, name, ref)
        try:
            raw = _one_attachment(session, uid, chosen)
        except (imaplib.IMAP4.abort, OSError):
            raise
        except Exception as exc:  # Unsupported, or an odd answer
            logger.debug("The whole message is fetched for one attachment: %s", exc)
            raw = _whole(session, name, uid)
    parsed = email.message_from_bytes(raw)
    parts = mime.attachment_parts(parsed)
    found = chosen(parts)
    if found is None:
        what = f"Attachment index {number}" if number is not None else "Inline image"
        raise mail_error(ErrorCode.INVALID_REQUEST, f"{what} not found", contract.ATTACHMENT_NOT_FOUND)
    if number is None and parts[found].get_content_maintype() != "image":
        raise mail_error(ErrorCode.INVALID_REQUEST, "Content-ID is not an image", contract.NOT_AN_IMAGE)
    return _write(mailbox.box, name, uid, parsed, parts, found)


def _one_attachment(session: ImapSession, uid: str, chosen) -> bytes:
    """The message with the content of only one attachment."""
    root = _structure(session, uid)
    nodes = structure.attachment_nodes(root)
    found = chosen([node.parsed for node in nodes])
    if found is None:
        return structure.assemble(root, {})
    section = nodes[found].section
    fetched = _sections(session, uid, {section: None})
    if section.upper() not in fetched:
        raise structure.Unsupported("the attachment is missing")
    return structure.assemble(root, {section: fetched[section.upper()]})


def _directory(box: Box, folder: str, uid: str) -> Path:
    from src import constants

    return attachment_scope_dir(constants.MAIL_ATTACHMENTS_DIR, folder, uid, owner=box.owner, account_id=box.account_id)


def _write(box: Box, folder: str, uid: str, parsed, parts: Sequence, number: int) -> AttachmentFile:
    part = parts[number]
    payload = mime.attachment_payload(part) or b""
    names = [mime.safe_attachment_name(mime.attachment_filename(other, i)) for i, other in enumerate(parts[:number + 1])]
    name = names[number]
    if name in ("", ".", ".."):
        name = f"attachment-{number}"
    elif name in names[:number]:
        name = f"{number}-{name}"  # Two attachments of one name are two files.
    path = mime.write_attachment(_directory(box, folder, uid), name, payload)
    return AttachmentFile(
        str(path), path.name, len(payload), uid,
        Attachment(number, mime.attachment_filename(part, number), part.get_content_type(), len(payload),
                   part.get_content_disposition() == "inline", mime.attachment_content_id(part)),
        str(parsed.get("Message-ID", "") or "").strip())


# ── Many messages ──


def save_attachments(mailbox: Mailbox, folder: str, uids: Sequence[str]) -> dict[str, list[AttachmentFile]]:
    """The files attached to each of these messages, without the pictures of
    signatures. A message that could not be fetched is not in the answer."""
    saved: dict[str, list[AttachmentFile]] = {}
    try:
        with lists.provider_errors(), mailbox.session() as session:
            name = _open_to_read(session, mailbox.box, folder)
            uids = _only_uids(uids)
            sizes = _sizes(session, uids)
            if sizes is not None:
                uids = [uid for uid in uids if uid in sizes]
            for uid, raw in _many(session, uids, sizes or {}):
                parsed = email.message_from_bytes(raw)
                parts = mime.attachment_parts(parsed)
                saved[uid] = [_write(mailbox.box, name, uid, parsed, parts, item.index)
                              for item in _shown(_attachments(parsed))]
    except ExecutionError as exc:
        if not saved or exc.code not in lists.PROVIDER_FAILED:
            raise
        logger.warning("Saving attachments ended after %s of %s messages: %s", len(saved), len(uids), exc)
    return saved


def save_originals(mailbox: Mailbox, folder: str, uids: Sequence[str], *, message_limit: Optional[int] = None,
                   total_limit: Optional[int] = None) -> list[OriginalFile]:
    """The messages as the provider has them, one file each. One that does not
    exist or could not be fetched is not in the answer. With limits, nothing
    is fetched until the provider said that all of them are within those."""
    saved: list[OriginalFile] = []
    try:
        with lists.provider_errors(), mailbox.session() as session:
            name = _open_to_read(session, mailbox.box, folder)
            uids = _only_uids(uids)
            try:
                sizes = _sizes(session, uids)
            except (imaplib.IMAP4.error, OSError):
                sizes = None
            limited = message_limit is not None or total_limit is not None
            if sizes is None and limited:
                raise mail_error(ErrorCode.REFUSED_BY_PROVIDER, "Unable to verify email size safety",
                                 contract.SIZE_UNKNOWN)
            if sizes is None:
                sizes = dict.fromkeys(uids)
            if limited and None in sizes.values():
                raise mail_error(ErrorCode.REFUSED_BY_PROVIDER, "Invalid email size metadata from server",
                                 contract.SIZE_UNKNOWN)
            if limited:
                _check_sizes(sizes.values(), message_limit, total_limit)
            for uid, raw in _many(session, [uid for uid in uids if uid in sizes], sizes):
                if limited:  # The provider may send more than it said.
                    _check_sizes([*(item.size for item in saved), len(raw)], message_limit, total_limit)
                path = mime.write_attachment(_directory(mailbox.box, name, uid), f"{uuid.uuid4().hex}.eml", raw)
                saved.append(OriginalFile(str(path), uid, len(raw)))
    except BaseException as exc:
        if saved and isinstance(exc, ExecutionError) and exc.code in lists.PROVIDER_FAILED:
            logger.warning("Saving messages ended after %s of %s: %s", len(saved), len(uids), exc)
            return saved
        for item in saved:
            Path(item.path).unlink(missing_ok=True)
        raise
    return saved


def _only_uids(uids: Iterable) -> list[str]:
    return [uid for uid in dict.fromkeys(map(str, uids)) if is_uid(uid)]


def _sizes(session: ImapSession, uids: Sequence[str]) -> Optional[dict[str, Optional[int]]]:
    """How large the provider says the messages are, or None when it refuses.
    Messages that do not exist are left out."""
    found = session.try_fetch(uids, ["UID", "RFC822.SIZE"])
    if found is None:
        return None
    sizes = {str(uid): data.get(b"RFC822.SIZE") for uid, data in found.items()}
    return {uid: size if isinstance(size, int) and size >= 0 else None for uid, size in sizes.items()}


def _check_sizes(sizes: Iterable[int], message_limit: Optional[int], total_limit: Optional[int]) -> None:
    sizes = list(sizes)
    if (message_limit is not None and max(sizes, default=0) > message_limit
            or total_limit is not None and sum(sizes) > total_limit):
        raise mail_error(ErrorCode.INVALID_REQUEST, "Export too large", contract.TOO_LARGE)


def _many(session: ImapSession, uids: Sequence[str], sizes: dict) -> Iterator[tuple[str, bytes]]:
    """Whole messages, a few at a time. One of unknown size is fetched alone."""
    batches: list[list[str]] = []
    held = 0
    for uid in uids:
        size = sizes.get(uid)
        size = _BATCH_BYTES if size is None else size
        if not batches or len(batches[-1]) >= _BATCH_MESSAGES or held + size > _BATCH_BYTES:
            batches.append([])
            held = 0
        batches[-1].append(uid)
        held += size
    for batch in batches:
        found = session.try_fetch(batch, ["UID", "BODY.PEEK[]"])
        if found is None:
            logger.warning("The mail server refused to return %s messages", len(batch))
        for uid in batch:
            raw = session.message_bytes(found, uid)
            if raw:
                yield uid, raw

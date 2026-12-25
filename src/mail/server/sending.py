"""Building a message, handing it to the mail server, and what belongs to that:
the copy in Sent, the mark on the message it answers, and the old draft.

The outcome is written to the outbox before those last steps. They are part of
the same piece of work, never change the outcome, and are finished later when
Theseus is stopped between them.

Everything here blocks, and expects its caller to hold one of the mailbox's
places (see ``src/mail/interface.py``).
"""
from __future__ import annotations

import email.utils
import imaplib
import logging
import re
import smtplib
from contextlib import ExitStack
from dataclasses import replace
from datetime import datetime, timezone
from email.message import EmailMessage
from typing import Mapping, Optional

from src import email_mime
from src.email_imap import IMAPClientError, ImapSession, MailDeliveryUnknown
from src.email_limits import agent_imap_timeout_seconds, agent_smtp_timeout_seconds
from src.execution.caller import CallerKind
from src.execution.errors import ErrorCode, ExecutionError
from src.mail import contract
from src.mail.contract import MessageRef, OutgoingMessage, SavedDraft, SendResult, mail_error
from src.mail.server import accounts, changes, connections, folders, index, lists, outbox, recent
from src.mail.server.lists import Mailbox
from src.mail.server.outbox import Entry
from src.mail_attachment_paths import missing_compose_uploads, read_compose_uploads, remove_compose_uploads

logger = logging.getLogger(__name__)

_ORIGIN = "odysseus-ui"
_CANNOT_BE_ASKED = frozenset({ErrorCode.PROVIDER_UNREACHABLE, ErrorCode.TIMED_OUT, ErrorCode.NEEDS_SIGN_IN})

# Where the original of a reply may be when its folder is not known, or it was
# moved. The account's own Sent folder comes second.
_ORIGINAL_FOLDERS = ("INBOX", "Sent", "[Gmail]/Sent Mail", "Archive", "All Mail", "[Gmail]/All Mail")


# ── Building ──


def _tidy(addresses: str) -> str:
    """An address field without stray commas, which mail servers refuse."""
    return ", ".join(part.strip() for part in email_mime.clean_header_value(addresses).split(",") if part.strip())


def prepared(message: OutgoingMessage) -> tuple[OutgoingMessage, list[str]]:
    """The message with its address fields in order, and everybody it goes to.
    Raises ``bad_recipient`` when an address cannot be used, and refuses a
    message whose attachments are not there."""
    message = replace(message, to=_tidy(message.to), cc=_tidy(message.cc), bcc=_tidy(message.bcc))
    try:
        recipients = email_mime.envelope_recipients(message.to, message.cc, message.bcc)
    except ValueError as exc:
        raise mail_error(ErrorCode.INVALID_REQUEST, str(exc), contract.BAD_RECIPIENT) from exc
    if not recipients:
        raise mail_error(ErrorCode.INVALID_REQUEST, "The message has no recipient", contract.BAD_RECIPIENT)
    missing = missing_compose_uploads(message.attachments)
    if missing:
        raise mail_error(ErrorCode.INVALID_REQUEST, f"The attachment {missing[0]!r} is no longer available",
                         contract.ATTACHMENT_NOT_FOUND)
    return message, list(dict.fromkeys(recipients))


def sender_of(config: Mapping) -> str:
    return config.get("from_address") or config.get("smtp_user") or ""


def build(message: OutgoingMessage, config: Mapping, *, date: str = "", message_id: str = "", ref: str = "",
          draft: bool = False) -> EmailMessage:
    """The message as it goes out. Only a draft names the Bcc recipients."""
    built = email_mime.build_outbound(
        from_header=(config.get("display_name") or "", sender_of(config)), to=message.to, cc=message.cc,
        bcc=message.bcc if draft else "", subject=message.subject, date=date or _date(), text=message.body,
        html_body=message.body_html, attachments=read_compose_uploads(message.attachments))
    ids = {"Message-ID": message_id, "In-Reply-To": message.in_reply_to, "References": message.references}
    if message.kind and not draft:
        ids.update({
            "X-Odysseus-Origin": _ORIGIN,
            "X-Odysseus-Kind": re.sub(r"[^A-Za-z0-9_.-]", "-", message.kind)[:64],
            "X-Odysseus-Ref": re.sub(r"[^A-Za-z0-9_.:-]", "-", message.ref or ref)[:128],
        })
    for name, value in (*ids.items(), *message.headers):
        if value:
            built[name] = email_mime.clean_header_value(value)
    return built


def _date() -> str:
    return email.utils.format_datetime(datetime.now(timezone.utc))


# ── Delivering ──


def deliver(entry: Entry, held: Optional[str] = None) -> Optional[SendResult]:
    """Send a message that is due, or that its sender waits for (``held``, see
    :func:`outbox.claim`). None when it is somebody else's turn."""
    from core.account_operations import AccountBusy, account_generation_is_current, admitted_account_operation
    from src.email_calendar_settlement import StaleSettlementOwner, admitted_owner_generation

    owner = entry.owner or outbox.account_owner(entry.account_id)
    result = SendResult(entry.id, contract.FAILED, account_id=entry.account_id)
    with ExitStack() as admission:
        try:
            # Renaming or removing the user waits for this, and refuses it.
            admission.enter_context(admitted_account_operation(owner))
            generation = admitted_owner_generation(owner)
        except (AccountBusy, StaleSettlementOwner) as exc:
            if held:
                outbox.give_up(entry.id, held, str(exc))
            elif isinstance(exc, AccountBusy):
                return None
            return replace(result, error=str(exc))
        claimed_at = outbox.claim(entry, held)
        if claimed_at is None:
            return None

        def check_owner(when: str) -> None:
            if not account_generation_is_current(owner, generation):
                raise StaleSettlementOwner(f"The mail account's owner changed {when}")

        try:
            check_owner("before the message was sent")
            message, recipients = prepared(entry.message)
            config = accounts.send_config_for(owner, entry.account_id)
            date, message_id = _date(), email_mime.message_id_for(sender_of(config))
            built = build(message, config, date=date, message_id=message_id, ref=entry.id)
            result = replace(
                result, recipients=tuple(recipients), account_id=config.get("account_id") or entry.account_id,
                account_name=config.get("account_name") or "", from_address=sender_of(config), message_id=message_id)
            outbox.note_identity(entry, claimed_at, message_id, date)
            check_owner("before the message was sent")
            refused = _hand_over(entry, config, recipients, built.as_string())
        except Exception as exc:
            result = replace(result, status=contract.FAILED, error=_reason(exc))
            if isinstance(exc, MailDeliveryUnknown):
                result = replace(result, status=contract.UNKNOWN, error=contract.UNKNOWN_DELIVERY)
            logger.error("Email %s was %s: %s", entry.id,
                         "perhaps not sent" if result.status == contract.UNKNOWN else "not sent", result.error)
            outbox.finish(entry.id, claimed_at, result)
            return result
        result = replace(result, status=contract.SENT, refused=tuple(refused), error=_refused_text(refused))
        logger.info("Email %s was sent from account %s", entry.id, result.account_id or "default")
        # Before the slower steps, so that ending there leaves no doubt.
        _record_sent(entry, claimed_at, result, filed=False)
        if account_generation_is_current(owner, generation):
            result = _file(replace(entry, message=message), owner, result, built.as_bytes())
        remove_compose_uploads(message.attachments)
        _record_sent(entry, claimed_at, result, filed=True)
        return result


def _record_sent(entry: Entry, claimed_at: str, result: SendResult, filed: bool) -> None:
    """Never raises: the message has been sent. A row that could not be
    written is taken for an interrupted send later, and not sent again."""
    try:
        outbox.finish(entry.id, claimed_at, result, filed=filed)
    except outbox.DatabaseError as exc:
        logger.error("Email %s was sent, but that could not be saved: %s", entry.id, exc)


def file_again(entry: Entry) -> None:
    """Finish the steps after delivery for a process that ended there."""
    from core.account_operations import AccountBusy, admitted_account_operation
    from src.email_calendar_settlement import StaleSettlementOwner, admitted_owner_generation

    owner = entry.owner or outbox.account_owner(entry.account_id)
    try:
        with admitted_account_operation(owner):
            admitted_owner_generation(owner)
            claimed_at = outbox.claim_filing(entry)
            if claimed_at is None:
                return
            result = entry.answer()
            try:
                config = accounts.config_for(owner, result.account_id)
                built = build(entry.message, config, date=entry.date, message_id=entry.message_id, ref=entry.id)
                result = _file(entry, owner, result, built.as_bytes(), again=True)
            except Exception as exc:
                logger.warning("The copy of sent email %s could not be kept: %s", entry.id, _reason(exc))
            remove_compose_uploads(entry.message.attachments)
            outbox.finish(entry.id, claimed_at, result)
    except (AccountBusy, StaleSettlementOwner):
        pass


def _hand_over(entry: Entry, config: Mapping, recipients: list[str], text: str) -> dict:
    """Returns the recipients that the server refused, when it took others."""
    timeout = agent_smtp_timeout_seconds() if entry.written_by == CallerKind.AGENT.value else None
    with connections.open_smtp(config, timeout) as smtp:
        return smtp.sendmail(sender_of(config), recipients, text) or {}


def _reason(exc: Exception) -> str:
    if isinstance(exc, ExecutionError):
        return exc.message
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        return _refused_text(exc.recipients)
    return str(exc) or type(exc).__name__


def _refused_text(refused: Mapping) -> str:
    """The server's own reason for each address."""
    return "; ".join(
        f"The mail server refused {address}: {code} {text.decode('utf-8', 'replace') if isinstance(text, bytes) else text}"
        for address, (code, text) in refused.items())


# ── After delivery ──


def _file(entry: Entry, owner: str, result: SendResult, raw: bytes, again: bool = False) -> SendResult:
    """Keep a copy, mark the original and remove the draft. Never raises: the
    message has been sent."""
    message = entry.message
    if message.save_copy and not again:
        _remember_recipients(owner, message)
    if not (message.save_copy or message.answers or message.draft_uid):
        return result
    try:
        timeout = agent_imap_timeout_seconds() if entry.written_by == CallerKind.AGENT.value else None
        mailbox = Mailbox.find(owner, result.account_id, timeout)
        if not accounts.config_for(owner, result.account_id).get("imap_host"):
            return result  # An account that only sends.
    except Exception as exc:
        logger.warning("Sent email %s: its mailbox was not found: %s", entry.id, _reason(exc))
        return result
    kept = False
    if message.save_copy:
        try:
            folder, uid, kept = _keep_copy(mailbox, raw, result.message_id, again)
            result = replace(result, sent_folder=folder, sent_uid=uid)
        except Exception as exc:
            logger.warning("Sent email %s: no copy was kept in Sent: %s", entry.id, _reason(exc))
    if message.answers:
        result = replace(result, answered=_mark_answered(mailbox, message, result.sent_folder))
    if message.draft_uid and message.draft_folder and kept:
        _remove_draft(mailbox, message.draft_folder, message.draft_uid)
    return result


def _remember_recipients(owner: str, message: OutgoingMessage) -> None:
    """For the suggestions of the compose window."""
    try:
        from src.contact_usage import record_recipients

        record_recipients(owner, message.to, message.cc, message.bcc)
    except Exception as exc:
        logger.warning("The recipients of a sent email were not remembered: %s", exc)


def _keep_copy(mailbox: Mailbox, raw: bytes, message_id: str, again: bool) -> tuple[str, Optional[str], bool]:
    """``(folder, UID, whether it is there)`` of the copy in Sent."""
    with mailbox.session() as session:
        folder = folders.match(folders.listing(session), "", "sent") or folders.configured("sent")
        uid = _find_by_message_id(session, folder, message_id) if again else None
        if uid:
            return folder, uid, True
        try:
            uid = session.append_message(folder, raw, flags=(contract.SEEN,))
        except IMAPClientError as exc:
            if isinstance(exc, imaplib.IMAP4.abort):
                raise
            logger.warning("The mail server refused a copy in %s: %s", folder, exc)
            return folder, None, False
        uid = uid or _find_by_message_id(session, folder, message_id)
    try:
        _show_copy(mailbox.box, folders.saved_name(folder), uid, raw)
    except Exception as exc:
        logger.warning("The list of sent mail was not updated: %s", exc)
    return folder, uid, True


def _show_copy(box: index.Box, folder: str, uid: Optional[str], raw: bytes) -> None:
    """Put the copy in the saved rows (#86). A folder that was never listed is
    left alone, or it would seem to hold only this message."""
    with recent.changing(box.account):
        if uid and index.uids(box, folder):
            index.save(box, [lists.from_header(box, folder, str(uid), raw, contract.SEEN, len(raw))])


def _find_by_message_id(session: ImapSession, folder: str, message_id: str) -> Optional[str]:
    """For servers that do not report the UID of a message they stored."""
    if session.try_select(folder, readonly=True) is None:
        return None
    found = session.try_search(["HEADER", "Message-ID", message_id])
    return str(found[-1]) if found else None


def _mark_answered(mailbox: Mailbox, message: OutgoingMessage, sent_folder: Optional[str]) -> bool:
    """Mark the message that was replied to, so that it leaves the "undone"
    filters. Returns whether that was the one the caller named by its UID."""
    ref = message.answers
    places = [(ref, message.answers_folder)] if ref.uid else []
    if ref.message_id:
        by_id = MessageRef(message_id=ref.message_id)
        first, *others = _ORIGINAL_FOLDERS
        places += [(by_id, folder) for folder in dict.fromkeys((first, sent_folder or "", *others)) if folder]
    for place, folder in places:
        try:
            if changes.set_flag(mailbox, [place], folder, contract.ANSWERED, True).done:
                return place is ref
        except ExecutionError as exc:
            if exc.detail == contract.FOLDER_MISSING:
                continue
            logger.warning("The original of a reply was not looked for in %s: %s", folder, exc.message)
            if exc.code in _CANNOT_BE_ASKED:
                break
        except Exception as exc:
            logger.warning("The original of a reply was not looked for in %s: %s", folder, exc)
            break
    else:
        if places:
            logger.warning("The message that was replied to was not marked as answered")
    return False


# ── Drafts ──


def save_draft(mailbox: Mailbox, message: OutgoingMessage) -> SavedDraft:
    """Store the message in Drafts. The draft it replaces is removed only once
    the new one is there."""
    config = accounts.config_for(mailbox.owner, mailbox.box.account_id or None)
    raw = build(message, config, draft=True).as_bytes()
    with lists.provider_errors(), mailbox.session() as session:
        folder = folders.match(folders.listing(session), "", "drafts") or folders.configured("drafts")
        uid = session.append_message(folder, raw, flags=("\\Draft",))
    if message.draft_uid and message.draft_folder and message.draft_uid != uid:
        _remove_draft(mailbox, message.draft_folder, message.draft_uid)
    return SavedDraft(folder, uid)


def _remove_draft(mailbox: Mailbox, folder: str, uid: str) -> None:
    try:
        removed = changes.delete(mailbox, contract.refs([uid]), folder, True).done
        problem = "" if removed else "it was not deleted"
    except Exception as exc:
        problem = _reason(exc)
    if problem:
        logger.warning("An old draft in %s was not removed: %s", folder, problem)

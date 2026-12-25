"""Finding newsletters, and how to unsubscribe from them (RFC 2369).

Everything here blocks, and expects its caller to hold one of the mailbox's
places (see ``src/mail/interface.py``).
"""
from __future__ import annotations

import email
import email.utils
import re
from dataclasses import replace
from typing import Iterable, Mapping, Optional
from urllib.parse import parse_qs, unquote, urlparse

from src.email_imap_search import quote
from src.email_mime import decode_header
from src.execution.errors import ErrorCode
from src.mail import contract
from src.mail.contract import MessageRef, UnsubscribeMethod, UnsubscribeOffer, UnsubscribeScan, mail_error
from src.mail.server import folders, lists, messages, recent
from src.mail.server.index import Box
from src.mail.server.lists import Mailbox

_HEADERS_PER_FETCH = 100
_REASONS_SHOWN = 5
_SUBJECT_MAX_CHARS, _BODY_MAX_CHARS = 200, 1000
_PROMOTION = re.compile(r"\b(unsubscribe|newsletter|sale|discount|offer|promo|limited time)\b")


def methods(header: Optional[str]) -> tuple[UnsubscribeMethod, ...]:
    """The ways a List-Unsubscribe header offers, each once."""
    raw = str(header or "").strip()
    found: dict[str, UnsubscribeMethod] = {}
    for part in re.findall(r"<([^>]+)>", raw) or raw.split(","):
        target = part.strip().strip("<>").strip()
        parsed = urlparse(target)
        if target.lower() in found:
            continue
        if parsed.scheme.lower() in ("http", "https"):
            found[target.lower()] = UnsubscribeMethod("url", target)
        elif parsed.scheme.lower() == "mailto":
            address = unquote(parsed.path or "").strip()
            if address and "\r" not in address and "\n" not in address:
                asked = parse_qs(parsed.query or "", keep_blank_values=True)
                subject, body = (unquote((asked.get(key) or [""])[0]) for key in ("subject", "body"))
                found[target.lower()] = UnsubscribeMethod(
                    "mailto", address,
                    (re.sub(r"[\r\n]+", " ", subject).strip() or "unsubscribe")[:_SUBJECT_MAX_CHARS],
                    (re.sub(r"[\r\n]+", "\n", body).strip() or "unsubscribe")[:_BODY_MAX_CHARS])
    return tuple(found.values())


def _offer(box: Box, folder: str, uid: str, header: bytes, spam_reason: Optional[str] = None) -> Optional[UnsubscribeOffer]:
    """The offer of one message; None when its headers have none.
    ``spam_reason`` is set when the message was judged to be spam."""
    parsed = email.message_from_bytes(header)
    ways = methods(parsed.get("List-Unsubscribe"))
    if not ways:
        return None
    message = lists.from_parsed(box, folder, uid, parsed)
    list_id = decode_header(parsed.get("List-Id", ""))
    precedence = str(parsed.get("Precedence") or "").strip().lower()
    automatic = str(parsed.get("Auto-Submitted") or "").strip().lower()
    signs = [
        (True, 45, "has unsubscribe header"),
        (list_id, 20, "mailing-list header"),
        (precedence in {"bulk", "junk", "list"}, 20, f"precedence={precedence}"),
        (automatic and automatic != "no", 10, f"auto-submitted={automatic}"),
        (spam_reason is not None, 35, spam_reason or "previously classified as spam"),
        (_PROMOTION.search(message.subject.lower()), 10, "promotional subject"),
    ]
    signs = [(points, reason) for applies, points, reason in signs if applies]
    return UnsubscribeOffer(
        message, list_id, ways, min(sum(points for points, _reason in signs), 100),
        tuple(reason for _points, reason in signs)[:_REASONS_SHOWN], (uid,))


def _headers(session, uids: list[str]) -> Iterable[tuple[str, bytes]]:
    for start in range(0, len(uids), _HEADERS_PER_FETCH):
        found = lists.fetch_each(session, uids[start:start + _HEADERS_PER_FETCH], ["UID", "RFC822.HEADER"])
        for uid, data in found.items():
            yield str(uid), data.get(b"RFC822.HEADER") or data.get(b"BODY[HEADER]") or b""


def scan(mailbox: Mailbox, folder: str, limit: int, max_scan: int, spam: Mapping[str, str]) -> UnsubscribeScan:
    """The senders in the newest ``max_scan`` messages that can be
    unsubscribed from. ``spam`` maps the UID or the Message-ID of messages
    that were judged to be spam to the reason."""
    found: list[UnsubscribeOffer] = []
    with lists.provider_errors(), mailbox.session() as session:
        name = lists.open_folder(session, mailbox.box, folders.saved_name(folder), recent.epoch())[0]
        uids = sorted(lists.found_uids(session.try_search("ALL")), key=int, reverse=True)[:max_scan]
        for uid, header in _headers(session, uids):
            offer = _offer(mailbox.box, name, uid, header)
            if offer is not None:
                reason = spam.get(uid, spam.get(offer.message.message_id))
                found.append(offer if reason is None else _offer(mailbox.box, name, uid, header, reason))
    senders = _once_per_sender(found)
    return UnsubscribeScan(tuple(senders[:limit]), len(senders), len(found), len(uids), bool(uids) and len(uids) >= max_scan)


def _once_per_sender(offers: Iterable[UnsubscribeOffer]) -> list[UnsubscribeOffer]:
    """The best offer of each sender, with the UIDs of all of them. The links
    of a newsletter often differ from message to message, so the sender is
    what tells offers apart."""
    best: dict[tuple, UnsubscribeOffer] = {}
    for offer in offers:
        method = offer.recommended
        key = ((offer.message.from_address.lower(),) if offer.message.from_address else
               (offer.list_id.lower(), method.kind, method.target.lower()))
        seen = best.get(key)
        uids = (*seen.uids, *offer.uids) if seen else offer.uids
        best[key] = replace(offer if seen is None or offer.score > seen.score else seen, uids=uids)
    return sorted(best.values(), key=lambda offer: (offer.score, len(offer.uids), int(offer.message.uid)), reverse=True)


def of_message(mailbox: Mailbox, ref: MessageRef, folder: str) -> Optional[UnsubscribeOffer]:
    """How to unsubscribe from one message; None when it does not say."""
    with lists.provider_errors(), mailbox.session() as session:
        name = lists.open_folder(session, mailbox.box, folders.saved_name(folder), recent.epoch())[0]
        uid = messages.locate(session, name, ref)
        header = dict(_headers(session, [uid])).get(uid)
    if header is None:
        raise mail_error(ErrorCode.INVALID_REQUEST, f"Email UID {uid} not found in {name}", contract.MESSAGE_NOT_FOUND)
    return _offer(mailbox.box, name, uid, header)


def of_sender(mailbox: Mailbox, sender: str, folder: str) -> list[str]:
    """The UIDs of all messages from ``sender`` that can be unsubscribed
    from. A personal message from the same address is not one of them."""
    address = (email.utils.parseaddr(sender)[1] or sender).strip().lower()
    if not address:
        return []
    with lists.provider_errors(), mailbox.session() as session:
        name = lists.open_folder(session, mailbox.box, folders.saved_name(folder), recent.epoch())[0]
        uids = lists.found_uids(session.search_terms(
            [address], keys=("FROM",), ascii_criteria=lambda terms: f"FROM {quote(terms[0])}"))
        offers = [_offer(mailbox.box, name, uid, header) for uid, header in _headers(session, uids)]
    return [offer.message.uid for offer in offers if offer and offer.message.from_address.lower() == address]

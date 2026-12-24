"""Finding a person's address in the mail that was sent to and by them."""
from __future__ import annotations

import email
import logging

from src.email_mime import address_pairs, decode_addresses
from src.execution.errors import ExecutionError
from src.mail.contract import Contact
from src.mail.server import folders, lists, recent
from src.mail.server.lists import Mailbox

logger = logging.getLogger(__name__)

_NEWEST = 200  # messages looked through in each folder
_ENOUGH = 10


def find(mailbox: Mailbox, name: str) -> list[Contact]:
    """People whose name and address together hold every word of ``name``, in
    any order: "john smith" finds ``"Smith, John" <john@corp.example>``. Those
    the user wrote to come first, the most recent before the others."""
    words = name.lower().replace(",", " ").split()
    if not words:
        return []
    found: dict[str, Contact] = {}
    with lists.provider_errors(), mailbox.session() as session:
        listed = folders.listing(session)
        sent, drafts = (folders.match(listed, "", role) for role in ("sent", "drafts"))
        for folder in dict.fromkeys(filter(None, (sent, "INBOX", drafts))):
            try:
                for header in _newest_headers(session, mailbox, folder):
                    parsed = email.message_from_bytes(header)
                    fields = [decode_addresses(value) for key in ("From", "To", "Cc")
                              for value in parsed.get_all(key, [])]
                    for display, address in address_pairs(*fields):
                        display = " ".join(display.split())
                        text = f"{display} {address}".lower()
                        if "@" in address and all(word in text for word in words):
                            found.setdefault(address.lower(), Contact(display or address, address.lower()))
            except ExecutionError as exc:
                # A folder that is missing or cannot be read hides only itself.
                logger.warning("Contacts were not looked up in %s: %s", folder, exc)
            if len(found) >= _ENOUGH:
                break
    return list(found.values())[:_ENOUGH]


def _newest_headers(session, mailbox: Mailbox, folder: str) -> list[bytes]:
    lists.open_folder(session, mailbox.box, folder, recent.epoch())
    uids = lists.found_uids(session.try_search("ALL"))[-_NEWEST:]
    if not uids:
        return []
    answer = lists.fetch_each(session, uids, ["BODY.PEEK[HEADER.FIELDS (FROM TO CC)]"])
    headers = (session.section_bytes(answer, uid) for uid in reversed(uids))
    return [header for header in headers if header]

"""Collected recipients and ranked compose autocomplete.

The mail send paths record every recipient an owner sends to in the
``contact_usage`` table (one row per owner and address, with a send count and
the last time it was used). Compose autocomplete merges those rows with the
address-book entries the caller may see and ranks them:

1. the query is exactly one of the contact's addresses;
2. the query is a prefix of the name, of a word in the name, of an address,
   or of a word in an address's local part (``john.smith`` has ``smith``);
3. the query appears anywhere in the name or an address.

Within a tier, contacts the owner sends to often and recently come first
(a frecency score: send count, halved for every ``_FRECENCY_HALF_LIFE_DAYS``
since the last send), then by name. Text is compared after Unicode NFKD
normalisation with combining marks removed, casefolded, so ``jose`` finds
``José``.

Recording never raises: a failure is logged and the send carries on.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from datetime import datetime, timezone
from typing import Dict, Iterable, List, Optional

from src.email_mime import address_pairs
from src.owner_identity import effective_storage_owner

logger = logging.getLogger(__name__)

# Ranking shape, not a limit: how fast an old send stops counting.
_FRECENCY_HALF_LIFE_DAYS = 30.0
# RFC 5321 caps a forward path at 256 octets; anything longer is not an address.
_MAX_ADDRESS_LENGTH = 320
_LOCAL_PART_SPLIT = re.compile(r"[._+\-]+")


def recipient_owner(owner: Optional[str]) -> Optional[str]:
    """The ``contact_usage`` bucket for an owner, or None when there is none.

    Shares the storage-owner rule of the rest of the app: sentinel callers
    (internal tools, ``api``) get no bucket, and auth-off single-user mode
    uses the reserved local owner on both the send and the read side.
    """
    return effective_storage_owner(owner)


def normalize_text(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", str(value or ""))
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return stripped.casefold().strip()


def _clean_address(addr: str) -> str:
    addr = str(addr or "").strip().strip("<>").strip()
    if not addr or "@" not in addr or len(addr) > _MAX_ADDRESS_LENGTH:
        return ""
    if any(ch.isspace() for ch in addr):
        return ""
    return addr.lower()


def record_recipients(owner: Optional[str], *header_fields: str, now: Optional[datetime] = None) -> int:
    """Count one send to every address in the To/Cc/Bcc ``header_fields``.

    Returns the number of addresses recorded. Never raises.
    """
    try:
        bucket = recipient_owner(owner)
        if not bucket:
            return 0
        seen: Dict[str, str] = {}
        for name, addr in address_pairs(*header_fields):
            clean = _clean_address(addr)
            if not clean:
                continue
            name = (name or "").strip()
            if clean not in seen or (name and not seen[clean]):
                seen[clean] = name
        if not seen:
            return 0
        when = now or datetime.now(timezone.utc).replace(tzinfo=None)
        from sqlalchemy import text
        from core.database import SessionLocal

        db = SessionLocal()
        try:
            for addr, name in seen.items():
                db.execute(
                    text(
                        "INSERT INTO contact_usage (owner, address, display_name, send_count, last_used) "
                        "VALUES (:owner, :address, :name, 1, :when) "
                        "ON CONFLICT (owner, address) DO UPDATE SET "
                        "send_count = contact_usage.send_count + 1, "
                        "last_used = excluded.last_used, "
                        "display_name = CASE WHEN excluded.display_name != '' "
                        "THEN excluded.display_name ELSE contact_usage.display_name END"
                    ),
                    {"owner": bucket, "address": addr, "name": name, "when": when},
                )
            db.commit()
        finally:
            db.close()
        return len(seen)
    except Exception as exc:
        logger.warning("Could not record sent-mail recipients: %s", exc)
        return 0


def load_recipients(owner: Optional[str]) -> List[Dict]:
    """The owner's collected recipients. Another owner's rows are never read."""
    bucket = recipient_owner(owner)
    if not bucket:
        return []
    try:
        from core.database import ContactUsage, SessionLocal

        db = SessionLocal()
        try:
            rows = db.query(ContactUsage).filter(ContactUsage.owner == bucket).all()
            return [
                {
                    "address": r.address,
                    "display_name": r.display_name or "",
                    "send_count": int(r.send_count or 0),
                    "last_used": r.last_used,
                }
                for r in rows
            ]
        finally:
            db.close()
    except Exception as exc:
        logger.warning("Could not read collected recipients: %s", exc)
        return []


def frecency(send_count: int, last_used: Optional[datetime], now: datetime) -> float:
    if not send_count:
        return 0.0
    if not last_used:
        return float(send_count)
    age_days = max(0.0, (now - last_used).total_seconds() / 86400.0)
    return float(send_count) * 0.5 ** (age_days / _FRECENCY_HALF_LIFE_DAYS)


def _match_tier(query: str, name: str, emails: Iterable[str]) -> Optional[int]:
    name_n = normalize_text(name)
    emails_n = [normalize_text(e) for e in emails if e]
    if query in emails_n:
        return 0
    if name_n.startswith(query) or any(w.startswith(query) for w in name_n.split()):
        return 1
    for em in emails_n:
        if em.startswith(query):
            return 1
        local = em.split("@", 1)[0]
        if any(part.startswith(query) for part in _LOCAL_PART_SPLIT.split(local) if part):
            return 1
    if query in name_n or any(query in em for em in emails_n):
        return 2
    return None


def rank_suggestions(
    query: str,
    book: Iterable[Dict],
    collected: Iterable[Dict],
    limit: int,
    now: Optional[datetime] = None,
) -> List[Dict]:
    """Merge address-book contacts and collected recipients, best first.

    Each result keeps the address-book shape (``uid``, ``name``, ``emails``,
    ``phones``, ``address``) and adds ``source`` (``"contacts"`` or
    ``"collected"``) and ``collected`` (True for a collected-only address).
    A collected address that is also on a visible contact is folded into that
    contact, lending it its frecency.
    """
    q = normalize_text(query)
    if not q or limit <= 0:
        return []
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    usage = {
        str(r.get("address") or "").lower(): r
        for r in collected
        if r.get("address")
    }
    scored = []
    book_addresses = set()
    for contact in book:
        emails = [str(e or "") for e in (contact.get("emails") or [])]
        book_addresses.update(e.strip().lower() for e in emails if e)
        tier = _match_tier(q, contact.get("name") or "", emails)
        if tier is None:
            continue
        score = max(
            (frecency(usage[e.strip().lower()]["send_count"], usage[e.strip().lower()]["last_used"], now)
             for e in emails if e.strip().lower() in usage),
            default=0.0,
        )
        out = dict(contact)
        out["source"] = "contacts"
        out["collected"] = False
        scored.append((tier, -score, normalize_text(out.get("name") or ""), out))
    for addr, row in usage.items():
        if addr in book_addresses:
            continue
        name = row.get("display_name") or ""
        tier = _match_tier(q, name, [addr])
        if tier is None:
            continue
        out = {
            "uid": f"collected:{addr}",
            "name": name or addr.split("@", 1)[0],
            "emails": [addr],
            "phones": [],
            "address": "",
            "source": "collected",
            "collected": True,
        }
        score = frecency(row.get("send_count") or 0, row.get("last_used"), now)
        scored.append((tier, -score, normalize_text(out["name"]), out))
    scored.sort(key=lambda item: (item[0], item[1], item[2], (item[3].get("emails") or [""])[0]))
    return [item[3] for item in scored[:limit]]

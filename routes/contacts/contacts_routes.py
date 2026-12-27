"""
contacts_routes.py

CardDAV contacts integration. Reads from local Radicale, supports
search and adding new contacts.
"""

import asyncio
import re
import logging
import threading
import uuid
import json
import csv
import io
import os
import inspect
import httpx
from pathlib import Path
from datetime import datetime
from urllib.parse import urljoin, urlparse, urlunparse

from core.log_safety import redact_url
from fastapi import APIRouter, Query, Depends, Request, Response, HTTPException
from typing import List, Dict, Optional

from core.middleware import require_admin
from src.agent_runtime.authority import person_only
from src.auth_helpers import effective_user, require_user
from src.url_safety import check_outbound_url

logger = logging.getLogger(__name__)

from src.constants import DATA_DIR as _DATA_DIR, SETTINGS_FILE as _SETTINGS_FILE, CONTACTS_FILE as _CONTACTS_FILE
DATA_DIR = Path(_DATA_DIR)
SETTINGS_FILE = Path(_SETTINGS_FILE)
LOCAL_CONTACTS_FILE = Path(_CONTACTS_FILE)


# CardDAV timeouts, cache lifetimes and the autocomplete size are settings
# (src/settings.py, docs/theseus/CONFIGURATION.md). Each reader clamps the
# stored value to the same range PUT /api/settings enforces and falls back to
# the default when settings.json cannot be read.
_AUTOCOMPLETE_LIMIT_MAX = 100


def _contacts_setting_number(key: str, lo: float, hi: float, *, integer: bool = True):
    from src.settings import DEFAULT_SETTINGS, get_setting
    default = DEFAULT_SETTINGS[key]
    try:
        value = float(get_setting(key, default))
    except Exception:
        value = float(default)
    if value != value:  # NaN
        value = float(default)
    value = max(lo, min(value, hi))
    return int(value) if integer else value


def _carddav_timeout_seconds() -> int:
    return _contacts_setting_number("carddav_timeout_seconds", 1, 600)


def _carddav_discovery_timeout_seconds() -> int:
    return _contacts_setting_number("carddav_discovery_timeout_seconds", 1, 600)


def _carddav_fetch_timeout() -> httpx.Timeout:
    """Timeout for the address-book read that backs compose autocomplete."""
    read = _contacts_setting_number("carddav_read_timeout_seconds", 0.5, 600.0, integer=False)
    connect = _contacts_setting_number("carddav_connect_timeout_seconds", 0.5, 600.0, integer=False)
    return httpx.Timeout(read, connect=connect)


def _contact_cache_ttl_seconds() -> int:
    return _contacts_setting_number("contacts_cache_ttl_seconds", 0, 86400)


def _contact_failure_backoff_seconds() -> int:
    return _contacts_setting_number("contacts_failure_backoff_seconds", 0, 86400)


def _autocomplete_limit(requested: Optional[int] = None) -> int:
    if requested is not None:
        try:
            return max(1, min(int(requested), _AUTOCOMPLETE_LIMIT_MAX))
        except (TypeError, ValueError):
            pass
    return _contacts_setting_number("contacts_autocomplete_limit", 1, _AUTOCOMPLETE_LIMIT_MAX)


def _shared_book_for_users() -> bool:
    from src.flag_values import TRUTHY_VALUES
    from src.settings import get_setting
    try:
        value = get_setting("contacts_shared_book_for_users", False)
    except Exception:
        return False
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in TRUTHY_VALUES


def _load_settings():
    from core.optional_json import read_optional_json
    return read_optional_json(SETTINGS_FILE, store="settings")


def _save_settings(settings):
    from core.optional_json import write_optional_json
    write_optional_json(SETTINGS_FILE, settings, store="settings", indent=2)


def _get_carddav_config():
    import os
    settings = _load_settings()
    password = settings.get("carddav_password", os.environ.get("CARDDAV_PASSWORD", ""))
    if password and "carddav_password" in settings:
        from src.secret_storage import decrypt
        password = decrypt(password)
    return {
        "url": settings.get("carddav_url", os.environ.get("CARDDAV_URL", "")),
        "username": settings.get("carddav_username", os.environ.get("CARDDAV_USERNAME", "")),
        "password": password,
    }


def _carddav_configured(cfg: Optional[Dict] = None) -> bool:
    cfg = cfg or _get_carddav_config()
    return bool((cfg.get("url") or "").strip())


def _validate_carddav_url(url: str) -> str:
    cleaned = (url if isinstance(url, str) else "").strip().rstrip("/")
    ok, reason = check_outbound_url(
        cleaned,
        block_private=os.getenv("CARDDAV_BLOCK_PRIVATE_IPS", "false").lower() == "true",
    )
    if not ok:
        raise ValueError(f"Rejected CardDAV URL: {reason}")
    return cleaned


def _carddav_base_url(cfg: Dict) -> str:
    return _validate_carddav_url(cfg.get("url") or "")


def _normalize_contact(contact: Dict) -> Dict:
    emails = []
    for e in contact.get("emails") or ([] if not contact.get("email") else [contact.get("email")]):
        e = str(e or "").strip()
        if e and e not in emails:
            emails.append(e)
    phones = []
    for p in contact.get("phones") or ([] if not contact.get("phone") else [contact.get("phone")]):
        p = str(p or "").strip()
        if p and p not in phones:
            phones.append(p)
    name = str(contact.get("name") or "").strip()
    if not name and emails:
        name = emails[0].split("@")[0]
    address = str(contact.get("address") or "").strip()
    out = {
        "uid": str(contact.get("uid") or uuid.uuid4()),
        "name": name,
        "emails": emails,
        "phones": phones,
        "address": address,
    }
    owner = str(contact.get("owner") or "").strip()
    if owner:
        out["owner"] = owner
    return out


def _contact_visible_to_owner(contact: Dict, owner: Optional[str]) -> bool:
    owner = str(owner or "").strip()
    row_owner = str(contact.get("owner") or "").strip()
    if owner:
        if row_owner:
            return row_owner == owner
        return not owner.startswith("sft_")
    return True


def _load_local_contacts(owner: Optional[str] = None) -> List[Dict]:
    try:
        if not LOCAL_CONTACTS_FILE.exists():
            return []
        data = json.loads(LOCAL_CONTACTS_FILE.read_text(encoding="utf-8"))
        rows = data.get("contacts", data) if isinstance(data, dict) else data
        contacts = [_normalize_contact(c) for c in (rows or []) if isinstance(c, dict)]
        return [c for c in contacts if _contact_visible_to_owner(c, owner)]
    except Exception as e:
        logger.error(f"Failed to load local contacts: {e}")
        return []


def _save_local_contacts(contacts: List[Dict]) -> None:
    from core.atomic_io import atomic_write_json
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    atomic_write_json(str(LOCAL_CONTACTS_FILE), {"contacts": [_normalize_contact(c) for c in contacts]}, indent=2)
    _contact_cache["contacts"] = [_normalize_contact(c) for c in contacts]
    _contact_cache["by_owner"] = {}
    _contact_cache["fetched_at"] = datetime.utcnow()
    _contact_cache["failed_at"] = None


# ── vCard parsing ──

def _vunesc(value: str) -> str:
    """Reverse _vesc() — turn escaped vCard text back into the raw value.
    Order matters: handle \\n/\\, /\\; first, backslash-unescape last."""
    if not value:
        return value
    out = []
    i = 0
    while i < len(value):
        ch = value[i]
        if ch == "\\" and i + 1 < len(value):
            nxt = value[i + 1]
            if nxt in ("n", "N"):
                out.append("\n")
            elif nxt in (",", ";", "\\"):
                out.append(nxt)
            else:
                out.append(nxt)
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _parse_vcards(text: str) -> List[Dict]:
    """Parse a stream of vCards into dicts with name, email, phone."""
    # Unfold RFC 6350 3.2 line folding first: a CRLF/LF followed by a single
    # space or tab is a continuation of the previous logical line. Real
    # CardDAV servers (Radicale, iCloud, Apple/Google) fold long EMAIL / FN /
    # PHOTO lines, and splitting on raw newlines without unfolding dropped the
    # continuation (e.g. "...@example\n .com" lost the ".com"), truncating the
    # email/name.
    text = re.sub(r"\r\n[ \t]", "", text or "")
    text = re.sub(r"\n[ \t]", "", text)
    contacts = []
    for block in re.split(r"BEGIN:VCARD", text):
        if not block.strip():
            continue
        contact = {"name": "", "emails": [], "phones": [], "uid": "", "address": ""}
        for line in block.split("\n"):
            line = line.strip()
            # Strip an optional RFC 6350 group prefix (e.g. "item1.EMAIL;...")
            # that Apple Contacts / iCloud / many CardDAV servers emit by
            # default — without this the property-name checks below miss those
            # lines and silently drop the email / phone. The group token only
            # precedes the property name, so it is safe to strip for matching
            # and value extraction, and a no-op for non-grouped lines.
            name_part = re.sub(r"^[A-Za-z0-9-]+\.", "", line, count=1)
            if name_part.startswith("FN:") or name_part.startswith("FN;"):
                contact["name"] = _vunesc(name_part.split(":", 1)[1]) if ":" in name_part else ""
            elif name_part.startswith("EMAIL"):
                # Handle EMAIL:foo@bar OR EMAIL;TYPE=...:foo@bar OR EMAIL;PREF=1:foo@bar
                if ":" in name_part:
                    email_addr = _vunesc(name_part.split(":", 1)[1])
                    if email_addr and email_addr not in contact["emails"]:
                        contact["emails"].append(email_addr)
            elif name_part.startswith("TEL"):
                if ":" in name_part:
                    phone = _vunesc(name_part.split(":", 1)[1])
                    if phone and phone not in contact["phones"]:
                        contact["phones"].append(phone)
            elif name_part.startswith("ADR"):
                # vCard ADR is 7 semicolon-separated components:
                # post-office-box;extended-address;street;locality;region;postal-code;country.
                # Recover a human-readable string by joining non-empty
                # components with ", ".
                if ":" in name_part:
                    raw = name_part.split(":", 1)[1]
                    parts = [_vunesc(p).strip() for p in raw.split(";")]
                    contact["address"] = ", ".join(p for p in parts if p)
            elif name_part.startswith("UID:"):
                contact["uid"] = _vunesc(name_part[4:])
        if contact["name"] or contact["emails"]:
            contacts.append(contact)
    return contacts


def _vesc(value: str) -> str:
    """Escape a vCard property VALUE per RFC 6350 §3.4: backslash, comma,
    semicolon, and newlines. Without this, a name like 'Sekisui House,Ltd'
    or any value containing a newline produces a malformed vCard (broken
    N/FN fields) or could inject arbitrary properties."""
    return (
        (value or "")
        .replace("\\", "\\\\")
        .replace("\n", "\\n")
        .replace("\r", "")
        .replace(",", "\\,")
        .replace(";", "\\;")
    )


def _build_vcard(name: str, email: str, uid: Optional[str] = None,
                 emails: Optional[List[str]] = None,
                 phones: Optional[List[str]] = None,
                 address: Optional[str] = None) -> str:
    """Build a vCard. Accepts either a single `email` (legacy callers) or
    full `emails`/`phones` lists (edit path). The first email is marked
    PREF=1. All values are RFC-6350-escaped."""
    if not uid:
        uid = str(uuid.uuid4())
    # Normalize email lists — `email` arg is a convenience for single-email
    # creation; `emails` (if given) is authoritative.
    email_list = [e.strip() for e in (emails if emails is not None else ([email] if email else [])) if e and e.strip()]
    phone_list = [p.strip() for p in (phones or []) if p and p.strip()]
    # Try to split name into first/last
    parts = name.strip().split()
    if len(parts) >= 2:
        first = parts[0]
        last = " ".join(parts[1:])
    else:
        first = name
        last = ""
    # N field is structured (5 components separated by ';') — escape each
    # component individually so a comma in the name doesn't split it.
    n_field = f"{_vesc(last)};{_vesc(first)};;;"
    lines = [
        "BEGIN:VCARD",
        "VERSION:4.0",
        f"UID:{_vesc(uid)}",
        f"FN:{_vesc(name)}",
        f"N:{n_field}",
    ]
    for i, em in enumerate(email_list):
        # First email is the preferred one.
        lines.append(f"EMAIL;PREF=1:{_vesc(em)}" if i == 0 else f"EMAIL:{_vesc(em)}")
    for ph in phone_list:
        lines.append(f"TEL:{_vesc(ph)}")
    # Address: stuff the whole human-readable string into the street
    # component of ADR. vCard ADR has 7 semicolon-separated components:
    # post-office-box;extended-address;street;locality;region;postal-code;country.
    addr = (address or "").strip()
    if addr:
        lines.append(f"ADR:;;{_vesc(addr)};;;;")
    lines.append("END:VCARD")
    return "\r\n".join(lines) + "\r\n"


# ── In-place vCard editing (khard pattern) ──
#
# An edit changes only FN/N, the EMAIL set, the TEL set and the ADR the
# parser reports. Every other line (PHOTO, ORG, BDAY, NOTE, X- properties,
# and the TYPE/PREF parameters of unchanged emails and phones) is kept
# byte for byte, including its original line folding.

_VCARD_MANAGED = ("FN", "N", "EMAIL", "TEL", "ADR")


def _vcard_entries(raw: str) -> List[Dict]:
    """Split a vCard into logical properties, keeping each one's physical text."""
    entries: List[Dict] = []
    for physical in re.split(r"\r\n|\n|\r", raw or ""):
        if physical[:1] in (" ", "\t") and entries:
            entries[-1]["text"] += "\r\n" + physical
            entries[-1]["logical"] += physical[1:]
            continue
        if not physical.strip():
            continue
        entries.append({"text": physical, "logical": physical})
    for entry in entries:
        logical = entry["logical"]
        quoted = False
        split_at = -1
        for i, ch in enumerate(logical):
            if ch == '"':
                quoted = not quoted
            elif ch == ":" and not quoted:
                split_at = i
                break
        head, value = (logical, "") if split_at < 0 else (logical[:split_at], logical[split_at + 1:])
        name = head.split(";", 1)[0]
        group, _, prop = name.rpartition(".")
        entry.update(group=group.upper(), name=prop.upper(), value=value)
    return entries


def _vcard_fields(raw: str) -> Dict:
    """The fields Theseus edits, as ``_parse_vcards`` reads them."""
    parsed = _parse_vcards(raw)
    c = parsed[0] if parsed else {}
    return {
        "name": c.get("name", ""),
        "emails": list(c.get("emails") or []),
        "phones": list(c.get("phones") or []),
        "address": c.get("address", ""),
    }


def _adr_display(value: str) -> str:
    parts = [_vunesc(p).strip() for p in value.split(";")]
    return ", ".join(p for p in parts if p)


def _patch_vcard(raw: str, fields: Dict, changed: set) -> str:
    """Return ``raw`` with only the ``changed`` fields replaced by ``fields``."""
    entries = _vcard_entries(raw)
    version = next((e["value"].strip() for e in entries if e["name"] == "VERSION"), "")
    dropped_groups: set = set()
    keep: List[Dict] = []
    present: Dict[str, set] = {"EMAIL": set(), "TEL": set()}
    adr_index = max((i for i, e in enumerate(entries) if e["name"] == "ADR"), default=-1)
    added: List[str] = []

    def _drop(entry):
        if entry["group"]:
            dropped_groups.add(entry["group"])

    for i, entry in enumerate(entries):
        name = entry["name"]
        if name in ("FN", "N") and "name" in changed:
            _drop(entry)
            continue
        if name in ("EMAIL", "TEL"):
            field = "emails" if name == "EMAIL" else "phones"
            if field in changed:
                value = _vunesc(entry["value"]).strip()
                if value not in fields[field] or value in present[name]:
                    _drop(entry)
                    continue
                present[name].add(value)
        if name == "ADR" and "address" in changed and i == adr_index:
            _drop(entry)
            continue
        keep.append(entry)

    if "name" in changed:
        name = fields["name"].strip()
        parts = name.split()
        first, last = (parts[0], " ".join(parts[1:])) if len(parts) >= 2 else (name, "")
        added += [f"FN:{_vesc(name)}", f"N:{_vesc(last)};{_vesc(first)};;;"]
    for prop, field in (("EMAIL", "emails"), ("TEL", "phones")):
        if field not in changed:
            continue
        for value in fields[field]:
            if value and value not in present[prop]:
                pref = prop == "EMAIL" and not present[prop] and version.startswith("4") and value == fields[field][0]
                added.append(f"{prop};PREF=1:{_vesc(value)}" if pref else f"{prop}:{_vesc(value)}")
                present[prop].add(value)
    if "address" in changed and fields["address"].strip():
        added.append(f"ADR:;;{_vesc(fields['address'].strip())};;;;")

    lines = []
    for entry in keep:
        # A removed grouped property (Apple "item1.EMAIL") takes its label along.
        if entry["group"] and entry["group"] in dropped_groups and entry["name"] not in _VCARD_MANAGED:
            continue
        if entry["name"] == "END" and entry["value"].strip().upper() == "VCARD":
            lines.extend(added)
            added = []
        lines.append(entry["text"])
    lines.extend(added)
    return "\r\n".join(lines) + "\r\n"


def _merge_vcard_edit(base: Optional[Dict], server_raw: str, local: Dict):
    """Three-way merge of a contact edit (vdirsyncer model).

    ``base`` is the card as the user last saw it (None when unknown, which
    makes every differing field an edit). A field only the user changed is
    applied; a field the server changed too is a conflict and keeps the
    server value. Returns ``(body or None, applied, conflicts)``.
    """
    server = _vcard_fields(server_raw)
    changed, conflicts = set(), []
    for field in ("name", "emails", "phones", "address"):
        if local[field] == server[field]:
            continue
        if base is None or server[field] == base[field]:
            changed.add(field)
        elif local[field] != base[field]:
            conflicts.append(field)
    if not changed:
        return None, [], conflicts
    return _patch_vcard(server_raw, local, changed), sorted(changed), conflicts


# ── In-memory cache ──


# CardDAV can be unavailable for a while. Keep the UI responsive by serving
# the last known result (or an empty list on first use) while a single worker
# attempts a refresh in the background.
_contact_cache = {
    "contacts": [],
    "fetched_at": None,
    "failed_at": None,
    "by_owner": {},
}
_contact_fetch_lock = threading.Lock()


def _cached_contacts(owner_key: str) -> List[Dict]:
    cached = (_contact_cache.get("by_owner") or {}).get(owner_key) or {}
    if owner_key and cached:
        return cached.get("contacts") or []
    return _contact_cache.get("contacts") or []


def _mark_contact_fetch_failure(owner_key: str) -> List[Dict]:
    now = datetime.utcnow()
    stale_contacts = _cached_contacts(owner_key)
    _contact_cache["failed_at"] = now
    if owner_key:
        _contact_cache.setdefault("by_owner", {})[owner_key] = {
            "contacts": stale_contacts,
            "fetched_at": now,
        }
    else:
        _contact_cache["fetched_at"] = now
    return stale_contacts


def _contact_sync_status() -> Dict[str, str]:
    """Return a safe, user-facing summary for contact autocomplete clients."""
    if not _carddav_configured():
        return {"state": "local", "message": "No contact sync is configured."}
    if _contact_fetch_lock.locked():
        return {"state": "syncing", "message": "Syncing contacts..."}
    failed_at = _contact_cache.get("failed_at")
    if failed_at:
        age = (datetime.utcnow() - failed_at).total_seconds()
        if age < _contact_failure_backoff_seconds():
            return {
                "state": "unavailable",
                "message": "Contacts sync is unavailable. Try again later.",
            }
    return {"state": "ready", "message": ""}


def _abs_url(href: str) -> str:
    """Combine a multistatus <href> (an absolute path like
    /user/contacts/x.vcf) with the configured CardDAV server origin so we
    get a fully-qualified URL to PUT/DELETE. Absolute hrefs are accepted only
    for the configured origin; a cross-origin href is treated as a path on the
    configured server so a malicious CardDAV response cannot redirect later
    writes/deletes to cloud metadata or another host."""
    cfg = _get_carddav_config()
    base = _carddav_base_url(cfg)
    base_p = urlparse(base)
    joined = urljoin(base.rstrip("/") + "/", href or "")
    joined_p = urlparse(joined)
    if (joined_p.scheme, joined_p.netloc) != (base_p.scheme, base_p.netloc):
        joined = urlunparse((base_p.scheme, base_p.netloc, joined_p.path or "/", "", joined_p.query, ""))
    return _validate_carddav_url(joined)


# CardDAV REPORT body — pull every card's etag + raw vCard in ONE request,
# alongside the resource href. Lets us map each contact's UID to the real
# server resource path (which is NOT always <uid>.vcf for contacts created
# by other clients).
_ADDRESSBOOK_QUERY = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<C:addressbook-query xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:carddav">'
    '<D:prop><D:getetag/><C:address-data/></D:prop>'
    '<C:filter/>'
    '</C:addressbook-query>'
)


def _carddav_block_private() -> bool:
    return os.getenv("CARDDAV_BLOCK_PRIVATE_IPS", "false").lower() == "true"


def _fetch_via_report(cfg, auth):
    """Try a CardDAV REPORT addressbook-query — returns contacts WITH an
    `href` field, or None if the server doesn't support it / errors."""
    from defusedxml import ElementTree as ET
    from src.url_safety import safe_httpx_request
    try:
        r = safe_httpx_request(
            "REPORT",
            cfg["url"],
            block_private=_carddav_block_private(),
            follow_redirects=False,
            httpx_module=httpx,
            content=_ADDRESSBOOK_QUERY.encode("utf-8"),
            headers={"Content-Type": "application/xml; charset=utf-8", "Depth": "1"},
            auth=auth,
            timeout=_carddav_fetch_timeout(),
        )
        if r.status_code not in (207, 200):
            return None
        root = ET.fromstring(r.text)
        ns = {"D": "DAV:", "C": "urn:ietf:params:xml:ns:carddav"}
        out = []
        for resp in root.findall("D:response", ns):
            href_el = resp.find("D:href", ns)
            data_el = resp.find(".//C:address-data", ns)
            if href_el is None or data_el is None or not (data_el.text or "").strip():
                continue
            parsed = _parse_vcards(data_el.text)
            if not parsed:
                continue
            c = parsed[0]
            c["href"] = href_el.text.strip()
            etag_el = resp.find(".//D:getetag", ns)
            if etag_el is not None and (etag_el.text or "").strip():
                # The version this list was read at: an edit merges against it.
                c["etag"] = etag_el.text.strip()
            out.append(c)
        # If the REPORT parsed to ZERO contacts, don't trust it — some
        # CardDAV servers treat an empty <filter/> as "match nothing" and
        # return a valid-but-empty 207. Return None so the caller falls
        # back to the plain GET (which lists everything). A genuinely empty
        # address book just costs one extra GET that also returns nothing.
        if not out:
            return None
        return out
    except Exception as e:
        logger.warning(f"CardDAV REPORT failed, falling back to GET: {e}")
        return None


def _fetch_contacts(force=False, owner: Optional[str] = None):
    """Fetch all contacts. Uses CardDAV when configured, otherwise local JSON."""
    owner_key = str(owner or "").strip()
    by_owner = _contact_cache.setdefault("by_owner", {})
    if owner_key and not force and owner_key in by_owner:
        cached = by_owner.get(owner_key) or {}
        fetched_at = cached.get("fetched_at")
        if fetched_at:
            age = (datetime.utcnow() - fetched_at).total_seconds()
            if age < _contact_cache_ttl_seconds():
                return cached.get("contacts") or []

    if not owner_key and not force and _contact_cache["fetched_at"]:
        age = (datetime.utcnow() - _contact_cache["fetched_at"]).total_seconds()
        if age < _contact_cache_ttl_seconds():
            return _contact_cache["contacts"]

    failed_at = _contact_cache.get("failed_at")
    if not force and failed_at:
        failure_age = (datetime.utcnow() - failed_at).total_seconds()
        if failure_age < _contact_failure_backoff_seconds():
            return _cached_contacts(owner_key)

    # SFT users must not see the operator's personal/CardDAV contact book.
    # Their training contacts are seeded as owner-scoped local rows.
    if owner_key.startswith("sft_"):
        contacts = _load_local_contacts(owner_key)
        by_owner[owner_key] = {"contacts": contacts, "fetched_at": datetime.utcnow()}
        return contacts

    cfg = _get_carddav_config()
    if not _carddav_configured(cfg):
        contacts = _load_local_contacts(owner_key or None)
        if owner_key:
            by_owner[owner_key] = {"contacts": contacts, "fetched_at": datetime.utcnow()}
        else:
            _contact_cache["contacts"] = contacts
            _contact_cache["fetched_at"] = datetime.utcnow()
        return contacts

    # Do not let a burst of typeahead requests start parallel CardDAV timeouts.
    # A caller that arrives during a refresh gets the most recent cache instead.
    if not _contact_fetch_lock.acquire(blocking=False):
        return _cached_contacts(owner_key)

    try:
        cfg["url"] = _carddav_base_url(cfg)
        auth = None
        if cfg["username"]:
            auth = (cfg["username"], cfg["password"])
        # Preferred path: REPORT gives us hrefs for reliable edit/delete.
        contacts = _fetch_via_report(cfg, auth)
        if contacts is None:
            # Fallback: plain GET, concatenated vCards, no hrefs.
            from src.url_safety import safe_httpx_request
            r = safe_httpx_request(
                "GET",
                cfg["url"],
                block_private=_carddav_block_private(),
                follow_redirects=False,
                httpx_module=httpx,
                auth=auth,
                timeout=_carddav_fetch_timeout(),
            )
            if r.status_code != 200:
                logger.warning(f"CardDAV returned {r.status_code}")
                return _mark_contact_fetch_failure(owner_key)
            contacts = _parse_vcards(r.text)
        fetched_at = datetime.utcnow()
        _contact_cache["contacts"] = contacts
        _contact_cache["fetched_at"] = fetched_at
        _contact_cache["failed_at"] = None
        if owner_key:
            by_owner[owner_key] = {"contacts": contacts, "fetched_at": fetched_at}
        return contacts
    except Exception as e:
        logger.error(f"Failed to fetch contacts: {e}")
        return _mark_contact_fetch_failure(owner_key)
    finally:
        _contact_fetch_lock.release()


def _resolve_resource_url(uid: str) -> str:
    """Map a contact UID to its real CardDAV resource URL. Uses the href
    captured during fetch when available (handles contacts whose filename
    != UID); falls back to the <uid>.vcf guess for app-created contacts or
    when no href is known."""
    def _lookup():
        for c in _contact_cache.get("contacts", []):
            if c.get("uid") == uid and c.get("href"):
                return _abs_url(c["href"])
        return None
    found = _lookup()
    if found:
        return found
    # Not in cache (or no href) — refresh once and retry before guessing.
    try:
        _fetch_contacts(force=True)
    except Exception:
        pass
    return _lookup() or _vcard_url(uid)


def _create_contact(name: str, email: str = "", address: str = "", phones: Optional[List[str]] = None, owner: Optional[str] = None) -> bool:
    """Add a new contact via CardDAV or local contacts."""
    email = (email or "").strip()
    phone_list = [str(p or "").strip() for p in (phones or []) if str(p or "").strip()]
    cfg = _get_carddav_config()
    owner_key = str(owner or "").strip()
    if owner_key.startswith("sft_") or not _carddav_configured(cfg):
        contacts = _load_local_contacts()
        email_l = email.lower()
        for c in contacts:
            if owner_key and not _contact_visible_to_owner(c, owner_key):
                continue
            if email_l and email_l in [e.lower() for e in c.get("emails", [])]:
                return True
            if phone_list and any(p in (c.get("phones") or []) for p in phone_list):
                return True
        row = {
            "name": name,
            "emails": [email] if email else [],
            "phones": phone_list,
            "address": address,
        }
        if owner_key:
            row["owner"] = owner_key
        contacts.append(_normalize_contact(row))
        _save_local_contacts(contacts)
        return True

    contact_uid = str(uuid.uuid4())
    vcard = _build_vcard(name, email, contact_uid, address=address, phones=phone_list)
    try:
        url = _carddav_base_url(cfg) + "/" + contact_uid + ".vcf"
        auth = None
        if cfg["username"]:
            auth = (cfg["username"], cfg["password"])
        from src.url_safety import safe_httpx_request
        r = safe_httpx_request(
            "PUT",
            url,
            block_private=_carddav_block_private(),
            follow_redirects=False,
            httpx_module=httpx,
            content=vcard.encode("utf-8"),
            # A create must never replace an existing card.
            headers={"Content-Type": "text/vcard; charset=utf-8", "If-None-Match": "*"},
            auth=auth,
            timeout=_carddav_timeout_seconds(),
        )
        if r.status_code in (200, 201, 204):
            # Invalidate cache
            _contact_cache["fetched_at"] = None
            return True
        logger.warning(f"CardDAV PUT returned {r.status_code}: {r.text[:200]}")
        return False
    except Exception as e:
        logger.error(f"Failed to create contact: {e}")
        return False


def _vcard_url(uid: str) -> str:
    """The CardDAV resource URL for a given contact UID. The uid is URL-
    encoded so a value containing '/', '..' or other path chars can't
    escape the collection and target an arbitrary CardDAV resource."""
    from urllib.parse import quote
    cfg = _get_carddav_config()
    return _carddav_base_url(cfg) + "/" + quote(uid, safe="") + ".vcf"


def _import_vcards(text: str) -> Dict:
    """Import a (possibly multi-card) .vcf blob. Each card is PUT to the
    CardDAV server PRESERVING its full original content (ADR/ORG/photo/
    etc.) — we don't rebuild it, just ensure it has VERSION + UID and
    normalize line endings. Returns {imported, failed, total}."""
    from urllib.parse import quote
    cfg = _get_carddav_config()
    if not cfg.get("url"):
        parsed = _parse_vcards(text)
        contacts = _load_local_contacts()
        existing = {
            e.lower()
            for c in contacts
            for e in (c.get("emails") or [])
            if e
        }
        imported = 0
        for c in parsed:
            emails = [e for e in (c.get("emails") or []) if e]
            if emails and any(e.lower() in existing for e in emails):
                continue
            contacts.append(_normalize_contact(c))
            for e in emails:
                existing.add(e.lower())
            imported += 1
        if imported:
            _save_local_contacts(contacts)
        return {"imported": imported, "failed": 0, "total": len(parsed)}
    try:
        base_url = _carddav_base_url(cfg)
    except ValueError as e:
        logger.warning("CardDAV import URL rejected: %s", e)
        return {"imported": 0, "failed": 0, "total": 0, "error": "Invalid CardDAV URL configuration"}
    auth = (cfg["username"], cfg["password"]) if cfg["username"] else None
    # Split into individual cards. re.split drops the BEGIN line, so we
    # re-add it. Normalize CRLF.
    raw = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    blocks = []
    for chunk in raw.split("BEGIN:VCARD"):
        chunk = chunk.strip()
        if not chunk:
            continue
        # Trim anything after END:VCARD (defensive).
        end = chunk.upper().find("END:VCARD")
        body = chunk[: end + len("END:VCARD")] if end != -1 else chunk
        blocks.append("BEGIN:VCARD\n" + body)
    imported = 0
    failed = 0
    skipped = 0
    try:
        known_uids = {c.get("uid") for c in _fetch_contacts() if c.get("uid")}
    except Exception:
        known_uids = set()
    for block in blocks:
        # Extract or assign a UID.
        m = re.search(r"^UID:(.+)$", block, re.MULTILINE)
        uid = (m.group(1).strip() if m else "") or str(uuid.uuid4())
        if m and uid in known_uids:
            # Never overwrite an existing card that shares the UID (its
            # resource may live under another filename on the server).
            skipped += 1
            continue
        if not m:
            # Inject a UID right after the VERSION line (or after BEGIN).
            if re.search(r"^VERSION:", block, re.MULTILINE):
                block = re.sub(r"(^VERSION:.*$)", r"\1\nUID:" + uid, block, count=1, flags=re.MULTILINE)
            else:
                block = block.replace("BEGIN:VCARD", f"BEGIN:VCARD\nVERSION:4.0\nUID:{uid}", 1)
        elif not re.search(r"^VERSION:", block, re.MULTILINE):
            block = block.replace("BEGIN:VCARD", "BEGIN:VCARD\nVERSION:4.0", 1)
        vcard = block.replace("\n", "\r\n") + "\r\n"
        url = base_url + "/" + quote(uid, safe="") + ".vcf"
        try:
            from src.url_safety import safe_httpx_request
            r = safe_httpx_request(
                "PUT",
                url,
                block_private=_carddav_block_private(),
                follow_redirects=False,
                httpx_module=httpx,
                content=vcard.encode("utf-8"),
                headers={"Content-Type": "text/vcard; charset=utf-8", "If-None-Match": "*"},
                auth=auth,
                timeout=_carddav_discovery_timeout_seconds(),
            )
            if r.status_code in (200, 201, 204):
                imported += 1
            elif r.status_code == 412:
                skipped += 1  # a card already exists at this URL
            else:
                failed += 1
                logger.warning(f"Import PUT {uid} returned {r.status_code}: {r.text[:120]}")
        except Exception as e:
            failed += 1
            logger.error(f"Import PUT {uid} failed: {e}")
    if imported:
        _contact_cache["fetched_at"] = None
    return {"imported": imported, "failed": failed, "skipped": skipped, "total": len(blocks)}


def _import_csv_contacts(text: str) -> Dict:
    """Import contacts from CSV. Supports common headers:
    name/full_name/display_name, email/email_address/e-mail, phone/tel.
    Falls back to first columns as name,email,phone when no headers exist."""
    raw = (text or "").strip()
    if not raw:
        return {"imported": 0, "failed": 0, "total": 0, "error": "No CSV data found"}

    try:
        sample = raw[:2048]
        dialect = csv.Sniffer().sniff(sample)
    except Exception:
        dialect = csv.excel

    stream = io.StringIO(raw)
    try:
        has_header = csv.Sniffer().has_header(raw[:2048])
    except Exception:
        has_header = True

    rows = []
    if has_header:
        reader = csv.DictReader(stream, dialect=dialect)
        for row in reader:
            lowered = {str(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
            name = (
                lowered.get("name") or lowered.get("full name") or lowered.get("full_name")
                or lowered.get("display name") or lowered.get("display_name")
                or lowered.get("fn") or ""
            )
            email = (
                lowered.get("email") or lowered.get("email address")
                or lowered.get("email_address") or lowered.get("e-mail")
                or lowered.get("mail") or ""
            )
            phone = lowered.get("phone") or lowered.get("telephone") or lowered.get("tel") or ""
            rows.append((name, email, phone))
    else:
        stream.seek(0)
        reader = csv.reader(stream, dialect=dialect)
        for row in reader:
            cols = [(c or "").strip() for c in row]
            if not any(cols):
                continue
            rows.append((
                cols[0] if len(cols) > 0 else "",
                cols[1] if len(cols) > 1 else "",
                cols[2] if len(cols) > 2 else "",
            ))

    imported = 0
    failed = 0
    total = 0
    existing_emails = {
        e.lower()
        for c in _fetch_contacts()
        for e in (c.get("emails") or [])
        if e
    }
    for name, email, phone in rows:
        email = (email or "").strip()
        name = (name or "").strip() or (email.split("@")[0] if email else "")
        if not email:
            continue
        total += 1
        if email.lower() in existing_emails:
            continue
        ok = _create_contact(name, email)
        if ok:
            imported += 1
            existing_emails.add(email.lower())
            # If the CSV had a phone number, rewrite the just-created row
            # through the richer update path so phone lands in CardDAV too.
            if phone:
                try:
                    contacts = _fetch_contacts(force=True)
                    created = next((c for c in contacts if email.lower() in [e.lower() for e in c.get("emails", [])]), None)
                    if created and created.get("uid"):
                        _update_contact(created["uid"], name, [email], [phone])
                except Exception:
                    pass
        else:
            failed += 1

    if imported:
        _contact_cache["fetched_at"] = None
    return {"imported": imported, "failed": failed, "total": total}


def _contacts_to_vcf(contacts: List[Dict]) -> str:
    return "".join(
        _build_vcard(
            c.get("name") or ((c.get("emails") or [""])[0].split("@")[0] if c.get("emails") else "Contact"),
            "",
            uid=c.get("uid") or str(uuid.uuid4()),
            emails=c.get("emails") or [],
            phones=c.get("phones") or [],
        )
        for c in contacts
    )


def _contacts_to_csv(contacts: List[Dict]) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["name", "email", "phone"])
    for c in contacts:
        emails = c.get("emails") or [""]
        phones = c.get("phones") or [""]
        max_len = max(len(emails), len(phones), 1)
        for i in range(max_len):
            writer.writerow([
                c.get("name") or "",
                emails[i] if i < len(emails) else "",
                phones[i] if i < len(phones) else "",
            ])
    return out.getvalue()


def _update_contact(uid: str, name: str, emails: List[str], phones: List[str], address: str = "", owner: Optional[str] = None) -> bool:
    """Rewrite an existing contact via CardDAV or local contacts."""
    cfg = _get_carddav_config()
    owner_key = str(owner or "").strip()
    if owner_key.startswith("sft_") or not _carddav_configured(cfg):
        contacts = _load_local_contacts()
        found = False
        out = []
        for c in contacts:
            if c.get("uid") == uid:
                if owner_key and not _contact_visible_to_owner(c, owner_key):
                    out.append(c)
                    continue
                # Preserve existing address when caller passes "" (only
                # updating name/emails/phones, not touching address).
                addr = address if address else c.get("address", "")
                row = {"uid": uid, "name": name, "emails": emails, "phones": phones, "address": addr}
                if owner_key:
                    row["owner"] = owner_key
                out.append(_normalize_contact(row))
                found = True
            else:
                out.append(c)
        if not found:
            row = {"uid": uid, "name": name, "emails": emails, "phones": phones, "address": address}
            if owner_key:
                row["owner"] = owner_key
            out.append(_normalize_contact(row))
        _save_local_contacts(out)
        return True

    # Edit the server's own copy in place and PUT it back with If-Match, so
    # PHOTO/ORG/BDAY/NOTE and anything else Theseus does not model survive.
    try:
        from src.url_safety import safe_httpx_request
        url = _resolve_resource_url(uid)
        auth = (cfg["username"], cfg["password"]) if cfg["username"] else None
        local = {"name": name, "emails": list(emails), "phones": list(phones), "address": address}
        cached = next((c for c in _contact_cache.get("contacts", []) if c.get("uid") == uid), None)

        def _request(method, **kw):
            return safe_httpx_request(
                method, url, block_private=_carddav_block_private(), follow_redirects=False,
                httpx_module=httpx, auth=auth, timeout=_carddav_timeout_seconds(), **kw,
            )

        for _attempt in range(2):
            current = _request("GET")
            if current.status_code == 404:
                # Gone on the server: recreate, but never over a new card.
                body = _build_vcard(name, "", uid=uid, emails=emails, phones=phones, address=address)
                headers = {"If-None-Match": "*"}
            elif current.status_code == 200:
                etag = current.headers.get("etag") or ""
                base = None
                # The card as the user last saw it, unless the server copy
                # is still that version (then every difference is an edit).
                if cached is not None and not (cached.get("etag") and cached.get("etag") == etag):
                    base = {
                        "name": cached.get("name", ""),
                        "emails": list(cached.get("emails") or []),
                        "phones": list(cached.get("phones") or []),
                        "address": cached.get("address", ""),
                    }
                body, _applied, conflicts = _merge_vcard_edit(base, current.text, local)
                if conflicts:
                    logger.warning(
                        "CardDAV edit conflict on %s: server copy kept for %s",
                        uid, ", ".join(conflicts),
                    )
                if body is None:
                    _contact_cache["fetched_at"] = None
                    return True
                headers = {"If-Match": etag} if etag else {}
            else:
                logger.warning(f"CardDAV GET before update returned {current.status_code}")
                return False
            r = _request(
                "PUT", content=body.encode("utf-8"),
                headers={"Content-Type": "text/vcard; charset=utf-8", **headers},
            )
            if r.status_code in (200, 201, 204):
                _contact_cache["fetched_at"] = None
                return True
            if r.status_code != 412:
                break
            # Changed between our GET and PUT: re-read and merge once more.
        logger.warning(f"CardDAV update PUT returned {r.status_code}: {r.text[:200]}")
        return False
    except Exception as e:
        logger.error(f"Failed to update contact: {e}")
        return False


def _delete_contact(uid: str, owner: Optional[str] = None) -> bool:
    """Delete a contact via CardDAV or local contacts."""
    cfg = _get_carddav_config()
    owner_key = str(owner or "").strip()
    if owner_key.startswith("sft_") or not _carddav_configured(cfg):
        contacts = _load_local_contacts()
        remaining = [
            c for c in contacts
            if c.get("uid") != uid or (owner_key and not _contact_visible_to_owner(c, owner_key))
        ]
        _save_local_contacts(remaining)
        return True

    try:
        from src.url_safety import safe_httpx_request
        url = _resolve_resource_url(uid)
        auth = (cfg["username"], cfg["password"]) if cfg["username"] else None
        r = safe_httpx_request(
            "DELETE",
            url,
            block_private=_carddav_block_private(),
            follow_redirects=False,
            httpx_module=httpx,
            auth=auth,
            timeout=_carddav_timeout_seconds(),
        )
        if r.status_code in (200, 204, 404):
            # Invalidate cache so the next fetch sees the server truth.
            _contact_cache["fetched_at"] = None
            # Verify: force a fresh fetch and check the UID is actually gone.
            # A 404 on the guessed URL ({uid}.vcf) can mean the contact
            # lives at a different resource URL — the DELETE missed it but
            # we'd silently report success. This check catches that.
            fresh = _fetch_contacts(force=True)
            still_there = any(c.get("uid") == uid for c in fresh)
            if still_there:
                logger.warning(
                    f"CardDAV DELETE reported success for {uid} "
                    f"but UID still present after re-fetch — "
                    f"resource URL may differ from {redact_url(url)}"
                )
                return False
            if r.status_code == 404:
                logger.info(f"CardDAV DELETE 404 for {uid} — already gone")
            return True
        logger.warning(f"CardDAV DELETE returned {r.status_code}: {r.text[:200]}")
        return False
    except Exception as e:
        logger.error(f"Failed to delete contact: {e}")
        return False


# ── Routes ──

def _caller_is_admin(request: Request) -> bool:
    try:
        require_admin(request)
        return True
    except HTTPException:
        return False


def _autocomplete_book(user: Optional[str], shared: bool) -> List[Dict]:
    """Address-book rows a caller may see in autocomplete.

    Without the shared book only rows explicitly owned by the caller are
    kept (for example seeded training contacts); CardDAV rows and ownerless
    local rows are instance-wide and are left out.
    """
    owner = str(user or "").strip()
    if not shared:
        if not owner or (_carddav_configured() and not owner.startswith("sft_")):
            return []
        rows = _fetch_contacts(owner=owner)
        return [c for c in rows if str(c.get("owner") or "").strip() == owner]
    return _fetch_contacts(owner=user)


def setup_contacts_routes():
    router = APIRouter(prefix="/api/contacts", tags=["contacts"])

    @router.get("/list")
    async def list_contacts(request: Request, _admin: str = Depends(require_admin)):
        """List all contacts."""
        contacts = await asyncio.to_thread(_fetch_contacts, owner=effective_user(request))
        return {"contacts": contacts, "count": len(contacts), "sync": _contact_sync_status()}

    @router.get("/search")
    async def search_contacts(
        request: Request,
        q: str = Query(""),
        limit: Optional[int] = Query(None),
        _user: str = Depends(require_user),
    ):
        """Ranked compose autocomplete for any signed-in user.

        Results are the caller's own collected recipients plus the address
        book they may see: admins (and auth-off single-user mode) see the
        shared book; other users see only book rows they own, unless
        ``contacts_shared_book_for_users`` is on. Mutating and config routes
        stay admin-only.
        """
        if not q or not q.strip():
            return {"results": [], "sync": _contact_sync_status()}
        user = effective_user(request)
        is_admin = _caller_is_admin(request)
        shared = is_admin or _shared_book_for_users()
        book = await asyncio.to_thread(_autocomplete_book, user, shared)
        from src.contact_usage import load_recipients, rank_suggestions
        collected = await asyncio.to_thread(load_recipients, user)
        results = rank_suggestions(q, book, collected, _autocomplete_limit(limit))
        sync = _contact_sync_status() if shared else {"state": "ready", "message": ""}
        return {"results": results, "sync": sync}

    @router.post("/add")
    async def add_contact(data: dict, request: Request, _admin: str = Depends(require_admin)):
        """Add a new contact."""
        owner = effective_user(request)
        name = (data.get("name") or "").strip()
        email = (data.get("email") or "").strip()
        phone = (data.get("phone") or "").strip()
        phones = [str(p or "").strip() for p in (data.get("phones") or []) if str(p or "").strip()]
        if phone and phone not in phones:
            phones.insert(0, phone)
        address = (data.get("address") or "").strip()
        if not name and email:
            name = email.split("@")[0]
        if not name and not email and not phones and not address:
            return {"success": False, "error": "Name, email, phone, or address required"}
        if not name:
            name = email.split("@")[0] if email else (phones[0] if phones else "Contact")
        contacts = _fetch_contacts(owner=owner)
        for c in contacts:
            if email and email.lower() in [e.lower() for e in c.get("emails", [])]:
                return {"success": True, "message": "Already exists", "contact": c}
            if phones and any(p in (c.get("phones") or []) for p in phones):
                return {"success": True, "message": "Already exists", "contact": c}
        create_params = inspect.signature(_create_contact).parameters
        if len(create_params) >= 3:
            create_kwargs = {}
            if "phones" in create_params:
                create_kwargs["phones"] = phones
            if "owner" in create_params:
                create_kwargs["owner"] = owner
            ok = _create_contact(name, email, address, **create_kwargs)
        else:
            ok = _create_contact(name, email)
        # If a phone was provided, do an immediate update to thread it
        # through (the simple _create_contact signature only takes name +
        # email + address; phones happen via update).
        if ok and phones and "phones" not in create_params:
            try:
                fresh = _fetch_contacts(force=True, owner=owner)
                created = next((c for c in fresh if name == c.get("name") and (not email or email in c.get("emails", []))), None)
                if created:
                    _update_contact(
                        created["uid"], name,
                        created.get("emails", []),
                        phones,
                        address,
                        owner=owner,
                    )
            except Exception:
                pass
        return {"success": ok}

    @router.post("/import")
    async def import_vcf(data: dict, _admin: str = Depends(require_admin)):
        """Import contacts from .vcf or CSV. Body: {"vcf": "..."} or {"csv": "..."}."""
        # Coerce defensively: a non-string vcf/text/csv (e.g. a number or list
        # in the JSON body) would otherwise reach .strip() and 500 with an
        # AttributeError instead of degrading to a clean "no data" response.
        text = str(data.get("vcf") or data.get("text") or "")
        csv_text = str(data.get("csv") or "")
        if text.strip():
            if "BEGIN:VCARD" not in text.upper():
                return {"success": False, "error": "No vCard data found"}
            result = _import_vcards(text)
        elif csv_text.strip():
            result = _import_csv_contacts(csv_text)
        else:
            return {"success": False, "error": "No contact data found"}
        result["success"] = result.get("imported", 0) > 0
        return result

    @router.get("/export")
    async def export_contacts(
        request: Request,
        format: str = Query("vcf", pattern="^(vcf|csv)$"),
        _admin: str = Depends(require_admin),
    ):
        """Export all contacts as vCard or CSV."""
        contacts = await asyncio.to_thread(
            _fetch_contacts,
            force=True,
            owner=effective_user(request),
        )
        if format == "csv":
            content = _contacts_to_csv(contacts)
            media_type = "text/csv; charset=utf-8"
            filename = "odysseus-contacts.csv"
        else:
            content = _contacts_to_vcf(contacts)
            media_type = "text/vcard; charset=utf-8"
            filename = "odysseus-contacts.vcf"
        return Response(
            content=content,
            media_type=media_type,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @router.get("/config")
    async def get_config(_admin: str = Depends(require_admin)):
        cfg = _get_carddav_config()
        # Mask password
        if cfg["password"]:
            cfg["password"] = "***"
        return cfg

    @router.put("/config", dependencies=[Depends(person_only)])
    async def update_config(data: dict, _admin: str = Depends(require_admin)):
        settings = _load_settings()
        for key in ("carddav_url", "carddav_username", "carddav_password"):
            if key in data:
                if key == "carddav_url" and str(data[key] or "").strip():
                    try:
                        settings[key] = _validate_carddav_url(data[key])
                    except ValueError as e:
                        raise HTTPException(400, str(e))
                else:
                    value = data[key]
                    if key == "carddav_password" and value:
                        from src.secret_storage import encrypt
                        value = encrypt(value)
                    settings[key] = value
        _save_settings(settings)
        # Force re-fetch
        _contact_cache["fetched_at"] = None
        _contact_cache["failed_at"] = None
        return {"success": True}

    @router.delete("/clear")
    async def clear_contacts(request: Request, _admin: str = Depends(require_admin)):
        """Clear all local contacts. If CardDAV is configured, only clears the local fallback cache."""
        owner = effective_user(request)
        if owner:
            remaining = [
                c for c in _load_local_contacts()
                if not _contact_visible_to_owner(c, owner)
            ]
            _save_local_contacts(remaining)
        else:
            _save_local_contacts([])
        return {"success": True}

    # NOTE: the /{uid} routes are declared LAST so the literal paths above
    # (/list, /search, /add, /config) win — otherwise PUT /config would
    # match PUT /{uid} with uid="config".
    @router.put("/{uid}")
    async def edit_contact(uid: str, data: dict, request: Request, _admin: str = Depends(require_admin)):
        """Edit an existing contact — name / emails / phones / address."""
        name = (data.get("name") or "").strip()
        emails = data.get("emails")
        phones = data.get("phones")
        if emails is None and data.get("email"):
            emails = [data["email"]]
        emails = [e.strip() for e in (emails or []) if e and e.strip()]
        phones = [p.strip() for p in (phones or []) if p and p.strip()]
        address = (data.get("address") or "").strip()
        if not name and not emails and not address:
            return {"success": False, "error": "Name, email, or address required"}
        if not name and emails:
            name = emails[0].split("@")[0]
        ok = _update_contact(uid, name, emails, phones, address, owner=effective_user(request))
        return {"success": ok}

    @router.delete("/{uid}")
    async def delete_contact(uid: str, request: Request, _admin: str = Depends(require_admin)):
        """Delete a contact by UID."""
        if not uid:
            return {"success": False, "error": "UID required"}
        ok = _delete_contact(uid, owner=effective_user(request))
        return {"success": ok}

    return router

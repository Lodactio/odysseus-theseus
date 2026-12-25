"""The senders each user has blocked, in one JSON file.

Blocking moves no mail by itself: whoever blocks a sender also moves what is
already there. Rules at the provider are not touched.
"""
from __future__ import annotations

import email.utils
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from core.atomic_io import atomic_write_text, store_transaction
from src import constants
from src.execution.errors import ErrorCode
from src.mail.contract import BAD_RECIPIENT, BlockedSender, mail_error

_NO_USER = "default"  # whose list it is when sign-in is off


def _file() -> Path:
    return Path(constants.DATA_DIR) / "email_blocked_senders.json"


def normalized(sender: Optional[str]) -> str:
    """The bare address in ``Shop <news@shop.example>``, in lower case."""
    name, address = email.utils.parseaddr(str(sender or ""))
    return (address or name or str(sender or "")).strip().lower()


def _address(sender: Optional[str]) -> str:
    address = normalized(sender)
    if "@" not in address:
        raise mail_error(ErrorCode.INVALID_REQUEST, "No valid sender email address provided.", BAD_RECIPIENT)
    return address


def _load() -> dict:
    try:
        saved = json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    if not isinstance(saved, dict):
        saved = {}
    if not isinstance(saved.get("owners"), dict):
        saved["owners"] = {}
    return saved


def _save(saved: dict) -> None:
    atomic_write_text(str(_file()), json.dumps(saved, indent=2, ensure_ascii=False) + "\n")


def _entries(saved: dict, owner: str) -> list:
    entries = saved["owners"].get(owner or _NO_USER)
    return entries if isinstance(entries, list) else []


def _read(entry) -> BlockedSender:
    """An entry of the file, which older versions wrote as a bare address."""
    if not isinstance(entry, dict):
        return BlockedSender(normalized(entry))
    return BlockedSender(normalized(entry.get("sender")), *(
        str(entry.get(field) or "").strip() for field in ("reason", "account", "created_at")))


def _account_words(account: Optional[str]) -> str:
    """What a selector such as ``Work <me@work.example>`` names."""
    text = str(account or "").strip().lower()
    for pattern in (r"<([^>]+)>", r"\(([^)]+@[^)]+)\)"):
        found = re.search(pattern, text)
        if found:
            return found.group(1).strip()
    return text


def _for_account(entry: BlockedSender, account: Optional[str]) -> bool:
    wanted = _account_words(account)
    return not wanted or wanted in (_account_words(entry.account), entry.account.lower())


def listing(owner: str, account: Optional[str] = None) -> list[BlockedSender]:
    """The user's blocked senders, the last one first."""
    found = [entry for entry in map(_read, _entries(_load(), owner)) if entry.sender and _for_account(entry, account)]
    return sorted(found, key=lambda entry: (entry.created_at, entry.sender), reverse=True)


@store_transaction(_file)
def add(owner: str, sender: str, reason: str = "", account: str = "") -> bool:
    """Block an address. False when it was blocked before."""
    address = _address(sender)
    saved = _load()
    entries = _entries(saved, owner)
    if any(_read(entry).sender == address for entry in entries):
        return False
    now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds") + "Z"
    saved["owners"][owner or _NO_USER] = [*entries, {
        "sender": address, "reason": str(reason or "").strip(), "account": str(account or "").strip(),
        "created_at": now}]
    _save(saved)
    return True


@store_transaction(_file)
def remove(owner: str, sender: str, account: Optional[str] = None) -> int:
    """Unblock an address. Returns how many entries were removed."""
    address = _address(sender)
    saved = _load()
    entries = _entries(saved, owner)
    kept = [entry for entry in entries
            if _read(entry).sender != address or not _for_account(_read(entry), account)]
    if len(kept) != len(entries):
        saved["owners"][owner or _NO_USER] = kept
        _save(saved)
    return len(entries) - len(kept)


@store_transaction(_file)
def _change_owners(change: Callable[[dict], dict]) -> None:
    saved = json.loads(_file().read_text(encoding="utf-8"))
    owners = saved.get("owners") if isinstance(saved, dict) else None
    if isinstance(owners, dict):
        changed = change(owners)
        if changed != owners:
            _save({**saved, "owners": changed})


def forget(owner: str) -> None:
    """Delete a removed user's list. Raises when the file cannot be read."""
    if _file().exists():
        _change_owners(lambda owners: {
            key: entries for key, entries in owners.items() if str(key).strip().lower() != owner})


def rename(old: str, new: str) -> None:
    """Move a renamed user's list. One that ``new`` has already keeps its entries."""
    def move(owners: dict) -> dict:
        moving = [entry for key, entries in owners.items() if str(key).strip().lower() == old for entry in entries or ()]
        kept = {key: entries for key, entries in owners.items() if str(key).strip().lower() != old}
        return {**kept, new: [*(kept.get(new) or ()), *moving]} if moving else owners

    if _file().exists():
        _change_owners(move)

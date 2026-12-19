"""Incremental IMAP folder sync for the email header index.

Algorithm ported from Roundcube's ``rcube_imap_cache::validate`` and
``::synchronize`` (program/lib/Roundcube/rcube_imap_cache.php, GPL-3.0+)
and Mailspring-Sync's ``SyncWorker::syncFolderChangesViaCondstore``
(MailSync/SyncWorker.cpp, GPL-3.0); see
docs/theseus/research/2026-12-19-oss-email.md, recommendation 7.

Per (owner, account, folder) the caller keeps a :class:`FolderState`: the
folder's UIDVALIDITY, UIDNEXT, HIGHESTMODSEQ, message count (EXISTS) and its
full UID list as of the last sync. :func:`synchronize` compares that with
the state the SELECT just reported and does the least IMAP work that brings
the UID list (and, with CONDSTORE, the index flags) up to date:

1. UIDVALIDITY changed or nothing stored → ``UID SEARCH ALL`` ("full").
2. UIDNEXT and EXISTS unchanged → the stored UID list is still exact: a new
   message always raises UIDNEXT and an expunge always lowers EXISTS
   (RFC 3501 §2.3.1.1, §7.3.1). With CONDSTORE and an unchanged
   HIGHESTMODSEQ no flag changed either, so nothing is fetched
   ("unchanged").
3. Otherwise only ``UID SEARCH UID <old UIDNEXT>:*`` for new messages; when
   the count still does not match EXISTS something was expunged, so one
   ``UID SEARCH ALL`` finds what vanished ("delta").
4. With CONDSTORE, flag changes come from
   ``UID FETCH 1:<old UIDNEXT-1> (FLAGS) (CHANGEDSINCE <old modseq>)``
   (RFC 7162 §3.1.4). When no HIGHESTMODSEQ was stored yet, the flags of the
   UIDs the index already holds are fetched once, so the index starts from a
   known modseq.

Without CONDSTORE the flags are reported as not fresh and the caller keeps
its old behaviour for them. Nothing here touches a database; the caller
persists the returned state and applies the flag and vanish deltas.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Iterable

MODE_UNCHANGED = "unchanged"
MODE_DELTA = "delta"
MODE_FULL = "full"


@dataclass(frozen=True)
class FolderState:
    uidvalidity: int | None = None
    uidnext: int | None = None
    highestmodseq: int | None = None
    exists: int | None = None
    uids: tuple[int, ...] | None = None

    @classmethod
    def from_select(cls, select_info: dict | None) -> "FolderState":
        """The server's state from an IMAPClient ``select_folder`` result."""
        info = select_info or {}

        def number(key: bytes) -> int | None:
            value = info.get(key)
            return value if isinstance(value, int) and not isinstance(value, bool) else None

        return cls(
            uidvalidity=number(b"UIDVALIDITY"),
            uidnext=number(b"UIDNEXT"),
            highestmodseq=number(b"HIGHESTMODSEQ"),
            exists=number(b"EXISTS"),
        )


@dataclass
class SyncResult:
    mode: str
    """How the UID list was obtained: unchanged, delta or full."""
    uids: list[int]
    """Every UID in the folder, ascending."""
    new_uids: list[int] = field(default_factory=list)
    vanished: list[int] = field(default_factory=list)
    flags: dict[int, str] = field(default_factory=dict)
    """UID → FLAGS text for messages whose flags changed (CONDSTORE only)."""
    flags_fresh: bool = False
    """True when every flag in the index is current as of this sync."""
    state: FolderState = field(default_factory=FolderState)
    """What to store for the next sync."""


def flags_text(flags: Iterable) -> str:
    """FLAGS as the space-separated text the index stores."""
    return " ".join(f.decode(errors="replace") if isinstance(f, bytes) else str(f) for f in flags or ())


def encode_uid_set(uids: Iterable[int]) -> str:
    """Compact IMAP sequence-set text: ``[1, 2, 3, 7]`` → ``"1:3,7"``."""
    out: list[str] = []
    run_start = prev = None
    for uid in sorted(set(int(u) for u in uids)):
        if prev is not None and uid == prev + 1:
            prev = uid
            continue
        if run_start is not None:
            out.append(str(run_start) if run_start == prev else f"{run_start}:{prev}")
        run_start = prev = uid
    if run_start is not None:
        out.append(str(run_start) if run_start == prev else f"{run_start}:{prev}")
    return ",".join(out)


def decode_uid_set(text: str | None) -> tuple[int, ...] | None:
    """Inverse of :func:`encode_uid_set`; None for missing or malformed text."""
    if text is None:
        return None
    text = str(text).strip()
    if not text:
        return ()
    out: list[int] = []
    try:
        for part in text.split(","):
            lo, sep, hi = part.partition(":")
            if sep:
                a, b = int(lo), int(hi)
                if a > b:
                    return None
                out.extend(range(a, b + 1))
            else:
                out.append(int(lo))
    except ValueError:
        return None
    return tuple(sorted(set(out)))


def _stored_valid(current: FolderState, stored: FolderState | None) -> bool:
    return (
        stored is not None
        and current.uidvalidity is not None
        and stored.uidvalidity == current.uidvalidity
        and stored.uids is not None
    )


def can_sync(current: FolderState, stored: FolderState | None) -> bool:
    """Whether :func:`synchronize` can run without a full ``UID SEARCH ALL``
    being its only option (a stored UID list for this UIDVALIDITY)."""
    return _stored_valid(current, stored)


def synchronize(
    session,
    current: FolderState,
    stored: FolderState | None,
    *,
    condstore: bool,
    indexed_uids: Callable[[], Iterable[int]] | None = None,
) -> SyncResult | None:
    """Bring the folder's UID list (and with CONDSTORE its flags) up to date.

    ``session`` is an :class:`src.email_imap.ImapSession` with the folder
    selected; ``current`` comes from that SELECT. ``indexed_uids`` returns the
    UIDs the caller's index holds, for the first CONDSTORE flag baseline.
    Returns None when a needed ``UID SEARCH`` is refused (the caller falls
    back to its old path)."""
    if current.uidvalidity is None:
        return None
    valid = _stored_valid(current, stored)
    mode = MODE_FULL
    new_uids: list[int] = []
    vanished: list[int] = []

    if valid:
        assert stored is not None and stored.uids is not None
        same_list = (
            current.uidnext is not None
            and current.uidnext == stored.uidnext
            and current.exists is not None
            and current.exists == len(stored.uids)
        )
        if same_list:
            uids = list(stored.uids)
            mode = MODE_UNCHANGED
        else:
            known = set(stored.uids)
            if (
                current.uidnext is not None and stored.uidnext is not None
                and current.uidnext > stored.uidnext
            ):
                found = session.try_search(f"UID {stored.uidnext}:*")
                if found is None:
                    return None
                # ``n:*`` also matches the highest UID when it is below n.
                new_uids = sorted(int(u) for u in found if int(u) >= stored.uidnext and int(u) not in known)
                known.update(new_uids)
            if current.exists is not None and len(known) == current.exists:
                uids = sorted(known)
                mode = MODE_DELTA
            else:
                everything = session.try_search("ALL")
                if everything is None:
                    return None
                uids = sorted(int(u) for u in everything)
                current_set = set(uids)
                vanished = sorted(known - current_set)
                new_uids = sorted(current_set - set(stored.uids))
                mode = MODE_DELTA
    else:
        everything = session.try_search("ALL")
        if everything is None:
            return None
        uids = sorted(int(u) for u in everything)
    indexed_cache: list[int] | None = None

    def indexed() -> list[int]:
        nonlocal indexed_cache
        if indexed_cache is None:
            indexed_cache = sorted(int(u) for u in (indexed_uids() if indexed_uids else ()))
        return indexed_cache

    if mode == MODE_FULL:
        # A full listing is authoritative: index rows it lacks were expunged.
        vanished = sorted(set(indexed()) - set(uids))

    flags: dict[int, str] = {}
    flags_fresh = False
    if condstore and current.highestmodseq is not None:
        if valid and stored.highestmodseq is not None:
            if current.highestmodseq == stored.highestmodseq:
                flags_fresh = True
            else:
                upto = (stored.uidnext or 1) - 1
                changed = {} if upto < 1 else session.flags_changed_since(stored.highestmodseq, f"1:{upto}")
                if changed is not None:
                    flags = {uid: flags_text(value) for uid, value in changed.items()}
                    flags_fresh = True
        else:
            # No modseq baseline yet: read the flags the index holds once.
            wanted = set(uids)
            have = [u for u in indexed() if u in wanted]
            changed = session.flags_for(have) if have else {}
            if changed is not None:
                flags = {uid: flags_text(value) for uid, value in changed.items()}
                flags_fresh = True

    state = FolderState(
        uidvalidity=current.uidvalidity,
        uidnext=current.uidnext,
        # Only a modseq whose flag changes were applied may be stored.
        highestmodseq=current.highestmodseq if flags_fresh else None,
        exists=len(uids),
        uids=tuple(uids),
    )
    return SyncResult(
        mode=mode,
        uids=uids,
        new_uids=new_uids,
        vanished=vanished,
        flags=flags,
        flags_fresh=flags_fresh,
        state=state,
    )

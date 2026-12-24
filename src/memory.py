"""Saved memories: the store, its history, and keyword matching.

Memories are rows of ``memory_items`` in the main database. See
docs/theseus/decisions/0006-information-contract.md. Each change is one
transaction on the rows it concerns, so writers cannot undo each other's work,
and a trigger records it in the change log that the search index follows
(src/memory_vector.py). No caller has to tell the index.

Callers name an owner by username. The rows hold the permanent account ID.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
import logging
import re
import threading
import time
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple, Union
import uuid

from sqlalchemy import and_, delete, false, func, or_, select, true, update
from sqlalchemy.exc import SQLAlchemyError

from core import database
from core.database import MemoryItem, MemoryTidyMark, MemoryVersion
from core.memory_move import forget_backup, forget_in_backup, row_values, storable
from src.constants import MEMORY_RECALL_COUNT
from src.information.access import Origin
from src.information.change import HistoryKind
from src.information.ref import ItemCheck, ItemRef, ItemState, content_version
from src.owner_identity import auth_disabled, is_default_local_owner, is_request_sentinel_owner, owner_key

logger = logging.getLogger(__name__)

# General facts are included only when this similar to the message.
_FACT_SIMILARITY_THRESHOLD = 0.4
_DEFAULT_RELEVANCE_THRESHOLD = 0.05
_DEFAULT_MAX_RELEVANT = MEMORY_RECALL_COUNT


class MemoryStoreUnreadable(RuntimeError):
    """The memories could not be read or written. Never treat it as "no memories"."""


class MemoryOwnerUnknown(RuntimeError):
    """The account to save a memory for does not exist, or is being deleted."""


class MemoriesChanged(RuntimeError):
    """The memories are no longer the ones a tidy was worked out from."""


# Set after every change, in this process, to wake the search index.
memories_changed = threading.Event()

# Settings, also available as preferences of a user, which win. 0 keeps everything.
HISTORY_KEEP_KEY = "memory_history_keep"
HISTORY_DAYS_KEY = "memory_history_days"
_DAY_SECONDS = 86_400
# A date a person knows: a year, a month or a day.
_DATE = re.compile(r"\d{4}(-\d{2}(-\d{2})?)?")
# IDs per statement, below the limit of older SQLite versions.
_ID_BATCH = 500


def _limit(key: str, username: Optional[str]) -> int:
    from src.settings import DEFAULT_SETTINGS, get_setting

    value = None
    if username:
        from routes.prefs_routes import _load_for_user
        value = (_load_for_user(username) or {}).get(key)
    if value in (None, ""):
        value = get_setting(key, DEFAULT_SETTINGS[key])
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_SETTINGS[key]


def memory_version(text: str, category: str) -> str:
    """The version of a memory: a fingerprint of what a reader sees."""
    return content_version({"text": text, "category": category})


@dataclass(frozen=True)
class Scope:
    """Whose memories a call is about. ``account_id`` "" means "no account"."""

    everyone: bool = False
    account_id: str = ""
    # Nobody's: nothing is visible. Used for a caller without an account.
    nothing: bool = False
    # For writes: the owner name to keep when no account has it.
    unclaimed_name: Optional[str] = None
    # Why nothing may be saved for this owner, if so.
    refused: str = ""

    def visible(self):
        """The condition for the memories in this scope."""
        if self.everyone:
            return true()
        if self.nothing:
            return false()
        return MemoryItem.account_id == self.account_id


EVERYONE = Scope(everyone=True)
UNASSIGNED = Scope()
Owner = Union[str, Scope, None]


def tokenize(text: str) -> List[str]:
    """Simple tokenizer that splits on whitespace and removes punctuation."""
    return [word.strip('.,!?";') for word in text.split()]

def get_text_similarity(text1: str, text2: str) -> float:
    """Calculate Jaccard similarity between two texts."""
    if not text1 or not text2:
        return 0.0
    
    tokens1 = set(tokenize(text1.lower()))
    tokens2 = set(tokenize(text2.lower()))
    
    if not tokens1 and not tokens2:
        return 1.0
    if not tokens1 or not tokens2:
        return 0.0
        
    intersection = tokens1.intersection(tokens2)
    union = tokens1.union(tokens2)
    
    return len(intersection) / len(union)

class MemoryManager:
    """All reads and writes of saved memories. Safe to call from any thread.

    Synchronous, and a write may wait for SQLite's write lock.
    """

    def __init__(self, session_factory: Optional[Callable[[], Any]] = None, auth: Any = None):
        self._factory = session_factory
        self._auth_manager = auth

    # ── Transactions and owners ──

    @contextmanager
    def session(self, *, write: bool = False):
        """One transaction. A write holds SQLite's lock from its first read."""
        db = (self._factory or database.SessionLocal)()
        try:
            if write and db.get_bind().dialect.name == "sqlite":
                db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except SQLAlchemyError as e:
            db.rollback()
            raise MemoryStoreUnreadable(f"The memory store is not available: {type(e).__name__}") from e
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @contextmanager
    def _write(self):
        with self.session(write=True) as db:
            yield db
        memories_changed.set()

    def _auth(self):
        if self._auth_manager is None:
            from core.auth import get_auth_manager
            return get_auth_manager()
        return self._auth_manager

    def scope(self, owner: Owner) -> Scope:
        """Whose memories ``owner`` may see and add to.

        With sign-in off there is one person, who sees everything. With it on,
        an account sees its own, and a memory without an account is hidden until
        it is assigned. Before the first account exists, the one person setting
        up sees those without an account.
        """
        if isinstance(owner, Scope):
            return owner
        name = owner_key(owner)
        if is_default_local_owner(name):
            name = None
        account = self._auth().account_for_username(name) if name else None
        if auth_disabled():
            if account is not None and not account.active:
                account = None
            return Scope(everyone=True, account_id=account.id if account else "",
                         unclaimed_name=None if account or is_request_sentinel_owner(name) else name)
        if account is not None:
            if account.active:
                return Scope(account_id=account.id)
            return Scope(nothing=True, refused=f"The account {name} is being deleted")
        if name is None:
            return Scope(nothing=bool(self._auth().accounts()))
        if is_request_sentinel_owner(name):
            return Scope(nothing=True, unclaimed_name=name)
        return Scope(nothing=True, refused=f"There is no account named {name}")

    def _still_open(self, scope: Scope) -> None:
        """Called after a new row is written and before it is committed.

        A deletion marks the account first and removes its rows afterwards, so
        a row that passes this is either removed by it or belongs to a live account.
        """
        if scope.account_id:
            account = self._auth().account_for_id(scope.account_id)
            if account is None or not account.active:
                raise MemoryOwnerUnknown("The account is being deleted")

    def owner_columns(self, name: str) -> Dict[str, Optional[str]]:
        """The columns that say whose a row is, also for a name without an account."""
        account = self._auth().account_for_username(owner_key(name))
        return {"account_id": account.id if account else "", "unclaimed_name": None if account else owner_key(name)}

    def _names(self) -> Dict[str, str]:
        return {account.id: account.username for account in self._auth().accounts()}

    @staticmethod
    def _entry(row: MemoryItem, names: Mapping[str, str]) -> Dict[str, Any]:
        """The form callers and exports use. Keys without a value are left out."""
        entry = dict(row.extra or {})
        entry.update(
            id=row.id, text=row.text, timestamp=row.timestamp, source=row.source,
            category=row.category, uses=row.uses, pinned=bool(row.pinned), revision=row.revision,
        )
        optional = {
            "owner": names.get(row.account_id), "unclaimed_owner": row.unclaimed_name,
            "session_id": row.session_id, "true_from": row.true_from, "true_until": row.true_until,
            "replaced_at": row.replaced_at, "replaced_by": row.replaced_by, "keep": row.keep or None,
        }
        entry.update({key: value for key, value in optional.items() if value is not None})
        return entry

    # ── Reading ──

    def load(self, owner: Owner = None) -> List[Dict]:
        """The current memories ``owner`` may see, in the order they were added.

        Raises MemoryStoreUnreadable when they cannot be read.
        """
        scope = self.scope(owner)
        if scope.nothing:
            return []
        with self.session() as db:
            return self._load(db, scope)

    def _load(self, db, scope: Scope) -> List[Dict]:
        names = self._names()
        rows = db.scalars(
            select(MemoryItem).where(scope.visible(), MemoryItem.replaced_at.is_(None))
            .order_by(MemoryItem.added_at, MemoryItem.id))
        return [self._entry(row, names) for row in rows]

    def load_all(self) -> List[Dict]:
        """Every account's memories, for administration."""
        return self.load(EVERYONE)

    def _find(self, db, memory_id: str, scope: Scope) -> Optional[MemoryItem]:
        return db.scalars(
            select(MemoryItem).where(MemoryItem.id == memory_id, scope.visible()).with_for_update()
        ).first()

    def get(self, memory_id: str, owner: Owner = None) -> Optional[Dict]:
        """A memory ``owner`` may see, also one that was put away."""
        with self.session() as db:
            row = self._find(db, memory_id, self.scope(owner))
            return self._entry(row, self._names()) if row else None

    def past(self, owner: Owner = None) -> List[Dict]:
        """What can be brought back, newest first: memories that tidying put
        away, and what edited memories said before (those have a ``revision``)."""
        scope = self.scope(owner)
        with self.session() as db:
            found = [
                {"id": row.id, "text": row.text, "category": row.category, "ended_at": row.replaced_at}
                for row in db.scalars(select(MemoryItem).where(
                    scope.visible(), MemoryItem.replaced_at.is_not(None)))
            ]
            for version, now in db.execute(
                select(MemoryVersion, MemoryItem.text).join(MemoryItem).where(scope.visible())
            ):
                found.append({
                    "id": version.memory_id, "revision": version.revision, "text": version.text,
                    "category": version.category, "kind": version.kind, "ended_at": version.ended_at,
                    "current_text": now,
                })
        found.sort(key=lambda e: (e["ended_at"], e.get("revision", 0)), reverse=True)
        return found

    def check(self, refs: Iterable[ItemRef], owner: Owner = None) -> List[ItemCheck]:
        """Whether what these references name is still what ``owner`` would see."""
        refs = list(refs)
        ids = [ref.id for ref in refs if ref.kind == "memory"]
        found: Dict[str, Tuple[str, str]] = {}
        try:
            scope = self.scope(owner)
            with self.session() as db:
                for start in range(0, len(ids), _ID_BATCH):
                    for row in db.execute(select(
                        MemoryItem.id, MemoryItem.text, MemoryItem.category, MemoryItem.revision,
                    ).where(MemoryItem.id.in_(ids[start:start + _ID_BATCH]), scope.visible(),
                            MemoryItem.replaced_at.is_(None))):
                        found[row.id] = (memory_version(row.text, row.category), str(row.revision))
        except Exception as e:
            logger.error("Memories could not be checked: %s", e)
            return [ItemCheck(ref, ItemState.UNAVAILABLE) for ref in refs]
        return [
            ItemCheck.compare(ref, *(found.get(ref.id, (None, "")) if ref.kind == "memory" else (None, "")))
            for ref in refs
        ]

    # ── Writing ──

    def add(self, text: str, *, owner: Owner = None, source: str = "user", category: str = "fact",
            session_id: Optional[str] = None, pinned: bool = False,
            metadata: Optional[Mapping[str, Any]] = None) -> Dict:
        """Save a new memory and return it.

        Raises MemoryOwnerUnknown when the owner's account is gone.
        """
        entry = {"text": text.strip(), "source": source, "category": category,
                 "session_id": session_id, "pinned": pinned}
        if metadata:
            entry["metadata"] = dict(metadata)
        if not entry["text"]:
            raise ValueError("Memory text cannot be empty")
        return self.add_many([entry], owner=owner)[0]

    def add_many(self, entries: Sequence[Mapping[str, Any]], *, owner: Owner = None,
                 learned: bool = True) -> List[Dict]:
        """Save entries in the form :meth:`load` returns, all or none.

        With sign-in off, an entry's own ``owner`` is kept.
        ``learned`` False is for copies of memories that existed before.
        """
        scope = self.scope(owner)
        if scope.refused:
            raise MemoryOwnerUnknown(scope.refused)
        now = time.time()
        targets = []
        with self._write() as db:
            rows = []
            for number, entry in enumerate(entries):
                target = scope
                if scope.everyone and entry.get("owner"):
                    target = self.scope(entry["owner"])
                    if target.refused:
                        # Kept under its name for an administrator to assign.
                        target = Scope(unclaimed_name=owner_key(entry["owner"]))
                own = {k: v for k, v in entry.items() if k not in (
                    "unclaimed_owner", "revision", "true_from", "true_until", "replaced_at", "replaced_by", "keep")}
                own["id"] = entry.get("id")
                if not isinstance(own["id"], str) or not own["id"] or db.get(MemoryItem, own["id"]):
                    own["id"] = str(uuid.uuid4())
                row = MemoryItem(**row_values(
                    own, account_id=target.account_id, unclaimed_name=target.unclaimed_name,
                    now=now + number / 1_000_000, learned=learned))
                row.true_from, row.true_until = entry.get("true_from"), entry.get("true_until")
                db.add(row)
                db.flush()
                rows.append(row)
                targets.append(target)
            for target in set(targets):
                self._still_open(target)
            names = self._names()
            return [self._entry(row, names) for row in rows]

    def edit(self, memory_id: str, *, owner: Owner = None, text: Optional[str] = None,
             category: Optional[str] = None, origin: Origin = Origin.PERSON,
             kind: HistoryKind = HistoryKind.REVISION, since: Optional[str] = None,
             automatic: bool = False) -> Optional[Dict]:
        """Change what a memory says and keep what it said before.

        ``kind`` says why, when somebody knows: a TRANSITION means the world
        changed (``since`` is the ISO date, if known), a CORRECTION that the old
        text was never true. ``automatic`` is for software acting on its own. It
        may only change what software wrote, never what a person said.
        Returns None when ``owner`` has no such memory or it may not be changed.
        """
        kind = HistoryKind(kind)
        if kind is HistoryKind.OBSERVATION:
            raise ValueError("an observation does not replace what was known")
        if since is not None and (kind is not HistoryKind.TRANSITION or not _DATE.fullmatch(since)):
            raise ValueError("since is an ISO date and belongs to a transition")
        if text is not None and not text.strip():
            raise ValueError("Memory text cannot be empty")
        with self._write() as db:
            row = self._find(db, memory_id, self.scope(owner))
            if row is None or row.replaced_at is not None:
                return None
            if automatic and row.origin != Origin.MODEL.value:
                return None
            self._rewrite(db, row, text=text, category=category, origin=origin, kind=kind, since=since)
            self._prune(db, row.account_id)
            return self._entry(row, self._names())

    @staticmethod
    def _rewrite(db, row: MemoryItem, *, text: Optional[str], category: Optional[str],
                 origin: Optional[Origin], kind: HistoryKind = HistoryKind.REVISION,
                 since: Optional[str] = None) -> bool:
        text = row.text if text is None else storable(text.strip())
        category = storable(category) if category else row.category
        if (text, category) == (row.text, row.category):
            return False
        now = int(time.time())
        db.add(MemoryVersion(
            memory_id=row.id, revision=row.revision, text=row.text, category=row.category,
            origin=row.origin, kind=kind.value, timestamp=row.timestamp, ended_at=now,
            true_from=row.true_from,
            true_until=since if kind is HistoryKind.TRANSITION else row.true_until,
        ))
        if kind is HistoryKind.TRANSITION:
            row.true_from, row.true_until = since, None
        row.text, row.category, row.timestamp = text, category, now
        row.revision += 1
        if origin is not None:
            row.origin = Origin(origin).value
        db.flush()
        return True

    def set_pinned(self, memory_id: str, pinned: bool, *, owner: Owner = None) -> bool:
        with self._write() as db:
            row = self._find(db, memory_id, self.scope(owner))
            if row is None or row.replaced_at is not None:
                return False
            row.pinned = bool(pinned)
            return True

    def increment_uses(self, ids: List[str]) -> None:
        """Count that these memories were put into a chat's context."""
        ids = sorted({i for i in ids or [] if i})
        if not ids:
            return
        try:
            with self.session(write=True) as db:
                for start in range(0, len(ids), _ID_BATCH):
                    db.execute(update(MemoryItem).where(MemoryItem.id.in_(ids[start:start + _ID_BATCH]))
                               .values(uses=MemoryItem.uses + 1).execution_options(synchronize_session=False))
        except MemoryStoreUnreadable as e:
            # The memories are in the context already; a count isn't worth the reply.
            logger.warning("The use of %d memories was not counted: %s", len(ids), e)

    def delete(self, memory_id: str, *, owner: Owner = None) -> Optional[Dict]:
        """Delete a memory with its history. Returns what it was, or None."""
        with self._write() as db:
            row = self._find(db, memory_id, self.scope(owner))
            if row is None:
                return None
            entry = self._entry(row, self._names())
            self._delete(db, [row.id])
            return entry

    @staticmethod
    def _delete(db, ids: Sequence[str]) -> None:
        """Remove rows; their history goes with them. The old file first: when
        that fails, nothing is deleted and the caller can try again."""
        forget_in_backup(ids)
        for start in range(0, len(ids), _ID_BATCH):
            db.execute(delete(MemoryItem).where(MemoryItem.id.in_(ids[start:start + _ID_BATCH]))
                       .execution_options(synchronize_session=False))

    def delete_everything(self) -> int:
        """Every account's memories. Returns how many there were."""
        with self._write() as db:
            forget_backup()
            count = db.scalar(select(func.count()).select_from(MemoryItem))
            db.execute(delete(MemoryItem))
            db.execute(delete(MemoryTidyMark))
            return count

    # ── Tidying, and bringing back ──

    def tidy(self, owner: Owner, before: Sequence[Mapping[str, Any]],
             rewritten: Mapping[str, Tuple[str, str]], put_away: Mapping[str, Optional[str]]) -> None:
        """Apply the result of a tidy. Nothing is erased; see :meth:`past`.

        ``before`` is what :meth:`load` returned when the tidy began. If those
        memories changed since, MemoriesChanged is raised and nothing is done.
        ``rewritten`` maps IDs to new text and category, and ``put_away`` maps
        IDs to the memory that says the same, or None when that is not known.
        """
        scope = self.scope(owner)

        def seen(entries):
            return {e["id"]: (e["text"], e["category"], bool(e.get("pinned")), bool(e.get("keep")))
                    for e in entries}

        with self._write() as db:
            if seen(self._load(db, scope)) != seen(before):
                raise MemoriesChanged("The memories changed while they were being tidied")
            now = int(time.time())
            accounts = set()
            for memory_id in {*rewritten, *put_away}:
                row = self._find(db, memory_id, scope)
                if row is None or row.keep:
                    continue
                accounts.add(row.account_id)
                if memory_id in put_away:
                    row.replaced_at, row.replaced_by = now, put_away[memory_id]
                else:
                    text, category = rewritten[memory_id]
                    self._rewrite(db, row, text=text, category=category, origin=None)
            db.flush()
            for account_id in accounts:
                self._prune(db, account_id)

    def bring_back(self, memory_id: str, *, owner: Owner = None,
                   revision: Optional[int] = None) -> Optional[Dict]:
        """Return a memory that was put away, or the words it had at ``revision``.

        Tidying leaves it alone from then on. Returns None when there is no such
        memory or version.
        """
        with self._write() as db:
            row = self._find(db, memory_id, self.scope(owner))
            if row is None or (revision is None and row.replaced_at is None):
                return None
            if revision is not None:
                version = db.get(MemoryVersion, (memory_id, revision))
                if version is None:
                    return None
                self._rewrite(db, row, text=version.text, category=version.category,
                              origin=Origin(version.origin))
            row.replaced_at = row.replaced_by = None
            row.keep = True
            db.flush()
            self._prune(db, row.account_id)
            return self._entry(row, self._names())

    def tidy_mark(self, owner: Owner) -> Optional[str]:
        with self.session() as db:
            mark = db.get(MemoryTidyMark, self.scope(owner).account_id)
            return mark.fingerprint if mark else None

    def set_tidy_mark(self, owner: Owner, fingerprint: str) -> None:
        scope = self.scope(owner)
        with self.session(write=True) as db:
            db.merge(MemoryTidyMark(account_id=scope.account_id, fingerprint=fingerprint))
            db.flush()
            self._still_open(scope)

    # ── Limits on history ──

    def _prune(self, db, account_id: str) -> None:
        """Forget the oldest history of an account beyond its limits, if it has any."""
        username = self._names().get(account_id)
        keep, days = _limit(HISTORY_KEEP_KEY, username), _limit(HISTORY_DAYS_KEY, username)
        if not keep and not days:
            return
        oldest = int(time.time()) - days * _DAY_SECONDS if days else None
        past = [(when, 0, memory_id) for memory_id, when in db.execute(
            select(MemoryItem.id, MemoryItem.replaced_at).where(
                MemoryItem.account_id == account_id, MemoryItem.replaced_at.is_not(None)))]
        past += [(when, revision, memory_id) for memory_id, revision, when in db.execute(
            select(MemoryVersion.memory_id, MemoryVersion.revision, MemoryVersion.ended_at)
            .join(MemoryItem).where(MemoryItem.account_id == account_id))]
        past.sort(reverse=True)
        doomed = [entry for number, entry in enumerate(past)
                  if (keep and number >= keep) or (oldest is not None and entry[0] < oldest)]
        self._delete(db, [memory_id for _, revision, memory_id in doomed if not revision])
        for _, revision, memory_id in doomed:
            if revision:
                db.execute(delete(MemoryVersion).where(
                    MemoryVersion.memory_id == memory_id, MemoryVersion.revision == revision
                ).execution_options(synchronize_session=False))

    def prune_history(self) -> None:
        """Apply the limits to every account, for what only grew old."""
        for account_id in self._account_ids():
            with self._write() as db:
                self._prune(db, account_id)

    def _account_ids(self) -> List[str]:
        with self.session() as db:
            return list(db.scalars(select(MemoryItem.account_id).distinct()))

    # ── Accounts ──

    def accounts_with_memories(self) -> List[Tuple[Optional[str], Scope]]:
        """Each person's memories apart, as ``(username, scope)``, for work that
        no user started. With sign-in on, unassigned ones are left out."""
        if auth_disabled():
            return [(None, EVERYONE)]
        names = self._names()
        return [(names[i], Scope(account_id=i)) for i in self._account_ids() if i in names]

    def unassigned(self) -> List[Tuple[str, int]]:
        """The names or old account IDs of memories no account has, and how many.
        "" stands for those that never had an owner."""
        names = self._names()
        counts: Dict[str, int] = {}
        with self.session() as db:
            for account_id, name, count in db.execute(
                select(MemoryItem.account_id, MemoryItem.unclaimed_name, func.count())
                .group_by(MemoryItem.account_id, MemoryItem.unclaimed_name)
            ):
                if account_id not in names:
                    key = account_id or name or ""
                    counts[key] = counts.get(key, 0) + count
        return sorted(counts.items())

    def assign(self, unassigned: str, username: str) -> int:
        """Give memories listed by :meth:`unassigned` to an account."""
        scope = self.scope(username)
        if scope.refused or not scope.account_id:
            raise MemoryOwnerUnknown(scope.refused or "Name an existing account")
        if unassigned in self._names():
            raise ValueError("Those memories belong to an account")
        no_account = MemoryItem.account_id == ""
        if unassigned:
            which = or_(MemoryItem.account_id == unassigned,
                        and_(no_account, MemoryItem.unclaimed_name == unassigned))
        else:
            which = and_(no_account, MemoryItem.unclaimed_name.is_(None))
        with self._write() as db:
            count = db.execute(update(MemoryItem).where(which).values(
                account_id=scope.account_id, unclaimed_name=None,
            ).execution_options(synchronize_session=False)).rowcount
            self._still_open(scope)
            return count

    def claim_ownerless(self, owner: str) -> int:
        """Give the memories that never had an owner to ``owner``."""
        return self.assign("", owner)

    def purge_account(self, username: str, account_id: str = "") -> int:
        """Delete all of a removed account's memories, history and index entries.

        ``username`` can also be a name that no account has, to clear what is
        left under it. Raises when anything could not be deleted.
        """
        from src.index_purge import delete_memory_vectors

        name = owner_key(username)
        account = None if account_id else self._auth().account_for_username(name)
        account_id = account.id if account else account_id
        which = and_(MemoryItem.account_id == "", MemoryItem.unclaimed_name == name)
        if account_id:
            which = or_(which, MemoryItem.account_id == account_id)
        with self._write() as db:
            ids = list(db.scalars(select(MemoryItem.id).where(which)))
            # The index first. What it is given from now on, it removes again
            # when it follows the log.
            delete_memory_vectors(ids, account_id)
            self._delete(db, ids)
            if account_id:
                db.execute(delete(MemoryTidyMark).where(MemoryTidyMark.account_id == account_id))
        return len(ids)

    # ── Text ──

    def extract_memory_from_chat(self, chat_history: List[Dict], session_id: str = None) -> List[Dict]:
        """
        Extract memory entries from chat history as a fallback when LLM fails.
        
        Args:
            chat_history: List of chat messages with 'role' and 'content' keys
            session_id: Optional session ID to associate with extracted memories
            
        Returns:
            List of memory entries with text, timestamp, and optional session_id
        """
        memories = []
        
        for msg in chat_history:
            if not isinstance(msg, dict):
                continue
            if msg.get("role") == "assistant":
                content = str(msg.get("content", ""))
                lines = content.split('\n')
                
                for line in lines:
                    line = line.strip()
                    # Look for bullet points or numbered lists that might contain memories
                    if re.match(r'^[-*•]|\d+\.', line):
                        # Extract the text after the bullet/number. Group both
                        # markers so the capture applies to either — the previous
                        # `^[-*•]|\d+\.\s*(.*)` put the group on the numbered branch
                        # only, so a bullet line matched with group(1)=None and
                        # crashed on .strip().
                        text_match = re.match(r'^(?:[-*•]|\d+\.)\s*(.*)', line)
                        if text_match:
                            text = text_match.group(1).strip()
                            if text:
                                memories.append({
                                    "text": text,
                                    "timestamp": int(datetime.now().timestamp()),
                                    "session_id": session_id
                                })
                    # If we see a heading that suggests memories
                    elif re.search(r'memory|fact|note|remember', line, re.I):
                        pass
                    # If we see a clear separator or end
                    elif re.match(r'^={3,}|-{3,}|_{3,}', line):
                        pass
                        
        return memories
        
    def process_inline_memory_command(self, message: str) -> Tuple[bool, str]:
        """
        Check if a message is an inline memory command (e.g. "remember: X").
        
        Args:
            message: The user message to check
            
        Returns:
            Tuple of (is_command, extracted_text) where is_command is True if 
            the message matches the memory command pattern
        """
        # Pattern for memory commands: "remember: X", "memorize: X", "save: X", etc.
        pattern = r'^(?:remember|memorize|save|note|store)[:\-]?\s+(.+)$'
        match = re.match(pattern, message.strip(), re.IGNORECASE)
        
        if match:
            return True, match.group(1).strip()
        else:
            return False, ""
    
    def find_duplicates(self, text: str, entries: List[Dict] = None) -> List[Dict]:
        """Find duplicate memory entries based on text content."""
        if entries is None:
            entries = self.load_all()
            
        text_lower = text.strip().lower()
        return [entry for entry in entries if entry["text"].lower() == text_lower]
            
    def categorize_memory_by_relevance(self, message: str, memories: list):
        """Categorize memories by type and relevance"""
        categories = {
            "contacts": [],
            "preferences": [],
            "facts": [],
            "tasks": []
        }
        
        msg_lower = message.lower()
        
        for mem in memories:
            text_lower = mem["text"].lower()
            
            # Contact info
            if any(word in text_lower for word in ["phone", "email", "address", "lives", "works"]):
                if any(word in msg_lower for word in ["contact", "phone", "address", "email"]):
                    categories["contacts"].append(mem)
            
            # Personal preferences
            elif any(word in text_lower for word in ["likes", "dislikes", "prefers", "favorite"]):
                if any(word in msg_lower for word in ["like", "prefer", "favorite", "want"]):
                    categories["preferences"].append(mem)
            
            # Tasks and todos
            elif any(word in text_lower for word in ["todo", "task", "remind", "meeting"]):
                if any(word in msg_lower for word in ["todo", "task", "schedule", "remind"]):
                    categories["tasks"].append(mem)
            
            # General facts - only if very relevant
            else:
                if get_text_similarity(message, mem["text"]) > _FACT_SIMILARITY_THRESHOLD:
                    categories["facts"].append(mem)
        
        return categories

    def get_relevant_memories(self, query: str, memories: list, threshold: float = _DEFAULT_RELEVANCE_THRESHOLD, max_items: int = _DEFAULT_MAX_RELEVANT):
        """Get memories that are relevant to the query based on text similarity and semantic keyword matching."""
        if not memories or not query.strip():
            return []
            
        # Define keyword categories for semantic matching
        identity_words = ["name", "called", "identity", "myself"]
        contact_words = ["phone", "email", "address", "contact", "number", "where", "located", "reach"]
        preference_words = ["like", "prefer", "favorite", "want", "love", "hate", "dislike", "enjoy", "interested"]
        task_words = ["todo", "task", "remind", "meeting", "appointment", "schedule", "deadline"]
        fact_words = ["what", "when", "where", "how", "why", "explain", "describe", "information", "know"]
        
        query_lower = query.lower()
        query_words = set(re.findall(r'\w+', query_lower))
        query_tokens = set(tokenize(query_lower))
        
        # Determine query type based on keywords
        query_type = None
        if query_words.intersection(identity_words) or re.search(r'\bwho\s+am\s+i\b', query_lower):
            query_type = "identity"
        elif query_words.intersection(contact_words):
            query_type = "contact"
        elif query_words.intersection(preference_words):
            query_type = "preference"
        elif query_words.intersection(task_words):
            query_type = "task"
        elif query_words.intersection(fact_words):
            query_type = "fact"
        
        relevant = []
        # Every memory participates in the same ranking and threshold check.
        # Query type is a scoring hint, not an unconditional insertion path.
        for memory in memories:
            memory_text = memory["text"].lower()
            # Check if this is an identity memory (contains name patterns or identity indicators)
            is_identity = any([
                re.search(r'\b[A-Z][a-z]+ [A-Z][a-z]+\b', memory["text"]),
                any(word in memory_text for word in ["name is", "i'm", "i am", "called", "my name", "named", "call me"])
            ])
            memory_tokens = set(tokenize(memory_text))
            
            # Calculate base Jaccard similarity
            if not query_tokens or not memory_tokens:
                continue
                
            base_similarity = len(query_tokens & memory_tokens) / len(query_tokens | memory_tokens)
            final_score = base_similarity
            
            # Apply boosts based on semantic matching
            if query_type == "identity" and is_identity:
                # Keep explicit name/identity recall useful without outranking
                # a closer textual match or bypassing the caller's threshold.
                final_score = max(final_score * 1.3, 0.6)
            elif query_type == "contact":
                # Boost memories with contact information
                has_contact_info = any(word in memory_text for word in ["@gmail.com", "@", ".com", 
                                                                     "phone", "number", "address", 
                                                                     "http", "www", "tel:"])
                if has_contact_info:
                    final_score *= 1.4  # 40% boost for contact-related memories
            
            elif query_type == "preference":
                # Boost memories with preference indicators
                has_preference = any(word in memory_text for word in ["like", "love", "hate", "dislike", 
                                                                   "prefer", "favorite", "enjoy", "interested"])
                if has_preference:
                    final_score *= 1.3  # 30% boost for preference-related memories
            
            elif query_type == "task":
                # Boost memories with task indicators
                has_task = any(word in memory_text for word in ["todo", "task", "remind", "meeting", 
                                                              "appointment", "schedule", "deadline", "need to"])
                if has_task:
                    final_score *= 1.3  # 30% boost for task-related memories
            
            # Always consider exact phrase matches as highly relevant
            if query.lower() in memory["text"].lower():
                final_score = max(final_score, 0.8)  # Ensure high relevance for exact matches
            
            # Include memory if it meets threshold after boosts
            if final_score >= threshold:
                relevant.append((final_score, memory))
        
        # Sort by final score (descending) and return top matches
        relevant.sort(key=lambda x: x[0], reverse=True)
        return [mem for _, mem in relevant[:max_items]]

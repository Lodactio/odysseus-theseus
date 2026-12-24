"""Where each account's library uploads are kept, and the move to that layout.

An account's uploads are in ``data/personal_uploads/<permanent account ID>/``,
so a rename moves nothing and no two accounts can share a folder. Uploads made
without an account are in ``local``.

Folders used to be named after the username, without accents and characters of
other scripts. "josé" and "jose" shared one, and every name with no Latin
letters used "unnamed". :func:`settle` moves the files out of those folders
once, and only where it is known whose they are:

1. The passages of an upload carry the account's name and the file.
2. A file without passages goes to the only account the folder can belong to,
   unless the folder holds a file of anyone else.

Every other file stays where it is. It was in no account's search results.

``library_folders.json`` keeps two things. Which accounts each old folder could
belong to is written down before any account can be renamed, removed or
created, because the names say nothing afterwards. The moves are written down
before the first one, so that an interrupted run is finished by the next.
"""
from __future__ import annotations

import functools
import json
import logging
import os
import re
import shutil
import threading
import uuid
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from core.atomic_io import atomic_write_json
from core.auth import Account
from src import constants
from src.index_purge import (
    apply_pending_library_purges,
    collections_of,
    purge_library_index,
    update_metadata,
)
from src.owner_identity import RESERVED_AUTH_USERNAMES, is_request_sentinel_owner
from src.path_confinement import canonical_root, confine
from src.upload_handler import secure_filename

logger = logging.getLogger(__name__)

LOCAL_FOLDER = "local"
# Uploads of the first versions lay directly in the uploads folder.
_LOOSE = ""
# The ending that makes the name of an upload unique.
_UNIQUE_NAME = re.compile(r"-[0-9a-f]{10}(\.[^.]*)?$")

# Held while files move, an account's library is deleted or its passages are
# renamed. Each reads the index first and writes to it later.
library_lock = threading.RLock()


def _root() -> str:
    return canonical_root(constants.PERSONAL_UPLOADS_DIR)


def _state_path() -> str:
    return os.path.join(constants.DATA_DIR, "library_folders.json")


def library_folder(account_id: str, user: str | None = None) -> str:
    """The upload folder of an account, or of a caller without one."""
    if account_id:
        name = account_id
    elif is_request_sentinel_owner(user):
        name = secure_filename(user.strip().lower())
    else:
        name = LOCAL_FOLDER
    return confine(_root(), name, allow_root=False)


def shown_names(paths: Iterable[str], accounts: Iterable[Account]) -> Dict[str, str]:
    """How to show library files to a person, by path.

    ``username/file``, or ``unassigned/old folder/file`` for one that was left
    in place because its account is not known. Files elsewhere are left out.
    """
    root = _root()
    usernames = {account.id: account.username for account in accounts}
    old = {name for name, entry in _read_state()["folders"].items() if entry["checked"]}
    names = {}
    for path in paths:
        folder, slash, rest = os.path.relpath(_real(path), root).partition(os.sep)
        if folder == os.pardir:
            continue
        if (folder if slash else _LOOSE) in old:
            folder = os.path.join("unassigned", folder)
        else:
            folder = usernames.get(folder, folder)
        names[path] = f"{folder}/{rest}" if slash else folder
    return names


# ---- Old folders ----

def _old_folder_name(username: str) -> str:
    return secure_filename(username.strip())[:80] or LOCAL_FOLDER


def _used_without_account(folder: str) -> bool:
    return folder == LOCAL_FOLDER or folder in RESERVED_AUTH_USERNAMES


def _is_uuid(name: str) -> bool:
    try:
        return str(uuid.UUID(name)) == name
    except ValueError:
        return False


def _read_state() -> Dict[str, Any]:
    try:
        with open(_state_path(), encoding="utf-8") as f:
            state = json.load(f)
    except FileNotFoundError:
        return {"folders": {}}
    if not isinstance(state, dict) or not isinstance(state.get("folders"), dict):
        raise ValueError("library_folders.json is damaged")
    return state


def _write_state(state: Dict[str, Any]) -> None:
    if state["folders"] or state.get("moves"):
        atomic_write_json(_state_path(), state, indent=2)
    elif os.path.exists(_state_path()):
        os.remove(_state_path())


def _old_folders(accounts: Sequence[Account]) -> Dict[str, List[str]]:
    """Every old folder on disk, with the accounts whose name leads to it."""
    root = _root()
    if not accounts or not os.path.isdir(root):
        return {}
    ids = {a.id for a in accounts}
    claims: Dict[str, List[str]] = {}
    for account in accounts:
        claims.setdefault(_old_folder_name(account.username), []).append(account.id)
    found: Dict[str, List[str]] = {}
    with os.scandir(root) as entries:
        for entry in entries:
            if entry.is_symlink():
                continue
            if entry.is_file():
                found[_LOOSE] = []
            elif entry.is_dir() and entry.name not in ids:
                claimed = claims.get(entry.name, [])
                # Without an account of that name, it is the ordinary folder of
                # callers without an account, or of an account not in auth.json.
                if claimed or not (_used_without_account(entry.name) or _is_uuid(entry.name)):
                    found[entry.name] = claimed
    return found


def record_old_folders(accounts: Sequence[Account]) -> Dict[str, Any]:
    """Write down which accounts each old folder can belong to, once.

    A folder that no account had a claim to is looked at again when one of its
    name exists. That is an account restored from a backup of ``auth.json``: a
    new account only gets the name after what was left under it is deleted.
    """
    with library_lock:
        state = _read_state()
        known = state["folders"]
        new = {name: ids for name, ids in _old_folders(accounts).items()
               if name not in known or (ids and not known[name]["accounts"])}
        if new:
            for name, ids in new.items():
                state["folders"][name] = {"accounts": ids, "checked": False}
            _write_state(state)
        return state


def _is_unsettled(state: Dict[str, Any]) -> bool:
    return bool(state.get("moves")) or not all(e["checked"] for e in state["folders"].values())


def unsettled(accounts: Sequence[Account]) -> bool:
    """Whether :func:`settle` has anything to do. Does not need the index."""
    return _is_unsettled(record_old_folders(accounts))


def _files_in(folder: str) -> List[str]:
    """The files of an old folder. Links are left alone."""
    top = os.path.join(_root(), folder) if folder else _root()
    if not folder:
        names = sorted(os.listdir(top)) if os.path.isdir(top) else []
        paths = [os.path.join(top, name) for name in names]
    else:
        paths = [os.path.join(r, name) for r, _dirs, names in os.walk(top) for name in sorted(names)]
    return [p for p in paths if os.path.isfile(p) and not os.path.islink(p)]


# ---- Whose file is it ----

@functools.lru_cache(maxsize=1024)
def _real_folder(folder: str) -> str:
    return os.path.realpath(folder)


def _real(path: str) -> str:
    """A path from the index or a listing, as the folders here are written."""
    folder, name = os.path.split(os.path.abspath(path))
    return os.path.join(_real_folder(folder), name)


class _Passages:
    """Which owner names the index has for a file."""

    def __init__(self, client):
        self._by_path: Dict[str, Set[str]] = {}
        self._by_name: Dict[str, Dict[str, Set[str]]] = {}
        from src.rag_vector import COLLECTION_NAME

        for collection in collections_of(client, COLLECTION_NAME):
            for meta in collection.get(include=["metadatas"]).get("metadatas") or []:
                self._add(meta or {})

    def _add(self, meta: Dict[str, Any]) -> None:
        source = meta.get("source")
        owner = str(meta.get("owner") or "").strip().lower()
        if not owner or not isinstance(source, str) or not source:
            return
        source = _real(source)
        self._by_path.setdefault(source, set()).add(owner)
        name = os.path.basename(source)
        if meta.get("stored_filename") == name and _UNIQUE_NAME.search(name):
            self._by_name.setdefault(name, {}).setdefault(source, set()).add(owner)

    def owners(self, path: str) -> Set[str]:
        found = set(self._by_path.get(path, ()))
        for owners in self._by_name.get(os.path.basename(path), {}).values():
            found |= owners
        return found

    def lost_sources(self, path: str) -> List[str]:
        """Paths the index still has for this file and that no longer exist.

        Renaming an account used to take along the files of the others in its
        folder, and left their passages pointing to the old place.
        """
        return [s for s in self._by_name.get(os.path.basename(path), {})
                if s != path and not os.path.exists(s)]


def _plan(
    folder: str, entry: Dict[str, Any], passages: _Passages, accounts: Sequence[Account], taken: Set[str],
) -> Tuple[Dict[str, str], Dict[str, str]]:
    """The moves out of one old folder: old path to new, and lost path to new."""
    by_name = {a.username: a for a in accounts}
    by_id = {a.id: a for a in accounts}
    files = _files_in(folder)
    owners = {path: passages.owners(path) for path in files}

    # Remember everyone whose file is in here. Until the last of them is gone,
    # what cannot be told apart may be theirs.
    named = {by_name[o].id for found in owners.values() for o in found if o in by_name}
    claims = list(entry["accounts"])
    entry["accounts"] = claims + sorted(named - set(claims))

    only = by_id.get(claims[0]) if len(claims) == 1 and not _used_without_account(folder) else None
    if only and any(found - {only.username} for found in owners.values()):
        only = None

    top = os.path.join(_root(), folder) if folder else _root()
    moves: Dict[str, str] = {}
    lost: Dict[str, str] = {}
    for path in files:
        found = owners[path]
        account = by_name.get(next(iter(found))) if len(found) == 1 else (only if not found else None)
        if account is None:
            continue
        target = os.path.join(library_folder(account.id), os.path.relpath(path, top))
        stem, ext = os.path.splitext(target)
        while target in taken or os.path.lexists(target):
            target = f"{stem}-{uuid.uuid4().hex[:10]}{ext}"
        taken.add(target)
        moves[path] = target
        for source in passages.lost_sources(path):
            lost[source] = target
    return moves, lost


# ---- Moving ----

def _remove_empty_folders(path: str) -> None:
    for root, _dirs, _files in os.walk(path, topdown=False):
        try:
            os.rmdir(root)
        except OSError:
            pass


def _finish_moves(client, state: Dict[str, Any], docs: Any) -> int:
    """Carry out the recorded moves. Safe to repeat from any point.

    Returns how many files could not be moved. They stay in place and their
    folder is looked at again next time.
    """
    from src.rag_vector import COLLECTION_NAME

    if not state.get("moves"):
        return 0
    root = _root()
    paths = dict(state.get("lost") or {})
    failed: Set[str] = set()
    for old, new in state["moves"].items():
        try:
            if os.path.lexists(old) and not os.path.lexists(new):
                os.makedirs(os.path.dirname(new), exist_ok=True)
                os.rename(old, new)
        except OSError as e:
            logger.error("A library file could not be moved to its account's folder: %s", e)
            failed.add(new)
            folder, slash, _rest = os.path.relpath(old, root).partition(os.sep)
            entry = state["folders"].get(folder if slash else _LOOSE)
            if entry:
                entry["checked"] = False
            continue
        if os.path.lexists(new):
            paths[old] = new
    paths = {old: new for old, new in paths.items() if new not in failed}

    for collection in collections_of(client, COLLECTION_NAME):
        rows = collection.get(include=["metadatas"])
        ids, changes = [], []
        for row_id, meta in zip(rows.get("ids") or [], rows.get("metadatas") or []):
            source = (meta or {}).get("source")
            new = paths.get(_real(source)) if isinstance(source, str) and source else None
            if new:
                ids.append(row_id)
                changes.append({"source": new, "directory": os.path.dirname(new)})
        update_metadata(collection, ids, changes)

    for folder in list(state["folders"]):
        if folder:
            _remove_empty_folders(os.path.join(root, folder))
    if docs is not None:
        docs.move_files(paths, emptied=[
            os.path.join(root, folder) if folder else root
            for folder in state["folders"] if not _files_in(folder)
        ])
    state.pop("moves", None)
    state.pop("lost", None)
    _forget_empty(state)
    _write_state(state)
    logger.info("Moved %d library file(s) to the folders of their accounts", len(paths))
    return len(failed)


def _forget_empty(state: Dict[str, Any]) -> None:
    for folder in list(state["folders"]):
        if not _files_in(folder):
            if folder:
                _remove_empty_folders(os.path.join(_root(), folder))
            del state["folders"][folder]


def settle(client, accounts: Sequence[Account], docs: Any = None) -> int:
    """Move files out of the old folders where their account is known.

    ``client`` is a connected ChromaDB client: without the index it cannot be
    told whose a file is. ``accounts`` are all accounts, those being deleted
    included. ``docs`` is the running ``PersonalDocsManager``. Returns how many
    files could not be moved because of an error.
    """
    with library_lock:
        state = record_old_folders(accounts)
        if not _is_unsettled(state):
            return 0
        # Passages of accounts deleted while the index was out of reach go first.
        apply_pending_library_purges(client)
        failed = _finish_moves(client, state, docs)

        waiting = {n: e for n, e in state["folders"].items() if not e["checked"]}
        if failed or not waiting:
            return failed
        passages = _Passages(client)
        moves: Dict[str, str] = {}
        lost: Dict[str, str] = {}
        taken: Set[str] = set()
        for folder, entry in waiting.items():
            folder_moves, folder_lost = _plan(folder, entry, passages, accounts, taken)
            moves.update(folder_moves)
            lost.update(folder_lost)
            entry["checked"] = True
        if moves:
            state.update(moves=moves, lost=lost)
        else:
            _forget_empty(state)
        _write_state(state)
        failed = _finish_moves(client, state, docs)
        left = {n or "(uploads folder)": len(_files_in(n)) for n in waiting if n in state["folders"]}
        if left:
            logger.warning(
                "Library files whose account is not known were left in place: %s. "
                "See docs/library-folders.md", left)
        return failed


# ---- Deleting ----

def purge_library(owner: str, accounts: Sequence[Account], docs: Any = None) -> None:
    """Delete a removed account's library files and their passages.

    ``owner`` can also be a name that no account has, to clear what is left
    under it. ``accounts`` are all accounts, those being deleted included.
    """
    from src.chroma_client import get_client_for_deletion

    with library_lock:
        account = next((a for a in accounts if a.username == owner), None)
        client = get_client_for_deletion()
        if client is not None:
            if settle(client, accounts, docs):
                raise RuntimeError("Some library files could not be moved out of a shared folder")
        state = record_old_folders(accounts)
        remaining = {a.id for a in accounts if a is not account}
        doomed, shared = [], []
        for folder, entry in state["folders"].items():
            theirs = account.id in entry["accounts"] if account else _old_folder_name(owner) == folder
            if not folder or not theirs:
                continue
            in_use = _used_without_account(folder) or remaining & set(entry["accounts"])
            (shared if in_use else doomed).append(confine(_root(), folder, allow_root=False))
        if account:
            doomed.insert(0, library_folder(account.id))

        ever_used = any(map(os.path.isdir, doomed + shared)) or bool(getattr(docs, "indexed_directories", None))
        # Index first: a failure leaves the files in place for the retry.
        for directory in doomed:
            purge_library_index(owner, directory, directory_is_shared=False, ever_used=ever_used)
        if account:
            for directory in shared:
                purge_library_index(owner, directory, directory_is_shared=True, ever_used=ever_used)
        elif not doomed:
            purge_library_index(owner, "", directory_is_shared=True, ever_used=ever_used)
        for directory in doomed:
            if os.path.isdir(directory):
                shutil.rmtree(directory)
            if docs is not None:
                docs.forget_files(directory=directory)
        _forget_empty(state)
        _write_state(state)

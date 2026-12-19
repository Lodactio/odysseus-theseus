"""Per-turn workspace savepoints and change sets (shadow git, private refs).

When an agent turn runs against a local workspace that lives inside a git
repository, a savepoint is recorded at turn start and at turn end. A savepoint
is an ordinary commit object whose tree holds the workspace files exactly as
they are on disk (tracked and untracked, ignored files excluded). It is built
through a temporary index file and stored on a private ref::

    refs/odysseus/savepoints/<session>/<turn>/start
    refs/odysseus/savepoints/<session>/<turn>/end

The user's index, HEAD, branches and working tree are never written: blobs are
hashed with ``hash-object --no-filters`` (no clean/smudge, LFS or eol
conversion), the tree is written from a throwaway ``GIT_INDEX_FILE``, and every
git process runs with hooks, fsmonitor and external diff/textconv disabled and
with the server's own ``GIT_*`` environment scrubbed. Savepoints are refused
while the repository is in the middle of a merge, rebase, cherry-pick, revert
or bisect.

A turn's change set is derived from its two savepoints (one canonical store,
research O18): files added, modified and deleted with line stats. Undo restores
each changed file to its start state only if it still matches the end state;
reapply is the mirror image. Anything not done is reported with a reason, and
a change set states why it may be incomplete (``observation_gap`` entries,
the same vocabulary as ``src/agent_trace.py``).

Limits are settings (see ``_settings``): per-file and per-savepoint size caps,
retention per session, and the git subprocess timeout. The feature is off by
default (``workspace_savepoints_enabled``): savepoint refs live inside the
user's repository, where ``git push --mirror`` or ``git log --all`` would
expose them together with untracked (but not ignored) files such as an
un-ignored ``.env``. Turning it on is the owner's informed choice.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

REF_ROOT = "refs/odysseus/savepoints"
SAVEPOINT_FORMAT_VERSION = 1
OBSERVATION_GAP = "observation_gap"  # same vocabulary as agent_trace.TraceKind

# Setting defaults (keys documented in the module docstring and report).
DEFAULT_ENABLED = False
DEFAULT_MAX_FILE_MB = 5.0
DEFAULT_MAX_TOTAL_MB = 200.0
DEFAULT_KEEP_PER_SESSION = 50
DEFAULT_GIT_TIMEOUT_SECONDS = 30.0

# Fixed guards (not tunables): bounded commit metadata and change set output.
_MAX_RECORDED_SKIPS = 200
_MAX_LIVE_TEXT_FILES = 60
_MAX_LIVE_TEXT_CHARS = 3000

_EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
_IN_PROGRESS_MARKERS = (
    ("MERGE_HEAD", "a merge is in progress"),
    ("rebase-merge", "a rebase is in progress"),
    ("rebase-apply", "a rebase or am is in progress"),
    ("CHERRY_PICK_HEAD", "a cherry-pick is in progress"),
    ("REVERT_HEAD", "a revert is in progress"),
    ("BISECT_LOG", "a bisect is in progress"),
)
# Configuration forced on every git invocation: no hooks, no fsmonitor, no
# external diff or textconv, no LFS filter process, no signing prompts.
_HARDENING_CONFIG = (
    "core.hooksPath=/dev/null",
    "core.fsmonitor=false",
    "core.untrackedCache=false",
    "core.splitIndex=false",
    "core.quotePath=false",
    "index.sparse=false",
    "diff.external=",
    "filter.lfs.process=",
    "filter.lfs.clean=",
    "filter.lfs.smudge=",
    "filter.lfs.required=false",
    "commit.gpgSign=false",
    "gc.auto=0",
    "maintenance.auto=false",
)
_IDENTITY = {
    "GIT_AUTHOR_NAME": "Odysseus savepoint",
    "GIT_AUTHOR_EMAIL": "savepoint@odysseus.invalid",
    "GIT_COMMITTER_NAME": "Odysseus savepoint",
    "GIT_COMMITTER_EMAIL": "savepoint@odysseus.invalid",
}


class SavepointError(RuntimeError):
    """A savepoint operation could not run; the message is user-facing."""


# ── settings ──────────────────────────────────────────────────────────────

def _setting(key: str, default):
    try:
        from src.settings import get_setting

        return get_setting(key, default)
    except Exception:
        return default


def _number(key: str, default: float, lo: float, hi: float) -> float:
    try:
        value = float(_setting(key, default))
    except (TypeError, ValueError):
        return float(default)
    if value != value:  # NaN
        return float(default)
    return min(max(value, lo), hi)


def savepoints_enabled() -> bool:
    raw = _setting("workspace_savepoints_enabled", DEFAULT_ENABLED)
    if isinstance(raw, str):
        return raw.strip().lower() in {"1", "true", "yes", "on"}
    return bool(raw)


def max_file_bytes() -> int:
    return int(_number("savepoint_max_file_mb", DEFAULT_MAX_FILE_MB, 0.01, 2048.0) * 1024 * 1024)


def max_total_bytes() -> int:
    return int(_number("savepoint_max_total_mb", DEFAULT_MAX_TOTAL_MB, 1.0, 102400.0) * 1024 * 1024)


def keep_per_session() -> int:
    return int(_number("savepoint_keep_per_session", DEFAULT_KEEP_PER_SESSION, 1, 10000))


def git_timeout_seconds() -> float:
    return _number("savepoint_git_timeout_seconds", DEFAULT_GIT_TIMEOUT_SECONDS, 1.0, 3600.0)


# ── hardened git ──────────────────────────────────────────────────────────

def _git_env(index_file: Optional[str] = None) -> Dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(_IDENTITY)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_LFS_SKIP_SMUDGE"] = "1"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    if index_file:
        env["GIT_INDEX_FILE"] = index_file
    return env


def _git(
    cwd: str,
    args: List[str],
    *,
    input_bytes: Optional[bytes] = None,
    index_file: Optional[str] = None,
    timeout: Optional[float] = None,
    check: bool = True,
) -> subprocess.CompletedProcess:
    git = shutil.which("git")
    if not git:
        raise SavepointError("git is not installed")
    cmd = [git]
    for item in _HARDENING_CONFIG:
        cmd += ["-c", item]
    cmd += args
    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            input=input_bytes,
            capture_output=True,
            env=_git_env(index_file),
            timeout=timeout if timeout is not None else git_timeout_seconds(),
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise SavepointError(f"git {args[0]} timed out") from exc
    except OSError as exc:
        raise SavepointError(f"git could not start: {exc}") from exc
    if check and proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", "replace").strip().splitlines()
        raise SavepointError(f"git {args[0]} failed: {(detail or ['unknown error'])[-1][:300]}")
    return proc


@dataclass(frozen=True)
class Repo:
    toplevel: str
    git_dir: str
    prefix: str  # workspace path relative to toplevel, posix, "" for the root


def discover_repo(workspace: str) -> Repo:
    """Locate the repository that contains ``workspace`` (a local directory)."""
    if not workspace or not os.path.isdir(workspace):
        raise SavepointError("workspace is not a local directory")
    ws = os.path.realpath(workspace)
    proc = _git(ws, ["rev-parse", "--is-inside-work-tree", "--show-toplevel", "--absolute-git-dir"], check=False)
    if proc.returncode != 0:
        raise SavepointError("workspace is not inside a git repository")
    lines = proc.stdout.decode("utf-8", "surrogateescape").splitlines()
    if len(lines) < 3 or lines[0].strip() != "true":
        raise SavepointError("workspace is not inside a git work tree")
    top = os.path.realpath(lines[1])
    rel = os.path.relpath(ws, top)
    if rel == "." or rel == os.curdir:
        rel = ""
    if rel.startswith(".."):
        raise SavepointError("workspace is outside the repository work tree")
    return Repo(toplevel=top, git_dir=os.path.realpath(lines[2]), prefix=rel.replace(os.sep, "/"))


def in_progress_operation(repo: Repo) -> Optional[str]:
    for marker, reason in _IN_PROGRESS_MARKERS:
        if os.path.exists(os.path.join(repo.git_dir, marker)):
            return reason
    return None


_REPO_LOCKS: Dict[str, threading.Lock] = {}
_REPO_LOCKS_GUARD = threading.Lock()


def _repo_lock(repo: Repo) -> threading.Lock:
    with _REPO_LOCKS_GUARD:
        return _REPO_LOCKS.setdefault(repo.git_dir, threading.Lock())


# ── naming ────────────────────────────────────────────────────────────────

_SAFE_COMPONENT = re.compile(r"^[A-Za-z0-9_-]{1,80}$")


def session_key(session_id: str) -> str:
    """Ref-safe, stable key for a session id."""
    raw = str(session_id or "")
    if _SAFE_COMPONENT.match(raw):
        return raw
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "_", raw)[:60].strip("_") or "session"
    return f"{cleaned}-{hashlib.sha256(raw.encode('utf-8', 'surrogateescape')).hexdigest()[:12]}"


def new_turn_id() -> str:
    """Sortable turn id: nanosecond clock plus a short random suffix."""
    return f"t{time.time_ns():020d}{secrets.token_hex(2)}"


def _valid_turn_id(turn_id: str) -> bool:
    return bool(_SAFE_COMPONENT.match(str(turn_id or "")))


def turn_ref(session_id: str, turn_id: str, phase: str) -> str:
    if phase not in ("start", "end"):
        raise ValueError("phase must be 'start' or 'end'")
    if not _valid_turn_id(turn_id):
        raise SavepointError("invalid turn id")
    return f"{REF_ROOT}/{session_key(session_id)}/{turn_id}/{phase}"


# ── snapshot ──────────────────────────────────────────────────────────────

@dataclass
class Snapshot:
    tree: str
    skipped: List[Dict[str, str]] = field(default_factory=list)
    incomplete: List[str] = field(default_factory=list)
    total_bytes: int = 0
    files: int = 0


def _list_paths(repo: Repo) -> List[str]:
    args = ["ls-files", "-z", "--cached", "--others", "--exclude-standard"]
    if repo.prefix:
        args += ["--", f":(literal){repo.prefix}"]
    out = _git(repo.toplevel, args).stdout.decode("utf-8", "surrogateescape")
    seen: Dict[str, None] = {}
    for p in out.split("\0"):
        if p:
            seen.setdefault(p, None)
    return list(seen)


def _hash_paths(repo: Repo, paths: List[str], *, write: bool) -> List[str]:
    if not paths:
        return []
    args = ["hash-object", "--no-filters", "--stdin-paths"]
    if write:
        args.insert(1, "-w")
    data = "".join(p + "\n" for p in paths).encode("utf-8", "surrogateescape")
    shas = _git(repo.toplevel, args, input_bytes=data).stdout.decode().split()
    if len(shas) != len(paths):
        raise SavepointError("git hash-object returned an unexpected number of objects")
    return shas


def _hash_bytes(repo: Repo, data: bytes, *, write: bool) -> str:
    args = ["hash-object", "--no-filters", "--stdin"]
    if write:
        args.insert(1, "-w")
    return _git(repo.toplevel, args, input_bytes=data).stdout.decode().strip()


def _scan(repo: Repo, *, write: bool) -> Tuple[Dict[str, Tuple[str, str]], Snapshot]:
    """Hash the workspace. Returns ({path: (mode, sha)}, snapshot metadata)."""
    per_file = max_file_bytes()
    total_cap = max_total_bytes()
    snap = Snapshot(tree=_EMPTY_TREE)
    regular: List[Tuple[str, str]] = []  # (path, mode)
    entries: Dict[str, Tuple[str, str]] = {}
    total = 0
    cap_hit = False

    def skip(path: str, reason: str) -> None:
        if len(snap.skipped) < _MAX_RECORDED_SKIPS:
            snap.skipped.append({"path": path, "reason": reason})
        elif "more skipped files than recorded" not in snap.incomplete:
            snap.incomplete.append("more skipped files than recorded")

    for path in _list_paths(repo):
        if path.endswith("/"):
            skip(path.rstrip("/"), "nested repository")
            continue
        if "\n" in path or "\r" in path:
            skip(path, "path contains a newline")
            continue
        full = os.path.join(repo.toplevel, path)
        try:
            st = os.lstat(full)
        except OSError:
            continue  # tracked but deleted on disk: absent from the savepoint
        if cap_hit:
            skip(path, "savepoint size cap reached")
            continue
        if stat.S_ISLNK(st.st_mode):
            try:
                target = os.readlink(full)
            except OSError:
                skip(path, "unreadable symlink")
                continue
            data = os.fsencode(target)
            entries[path] = ("120000", _hash_bytes(repo, data, write=write))
            total += len(data)
            continue
        if stat.S_ISDIR(st.st_mode):
            skip(path, "submodule or nested repository")
            continue
        if not stat.S_ISREG(st.st_mode):
            skip(path, "not a regular file")
            continue
        if st.st_size > per_file:
            skip(path, "larger than savepoint_max_file_mb")
            continue
        if total + st.st_size > total_cap:
            cap_hit = True
            snap.incomplete.append("savepoint_max_total_mb reached; later files were not captured")
            skip(path, "savepoint size cap reached")
            continue
        total += st.st_size
        regular.append((path, "100755" if st.st_mode & stat.S_IXUSR else "100644"))

    shas = _hash_paths(repo, [p for p, _ in regular], write=write)
    for (path, mode), sha in zip(regular, shas):
        entries[path] = (mode, sha)
    snap.total_bytes = total
    snap.files = len(entries)
    return entries, snap


def _write_tree(repo: Repo, entries: Dict[str, Tuple[str, str]]) -> str:
    if not entries:
        return _EMPTY_TREE
    tmpdir = tempfile.mkdtemp(prefix="odysseus-savepoint-")
    try:
        index_file = os.path.join(tmpdir, "index")
        payload = b"".join(
            f"{mode} {sha}\t".encode() + path.encode("utf-8", "surrogateescape") + b"\0"
            for path, (mode, sha) in sorted(entries.items())
        )
        _git(repo.toplevel, ["update-index", "-z", "--index-info"], input_bytes=payload, index_file=index_file)
        return _git(repo.toplevel, ["write-tree"], index_file=index_file).stdout.decode().strip()
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def snapshot(repo: Repo) -> Snapshot:
    entries, snap = _scan(repo, write=True)
    snap.tree = _write_tree(repo, entries)
    return snap


# ── savepoints ────────────────────────────────────────────────────────────

def _commit_message(session_id: str, turn_id: str, phase: str, repo: Repo, snap: Snapshot) -> bytes:
    meta = {
        "v": SAVEPOINT_FORMAT_VERSION,
        "session": str(session_id)[:200],
        "turn": turn_id,
        "phase": phase,
        "prefix": repo.prefix,
        "created": round(time.time(), 3),
        "files": snap.files,
        "bytes": snap.total_bytes,
        "skipped": snap.skipped,
        "incomplete": snap.incomplete,
    }
    return (f"odysseus savepoint {phase} {turn_id}\n\n" + json.dumps(meta, sort_keys=True) + "\n").encode()


def record_savepoint(workspace: str, session_id: str, turn_id: str, phase: str) -> Dict[str, Any]:
    """Record one savepoint. Raises SavepointError when it cannot."""
    ref = turn_ref(session_id, turn_id, phase)
    repo = discover_repo(workspace)
    with _repo_lock(repo):
        busy = in_progress_operation(repo)
        if busy:
            raise SavepointError(f"savepoint skipped: {busy}")
        snap = snapshot(repo)
        commit = _git(
            repo.toplevel,
            ["commit-tree", snap.tree, "-F", "-"],
            input_bytes=_commit_message(session_id, turn_id, phase, repo, snap),
        ).stdout.decode().strip()
        _git(repo.toplevel, ["update-ref", "--no-deref", "-m", "odysseus savepoint", ref, commit])
        if phase == "start":
            _prune_locked(repo, session_id, keep_per_session())
    return {"ref": ref, "commit": commit, "tree": snap.tree, "files": snap.files,
            "bytes": snap.total_bytes, "skipped": snap.skipped, "incomplete": snap.incomplete}


def _session_refs(repo: Repo, session_id: str) -> Dict[str, Dict[str, str]]:
    base = f"{REF_ROOT}/{session_key(session_id)}/"
    out = _git(repo.toplevel, ["for-each-ref", "--format=%(objectname) %(refname)", base]).stdout.decode(
        "utf-8", "surrogateescape")
    turns: Dict[str, Dict[str, str]] = {}
    for line in out.splitlines():
        sha, _, name = line.partition(" ")
        rest = name[len(base):] if name.startswith(base) else ""
        turn, _, phase = rest.partition("/")
        if turn and phase in ("start", "end"):
            turns.setdefault(turn, {})[phase] = sha
    return turns


def _prune_locked(repo: Repo, session_id: str, keep: int) -> List[str]:
    turns = _session_refs(repo, session_id)
    doomed = sorted(turns)[:-keep] if len(turns) > keep else []
    if not doomed:
        return []
    lines = "".join(
        f"delete {REF_ROOT}/{session_key(session_id)}/{turn}/{phase}\n"
        for turn in doomed for phase in turns[turn]
    )
    _git(repo.toplevel, ["update-ref", "--stdin"], input_bytes=lines.encode())
    return doomed


def prune(workspace: str, session_id: str, keep: Optional[int] = None) -> List[str]:
    repo = discover_repo(workspace)
    with _repo_lock(repo):
        return _prune_locked(repo, session_id, keep_per_session() if keep is None else max(1, int(keep)))


def _commit_meta(repo: Repo, commit: str) -> Dict[str, Any]:
    raw = _git(repo.toplevel, ["cat-file", "commit", commit]).stdout.decode("utf-8", "replace")
    _, _, message = raw.partition("\n\n")
    for line in message.splitlines():
        if line.startswith("{"):
            try:
                return json.loads(line)
            except ValueError:
                break
    return {}


def _tree_of(repo: Repo, commit: str) -> str:
    return _git(repo.toplevel, ["rev-parse", f"{commit}^{{tree}}"]).stdout.decode().strip()


def _tree_entries(repo: Repo, tree: str) -> Dict[str, Tuple[str, str]]:
    out = _git(repo.toplevel, ["ls-tree", "-r", "-z", "--full-tree", tree]).stdout.decode("utf-8", "surrogateescape")
    entries: Dict[str, Tuple[str, str]] = {}
    for item in out.split("\0"):
        if not item:
            continue
        head, _, path = item.partition("\t")
        mode, _kind, sha = head.split(" ")
        entries[path] = (mode, sha)
    return entries


def list_turns(workspace: str, session_id: str) -> List[Dict[str, Any]]:
    repo = discover_repo(workspace)
    turns = _session_refs(repo, session_id)
    return [{"turn": t, "has_start": "start" in turns[t], "has_end": "end" in turns[t]} for t in sorted(turns)]


# ── change sets ───────────────────────────────────────────────────────────

def _numstat(repo: Repo, old_tree: str, new_tree: str) -> Dict[str, Tuple[Optional[int], Optional[int]]]:
    out = _git(repo.toplevel, ["diff-tree", "-r", "-z", "--no-renames", "--no-ext-diff", "--no-textconv",
                               "--numstat", old_tree, new_tree]).stdout.decode("utf-8", "surrogateescape")
    stats: Dict[str, Tuple[Optional[int], Optional[int]]] = {}
    for item in out.split("\0"):
        if not item:
            continue
        parts = item.split("\t", 2)
        if len(parts) != 3:
            continue
        add, rem, path = parts
        stats[path] = (int(add) if add.isdigit() else None, int(rem) if rem.isdigit() else None)
    return stats


def _diff(repo: Repo, old_tree: str, new_tree: str,
          old_meta: Dict[str, Any], new_meta: Dict[str, Any]) -> Dict[str, Any]:
    old = _tree_entries(repo, old_tree)
    new = _tree_entries(repo, new_tree)
    unknown_paths = {s.get("path") for s in (old_meta.get("skipped") or []) + (new_meta.get("skipped") or [])}
    stats = _numstat(repo, old_tree, new_tree)
    files: List[Dict[str, Any]] = []
    unknown: List[Dict[str, str]] = []
    for path in sorted(set(old) | set(new)):
        before, after = old.get(path), new.get(path)
        if before == after:
            continue
        if path in unknown_paths:
            unknown.append({"path": path, "reason": "file was not captured in one of the savepoints"})
            continue
        status = "added" if before is None else "deleted" if after is None else "modified"
        add, rem = stats.get(path, (None, None))
        files.append({
            "path": path, "status": status,
            # numstat prints "-" for binary blobs; a mode-only change has no row.
            "additions": add, "deletions": rem, "binary": path in stats and (add is None or rem is None),
            "old_mode": before[0] if before else None, "new_mode": after[0] if after else None,
            "old_blob": before[1] if before else None, "new_blob": after[1] if after else None,
        })
    listed = {u["path"] for u in unknown}
    for skipped in (old_meta.get("skipped") or []) + (new_meta.get("skipped") or []):
        if skipped.get("path") not in listed:
            listed.add(skipped.get("path"))
            unknown.append({"path": skipped.get("path"), "reason": skipped.get("reason", "not captured")})
    return {"files": files, "unknown": unknown}


def _gaps(start_meta: Dict[str, Any], end_meta: Optional[Dict[str, Any]], *, live: bool) -> List[Dict[str, str]]:
    gaps: List[Dict[str, str]] = []
    if end_meta is None and not live:
        gaps.append({"kind": OBSERVATION_GAP, "reason": "the turn did not record an end savepoint (stopped or failed)"})
    for meta in (start_meta, end_meta or {}):
        for reason in meta.get("incomplete") or []:
            gaps.append({"kind": OBSERVATION_GAP, "reason": reason})
        if meta.get("skipped"):
            gaps.append({"kind": OBSERVATION_GAP,
                         "reason": f"{len(meta['skipped'])} path(s) were not captured (size cap, submodule or special file)"})
    gaps.append({"kind": OBSERVATION_GAP,
                 "reason": "changes outside the workspace folder, in ignored files, or made on another machine are not captured"})
    return gaps


def _summary(files: List[Dict[str, Any]]) -> Dict[str, int]:
    return {
        "added": sum(1 for f in files if f["status"] == "added"),
        "modified": sum(1 for f in files if f["status"] == "modified"),
        "deleted": sum(1 for f in files if f["status"] == "deleted"),
        "additions": sum(f["additions"] or 0 for f in files),
        "deletions": sum(f["deletions"] or 0 for f in files),
    }


def changeset(workspace: str, session_id: str, turn_id: str, *, live: bool = False) -> Dict[str, Any]:
    """Change set of one turn: start savepoint vs end savepoint.

    ``live=True`` compares the start savepoint with the workspace as it is now
    (used while the turn is still running); the current state is hashed into
    the object store but no ref is written.
    """
    repo = discover_repo(workspace)
    turns = _session_refs(repo, session_id)
    refs = turns.get(turn_id)
    if not refs or "start" not in refs:
        raise SavepointError("no start savepoint for this turn")
    start_meta = _commit_meta(repo, refs["start"])
    start_tree = _tree_of(repo, refs["start"])
    end_meta: Optional[Dict[str, Any]] = None
    if live:
        with _repo_lock(repo):
            snap = snapshot(repo)
        end_tree = snap.tree
        end_meta = {"skipped": snap.skipped, "incomplete": snap.incomplete}
    elif "end" in refs:
        end_meta = _commit_meta(repo, refs["end"])
        end_tree = _tree_of(repo, refs["end"])
    else:
        end_tree = start_tree
    diff = _diff(repo, start_tree, end_tree, start_meta, end_meta or {})
    complete = "end" in refs or live
    return {
        "session": str(session_id), "turn": turn_id, "workspace_prefix": repo.prefix,
        "complete": complete and not diff["unknown"] and not (start_meta.get("incomplete") or (end_meta or {}).get("incomplete")),
        "summary": _summary(diff["files"]),
        "files": diff["files"],
        "unknown": diff["unknown"],
        "gaps": _gaps(start_meta, end_meta, live=live),
    }


def changeset_text(cs: Dict[str, Any], *, max_files: int = _MAX_LIVE_TEXT_FILES,
                   max_chars: int = _MAX_LIVE_TEXT_CHARS) -> str:
    """Compact text rendering, e.g. for a verifier prompt."""
    s = cs["summary"]
    lines = [f"Workspace change set from git savepoints: {s['added']} added, {s['modified']} modified, "
             f"{s['deleted']} deleted (+{s['additions']} -{s['deletions']} lines)."]
    for f in cs["files"][:max_files]:
        st = "binary" if f["binary"] else f"+{f['additions'] or 0} -{f['deletions'] or 0}"
        lines.append(f"  {f['status']}: {f['path']} ({st})")
    if len(cs["files"]) > max_files:
        lines.append(f"  ... {len(cs['files']) - max_files} more file(s)")
    for u in cs["unknown"][:10]:
        lines.append(f"  not captured: {u['path']} ({u['reason']})")
    text = "\n".join(lines)
    return text[:max_chars]


# ── undo / reapply ────────────────────────────────────────────────────────

def _current_entries(repo: Repo, paths: List[str]) -> Dict[str, Any]:
    """Current on-disk (mode, sha) per path; None if absent, str if unusable."""
    result: Dict[str, Any] = {}
    regular: List[Tuple[str, str]] = []
    for path in paths:
        full = os.path.join(repo.toplevel, path)
        try:
            st = os.lstat(full)
        except FileNotFoundError:
            result[path] = None
            continue
        except OSError as exc:
            result[path] = f"cannot read current file: {exc.strerror}"
            continue
        if stat.S_ISLNK(st.st_mode):
            result[path] = ("120000", _hash_bytes(repo, os.fsencode(os.readlink(full)), write=False))
        elif stat.S_ISREG(st.st_mode):
            regular.append((path, "100755" if st.st_mode & stat.S_IXUSR else "100644"))
        else:
            result[path] = "a directory or special file is now at this path"
    for (path, mode), sha in zip(regular, _hash_paths(repo, [p for p, _ in regular], write=False)):
        result[path] = (mode, sha)
    return result


def _safe_target(repo: Repo, path: str) -> str:
    """Absolute path for ``path`` after checking it cannot escape the workspace."""
    if not path or path.startswith("/") or "\0" in path or any(part in ("..", ".git") for part in path.split("/")):
        raise SavepointError("unsafe path")
    if repo.prefix and not (path == repo.prefix or path.startswith(repo.prefix + "/")):
        raise SavepointError("path is outside the workspace")
    root = os.path.realpath(os.path.join(repo.toplevel, repo.prefix)) if repo.prefix else repo.toplevel
    full = os.path.join(repo.toplevel, *path.split("/"))
    parent = os.path.dirname(full)
    # Walk existing ancestors: none may be a symlink (no escape via links).
    probe = parent
    while not os.path.lexists(probe):
        probe = os.path.dirname(probe)
    if os.path.realpath(probe) != os.path.normpath(probe):
        raise SavepointError("a parent directory is a symlink")
    if not (os.path.normpath(probe) + os.sep).startswith(root + os.sep) and os.path.normpath(probe) != root:
        raise SavepointError("path is outside the workspace")
    return full


def _write_entry(repo: Repo, full: str, entry: Tuple[str, str]) -> None:
    mode, sha = entry
    data = _git(repo.toplevel, ["cat-file", "blob", sha]).stdout
    parent = os.path.dirname(full)
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".odysseus-restore-", dir=parent)
    try:
        if mode == "120000":
            os.close(fd)
            os.unlink(tmp)
            os.symlink(os.fsdecode(data), tmp)
        else:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            os.chmod(tmp, 0o755 if mode == "100755" else 0o644)
        os.replace(tmp, full)
    except BaseException:
        if os.path.lexists(tmp):
            os.unlink(tmp)
        raise


def _remove_entry(repo: Repo, full: str) -> None:
    os.unlink(full)
    stop = os.path.realpath(os.path.join(repo.toplevel, repo.prefix)) if repo.prefix else repo.toplevel
    parent = os.path.dirname(full)
    while parent.startswith(stop + os.sep):
        try:
            os.rmdir(parent)
        except OSError:
            break
        parent = os.path.dirname(parent)


def _restore(workspace: str, session_id: str, turn_id: str, *, direction: str) -> Dict[str, Any]:
    repo = discover_repo(workspace)
    with _repo_lock(repo):
        busy = in_progress_operation(repo)
        if busy:
            raise SavepointError(f"refused: {busy}")
        refs = _session_refs(repo, session_id).get(turn_id) or {}
        if "start" not in refs or "end" not in refs:
            raise SavepointError("this turn has no complete start and end savepoints")
        start_meta = _commit_meta(repo, refs["start"])
        end_meta = _commit_meta(repo, refs["end"])
        start_entries = _tree_entries(repo, _tree_of(repo, refs["start"]))
        end_entries = _tree_entries(repo, _tree_of(repo, refs["end"]))
        diff = _diff(repo, _tree_of(repo, refs["start"]), _tree_of(repo, refs["end"]), start_meta, end_meta)
        expected, target = (end_entries, start_entries) if direction == "undo" else (start_entries, end_entries)
        paths = [f["path"] for f in diff["files"]]
        current = _current_entries(repo, paths)
        restored: List[Dict[str, str]] = []
        unchanged: List[str] = []
        conflicts: List[Dict[str, str]] = []
        failed: List[Dict[str, str]] = []
        for path in paths:
            now, want, was = current.get(path), target.get(path), expected.get(path)
            if isinstance(now, str):
                conflicts.append({"path": path, "reason": now})
                continue
            if now == want:
                unchanged.append(path)
                continue
            if now != was:
                conflicts.append({"path": path, "reason": "file changed after this turn; not overwritten"})
                continue
            try:
                full = _safe_target(repo, path)
                if want is None:
                    _remove_entry(repo, full)
                    restored.append({"path": path, "action": "deleted"})
                else:
                    _write_entry(repo, full, want)
                    restored.append({"path": path, "action": "created" if was is None else "restored"})
            except (SavepointError, OSError) as exc:
                failed.append({"path": path, "reason": str(exc)[:300]})
    skipped = [{"path": u["path"], "reason": u["reason"]} for u in diff["unknown"]]
    if conflicts or failed or skipped:
        status = "partial" if restored or unchanged else "failed"
    else:
        status = "applied" if restored else "noop"
    return {"status": status, "direction": direction, "turn": turn_id, "restored": restored,
            "already_in_place": unchanged, "conflicts": conflicts, "failed": failed, "not_captured": skipped}


def undo_turn(workspace: str, session_id: str, turn_id: str) -> Dict[str, Any]:
    """Restore files changed by the turn to their start state, unless changed since."""
    return _restore(workspace, session_id, turn_id, direction="undo")


def reapply_turn(workspace: str, session_id: str, turn_id: str) -> Dict[str, Any]:
    """Re-apply an undone turn: files at their start state go back to the end state."""
    return _restore(workspace, session_id, turn_id, direction="reapply")


# ── agent turn hook ───────────────────────────────────────────────────────

@dataclass
class TurnHandle:
    session_id: str
    turn_id: str
    workspace: str
    started: bool = False
    error: Optional[str] = None


_ACTIVE: Dict[str, TurnHandle] = {}
# Workspace of the most recent recorded turn per session (this process), so
# the change set routes can find the repository without the client resending
# the path. Bounded: oldest entries are dropped.
_LAST_WORKSPACE: Dict[str, str] = {}
_MAX_REMEMBERED_SESSIONS = 1000
_EXECUTOR: Optional[ThreadPoolExecutor] = None
_EXECUTOR_GUARD = threading.Lock()


def _executor() -> ThreadPoolExecutor:
    global _EXECUTOR
    with _EXECUTOR_GUARD:
        if _EXECUTOR is None:
            _EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="savepoint")
        return _EXECUTOR


def _local_workspace(agent_kwargs: Dict[str, Any], bridged: bool) -> Optional[str]:
    if bridged:
        return None
    ctx = agent_kwargs.get("client_runtime_context")
    if isinstance(ctx, dict):
        host = ctx.get("host_shell_bridge")
        if isinstance(host, dict) and str(host.get("url") or "").strip():
            return None  # tools run on the user's machine, not this workspace
    workspace = agent_kwargs.get("workspace")
    return workspace if isinstance(workspace, str) and workspace.strip() else None


def _begin(session_id: str, workspace: str) -> TurnHandle:
    handle = TurnHandle(session_id=session_id, turn_id=new_turn_id(), workspace=workspace)
    try:
        record_savepoint(workspace, session_id, handle.turn_id, "start")
        handle.started = True
        with _EXECUTOR_GUARD:
            _ACTIVE[session_id] = handle
            _LAST_WORKSPACE.pop(session_id, None)
            _LAST_WORKSPACE[session_id] = workspace
            while len(_LAST_WORKSPACE) > _MAX_REMEMBERED_SESSIONS:
                _LAST_WORKSPACE.pop(next(iter(_LAST_WORKSPACE)), None)
    except SavepointError as exc:
        handle.error = str(exc)
        logger.info("[savepoint] start skipped for session %s: %s", session_id, exc)
    except Exception:
        handle.error = "unexpected error"
        logger.warning("[savepoint] start failed for session %s", session_id, exc_info=True)
    return handle


def _end(handle: TurnHandle) -> None:
    try:
        record_savepoint(handle.workspace, handle.session_id, handle.turn_id, "end")
    except SavepointError as exc:
        logger.info("[savepoint] end skipped for session %s: %s", handle.session_id, exc)
    except Exception:
        logger.warning("[savepoint] end failed for session %s", handle.session_id, exc_info=True)


async def begin_agent_turn(agent_kwargs: Dict[str, Any], *, bridged: bool = False) -> Optional[TurnHandle]:
    """Record the start savepoint for an agent turn, if enabled and applicable.

    Never raises: a savepoint problem must not break the turn.
    """
    try:
        if not savepoints_enabled():
            return None
        session_id = agent_kwargs.get("session_id")
        workspace = _local_workspace(agent_kwargs, bridged)
        if not session_id or not workspace:
            return None
        handle = await asyncio.get_running_loop().run_in_executor(_executor(), _begin, str(session_id), workspace)
        return handle if handle.started else None
    except Exception:
        logger.warning("[savepoint] begin hook failed", exc_info=True)
        return None


def end_agent_turn(handle: Optional[TurnHandle]) -> Optional["Future[None]"]:
    """Schedule the end savepoint and return its future (callers need not wait).

    Does not await, so it is safe in ``finally`` blocks of cancelled
    generators; the start savepoint has already completed by then."""
    if handle is None:
        return None
    with _EXECUTOR_GUARD:
        if _ACTIVE.get(handle.session_id) is handle:
            _ACTIVE.pop(handle.session_id, None)
    try:
        return _executor().submit(_end, handle)
    except Exception:
        logger.warning("[savepoint] end hook failed", exc_info=True)
        return None


def remembered_workspace(session_id: Optional[str]) -> Optional[str]:
    """Workspace of the session's latest recorded turn in this process."""
    return _LAST_WORKSPACE.get(str(session_id)) if session_id else None


def active_turn(session_id: Optional[str]) -> Optional[TurnHandle]:
    return _ACTIVE.get(str(session_id)) if session_id else None


def live_changeset_text(session_id: Optional[str]) -> str:
    """Change set of the running turn so far, as text; "" when unavailable."""
    handle = active_turn(session_id)
    if handle is None:
        return ""
    try:
        cs = changeset(handle.workspace, handle.session_id, handle.turn_id, live=True)
    except Exception:
        logger.info("[savepoint] live change set unavailable", exc_info=True)
        return ""
    return changeset_text(cs)


async def live_changeset_text_async(session_id: Optional[str]) -> str:
    if active_turn(session_id) is None:
        return ""
    try:
        return await asyncio.get_running_loop().run_in_executor(_executor(), live_changeset_text, session_id)
    except Exception:
        return ""

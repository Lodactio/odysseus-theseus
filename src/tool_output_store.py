"""Keep the full text of tool output that was cut for the model.

When a tool result is longer than the run's tool-output cap,
``src.tool_utils._truncate`` sends the model the head, the tail and a short
note. Before it does, it hands the full text to ``retain`` here, which writes
it to disk and returns a result id. The ``read_tool_output`` agent tool
(src/agent_tools/tool_output_tools.py) reads pages of it back with ``read``.

Scope: a result belongs to the owner and chat of the request that produced
it (the server-sealed ``RequestAuthority``), or to that single request when
there is no chat. Each scope has its own directory, named by a hash, so an id
from another owner or chat is simply not found. Outside an agent request
(no active authority) nothing is retained.

Storage follows the background-job outputs (``src.bg_jobs``): plain files
under the data dir, removed after a retention period. Two settings bound it:
``tool_output_store_max_mb`` (total size; 0 turns retention off) and
``tool_output_store_ttl_minutes`` (how long an unread result is kept; a read
renews it). Old and oversized entries are pruned whenever a result is kept.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import threading
import time
from dataclasses import dataclass
from typing import Optional

from src import tool_utils
from src.constants import DATA_DIR

STORE_DIR = os.path.join(DATA_DIR, "tool_output_store")

MAX_MB_SETTING_KEY = "tool_output_store_max_mb"
TTL_SETTING_KEY = "tool_output_store_ttl_minutes"
DEFAULT_STORE_MAX_MB = 256
MIN_STORE_MAX_MB = 0  # 0 = do not retain
MAX_STORE_MAX_MB = 8192
DEFAULT_STORE_TTL_MINUTES = 1440
MIN_STORE_TTL_MINUTES = 5
MAX_STORE_TTL_MINUTES = 10080
# Guard on the number of files, independent of their size.
MAX_STORE_ENTRIES = 2048

RESULT_ID_PREFIX = "tr_"
RESULT_ID_RE = re.compile(r"\btr_[0-9a-f]{20}\b")
_EXACT_ID_RE = re.compile(r"^tr_[0-9a-f]{20}$")
_SUFFIX = ".txt"

_lock = threading.Lock()


def _setting(key: str, default):
    try:
        from src.settings import get_setting

        return get_setting(key, default)
    except Exception:
        return default


def _int_setting(key: str, default: int, lo: int, hi: int) -> int:
    try:
        value = int(float(_setting(key, default)))
    except (TypeError, ValueError, OverflowError):
        return default
    return max(lo, min(value, hi))


def store_max_bytes() -> int:
    mb = _int_setting(MAX_MB_SETTING_KEY, DEFAULT_STORE_MAX_MB, MIN_STORE_MAX_MB, MAX_STORE_MAX_MB)
    return mb * 1024 * 1024


def store_ttl_seconds() -> int:
    minutes = _int_setting(TTL_SETTING_KEY, DEFAULT_STORE_TTL_MINUTES,
                           MIN_STORE_TTL_MINUTES, MAX_STORE_TTL_MINUTES)
    return minutes * 60


def store_ttl_minutes() -> int:
    return store_ttl_seconds() // 60


def current_scope() -> Optional[str]:
    """Directory name for the active request's owner and chat, or None."""
    try:
        from src.agent_runtime.authority import active_request_authority

        authority = active_request_authority()
    except Exception:
        return None
    if authority is None:
        return None
    owner = str(getattr(authority, "owner", "") or "")
    session = str(getattr(authority, "session_id", "") or "")
    if not session:
        # No chat: the result belongs to this request only.
        session = "request:" + str(getattr(authority, "request_id", "") or "")
        if session == "request:":
            return None
    return _scope_name(owner, session)


def _scope_name(owner: str, session: str) -> str:
    return hashlib.sha256(f"{owner}\0{session}".encode("utf-8")).hexdigest()[:32]


def remove_session_results(owner: str, session_id: str) -> None:
    """Delete every result kept for one chat."""
    with _lock:
        try:
            shutil.rmtree(_scope_dir(_scope_name(owner, session_id)))
        except FileNotFoundError:
            pass


def _scope_dir(scope: str) -> str:
    return os.path.join(STORE_DIR, scope)


def _entry_path(scope: str, result_id: str) -> str:
    return os.path.join(_scope_dir(scope), result_id + _SUFFIX)


def _list_entries() -> list[tuple[float, int, str]]:
    """(mtime, size, path) for every stored result."""
    entries = []
    try:
        scopes = os.listdir(STORE_DIR)
    except OSError:
        return entries
    for scope in scopes:
        directory = os.path.join(STORE_DIR, scope)
        try:
            names = os.listdir(directory)
        except OSError:
            continue
        for name in names:
            if not name.endswith(_SUFFIX):
                continue
            path = os.path.join(directory, name)
            try:
                st = os.stat(path)
            except OSError:
                continue
            entries.append((st.st_mtime, st.st_size, path))
    return entries


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass
    try:
        os.rmdir(os.path.dirname(path))  # only succeeds once the scope is empty
    except OSError:
        pass


def prune(now: Optional[float] = None, *, keep: Optional[str] = None) -> None:
    """Remove expired results, then the oldest until size and count fit."""
    now = time.time() if now is None else now
    ttl = store_ttl_seconds()
    max_bytes = store_max_bytes()
    live = []
    for mtime, size, path in _list_entries():
        if now - mtime > ttl or max_bytes <= 0:
            _remove(path)
        else:
            live.append((mtime, size, path))
    live.sort()
    total = sum(size for _, size, _ in live)
    for mtime, size, path in live:
        if total <= max_bytes and len(live) <= MAX_STORE_ENTRIES:
            break
        if path == keep:
            continue
        _remove(path)
        total -= size
        live = [e for e in live if e[2] != path]


def retain(text: str) -> Optional[str]:
    """Keep ``text`` for the active request's scope; return its id or None.

    The same text in the same scope gets the same id, so a result cut twice
    (for the UI and for the model) is stored once.
    """
    if not isinstance(text, str) or not text:
        return None
    max_bytes = store_max_bytes()
    if max_bytes <= 0:
        return None
    scope = current_scope()
    if scope is None:
        return None
    data = text.encode("utf-8", errors="surrogatepass")
    if len(data) > max_bytes:
        return None
    result_id = RESULT_ID_PREFIX + hashlib.sha256(data).hexdigest()[:20]
    path = _entry_path(scope, result_id)
    with _lock:
        try:
            os.makedirs(_scope_dir(scope), mode=0o700, exist_ok=True)
            if os.path.exists(path):
                os.utime(path, None)
            else:
                tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "wb") as fh:
                    fh.write(data)
                os.replace(tmp, path)
            prune(keep=path)
        except OSError:
            return None
    return result_id if os.path.exists(path) else None


@dataclass(frozen=True)
class StoredResult:
    result_id: str
    text: str


def load(result_id: str, scope: Optional[str] = None) -> Optional[StoredResult]:
    """The stored result for ``result_id`` in ``scope`` (default: the active one)."""
    result_id = str(result_id or "").strip()
    if not _EXACT_ID_RE.match(result_id):
        return None
    scope = current_scope() if scope is None else scope
    if not scope:
        return None
    path = _entry_path(scope, result_id)
    with _lock:
        try:
            st = os.stat(path)
        except OSError:
            return None
        if time.time() - st.st_mtime > store_ttl_seconds():
            _remove(path)
            return None
        try:
            with open(path, "rb") as fh:
                data = fh.read()
            os.utime(path, None)  # a read renews the retention period
        except OSError:
            return None
    return StoredResult(result_id, data.decode("utf-8", errors="surrogatepass"))


# _truncate cannot import this module (tool_utils imports nothing from src),
# so it calls the retainer registered here.
tool_utils.set_tool_output_retainer(retain)

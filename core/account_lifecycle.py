"""Cross-process owner lifecycle locks for bounded account operations.

All participants must use the same resolved auth path and lock namespace on a
filesystem with working cross-process OS locks. Separate filesystems and
unverified network filesystems do not provide this guarantee. Locks are
exclusive on every platform and thread-reentrant. Acquire lock keys in sorted
order before auth, upload, or database locks; never hold them over an await or
network delivery. A bounded authorized snapshot acquired under the guard may
finish delivery after deletion; subsequent protected acquisitions must acquire
the guard and revalidate the account generation.
"""
from __future__ import annotations

import contextlib
import hashlib
import os
import stat
import threading


class LifecycleBusy(RuntimeError):
    """The lifecycle lock could not be acquired safely."""


_registry_lock = threading.Lock()
_local_locks: dict[str, threading.RLock] = {}
_held = threading.local()


@contextlib.contextmanager
def owner_lifecycle(auth_path: str, *owners: str, blocking: bool = True):
    """Acquire sorted owner locks, failing closed on contention or lock errors."""
    names = sorted({str(owner or "").strip().lower() for owner in owners} - {""})
    if not names:
        raise LifecycleBusy("Account owner is required")
    root = os.path.realpath(os.path.abspath(str(auth_path))) + ".lifecycle"
    keys = sorted(os.path.join(root, hashlib.sha256(name.encode()).hexdigest() + ".lock") for name in names)
    held = getattr(_held, "keys", None)
    if held is None:
        held = _held.keys = {}
    new_keys = [key for key in keys if key not in held]
    if held and new_keys and min(new_keys) < max(held):
        raise LifecycleBusy("Account lifecycle lock order violation")
    with contextlib.ExitStack() as stack:
        for key in keys:
            if key in held:
                held[key] += 1
                stack.callback(lambda key=key: held.__setitem__(key, held[key] - 1))
                continue
            with _registry_lock:
                local = _local_locks.setdefault(key, threading.RLock())
            if not local.acquire(blocking=blocking):
                raise LifecycleBusy("Account lifecycle is busy")
            stack.callback(local.release)
            try:
                os.makedirs(root, mode=0o700, exist_ok=True)
                info = os.lstat(root)
                if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
                    raise LifecycleBusy("Unsafe lifecycle lock directory")
                fd = os.open(key, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
                stack.callback(os.close, fd)
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise LifecycleBusy("Unsafe lifecycle lock file")
                if os.name == "nt":
                    import msvcrt
                    if os.fstat(fd).st_size == 0:
                        os.write(fd, b"0")
                    os.lseek(fd, 0, os.SEEK_SET)
                    if blocking:
                        from core.atomic_io import lock_windows_first_byte
                        lock_windows_first_byte(fd)
                    else:
                        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    def unlock(fd=fd):
                        os.lseek(fd, 0, os.SEEK_SET)
                        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
                    def unlock(fd=fd):
                        fcntl.flock(fd, fcntl.LOCK_UN)
                stack.callback(unlock)
            except OSError as exc:
                raise LifecycleBusy("Account lifecycle lock unavailable") from exc
            held[key] = 1
            stack.callback(held.pop, key)
        yield

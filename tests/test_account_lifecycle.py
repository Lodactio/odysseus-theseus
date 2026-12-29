"""The lifecycle lock is process-shared, reentrant and fail-closed."""
from __future__ import annotations

import os
import subprocess
import sys
import threading

import pytest

from core.account_lifecycle import LifecycleBusy, owner_lifecycle


def test_same_thread_reenters_and_other_thread_cannot_enter(tmp_path):
    auth_path = str(tmp_path / "auth.json")
    result = []

    def contender():
        try:
            with owner_lifecycle(auth_path, "alice", blocking=False):
                result.append("entered")
        except LifecycleBusy:
            result.append("busy")

    with owner_lifecycle(auth_path, " Alice "):
        with owner_lifecycle(auth_path, "alice"):
            thread = threading.Thread(target=contender)
            thread.start()
            thread.join(5)
            assert not thread.is_alive()
            assert result == ["busy"]
    with owner_lifecycle(auth_path, "alice"):
        pass


def test_other_process_is_excluded_and_crash_releases_lock(tmp_path):
    auth_path = str(tmp_path / "auth.json")
    code = """
import sys
from core.account_lifecycle import owner_lifecycle
with owner_lifecycle(sys.argv[1], 'alice'):
    print('locked', flush=True)
    sys.stdin.readline()
"""
    proc = subprocess.Popen([sys.executable, "-u", "-c", code, auth_path],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                            env={**os.environ})
    try:
        assert proc.stdout.readline().strip() == "locked"
        with pytest.raises(LifecycleBusy):
            with owner_lifecycle(auth_path, "alice", blocking=False):
                pass
        with owner_lifecycle(auth_path, "bob"):
            pass
        proc.kill()
        proc.wait(timeout=5)
        with owner_lifecycle(auth_path, "alice"):
            pass
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        if proc.stdin:
            proc.stdin.close()
        if proc.stdout:
            proc.stdout.close()


def test_nested_rename_uses_same_lock_set_and_recovers_after_error(tmp_path):
    auth_path = str(tmp_path / "auth.json")
    with pytest.raises(ValueError):
        with owner_lifecycle(auth_path, "alice", "bob"):
            with owner_lifecycle(auth_path, "bob", "alice"):
                raise ValueError("rollback")
    with owner_lifecycle(auth_path, "bob", "alice"):
        pass


def test_unavailable_lock_fails_closed(tmp_path, monkeypatch):
    def unavailable(*args, **kwargs):
        raise PermissionError("injected lock failure")

    monkeypatch.setattr("core.account_lifecycle.os.open", unavailable)
    with pytest.raises(LifecycleBusy):
        with owner_lifecycle(str(tmp_path / "auth.json"), "alice"):
            pytest.fail("protected operation must not run")

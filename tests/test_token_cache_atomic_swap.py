"""Regression test for token cache race condition.

Exercises the actual _refresh_token_cache() and _token_cache in app.py
to verify the atomic swap fix eliminates the race window.
"""
import os
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from tests.helpers.app_import_state import bind_app_upload_handler, preserve_upload_handler


@pytest.fixture
def app_module(monkeypatch, tmp_path):
    """Import app.py with AUTH_ENABLED=true and minimal mocked deps.

    Sets up a real AuthManager user ('admin') so normalize_known_username
    resolves the token owner.  Replaces SessionLocal with a MagicMock so
    _refresh_token_cache() can run without a real DB.
    """
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("DATABASE_URL", "sqlite:///:memory:")

    # Keep the configured admin out of the process-wide default manager and
    # the shared data dir: later tests read both to decide whether auth is set up.
    import core.auth as auth_module
    manager = auth_module.AuthManager(str(tmp_path / "auth.json"))
    manager.setup("admin", "TestPass123!")
    monkeypatch.setattr(auth_module, "_DEFAULT_AUTH_MANAGER", manager)

    # Clear cached app module
    monkeypatch.delitem(sys.modules, "app", raising=False)

    with preserve_upload_handler():
        import app as app_mod  # noqa: E402

        bind_app_upload_handler(app_mod)
        app_mod.SessionLocal = MagicMock()
        app_mod.logger = MagicMock()
        assert app_mod.auth_manager is manager

        yield app_mod


def _seed(app_mod, rows):
    """Set up the mocked SessionLocal to return *rows* on next query."""
    app_mod.SessionLocal.return_value.query.return_value.filter.return_value.all.return_value = rows


def _row(prefix, tid="t1", th="h1", owner="admin", scopes="chat"):
    return SimpleNamespace(
        token_prefix=prefix, id=tid, token_hash=th,
        owner=owner, scopes=scopes, is_active=True,
    )


# ---------------------------------------------------------------------------
# Tests — all use the REAL app._refresh_token_cache and REAL app._token_cache
# ---------------------------------------------------------------------------

class TestRefreshPopulatesCache:
    """Single refresh call should populate _token_cache from DB rows."""

    def test_single_row(self, app_module):
        _seed(app_module, [_row("ody_abc")])
        app_module.app.state._token_cache_dirty = True
        app_module._refresh_token_cache()
        assert "ody_abc" in app_module._token_cache
        assert app_module._token_cache["ody_abc"][0][0] == "t1"

    def test_multiple_prefixes(self, app_module):
        _seed(app_module, [
            _row("ody_aaaa", "t1", "h1", "admin", "chat"),
            _row("ody_bbbb", "t2", "h2", "admin", "chat,tools"),
            _row("ody_aaaa", "t3", "h3", "admin", "memory"),
        ])
        app_module.app.state._token_cache_dirty = True
        app_module._refresh_token_cache()
        assert len(app_module._token_cache) == 2
        assert len(app_module._token_cache["ody_aaaa"]) == 2
        assert app_module._token_cache["ody_bbbb"][0][3] == ["chat", "tools"]

    def test_empty_db_clears_cache(self, app_module):
        app_module._token_cache["stale"] = [("x", "y", "z", ["chat"])]
        _seed(app_module, [])
        app_module.app.state._token_cache_dirty = True
        app_module._refresh_token_cache()
        assert len(app_module._token_cache) == 0


class TestAppStateSync:
    """app.state._token_cache must stay synchronized with _token_cache."""

    def test_state_ref_matches_after_refresh(self, app_module):
        _seed(app_module, [_row("ody_sync")])
        app_module.app.state._token_cache_dirty = True
        app_module._refresh_token_cache()
        assert app_module.app.state._token_cache is app_module._token_cache
        assert "ody_sync" in app_module.app.state._token_cache

    def test_state_dirty_cleared(self, app_module):
        _seed(app_module, [_row("ody_x")])
        app_module.app.state._token_cache_dirty = True
        app_module._refresh_token_cache()
        assert app_module.app.state._token_cache_dirty is False


class TestConcurrentReaders:
    """The core regression: concurrent readers must never see an empty cache."""

    def test_no_empty_reads_during_refresh(self, app_module):
        """4 reader threads + 100 refreshes on the real _token_cache global."""
        _seed(app_module, [_row("ody_race")])
        app_module.app.state._token_cache_dirty = True
        app_module._refresh_token_cache()

        stop = threading.Event()
        results = {"empty": 0, "ok": 0}

        def reader():
            while not stop.is_set():
                if len(app_module._token_cache) == 0:
                    results["empty"] += 1
                else:
                    results["ok"] += 1

        def churner():
            for _ in range(100):
                app_module._refresh_token_cache()

        readers = [threading.Thread(target=reader, daemon=True) for _ in range(4)]
        for t in readers:
            t.start()

        churn = threading.Thread(target=churner)
        churn.start()

        time.sleep(0.1)
        churn.join(timeout=5)
        stop.set()
        for t in readers:
            t.join(timeout=2)

        assert results["empty"] == 0, (
            "Readers saw empty cache %d times (ok=%d)"
            % (results["empty"], results["ok"])
        )
        assert results["ok"] > 0

    def test_no_empty_reads_with_token_churn(self, app_module):
        """Simulate token create/revoke churn while reading."""
        _seed(app_module, [_row("ody_keep", "t1", "h1", "admin", "chat")])
        app_module.app.state._token_cache_dirty = True
        app_module._refresh_token_cache()

        total_rounds = 50
        reader_count = 4
        stall_timeout = 10.0
        join_timeout = 5.0
        stop = threading.Event()
        readers_ready = threading.Barrier(reader_count + 2)
        progress = threading.Condition()
        completed_rounds = 0
        churn_done = False
        churn_error = None
        reader_counts = [{"empty": 0, "ok": 0} for _ in range(reader_count)]
        reader_errors = [None] * reader_count

        def reader(idx):
            local_empty = 0
            local_ok = 0
            try:
                readers_ready.wait(timeout=stall_timeout)
                while not stop.is_set() or (local_empty + local_ok == 0):
                    if len(app_module._token_cache) == 0:
                        local_empty += 1
                    else:
                        local_ok += 1
                    time.sleep(0)
            except BaseException as exc:  # pragma: no cover - surfaced below
                reader_errors[idx] = exc
                readers_ready.abort()
            finally:
                reader_counts[idx]["empty"] = local_empty
                reader_counts[idx]["ok"] = local_ok

        def churner():
            nonlocal completed_rounds, churn_done, churn_error
            try:
                readers_ready.wait(timeout=stall_timeout)
                for i in range(total_rounds):
                    if stop.is_set():
                        break
                    _seed(app_module, [
                        _row("ody_keep", "t1", "h1", "admin", "chat"),
                        _row("ody_new_%d" % i, "t%d" % (i + 10), "h%d" % (i + 10), "admin", "chat"),
                    ])
                    app_module._refresh_token_cache()
                    time.sleep(0)
                    _seed(app_module, [_row("ody_keep", "t1", "h1", "admin", "chat")])
                    app_module._refresh_token_cache()
                    with progress:
                        completed_rounds += 1
                        progress.notify_all()
                    time.sleep(0)
            except BaseException as exc:  # pragma: no cover - surfaced below
                churn_error = exc
                readers_ready.abort()
            finally:
                with progress:
                    churn_done = True
                    progress.notify_all()

        readers = [
            threading.Thread(target=reader, args=(i,), daemon=True)
            for i in range(reader_count)
        ]
        churn = threading.Thread(target=churner, daemon=True)
        for t in readers:
            t.start()
        churn.start()

        stalled = False
        try:
            readers_ready.wait(timeout=stall_timeout)
            with progress:
                while not churn_done:
                    prev_rounds = completed_rounds
                    # Bound only a stalled writer (no round progress), not total elapsed time.
                    made_progress = progress.wait_for(
                        lambda: churn_done or completed_rounds > prev_rounds,
                        timeout=stall_timeout,
                    )
                    if not made_progress:
                        stalled = True
                        break
        finally:
            stop.set()
            readers_ready.abort()
            churn.join(timeout=join_timeout)
            for t in readers:
                t.join(timeout=join_timeout)

        empty_reads = sum(c["empty"] for c in reader_counts)
        ok_reads = sum(c["ok"] for c in reader_counts)

        assert churn_error is None, "Churner failed: %r" % (churn_error,)
        assert all(err is None for err in reader_errors), (
            "Reader failed: %r" % (reader_errors,)
        )
        assert not stalled and not churn.is_alive(), (
            "Churner stalled at %d/%d rounds (empty=%d, ok=%d)"
            % (completed_rounds, total_rounds, empty_reads, ok_reads)
        )
        assert completed_rounds == total_rounds, (
            "Expected %d churn rounds, completed %d" % (total_rounds, completed_rounds)
        )
        assert all(not t.is_alive() for t in readers), "Reader thread failed to stop"
        assert empty_reads == 0, (
            "Readers saw empty cache %d times during churn (ok=%d)"
            % (empty_reads, ok_reads)
        )
        assert ok_reads > 0
        assert "ody_keep" in app_module._token_cache
        assert len(app_module._token_cache) == 1


class TestRefreshLeavesTheReadersMapAlone:
    """The deterministic form of the invariant the timing tests above only sample.

    `test_no_empty_reads_during_refresh` and `test_no_empty_reads_with_token_churn`
    both pass against the pre-fix `.clear()` + `.update()` code: hitting a window
    that is a handful of bytecodes wide needs a GIL switch to land inside it, and
    across 100 and 50 refreshes it does not. They document the intent; they do not
    pin it.

    What the fix actually guarantees is object-level: a reader dereferences the
    global once, and the dict it ends up holding is never mutated afterwards. The
    rebuild builds a new map and rebinds the name, so a reader holding the old one
    sees a complete stale map rather than a half-built current one. Asserting that
    fails on the pre-fix code without depending on thread scheduling.
    """

    def test_a_held_map_is_not_emptied_by_a_later_refresh(self, app_module):
        _seed(app_module, [_row("ody_before", "t1", "h1", "admin", "chat")])
        app_module._refresh_token_cache()

        # What a reader would have dereferenced, and what it held at that moment.
        held = app_module._token_cache
        snapshot = dict(held)
        assert snapshot, "fixture did not populate the cache"

        _seed(app_module, [_row("ody_after", "t2", "h2", "admin", "chat")])
        app_module._refresh_token_cache()

        assert held == snapshot, (
            "the refresh mutated the map a reader was already holding: %r" % (held,)
        )
        assert "ody_after" in app_module._token_cache
        assert "ody_before" not in app_module._token_cache

    def test_app_state_follows_the_rebind(self, app_module):
        """app.state._token_cache is bound once at startup and must not go stale."""
        _seed(app_module, [_row("ody_one")])
        app_module._refresh_token_cache()
        _seed(app_module, [_row("ody_two")])
        app_module._refresh_token_cache()

        assert app_module.app.state._token_cache is app_module._token_cache
        assert "ody_two" in app_module.app.state._token_cache

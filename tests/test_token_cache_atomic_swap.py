"""Regression test for token cache race condition.

Exercises the actual _refresh_token_cache() and _token_cache in app.py
to verify the atomic swap fix eliminates the race window.
"""
import os
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from tests.helpers.app_import_state import bind_app_upload_handler, preserve_upload_handler


@pytest.fixture
def app_module(monkeypatch, tmp_path):
    with _isolated_app(monkeypatch, tmp_path) as app_mod:
        yield app_mod


@contextmanager
def _isolated_app(monkeypatch, tmp_path):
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

    def test_no_empty_reads_with_token_churn(self, tmp_path):
        """Sample during real cache churn in a process that owns every worker."""
        # A thread blocked in refresh cannot be cancelled by pytest. Keep its
        # app and fixtures in a child, with an outer safety net for startup
        # or shutdown hangs. The child checks progress within the churn.
        result = subprocess.run(
            [sys.executable, "-m", "tests.test_token_cache_atomic_swap", str(tmp_path)],
            cwd=Path(__file__).resolve().parents[1],
            env={**os.environ, "ODYSSEUS_DATA_DIR": str(tmp_path / "data")},
            capture_output=True,
            text=True,
            timeout=120,
        )
        if result.returncode != 0:
            pytest.fail(
                f"Token cache churn child exited with code {result.returncode}\n"
                f"{result.stdout}{result.stderr}",
                pytrace=False,
            )


def _abort_churn_child(message):
    # An unconfirmed worker can still enter Python during fixture teardown.
    # The parent reaps this process and all of its threads on exit.
    try:
        print(message, file=sys.stderr, flush=True)
    finally:
        os._exit(1)


def _exercise_token_churn(app_mod):
    keep = _row("ody_keep")
    _seed(app_mod, [keep])
    app_mod.app.state._token_cache_dirty = True
    app_mod._refresh_token_cache()

    total_rounds = 50
    reader_count = 4
    stall_timeout = 10
    cleanup_timeout = 2
    changed = threading.Condition()
    stop = threading.Event()
    sampling_round = 0
    completed_rounds = 0
    sampled_rounds = [0] * reader_count
    failures = []

    def reader(index):
        while not stop.is_set():
            with changed:
                round_to_sample = sampling_round

            # The writer never holds the condition across a refresh, and
            # the reader does not hold it while dereferencing the cache.
            if not app_mod._token_cache:
                raise AssertionError("Reader saw an empty token cache")

            with changed:
                if round_to_sample > sampled_rounds[index]:
                    sampled_rounds[index] = round_to_sample
                    changed.notify_all()
            time.sleep(0)

    def all_readers_sampled():
        return min(sampled_rounds) == sampling_round

    def writer():
        nonlocal sampling_round, completed_rounds
        for cycle in range(1, total_rounds + 1):
            if stop.is_set():
                return
            _seed(app_mod, [keep, _row(f"ody_new_{cycle}", f"t{cycle + 9}", f"h{cycle + 9}")])
            app_mod._refresh_token_cache()

            # Take at least one sample per reader after create and before
            # revoke. Samples from before this round cannot acknowledge it.
            with changed:
                sampling_round = cycle
                changed.notify_all()
                changed.wait_for(lambda: stop.is_set() or all_readers_sampled())
                if stop.is_set():
                    return

            _seed(app_mod, [keep])
            app_mod._refresh_token_cache()
            with changed:
                completed_rounds = cycle
                changed.notify_all()

    def run_worker(name, work, *args):
        try:
            work(*args)
        except BaseException as error:
            with changed:
                failures.append((name, error))
                stop.set()
                changed.notify_all()

    def progress():
        return sampling_round, completed_rounds, tuple(sampled_rounds)

    workers = [
        threading.Thread(
            name=f"Token cache reader {index + 1}",
            target=run_worker,
            args=(f"Token cache reader {index + 1}", reader, index),
        )
        for index in range(reader_count)
    ]
    workers.append(threading.Thread(
        name="Token cache writer", target=run_worker, args=("Token cache writer", writer),
    ))

    started = []
    startup_pending = None
    try:
        for worker in workers:
            startup_pending = worker
            try:
                worker.start()
            except BaseException as error:
                raise AssertionError(f"Could not start {worker.name}: {error}") from error
            started.append(worker)
            startup_pending = None

        with changed:
            while not failures and completed_rounds < total_rounds:
                previous = progress()
                if not changed.wait_for(
                    lambda: failures or progress() != previous,
                    timeout=stall_timeout,
                ):
                    if not all_readers_sampled():
                        missing = [
                            workers[index].name for index, sampled in enumerate(sampled_rounds)
                            if sampled != sampling_round
                        ]
                        raise AssertionError(
                            f"No reader overlap in churn round {sampling_round}: {', '.join(missing)}"
                        )
                    raise AssertionError(
                        f"Token cache writer stalled after {completed_rounds}/{total_rounds} rounds"
                    )
    finally:
        try:
            stop.set()
            with changed:
                changed.notify_all()
            deadline = time.monotonic() + cleanup_timeout
            for worker in started:
                worker.join(timeout=max(0, deadline - time.monotonic()))
            alive = [worker.name for worker in started if worker.is_alive()]
        except BaseException as error:
            _abort_churn_child(f"Token cache worker cleanup failed: {error!r}")

        if startup_pending is not None:
            # start() can raise after launching the native thread but before
            # join() is safe. ident/is_alive cannot establish quiescence here.
            known_alive = ", ".join(alive) or "none"
            _abort_churn_child(
                f"{sys.exception()}; startup unconfirmed for {startup_pending.name}; "
                f"confirmed workers still running after cleanup: {known_alive}"
            )
        if alive:
            _abort_churn_child(f"{sys.exception()}; workers failed to stop: {', '.join(alive)}")

    # A reader can report a failure after the final refresh, while join waits
    # for it to finish. Only a quiescent set of workers can produce a verdict.
    if failures:
        name, error = failures[0]
        raise AssertionError(f"{name} failed: {error}") from error
    if set(app_mod._token_cache) != {"ody_keep"}:
        raise AssertionError("Expected only the retained token after churn")


def _run_churn_child(tmp_path):
    with pytest.MonkeyPatch.context() as monkeypatch:
        with _isolated_app(monkeypatch, tmp_path) as app_mod:
            _exercise_token_churn(app_mod)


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


if __name__ == "__main__":
    _run_churn_child(Path(sys.argv[1]))

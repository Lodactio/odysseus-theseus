"""Versioned migration ledger (core/migrations.py).

Unit tests drive ``install_ledger`` against a small stand-in module namespace
with a real file-backed SQLite engine. The end-to-end tests import the real
``core.database`` in a subprocess (its engine binds to DATABASE_URL at import
time, same approach as test_app_key_preflight_order.py).
"""

from __future__ import annotations

import logging
import os
import sqlite3
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

from core import migrations as mig

REPO_ROOT = Path(__file__).resolve().parents[1]

_FAKE_MODULE = textwrap.dedent(
    """
    import logging
    from sqlalchemy import text

    CALLS = []
    FAIL_LOG = set()
    FAIL_RAISE = set()

    def _sqlite_db_path(url):
        return url.database

    def _step(name, ddl):
        CALLS.append(name)
        if name in FAIL_RAISE:
            raise RuntimeError(f"boom in {name}")
        try:
            if name in FAIL_LOG:
                raise RuntimeError("disk on fire")
            with engine.begin() as conn:
                conn.execute(text(ddl))
        except Exception as e:
            logging.getLogger("fake_db").warning(f"{name} migration failed: {e}")

    def _migrate_create_notes():
        _step("_migrate_create_notes", "CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY)")

    def _migrate_create_tags():
        _step("_migrate_create_tags", "CREATE TABLE IF NOT EXISTS tags (id INTEGER PRIMARY KEY)")

    def _migrate_helper(name):
        _step(name, "SELECT 1")

    def _migrate_uses_helper():
        _migrate_helper("nested")

    def init_db():
        _migrate_create_notes()
        _migrate_uses_helper()
        _migrate_create_tags()
    """
)


def _fake_db(db_path: Path, *, extra_source: str = "") -> dict:
    ns: dict = {"__name__": "fake_db_module"}
    exec(compile(_FAKE_MODULE + extra_source, "<fake_db_module>", "exec"), ns)
    ns["engine"] = create_engine(f"sqlite:///{db_path}", poolclass=NullPool)
    mig.install_ledger(ns)
    return ns


def _tables(db_path: Path) -> set[str]:
    with sqlite3.connect(db_path) as conn:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv(mig.ALLOW_DOWNGRADE_ENV, raising=False)
    monkeypatch.delenv(mig.ALLOW_FAILED_ENV, raising=False)
    monkeypatch.setattr(mig, "_REGISTRY", {})
    monkeypatch.setattr(mig, "backups_keep", lambda: mig.DEFAULT_BACKUPS_KEEP)


def test_fresh_database_records_every_migration_and_takes_no_backup(tmp_path):
    db = tmp_path / "app.db"
    ns = _fake_db(db)
    ns["init_db"]()

    rows = mig.ledger_rows(ns["engine"])
    assert set(rows) == {"_migrate_create_notes", "_migrate_uses_helper", "_migrate_create_tags"}
    assert all(r["status"] == mig.STATUS_APPLIED and r["applied_at"] for r in rows.values())
    assert all(r["checksum"] and r["duration_ms"] is not None for r in rows.values())
    assert list(mig.iter_backups(db)) == []
    with ns["engine"].connect() as conn:
        version = conn.execute(text("SELECT value FROM schema_meta WHERE key='schema_version'")).scalar()
    assert int(version) == mig.SCHEMA_VERSION


def test_existing_database_without_ledger_is_backed_up_once_and_recorded(tmp_path):
    db = tmp_path / "app.db"
    with sqlite3.connect(db) as conn:  # written by a build without the ledger
        conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY)")
        conn.execute("INSERT INTO notes (id) VALUES (7)")

    ns = _fake_db(db)
    ns["init_db"]()
    backups = list(mig.iter_backups(db))
    assert len(backups) == 1
    with sqlite3.connect(backups[0]) as conn:
        assert conn.execute("SELECT id FROM notes").fetchall() == [(7,)]
    assert "tags" in _tables(db)
    assert {r["status"] for r in mig.ledger_rows(ns["engine"]).values()} == {mig.STATUS_APPLIED}

    # Legacy migrations still run every start; a restart with nothing new takes no backup.
    ns["CALLS"].clear()
    ns["init_db"]()
    assert "_migrate_create_tags" in ns["CALLS"]
    assert len(list(mig.iter_backups(db))) == 1


def test_new_migration_triggers_backup_and_old_backups_are_pruned(tmp_path, monkeypatch):
    db = tmp_path / "app.db"
    _fake_db(db)["init_db"]()
    monkeypatch.setattr(mig, "backups_keep", lambda: 2)

    for n in range(3):
        extra = textwrap.dedent(
            f"""
            def _migrate_added_{n}():
                _step("_migrate_added_{n}", "CREATE TABLE IF NOT EXISTS t{n} (id INTEGER)")

            _old_init_{n} = init_db
            def init_db():
                _old_init_{n}()
                _migrate_added_{n}()
            """
        )
        source = "".join(
            textwrap.dedent(
                f"""
                def _migrate_added_{i}():
                    _step("_migrate_added_{i}", "CREATE TABLE IF NOT EXISTS t{i} (id INTEGER)")

                _old_init_{i} = init_db
                def init_db():
                    _old_init_{i}()
                    _migrate_added_{i}()
                """
            )
            for i in range(n)
        ) + extra
        ns = _fake_db(db, extra_source=source)
        ns["init_db"]()
        assert f"_migrate_added_{n}" in mig.ledger_rows(ns["engine"])

    assert len(list(mig.iter_backups(db))) == 2


def test_backup_disabled_with_keep_zero(tmp_path, monkeypatch):
    db = tmp_path / "app.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY)")
    monkeypatch.setattr(mig, "backups_keep", lambda: 0)
    _fake_db(db)["init_db"]()
    assert list(mig.iter_backups(db)) == []


def test_backups_keep_setting_is_clamped(monkeypatch):
    monkeypatch.undo()  # drop the autouse stub of backups_keep
    for raw, expected in [(5, 5), (-4, 0), (10_000, mig.MAX_BACKUPS_KEEP), ("x", mig.DEFAULT_BACKUPS_KEEP)]:
        monkeypatch.setattr(mig, "_setting", lambda key, default, raw=raw: raw)
        assert mig.backups_keep() == expected


def _insert_ledger_row(db: Path, migration_id: str) -> None:
    with sqlite3.connect(db) as conn:
        conn.execute(
            "INSERT INTO schema_migrations (id, status) VALUES (?, ?)", (migration_id, "applied")
        )


def test_unknown_ledger_id_refuses_to_start_without_writing(tmp_path):
    db = tmp_path / "app.db"
    ns = _fake_db(db)
    ns["init_db"]()
    _insert_ledger_row(db, "_migrate_from_the_future")
    with sqlite3.connect(db) as conn:
        conn.execute("DROP TABLE tags")

    ns["CALLS"].clear()
    with pytest.raises(mig.DatabaseDowngradeError, match="_migrate_from_the_future") as exc:
        ns["init_db"]()
    assert mig.ALLOW_DOWNGRADE_ENV in str(exc.value)
    assert ns["CALLS"] == []
    assert "tags" not in _tables(db)


def test_newer_schema_version_refuses_and_override_allows(tmp_path, monkeypatch):
    db = tmp_path / "app.db"
    ns = _fake_db(db)
    ns["init_db"]()
    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE schema_meta SET value = ? WHERE key = 'schema_version'",
            (str(mig.SCHEMA_VERSION + 1),),
        )
    with pytest.raises(mig.DatabaseDowngradeError, match="schema version"):
        ns["init_db"]()

    monkeypatch.setenv(mig.ALLOW_DOWNGRADE_ENV, "1")
    ns["init_db"]()  # starts; the stored (newer) version is left alone
    with sqlite3.connect(db) as conn:
        stored = conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0]
    assert int(stored) == mig.SCHEMA_VERSION + 1


def test_retired_id_is_not_a_downgrade(tmp_path, monkeypatch):
    db = tmp_path / "app.db"
    ns = _fake_db(db)
    ns["init_db"]()
    _insert_ledger_row(db, "_migrate_removed_long_ago")
    monkeypatch.setattr(mig, "RETIRED_MIGRATION_IDS", frozenset({"_migrate_removed_long_ago"}))
    ns["init_db"]()


def test_logged_failure_is_recorded_and_stops_startup(tmp_path):
    db = tmp_path / "app.db"
    ns = _fake_db(db)
    ns["FAIL_LOG"].add("_migrate_create_notes")

    with pytest.raises(mig.MigrationError, match="_migrate_create_notes failed: .*disk on fire") as exc:
        ns["init_db"]()
    assert mig.ALLOW_FAILED_ENV in str(exc.value)
    assert "_migrate_create_tags" not in ns["CALLS"]
    row = mig.ledger_rows(ns["engine"])["_migrate_create_notes"]
    assert row["status"] == mig.STATUS_FAILED
    assert row["applied_at"] is None
    assert "disk on fire" in row["error"]

    # Once the cause is fixed the next start records success.
    ns["FAIL_LOG"].clear()
    ns["init_db"]()
    row = mig.ledger_rows(ns["engine"])["_migrate_create_notes"]
    assert row["status"] == mig.STATUS_APPLIED and row["error"] is None and row["applied_at"]


def test_optional_migration_failure_continues(tmp_path, monkeypatch):
    db = tmp_path / "app.db"
    ns = _fake_db(db)
    ns["FAIL_LOG"].add("_migrate_create_notes")
    monkeypatch.setattr(mig, "OPTIONAL_MIGRATION_IDS", frozenset({"_migrate_create_notes"}))

    ns["init_db"]()
    rows = mig.ledger_rows(ns["engine"])
    assert rows["_migrate_create_notes"]["status"] == mig.STATUS_FAILED
    assert rows["_migrate_create_tags"]["status"] == mig.STATUS_APPLIED


def test_allow_failed_env_restores_old_continue_behaviour(tmp_path, monkeypatch):
    db = tmp_path / "app.db"
    ns = _fake_db(db)
    ns["FAIL_LOG"].add("_migrate_create_notes")
    monkeypatch.setenv(mig.ALLOW_FAILED_ENV, "1")
    ns["init_db"]()
    assert "_migrate_create_tags" in ns["CALLS"]


def test_raising_migration_keeps_its_exception_and_is_recorded(tmp_path):
    db = tmp_path / "app.db"
    ns = _fake_db(db)
    ns["FAIL_RAISE"].add("_migrate_create_tags")
    with pytest.raises(RuntimeError, match="boom in _migrate_create_tags"):
        ns["init_db"]()
    rows = mig.ledger_rows(ns["engine"])
    assert rows["_migrate_create_tags"]["status"] == mig.STATUS_FAILED
    assert rows["_migrate_create_notes"]["status"] == mig.STATUS_APPLIED


def test_calls_outside_init_db_are_not_recorded(tmp_path):
    db = tmp_path / "app.db"
    ns = _fake_db(db)
    ns["FAIL_LOG"].add("_migrate_create_notes")
    ns["_migrate_create_notes"]()  # e.g. a test or route calling it directly
    assert mig.ledger_rows(ns["engine"]) == {}


def test_monkeypatched_migration_is_still_known(tmp_path):
    db = tmp_path / "app.db"
    ns = _fake_db(db)
    ns["init_db"]()
    ns["_migrate_create_tags"] = lambda: None  # replaced by a caller after install
    ns["init_db"]()  # its ledger row must not look like a downgrade


def test_registered_migration_runs_once_after_legacy(tmp_path):
    db = tmp_path / "app.db"
    runs = []

    @mig.register_migration("2026_12_18_add_note_title")
    def _add_title(conn):
        runs.append(1)
        conn.execute(text("ALTER TABLE notes ADD COLUMN title TEXT"))

    ns = _fake_db(db)
    ns["init_db"]()
    ns["init_db"]()
    assert runs == [1]
    assert mig.ledger_rows(ns["engine"])["2026_12_18_add_note_title"]["status"] == mig.STATUS_APPLIED


def test_failed_registered_migration_rolls_back_and_stops(tmp_path):
    db = tmp_path / "app.db"

    @mig.register_migration("2026_12_18_half_done")
    def _half(conn):
        conn.execute(text("CREATE TABLE half (id INTEGER)"))
        raise ValueError("second step broke")

    ns = _fake_db(db)
    with pytest.raises(mig.MigrationError, match="2026_12_18_half_done failed"):
        ns["init_db"]()
    assert "half" not in _tables(db)
    assert mig.ledger_rows(ns["engine"])["2026_12_18_half_done"]["status"] == mig.STATUS_FAILED


# --- end to end against the real core.database ------------------------------


def _import_core_database(tmp_path: Path, **extra_env) -> subprocess.CompletedProcess:
    data_dir = tmp_path / "data"
    data_dir.mkdir(exist_ok=True)
    env = {
        k: v for k, v in os.environ.items()
        if k not in (mig.ALLOW_DOWNGRADE_ENV, mig.ALLOW_FAILED_ENV)
    }
    env.update({
        "ODYSSEUS_DATA_DIR": str(data_dir),
        "DATABASE_URL": f"sqlite:///{tmp_path / 'app.db'}",
        **extra_env,
    })
    return subprocess.run(
        [sys.executable, "-c", "import core.database"],
        env=env, cwd=REPO_ROOT, capture_output=True, text=True, timeout=300,
    )


def _columns(db: Path, table: str) -> set[str]:
    with sqlite3.connect(db) as conn:
        return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def test_real_upgrade_from_pre_ledger_schema(tmp_path):
    db = tmp_path / "app.db"
    first = _import_core_database(tmp_path)
    assert first.returncode == 0, first.stderr

    # Turn it into a database from an older build: no ledger, and a column
    # that a later _migrate_* adds is missing.
    with sqlite3.connect(db) as conn:
        conn.execute("DROP TABLE schema_migrations")
        conn.execute("DROP TABLE schema_meta")
        conn.execute("ALTER TABLE scheduled_tasks DROP COLUMN notifications_enabled")
    assert "notifications_enabled" not in _columns(db, "scheduled_tasks")

    second = _import_core_database(tmp_path)
    assert second.returncode == 0, second.stderr
    assert "notifications_enabled" in _columns(db, "scheduled_tasks")
    with sqlite3.connect(db) as conn:
        rows = dict(conn.execute("SELECT id, status FROM schema_migrations"))
        version = conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()
    assert rows["_migrate_add_notifications_enabled"] == mig.STATUS_APPLIED
    assert set(rows.values()) == {mig.STATUS_APPLIED}
    assert int(version[0]) == mig.SCHEMA_VERSION
    backups = list(mig.iter_backups(db))
    assert len(backups) == 1
    assert "notifications_enabled" not in _columns(backups[0], "scheduled_tasks")


def test_real_start_refuses_database_from_newer_build(tmp_path):
    db = tmp_path / "app.db"
    assert _import_core_database(tmp_path).returncode == 0
    _insert_ledger_row(db, "_migrate_only_in_a_newer_build")

    refused = _import_core_database(tmp_path)
    assert refused.returncode != 0
    assert "DatabaseDowngradeError" in refused.stderr
    assert "_migrate_only_in_a_newer_build" in refused.stderr

    allowed = _import_core_database(tmp_path, **{mig.ALLOW_DOWNGRADE_ENV: "1"})
    assert allowed.returncode == 0, allowed.stderr

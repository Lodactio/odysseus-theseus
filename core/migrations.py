"""Versioned migration ledger for the application database.

``core.database.init_db()`` runs about seventy idempotent ``_migrate_*``
functions on every start. Before this module they were unversioned: nothing
recorded which had run, a failure was logged as a warning and startup carried
on, an older build could open a database written by a newer one, and no copy
of the database was taken before a schema change.

This module adds, without changing those functions:

* a ledger table ``schema_migrations`` (one row per migration id, the
  function name for the existing ones) and a ``schema_meta`` row holding
  ``schema_version``;
* downgrade protection: startup refuses when the database records a ledger
  id or a schema version this build does not know, unless
  ``ODYSSEUS_ALLOW_DB_DOWNGRADE`` is set;
* an online SQLite backup next to the database before the first migration
  the ledger has never seen runs on a non-empty database, pruned to the
  newest ``db_migration_backups_keep`` copies;
* failure handling: a migration that raises is recorded as ``failed`` and
  its exception propagates as before. One that logs a failure (most existing
  functions catch their own errors and log "... failed: ..."; detected from
  WARNING-or-higher records on the starting thread) is recorded as
  ``failed`` and now stops startup with :class:`MigrationError`, unless the
  migration is listed as optional or ``ODYSSEUS_ALLOW_FAILED_MIGRATIONS`` is
  set.

Existing (legacy) migrations keep running on every start, as before, because
several of them are backfills or invariant repairs meant to re-run. The ledger
records the first successful run, the latest status and a checksum. New-style
migrations registered with :func:`register_migration` run once, inside one
transaction together with their ledger row.

``install_ledger(namespace)`` wraps every ``_migrate_*`` function and
``init_db`` in a module namespace. The wrappers only record when called by
``init_db`` itself on the starting thread; any other caller (routes, tests)
gets the original function's behaviour. A new ``_migrate_*`` function added
to ``core.database`` and called from ``init_db`` is picked up automatically.
"""

from __future__ import annotations

import contextvars
import functools
import hashlib
import inspect
import logging
import os
import shutil
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from sqlalchemy import inspect as sa_inspect, text
from sqlalchemy.exc import IntegrityError

logger = logging.getLogger(__name__)

# Bump when a change makes the database unsafe for older builds even when
# they know every ledger id (for example a column whose meaning changed).
SCHEMA_VERSION = 1

LEDGER_TABLE = "schema_migrations"
META_TABLE = "schema_meta"
SCHEMA_VERSION_KEY = "schema_version"

STATUS_APPLIED = "applied"
STATUS_FAILED = "failed"

ALLOW_DOWNGRADE_ENV = "ODYSSEUS_ALLOW_DB_DOWNGRADE"
ALLOW_FAILED_ENV = "ODYSSEUS_ALLOW_FAILED_MIGRATIONS"

BACKUPS_KEEP_SETTING = "db_migration_backups_keep"
DEFAULT_BACKUPS_KEEP = 3
MAX_BACKUPS_KEEP = 100
BACKUP_INFIX = ".pre-migration-"
BACKUP_SUFFIX = ".bak"
# Free space required before a backup, as a multiple of the database size.
BACKUP_FREE_SPACE_FACTOR = 1.1

LEGACY_PREFIX = "_migrate_"

# Ids that older builds recorded and this build deliberately no longer has.
# Listing an id here keeps its ledger row from looking like a downgrade.
RETIRED_MIGRATION_IDS: frozenset[str] = frozenset()

# Legacy migrations whose logged failure must not stop startup. These were
# written to degrade or retry on the next start: legacy JSON-file imports,
# the optional FTS index, settings-driven seeding and the plaintext-secret
# encryption sweeps (which log "will retry next start").
OPTIONAL_MIGRATION_IDS: frozenset[str] = frozenset({
    "_migrate_assign_legacy_owner",
    "_migrate_chat_messages_fts",
    "_migrate_seed_email_account",
    "_migrate_encrypt_email_passwords",
    "_migrate_encrypt_signatures",
    "_migrate_encrypt_endpoint_keys",
})

_TRUTHY = {"1", "true", "yes", "on"}


class MigrationError(RuntimeError):
    """Startup must stop: a migration, the ledger or the backup failed."""


class DatabaseDowngradeError(MigrationError):
    """The database was written by a newer build than this one."""


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in _TRUTHY


def _setting(key: str, default):
    try:
        from src.settings import get_setting

        return get_setting(key, default)
    except Exception:
        return default


def backups_keep() -> int:
    """Number of pre-migration backups to keep; 0 disables them."""
    raw = _setting(BACKUPS_KEEP_SETTING, DEFAULT_BACKUPS_KEEP)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_BACKUPS_KEEP
    return max(0, min(MAX_BACKUPS_KEEP, value))


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def checksum_of(fn: Callable) -> str:
    """Stable-ish fingerprint of a migration body (informational)."""
    target = inspect.unwrap(fn)
    try:
        payload = inspect.getsource(target).encode("utf-8")
    except (OSError, TypeError):
        code = getattr(target, "__code__", None)
        payload = code.co_code if code is not None else repr(target).encode()
    return hashlib.sha256(payload).hexdigest()[:16]


# --- new-style registry -----------------------------------------------------


@dataclass(frozen=True)
class RegisteredMigration:
    id: str
    fn: Callable[[Any], None]  # receives a SQLAlchemy Connection in a transaction
    optional: bool = False


_REGISTRY: dict[str, RegisteredMigration] = {}


def register_migration(migration_id: str, *, optional: bool = False):
    """Register a run-once migration. ``fn(conn)`` runs inside one transaction
    with its ledger row, after the legacy ``_migrate_*`` functions, in
    registration order. Ids must be unique and never reused."""

    def decorator(fn):
        known = _REGISTRY.get(migration_id)
        # The same function again is a module that was loaded a second time.
        if known and (known.fn.__module__, known.fn.__qualname__) != (fn.__module__, fn.__qualname__):
            raise ValueError(f"duplicate migration id {migration_id!r}")
        _REGISTRY[migration_id] = RegisteredMigration(migration_id, fn, optional)
        return fn

    return decorator


def registered_migrations() -> list[RegisteredMigration]:
    return list(_REGISTRY.values())


# --- log capture for legacy functions that swallow their errors -------------


class _FailureCapture(logging.Handler):
    """Collects failure-looking records logged on one thread."""

    def __init__(self, thread_id: int):
        super().__init__(level=logging.WARNING)
        self.thread_id = thread_id
        self.failures: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        if record.thread != self.thread_id:
            return
        try:
            message = record.getMessage()
        except Exception:
            message = str(record.msg)
        if record.levelno >= logging.ERROR or "failed" in message.lower():
            self.failures.append(message)


# --- runner -----------------------------------------------------------------


@dataclass
class _Result:
    status: str
    checksum: str
    duration_ms: int
    error: Optional[str] = None


@dataclass
class MigrationRunner:
    engine: Any
    known_ids: set[str]
    db_path: Optional[str] = None
    # None means the module-level OPTIONAL_/RETIRED_MIGRATION_IDS, read at run time.
    optional_ids: Optional[frozenset[str]] = None
    retired_ids: Optional[frozenset[str]] = None
    schema_version: int = SCHEMA_VERSION
    keep_backups: Optional[int] = None
    registry: Optional[list[RegisteredMigration]] = None

    ledger_ok: bool = False
    seen: dict[str, str] = field(default_factory=dict)  # id -> status before this start
    stored_version: Optional[int] = None
    db_was_empty: bool = True
    backup_path: Optional[Path] = None
    backup_done: bool = False
    results: dict[str, _Result] = field(default_factory=dict)
    depth: int = 0

    # -- start -----------------------------------------------------------

    def start(self) -> None:
        """Read the ledger, refuse downgrades, then create the ledger tables."""
        try:
            with self.engine.connect() as conn:
                tables = set(sa_inspect(conn).get_table_names())
                self.db_was_empty = not (tables - {LEDGER_TABLE, META_TABLE})
                if LEDGER_TABLE in tables:
                    for row in conn.execute(text(f"SELECT id, status FROM {LEDGER_TABLE}")):
                        self.seen[row[0]] = row[1]
                if META_TABLE in tables:
                    raw = conn.execute(
                        text(f"SELECT value FROM {META_TABLE} WHERE key = :k"),
                        {"k": SCHEMA_VERSION_KEY},
                    ).scalar()
                    if raw is not None:
                        try:
                            self.stored_version = int(raw)
                        except (TypeError, ValueError):
                            self.stored_version = None
        except Exception as exc:
            raise MigrationError(f"Could not read the database before migrating: {exc}") from exc

        self._check_downgrade()

        try:
            with self.engine.begin() as conn:
                conn.execute(text(
                    f"CREATE TABLE IF NOT EXISTS {LEDGER_TABLE} ("
                    "id VARCHAR(200) PRIMARY KEY, "
                    "applied_at TIMESTAMP, "
                    "last_run_at TIMESTAMP, "
                    "checksum VARCHAR(64), "
                    "duration_ms INTEGER, "
                    "status VARCHAR(20) NOT NULL, "
                    "error TEXT)"
                ))
                conn.execute(text(
                    f"CREATE TABLE IF NOT EXISTS {META_TABLE} ("
                    "key VARCHAR(100) PRIMARY KEY, value TEXT)"
                ))
            self.ledger_ok = True
        except Exception as exc:
            # A read-only database used to start; keep that, without a ledger.
            logger.warning("Migration ledger unavailable; running without it: %s", exc)

    def _check_downgrade(self) -> None:
        retired = RETIRED_MIGRATION_IDS if self.retired_ids is None else self.retired_ids
        unknown = sorted(set(self.seen) - self.known_ids - set(retired))
        newer = self.stored_version is not None and self.stored_version > self.schema_version
        if not unknown and not newer:
            return
        parts = []
        if newer:
            parts.append(
                f"schema version {self.stored_version} (this build knows {self.schema_version})"
            )
        if unknown:
            shown = ", ".join(unknown[:5]) + (" ..." if len(unknown) > 5 else "")
            parts.append(f"migration(s) this build does not know: {shown}")
        where = f" at {self.db_path}" if self.db_path else ""
        message = (
            f"The database{where} was upgraded by a newer version of Odysseus: "
            + "; ".join(parts)
            + ". Refusing to start so this older version does not write to it. "
            "Run the newer version, or restore a pre-migration backup "
            f"(*{BACKUP_INFIX}*{BACKUP_SUFFIX} next to the database). To start anyway "
            f"at your own risk, set {ALLOW_DOWNGRADE_ENV}=1."
        )
        if _env_flag(ALLOW_DOWNGRADE_ENV):
            logger.warning("%s (continuing: %s is set)", message, ALLOW_DOWNGRADE_ENV)
            return
        raise DatabaseDowngradeError(message)

    # -- backup ----------------------------------------------------------

    def _needs_backup(self, migration_id: str) -> bool:
        return (
            not self.backup_done
            and not self.db_was_empty
            and self.ledger_ok_or_unread()
            and migration_id not in self.seen
        )

    def ledger_ok_or_unread(self) -> bool:
        # Without a ledger every migration looks new; back up only when the
        # ledger works, so a read-only database does not copy itself each start.
        return self.ledger_ok

    def _ensure_backup(self) -> None:
        self.backup_done = True
        if not self.db_path:
            logger.info("No pre-migration backup: database is not a SQLite file")
            return
        keep = backups_keep() if self.keep_backups is None else self.keep_backups
        if keep <= 0:
            logger.warning("Pre-migration backup disabled (%s=0)", BACKUPS_KEEP_SETTING)
            return
        src = Path(self.db_path)
        if not src.is_file():
            return
        stamp = _utcnow_naive().strftime("%Y%m%dT%H%M%S%fZ")
        dst = src.with_name(f"{src.name}{BACKUP_INFIX}{stamp}{BACKUP_SUFFIX}")
        try:
            size = sum(
                p.stat().st_size for p in (src, Path(f"{src}-wal")) if p.exists()
            )
            free = shutil.disk_usage(src.parent).free
            if free < size * BACKUP_FREE_SPACE_FACTOR:
                raise OSError(
                    f"not enough free disk space ({free} bytes free, database is {size} bytes)"
                )
            from core.session_header_migration import backup_sqlite_database

            backup_sqlite_database(src, dst)
        except Exception as exc:
            raise MigrationError(
                f"Could not back up {src} before migrating it: {exc}. Free disk space or "
                f"fix permissions, or set {BACKUPS_KEEP_SETTING}=0 to migrate without a backup."
            ) from exc
        self.backup_path = dst
        logger.info("Pre-migration backup written to %s", dst)
        self._prune_backups(src, keep)

    @staticmethod
    def _prune_backups(src: Path, keep: int) -> None:
        pattern = f"{src.name}{BACKUP_INFIX}*{BACKUP_SUFFIX}"
        backups = sorted(src.parent.glob(pattern), key=lambda p: p.name)
        for old in backups[:-keep] if keep else backups:
            try:
                old.unlink()
            except OSError as exc:
                logger.warning("Could not prune old backup %s: %s", old, exc)

    # -- running ---------------------------------------------------------

    def _failure_message(self, migration_id: str, error: str) -> str:
        backup = f" A backup taken before migrating is at {self.backup_path}." if self.backup_path else ""
        return (
            f"Database migration {migration_id} failed: {error}. Startup stopped so the "
            f"app does not run on a half-migrated database.{backup} Fix the cause and "
            f"restart; to start anyway as older versions did, set {ALLOW_FAILED_ENV}=1."
        )

    def run_legacy(self, migration_id: str, fn: Callable, args, kwargs):
        if self._needs_backup(migration_id):
            self._ensure_backup()
        capture = _FailureCapture(threading.get_ident())
        root = logging.getLogger()
        root.addHandler(capture)
        started = time.monotonic()
        try:
            result = fn(*args, **kwargs)
        except Exception as exc:
            # Raising migrations already stopped startup before the ledger;
            # keep the original exception type for callers that catch it.
            self._record(migration_id, fn, started, STATUS_FAILED, f"{type(exc).__name__}: {exc}")
            self._flush()
            logger.error("%s", self._failure_message(migration_id, str(exc)))
            raise
        finally:
            root.removeHandler(capture)
        if capture.failures:
            error = "; ".join(capture.failures)[:2000]
            self._record(migration_id, fn, started, STATUS_FAILED, error)
            self._flush()
            optional = OPTIONAL_MIGRATION_IDS if self.optional_ids is None else self.optional_ids
            if migration_id in optional:
                logger.warning("Optional migration %s failed; continuing: %s", migration_id, error)
            elif _env_flag(ALLOW_FAILED_ENV):
                logger.error("%s (continuing: %s is set)",
                             self._failure_message(migration_id, error), ALLOW_FAILED_ENV)
            else:
                raise MigrationError(self._failure_message(migration_id, error))
        else:
            self._record(migration_id, fn, started, STATUS_APPLIED, None)
        return result

    def run_registered(self) -> None:
        for mig in (registered_migrations() if self.registry is None else self.registry):
            if self.seen.get(mig.id) == STATUS_APPLIED or (
                mig.id in self.results and self.results[mig.id].status == STATUS_APPLIED
            ):
                continue
            if self._needs_backup(mig.id):
                self._ensure_backup()
            started = time.monotonic()
            try:
                with self.engine.begin() as conn:
                    if conn.dialect.name == "sqlite":
                        # pysqlite does not open a transaction before DDL, so
                        # without this a failed migration leaves half its DDL.
                        conn.exec_driver_sql("BEGIN")
                    mig.fn(conn)
                    if self.ledger_ok:
                        self._record(mig.id, mig.fn, started, STATUS_APPLIED, None)
                        self._write_rows(conn, {mig.id: self.results.pop(mig.id)})
            except MigrationError:
                raise
            except Exception as exc:
                self._record(mig.id, mig.fn, started, STATUS_FAILED, f"{type(exc).__name__}: {exc}")
                self._flush()
                if mig.optional:
                    logger.warning("Optional migration %s failed; will retry next start: %s", mig.id, exc)
                    continue
                raise MigrationError(self._failure_message(mig.id, str(exc))) from exc

    def _record(self, migration_id, fn, started, status, error) -> None:
        self.results[migration_id] = _Result(
            status=status,
            checksum=checksum_of(fn),
            duration_ms=int((time.monotonic() - started) * 1000),
            error=error,
        )

    def _write_rows(self, conn, rows: dict[str, _Result]) -> None:
        now = _utcnow_naive()
        for mig_id, res in rows.items():
            applied_at = now if res.status == STATUS_APPLIED else None
            params = {
                "id": mig_id, "now": now, "applied_at": applied_at, "checksum": res.checksum,
                "duration_ms": res.duration_ms, "status": res.status, "error": res.error,
            }
            updated = conn.execute(text(
                f"UPDATE {LEDGER_TABLE} SET last_run_at = :now, checksum = :checksum, "
                "status = :status, error = :error, "
                "applied_at = COALESCE(applied_at, :applied_at), "
                "duration_ms = CASE WHEN applied_at IS NULL THEN :duration_ms ELSE duration_ms END "
                "WHERE id = :id"
            ), params).rowcount
            if not updated:
                conn.execute(text(
                    f"INSERT INTO {LEDGER_TABLE} "
                    "(id, applied_at, last_run_at, checksum, duration_ms, status, error) "
                    "VALUES (:id, :applied_at, :now, :checksum, :duration_ms, :status, :error)"
                ), params)

    def _flush(self) -> None:
        """Write rows whose status or checksum changed since this start began."""
        if not self.ledger_ok or not self.results:
            return
        pending, self.results = self.results, {}
        try:
            with self.engine.begin() as conn:
                self._write_rows(conn, pending)
        except IntegrityError:
            # Another process inserted the same ids first; retry as updates.
            with self.engine.begin() as conn:
                self._write_rows(conn, pending)
        except Exception as exc:
            raise MigrationError(f"Could not write the migration ledger: {exc}") from exc

    def finish(self) -> None:
        self.run_registered()
        self._flush()
        if not self.ledger_ok:
            return
        if self.stored_version is not None and self.stored_version >= self.schema_version:
            return
        try:
            with self.engine.begin() as conn:
                updated = conn.execute(
                    text(f"UPDATE {META_TABLE} SET value = :v WHERE key = :k"),
                    {"v": str(self.schema_version), "k": SCHEMA_VERSION_KEY},
                ).rowcount
                if not updated:
                    conn.execute(
                        text(f"INSERT INTO {META_TABLE} (key, value) VALUES (:k, :v)"),
                        {"v": str(self.schema_version), "k": SCHEMA_VERSION_KEY},
                    )
        except Exception as exc:
            raise MigrationError(f"Could not record the schema version: {exc}") from exc


# --- wiring into core.database ----------------------------------------------

_ACTIVE: contextvars.ContextVar[Optional[MigrationRunner]] = contextvars.ContextVar(
    "odysseus_migration_runner", default=None
)


def _wrap_legacy(fn: Callable, migration_id: str) -> Callable:
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        runner = _ACTIVE.get()
        if runner is None or runner.depth:
            return fn(*args, **kwargs)
        runner.depth += 1
        try:
            return runner.run_legacy(migration_id, fn, args, kwargs)
        finally:
            runner.depth -= 1

    wrapper.__odysseus_migration_id__ = migration_id
    return wrapper


def legacy_migration_ids(namespace: dict) -> set[str]:
    module = namespace.get("__name__")
    return {
        name for name, obj in namespace.items()
        if name.startswith(LEGACY_PREFIX) and callable(obj)
        and getattr(inspect.unwrap(obj), "__module__", None) == module
    }


def install_ledger(namespace: dict, *, init_name: str = "init_db") -> None:
    """Wrap ``_migrate_*`` functions and ``init_db`` in ``namespace``.

    ``namespace`` must provide ``engine`` and ``_sqlite_db_path`` (read at
    call time, so tests that swap the engine keep working).
    """
    ids = legacy_migration_ids(namespace)
    # Ids known when the module loaded stay known even if a caller later
    # replaces a function (tests monkeypatch some), so its ledger row is
    # never mistaken for one written by a newer build.
    install_ids = frozenset(ids)
    for name in ids:
        obj = namespace[name]
        if not hasattr(obj, "__odysseus_migration_id__"):
            namespace[name] = _wrap_legacy(obj, name)

    init_fn = namespace[init_name]
    if getattr(init_fn, "__odysseus_ledger__", False):
        return

    @functools.wraps(init_fn)
    def init_with_ledger(*args, **kwargs):
        eng = namespace["engine"]
        runner = MigrationRunner(
            engine=eng,
            known_ids=(
                set(install_ids)
                | legacy_migration_ids(namespace)
                | {m.id for m in registered_migrations()}
            ),
            db_path=namespace["_sqlite_db_path"](eng.url),
        )
        runner.start()
        token = _ACTIVE.set(runner)
        try:
            result = init_fn(*args, **kwargs)
            runner.finish()
        finally:
            _ACTIVE.reset(token)
        return result

    init_with_ledger.__odysseus_ledger__ = True
    namespace[init_name] = init_with_ledger


def ledger_rows(engine) -> dict[str, dict]:
    """Ledger contents keyed by id (for diagnostics and tests)."""
    with engine.connect() as conn:
        if LEDGER_TABLE not in sa_inspect(conn).get_table_names():
            return {}
        rows = conn.execute(text(
            f"SELECT id, applied_at, last_run_at, checksum, duration_ms, status, error FROM {LEDGER_TABLE}"
        )).mappings().all()
    return {row["id"]: dict(row) for row in rows}


def iter_backups(db_path: str | Path) -> Iterable[Path]:
    src = Path(db_path)
    return sorted(src.parent.glob(f"{src.name}{BACKUP_INFIX}*{BACKUP_SUFFIX}"), key=lambda p: p.name)

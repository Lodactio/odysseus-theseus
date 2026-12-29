"""Shared, atomic, SQLite-backed store for single-use delegated authority tickets.

Replaces the process-local ``_DELEGATED_TICKETS`` dictionary in
``src/agent_runtime/authority.py`` (#261) without altering authorization policy
or ``RequestAuthority`` semantics:

- Stores only the SHA-256 hash of each ticket token (never plaintext tokens).
- Seals the authority snapshot inside a Fernet-encrypted envelope bound to
  ``(ticket_hash, owner, session_id, expires_at_ms)`` using ``src.secret_storage``
  (shared across processes pointing at the same ``ODYSSEUS_DATA_DIR``).
- Uses wall-clock UTC milliseconds (``time.time()``) so expiry holds across
  restarts and separate worker processes.
- Consumes tickets atomically with a single ``DELETE ... RETURNING`` statement
  so concurrent consumers across threads or processes allow at most one winner,
  and tampered/mismatched/expired rows are destructively consumed and fail closed.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import secrets
import threading
import time
from typing import Any, Callable, Optional
import weakref

from sqlalchemy import func, select, text

from core import database
from core.database import DelegatedAuthorityTicket
from src.secret_storage import decrypt_json_strict, encrypt_json, is_encrypted

DEFAULT_MAX_DELEGATED_TICKETS = 4096
_MIN_TTL_MS = 1000
_MAX_TTL_MS = 600_000
_ENVELOPE_VERSION = 1


def _norm_owner(owner: Any) -> str:
    return str(owner or "").strip().casefold()


def _hash_ticket(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _now_ms() -> int:
    return int(time.time() * 1000)


class DelegatedTicketStore:
    """Atomic single-use delegated ticket store backed by the app database."""

    def __init__(
        self,
        session_factory: Optional[Callable[[], Any]] = None,
        *,
        max_tickets: int = DEFAULT_MAX_DELEGATED_TICKETS,
    ) -> None:
        self._factory = session_factory
        self._max_tickets = max(1, int(max_tickets))
        self._ensured_lock = threading.Lock()
        self._ensured_binds: weakref.WeakSet[Any] = weakref.WeakSet()

    def _ensure_table(self, bind: Any) -> None:
        if bind is None:
            return
        with self._ensured_lock:
            if bind in self._ensured_binds:
                return
            DelegatedAuthorityTicket.__table__.create(bind=bind, checkfirst=True)
            self._ensured_binds.add(bind)

    @contextmanager
    def _transaction(self):
        db = (self._factory or database.SessionLocal)()
        try:
            self._ensure_table(db.get_bind())
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def issue(
        self,
        scoped: Any,
        *,
        owner: str,
        session_id: str,
        ttl_seconds: float = 300.0,
    ) -> str:
        """Persist a sealed, single-use delegated authority ticket and return its raw token."""
        norm_owner = _norm_owner(owner)
        sid = str(session_id or "").strip()
        now_ms = _now_ms()
        ttl_ms = max(_MIN_TTL_MS, min(int(round(float(ttl_seconds) * 1000)), _MAX_TTL_MS))
        expires_at_ms = now_ms + ttl_ms

        ticket = secrets.token_urlsafe(32)
        ticket_hash = _hash_ticket(ticket)
        envelope = {
            "v": _ENVELOPE_VERSION,
            "ticket_hash": ticket_hash,
            "owner": norm_owner,
            "session_id": sid,
            "expires_at_ms": expires_at_ms,
            "authority": scoped.to_dict(),
        }
        sealed = encrypt_json(envelope)

        with self._transaction() as db:
            # Acquire SQLite write lock up front and purge expired rows before checking capacity.
            db.execute(
                text("DELETE FROM delegated_authority_tickets WHERE expires_at_ms <= :now_ms"),
                {"now_ms": now_ms},
            )
            active_count = int(
                db.execute(select(func.count()).select_from(DelegatedAuthorityTicket)).scalar() or 0
            )
            if active_count >= self._max_tickets:
                raise RuntimeError("Delegated authority ticket capacity exceeded")
            db.add(
                DelegatedAuthorityTicket(
                    ticket_hash=ticket_hash,
                    owner=norm_owner,
                    session_id=sid,
                    expires_at_ms=expires_at_ms,
                    payload=sealed,
                )
            )
        return ticket

    def consume(
        self,
        ticket: str,
        *,
        owner: str | None,
        session_id: str | None,
        owner_created_lookup: Callable[[str], float | None],
    ) -> Any | None:
        """Atomically consume and validate a single-use delegated ticket.

        Always fails closed: returns ``None`` on missing, unknown, expired,
        reused, wrong-owner, wrong-session, revoked-account, unencrypted, or
        tampered tickets. Database lock/transport errors propagate loudly.
        """
        from src.agent_runtime.authority import RequestAuthority

        raw = str(ticket or "").strip()
        if not raw:
            return None
        norm_owner = _norm_owner(owner)
        sid = str(session_id or "").strip()
        now_ms = _now_ms()
        ticket_hash = _hash_ticket(raw)

        with self._transaction() as db:
            row = db.execute(
                text(
                    "DELETE FROM delegated_authority_tickets "
                    "WHERE ticket_hash = :ticket_hash "
                    "RETURNING ticket_hash, owner, session_id, expires_at_ms, payload"
                ),
                {"ticket_hash": ticket_hash},
            ).first()
            db.execute(
                text("DELETE FROM delegated_authority_tickets WHERE expires_at_ms <= :now_ms"),
                {"now_ms": now_ms},
            )

        if row is None:
            return None

        row_hash, row_owner, row_session_id, row_expires_ms, row_payload = row
        try:
            row_expires_int = int(row_expires_ms)
        except (TypeError, ValueError):
            return None
        if row_expires_int <= now_ms:
            return None
        if row_hash != ticket_hash or row_owner != norm_owner or row_session_id != sid:
            return None
        if not isinstance(row_payload, str) or not is_encrypted(row_payload):
            return None

        try:
            envelope = decrypt_json_strict(row_payload, context="delegated_authority_ticket")
        except Exception:
            return None
        if not isinstance(envelope, dict):
            return None
        if (
            envelope.get("v") != _ENVELOPE_VERSION
            or envelope.get("ticket_hash") != ticket_hash
            or envelope.get("owner") != norm_owner
            or envelope.get("session_id") != sid
            or type(envelope.get("expires_at_ms")) is not int
            or envelope.get("expires_at_ms") != row_expires_int
            or envelope["expires_at_ms"] <= now_ms
        ):
            return None

        try:
            scoped = RequestAuthority.from_dict(envelope.get("authority"))
        except Exception:
            return None
        if (
            scoped.inherited is not True
            or _norm_owner(scoped.owner) != norm_owner
            or scoped.session_id != sid
        ):
            return None

        if scoped.owner_created is not None:
            current_stamp = owner_created_lookup(norm_owner)
            if current_stamp is None or current_stamp != scoped.owner_created:
                return None
        return scoped

    def revoke(self, ticket: str | None) -> bool:
        """Idempotently revoke an unused delegated ticket."""
        raw = str(ticket or "").strip()
        if not raw:
            return False
        ticket_hash = _hash_ticket(raw)
        with self._transaction() as db:
            result = db.execute(
                text("DELETE FROM delegated_authority_tickets WHERE ticket_hash = :ticket_hash"),
                {"ticket_hash": ticket_hash},
            )
            return int(result.rowcount or 0) > 0

    def purge_expired(self, now_ms: int | None = None) -> int:
        """Delete expired ticket rows and return the number removed."""
        cutoff = _now_ms() if now_ms is None else int(now_ms)
        with self._transaction() as db:
            result = db.execute(
                text("DELETE FROM delegated_authority_tickets WHERE expires_at_ms <= :now_ms"),
                {"now_ms": cutoff},
            )
            return int(result.rowcount or 0)

    def count(self) -> int:
        """Return total stored ticket rows."""
        with self._transaction() as db:
            return int(
                db.execute(select(func.count()).select_from(DelegatedAuthorityTicket)).scalar() or 0
            )

    def clear(self) -> int:
        """Remove all stored ticket rows (intended for test isolation)."""
        with self._transaction() as db:
            result = db.execute(text("DELETE FROM delegated_authority_tickets"))
            return int(result.rowcount or 0)


delegated_ticket_store = DelegatedTicketStore()

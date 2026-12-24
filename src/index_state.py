"""How far a search index has followed the change log, and who may move it.

Decision 0006, points 7 and 8. A position only moves forward, and only under a
claim, as for jobs (src/job_store.py).
"""
from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Optional

from sqlalchemy import delete, func, or_, select, update

from core.database import IndexState, InformationChange
from src.job_store import claim_seconds


class ClaimTaken(RuntimeError):
    """Someone else follows the log for this index now."""


@dataclass(frozen=True)
class IndexClaim:
    name: str
    number: int
    position: int
    collection: Optional[str]


def last_change(db, kind: str) -> int:
    return db.scalar(select(func.max(InformationChange.number)).where(InformationChange.kind == kind)) or 0


def followed(db, name: str, collection: str) -> Optional[int]:
    """The position of an index, or None when it must be compared completely first."""
    state = db.get(IndexState, name)
    if state is None or state.collection != collection or state.compared_at is None:
        return None
    return state.position


def claim(db, name: str) -> IndexClaim:
    """Raises ClaimTaken while another claim is valid."""
    now = time.time()
    state = db.get(IndexState, name)
    if state is None:
        db.add(IndexState(name=name, position=0, claim_number=0))
        db.flush()
        state = db.get(IndexState, name)
    number = state.claim_number + 1
    taken = db.execute(update(IndexState).where(
        IndexState.name == name, IndexState.claim_number == state.claim_number,
        or_(IndexState.claim_expires_at.is_(None), IndexState.claim_expires_at <= now),
    ).values(claim_number=number, claim_expires_at=now + claim_seconds())
        .execution_options(synchronize_session=False)).rowcount
    if not taken:
        raise ClaimTaken(name)
    return IndexClaim(name, number, state.position, state.collection if state.compared_at else None)


def _update(db, held: IndexClaim, *conditions, **values) -> None:
    changed = db.execute(update(IndexState).where(
        IndexState.name == held.name, IndexState.claim_number == held.number, *conditions,
    ).values(**values).execution_options(synchronize_session=False)).rowcount
    if not changed:
        raise ClaimTaken(held.name)


def renew(db, held: IndexClaim) -> None:
    _update(db, held, claim_expires_at=time.time() + claim_seconds())


def advance(db, held: IndexClaim, position: int) -> None:
    _update(db, held, IndexState.position <= position,
            position=position, claim_expires_at=time.time() + claim_seconds())


def compared(db, held: IndexClaim, position: int, collection: str) -> None:
    """After a complete comparison, which may also start again from a lower
    position: the log can be older than the index after restoring a backup."""
    _update(db, held, position=position, collection=collection, compared_at=time.time(),
            claim_expires_at=time.time() + claim_seconds())


def release(db, held: IndexClaim) -> None:
    db.execute(update(IndexState).where(
        IndexState.name == held.name, IndexState.claim_number == held.number,
    ).values(claim_expires_at=None).execution_options(synchronize_session=False))


def forget_followed(db, kind: str, names: list[str]) -> None:
    """Drop the states of configurations no longer used, and the changes that
    every remaining index has handled. The newest change stays, so that
    :func:`last_change` keeps its meaning."""
    db.execute(delete(IndexState).where(IndexState.name.startswith(f"{kind}:"), IndexState.name.not_in(names))
               .execution_options(synchronize_session=False))
    position = db.scalar(select(func.min(IndexState.position)).where(IndexState.name.in_(names)))
    if position:
        db.execute(delete(InformationChange).where(
            InformationChange.kind == kind, InformationChange.number < min(position, last_change(db, kind)),
        ).execution_options(synchronize_session=False))

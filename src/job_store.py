"""Durable tasks, jobs and attempts (docs/theseus/decisions/0004-execution-contract.md).

A runner takes a *claim* on a job. Every claim has a higher number than the
last, and every write a runner makes compares that number in the same SQL
statement. A runner that lost its job, because its claim ran out and another
took over or because someone pressed Stop, gets :class:`ClaimLost` and must
stop. It cannot overwrite its replacement.

The number is what protects a job, not the clock. A claim that ran out but was
not taken over (a laptop that slept) can still be renewed.

Reads for a person take a :class:`Caller` and compare it with the job's current
owner each time. The runner's methods take its claim instead.

All methods are synchronous and may wait for SQLite's write lock. Call them
from a thread when the event loop must stay free.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence
import uuid

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.exc import IntegrityError

from core import database
from core.database import (
    ExecutionArtifact, ExecutionAttempt, ExecutionEvent, ExecutionJob, ExecutionTask, utcnow_naive,
)
from src.execution.caller import Caller
from src.execution.errors import ErrorCode, ExecutionError
from src.execution.job import ArtifactRef, Claim, Grant, JobInput, JobKind, JobResult
from src.run_status import RunPhase, TERMINAL_PHASES

logger = logging.getLogger(__name__)

# Settings, with the range each is held to. Defaults are in src/settings.py.
SETTING_RANGES = {
    "job_claim_seconds": (10, 3600),
    "job_claim_renew_seconds": (1, 1800),
    "job_recovery_attempts": (0, 100),
    "job_history_retention_days": (0, 36_500),
}

# The kind of an input reference that points at an ExecutionArtifact.
ARTIFACT = "artifact"

DELIVERY_READY = "ready"
DELIVERY_DELIVERED = "delivered"
DELIVERY_DISCARDED = "discarded"

_FINISHED = tuple(phase.value for phase in TERMINAL_PHASES)
_OPEN = (RunPhase.QUEUED.value, RunPhase.RUNNING.value)


def _canonical_account_id(value: object) -> bool:
    """Account ids only. signed_in_account_id returns str(uuid.uuid4()).

    The check is AuthManager._is_account_id: str(uuid.UUID(value)) == value.
    A canonical hyphenated UUID passes. A 32-hex string, an empty string, and
    any other non-canonical value fail. The argument is not rewritten.
    """
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except (ValueError, TypeError, AttributeError):
        return False


def _named_job_ids(job_ids: object) -> tuple[str, ...]:
    """Job ids only: uuid.uuid4().hex, 32 lowercase hex, with no duplicates.

    The 32-hex rule does not apply to account_id. An empty sequence raises
    before a transaction, through the caller.
    """
    if isinstance(job_ids, (str, bytes)) or not isinstance(job_ids, Sequence):
        raise ExecutionError(ErrorCode.INVALID_REQUEST, "Research deletion requires named job ids.")
    ids = tuple(job_ids)
    duplicate_or_not_job_id = len(ids) != len(set(ids)) or any(
        not isinstance(job_id, str) or len(job_id) != 32
        or any(character not in "0123456789abcdef" for character in job_id)
        for job_id in ids
    )
    if duplicate_or_not_job_id:
        raise ExecutionError(ErrorCode.INVALID_REQUEST, "Research deletion requires named job ids.")
    return ids


def job_setting(key: str) -> int:
    from src.settings import DEFAULT_SETTINGS, get_setting

    default = int(DEFAULT_SETTINGS[key])
    try:
        value = int(get_setting(key, default))
    except (TypeError, ValueError, OverflowError):
        return default
    low, high = SETTING_RANGES[key]
    return max(low, min(value, high))


def claim_seconds() -> int:
    return job_setting("job_claim_seconds")


def renew_seconds() -> float:
    """At most a third of the claim, so that one missed renewal is not fatal."""
    return min(job_setting("job_claim_renew_seconds"), claim_seconds() / 3)


class ClaimLost(ExecutionError):
    """The job was stopped, deleted or taken over. The runner must stop."""

    def __init__(self, job_id: str) -> None:
        super().__init__(ErrorCode.CANCELLED, "This work was stopped or continued elsewhere.", detail=job_id)


@dataclass(frozen=True)
class Job:
    """A copy of one job's row. Changing it changes nothing."""

    id: str
    task_id: str
    owner: str
    kind: str
    kind_version: int
    subject: str
    caller: Caller
    input: JobInput
    phase: RunPhase
    claim_number: int
    claim_expires_at: Optional[datetime]
    recoveries: int
    not_before: Optional[datetime]
    progress: Mapping[str, Any]
    event_number: int
    result: Optional[JobResult]
    error: Optional[ExecutionError]
    chat_id: Optional[str]
    delivery: Optional[str]
    delivery_status: Optional[str]
    delivery_text: Optional[str]
    message_id: Optional[str]
    created_at: datetime

    @property
    def finished(self) -> bool:
        return self.phase in TERMINAL_PHASES

    def owner_is_current(self) -> bool:
        """Jobs admitted with an account stamp cannot outlive that identity."""
        if "owner_created" not in self.input.options:
            return True
        from core.account_operations import account_generation_is_current
        return account_generation_is_current(self.owner, self.input.options["owner_created"])

    def can_be_claimed(self, now: datetime) -> bool:
        return (
            not self.finished
            and (self.claim_expires_at is None or self.claim_expires_at <= now)
            and (self.not_before is None or self.not_before <= now)
        )


def _aware(value: Optional[datetime]) -> Optional[datetime]:
    return value.replace(tzinfo=timezone.utc) if value is not None else None


def _job(row: ExecutionJob) -> Job:
    return Job(
        id=row.id, task_id=row.task_id, owner=row.owner, kind=row.kind,
        kind_version=row.kind_version, subject=row.subject,
        # The owner column, not a stored copy: accounts can be renamed.
        caller=Caller.from_dict({**row.caller, "user": row.owner, "chat_id": row.chat_id}),
        input=JobInput.from_dict(row.input), phase=RunPhase(row.phase),
        claim_number=row.claim_number, claim_expires_at=_aware(row.claim_expires_at),
        recoveries=row.recoveries, not_before=_aware(row.not_before),
        progress=row.progress or {}, event_number=row.event_number,
        result=JobResult.from_dict(row.result) if row.result else None,
        error=ExecutionError.from_dict(row.error) if row.error else None,
        chat_id=row.chat_id, delivery=row.delivery, delivery_status=row.delivery_status,
        delivery_text=row.delivery_text, message_id=row.message_id,
        created_at=_aware(row.created_at),
    )


def _artifact(row: ExecutionArtifact) -> ArtifactRef:
    return ArtifactRef(
        id=row.id, kind=row.kind, owner=row.owner, media_type=row.media_type,
        size=row.size, sha256=row.sha256, job_id=row.job_id,
    )


def _input_hash(data: Mapping[str, Any]) -> str:
    canonical = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class JobStore:
    def __init__(self, session_factory: Optional[Callable[[], Any]] = None) -> None:
        self._factory = session_factory

    @contextmanager
    def _transaction(self):
        db = (self._factory or database.SessionLocal)()
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    # --- Asking for work, and reading it back ------------------------------

    def start(
        self,
        kind: JobKind,
        caller: Caller,
        job_input: JobInput,
        *,
        subject: Optional[str] = None,
        repeat_key: Optional[str] = None,
        delivery: Optional[str] = None,
    ) -> tuple[Job, bool]:
        """Save a new queued job. Returns ``(job, created)``.

        The same caller, kind and ``repeat_key`` get the job that exists, with
        ``created`` false. A job about a ``subject`` that already has a task of
        this owner becomes the next job of that task.
        """
        data = job_input.to_dict()
        digest = _input_hash(data)
        if repeat_key:
            existing = self._repeated(kind, caller, repeat_key, digest)
            if existing:
                return existing, False
        job_id = uuid.uuid4().hex
        subject = subject or job_id
        try:
            with self._transaction() as db:
                if caller.chat_id:
                    chat = db.get(database.Session, caller.chat_id)
                    if chat is None or (chat.owner and chat.owner != caller.user):
                        raise ExecutionError(ErrorCode.NOT_ALLOWED, "Origin chat not found")
                task = db.query(ExecutionTask).filter_by(
                    owner=caller.user, kind=kind.name, subject=subject,
                ).order_by(ExecutionTask.created_at.desc()).first()
                if task is None:
                    task = ExecutionTask(
                        id=uuid.uuid4().hex, owner=caller.user, kind=kind.name, subject=subject,
                        objective=job_input.objective, requirements=list(job_input.requirements),
                    )
                    db.add(task)
                    db.flush()
                who = caller.to_dict()
                row = ExecutionJob(
                    id=job_id, task_id=task.id, owner=caller.user, kind=kind.name,
                    kind_version=kind.version, subject=subject,
                    caller={"kind": who["kind"], "permissions": who["permissions"]},
                    caller_kind=who["kind"], input=data, input_hash=digest,
                    repeat_key=repeat_key or None, phase=RunPhase.QUEUED.value,
                    claim_number=0, recoveries=0, event_number=0,
                    chat_id=caller.chat_id, delivery=delivery,
                )
                db.add(row)
                db.flush()
                return _job(row), True
        except IntegrityError:
            # Two starts with one key at the same moment: the other one won.
            existing = self._repeated(kind, caller, repeat_key, digest) if repeat_key else None
            if existing is None:
                raise
            return existing, False

    def _repeated(self, kind: JobKind, caller: Caller, repeat_key: str, digest: str) -> Optional[Job]:
        with self._transaction() as db:
            row = db.query(ExecutionJob).filter_by(
                owner=caller.user, caller_kind=caller.kind.value, kind=kind.name, repeat_key=repeat_key,
            ).first()
            if row is None:
                return None
            if row.input_hash != digest:
                raise ExecutionError(
                    ErrorCode.INVALID_REQUEST, "This repeat key was already used for a different request.")
            return _job(row)

    def get(self, job_id: str, caller: Caller) -> Optional[Job]:
        """The job, if it is this caller's now. Someone else's reads as missing."""
        job = self.load(job_id)
        return job if job is not None and job.owner == caller.user and job.owner_is_current() else None

    def latest(self, kind: str, subject: str, caller: Caller) -> Optional[Job]:
        with self._transaction() as db:
            row = db.query(ExecutionJob).filter_by(
                owner=caller.user, kind=kind, subject=subject,
            ).order_by(ExecutionJob.created_at.desc()).first()
            return _job(row) if row else None

    def for_chat(self, chat_id: str, caller: Caller, delivery: str) -> list[Job]:
        with self._transaction() as db:
            chat = db.get(database.Session, chat_id)
            if chat is None or (chat.owner or "") != caller.user:
                return []
            rows = db.query(ExecutionJob).filter_by(
                chat_id=chat_id, owner=caller.user, delivery=delivery,
            ).order_by(ExecutionJob.created_at).all()
            return [_job(row) for row in rows]

    def events_after(self, job_id: str, number: int, caller: Caller, *,
                     through: int | None = None) -> list[tuple[int, dict]]:
        """Progress events above ``number``, optionally bounded by a captured head."""
        with self._transaction() as db:
            query = db.query(ExecutionEvent).join(ExecutionJob).filter(
                ExecutionEvent.job_id == job_id, ExecutionEvent.number > number,
                ExecutionJob.owner == caller.user,
            )
            if through is not None:
                query = query.filter(ExecutionEvent.number <= through)
            rows = query.order_by(ExecutionEvent.number).all()
            return [(row.number, dict(row.data)) for row in rows]

    def cancel(self, job_id: str, caller: Caller) -> bool:
        """Stop a queued, running or recovering job. False if it had ended.

        It takes effect at once: raising the number makes the runner's next
        write fail, wherever the runner is.
        """
        job = self.get(job_id, caller)
        if job is None:
            return False
        final_event = job.input.options.get("cancel_event")
        extra = {} if not final_event else {
            "event_number": ExecutionJob.event_number + 1, "progress": final_event,
        }
        now = utcnow_naive()
        with self._transaction() as db:
            changed = db.execute(update(ExecutionJob).where(
                ExecutionJob.id == job_id, ExecutionJob.owner == caller.user,
                ExecutionJob.phase.in_(_OPEN),
            ).values(
                **extra,
                phase=RunPhase.CANCELLED.value, claim_number=ExecutionJob.claim_number + 1,
                claim_owner=None, claim_expires_at=None, checkpoint=None, finished_at=now,
                error=ExecutionError(ErrorCode.CANCELLED, "Job cancelled." if final_event else "Research cancelled.").to_dict(),
                delivery_status=DELIVERY_READY,
            ).execution_options(synchronize_session=False)).rowcount
            if changed:
                if final_event:
                    last = db.scalar(select(ExecutionJob.event_number).where(ExecutionJob.id == job_id))
                    db.add(ExecutionEvent(job_id=job_id, number=last, data=final_event))
                self._end_attempts(db, job_id, RunPhase.CANCELLED)
            return bool(changed)

    def forget(self, kind: str, subject: str, caller: Caller) -> int:
        """Delete finished jobs about ``subject``, when its result is deleted."""
        with self._transaction() as db:
            jobs = db.query(ExecutionJob).filter(
                ExecutionJob.owner == caller.user, ExecutionJob.kind == kind,
                ExecutionJob.subject == subject, ExecutionJob.phase.in_(_FINISHED),
            ).delete(synchronize_session=False)
            self._drop_empty_tasks(db, and_(
                ExecutionTask.owner == caller.user, ExecutionTask.kind == kind,
                ExecutionTask.subject == subject))
            return jobs

    def delete_named_finished_research(self, job_ids: Sequence[str], account_id: str) -> None:
        """Delete every named finished research job, or delete none of them.

        account_id is compared as given. A 32-hex value is not rewritten into
        the hyphenated form. This method does not resolve a username and does
        not write options.research_account_id.
        """
        if not _canonical_account_id(account_id):
            raise ExecutionError(
                ErrorCode.INVALID_REQUEST,
                "Research deletion requires the hyphenated active account UUID.",
            )
        ids = _named_job_ids(job_ids)
        if not ids:
            raise ExecutionError(
                ErrorCode.INVALID_REQUEST,
                "Research deletion requires named job ids.",
            )
        predicate = and_(
            ExecutionJob.id.in_(ids),
            ExecutionJob.kind == "research",
            ExecutionJob.phase.in_(_FINISHED),
            func.json_extract(ExecutionJob.input, "$.options.research_account_id") == account_id,
        )
        with self._transaction() as db:
            matched = {row[0] for row in db.query(ExecutionJob.id).filter(predicate).all()}
            if matched != set(ids):
                raise ExecutionError(
                    ErrorCode.INVALID_REQUEST,
                    "Research deletion did not match every named job.",
                )
            task_ids = {
                row[0]
                for row in db.query(ExecutionJob.task_id).filter(ExecutionJob.id.in_(ids)).all()
            }
            deleted = db.query(ExecutionJob).filter(predicate).delete(synchronize_session=False)
            if deleted != len(ids):
                raise ExecutionError(
                    ErrorCode.INVALID_REQUEST,
                    "Research deletion changed before it could commit.",
                )
            # At e7f4d0cd the only foreign keys to execution_tasks.id are
            # execution_jobs.task_id and execution_artifacts.task_id. Remove
            # only the task ids read above, and only when neither still points
            # at the task. Do not call _drop_empty_tasks.
            for task_id in task_ids:
                if task_id is None:
                    continue
                if db.query(ExecutionJob.id).filter(ExecutionJob.task_id == task_id).first() is not None:
                    continue
                if db.query(ExecutionArtifact.id).filter(ExecutionArtifact.task_id == task_id).first() is not None:
                    continue
                db.query(ExecutionTask).filter(ExecutionTask.id == task_id).delete(synchronize_session=False)

    # --- For the code that runs jobs ---------------------------------------

    def load(self, job_id: str) -> Optional[Job]:
        """Without an access check: for runners and delivery, never for a request."""
        with self._transaction() as db:
            row = db.get(ExecutionJob, job_id)
            return _job(row) if row else None

    def open_jobs(self, kind: str) -> list[Job]:
        with self._transaction() as db:
            rows = db.query(ExecutionJob).filter(
                ExecutionJob.kind == kind, ExecutionJob.phase.in_(_OPEN),
            ).order_by(ExecutionJob.created_at).all()
            return [_job(row) for row in rows]

    def undelivered(self) -> list[Job]:
        with self._transaction() as db:
            rows = db.query(ExecutionJob).filter(
                ExecutionJob.delivery.isnot(None), ExecutionJob.delivery_status == DELIVERY_READY,
            ).order_by(ExecutionJob.created_at).all()
            return [_job(row) for row in rows]

    def claim(
        self, job: Job, runner: str, *, harness: str = "", provider: str = "", model: str = "",
    ) -> Optional[Claim]:
        """Take the job if nobody holds it. None if someone else was faster.

        Taking over a claim that ran out counts as a recovery.
        """
        now = utcnow_naive()
        expires = now + timedelta(seconds=claim_seconds())
        number = job.claim_number + 1
        with self._transaction() as db:
            changed = db.execute(update(ExecutionJob).where(
                ExecutionJob.id == job.id, ExecutionJob.claim_number == job.claim_number,
                ExecutionJob.phase.in_(_OPEN),
                or_(ExecutionJob.claim_expires_at.is_(None), ExecutionJob.claim_expires_at <= now),
                or_(ExecutionJob.not_before.is_(None), ExecutionJob.not_before <= now),
            ).values(
                phase=RunPhase.RUNNING.value, claim_number=number, claim_owner=runner,
                claim_expires_at=expires, not_before=None,
                recoveries=ExecutionJob.recoveries + (1 if job.phase is RunPhase.RUNNING else 0),
            ).execution_options(synchronize_session=False)).rowcount
            if not changed:
                return None
            self._end_attempts(db, job.id, RunPhase.INTERRUPTED)
            db.add(ExecutionAttempt(
                job_id=job.id, number=number, runner=runner, phase=RunPhase.RUNNING.value,
                harness=harness or None, provider=provider or None, model=model or None,
            ))
        return Claim(job.id, number, runner, _aware(expires))

    def grant(self, job: Job, claim: Claim) -> Grant:
        return Grant(claim, job.caller, frozenset(
            ref["id"] for ref in job.input.inputs if ref["kind"] == ARTIFACT))

    def renew(self, claim: Claim, *, events: Iterable[Mapping[str, Any]] = ()) -> None:
        """Extend the claim and save progress events, the last being the current one."""
        events = [dict(event) for event in events]
        values: dict[str, Any] = {
            "claim_expires_at": utcnow_naive() + timedelta(seconds=claim_seconds()),
            "event_number": ExecutionJob.event_number + len(events),
        }
        if events:
            values["progress"] = events[-1]
        with self._transaction() as db:
            self._fenced(db, claim, values)
            if events:
                last = db.scalar(select(ExecutionJob.event_number).where(ExecutionJob.id == claim.job_id))
                db.add_all(
                    ExecutionEvent(job_id=claim.job_id, number=last - len(events) + 1 + i, data=event)
                    for i, event in enumerate(events)
                )

    def save_checkpoint(self, claim: Claim, checkpoint: Mapping[str, Any], *, task_progress: Mapping[str, Any]) -> None:
        with self._transaction() as db:
            self._fenced(db, claim, {
                "checkpoint": dict(checkpoint), "recoveries": 0,
                "claim_expires_at": utcnow_naive() + timedelta(seconds=claim_seconds()),
            })
            self._set_task_progress(db, claim, task_progress)

    def checkpoint(self, claim: Claim) -> Optional[dict]:
        with self._transaction() as db:
            row = db.execute(select(ExecutionJob.checkpoint).where(
                ExecutionJob.id == claim.job_id, ExecutionJob.claim_number == claim.number,
            )).first()
            if row is None:
                raise ClaimLost(claim.job_id)
            return row[0]

    def finish(
        self,
        claim: Claim,
        phase: RunPhase,
        *,
        result: Optional[JobResult] = None,
        error: Optional[ExecutionError] = None,
        artifact: Optional[ArtifactRef] = None,
        location: str = "",
        publish: Optional[Callable[[], None]] = None,
        final_event: Optional[Mapping[str, Any]] = None,
        task_progress: Optional[Mapping[str, Any]] = None,
    ) -> None:
        """Save the end state, and with it the artifact.

        ``publish`` puts the artifact's file in place. It runs after the claim
        was checked and while the database holds the write lock, so a runner
        that lost its job cannot replace the file, and a crash between the two
        leaves a job that is simply finished again.
        """
        if phase not in TERMINAL_PHASES:
            raise ValueError(f"{phase} is not an end state")
        with self._transaction() as db:
            # Commit the terminal frame and state together. Reconnect must
            # never see a successful final frame on a crashed attempt.
            extra = {} if final_event is None else {
                "event_number": ExecutionJob.event_number + 1, "progress": dict(final_event),
            }
            self._fenced(db, claim, {
                **extra,
                "phase": phase.value, "claim_owner": None, "claim_expires_at": None,
                "checkpoint": None, "finished_at": utcnow_naive(),
                "result": result.to_dict() if result else None,
                "error": error.to_dict() if error else None,
                "delivery_status": DELIVERY_READY,
            })
            if final_event is not None:
                last = db.scalar(select(ExecutionJob.event_number).where(ExecutionJob.id == claim.job_id))
                db.add(ExecutionEvent(job_id=claim.job_id, number=last, data=dict(final_event)))
            self._end_attempts(db, claim.job_id, phase)
            if task_progress is not None:
                self._set_task_progress(db, claim, task_progress)
            if artifact is not None:
                task_id = db.scalar(select(ExecutionJob.task_id).where(ExecutionJob.id == claim.job_id))
                db.add(ExecutionArtifact(
                    id=artifact.id, task_id=task_id, job_id=claim.job_id, owner=artifact.owner,
                    kind=artifact.kind, media_type=artifact.media_type, size=artifact.size,
                    sha256=artifact.sha256, location=location,
                ))
                db.flush()
            if publish is not None:
                publish()

    def release(self, claim: Claim, *, wait_seconds: float = 0, failed_start: bool = False) -> None:
        """Hand the job back unfinished, so the next runner need not wait.

        ``failed_start`` counts it as a recovery, for a job that cannot go on
        yet, for example because its model server is still starting.
        """
        with self._transaction() as db:
            self._fenced(db, claim, {
                "phase": RunPhase.QUEUED.value, "claim_owner": None, "claim_expires_at": None,
                "not_before": utcnow_naive() + timedelta(seconds=wait_seconds) if wait_seconds else None,
                "recoveries": ExecutionJob.recoveries + (1 if failed_start else 0),
            })
            self._end_attempts(db, claim.job_id, RunPhase.INTERRUPTED)

    def record_usage(self, claim: Claim, usage: Mapping[str, int]) -> None:
        """Totals for this attempt so far.

        Not fenced: an attempt has its own row, and tokens spent by a runner
        that lost its job were still spent.
        """
        self._update_attempt(claim, usage)

    def record_inputs_read(self, claim: Claim, refs: Iterable[Mapping[str, str]]) -> None:
        """Which versions this attempt read. Not fenced, like record_usage()."""
        self._update_attempt(claim, {"inputs_read": [dict(ref) for ref in refs]})

    def _update_attempt(self, claim: Claim, values: Mapping[str, Any]) -> None:
        with self._transaction() as db:
            db.execute(update(ExecutionAttempt).where(
                ExecutionAttempt.job_id == claim.job_id, ExecutionAttempt.number == claim.number,
            ).values(**values).execution_options(synchronize_session=False))

    # --- Artifacts ---------------------------------------------------------

    def adopt_artifact(self, kind: str, subject: str, artifact: ArtifactRef, location: str) -> ArtifactRef:
        """Record something saved earlier as an artifact of its subject's task.

        Returns the known one if this version was recorded before.
        """
        with self._transaction() as db:
            known = db.query(ExecutionArtifact).filter_by(
                owner=artifact.owner, kind=artifact.kind, location=location, sha256=artifact.sha256,
            ).order_by(ExecutionArtifact.created_at.desc()).first()
            if known:
                return _artifact(known)
            task = db.query(ExecutionTask).filter_by(
                owner=artifact.owner, kind=kind, subject=subject).first()
            if task is None:
                task = ExecutionTask(id=uuid.uuid4().hex, owner=artifact.owner, kind=kind,
                                     subject=subject, objective=subject)
                db.add(task)
                db.flush()
            db.add(ExecutionArtifact(
                id=artifact.id, task_id=task.id, owner=artifact.owner, kind=artifact.kind,
                media_type=artifact.media_type, size=artifact.size, sha256=artifact.sha256,
                location=location,
            ))
            return artifact

    def artifact_location(self, artifact_id: str, grant: Grant) -> str:
        """Where a runner finds an artifact it was given.

        The grant is a ceiling and a snapshot, so the claim and the owners are
        read again: the account, the job or the artifact may have changed.
        """
        if not grant.can_read(artifact_id, datetime.now(timezone.utc)):
            raise ExecutionError(ErrorCode.NOT_ALLOWED, "This job may not read that artifact.")
        with self._transaction() as db:
            job = db.execute(select(ExecutionJob.owner).where(
                ExecutionJob.id == grant.claim.job_id,
                ExecutionJob.claim_number == grant.claim.number,
            )).first()
            if job is None:
                raise ClaimLost(grant.claim.job_id)
            row = db.get(ExecutionArtifact, artifact_id)
            if row is None or row.owner != job.owner:
                raise ExecutionError(ErrorCode.NOT_ALLOWED, "This job may not read that artifact.")
            return row.location

    def artifacts(self, job_id: str, caller: Caller) -> list[ArtifactRef]:
        with self._transaction() as db:
            rows = db.query(ExecutionArtifact).filter_by(job_id=job_id, owner=caller.user).all()
            return [_artifact(row) for row in rows]

    # --- Delivery to the chat that asked -----------------------------------

    def save_delivery_text(self, job_id: str, text: str) -> None:
        with self._transaction() as db:
            db.execute(update(ExecutionJob).where(ExecutionJob.id == job_id)
                       .values(delivery_text=text).execution_options(synchronize_session=False))

    def discard_delivery(self, job_id: str) -> None:
        with self._transaction() as db:
            db.execute(update(ExecutionJob).where(
                ExecutionJob.id == job_id, ExecutionJob.delivery_status == DELIVERY_READY,
            ).values(delivery_status=DELIVERY_DISCARDED).execution_options(synchronize_session=False))

    def deliver(self, job: Job, content: str, metadata: Mapping[str, Any]) -> bool:
        """Add the answer to the chat once. Message and mark are one transaction."""
        now = utcnow_naive()
        message_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"odysseus:background:{job.id}:{job.chat_id}"))
        with self._transaction() as db:
            changed = db.execute(update(ExecutionJob).where(
                ExecutionJob.id == job.id, ExecutionJob.delivery_status == DELIVERY_READY,
            ).values(delivery_status=DELIVERY_DELIVERED, message_id=message_id)
              .execution_options(synchronize_session=False)).rowcount
            if not changed:
                return False
            chat = db.get(database.Session, job.chat_id) if job.chat_id else None
            if chat is None or (chat.owner and chat.owner != job.owner):
                db.execute(update(ExecutionJob).where(ExecutionJob.id == job.id).values(
                    delivery_status=DELIVERY_DISCARDED, message_id=None,
                ).execution_options(synchronize_session=False))
                return False
            meta = {"model": chat.model, "timestamp": now.isoformat() + "Z", **metadata}
            db.add(database.ChatMessage(id=message_id, session_id=chat.id, role="assistant",
                                        content=content, meta_data=json.dumps(meta), timestamp=now))
            chat.message_count = (chat.message_count or 0) + 1
            chat.last_message_at = now
        return True

    # --- Housekeeping ------------------------------------------------------

    def prune(self, days: int) -> int:
        """Delete finished jobs older than ``days``; 0 keeps them.

        A job shown in a chat stays as long as the chat. Its events do not.
        """
        if days <= 0:
            return 0
        cutoff = utcnow_naive() - timedelta(days=days)
        old = and_(ExecutionJob.phase.in_(_FINISHED), ExecutionJob.finished_at < cutoff)
        with self._transaction() as db:
            db.query(ExecutionEvent).filter(
                ExecutionEvent.job_id.in_(select(ExecutionJob.id).where(old)),
            ).delete(synchronize_session=False)
            jobs = db.query(ExecutionJob).filter(old, or_(
                ExecutionJob.chat_id.is_(None), ExecutionJob.delivery != "summary",
                ExecutionJob.delivery.is_(None),
            )).delete(synchronize_session=False)
            self._drop_empty_tasks(db, ExecutionTask.created_at < cutoff)
            return jobs

    # --- Inside a transaction ----------------------------------------------

    @staticmethod
    def _fenced(db, claim: Claim, values: Mapping[str, Any]) -> None:
        """The one way a runner writes to its job: number and write in one statement."""
        changed = db.execute(update(ExecutionJob).where(
            ExecutionJob.id == claim.job_id, ExecutionJob.claim_number == claim.number,
            ExecutionJob.phase == RunPhase.RUNNING.value,
        ).values(**values).execution_options(synchronize_session=False)).rowcount
        if not changed:
            raise ClaimLost(claim.job_id)

    @staticmethod
    def _set_task_progress(db, claim: Claim, progress: Mapping[str, Any]) -> None:
        # Only after _fenced() in the same transaction, which holds the lock.
        db.execute(update(ExecutionTask).where(ExecutionTask.id == (
            select(ExecutionJob.task_id).where(ExecutionJob.id == claim.job_id).scalar_subquery()
        )).values(progress=dict(progress)).execution_options(synchronize_session=False))

    @staticmethod
    def _end_attempts(db, job_id: str, phase: RunPhase) -> None:
        db.execute(update(ExecutionAttempt).where(
            ExecutionAttempt.job_id == job_id, ExecutionAttempt.ended_at.is_(None),
        ).values(phase=phase.value, ended_at=utcnow_naive()).execution_options(synchronize_session=False))

    @staticmethod
    def _drop_empty_tasks(db, which) -> None:
        db.query(ExecutionTask).filter(
            which, ~select(ExecutionJob.id).where(ExecutionJob.task_id == ExecutionTask.id).exists(),
        ).delete(synchronize_session=False)

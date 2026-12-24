"""Shared types for jobs: what a kind declares, and who may write to a job.

A *task* is a lasting goal. It has one or more *jobs*. Each try at a job is an
*attempt*, and an attempt may use one or more harness sessions, which can be
thrown away. (``ScheduledTask`` is a schedule that starts tasks, not a task in
this sense.) A job's phase is a ``src.run_status.RunPhase``.

These are types and rules only. Nothing here stores or runs a job.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Mapping, Optional

from src.execution.caller import Caller


class Placement(str, Enum):
    """Where a job's code runs. The interface is the same for all of them."""

    LOOP = "loop"            # async code on the main loop
    THREAD = "thread"        # a named thread pool; cannot be killed
    PROCESS = "process"      # a supervised worker process
    PROGRAM = "program"      # an external program, or one in a container
    REMOTE = "remote"        # a worker on another machine


class WorkloadClass(str, Enum):
    """How urgent a job is, most urgent first."""

    INTERACTIVE = "interactive"  # someone is watching for each word
    REQUESTED = "requested"      # someone started it and will come back
    BACKGROUND = "background"    # nobody is waiting
    BULK = "bulk"                # large, and gives way between small batches


class RestartPolicy(str, Enum):
    RUN_AGAIN = "run_again"
    RESUME = "resume"            # from the last checkpoint
    REPORT_ONLY = "report_only"


class ExternalEffects(str, Enum):
    """What a job may change outside Theseus."""

    NONE = "none"
    REPEATABLE = "repeatable"    # the other side recognises a repeat key
    ONCE_ONLY = "once_only"


@dataclass(frozen=True)
class JobKind:
    """What a kind of job declares about itself.

    The defaults are the careful ones, so a choice someone forgot to make can
    never repeat an action.
    """

    name: str
    version: int
    placements: frozenset[Placement]
    workload: WorkloadClass = WorkloadClass.BACKGROUND
    restart: RestartPolicy = RestartPolicy.REPORT_ONLY
    effects: ExternalEffects = ExternalEffects.ONCE_ONLY

    def __post_init__(self) -> None:
        object.__setattr__(self, "placements", frozenset(Placement(p) for p in self.placements))
        object.__setattr__(self, "workload", WorkloadClass(self.workload))
        object.__setattr__(self, "restart", RestartPolicy(self.restart))
        object.__setattr__(self, "effects", ExternalEffects(self.effects))
        if not self.name or self.version < 1 or not self.placements:
            raise ValueError("a job kind needs a name, a version from 1 and a placement")
        if self.restart is RestartPolicy.RUN_AGAIN and self.effects is ExternalEffects.ONCE_ONLY:
            raise ValueError("a job with once-only effects cannot simply run again")


@dataclass(frozen=True)
class Claim:
    """One attempt's right to write to a job, until it expires or is replaced.

    ``number`` rises with every claim on the job. The store must compare it in
    the same statement that writes, so that a late worker cannot overwrite the
    one that replaced it. Checking first and writing afterwards is not enough.
    """

    job_id: str
    number: int
    owner: str
    expires_at: datetime

    def __post_init__(self) -> None:
        if self.number < 1:
            raise ValueError("claim numbers start at 1")
        if self.expires_at.tzinfo is None:
            raise ValueError("expires_at needs a time zone")

    def expired(self, now: datetime) -> bool:
        return now >= self.expires_at


@dataclass(frozen=True)
class Grant:
    """What a worker may ask the app for during one attempt.

    The app checks it on every request. It does not confine a process that
    runs under the app's own system account; untrusted code needs a container.
    """

    claim: Claim
    # Already narrowed with Caller.narrowed(), so never wider than the caller.
    caller: Caller
    readable_artifacts: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if isinstance(self.readable_artifacts, str):
            raise ValueError("readable_artifacts must be a collection of artifact IDs")
        object.__setattr__(self, "readable_artifacts", frozenset(self.readable_artifacts))

    def allows(self, permission: str, now: datetime) -> bool:
        return not self.claim.expired(now) and self.caller.allows(permission)

    def can_read(self, artifact_id: str, now: datetime) -> bool:
        return not self.claim.expired(now) and artifact_id in self.readable_artifacts


@dataclass(frozen=True)
class ArtifactRef:
    """Points at a file or record. The bytes stay in the store that holds them."""

    id: str
    kind: str
    owner: str
    media_type: str
    size: int
    sha256: str
    job_id: Optional[str] = None


def _texts(value: Any, name: str) -> tuple[str, ...]:
    if isinstance(value, str):
        raise ValueError(f"{name} must be a collection of strings")
    return tuple(str(item) for item in value or ())


def item_ref(kind: str, id: str, version: str = "") -> dict[str, str]:
    """A reference to any item, as it is stored. ``version`` may be empty.

    For an artifact it is the sha256 of its bytes.
    """
    if not kind or not id:
        raise ValueError("a reference needs a kind and an ID")
    return {"kind": str(kind), "id": str(id), "version": str(version or "")}


@dataclass(frozen=True)
class JobInput:
    """What a job was asked to do. It does not change once the job exists.

    The task keeps the lasting objective and requirements. These are the ones
    of this job, for example a follow-up question about a finished report.
    """

    objective: str
    # What this job must respect in addition to its task's requirements.
    requirements: tuple[str, ...] = ()
    # What it starts from: plain ``{"kind", "id", "version"}`` references, made
    # with item_ref(). The items are read at run time, with a fresh access check.
    inputs: tuple[Mapping[str, str], ...] = ()
    expected_output: str = ""
    # What must be available before it can run, by name.
    prerequisites: tuple[str, ...] = ()
    # Settings of the job's kind, as JSON data. Never a password or an API key.
    options: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.objective, str) or not self.objective.strip():
            raise ValueError("a job needs an objective")
        for name in ("requirements", "prerequisites"):
            object.__setattr__(self, name, _texts(getattr(self, name), name))
        object.__setattr__(self, "inputs", tuple(
            item_ref(ref["kind"], ref["id"], ref.get("version") or "") for ref in self.inputs or ()))
        object.__setattr__(self, "options", dict(self.options or {}))

    def to_dict(self) -> dict[str, Any]:
        return {
            "objective": self.objective,
            "requirements": list(self.requirements),
            "inputs": [dict(ref) for ref in self.inputs],
            "expected_output": self.expected_output,
            "prerequisites": list(self.prerequisites),
            "options": dict(self.options),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "JobInput":
        return cls(
            objective=data["objective"],
            requirements=data.get("requirements") or (),
            inputs=data.get("inputs") or (),
            expected_output=data.get("expected_output") or "",
            prerequisites=data.get("prerequisites") or (),
            options=data.get("options") or {},
        )


@dataclass(frozen=True)
class UnavailableSource:
    """Something a job tried to use and could not reach or read."""

    name: str        # a URL, a search query, the name of an index
    reason: str
    kind: str = ""   # for example "web_search" or "web_fetch"


@dataclass(frozen=True)
class JobResult:
    """What a finished job reports.

    ``unavailable`` is part of the result because an empty answer means
    something else when half of the sources could not be read. A reader must not
    report that as "found nothing".
    """

    data: Mapping[str, Any] = field(default_factory=dict)
    unavailable: tuple[UnavailableSource, ...] = ()

    @property
    def partial(self) -> bool:
        return bool(self.unavailable)

    def to_dict(self) -> dict[str, Any]:
        return {
            "data": dict(self.data),
            "unavailable": [
                {"name": s.name, "reason": s.reason, "kind": s.kind} for s in self.unavailable
            ],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "JobResult":
        return cls(
            data=data.get("data") or {},
            unavailable=tuple(
                UnavailableSource(s["name"], s.get("reason") or "", s.get("kind") or "")
                for s in data.get("unavailable") or ()
            ),
        )


class RecoveryAction(str, Enum):
    RUN_AGAIN = "run_again"
    RESUME = "resume"
    REPORT_INTERRUPTED = "report_interrupted"
    REPORT_OUTCOME_UNKNOWN = "report_outcome_unknown"


def recovery_action(
    kind: JobKind, *, has_checkpoint: bool, unfinished_effect: bool
) -> RecoveryAction:
    """What to do with a job whose claim ran out before it finished.

    ``unfinished_effect`` means an outside action was recorded as started and
    its outcome was not.
    """
    if unfinished_effect and kind.effects is not ExternalEffects.REPEATABLE:
        return RecoveryAction.REPORT_OUTCOME_UNKNOWN
    if kind.restart is RestartPolicy.RUN_AGAIN:
        return RecoveryAction.RUN_AGAIN
    if kind.restart is RestartPolicy.RESUME:
        if has_checkpoint:
            return RecoveryAction.RESUME
        # It stopped before its first checkpoint, so starting over is the only
        # way on. That is safe unless something may already have been done.
        if kind.effects is not ExternalEffects.ONCE_ONLY:
            return RecoveryAction.RUN_AGAIN
    if unfinished_effect:
        return RecoveryAction.REPORT_OUTCOME_UNKNOWN
    return RecoveryAction.REPORT_INTERRUPTED

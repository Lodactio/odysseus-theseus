"""Deep research as a job: what the kind declares, and what a resumed run needs.

``src/research_handler.py`` runs the jobs; ``src/job_store.py`` keeps them.
"""
from __future__ import annotations

from typing import Any, Optional
from uuid import UUID
from urllib.parse import urlsplit, urlunsplit

from src.execution.caller import Caller, CallerKind
from src.execution.errors import ErrorCode, ExecutionError
from src.execution.job import (
    ExternalEffects, JobKind, Placement, RestartPolicy, WorkloadClass,
)
from src.job_store import Job, JobStore

RESEARCH_KIND = JobKind(
    name="research",
    # Raise it when DeepResearcher.checkpoint_state() changes so that an older
    # checkpoint can no longer be read. Such research starts over.
    version=1,
    placements=frozenset({Placement.LOOP}),
    workload=WorkloadClass.REQUESTED,
    restart=RestartPolicy.RESUME,
    # It reads pages and asks a model. Doing that twice changes nothing.
    effects=ExternalEffects.NONE,
)

HARNESS = "deep_research"
REPORT_ARTIFACT = "research_report"

# How a finished run gets back into the chat that asked for it.
DELIVER_SUMMARY = "summary"  # the agent's tool: a message about the report
DELIVER_REPLY = "reply"      # research mode in a chat: the report is the reply



# Reserved for the server-derived identity at research admission. It is not a
# permission, and must never be copied from request or model supplied options.
RESEARCH_ACCOUNT_ID = "research_account_id"
# Internal tool loopback only. The start route resolves the account from this
# generation. It is not an account UUID and not a model argument.
RESEARCH_OWNER_CREATED_HEADER = "X-Odysseus-Owner-Created"


def _valid_account_id(value: object) -> bool:
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except (ValueError, TypeError, AttributeError):
        return False


def research_identity_matches(owner: str, stored_id: object, account_id: str) -> bool:
    """Match a stored research identity. This does not grant any authority.

    The one preexisting-row exception is a read while ``auth_disabled()`` is
    true, the caller id is empty, ``normalize_owner`` finds no owner, and the
    UUID field is absent. ``stored_id is None`` means that field is missing.
    A present value, including JSON null, must not be passed as None.
    """
    from src.owner_identity import auth_disabled, normalize_owner

    if (
        auth_disabled()
        and account_id == ""
        and normalize_owner(owner) is None
        and stored_id is None
    ):
        return True
    return (
        _valid_account_id(account_id)
        and _valid_account_id(stored_id)
        and stored_id == account_id
    )


def endpoint_identity(url: str) -> str:
    """The URL without anything that could be a credential, for storing."""
    parts = urlsplit(url or "")
    host = parts.netloc.rsplit("@", 1)[-1]
    return urlunsplit((parts.scheme, host, parts.path, "", ""))


def forget_research(session_id: str, owner: str) -> None:
    """Remove the job records of finished research whose report was deleted."""
    JobStore().forget(RESEARCH_KIND.name, session_id, Caller(owner or "", CallerKind.APP))


def _generation_stamp(generation: object) -> Optional[float]:
    """A real account generation. Booleans and missing values are not stamps."""
    if isinstance(generation, bool) or not isinstance(generation, (int, float)):
        return None
    value = float(generation)
    if value != value or value in (float("inf"), float("-inf")):
        return None
    return value


def admitted_research_account_id(username: str, generation: object) -> Optional[str]:
    """The active account UUID for this username and generation.

    A missing generation does not call ``signed_in_account_id(username)``.
    This does not take the account lifecycle lock.
    """
    stamp = _generation_stamp(generation)
    if stamp is None:
        return None
    try:
        from core.auth import get_auth_manager
        account_id = get_auth_manager().signed_in_account_id(str(username or ""), stamp)
    except Exception:
        return None
    if not _valid_account_id(account_id):
        return None
    return account_id


def research_start_account(username: str, generation: object) -> tuple[bool, Optional[str]]:
    """Whether this caller may start research, and the UUID to stamp.

    Explicit auth-disabled mode may start without a UUID. It does not invent one.
    Every other caller needs ``admitted_research_account_id``.
    """
    from src.owner_identity import auth_disabled

    if auth_disabled():
        return True, None
    account_id = admitted_research_account_id(username, generation)
    if account_id is None:
        return False, None
    return True, account_id


def finished_research_ids_for_account(subject: str, account_id: str) -> Optional[list[str]]:
    """Finished research job ids for ``subject`` that store ``account_id``.

    None when any job for the subject is not finished research stored for that
    exact UUID. An empty list means there is no job. Callers must not pass an
    empty list to ``delete_named_finished_research``. This only reads.
    """
    from src.run_status import TERMINAL_PHASES
    from core.database import ExecutionJob, SessionLocal

    if not _valid_account_id(account_id):
        return None
    finished = {phase.value for phase in TERMINAL_PHASES}
    with SessionLocal() as db:
        rows = db.query(
            ExecutionJob.id, ExecutionJob.kind, ExecutionJob.phase, ExecutionJob.input,
        ).filter(ExecutionJob.subject == subject).all()
    ids: list[str] = []
    for job_id, kind, phase, payload in rows:
        options = payload.get("options") if isinstance(payload, dict) else None
        if not isinstance(options, dict) or RESEARCH_ACCOUNT_ID not in options:
            return None
        if (
            kind != RESEARCH_KIND.name
            or phase not in finished
            or options.get(RESEARCH_ACCOUNT_ID) != account_id
        ):
            return None
        ids.append(job_id)
    return ids


def research_subject_has_jobs(subject: str) -> bool:
    """True when any job row still uses this research subject."""
    from core.database import ExecutionJob, SessionLocal

    with SessionLocal() as db:
        return db.query(ExecutionJob.id).filter(ExecutionJob.subject == subject).first() is not None


def research_subject_has_report_artifact(subject: str, location: str) -> bool:
    """True while a task-level report artifact still names this report file."""
    from core.database import ExecutionArtifact, ExecutionTask, SessionLocal

    with SessionLocal() as db:
        return db.query(ExecutionArtifact.id).join(
            ExecutionTask, ExecutionArtifact.task_id == ExecutionTask.id,
        ).filter(
            ExecutionTask.kind == RESEARCH_KIND.name,
            ExecutionTask.subject == subject,
            ExecutionArtifact.location == location,
        ).first() is not None


def _require_access(owner: str, model: str) -> None:
    from core.auth import get_auth_manager
    from src.model_policy import require_model_allowed_for_owner
    from src.owner_identity import auth_disabled, is_request_sentinel_owner

    if not auth_disabled():
        if not owner:
            raise ExecutionError(ErrorCode.NOT_ALLOWED, "This research has no owner.")
        accounts = get_auth_manager()
        if accounts.is_configured and not is_request_sentinel_owner(owner):
            if owner.strip().lower() not in accounts.users:
                raise ExecutionError(ErrorCode.NOT_ALLOWED, "The account that started this research is gone.")
            if not accounts.get_privileges(owner).get("can_use_research", True):
                raise ExecutionError(ErrorCode.NOT_ALLOWED, "This account may no longer use research.")
    try:
        require_model_allowed_for_owner(owner, model)
    except Exception as exc:
        raise ExecutionError(
            ErrorCode.NOT_ALLOWED, f"This account may no longer use the model '{model}'.") from exc


def _find_endpoint(db, identity: str, owner: Optional[str]) -> Any:
    """The registered endpoint whose chat URL this is, among those the owner sees."""
    from src.auth_helpers import owner_filter
    from src.endpoint_resolver import (
        _rewrite_docker_host_for_native_runtime, build_chat_url, normalize_base,
        resolve_owner_registered_endpoint,
    )
    from core.database import ModelEndpoint

    try:
        return resolve_owner_registered_endpoint(db, identity, owner)
    except ValueError:
        pass
    # The saved URL is the one that was called, which can name another host than
    # the registration (Docker's host name, for example). Rebuild it the same way.
    rows = owner_filter(
        db.query(ModelEndpoint).filter(ModelEndpoint.is_enabled.is_(True)), ModelEndpoint, owner,
    ).all()
    for row in rows:
        try:
            base = _rewrite_docker_host_for_native_runtime(normalize_base(row.base_url or ""))
            if endpoint_identity(build_chat_url(base)) == identity:
                return row
        except ValueError:
            continue
    return None


def resolve_model_access(job: Job) -> tuple[str, str, dict]:
    """``(url, model, headers)`` for going on with a job after a restart.

    A job stores no credentials, and what its owner may use can have changed
    since it started. Both are looked up again here. May wait for a sign-in
    server, so call it from a thread.
    """
    from core import database
    from src.endpoint_resolver import build_chat_url, build_headers, resolve_endpoint_runtime

    owner = job.owner or None
    options = job.input.options
    identity, model = options.get("endpoint") or "", options.get("model") or ""
    _require_access(job.owner, model)
    with database.SessionLocal() as db:
        endpoint = _find_endpoint(db, identity, owner)
        if endpoint is not None:
            base, api_key = resolve_endpoint_runtime(endpoint, owner=owner)
            return build_chat_url(base), model, build_headers(api_key, base)
        # An older chat can carry an endpoint that is not registered.
        chat = db.get(database.Session, job.chat_id) if job.chat_id else None
        if chat is not None and endpoint_identity(chat.endpoint_url) == identity:
            return chat.endpoint_url, model, dict(chat.headers or {})
    raise ExecutionError(
        ErrorCode.NOT_ALLOWED, "The model endpoint it used was removed or turned off.")

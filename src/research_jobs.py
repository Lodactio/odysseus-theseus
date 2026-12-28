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

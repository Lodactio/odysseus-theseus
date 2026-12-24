"""Shared execution types (docs/theseus/decisions/0004-execution-contract.md)."""
from datetime import datetime, timedelta, timezone
import json
import subprocess
import sys

import pytest

from src.execution.caller import Caller, CallerKind
from src.execution.errors import ErrorCode, ExecutionError
from src.execution.job import (
    Claim, ExternalEffects, Grant, JobKind, Placement, RecoveryAction, RestartPolicy,
    recovery_action,
)

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _kind(restart=RestartPolicy.REPORT_ONLY, effects=ExternalEffects.ONCE_ONLY):
    return JobKind("example", 1, {Placement.PROCESS}, restart=restart, effects=effects)


def test_caller_survives_json():
    caller = Caller("ada", CallerKind.AGENT, {"mail.read", "mail.send"}, chat_id="c1")
    assert Caller.from_dict(json.loads(json.dumps(caller.to_dict()))) == caller


def test_narrowing_a_caller_never_adds_a_permission():
    caller = Caller("ada", CallerKind.AGENT, {"mail.read", "mail.send"})
    narrowed = caller.narrowed({"mail.read", "mail.approve"})
    assert narrowed.permissions == {"mail.read"}
    assert not narrowed.allows("mail.approve")


@pytest.mark.parametrize("permissions", [{"mail"}, {"mail.*"}, {"Mail.read"}, {"mail.read\n"}, "mail.read"])
def test_malformed_permissions_are_refused(permissions):
    with pytest.raises(ValueError):
        Caller("ada", CallerKind.APP, permissions)


def test_error_survives_json():
    error = ExecutionError(ErrorCode.UNAVAILABLE, "Mail is not running", area="mail", detail="restarting")
    received = ExecutionError.from_dict(json.loads(json.dumps(error.to_dict())))
    assert received.to_dict() == error.to_dict()
    assert str(received) == "Mail is not running"


def test_unknown_error_name_is_treated_as_an_unknown_outcome():
    received = ExecutionError.from_dict({"code": "new_name", "message": "?", "detail": "x"})
    assert received.code is ErrorCode.OUTCOME_UNKNOWN
    assert received.detail == "new_name: x"


def test_a_kind_that_declares_nothing_is_never_repeated():
    kind = JobKind("example", 1, {Placement.LOOP})
    for has_checkpoint in (False, True):
        assert recovery_action(
            kind, has_checkpoint=has_checkpoint, unfinished_effect=False
        ) is RecoveryAction.REPORT_INTERRUPTED


def test_once_only_effects_cannot_be_combined_with_run_again():
    with pytest.raises(ValueError):
        _kind(RestartPolicy.RUN_AGAIN, ExternalEffects.ONCE_ONLY)


@pytest.mark.parametrize("restart, effects, checkpoint, unfinished, expected", [
    ("run_again", "none", False, False, "run_again"),
    ("run_again", "repeatable", False, True, "run_again"),
    ("resume", "none", True, False, "resume"),
    ("resume", "none", False, False, "run_again"),
    ("resume", "repeatable", True, True, "resume"),
    ("resume", "once_only", True, False, "resume"),
    ("resume", "once_only", False, False, "report_interrupted"),
    ("resume", "once_only", True, True, "report_outcome_unknown"),
    ("report_only", "once_only", False, True, "report_outcome_unknown"),
    ("report_only", "repeatable", False, True, "report_outcome_unknown"),
    # An effect the kind did not declare is still an effect.
    ("run_again", "none", False, True, "report_outcome_unknown"),
])
def test_recovery(restart, effects, checkpoint, unfinished, expected):
    kind = _kind(restart, effects)
    assert recovery_action(
        kind, has_checkpoint=checkpoint, unfinished_effect=unfinished
    ).value == expected


def test_grant_ends_with_its_claim_and_reads_only_listed_artifacts():
    claim = Claim("job", 2, "worker", NOW + timedelta(seconds=30))
    grant = Grant(claim, Caller("ada", CallerKind.APP, {"files.read"}), {"a1"})
    assert grant.allows("files.read", NOW) and grant.can_read("a1", NOW)
    assert not grant.allows("files.write", NOW)
    assert not grant.can_read("a2", NOW)
    assert not grant.allows("files.read", claim.expires_at)
    assert not grant.can_read("a1", claim.expires_at)


def test_a_claim_needs_a_time_zone_and_a_number():
    with pytest.raises(ValueError):
        Claim("job", 1, "worker", datetime(2026, 1, 1))
    with pytest.raises(ValueError):
        Claim("job", 0, "worker", NOW)


def test_the_package_loads_no_feature_code_routes_or_database():
    """A worker imports it, so it must stay small and must not run migrations."""
    script = (
        "import sys; import src.execution.job, src.execution.errors\n"
        "print('\\n'.join(m for m in sys.modules if m.split('.')[0] in "
        "('src', 'core', 'routes', 'services', 'app', 'sqlalchemy', 'fastapi')))"
    )
    loaded = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True,
    ).stdout.split()
    assert {m for m in loaded if m != "src" and not m.startswith("src.execution")} == set()

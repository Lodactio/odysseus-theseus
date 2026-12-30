"""Defensive tests for chat-stream prior research account-generation binding.

Exercises ``routes.chat_routes._load_admitted_prior_research`` with synthetic
accounts and disposable stub handlers (Part of #290, PR #297).
"""
from __future__ import annotations

import contextlib
from unittest.mock import patch

import pytest

from routes.chat_routes import _load_admitted_prior_research
from src.research_jobs import RESEARCH_ACCOUNT_ID

_ACCT_A = "11111111-1111-4111-8111-111111111111"
_ACCT_B = "22222222-2222-4222-8222-222222222222"


class _StubHandler:
    def __init__(self, data):
        self._data = data
        self.calls = 0

    def _get_session_json(self, session_id: str):
        self.calls += 1
        return self._data


@contextlib.contextmanager
def _fake_lifecycle(owner, generation):
    yield


def test_prior_research_matching_uuid_is_returned():
    report = {"raw_report": "ok", RESEARCH_ACCOUNT_ID: _ACCT_A}
    handler = _StubHandler(report)
    with (
        patch("core.account_operations.account_lifecycle", side_effect=_fake_lifecycle),
        patch("src.research_jobs.research_start_account", return_value=(True, _ACCT_A)),
        patch("src.owner_identity.auth_disabled", return_value=False),
    ):
        admitted, data = _load_admitted_prior_research(handler, "sess-1", "alice", 10.0)
    assert admitted is True
    assert data == report
    assert handler.calls == 1


@pytest.mark.parametrize(
    "stored",
    [
        {"raw_report": "other-gen", RESEARCH_ACCOUNT_ID: _ACCT_B},
        {"raw_report": "present-null", RESEARCH_ACCOUNT_ID: None},
        {"raw_report": "empty-id", RESEARCH_ACCOUNT_ID: ""},
        {"raw_report": "malformed", RESEARCH_ACCOUNT_ID: "not-a-uuid"},
        {"raw_report": "absent-named-owner"},
    ],
)
def test_prior_research_rejects_mismatched_or_invalid_identity(stored):
    handler = _StubHandler(stored)
    with (
        patch("core.account_operations.account_lifecycle", side_effect=_fake_lifecycle),
        patch("src.research_jobs.research_start_account", return_value=(True, _ACCT_A)),
        patch("src.owner_identity.auth_disabled", return_value=False),
    ):
        admitted, data = _load_admitted_prior_research(handler, "sess-1", "alice", 10.0)
    assert admitted is True
    assert data is None


def test_prior_research_denied_admission_skips_storage_read():
    handler = _StubHandler({"raw_report": "secret", RESEARCH_ACCOUNT_ID: _ACCT_A})
    with (
        patch("core.account_operations.account_lifecycle", side_effect=_fake_lifecycle),
        patch("src.research_jobs.research_start_account", return_value=(False, None)),
    ):
        admitted, data = _load_admitted_prior_research(handler, "sess-1", "alice", 10.0)
    assert admitted is False
    assert data is None
    assert handler.calls == 0


def test_prior_research_auth_disabled_ownerless_absent_key_only():
    absent = {"raw_report": "legacy-local"}
    present_null = {"raw_report": "bad-null", RESEARCH_ACCOUNT_ID: None}
    with (
        patch("core.account_operations.account_lifecycle", side_effect=_fake_lifecycle),
        patch("src.research_jobs.research_start_account", return_value=(True, None)),
        patch("src.owner_identity.auth_disabled", return_value=True),
        patch("src.owner_identity.normalize_owner", return_value=None),
    ):
        assert _load_admitted_prior_research(_StubHandler(absent), "sess-1", "", None) == (True, absent)
        assert _load_admitted_prior_research(_StubHandler(present_null), "sess-1", "", None) == (True, None)

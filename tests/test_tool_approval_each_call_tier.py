"""Destructive, admin and outbound actions never ride a task or chat grant.

The each-call tier is derived from the capability registry (DESTRUCTIVE and
ADMIN_CHANGE effects of the concrete action) plus a fixed set of outbound
email tools, and the owner can add tool names with ``tool_confirm_every_call``.
"""

import json

import pytest

import src.tool_capabilities as tool_capabilities
from src.tool_approval_scopes import (
    CHAT_SESSION_APPROVAL_SIGNATURE_FIELD,
    ToolApprovalScope,
    stamp_chat_session_grant,
)
from src.tool_approvals import ToolApprovalStore
from src.tool_capabilities import (
    ApprovalTier,
    ToolRunSecurityContext,
    approval_tier_for_action,
    capabilities_for_action,
)


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    values = {"tool_approval_mode": "ask"}
    monkeypatch.setattr(tool_capabilities, "TOOL_APPROVAL_GATE_ENABLED", True)
    monkeypatch.setattr(
        tool_capabilities, "_setting", lambda key, default: values.get(key, default)
    )
    monkeypatch.setattr(
        "src.tool_approval_scopes._grant_key", lambda: b"k" * 32
    )
    return values


def _pending(store, tool_name, content, *, session_id="session-1"):
    return store.create(
        owner="alice",
        session_id=session_id,
        origin_run_id="run-1",
        tool_name=tool_name,
        content=content,
        workspace=None,
        external_untrusted_context_seen=True,
        capabilities=capabilities_for_action(tool_name, content),
    )


NOTE_DELETE = json.dumps({"action": "delete", "id": "n1"})
NOTE_ADD = json.dumps({"action": "add", "title": "t"})


@pytest.mark.parametrize(
    "tool_name, content",
    [
        ("manage_notes", NOTE_DELETE),
        ("delete_email", "{}"),
        ("manage_settings", json.dumps({"action": "set", "key": "x"})),
        ("send_email", "{}"),
        ("mcp__email__send_email", "{}"),
    ],
)
def test_destructive_admin_and_outbound_actions_are_each_call(tool_name, content):
    assert approval_tier_for_action(tool_name, content) is ApprovalTier.EACH_CALL


@pytest.mark.parametrize(
    "tool_name, content",
    [
        ("manage_notes", NOTE_ADD),
        ("manage_settings", json.dumps({"action": "list"})),
        ("bash", "ls"),
        ("write_file", "{}"),
        ("mark_email_read", "{}"),
        # Unknown tools fail high at the gate but keep scoped grants.
        ("do_thing", "{}"),
    ],
)
def test_other_actions_keep_scoped_grants(tool_name, content):
    assert approval_tier_for_action(tool_name, content) is ApprovalTier.SCOPED


def test_an_external_tool_is_approved_for_one_call():
    assert approval_tier_for_action("mcp__someserver__do_thing", "{}") is ApprovalTier.EACH_CALL


def test_setting_adds_tools_but_cannot_remove_built_ins(_settings):
    _settings["tool_confirm_every_call"] = ["do_thing", 7, ""]
    assert approval_tier_for_action("do_thing") is ApprovalTier.EACH_CALL
    _settings["tool_confirm_every_call"] = "bash, write_file"
    assert approval_tier_for_action("bash", "ls") is ApprovalTier.EACH_CALL
    assert approval_tier_for_action("send_email", "{}") is ApprovalTier.EACH_CALL
    _settings["tool_confirm_every_call"] = {"not": "a list"}
    assert approval_tier_for_action("send_email", "{}") is ApprovalTier.EACH_CALL
    assert approval_tier_for_action("bash", "ls") is ApprovalTier.SCOPED


@pytest.mark.parametrize("decision", ["approve", "approve_task"])
def test_store_downgrades_broad_decisions_for_each_call_actions(decision):
    store = ToolApprovalStore()
    pending = _pending(store, "manage_notes", NOTE_DELETE)

    grant = store.consume(
        pending.approval_id, decision=decision, owner="alice", session_id="session-1"
    )

    assert grant is not None
    assert grant.scope is ToolApprovalScope.SINGLE_ACTION
    assert grant.allow_remaining_actions is False
    assert grant.grants_chat_session is False


def test_store_keeps_broad_scopes_for_other_actions():
    store = ToolApprovalStore()
    pending = _pending(store, "manage_notes", NOTE_ADD)

    grant = store.consume(
        pending.approval_id, decision="approve", owner="alice", session_id="session-1"
    )

    assert grant.scope is ToolApprovalScope.CHAT_SESSION
    assert grant.allow_remaining_actions is True


def test_store_downgrades_when_tool_is_added_after_card_was_shown(_settings):
    store = ToolApprovalStore()
    pending = _pending(store, "bash", "ls")
    assert pending.confirm_each_call is False
    _settings["tool_confirm_every_call"] = ["bash"]

    grant = store.consume(
        pending.approval_id, decision="approve_task", owner="alice", session_id="session-1"
    )

    assert grant.scope is ToolApprovalScope.SINGLE_ACTION


def test_public_payload_offers_only_a_single_action_for_each_call_cards():
    store = ToolApprovalStore()
    each_call = _pending(store, "manage_notes", NOTE_DELETE).public_payload()
    scoped = _pending(store, "manage_notes", NOTE_ADD, session_id="s2").public_payload()

    assert each_call["confirm_each_call"] is True
    assert each_call["allowed_scopes"] == ["single_action"]
    assert [o["value"] for o in each_call["options"]] == ["approve_task", "deny"]

    assert scoped["confirm_each_call"] is False
    assert scoped["allowed_scopes"] == ["task", "chat_session"]
    assert [o["value"] for o in scoped["options"]] == ["approve_task", "approve", "deny"]


def test_chat_grant_is_not_stamped_on_an_each_call_card():
    store = ToolApprovalStore()
    card = _pending(store, "manage_notes", NOTE_DELETE).public_payload()
    stamp_chat_session_grant(card, "session-1", "approve")
    assert CHAT_SESSION_APPROVAL_SIGNATURE_FIELD not in card

    # A card without the flag is still refused from its sealed action.
    card.pop("confirm_each_call")
    stamp_chat_session_grant(card, "session-1", "approve")
    assert CHAT_SESSION_APPROVAL_SIGNATURE_FIELD not in card

    scoped = _pending(store, "manage_notes", NOTE_ADD, session_id="s2").public_payload()
    stamp_chat_session_grant(scoped, "s2", "approve")
    assert CHAT_SESSION_APPROVAL_SIGNATURE_FIELD in scoped


def test_task_or_chat_bypass_does_not_cover_each_call_actions():
    context = ToolRunSecurityContext(
        external_untrusted_context_seen=True, approval_gate_bypassed=True
    )

    assert context.decision_for("manage_notes", NOTE_ADD).allowed is True
    assert context.decision_for("bash", "ls").allowed is True
    assert context.decision_for("manage_notes", NOTE_DELETE).allowed is False
    assert context.decision_for("send_email", "{}").allowed is False


def test_each_call_action_runs_freely_on_an_untainted_run():
    context = ToolRunSecurityContext(approval_gate_bypassed=True)
    assert context.decision_for("manage_notes", NOTE_DELETE).allowed is True


def test_admin_approval_mode_off_still_disables_the_whole_gate(_settings):
    _settings["tool_approval_mode"] = "off"
    context = ToolRunSecurityContext(
        external_untrusted_context_seen=True, approval_gate_bypassed=True
    )
    assert context.decision_for("manage_notes", NOTE_DELETE).allowed is True

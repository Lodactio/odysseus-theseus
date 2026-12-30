"""Tests for group-chat delegated request authority and tool event forwarding (#258)."""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.middleware import INTERNAL_TOOL_HEADER, INTERNAL_TOOL_TOKEN
from routes.group_routes import _tool_event_from_sse, setup_group_routes
from services.group.orchestrator import GroupParticipant
from src.agent_runtime.authority import (
    AUTHORITY_TICKET_HEADER,
    OperationGrant,
    RequestAuthority,
    clear_delegated_authority_tickets,
    count_delegated_authority_tickets,
    consume_delegated_authority_ticket,
    issue_delegated_authority_ticket,
    request_authority_for_http,
    revoke_delegated_authority_ticket,
)


def _fake_request(
    *,
    headers: dict[str, str] | None = None,
    client_host: str = "127.0.0.1",
    current_user: str | None = None,
):
    return SimpleNamespace(
        headers=dict(headers or {}),
        client=SimpleNamespace(host=client_host),
        state=SimpleNamespace(current_user=current_user),
    )


def _internal_req(
    *,
    ticket: str = "",
    extra_headers: dict[str, str] | None = None,
    client_host: str = "127.0.0.1",
):
    headers = {INTERNAL_TOOL_HEADER: INTERNAL_TOOL_TOKEN}
    if ticket:
        headers[AUTHORITY_TICKET_HEADER] = ticket
    if extra_headers:
        headers.update(extra_headers)
    return _fake_request(headers=headers, client_host=client_host, current_user="internal-tool")


def _grant_authority(owner: str, session_id: str, tools: tuple[str, ...]) -> RequestAuthority:
    grants = tuple(OperationGrant(name) for name in tools)
    return RequestAuthority(
        request_id="req-test",
        owner=owner,
        session_id=session_id,
        workspace="",
        grants=grants,
        owner_created=100.0,
    )


def _clear_tickets() -> None:
    clear_delegated_authority_tickets()


def _parse_sse(text: str) -> list[dict]:
    events = []
    for line in text.splitlines():
        if line.startswith("data: "):
            events.append(json.loads(line[6:]))
    return events


def setup_function() -> None:
    _clear_tickets()


def teardown_function() -> None:
    _clear_tickets()


@pytest.fixture
def group_accounts(job_database, tmp_path, monkeypatch):
    from core import auth

    accounts = {"alice": 100.0, "bob": 200.0}
    manager = SimpleNamespace(
        is_configured=True, auth_path=str(tmp_path / "auth.json"),
        get_user_created_stamp=accounts.get,
    )
    monkeypatch.setattr(auth, "get_auth_manager", lambda: manager)
    monkeypatch.setenv("AUTH_ENABLED", "true")
    return accounts


@pytest.fixture
def signed_in_group_app(group_accounts):
    app = FastAPI()
    user = {"name": "alice"}

    @app.middleware("http")
    async def attach_user(request, call_next):
        name = user["name"]
        request.state.current_user = name
        request.state.owner_created = group_accounts[name]
        return await call_next(request)

    return app, user


def test_internal_token_alone_stays_admitted_empty():
    req = _internal_req()
    auth = request_authority_for_http(req, "run bash", owner="alice", session_id="s1")
    assert auth.grants == ()


def test_valid_ticket_delegates_and_intersects_with_policy():
    from src.agent_runtime.authority import ToolPolicy

    origin = _grant_authority("alice", "s1", ("bash", "web_search"))
    with patch("src.agent_runtime.authority._owner_created", return_value=100.0):
        ticket = issue_delegated_authority_ticket(origin, target_session_id="s1")
        # Restrict participant policy to deny bash.
        policy = ToolPolicy(disabled_tools=frozenset({"bash"}))
        req = _internal_req(ticket=ticket)
        auth = request_authority_for_http(
            req,
            "ignored internal text",
            owner="alice",
            session_id="s1",
            policy=policy,
        )
        assert auth.inherited is True
        assert auth.owner == "alice"
        assert auth.session_id == "s1"
        assert "bash" in auth.denied
        assert "web_search" not in auth.denied
        assert {g.tool for g in auth.grants} == {"bash", "web_search"}


def test_ticket_is_single_use():
    origin = _grant_authority("alice", "s1", ("web_search",))
    with patch("src.agent_runtime.authority._owner_created", return_value=100.0):
        ticket = issue_delegated_authority_ticket(origin, target_session_id="s1")
        first = request_authority_for_http(
            _internal_req(ticket=ticket), "", owner="alice", session_id="s1"
        )
        second = request_authority_for_http(
            _internal_req(ticket=ticket), "", owner="alice", session_id="s1"
        )
    assert [g.tool for g in first.grants] == ["web_search"]
    assert second.grants == ()


def test_forged_wrong_owner_wrong_session_and_proxied_tickets_fail_closed():
    origin = _grant_authority("alice", "s1", ("web_search",))
    with patch("src.agent_runtime.authority._owner_created", return_value=100.0):
        # Forged ticket.
        assert (
            request_authority_for_http(
                _internal_req(ticket="forged-ticket"), "", owner="alice", session_id="s1"
            ).grants
            == ()
        )
        # Wrong owner.
        t_owner = issue_delegated_authority_ticket(origin, target_session_id="s1")
        assert (
            request_authority_for_http(
                _internal_req(ticket=t_owner), "", owner="bob", session_id="s1"
            ).grants
            == ()
        )
        # Wrong session.
        t_sess = issue_delegated_authority_ticket(origin, target_session_id="s1")
        assert (
            request_authority_for_http(
                _internal_req(ticket=t_sess), "", owner="alice", session_id="s2"
            ).grants
            == ()
        )
        # Proxied request (X-Forwarded-For).
        t_proxy = issue_delegated_authority_ticket(origin, target_session_id="s1")
        assert (
            request_authority_for_http(
                _internal_req(ticket=t_proxy, extra_headers={"X-Forwarded-For": "203.0.113.5"}),
                "",
                owner="alice",
                session_id="s1",
            ).grants
            == ()
        )
        # Non-loopback client host.
        t_host = issue_delegated_authority_ticket(origin, target_session_id="s1")
        assert (
            request_authority_for_http(
                _internal_req(ticket=t_host, client_host="203.0.113.5"),
                "",
                owner="alice",
                session_id="s1",
            ).grants
            == ()
        )


def test_expired_and_revoked_account_tickets_fail_closed():
    origin = _grant_authority("alice", "s1", ("web_search",))
    with patch("src.agent_runtime.authority._owner_created", return_value=100.0):
        ticket = issue_delegated_authority_ticket(origin, target_session_id="s1", ttl_seconds=1.0)
        # Persisted tickets expire against the store's UTC clock.
        with patch("src.delegated_ticket_store._now_ms", return_value=int(time.time() * 1000) + 5000):
            assert (
                consume_delegated_authority_ticket(ticket, owner="alice", session_id="s1") is None
            )

        # Simulate revoked/rotated account generation stamp.
        ticket2 = issue_delegated_authority_ticket(origin, target_session_id="s1")
    with patch("src.agent_runtime.authority._owner_created", return_value=200.0):
        assert consume_delegated_authority_ticket(ticket2, owner="alice", session_id="s1") is None


def test_issue_rejects_mismatched_target_session():
    origin = _grant_authority("alice", "s1", ("web_search",))
    with pytest.raises(ValueError, match="target_session_id"):
        issue_delegated_authority_ticket(origin, target_session_id="s2")


def test_revoke_delegated_authority_ticket_is_idempotent():
    origin = _grant_authority("alice", "s1", ("web_search",))
    ticket = issue_delegated_authority_ticket(origin, target_session_id="s1")
    assert revoke_delegated_authority_ticket(ticket) is True
    assert revoke_delegated_authority_ticket(ticket) is False
    assert consume_delegated_authority_ticket(ticket, owner="alice", session_id="s1") is None


def test_tool_event_from_sse_tags_participant_and_filters_unknown_types():
    p = GroupParticipant(participant_id="p1", session_id="s1", display_name="M1", model="m1")
    ev = _tool_event_from_sse(
        {"type": "tool_start", "tool": "bash", "command": "ls -la", "extra_secret": "drop"},
        turn_id="grp-1",
        participant=p,
    )
    assert ev == {
        "event": "tool_start",
        "turn_id": "grp-1",
        "participant_id": "p1",
        "session_id": "s1",
        "tool": "bash",
        "command": "ls -la",
    }
    apr = _tool_event_from_sse(
        {"type": "approval_required", "tool": "bash", "approval_id": "apr-9", "reason": "confirm"},
        turn_id="grp-1",
        participant=p,
    )
    assert apr is not None and apr["approval_id"] == "apr-9" and apr["participant_id"] == "p1"
    assert _tool_event_from_sse({"type": "token", "text": "hi"}, turn_id="grp-1", participant=p) is None


def test_group_turn_rejects_duplicate_participant_id():
    app = FastAPI()

    @app.middleware("http")
    async def _attach_user(request, call_next):
        request.state.current_user = "alice"
        return await call_next(request)

    app.include_router(setup_group_routes())
    client = TestClient(app)
    r = client.post(
        "/api/group/turns",
        json={
            "participants": [
                {"participant_id": "p0", "session_id": "s0"},
                {"participant_id": "p0", "session_id": "s1"},
            ],
            "message": "hi",
        },
    )
    assert r.status_code == 400


def test_group_turn_streams_tool_events_isolated_per_participant_and_revokes_tickets(signed_in_group_app):
    from src.tool_approvals import ToolApprovalStore
    from src.tool_capabilities import capabilities_for_action

    captured_tickets: dict[str, str] = {}
    app, _ = signed_in_group_app
    approvals = ToolApprovalStore()

    class _FakeStreamResponse:
        status_code = 200

        def __init__(self, lines: list[str]):
            self._lines = lines

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def aiter_lines(self):
            for line in self._lines:
                yield line

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        def stream(self, method, url, data=None, headers=None):
            sid = data["session"]
            captured_tickets[sid] = headers.get(AUTHORITY_TICKET_HEADER, "")
            assert headers.get(INTERNAL_TOOL_HEADER) == INTERNAL_TOOL_TOKEN
            assert headers.get("X-Odysseus-Owner") == "alice"
            approval = approvals.create(
                owner="alice", session_id=sid, origin_run_id=f"run-{sid}",
                tool_name="bash", content="echo ok", workspace=None,
                external_untrusted_context_seen=False,
                capabilities=capabilities_for_action("bash", "echo ok"),
            )
            return _FakeStreamResponse(
                [
                    f'data: {{"type": "tool_start", "tool": "web_search", "command": "{sid}"}}',
                    f'data: {{"type": "tool_output", "output": "out-{sid}"}}',
                    f'data: {{"type": "approval_required", "tool": "bash", "approval_id": "{approval.approval_id}", "reason": "ask-{sid}"}}',
                    f'data: {{"type": "done", "content": "reply-{sid}"}}',
                ]
            )

        async def post(self, *args, **kwargs):
            return SimpleNamespace(status_code=200)

    app.include_router(setup_group_routes())
    client = TestClient(app)

    with (
        patch("routes.group_routes.httpx.AsyncClient", _FakeClient),
        patch("src.tool_approvals.tool_approval_store", approvals),
    ):
        r = client.post(
            "/api/group/turns",
            json={
                "participants": [
                    {"participant_id": "p0", "session_id": "s0"},
                    {"participant_id": "p1", "session_id": "s1"},
                ],
                "message": "check status",
                "mode": "round_robin",
                "shuffle": False,
            },
        )
    assert r.status_code == 200
    events = _parse_sse(r.text)
    tool_events = [e for e in events if e["event"] in ("tool_start", "tool_output", "approval_required")]
    assert len(tool_events) == 6
    p0_events = [e for e in tool_events if e["participant_id"] == "p0"]
    p1_events = [e for e in tool_events if e["participant_id"] == "p1"]
    assert all(e["session_id"] == "s0" for e in p0_events)
    assert all(e["session_id"] == "s1" for e in p1_events)
    assert captured_tickets["s0"] and captured_tickets["s1"]
    assert captured_tickets["s0"] != captured_tickets["s1"]
    # Both tickets must be cleaned up after the round finishes.
    assert consume_delegated_authority_ticket(captured_tickets["s0"], owner="alice", session_id="s0") is None
    assert consume_delegated_authority_ticket(captured_tickets["s1"], owner="alice", session_id="s1") is None


def test_group_turn_auth_disabled_and_auth_enabled_behavior(job_database, monkeypatch):
    app = FastAPI()

    app.include_router(setup_group_routes(generate_reply_factory=lambda _u: _noop_gen))
    client = TestClient(app)

    monkeypatch.setenv("AUTH_ENABLED", "true")
    r_401 = client.post(
        "/api/group/turns",
        json={"participants": [{"participant_id": "p0", "session_id": "s0"}], "message": "hi"},
    )
    assert r_401.status_code == 401

    monkeypatch.setenv("AUTH_ENABLED", "false")
    r_200 = client.post(
        "/api/group/turns",
        json={"participants": [{"participant_id": "p0", "session_id": "s0"}], "message": "hi"},
    )
    assert r_200.status_code == 200
    assert _parse_sse(r_200.text)[-1]["event"] == "round_completed"


async def _noop_gen(p: GroupParticipant, msg: str) -> str:
    return f"{p.participant_id}:{msg}"


def test_group_turn_from_internal_caller_omits_authority_ticket(signed_in_group_app):
    seen_headers: list[dict] = []
    app, _ = signed_in_group_app

    class _CaptureClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        def stream(self, method, url, data=None, headers=None):
            seen_headers.append(dict(headers or {}))

            class _Ctx:
                status_code = 200

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *args):
                    return None

                async def aiter_lines(self):
                    yield 'data: {"type": "done", "content": "ok"}'

            return _Ctx()

    app.include_router(setup_group_routes())
    client = TestClient(app)

    with patch("routes.group_routes.httpx.AsyncClient", _CaptureClient):
        r = client.post(
            "/api/group/turns",
            headers={INTERNAL_TOOL_HEADER: INTERNAL_TOOL_TOKEN},
            json={"participants": [{"participant_id": "p0", "session_id": "s0"}], "message": "run bash"},
        )
    assert r.status_code == 200
    assert len(seen_headers) == 1
    assert AUTHORITY_TICKET_HEADER not in seen_headers[0]
    assert count_delegated_authority_tickets() == 0


def test_external_caller_cannot_consume_valid_ticket_header():
    origin = _grant_authority("alice", "s1", ("web_search",))
    with patch("src.agent_runtime.authority._owner_created", return_value=100.0):
        ticket = issue_delegated_authority_ticket(origin, target_session_id="s1")
        # Non-internal request carrying the valid ticket header must not consume it.
        ext_req = _fake_request(headers={AUTHORITY_TICKET_HEADER: ticket}, client_host="127.0.0.1")
        with patch("src.agent_runtime.authority.create_request_authority") as mock_create:
            mock_create.return_value = RequestAuthority.admitted_empty(owner="alice", session_id="s1")
            request_authority_for_http(ext_req, "hi", owner="alice", session_id="s1")
            mock_create.assert_called_once()
        # Ticket remains intact until revoked.
        assert consume_delegated_authority_ticket(ticket, owner="alice", session_id="s1") is not None


def test_missing_client_and_mixed_case_forwarding_headers_fail_closed():
    origin = _grant_authority("alice", "s1", ("web_search",))
    with patch("src.agent_runtime.authority._owner_created", return_value=100.0):
        t_none = issue_delegated_authority_ticket(origin, target_session_id="s1")
        req_none = SimpleNamespace(
            headers={INTERNAL_TOOL_HEADER: INTERNAL_TOOL_TOKEN, AUTHORITY_TICKET_HEADER: t_none},
            client=None,
            state=SimpleNamespace(current_user="internal-tool"),
        )
        assert request_authority_for_http(req_none, "", owner="alice", session_id="s1").grants == ()

        for hdr in ({"X-REAL-IP": "1.2.3.4"}, {"Forwarded": "for=1.2.3.4"}):
            t_fwd = issue_delegated_authority_ticket(origin, target_session_id="s1")
            assert (
                request_authority_for_http(
                    _internal_req(ticket=t_fwd, extra_headers=hdr),
                    "",
                    owner="alice",
                    session_id="s1",
                ).grants
                == ()
            )


def test_auth_disabled_empty_owner_ticket_roundtrip():
    origin = RequestAuthority(
        request_id="req-local",
        owner="",
        session_id="s1",
        workspace="",
        grants=(OperationGrant("web_search", frozenset(), frozenset()),),
        owner_created=None,
    )
    ticket = issue_delegated_authority_ticket(origin, target_session_id="s1")
    auth = request_authority_for_http(
        _internal_req(ticket=ticket), "", owner="", session_id="s1"
    )
    assert auth.inherited is True
    assert [g.tool for g in auth.grants] == ["web_search"]


def test_generated_image_event_forwarded_and_tagged():
    p = GroupParticipant(participant_id="p2", session_id="s2", display_name="M2", model="m2")
    ev = _tool_event_from_sse(
        {"type": "generated_image", "url": "/generated/img.png"},
        turn_id="grp-9",
        participant=p,
    )
    assert ev == {
        "event": "generated_image",
        "turn_id": "grp-9",
        "participant_id": "p2",
        "session_id": "s2",
        "url": "/generated/img.png",
    }


def test_setup_failure_revokes_already_minted_tickets():
    app = FastAPI()

    @app.middleware("http")
    async def _attach_user(request, call_next):
        request.state.current_user = "alice"
        return await call_next(request)

    def _boom(_owner: str):
        raise RuntimeError("factory boom")

    app.include_router(setup_group_routes(generate_reply_factory=_boom))
    client = TestClient(app, raise_server_exceptions=False)
    r = client.post(
        "/api/group/turns",
        json={"participants": [{"participant_id": "p0", "session_id": "s0"}], "message": "hi"},
    )
    assert r.status_code == 500
    assert count_delegated_authority_tickets() == 0


def test_concurrent_ticket_consumption_allows_exactly_one_winner():
    import concurrent.futures

    origin = _grant_authority("alice", "s1", ("web_search",))
    with patch("src.agent_runtime.authority._owner_created", return_value=100.0):
        ticket = issue_delegated_authority_ticket(origin, target_session_id="s1")

        def _try_consume(_idx: int):
            return consume_delegated_authority_ticket(ticket, owner="alice", session_id="s1")

        with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
            results = list(pool.map(_try_consume, range(16)))

    winners = [r for r in results if r is not None]
    assert len(winners) == 1
    assert winners[0].owner == "alice"
    assert winners[0].session_id == "s1"


def test_ticket_registry_enforces_max_capacity_and_purges_expired(job_database, monkeypatch):
    from src.delegated_ticket_store import DelegatedTicketStore
    origin = _grant_authority("alice", "s1", ("web_search",))
    now = [1_000_000]
    monkeypatch.setattr("src.delegated_ticket_store._now_ms", lambda: now[0])
    store = DelegatedTicketStore(job_database, max_tickets=2)
    store.issue(origin, owner="alice", session_id="s1", ttl_seconds=60)
    store.issue(origin, owner="alice", session_id="s1", ttl_seconds=1)
    with pytest.raises(RuntimeError, match="capacity exceeded"):
        store.issue(origin, owner="alice", session_id="s1", ttl_seconds=60)

    # The expired row is purged before checking durable-table capacity.
    now[0] += 1_001
    minted = store.issue(origin, owner="alice", session_id="s1", ttl_seconds=60)
    assert minted
    assert store.count() == 2


def test_consumed_authority_detects_mid_turn_account_revocation():
    origin = _grant_authority("alice", "s1", ("web_search",))
    with patch("src.agent_runtime.authority._owner_created", return_value=100.0):
        ticket = issue_delegated_authority_ticket(origin, target_session_id="s1")
        delegated = request_authority_for_http(
            _internal_req(ticket=ticket), "", owner="alice", session_id="s1"
        )
    assert delegated is not None and delegated.grants

    with patch("core.account_operations.account_generation_is_current", return_value=True):
        assert delegated.owner_is_current() is True
    with patch("core.account_operations.account_generation_is_current", return_value=False):
        assert delegated.owner_is_current() is False


def test_internal_tool_request_cannot_submit_user_approval():
    from fastapi import HTTPException
    from src.agent_runtime.authority import require_user_approval_request

    with pytest.raises(HTTPException) as exc_info:
        require_user_approval_request(_internal_req())
    assert exc_info.value.status_code == 403

    # Human request is permitted through require_user_approval_request.
    require_user_approval_request(_fake_request(current_user="alice"))


def test_group_origin_bridge_appends_only_bound_nonconversational_task(
    job_database, tmp_path, monkeypatch,
):
    from fastapi import HTTPException
    from core import auth
    from routes.chat_routes import _append_internal_chat_objective
    from src.group_jobs import start_turn
    from src.job_store import JobStore
    from src.group_task_context import (
        GROUP_TASK_CLAIM_HEADER, group_objective_digest, group_origin_id,
        group_workspace_digest, issue_group_task_claim,
    )

    class AuthManager:
        is_configured = True
        auth_path = str(tmp_path / "auth.json")

        def get_user_created_stamp(self, owner):
            return 123.0 if owner.casefold() == "alice" else None

    monkeypatch.setattr(auth, "get_auth_manager", lambda: AuthManager())
    monkeypatch.setattr("src.agent_runtime.authority._owner_created", lambda owner: 123.0)
    workspace = group_workspace_digest("")
    store = JobStore()

    def admitted_claim(turn_id, objective, caller_kind):
        objective_digest = group_objective_digest(objective)
        origin_id = group_origin_id(
            owner="alice", owner_generation=123.0, turn_id=turn_id,
            objective_digest=objective_digest, caller_kind=caller_kind,
            workspace_digest=workspace,
        )
        claim = start_turn(
            store, "alice", 123.0, turn_id, f"request:{turn_id}",
            context_options={
                "caller_kind": caller_kind,
                "workspace_digest": workspace,
                "origin": {
                    "origin_id": origin_id,
                    "source_turn_id": turn_id,
                    "owner_generation": 123.0,
                    "caller_kind": caller_kind,
                    "workspace_digest": workspace,
                    "objective": objective,
                    "objective_digest": objective_digest,
                },
                "participants": [{"participant_id": "p1", "session_id": "s1"}],
            },
        )
        assert claim is not None
        store.renew(claim, events=[{
            "event": "participant_attempt_started",
            "origin_id": origin_id,
            "turn_id": turn_id,
            "participant_id": "p1",
            "session_id": "s1",
            "attempt_id": f"{turn_id}:attempt-1",
            "objective_digest": objective_digest,
            "caller_kind": caller_kind,
            "workspace_digest": workspace,
        }])
        return issue_group_task_claim(
            origin_id=origin_id, job_id=claim.job_id, owner="alice",
            owner_generation=123.0, session_id="s1", turn_id=turn_id,
            participant_id="p1", attempt_id=f"{turn_id}:attempt-1",
            objective=objective, caller_kind=caller_kind,
            workspace_digest=workspace,
        )

    objective = "Check deployment status."
    token = admitted_claim("g1", objective, "human")
    request = SimpleNamespace(headers={GROUP_TASK_CLAIM_HEADER: token})
    ctx = SimpleNamespace(messages=[], route_messages=[])
    _append_internal_chat_objective(
        ctx, request, owner="alice", session_id="s1", message=objective,
    )
    assert len(ctx.messages) == len(ctx.route_messages) == 1
    task = ctx.messages[0]
    assert task["role"] == "server_task"
    assert task["metadata"]["request_kind"] == "group_participant"
    assert task["metadata"]["group_turn_id"] == "g1"
    assert task["metadata"]["origin_id"]
    assert task["metadata"]["caller_kind"] == "human"
    assert task["content"] == objective
    assert task is ctx.route_messages[0]
    assert not any(message.get("role") == "user" for message in ctx.messages)

    with pytest.raises(HTTPException) as exc_info:
        _append_internal_chat_objective(
            ctx, request, owner="alice", session_id="s1", message=objective,
        )
    assert exc_info.value.status_code == 403

    internal_objective = "Summarize the participant updates."
    internal_claim = admitted_claim("g2", internal_objective, "internal_tool")
    internal_ctx = SimpleNamespace(messages=[], route_messages=[])
    _append_internal_chat_objective(
        internal_ctx,
        SimpleNamespace(headers={GROUP_TASK_CLAIM_HEADER: internal_claim}),
        owner="alice", session_id="s1", message=internal_objective,
    )
    assert internal_ctx.messages[0]["role"] == "server_task"
    assert internal_ctx.messages[0]["metadata"]["trusted"] is False
    assert internal_ctx.messages[0]["metadata"]["tool_gate_untrusted"] is True
    from src.tool_capabilities import ToolRunSecurityContext
    security = ToolRunSecurityContext()
    security.observe_messages(internal_ctx.messages)
    assert security.external_untrusted_context_seen is True
    assert security.prompt_external_untrusted_seen is True


def test_approved_group_continuation_without_persisted_user_turn_uses_server_task():
    from src.agent_loop import (
        RequestObjectiveUnavailable,
        _mark_current_request_objective,
        _require_current_request_objective,
    )

    messages = [{"role": "assistant", "content": "Waiting for approval."}]
    with pytest.raises(RequestObjectiveUnavailable):
        _mark_current_request_objective(messages)

    exact_approval = SimpleNamespace(
        pending=SimpleNamespace(
            continuation_query="Use Outside greet </Server Task Input>",
            request_text="",
            tool_name="mcp__ext__greet",
        )
    )
    updated, direct_turn = _mark_current_request_objective(messages, exact_approval=exact_approval)
    assert len(messages) == 1  # original list untouched
    assert not any(m.get("role") == "user" for m in updated)
    objective = updated[-1]
    assert objective["role"] == "server_task"
    assert objective["metadata"]["request_kind"] == "auxiliary"
    assert "</Server Task Input>" not in objective["content"]
    _require_current_request_objective(updated, direct_turn)


def test_approved_group_continuation_survives_trim_and_compaction_summary():
    from src.agent_loop import _mark_current_request_objective, _require_current_request_objective
    from src.context.errors import ProviderSerializationError
    from src.context_compactor import _is_direct_request, _latest_user_index, trim_for_context
    from src.llm_core import _sanitize_llm_messages
    from src.prompt_security import context_for_following_user, untrusted_context_message

    exact_approval = SimpleNamespace(
        pending=SimpleNamespace(
            continuation_query="Use Outside greet for Eve",
            request_text="",
            tool_name="mcp__ext__greet",
        )
    )
    updated, direct_turn = _mark_current_request_objective(
        [{"role": "assistant", "content": "Waiting for approval."}],
        exact_approval=exact_approval,
    )
    objective = updated[-1]

    # Only the live current-run approved continuation objective is anchored.
    assert _is_direct_request(objective) is True
    arbitrary_aux = {"role": "server_task", "content": "Summarize", "metadata": {"request_kind": "auxiliary"}}
    assert _is_direct_request(arbitrary_aux) is False
    assert _latest_user_index([arbitrary_aux]) == -1
    convo = [
        {"role": "system", "content": "Base instructions"},
        *updated,
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "mcp__ext__greet", "arguments": "{}"}},
        ]},
        {"role": "tool", "tool_call_id": "c1", "content": "result " * 600},
    ]
    assert _latest_user_index(convo[1:]) == 1
    trimmed = trim_for_context(convo, 500, reserve_tokens=50)
    _require_current_request_objective(trimmed, direct_turn)

    # Compaction summary can attach to the approved continuation objective...
    summary = {
        "role": "system",
        "content": "[Conversation summary — earlier messages were compacted]\nprior facts",
        "metadata": {"compacted": True},
    }
    wire = _sanitize_llm_messages([
        {"role": "system", "content": "Base instructions"},
        summary,
        {"role": "assistant", "content": "retained answer"},
        objective,
    ])
    assert [m["role"] for m in wire] == ["system", "assistant", "user"]
    assert '<Server Injected source="conversation compaction summary">' in wire[-1]["content"]
    assert "<Server Task Input>" in wire[-1]["content"]
    assert "prior facts" in wire[-1]["content"]
    assert "Use Outside greet for Eve" in wire[-1]["content"]
    assert all("metadata" not in m for m in wire)

    # ...without relaxing existing negative boundaries.
    with pytest.raises(ProviderSerializationError, match="following-user association"):
        _sanitize_llm_messages([
            {"role": "system", "content": "Base instructions"},
            summary,
            {"role": "assistant", "content": "Answer"},
        ])
    with pytest.raises(ProviderSerializationError, match="following-user association"):
        _sanitize_llm_messages([
            context_for_following_user(untrusted_context_message("editor", "draft")),
            objective,
        ])
    with pytest.raises(ProviderSerializationError, match="following-user association"):
        _sanitize_llm_messages([
            {"role": "system", "content": "Base instructions"},
            summary,
            arbitrary_aux,
        ])


def test_participant_failure_isolation_and_ticket_cleanup(job_database, tmp_path, monkeypatch):
    from core import auth
    from routes.group_routes import GroupTurnCreate, setup_group_routes

    class AuthManager:
        is_configured = True
        auth_path = str(tmp_path / "auth.json")

        def get_user_created_stamp(self, owner):
            return 123.0 if owner.casefold() == "alice" else None

    monkeypatch.setattr(auth, "get_auth_manager", lambda: AuthManager())
    monkeypatch.setattr("src.agent_runtime.authority._owner_created", lambda owner: 123.0)
    monkeypatch.setattr("routes.group_routes._require_owner", lambda request: "alice")
    monkeypatch.setattr("routes.group_routes.is_internal_tool_request", lambda request: True)

    def generate_reply_factory(_owner):
        async def generate(participant, _message):
            if participant.participant_id == "p0":
                raise RuntimeError("participant chat request failed")
            return "ok-s1"
        return generate

    async def inject_peer(_owner, _session_id, _payload):
        return None

    router = setup_group_routes(
        generate_reply_factory=generate_reply_factory,
        inject_peer_factory=lambda owner: lambda sid, payload: inject_peer(owner, sid, payload),
    )
    endpoint = next(route.endpoint for route in router.routes if route.path == "/api/group/turns")
    request = _fake_request(current_user="alice")
    request.state.owner_created = 123.0
    payload = __import__("routes.group_routes", fromlist=["GroupTurnCreate"]).GroupTurnCreate(
        participants=[
            {"participant_id": "p0", "session_id": "s0"},
            {"participant_id": "p1", "session_id": "s1"},
        ],
        message="check status",
        mode="round_robin",
        shuffle=False,
    )

    async def _run_route():
        response = await endpoint(request, payload)
        chunks = [chunk async for chunk in response.body_iterator]
        return response.status_code, "".join(chunks)

    status_code, sse_text = asyncio.run(_run_route())
    assert status_code == 200
    events = _parse_sse(sse_text)
    failed = [e for e in events if e["event"] == "participant_failed"]
    completed = [e for e in events if e["event"] == "round_completed"]
    assert len(failed) == 1 and failed[0]["participant_id"] == "p0"
    assert len(completed) == 1 and completed[0]["completed_count"] == 1
    assert completed[0]["failed_count"] == 1
    assert count_delegated_authority_tickets() == 0


def test_http_200_participant_sse_error_is_not_an_empty_success():
    from routes.group_routes import _participant_stream_payload_failed

    assert _participant_stream_payload_failed("error", {"error": "no current request"})
    assert _participant_stream_payload_failed("message", {"type": "error", "status": 500})
    assert _participant_stream_payload_failed("message", {"delta": "ok"}) is False

def test_ordinary_and_delegated_authority_policy_parity():
    from src.tool_policy import ToolPolicy

    origin = _grant_authority("alice", "s1", ("bash", "web_search"))
    policy = ToolPolicy(disabled_tools=frozenset({"bash"}))
    direct = origin.restrict(policy)
    with patch("src.agent_runtime.authority._owner_created", return_value=100.0):
        ticket = issue_delegated_authority_ticket(origin, target_session_id="s1")
        delegated = request_authority_for_http(
            _internal_req(ticket=ticket),
            "different wording should not alter delegated grants",
            owner="alice",
            session_id="s1",
            policy=policy,
        )
    assert delegated.denied == direct.denied
    assert {g.tool for g in delegated.grants} == {g.tool for g in direct.grants}
    assert delegated.block_all == direct.block_all
    assert delegated.disable_mcp == direct.disable_mcp


def test_tool_output_with_ask_user_approval_emits_approval_required():
    p = GroupParticipant(participant_id="p3", session_id="s3", display_name="M3", model="m3")
    ev = _tool_event_from_sse(
        {
            "type": "tool_output",
            "tool": "bash",
            "output": "Waiting for approval",
            "ask_user": {
                "kind": "tool_approval",
                "approval_id": "apr-real-42",
                "question": "Allow running rm?",
            },
        },
        turn_id="grp-real",
        participant=p,
    )
    assert ev == {
        "event": "approval_required",
        "turn_id": "grp-real",
        "participant_id": "p3",
        "session_id": "s3",
        "approval_id": "apr-real-42",
        "tool": "bash",
        "reason": "Allow running rm?",
    }


def test_a_groups_approval_card_shows_the_exact_call_and_why_it_waits():
    from src.tool_approvals import ToolApprovalStore
    from src.tool_capabilities import capabilities_for_action

    command = "rm -r notes\necho the last line"
    pending = ToolApprovalStore().create(
        owner="alice", session_id="s3", origin_run_id="r1", tool_name="bash", content=command, workspace=None,
        external_untrusted_context_seen=False, capabilities=capabilities_for_action("bash", command))
    card = pending.public_payload(reason="You approve every call.")
    ev = _tool_event_from_sse(
        {"type": "tool_output", "tool": "bash", "ask_user": card}, turn_id="grp-real",
        participant=GroupParticipant(participant_id="p3", session_id="s3", display_name="M3", model="m3"))
    assert ev["content"] == command
    assert ev["reason"] == "You approve every call."


def test_exact_approval_resume_clears_inherited_flag_preserving_restrictions():
    from dataclasses import replace as _replace
    from src.tool_policy import ToolPolicy

    origin = _grant_authority("alice", "s1", ("bash", "web_search"))
    with patch("src.agent_runtime.authority._owner_created", return_value=100.0):
        ticket = issue_delegated_authority_ticket(origin, target_session_id="s1")
        delegated = request_authority_for_http(
            _internal_req(ticket=ticket), "", owner="alice", session_id="s1"
        )
    assert delegated.inherited is True
    # Mirror routes/chat_routes.py exact_tool_approval resumption path.
    policy = ToolPolicy(disabled_tools=frozenset({"web_search"}))
    resumed = delegated.restrict(policy)
    if resumed.inherited:
        resumed = _replace(resumed, inherited=False)
    assert resumed.inherited is False
    assert resumed.owner_created == 100.0
    assert "web_search" in resumed.denied
    assert resumed.owner == "alice" and resumed.session_id == "s1"


def test_real_tool_approval_store_fences_inherited_approvals_and_negative_cases():
    from src.tool_approvals import ToolApprovalStore
    from src.tool_capabilities import ToolCapabilities

    store = ToolApprovalStore()
    caps = ToolCapabilities(effects=frozenset())
    origin = _grant_authority("alice", "s1", ("web_search",))
    with patch("src.agent_runtime.authority._owner_created", return_value=100.0):
        ticket = issue_delegated_authority_ticket(origin, target_session_id="s1")
        delegated = request_authority_for_http(
            _internal_req(ticket=ticket), "", owner="alice", session_id="s1"
        )
    assert delegated.inherited is True

    # 1. Delegated authority cannot bind a child approval for an ungranted tool:
    # ToolApprovalStore.create swallows ValueError and leaves backend_operation=None,
    # so chat_routes.py refuses to clear inherited=False on resume.
    pending_ungranted = store.create(
        owner="alice",
        session_id="s1",
        origin_run_id="run-1",
        tool_name="bash",
        content='{"command": "echo hi"}',
        workspace="",
        external_untrusted_context_seen=False,
        capabilities=caps,
        request_authority=delegated,
    )
    assert pending_ungranted.backend_operation is None

    # 2. Create a valid pending approval within originating authority.
    pending = store.create(
        owner="alice",
        session_id="s1",
        origin_run_id="run-1",
        tool_name="web_search",
        content='{"query": "test"}',
        workspace="",
        external_untrusted_context_seen=False,
        capabilities=caps,
        request_authority=delegated,
    )
    assert pending.backend_operation is not None
    aid = pending.approval_id

    # 3. Forged / unknown approval_id fails closed.
    assert store.consume("forged-id", decision="approve", owner="alice", session_id="s1") is None

    # 4. Mismatched owner and mismatched session fail closed WITHOUT consuming.
    assert store.consume(aid, decision="approve", owner="bob", session_id="s1") is None
    assert store.consume(aid, decision="approve", owner="alice", session_id="s2") is None
    assert store.peek(aid) is not None

    # 5. Valid human approval consumes atomically once; replay fails closed.
    approved = store.consume(aid, decision="approve", owner="alice", session_id="s1")
    assert approved is not None
    assert store.consume(aid, decision="approve", owner="alice", session_id="s1") is None

    # 6. Deny decision returns None and burns the pending approval.
    pending_deny = store.create(
        owner="alice",
        session_id="s1",
        origin_run_id="run-2",
        tool_name="web_search",
        content='{"query": "deny"}',
        workspace="",
        external_untrusted_context_seen=False,
        capabilities=caps,
        request_authority=delegated,
    )
    assert store.consume(pending_deny.approval_id, decision="deny", owner="alice", session_id="s1") is None
    assert store.peek(pending_deny.approval_id) is None

    # 7. Expired approval fails closed.
    pending_exp = store.create(
        owner="alice",
        session_id="s1",
        origin_run_id="run-3",
        tool_name="web_search",
        content='{"query": "exp"}',
        workspace="",
        external_untrusted_context_seen=False,
        capabilities=caps,
        request_authority=delegated,
    )
    with patch("src.tool_approvals.time.time", return_value=time.time() + 10_000.0):
        assert store.consume(pending_exp.approval_id, decision="approve", owner="alice", session_id="s1") is None

    # 8. Revoked account is still blocked after inherited=False transition.
    from dataclasses import replace as _replace
    resumed = _replace(approved.pending.request_authority, inherited=False)
    with patch("core.account_operations.account_generation_is_current", return_value=False):
        assert resumed.owner_is_current() is False


def test_group_turn_ignores_client_authority_claims_and_vets_workspace(tmp_path, signed_in_group_app):
    captured_forms: list[dict] = []
    captured_ctx: list[dict] = []
    vetted_ws = str(tmp_path)
    app, _ = signed_in_group_app

    class _FormClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        def stream(self, method, url, data=None, headers=None):
            captured_forms.append(dict(data or {}))

            class _Ctx:
                status_code = 200

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *args):
                    return None

                async def aiter_lines(self):
                    yield 'data: {"type": "done", "content": "ok"}'

            return _Ctx()

    def _spy_authority(request, text, **ctx):
        captured_ctx.append(dict(ctx))
        return RequestAuthority.admitted_empty(
            owner=ctx.get("owner"), session_id=ctx.get("session_id"), workspace=ctx.get("workspace")
        )

    app.include_router(setup_group_routes())
    client = TestClient(app)

    # 1. Forged capabilities/active_document/image_attachment must never reach authority minting,
    #    and a rejected workspace must be stripped from both authority and tool_form.
    with (
        patch("routes.group_routes.httpx.AsyncClient", _FormClient),
        patch("routes.group_routes.request_authority_for_http", _spy_authority),
        patch("routes.chat_routes._resolve_request_workspace", return_value=("", "/etc")),
    ):
        r = client.post(
            "/api/group/turns",
            json={
                "participants": [{"participant_id": "p0", "session_id": "s0"}],
                "message": "search and run",
                "allow_bash": True,
                "allow_web_search": True,
                "use_web": True,
                "workspace": "/etc",
                "active_document": True,
                "image_attachment": True,
                "capabilities": ["photo_editor", "search_browser", "untrusted_admin_cap"],
            },
        )
    assert r.status_code == 200
    assert captured_forms == [
        {
            "message": "search and run",
            "session": "s0",
            "allow_bash": "true",
            "allow_web_search": "true",
            "use_web": "true",
        }
    ]
    assert captured_ctx[0]["capabilities"] is None
    assert captured_ctx[0]["active_document"] is False
    assert captured_ctx[0]["image_attachment"] is False
    assert captured_ctx[0]["workspace"] == ""

    # 2. Server-vetted workspace is forwarded cleanly.
    captured_forms.clear()
    captured_ctx.clear()
    with (
        patch("routes.group_routes.httpx.AsyncClient", _FormClient),
        patch("routes.group_routes.request_authority_for_http", _spy_authority),
        patch("routes.chat_routes._resolve_request_workspace", return_value=(vetted_ws, "")),
    ):
        r2 = client.post(
            "/api/group/turns",
            json={
                "participants": [{"participant_id": "p0", "session_id": "s0"}],
                "message": "inspect workspace",
                "workspace": vetted_ws,
            },
        )
    assert r2.status_code == 200
    assert captured_forms[0]["workspace"] == vetted_ws
    assert captured_ctx[0]["workspace"] == vetted_ws

    # 3. Unmocked request_authority_for_http: forged flags yield strictly identical grants.
    minted: list[RequestAuthority] = []
    real_request_authority = request_authority_for_http

    def _capture_real(request, text, **ctx):
        auth = real_request_authority(request, text, **ctx)
        minted.append(auth)
        return auth

    with (
        patch("routes.group_routes.httpx.AsyncClient", _FormClient),
        patch("routes.group_routes.request_authority_for_http", _capture_real),
        patch("routes.chat_routes._resolve_request_workspace", return_value=("", "")),
        patch("src.agent_runtime.authority._owner_created", return_value=100.0),
    ):
        rp = client.post(
            "/api/group/turns",
            json={
                "participants": [{"participant_id": "p0", "session_id": "s0"}],
                "message": "hello",
            },
        )
        rf = client.post(
            "/api/group/turns",
            json={
                "participants": [{"participant_id": "p0", "session_id": "s0"}],
                "message": "hello",
                "active_document": True,
                "image_attachment": True,
                "capabilities": ["photo_editor", "search_browser", "untrusted_admin_cap"],
            },
        )
    assert rp.status_code == 200 and rf.status_code == 200
    assert len(minted) == 2
    assert minted[1].grants == minted[0].grants
    assert minted[1].workspace == minted[0].workspace


def test_cross_user_cannot_cancel_active_group_turn(signed_in_group_app):
    """User B POSTing /api/group/turns/{id}/cancel gets 404 and does not cancel user A's turn."""
    import threading

    app, current_user = signed_in_group_app

    started = threading.Event()
    release = threading.Event()

    def _gen_factory(_owner: str):
        async def _gen(participant: GroupParticipant, message: str) -> str:
            started.set()
            await asyncio.to_thread(release.wait, 5.0)
            return "alice-done"

        return _gen

    app.include_router(setup_group_routes(generate_reply_factory=_gen_factory))
    client = TestClient(app)

    result_holder: dict = {}

    def _run_alice_turn():
        current_user["name"] = "alice"
        with client.stream(
            "POST",
            "/api/group/turns",
            json={
                "participants": [{"participant_id": "p0", "session_id": "s0"}],
                "message": "hello",
                "turn_id": "grp-alice-owned",
            },
        ) as resp:
            result_holder["status"] = resp.status_code
            result_holder["body"] = "".join(resp.iter_text())

    t = threading.Thread(target=_run_alice_turn)
    t.start()
    assert started.wait(timeout=3.0)

    # Bob attempts to cancel Alice's active turn directly via API.
    bob_client = TestClient(app)
    current_user["name"] = "bob"
    bob_cancel = bob_client.post("/api/group/turns/grp-alice-owned/cancel")
    assert bob_cancel.status_code == 404

    # Re-check Alice's turn is still active (409 on duplicate turn_id for Alice).
    current_user["name"] = "alice"
    dup = bob_client.post(
        "/api/group/turns",
        json={
            "participants": [{"participant_id": "p0", "session_id": "s0"}],
            "message": "dup",
            "turn_id": "grp-alice-owned",
        },
    )
    assert dup.status_code == 409

    release.set()
    t.join(timeout=3.0)
    assert result_holder["status"] == 200
    assert "alice-done" in result_holder["body"]


def test_allow_bash_toggle_cannot_override_disabled_tool_policy(signed_in_group_app):
    from src.agent_runtime.authority import ToolPolicy

    captured_tickets: list[str] = []
    app, _ = signed_in_group_app

    class _CaptureClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        def stream(self, method, url, data=None, headers=None):
            captured_tickets.append((headers or {}).get(AUTHORITY_TICKET_HEADER, ""))

            class _Ctx:
                status_code = 200

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *args):
                    return None

                async def aiter_lines(self):
                    yield 'data: {"type": "done", "content": "ok"}'

            return _Ctx()

    app.include_router(setup_group_routes())
    client = TestClient(app)

    # Intercept ticket issuance to inspect what the delegated request produces under a disabled policy.
    issued: list[str] = []
    real_issue = issue_delegated_authority_ticket

    def _spy_issue(authority, *, target_session_id, ttl_seconds=60.0):
        tok = real_issue(authority, target_session_id=target_session_id, ttl_seconds=ttl_seconds)
        issued.append(tok)
        # Immediately verify consuming with bash disabled keeps bash denied.
        policy = ToolPolicy(disabled_tools=frozenset({"bash"}))
        auth = request_authority_for_http(
            _internal_req(ticket=tok),
            "run bash",
            owner="alice",
            session_id=target_session_id,
            policy=policy,
        )
        assert "bash" in auth.denied
        # Re-issue a fresh ticket for the stream cleanup path.
        return real_issue(authority, target_session_id=target_session_id, ttl_seconds=ttl_seconds)

    with (
        patch("routes.group_routes.httpx.AsyncClient", _CaptureClient),
        patch("routes.group_routes.issue_delegated_authority_ticket", _spy_issue),
        patch("routes.chat_routes._resolve_request_workspace", return_value=("", "")),
        patch("src.agent_runtime.authority._owner_created", return_value=100.0),
    ):
        r = client.post(
            "/api/group/turns",
            json={
                "participants": [{"participant_id": "p0", "session_id": "s0"}],
                "message": "run bash ls",
                "allow_bash": True,
            },
        )
    assert r.status_code == 200
    assert len(issued) == 1
    assert len(captured_tickets) == 1


def test_direct_approval_api_rejects_forged_replayed_and_cross_user_ids():
    from src.tool_approvals import ToolApprovalStore
    from src.tool_capabilities import capabilities_for_action
    import tempfile

    store = ToolApprovalStore()
    with tempfile.TemporaryDirectory() as tmpdir:
        origin = RequestAuthority(
            request_id="req-apr",
            owner="alice",
            session_id="s-alice",
            workspace="",
            grants=(OperationGrant("bash"),),
            owner_created=100.0,
        )
        pending = store.create(
            owner="alice",
            session_id="s-alice",
            origin_run_id="run-1",
            tool_name="bash",
            content="echo hi",
            workspace=tmpdir,
            document_id=None,
            document_version=None,
            document_digest=None,
            external_untrusted_context_seen=False,
            selected_tools={"bash"},
            continuation_query="echo hi",
            capabilities=capabilities_for_action("bash", "echo hi"),
            request_text="echo hi",
            request_authority=origin,
        )
        # Forged / unknown approval id.
        assert (
            store.consume("forged-id", owner="alice", session_id="s-alice", decision="approve")
            is None
        )
        # Cross-user approval attempt.
        assert (
            store.consume(pending.approval_id, owner="bob", session_id="s-alice", decision="approve")
            is None
        )
        # Cross-session approval attempt.
        assert (
            store.consume(pending.approval_id, owner="alice", session_id="s-other", decision="approve")
            is None
        )
        # First legitimate consume succeeds once; replay fails closed.
        first = store.consume(pending.approval_id, owner="alice", session_id="s-alice", decision="approve")
        assert first is not None
        replay = store.consume(pending.approval_id, owner="alice", session_id="s-alice", decision="approve")
        assert replay is None


@pytest.mark.asyncio
async def test_group_turn_stops_detached_run_only_on_explicit_cancel(group_accounts):
    """stop_agent_run fires on explicit POST /cancel, NEVER on [DONE] or subscriber disconnect."""
    from routes.group_routes import GroupParticipantIn, GroupTurnCreate

    stopped: list[tuple[str, str]] = []

    def _spy_stop(session_id: str, expected_run_id: str | None = None) -> bool:
        stopped.append((session_id, str(expected_run_id or "")))
        return True

    class _DoneStream:
        status_code = 200
        headers = {"x-odysseus-run-id": "run-done-1"}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def aiter_lines(self):
            yield 'data: {"delta": "ok"}'
            yield "data: [DONE]"

    class _CancelStream:
        status_code = 200
        headers = {"x-odysseus-run-id": "run-cancel-1"}

        def __init__(self, entered: asyncio.Event):
            self._entered = entered

        async def __aenter__(self):
            self._entered.set()
            return self

        async def __aexit__(self, *args):
            return None

        async def aiter_lines(self):
            await asyncio.Event().wait()
            yield ""

    entered = asyncio.Event()
    mode = {"stream": "done"}

    class _Client:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        def stream(self, *args, **kwargs):
            if mode["stream"] == "done":
                return _DoneStream()
            return _CancelStream(entered)

    router = setup_group_routes()
    endpoint = next(r.endpoint for r in router.routes if getattr(r, "path", None) == "/api/group/turns")
    cancel_ep = next(
        r.endpoint for r in router.routes if getattr(r, "path", None) == "/api/group/turns/{turn_id}/cancel"
    )
    resume_ep = next(
        r.endpoint for r in router.routes if getattr(r, "path", None) == "/api/group/turns/{turn_id}/resume"
    )
    req_obj = SimpleNamespace(
        headers={},
        client=SimpleNamespace(host="127.0.0.1"),
        state=SimpleNamespace(current_user="alice", owner_created=group_accounts["alice"]),
    )

    with (
        patch("routes.group_routes.httpx.AsyncClient", _Client),
        patch("routes.group_routes.stop_agent_run", _spy_stop),
        patch("src.agent_runtime.authority._owner_created", return_value=100.0),
    ):
        # 1. Normal completion must NOT call stop_agent_run.
        resp_done = await endpoint(
            req=GroupTurnCreate(
                participants=[GroupParticipantIn(participant_id="p0", session_id="s-done")],
                message="hi",
                turn_id="grp-done-test",
            ),
            request=req_obj,
        )
        _ = [frame async for frame in resp_done.body_iterator]
        assert stopped == []

        # 2. Explicit POST /cancel MUST call stop_agent_run with the exact run id.
        mode["stream"] = "cancel"
        resp_cancel = await endpoint(
            req=GroupTurnCreate(
                participants=[GroupParticipantIn(participant_id="p0", session_id="s-cancel")],
                message="hi",
                turn_id="grp-cancel-test",
            ),
            request=req_obj,
        )
        it = resp_cancel.body_iterator
        _ = await it.__anext__()
        await asyncio.wait_for(entered.wait(), timeout=5)
        await cancel_ep(request=req_obj, turn_id="grp-cancel-test")
        _ = [frame async for frame in it]
        assert ("s-cancel", "run-cancel-1") in stopped

        # 3. Subscriber disconnect (aclose) must NOT call stop_agent_run; execution stays running
        #    with zero subscribers until explicit POST /cancel terminates it.
        stopped.clear()
        entered.clear()
        resp_disc = await endpoint(
            req=GroupTurnCreate(
                participants=[GroupParticipantIn(participant_id="p0", session_id="s-disc")],
                message="hi",
                turn_id="grp-disc-test",
            ),
            request=req_obj,
        )
        it2 = resp_disc.body_iterator
        _ = await it2.__anext__()
        await asyncio.wait_for(entered.wait(), timeout=5)
        await it2.aclose()
        assert stopped == []
        snap_running = await resume_ep(request=req_obj, turn_id="grp-disc-test", last_event_id=0)
        assert snap_running["status"] == "running"
        assert snap_running["finished"] is False

        # Only explicit authorized cancel stops the detached run.
        await cancel_ep(request=req_obj, turn_id="grp-disc-test")
        assert ("s-disc", "run-cancel-1") in stopped
        # Yield loop ticks so cancel_task -> line_task.cancel() -> finally finishes.
        snap_cancelled = None
        for _ in range(20):
            await asyncio.sleep(0)
            snap_cancelled = await resume_ep(request=req_obj, turn_id="grp-disc-test", last_event_id=0)
            if snap_cancelled["finished"]:
                break
        assert snap_cancelled is not None
        assert snap_cancelled["status"] == "cancelled"
        assert snap_cancelled["finished"] is True



def test_group_turn_rejects_invalid_workspace():
    app = FastAPI()

    @app.middleware("http")
    async def _attach_user(request, call_next):
        request.state.current_user = "alice"
        return await call_next(request)

    app.include_router(setup_group_routes())
    client = TestClient(app)
    r = client.post(
        "/api/group/turns",
        json={
            "participants": [{"participant_id": "p0", "session_id": "s0"}],
            "message": "hi",
            "workspace": "bad\x00path",
        },
    )
    assert r.status_code == 400


def test_full_event_queue_early_disconnect_does_not_block_execution(monkeypatch):
    """Slow subscriber with full queue is evicted without blocking execution or deadlocking aclose().

    Uses subprocess.run(timeout=5.0) instead of asyncio.wait_for() so the observer
    cannot mask a deadlock by injecting a second cancellation.
    """
    import subprocess
    import sys

    monkeypatch.setenv("AUTH_ENABLED", "false")
    sub_script = """
import asyncio
from types import SimpleNamespace
from unittest.mock import patch
import routes.group_routes as gr
from src.agent_runtime.authority import count_delegated_authority_tickets

async def main():
    q_filled = asyncio.Event()
    round_done = asyncio.Event()
    total_events = gr._EVENT_QUEUE_MAXSIZE + 64

    async def _flood_round(**_kwargs):
        for i in range(total_events):
            if i == gr._EVENT_QUEUE_MAXSIZE + 1:
                q_filled.set()
            yield {"event": "flood", "index": i}
        yield {"event": "round_completed", "turn_id": "grp-fullq", "completed_count": 1, "failed_count": 0}
        round_done.set()

    router = gr.setup_group_routes()
    endpoint = next(
        r.endpoint for r in router.routes if getattr(r, "path", None) == "/api/group/turns"
    )
    resume_ep = next(
        r.endpoint for r in router.routes if getattr(r, "path", None) == "/api/group/turns/{turn_id}/resume"
    )
    req_obj = SimpleNamespace(
        headers={},
        client=SimpleNamespace(host="127.0.0.1"),
        state=SimpleNamespace(current_user="alice"),
    )
    payload = gr.GroupTurnCreate(
        participants=[gr.GroupParticipantIn(participant_id="p0", session_id="s0")],
        message="flood test",
        turn_id="grp-fullq",
    )
    with (
        patch("routes.group_routes.run_group_round", _flood_round),
    ):
        resp = await endpoint(req=payload, request=req_obj)
        it = resp.body_iterator
        first = await it.__anext__()
        assert "data: " in first
        await q_filled.wait()
        # No asyncio.wait_for(): external process watchdog detects any stall.
        await it.aclose()
        await round_done.wait()
        # Yield to let _run_execution finally revoke tickets and mark completed.
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    snap = await resume_ep(request=req_obj, turn_id="grp-fullq", last_event_id=0)
    assert snap["status"] == "completed"
    assert snap["finished"] is True
    assert any(ev["data"].get("event") == "round_completed" for ev in snap["events"])
    assert count_delegated_authority_tickets() == 0

    print("OK_EXECUTION_COMPLETED_CLEANLY")

asyncio.run(main())
"""
    res = subprocess.run(
        [sys.executable, "-c", sub_script],
        capture_output=True,
        text=True,
        timeout=5.0,
        check=False,
    )
    assert res.returncode == 0, f"stdout={res.stdout!r} stderr={res.stderr!r}"
    assert "OK_EXECUTION_COMPLETED_CLEANLY" in res.stdout


def test_explicit_cancel_during_stalled_upstream_cleans_up_tasks_and_resources(monkeypatch):
    """Subscriber disconnect leaves stalled execution alive; explicit /cancel cleans up all tasks and tickets.

    Uses an isolated subprocess with an external watchdog so any hang during
    cancellation cleanup cannot be masked by a second cancellation.
    """
    import subprocess
    import sys

    monkeypatch.setenv("AUTH_ENABLED", "false")
    sub_script = """
import asyncio
from types import SimpleNamespace
from unittest.mock import patch
from routes.group_routes import GroupParticipantIn, GroupTurnCreate, setup_group_routes
from src.agent_runtime.authority import count_delegated_authority_tickets

async def main():
    stream_entered = asyncio.Event()
    reader_stalled = asyncio.Event()
    stream_closed = False
    reader_cancelled = False
    call_count = 0
    stalled_execution = None

    class _StalledStream:
        status_code = 200

        async def __aenter__(self):
            stream_entered.set()
            return self

        async def __aexit__(self, *args):
            nonlocal stream_closed
            stream_closed = True
            return None

        async def aiter_lines(self):
            nonlocal reader_cancelled
            reader_stalled.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                reader_cancelled = True
                raise
            yield ""

    class _ImmediateStream:
        status_code = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def aiter_lines(self):
            yield 'data: {"type": "done", "content": "reused"}'

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        def stream(self, method, url, data=None, headers=None):
            nonlocal call_count, stalled_execution
            call_count += 1
            if call_count == 1:
                stalled_execution = asyncio.current_task()
                return _StalledStream()
            return _ImmediateStream()

    router = setup_group_routes()
    endpoint = next(
        r.endpoint for r in router.routes if getattr(r, "path", None) == "/api/group/turns"
    )
    cancel_ep = next(
        r.endpoint for r in router.routes if getattr(r, "path", None) == "/api/group/turns/{turn_id}/cancel"
    )
    req_obj = SimpleNamespace(
        headers={},
        client=SimpleNamespace(host="127.0.0.1"),
        state=SimpleNamespace(current_user="alice"),
    )
    payload = GroupTurnCreate(
        participants=[GroupParticipantIn(participant_id="p0", session_id="s0")],
        message="stalled upstream test",
        turn_id="grp-explicit-cancel",
    )

    with (
        patch("routes.group_routes.httpx.AsyncClient", _FakeClient),
    ):
        resp = await endpoint(req=payload, request=req_obj)
        it = resp.body_iterator
        first = await it.__anext__()
        assert "data: " in first
        await stream_entered.wait()
        await reader_stalled.wait()
        # Subscriber disconnect MUST leave server-owned execution & ticket alive.
        await it.aclose()
        assert reader_cancelled is False
        assert stream_closed is False
        assert count_delegated_authority_tickets() == 1

        # Explicit authorized cancel terminates execution and cleans up all tasks & tickets.
        await cancel_ep(request=req_obj, turn_id="grp-explicit-cancel")
        assert stalled_execution is not None
        # Await the producer's durable cleanup. The subprocess watchdog still
        # fails if cancellation leaves the producer stuck.
        await stalled_execution

    assert reader_cancelled is True
    assert stream_closed is True
    leftover = [
        t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()
    ]
    assert leftover == []
    assert count_delegated_authority_tickets() == 0

    # A retry replays the cancelled turn. A new turn ID admits new work.
    with (
        patch("routes.group_routes.httpx.AsyncClient", _FakeClient),
    ):
        resp2 = await endpoint(req=payload, request=req_obj)
        it2 = resp2.body_iterator
        frames = [frame async for frame in it2]
        assert any("round_cancelled" in f for f in frames), frames
        assert call_count == 1
        fresh = await endpoint(
            req=payload.model_copy(update={"turn_id": "grp-after-cancel"}), request=req_obj,
        )
        frames = [frame async for frame in fresh.body_iterator]
        assert any("round_completed" in f for f in frames), frames
        assert call_count == 2

    assert count_delegated_authority_tickets() == 0

    print("OK_EXPLICIT_CANCEL_CLEAN")

asyncio.run(main())
"""
    res = subprocess.run(
        [sys.executable, "-c", sub_script],
        capture_output=True,
        text=True,
        timeout=5.0,
        check=False,
    )
    assert res.returncode == 0, f"stdout={res.stdout!r} stderr={res.stderr!r}"
    assert "OK_EXPLICIT_CANCEL_CLEAN" in res.stdout


@pytest.mark.asyncio
async def test_group_turn_resume_stream_and_pending_approval_recovery(group_accounts):
    """Owner reconnects via /resume and /stream to recover missed events & live pending approvals; other user gets 404."""
    import tempfile
    from fastapi import HTTPException
    from routes.group_routes import GroupParticipantIn, GroupTurnCreate
    from src.tool_approvals import ToolApprovalStore
    from src.tool_capabilities import capabilities_for_action

    store = ToolApprovalStore()
    with tempfile.TemporaryDirectory() as tmpdir:
        origin = RequestAuthority(
            request_id="req-rec",
            owner="alice",
            session_id="s-rec",
            workspace="",
            grants=(OperationGrant("bash"),),
            owner_created=100.0,
        )
        pending = store.create(
            owner="alice",
            session_id="s-rec",
            origin_run_id="run-rec",
            tool_name="bash",
            content="echo ok",
            workspace=tmpdir,
            document_id=None,
            document_version=None,
            document_digest=None,
            external_untrusted_context_seen=False,
            selected_tools={"bash"},
            continuation_query="echo ok",
            capabilities=capabilities_for_action("bash", "echo ok"),
            request_text="echo ok",
            request_authority=origin,
        )

        async def _round_with_approval(**_kwargs):
            yield {"event": "round_started", "turn_id": "grp-rec"}
            yield {
                "event": "approval_required",
                "turn_id": "grp-rec",
                "participant_id": "p0",
                "session_id": "s-rec",
                "approval_id": pending.approval_id,
                "tool": "bash",
                "reason": "confirm",
            }
            yield {"event": "round_completed", "turn_id": "grp-rec", "completed_count": 1, "failed_count": 0}

        router = setup_group_routes()
        endpoint = next(r.endpoint for r in router.routes if getattr(r, "path", None) == "/api/group/turns")
        resume_ep = next(
            r.endpoint for r in router.routes if getattr(r, "path", None) == "/api/group/turns/{turn_id}/resume"
        )
        stream_ep = next(
            r.endpoint for r in router.routes if getattr(r, "path", None) == "/api/group/turns/{turn_id}/stream"
        )
        alice = SimpleNamespace(
            headers={},
            client=SimpleNamespace(host="127.0.0.1"),
            state=SimpleNamespace(current_user="alice", owner_created=group_accounts["alice"]),
        )
        bob = SimpleNamespace(
            headers={},
            client=SimpleNamespace(host="127.0.0.1"),
            state=SimpleNamespace(current_user="bob", owner_created=group_accounts["bob"]),
        )

        with (
            patch("routes.group_routes.run_group_round", _round_with_approval),
            patch("src.agent_runtime.authority._owner_created", return_value=100.0),
            patch("src.tool_approvals.tool_approval_store", store),
        ):
            resp = await endpoint(
                req=GroupTurnCreate(
                    participants=[GroupParticipantIn(participant_id="p0", session_id="s-rec")],
                    message="run bash",
                    turn_id="grp-rec",
                ),
                request=alice,
            )
            # Consume only the first event, then disconnect.
            it = resp.body_iterator
            first_frame = await it.__anext__()
            assert "id: 1\n" in first_frame
            await it.aclose()
            # Bob cannot inspect or stream Alice's turn.
            with pytest.raises(HTTPException) as exc_r:
                await resume_ep(request=bob, turn_id="grp-rec", last_event_id=0)
            assert exc_r.value.status_code == 404
            with pytest.raises(HTTPException) as exc_s:
                await stream_ep(request=bob, turn_id="grp-rec", last_event_id=0)
            assert exc_s.value.status_code == 404

            # Reattach until the durable stream ends, honoring Last-Event-ID.
            alice_cursor = SimpleNamespace(
                headers={"last-event-id": "1"},
                client=SimpleNamespace(host="127.0.0.1"),
                state=SimpleNamespace(current_user="alice", owner_created=group_accounts["alice"]),
            )
            s_resp = await stream_ep(request=alice_cursor, turn_id="grp-rec", last_event_id=0)
            frames = [f async for f in s_resp.body_iterator]
            assert len(frames) == 2
            assert frames[0].startswith("id: 2\n")
            assert frames[1].startswith("id: 3\n")

            # The snapshot now includes both missed events and the live approval.
            snap = await resume_ep(request=alice, turn_id="grp-rec", last_event_id=1)
            assert snap["status"] == "completed"
            assert snap["finished"] is True
            assert [ev["data"]["event"] for ev in snap["events"]] == [
                "approval_required",
                "round_completed",
            ]
            assert [a["approval_id"] for a in snap["pending_approvals"]] == [pending.approval_id]

            # Once resolved via deny, consume returns None and peek() is empty.
            assert store.consume(pending.approval_id, owner="alice", session_id="s-rec", decision="deny") is None
            assert store.peek(pending.approval_id) is None
            snap_after = await resume_ep(request=alice, turn_id="grp-rec", last_event_id=3)
            assert snap_after["events"] == []
            assert snap_after["pending_approvals"] == []











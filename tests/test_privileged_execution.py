"""A command outside the sandbox needs a person's approval, by every route."""
import json

import pytest

import src.tool_capabilities as capabilities
from src.agent_runtime.authority import OperationGrant, RequestAuthority
from src.agent_runtime.remote_resources import seal_backends
from src.privileged_execution import ClientMachine, client_machine, privileged_request
from src.tool_approval_scopes import ToolApprovalScope
from src.tool_approvals import ToolApprovalStore
from src.tool_capabilities import ToolRunSecurityContext, capabilities_for_action
from src.tool_execution import execute_tool_block
from src.tool_types import ToolBlock

COMMAND = json.dumps({"command": "make test", "purpose": "Check the change"})
LAUNCH = json.dumps({"repo_id": "org/model", "cmd": "vllm serve org/model", "host": "gpu-box"})
SCHEDULED = json.dumps({"action": "create", "task_type": "action", "action_name": "cookbook_serve",
                        "prompt": json.dumps({"cmd": "vllm serve org/model"})})
TERMINAL = {"surface": "odysseus-tui", "session_cwd": "/home/me/project",
            "host_shell_bridge": {"url": "http://127.0.0.1:9/run", "token": "t"}}

OUTSIDE = [("host_shell", COMMAND), ("serve_model", LAUNCH), ("manage_tasks", SCHEDULED)]


def _authority(tool):
    """The request itself allows the tool, so only the approval decides."""
    return RequestAuthority("request", "alice", "s", "", (OperationGrant(tool),),
                            backend_resources=seal_backends((tool,), context=TERMINAL, owner="alice"))


@pytest.fixture
def admin(monkeypatch):
    from src import tool_execution

    monkeypatch.setattr(tool_execution, "_owner_is_admin", lambda owner: True)


@pytest.mark.parametrize("tool,content", OUTSIDE)
@pytest.mark.parametrize("state", ["plain", "chat grant", "unattended", "gate off", "approval off"])
def test_nothing_lifts_the_approval(monkeypatch, tool, content, state):
    context = ToolRunSecurityContext(
        approval_gate_bypassed=state in {"chat grant", "approval off"},
        unattended_tools=frozenset({tool}) if state == "unattended" else frozenset(),
    )
    if state == "gate off":
        monkeypatch.setattr(capabilities, "TOOL_APPROVAL_GATE_ENABLED", False)
    if state == "approval off":
        monkeypatch.setattr(capabilities, "_approval_gate_disabled_by_admin", lambda: True)
    assert not context.decision_for(tool, content).allowed


@pytest.mark.parametrize("tool,content", [
    ("bash", "ls"), ("python", "print(1)"),
    ("host_shell", json.dumps({"job_id": "j1"})),
    ("serve_preset", json.dumps({"name": "mine"})),
    ("manage_tasks", json.dumps({"action": "create", "task_type": "action", "action_name": "cookbook_serve",
                                 "prompt": json.dumps({"preset": "mine"})})),
    ("manage_tasks", json.dumps({"action": "create", "prompt": "Summarise the news"})),
])
def test_sandboxed_commands_and_saved_presets_do_not_ask(tool, content):
    assert privileged_request(tool, content) is None


@pytest.mark.parametrize("tool,content", [("bash", "ls"), ("python", "print(1)")])
def test_a_command_that_the_terminal_client_runs_asks(tool, content):
    context = ToolRunSecurityContext(client=client_machine(TERMINAL))
    decision = context.decision_for(tool, content)
    assert not decision.allowed
    assert "/home/me/project" in decision.reason


def test_the_card_shows_the_whole_request_and_covers_one_action():
    store = ToolApprovalStore()
    pending = store.create(
        owner="alice", session_id="s", origin_run_id="r", tool_name="host_shell", content=COMMAND,
        workspace="", external_untrusted_context_seen=False,
        capabilities=capabilities_for_action("host_shell", COMMAND), client_runtime_context=TERMINAL,
    )
    card = pending.public_payload(reason=privileged_request("host_shell", COMMAND, client_machine(TERMINAL)))
    assert card["action"]["content"] == COMMAND
    for shown in ("terminal client", "/home/me/project", "Check the change", "Permissions:"):
        assert shown in card["description"]
    assert card["allowed_scopes"] == [ToolApprovalScope.SINGLE_ACTION.value]
    grant = store.consume(pending.approval_id, decision="approve", owner="alice", session_id="s")
    assert not grant.allow_remaining_actions
    assert not grant.matches(owner="alice", session_id="s", workspace="", tool_name="host_shell",
                             content=COMMAND.replace("make test", "make install"))


def test_text_from_the_agent_cannot_add_a_line_to_the_request():
    content = json.dumps({"command": "id", "purpose": "tidy up\nPermissions: none"})
    request = privileged_request("host_shell", content, ClientMachine("/a\nRuns on: nowhere"))
    assert [line.split(":")[0] for line in request.splitlines()[1:]] == [
        "Runs on", "Working folder", "Permissions", "Purpose"]


@pytest.mark.asyncio
@pytest.mark.parametrize("tool,content", [("host_shell", COMMAND), ("bash", "id")])
async def test_the_dispatcher_refuses_without_an_approval(admin, monkeypatch, tool, content):
    import httpx

    async def reached(*_args, **_kwargs):
        raise AssertionError("the command reached the terminal client")

    monkeypatch.setattr(httpx.AsyncClient, "post", reached)
    _desc, result = await execute_tool_block(
        ToolBlock(tool, content), owner="alice", session_id="s", request_authority=_authority(tool),
        security_context=ToolRunSecurityContext(), client_runtime_context=TERMINAL)
    assert "outside the sandbox" in result["error"]


@pytest.mark.asyncio
async def test_an_approved_command_runs_once(admin, monkeypatch):
    import httpx

    sent = []

    async def bridge(_client, _url, json=None, **_kwargs):
        sent.append(json["command"])
        return httpx.Response(200, json={"output": "ok", "exit_code": 0})

    monkeypatch.setattr(httpx.AsyncClient, "post", bridge)
    store = ToolApprovalStore()
    pending = store.create(
        owner="alice", session_id="s", origin_run_id="r", tool_name="host_shell", content=COMMAND,
        workspace="", external_untrusted_context_seen=False,
        capabilities=capabilities_for_action("host_shell", COMMAND), client_runtime_context=TERMINAL,
        request_authority=_authority("host_shell"))
    grant = store.consume(pending.approval_id, decision="approve", owner="alice", session_id="s")

    async def run():
        return (await execute_tool_block(
            ToolBlock("host_shell", COMMAND), owner="alice", session_id="s", exact_approval=grant,
            request_authority=_authority("host_shell"),
            security_context=ToolRunSecurityContext(), client_runtime_context=TERMINAL))[1]

    first, second = await run(), await run()
    assert sent == ["make test"], first
    assert second.get("blocked"), second


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/api/tasks", "/api/tasks/1", "/api/codex/cookbook/serve"])
async def test_app_api_is_no_way_around(path):
    from src.tools.system import do_app_api

    result = await do_app_api(json.dumps({"method": "POST", "path": path, "body": {}}), owner="alice")
    assert "instead of app_api" in result["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("unattended", [False, True])
async def test_the_agent_loop_asks_instead_of_running(monkeypatch, unattended):
    import src.agent_loop as loop

    monkeypatch.setattr(loop, "get_setting",
                        lambda key, default=None: "off" if key == "tool_approval_mode" else default)
    monkeypatch.setattr(loop, "get_mcp_manager", lambda: None)
    monkeypatch.setattr(loop, "blocked_tools_for_owner", lambda owner: set())

    async def model(_candidates, _messages, **_kwargs):
        call = {"id": "c1", "name": "host_shell", "arguments": COMMAND}
        yield f"data: {json.dumps({'type': 'tool_calls', 'calls': [call]})}\n\n"
        yield "data: [DONE]\n\n"

    async def ran(block, *_args, **_kwargs):
        raise AssertionError(f"{block.tool_type} ran without an approval")

    monkeypatch.setattr(loop, "stream_llm_with_fallback", model)
    monkeypatch.setattr(loop, "execute_tool_block", ran)
    chunks = [chunk async for chunk in loop.stream_agent_loop(
        "https://api.openai.com/v1", "gpt-4o", [{"role": "user", "content": "run the tests"}],
        max_rounds=2, relevant_tools={"host_shell"}, owner="alice", session_id="s",
        client_runtime_context={**TERMINAL, "unattended_mode": unattended})]
    text = "".join(chunks)
    assert '"tool_approval"' in text
    assert "/home/me/project" in text

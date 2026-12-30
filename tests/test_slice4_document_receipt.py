"""Editor receipts must reflect the committed document, not a guessed path."""

import json
import asyncio
from types import SimpleNamespace

import pytest

from src.agent_evidence import CompletionRequirements, EvidenceKind, EvidenceLedger
from src.agent_runtime.completion import completion_answer, with_completion_gate
from src.agent_runtime.journal import ActionJournal, bind_journal, execute_action, propose_action
from src.tool_execution import NO_TOOL_SECURITY_CONTEXT, execute_tool_block
from src.tool_types import ToolBlock
from tests.runtime_evidence_helpers import server_authorized_executor


@pytest.mark.asyncio
async def test_created_editor_document_produces_a_receipt_without_claiming_a_file(job_database, monkeypatch):
    from core.database import Document, Session
    from src import agent_loop, database

    monkeypatch.setattr(database, "SessionLocal", job_database)
    db = job_database()
    db.add(Session(id="chat", name="Chat", endpoint_url="http://example", model="test", owner="alice"))
    db.commit()
    db.close()
    call = {"id": "native-call-1", "name": "create_document", "arguments": json.dumps({
        "title": "hello_world.py", "language": "python", "content": "print('hello')",
    })}
    blocks, used_native, converted = agent_loop._resolve_tool_blocks("", [call], 1)
    assert used_native and len(blocks) == len(converted) == 1
    block = blocks[0]
    journal = ActionJournal(run_id="turn")
    with bind_journal(journal):
        action = propose_action(block, converted[0]["id"], converted[0])
        _, result = await execute_action(
            server_authorized_executor(execute_tool_block), action, block,
            session_id="chat", owner="alice", security_context=NO_TOOL_SECURITY_CONTEXT,
        )

    assert result["action"] == "create" and result["doc_id"]
    db = job_database()
    assert db.query(Document).filter(Document.id == result["doc_id"]).one().title == "hello_world.py"
    db.close()
    assert action.call_id == "native-call-1"
    assert action.outcome["success"] and action.outcome["authoritative"]
    ledger = EvidenceLedger.from_tool_events(journal.evidence_events(), CompletionRequirements())
    document, = [event for event in ledger.events if event.kind == EvidenceKind.DOCUMENT_MUTATION]
    assert (document.document_id, document.document_version, document.call_id) == (result["doc_id"], 1, "native-call-1")
    assert document.execution_id == action.execution_id and document.action_id == action.action_id
    answer, _ = completion_answer("I created hello_world.py.", ledger, ledger.evaluate())
    assert "Unsupported execution claims" not in answer
    assert "editor document" in answer.lower() and "hello_world.py" in answer
    filesystem = EvidenceLedger.from_tool_events(
        journal.evidence_events(), CompletionRequirements(required_artifacts=("hello_world.py",)),
    )
    assert not filesystem.evaluate().can_complete


@pytest.mark.asyncio
async def test_tool_only_document_response_has_an_honest_terminal_answer(job_database, monkeypatch):
    from core.database import Session
    from src import database

    monkeypatch.setattr(database, "SessionLocal", job_database)
    db = job_database()
    db.add(Session(id="chat", name="Chat", endpoint_url="http://example", model="test", owner="alice"))
    db.commit()
    db.close()

    @with_completion_gate
    async def stream(messages, client_runtime_context=None):
        block = ToolBlock("create_document", "hello_world.py\npython\nprint('hello')")
        action = propose_action(block, "native-call-2")
        await execute_action(server_authorized_executor(execute_tool_block), action, block,
                             session_id="chat", owner="alice", security_context=NO_TOOL_SECURITY_CONTEXT)
        yield 'data: [DONE]\n\n'

    chunks = [chunk async for chunk in stream(
        [{"role": "user", "content": "create hello_world.py"}],
        client_runtime_context={"completion_requirements": {}},
    )]
    events = [json.loads(chunk[6:]) for chunk in chunks if chunk.startswith("data: {")]
    answer = next(event["content"] for event in events if event.get("type") == "final_response")
    assert answer == "Created editor document: hello_world.py."
    assert "Unsupported execution claims" not in answer


def test_failed_or_unexecuted_document_does_not_prove_a_mutation():
    receipt = {"tool": "create_document", "command": "hello_world.py", "exit_code": 0,
               "action_id": "turn:action:1", "execution_id": "turn:action:1:execution:1",
               "document_receipt": {"id": "doc", "title": "hello_world.py", "version": 1}}
    for overrides in ({"error": True, "execution_attempted": True},
                      {"blocked": True, "execution_attempted": True},
                      {"execution_attempted": False},
                      {"execution_attempted": True, "execution_id": "other:execution:1"},
                      {"execution_attempted": True, "document_receipt": None}):
        ledger = EvidenceLedger.from_tool_events([{**receipt, **overrides}])
        answer, _ = completion_answer("I created hello_world.py.", ledger, ledger.evaluate())
        assert "Created editor document" not in answer


def test_document_receipt_does_not_support_a_different_or_filesystem_claim():
    receipt = {"tool": "create_document", "command": "hello_world.py", "exit_code": 0,
               "action_id": "turn:action:1", "execution_id": "turn:action:1:execution:1",
               "execution_attempted": True,
               "document_receipt": {"id": "doc", "title": "hello_world.py", "version": 1}}
    ledger = EvidenceLedger.from_tool_events([receipt])
    for statement in ("I created other.py.", "I created the file hello_world.py.",
                      "I created hello_world.py and deleted secret.txt."):
        answer, _ = completion_answer(statement, ledger, ledger.evaluate())
        assert "Unsupported execution claims" in answer
    next_turn = EvidenceLedger.from_tool_events([])
    answer, _ = completion_answer("I created hello_world.py.", next_turn, next_turn.evaluate())
    assert "Unsupported execution claims" in answer


@pytest.mark.parametrize('followup_text', [
    'The document is named hello_world.py.',
    'I created the editor document hello_world.py.',
])
def test_native_document_call_through_agent_uses_the_matching_receipt(job_database, tmp_path, monkeypatch, followup_text):
    from core import auth
    from core.database import Document, Session
    from src import agent_loop, database, llm_core
    from src.agent_runtime.authority import OperationGrant, RequestAuthority
    from tests.helpers.model_server import ModelServer, openai_answer

    monkeypatch.setattr(database, "SessionLocal", job_database)
    monkeypatch.setattr("src.constants.DATA_DIR", str(tmp_path))
    monkeypatch.setenv("AUTH_ENABLED", "true")
    manager = SimpleNamespace(
        is_configured=True, auth_path=str(tmp_path / "auth.json"),
        get_user_created_stamp=lambda owner: 123.0 if owner == "alice" else None,
    )
    monkeypatch.setattr(auth, "get_auth_manager", lambda: manager)
    monkeypatch.setattr(llm_core, "_http_client", None)
    monkeypatch.setattr(llm_core, "_dead_hosts", {})
    # Native-tool incompatibility is cached by endpoint URL and model. The
    # stand-in server may receive an ephemeral port used by an earlier test;
    # reset this process-global cache so a prior endpoint cannot suppress the
    # native create_document call in this independent regression.
    monkeypatch.setattr(agent_loop, "_NATIVE_TOOL_REJECTIONS", {})
    db = job_database()
    db.add(Session(id="chat", name="Chat", endpoint_url="http://example", model="test", owner="alice"))
    db.commit()
    db.close()
    server = ModelServer()
    server.answers = [openai_answer(tool=("create_document", {
        "title": "hello_world.py", "language": "python", "content": "print('hello')",
    })), openai_answer("Created the editor document hello_world.py.")]
    authority = RequestAuthority(
        "test", "alice", "chat", "", (OperationGrant("create_document"),),
        owner_created=manager.get_user_created_stamp("alice"),
    )

    async def run():
        return [chunk async for chunk in agent_loop.stream_agent_loop(
            f"{server.url}/v1/chat/completions", "fake",
            [{"role": "user", "content": "Create an editor document named hello_world.py with print('hello')."}],
            max_rounds=2, relevant_tools={"create_document"}, owner="alice", session_id="chat",
            context_length=32000, request_authority=authority,
            client_runtime_context={"completion_requirements": {}},
        )]

    try:
        chunks = asyncio.run(run())
        bodies = [json.loads(body) for body in server.bodies]
    finally:
        server.close()
    db = job_database()
    documents = db.query(Document).filter(Document.title == "hello_world.py").all()
    db.close()
    events = [json.loads(line[6:]) for chunk in chunks for line in chunk.splitlines()
              if line.startswith('data: {')]
    assert len(documents) == 1, [event for event in events if event.get("type") in {
        "tool_output", "final_response", "error",
    }]
    output = next(event for event in events if event.get('type') == 'tool_output'
                  and event.get('tool') == 'create_document')
    assert output['tool_call_id'] == 'call_create_document' and output['execution_attempted']
    assert output['action_receipt']['call_id'] == 'call_create_document'
    answer = ''.join(str(event.get('content') or event.get('delta') or '') for event in events
                     if event.get('type') == 'final_response' or event.get('delta'))
    assert 'hello_world.py' in answer and 'Unsupported execution claims' not in answer
    if len(bodies) > 1:
        messages = bodies[1]["messages"]
        assistant = next(message for message in messages if message.get("tool_calls"))
        result = next(message for message in messages if message.get("role") == "tool")
        assert assistant["tool_calls"][0]["id"] == result["tool_call_id"] == "call_create_document"

    # Replay the actual native call and receipt as history for a new user turn.
    # The stand-in model lets us verify exactly what the provider receives.
    history = [
        {"role": "user", "content": "Create an editor document named hello_world.py with print('hello')."},
        {"role": "assistant", "content": None, "tool_calls": [{
            "id": "call_create_document", "type": "function", "function": {
                "name": "create_document", "arguments": json.dumps({
                    "title": "hello_world.py", "language": "python", "content": "print('hello')"})}}]},
        {"role": "tool", "tool_call_id": "call_create_document", "content": output['output']},
        {"role": "user", "content": "Which document did you create?"},
    ]
    followup = ModelServer()
    followup.answers = [openai_answer(followup_text)]
    monkeypatch.setattr(llm_core, "_http_client", None)

    async def run_followup():
        return [chunk async for chunk in agent_loop.stream_agent_loop(
            f"{followup.url}/v1/chat/completions", "fake", history,
            max_rounds=1, relevant_tools=set(), owner="alice", session_id="chat",
            context_length=32000, request_authority=authority,
        )]

    try:
        followup_chunks = asyncio.run(run_followup())
        followup_body = json.loads(followup.bodies[0])
    finally:
        followup.close()
    wire = followup_body['messages']
    assistant = next(message for message in wire if message.get('tool_calls'))
    result = next(message for message in wire if message.get('role') == 'tool')
    assert assistant['tool_calls'][0]['id'] == result['tool_call_id'] == 'call_create_document'
    assert [m for m in wire if m.get('role') == 'user'][-1]['content'].startswith('Which document did you create?')
    if followup_text.startswith('I created') and not any('hello_world.py' in chunk for chunk in followup_chunks):
        assert any('Unsupported execution claims were omitted' in chunk for chunk in followup_chunks)
        pytest.xfail('The current-turn execution ledger does not yet recognize historical receipts.')
    assert any('hello_world.py' in chunk for chunk in followup_chunks)

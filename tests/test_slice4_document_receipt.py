"""Editor receipts must reflect the committed document, not a guessed path."""

import json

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

import json
from pathlib import Path

from src.agent_evidence import (
    EvidenceKind,
    EvidenceLedger,
    requirements_from_runtime_context,
)
from src.agent_runtime.completion import completion_answer
from src.llm_core import _sanitize_llm_messages
from src.prompt_security import UNTRUSTED_CONTEXT_POLICY


FIXTURES = Path(__file__).parent / "fixtures" / "c1"


def _load(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _provider_messages(messages):
    cleaned = _sanitize_llm_messages(messages)
    system_parts = []
    non_system = []
    for message in cleaned:
        if message.get("role") == "system":
            system_parts.append(message.get("content") or "")
        else:
            non_system.append(message)
    if system_parts:
        return [{"role": "system", "content": "\n\n".join(system_parts)}] + non_system
    return non_system


def test_native_document_only_turn_reproduces_unsupported_execution_claim():
    fixture = _load("native_tool_only_create_document.json")
    requirements = requirements_from_runtime_context(
        fixture["client_runtime_context"],
        instruction=fixture["instruction"],
    )
    assert list(requirements.required_artifacts) == fixture["expected_current"]["token"]["required_artifacts"]
    assert requirements.verifier_required == fixture["expected_current"]["token"]["verifier_required"]
    assert requirements.executable_verifier_available == fixture["expected_current"]["token"]["executable_verifier_available"]
    assert list(requirements.verifier_commands) == fixture["expected_current"]["token"]["verifier_commands"]

    ledger = EvidenceLedger.from_tool_events([fixture["tool_receipt"]], requirements)
    assert not [event for event in ledger.events if event.kind == EvidenceKind.ARTIFACT_MUTATION]

    decision = ledger.evaluate()
    expected_decision = fixture["expected_current"]["decision"]
    assert decision.status.value == expected_decision["status"]
    assert decision.can_complete is expected_decision["can_complete"]
    assert decision.reason == expected_decision["reason"]
    assert list(decision.missing_artifacts) == expected_decision["missing_artifacts"]

    answer, reason = completion_answer(fixture["model_response"], ledger, decision)
    assert answer == fixture["expected_current"]["answer"]
    assert reason == fixture["expected_current"]["reason"]
    assert fixture["model_response"] not in fixture["expected_current"]["answer"]

    inferred = requirements_from_runtime_context(None, instruction=fixture["instruction"])
    assert list(inferred.required_artifacts) == ["hello_world.py"]
    inferred_ledger = EvidenceLedger.from_tool_events([fixture["tool_receipt"]], inferred)
    inferred_decision = inferred_ledger.evaluate()
    expected_inferred = fixture["expected_if_requirements_inferred"]
    assert inferred_decision.status.value == expected_inferred["decision"]["status"]
    assert inferred_decision.can_complete is expected_inferred["decision"]["can_complete"]
    assert inferred_decision.reason == expected_inferred["decision"]["reason"]
    assert list(inferred_decision.missing_artifacts) == expected_inferred["decision"]["missing_artifacts"]
    inferred_answer, _ = completion_answer(fixture["model_response"], inferred_ledger, inferred_decision)
    assert inferred_answer == expected_inferred["answer"]


def test_follow_up_context_reproduces_synthetic_separators_and_trailing_injection():
    fixture = _load("follow_up_context_provider_payload.json")
    assert UNTRUSTED_CONTEXT_POLICY in fixture["assembled_messages"][W@["content"]

    provider = _provider_messages(fixture["assembled_messages"])
    assert provider == fixture["provider_messages"]

    expected = fixture["expected_observed"]
    synthetic = [
        message for message in provider
        if message["role"] == "assistant"
    ]
    assert len(synthetic) == expected["synthetic_assistant_count"]
    assert all(message["content"] == expected["synthetic_assistant_content"] for message in synthetic)

    assert provider[-1]["role"] == expected["trailing_role"]
    assert f"Source: {expected['trailing_source']}" in provider[-1]["content"]

    first_user = provider[1]
    assert first_user["role"] == "user"
    assert first_user["content"].startswith("Which classifier was broken?\n\nUNTRUSTED SOURCE DATA\n")
    assert first_user["content"].count("Available skills:") == 1
    assert sum(message["content"].count("Available skills:") for message in provider if isinstance(message.get("content"), str)) == expected["duplicate_skill_inventory_messages"]

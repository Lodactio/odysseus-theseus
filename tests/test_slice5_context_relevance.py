"""Repeated assembly keeps one eligible catalog and preserves selected skills."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from services.memory.builtin_skills import install_builtin_skills
from services.memory.skills import SkillsManager
from src import agent_loop, constants, tool_index
from src.chat_processor import ChatProcessor
from src.llm_core import _sanitize_llm_messages


def test_agent_uses_one_catalog_and_keeps_explicit_skill(monkeypatch):
    manager = Mock()
    manager.index_for.return_value = [{"name": "parser", "description": "Check a parser"}]
    manager.load.return_value = [{"name": "parser", "source": "builtin", "procedure": ["Check parser output"]}]
    monkeypatch.setattr("services.memory.skills.SkillsManager", lambda _: manager)
    monkeypatch.setattr("routes.prefs_routes._load_for_user", lambda owner: {})
    monkeypatch.setattr(agent_loop, "get_builtin_overrides", lambda: {})
    monkeypatch.setattr(agent_loop, "get_setting", lambda key, default=None: default)
    monkeypatch.setattr(agent_loop, "_cached_base_prompt", None)
    monkeypatch.setattr(agent_loop, "_cached_base_prompt_key", None)
    preface, _, _ = ChatProcessor(None, None, skills_manager=manager).build_context_preface(
        "Check parser", None, owner="alice", agent_mode=True, use_memory=False, use_rag=False,
    )
    history = [*preface, {"role": "user", "content": "Check parser"}]
    original = deepcopy(history)
    result, _ = agent_loop._build_system_prompt(
        history, "test", None, None, owner="alice", relevant_tools={"manage_skills"},
        client_runtime_context={"active_skills": ["parser"]},
    )
    assert history == original
    catalogs = [m for m in result if (m.get("metadata") or {}).get("source") in {"skills", "available skills index"}
                and not (m.get("metadata") or {}).get("instructional_authority")]
    assert len(catalogs) == 1
    procedures = [m for m in result if (m.get("metadata") or {}).get("instructional_authority") == "scoped_skill_procedure"]
    assert len(procedures) == 1 and "Check parser output" in procedures[0]["content"]
    assert [m for m in result if m.get("role") == "user"] == [{"role": "user", "content": "Check parser"}]

    suppressed, _ = agent_loop._build_system_prompt(
        history, "test", None, None, owner="alice", relevant_tools={"manage_skills"}, suppress_skills=True,
    )
    assert not any((m.get("metadata") or {}).get("source") in {"skills", "available skills index"}
                   for m in suppressed)

    manager.index_for.side_effect = RuntimeError("catalog unavailable")
    fallback, _ = agent_loop._build_system_prompt(
        history, "test", None, None, owner="alice", relevant_tools={"manage_skills"},
    )
    assert any((m.get("metadata") or {}).get("source") == "available skills index" for m in fallback)


def test_router_respects_skill_suppression_without_mutating_history():
    history = [
        {"role": "server_context", "content": "catalog", "metadata": {"source": "available skills index"}},
        {"role": "user", "content": "Hello"},
    ]
    original = deepcopy(history)
    result, _ = agent_loop._build_system_prompt(
        history, "odysseus-qwen3.5-tools-pre-heretic", None, None, suppress_skills=True,
    )
    assert history == original
    assert not any((m.get("metadata") or {}).get("source") == "available skills index" for m in result)
    assert [m for m in result if m.get("role") == "user"] == [history[-1]]


@pytest.mark.parametrize(("request_text", "explicit", "expected_procedure"), [
    ("Hello", False, False),
    ("Create an editor document named hello_world.py with print('hello').", False, False),
    ("Which document did you create?", False, False),
    ("Which classifier was broken?", False, False),
    ("Extract the dates from this document.", False, True),
    ("Extract text from the attached image.", False, True),
    ("Which document did you create?", True, True),
])
def test_multimodal_procedure_matches_evidence_tasks(
    monkeypatch, tmp_path, request_text, explicit, expected_procedure,
):
    monkeypatch.setattr(constants, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(tool_index, "get_ready_tool_index", lambda: None)
    monkeypatch.setattr("routes.prefs_routes._load_for_user", lambda owner: {})
    monkeypatch.setattr(agent_loop, "get_setting", lambda key, default=None: default)
    monkeypatch.setattr(agent_loop, "_cached_base_prompt", None)
    monkeypatch.setattr(agent_loop, "_cached_base_prompt_key", None)
    manager = SkillsManager(str(tmp_path))
    install_builtin_skills(manager, [])
    document = SimpleNamespace(
        id="hello", title="hello_world.py", language="python", current_content="print('hello')",
    )
    preface, _, _ = ChatProcessor(None, None, skills_manager=manager).build_context_preface(
        request_text, None, owner="alice", agent_mode=True, use_memory=False, use_rag=False,
    )
    history = [*preface, {"role": "user", "content": request_text}]
    original = deepcopy(history)

    result, _ = agent_loop._build_system_prompt(
        history, "test", document, None, owner="alice", relevant_tools={"create_document", "manage_skills"},
        client_runtime_context={"active_skills": ["multimodal-evidence"]} if explicit else None,
    )

    assert history == original
    provider_user, = [message for message in _sanitize_llm_messages(result) if message["role"] == "user"]
    content = provider_user["content"]
    assert content.startswith(request_text + "\n\n<Server Injected")
    assert content.count("  * multimodal-evidence — ") == 1
    assert '<Server Injected source="active editor document">' in content
    assert "print('hello')" in content
    procedures = [message for message in result
                  if (message.get("metadata") or {}).get("instructional_authority") == "scoped_skill_procedure"]
    assert any("### multimodal-evidence" in message["content"] for message in procedures) is expected_procedure
    assert ("Use the format's native parser for exact text and numbers" in content) is expected_procedure

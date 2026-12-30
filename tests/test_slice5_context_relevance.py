"""Repeated assembly keeps one eligible catalog and preserves selected skills."""

import asyncio
from copy import deepcopy
import json
from unittest.mock import Mock

import pytest

from services.memory.builtin_skills import install_builtin_skills
from services.memory.skills import SkillsManager
from src import agent_loop
from src.chat_processor import ChatProcessor
from src.tools.system import do_manage_skills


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


def _setup_builtin_skills_env(tmp_path, monkeypatch, prefs):
    manager = SkillsManager(str(tmp_path))
    install_builtin_skills(manager, ["alice"])
    monkeypatch.setattr("src.constants.DATA_DIR", str(tmp_path))
    monkeypatch.setattr("routes.prefs_routes._load_for_user", lambda owner: dict(prefs))
    monkeypatch.setattr(agent_loop, "get_builtin_overrides", lambda: {})
    monkeypatch.setattr(agent_loop, "get_setting", lambda key, default=None: default)
    monkeypatch.setattr(agent_loop, "_cached_base_prompt", None)
    monkeypatch.setattr(agent_loop, "_cached_base_prompt_key", None)
    return manager


def _procedure_messages(messages):
    return [
        m for m in messages
        if (m.get("metadata") or {}).get("instructional_authority") == "scoped_skill_procedure"
    ]


def _catalog_messages(messages):
    return [
        m for m in messages
        if (m.get("metadata") or {}).get("source") in {"skills", "available skills index"}
        and not (m.get("metadata") or {}).get("instructional_authority")
    ]


@pytest.mark.parametrize("query", [
    "Hello",
    "Create an editor document named hello_world.py with print('hello').",
    "Which document did you create?",
    "Which classifier was broken?",
    "Extract the dates from this document.",
])
@pytest.mark.parametrize("prefs", [{}, {"skill_auto_inject": False}])
def test_default_disables_automatic_skill_procedure_injection(tmp_path, monkeypatch, query, prefs):
    manager = _setup_builtin_skills_env(tmp_path, monkeypatch, prefs)
    preface, _, _ = ChatProcessor(None, None, skills_manager=manager).build_context_preface(
        query, None, owner="alice", agent_mode=True, use_memory=False, use_rag=False,
    )
    messages = [*preface, {"role": "user", "content": query}]
    result, _ = agent_loop._build_system_prompt(
        messages, "test", None, None, owner="alice", relevant_tools={"manage_skills"},
    )
    assert _procedure_messages(result) == []
    assert agent_loop._has_matching_skill_for_turn(query, owner="alice") is False
    catalogs = _catalog_messages(result)
    assert len(catalogs) == 1
    assert catalogs[0]["content"].count("multimodal-evidence") == 1


def test_explicit_active_skills_still_inject_when_auto_inject_off(tmp_path, monkeypatch):
    _setup_builtin_skills_env(tmp_path, monkeypatch, {"skill_auto_inject": False})
    result, _ = agent_loop._build_system_prompt(
        [{"role": "user", "content": "Check this file."}],
        "test",
        None,
        None,
        owner="alice",
        relevant_tools={"manage_skills"},
        client_runtime_context={"active_skills": ["multimodal-evidence"]},
    )
    procedures = _procedure_messages(result)
    assert len(procedures) == 1
    assert "### multimodal-evidence" in procedures[0]["content"]


def test_opt_in_skill_auto_inject_restores_relevance_matching(tmp_path, monkeypatch):
    _setup_builtin_skills_env(tmp_path, monkeypatch, {"skill_auto_inject": True})
    query = "Read this document and extract the exact dates and numbers."
    assert agent_loop._has_matching_skill_for_turn(query, owner="alice") is True
    result, _ = agent_loop._build_system_prompt(
        [{"role": "user", "content": query}],
        "test",
        None,
        None,
        owner="alice",
        relevant_tools={"manage_skills"},
    )
    procedures = _procedure_messages(result)
    assert len(procedures) == 1
    assert "### multimodal-evidence" in procedures[0]["content"]


def test_manage_skills_names_only_view_and_search_on_demand(tmp_path, monkeypatch):
    manager = _setup_builtin_skills_env(
        tmp_path, monkeypatch, {"skill_auto_inject": False, "auto_approve_skills": False},
    )
    # Add an unvetted learned draft (ineligible for prompt index) and a
    # teacher-escalation draft (eligible when auto_approve_skills is False).
    manager.add_skill(
        name="private-learned-draft",
        description="Unvetted draft",
        procedure=["Step 1"],
        status="draft",
        source="learned",
        owner="alice",
    )
    manager.add_skill(
        name="teacher-beta-draft",
        description="Teacher draft",
        procedure=["Step 1"],
        status="draft",
        source="teacher-escalation",
        owner="alice",
    )

    names_res = asyncio.run(do_manage_skills(json.dumps({"action": "list", "names_only": True}), owner="alice"))
    assert "error" not in names_res
    lines = names_res["results"].splitlines()
    assert lines == sorted(lines)
    assert "multimodal-evidence" in lines
    assert "teacher-beta-draft (draft)" in lines
    assert "private-learned-draft" not in lines
    assert "private-learned-draft (draft)" not in lines
    assert all("##" not in line and "**" not in line and ":" not in line for line in lines)

    # With auto_approve_skills enabled, the unaudited teacher draft is hidden too.
    monkeypatch.setattr("routes.prefs_routes._load_for_user", lambda owner: {"auto_approve_skills": True})
    approved_res = asyncio.run(do_manage_skills(json.dumps({"action": "list", "names_only": True}), owner="alice"))
    assert "error" not in approved_res
    approved_lines = approved_res["results"].splitlines()
    assert "multimodal-evidence" in approved_lines
    assert "teacher-beta-draft (draft)" not in approved_lines
    assert "private-learned-draft" not in approved_lines

    # Full list without names_only preserves existing markdown sections.
    full_res = asyncio.run(do_manage_skills(json.dumps({"action": "list"}), owner="alice"))
    assert "## Published" in full_res["results"]
    assert "**multimodal-evidence**" in full_res["results"]
    assert "## Drafts" in full_res["results"]
    assert "**private-learned-draft** [draft]" in full_res["results"]

    # On-demand view loads the full SKILL.md.
    view_res = asyncio.run(do_manage_skills(json.dumps({"action": "view", "name": "multimodal-evidence"}), owner="alice"))
    assert "error" not in view_res
    assert "name: multimodal-evidence" in view_res["results"]
    assert "## Procedure" in view_res["results"]

    # Search still discovers multimodal-evidence.
    search_res = asyncio.run(
        do_manage_skills(json.dumps({"action": "search", "query": "Read this document and list the dates"}), owner="alice")
    )
    assert "error" not in search_res
    assert "multimodal-evidence" in search_res["results"]


@pytest.mark.parametrize(("value", "expected"), [
    (False, False),
    (True, True),
    ("false", False),
    ("0", False),
    ("off", False),
    ("no", False),
    ("true", True),
    ("1", True),
    (1, False),
    (None, False),
])
def test_skill_auto_inject_enabled_fails_closed_on_strings(value, expected):
    assert agent_loop._skill_auto_inject_enabled({"skill_auto_inject": value}) is expected


def test_manage_skills_names_only_empty_vs_ineligible_drafts(monkeypatch, tmp_path):
    monkeypatch.setattr("src.constants.DATA_DIR", str(tmp_path))
    monkeypatch.setattr("routes.prefs_routes._load_for_user", lambda owner: {"auto_approve_skills": True})
    empty_res = asyncio.run(do_manage_skills(json.dumps({"action": "list", "names_only": True}), owner="bob"))
    assert empty_res["results"] == "No skills yet. Create one with action='add'."

    manager = SkillsManager(str(tmp_path))
    manager.add_skill(
        name="bob-ineligible-draft",
        description="Unvetted draft.",
        procedure=["Step 1"],
        source="learned",
        status="draft",
        confidence=0.4,
        owner="bob",
    )
    ineligible_res = asyncio.run(do_manage_skills(json.dumps({"action": "list", "names_only": True}), owner="bob"))
    assert ineligible_res["results"] == "No eligible skills available."

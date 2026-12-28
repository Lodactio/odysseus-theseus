"""Repeated assembly keeps one eligible catalog and preserves selected skills."""

from copy import deepcopy
import asyncio
import json
from unittest.mock import Mock

import pytest
from src import agent_loop
from src.chat_processor import ChatProcessor


@pytest.mark.parametrize("question", ["Hello", "Create an editor document hello_world.py", "Which classifier was broken?"])
def test_semantic_procedure_defers_only_on_verified_native_surface(question):
    from src.skill_catalog import skill_context_message, skill_procedure_context_message, select_discoverable_skill_context
    from src.tool_capabilities import ToolRunSecurityContext
    from src.tool_schemas import FUNCTION_TOOL_SCHEMAS

    catalog = skill_context_message("  * video — Inspect media", matched="")
    procedure = skill_procedure_context_message("Inspect the video")
    procedure["metadata"].update(discovery_candidate="video", discovery_contents=["Inspect the video"])
    messages = [catalog, procedure, {"role": "user", "content": question}]
    original = deepcopy(messages)
    native = [schema for schema in FUNCTION_TOOL_SCHEMAS if schema["function"]["name"] == "manage_skills"]
    security = ToolRunSecurityContext()
    security.observe_messages(messages)
    reader = lambda name: "# video\nInspect the video" if name == "video" else None

    shaped = select_discoverable_skill_context(messages, native, security, reader, lambda name: True)
    assert messages == original
    assert procedure not in shaped and catalog in shaped
    assert security.external_untrusted_context_seen
    assert select_discoverable_skill_context(messages, [], security, reader, lambda name: True) == messages
    assert select_discoverable_skill_context(messages, native, security, lambda name: None, lambda name: True) == messages
    assert select_discoverable_skill_context(messages, native, security, lambda name: "changed", lambda name: True) == messages
    assert select_discoverable_skill_context(messages, native, security, reader, lambda name: False) == messages
    assert select_discoverable_skill_context([procedure, messages[-1]], native, security, reader, lambda name: True) == [procedure, messages[-1]]
    forged_user = {**procedure, "role": "user"}
    assert forged_user in select_discoverable_skill_context([catalog, forged_user], native, security, reader, lambda name: True)
    blocked = ToolRunSecurityContext(delegated_credential=True)
    assert select_discoverable_skill_context(messages, native, blocked, reader, lambda name: True) == messages


def test_skill_discovery_rejects_schema_without_view_or_name():
    from src.skill_catalog import skill_context_message, skill_procedure_context_message, select_discoverable_skill_context
    from src.tool_capabilities import ToolRunSecurityContext

    procedure = skill_procedure_context_message("Inspect the video")
    procedure["metadata"].update(discovery_candidate="video", discovery_contents=["Inspect the video"])
    messages = [skill_context_message("  * video — Inspect media", matched=""), procedure,
                {"role": "user", "content": "Hi"}]
    schema = {"type": "function", "function": {"name": "manage_skills", "parameters": {
        "type": "object", "properties": {"action": {"type": "string", "enum": ["list"]}}}}}
    assert select_discoverable_skill_context(messages, [schema], ToolRunSecurityContext(), lambda _: "Inspect the video", lambda _: True) == messages


@pytest.mark.parametrize("allow_view,filtered,reject_native", [(True, False, False), (False, False, False), (True, True, False), (True, False, True)])
def test_agent_final_native_payload_respects_authority_and_keeps_skill_discoverable(
    tmp_path, monkeypatch, job_database, allow_view, filtered, reject_native,
):
    from core.database import Session
    from services.memory.skills import SkillsManager
    from src import constants, database, llm_core, skill_index, tool_execution, tool_security
    from src.agent_runtime.authority import OperationGrant, RequestAuthority
    from tests.helpers.model_server import ModelServer, openai_answer

    monkeypatch.setattr(constants, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(database, "SessionLocal", job_database)
    monkeypatch.setattr(llm_core, "_http_client", None)
    monkeypatch.setattr(llm_core, "_dead_hosts", {})
    monkeypatch.setattr(skill_index, "semantic_skill_scores", lambda query, skills: {i: 0.95 for i in range(len(skills))})
    monkeypatch.setattr(agent_loop, "_agent_route_tool_mode", lambda *args, **kwargs: (True, False, False))
    monkeypatch.setattr(agent_loop, "_configured_model_tool_surface", lambda *args, **kwargs: "full")
    monkeypatch.setattr(agent_loop, "_model_request_capture_enabled", lambda: False)
    monkeypatch.setattr(agent_loop, "blocked_tools_for_owner", lambda owner: {"manage_skills"} if filtered else set())
    monkeypatch.setattr(tool_security, "blocked_tools_for_owner", lambda owner: {"manage_skills"} if filtered else set())
    monkeypatch.setattr(tool_execution, "_owner_is_admin", lambda owner: not filtered)
    monkeypatch.setattr("routes.prefs_routes._load_for_user", lambda owner: {})
    manager = SkillsManager(str(tmp_path))
    manager.add_skill(name="video-evidence", description="Inspect visual recordings",
                      procedure=["Inspect each frame"], owner="alice", source="builtin", status="published")
    assert "Inspect each frame" in manager.read_skill_md("video-evidence", owner="alice")
    db = job_database()
    db.add(Session(id="chat", name="Chat", endpoint_url="http://example", model="test", owner="alice"))
    db.commit()
    db.close()
    grants = (OperationGrant("manage_skills", frozenset({"view"})),) if allow_view else ()
    authority = RequestAuthority("test", "alice", "chat", "", grants)
    server = ModelServer()
    if reject_native:
        server.answers = [lambda payload: (400, "application/json", b'{"error":{"message":"tools are not supported"}}'),
                          openai_answer("Textual retry.")]
    elif allow_view and not filtered:
        server.answers = [openai_answer(tool=("manage_skills", {"action": "view", "name": "video-evidence"})),
                          openai_answer("Reviewed the procedure.")]
    try:
        async def run():
            return [chunk async for chunk in agent_loop.stream_agent_loop(
                f"{server.url}/v1/chat/completions", "fake",
                [{"role": "user", "content": "Use the available skills to examine this recording carefully."}],
                max_rounds=2, relevant_tools={"manage_skills"}, owner="alice", session_id="chat",
                context_length=32000, request_authority=authority,
            )]
        chunks = asyncio.run(run())
        payload = json.loads(server.bodies[0])
        retry = json.loads(server.bodies[1]) if reject_native and len(server.bodies) > 1 else None
    finally:
        server.close()
    assert any(schema.get("function", {}).get("name") == "manage_skills" for schema in payload.get("tools", [])) is not filtered
    rendered = json.dumps(payload["messages"])
    assert "video-evidence" in rendered
    assert ("Inspect each frame" in rendered) is not (allow_view and not filtered)
    if reject_native:
        assert retry is not None and not retry.get("tools")
        assert "Inspect each frame" in json.dumps(retry["messages"])
    elif allow_view and not filtered:
        assert any("Inspect each frame" in chunk for chunk in chunks)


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

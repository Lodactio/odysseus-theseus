"""Deterministic offline evaluation tests for #291 C8.

Pins exact full vs. compact schema sizes, parameter/required preservation under
``_compact_openai_tool_schema`` and ``compact_schemas``, C7
``manage_skills`` permission invariants, and auxiliary title/memory/skill
context framing and budget contracts.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from jsonschema import Draft7Validator

from core.models import ChatMessage, Session
from routes import chat_helpers
from services.memory import memory_extractor, skill_extractor
from services.memory.skills import SkillsManager
from src.agent_loop import _compact_openai_tool_schema
from src.clean_agent_preview import (
    SAFE_ACTIONS,
    canonical_tools_for_mode,
    compact_schemas,
    contract_builder,
)
from src.constants import DEFAULT_MAX_TOKENS
from src.context.errors import ProviderSerializationError
from src.generation_budget import estimate_tool_schema_tokens
from src.llm_core import LLMConfig, _sanitize_llm_messages
from src.prompt_footprint import prompt_footprint
from src.tool_schemas import FUNCTION_TOOL_SCHEMAS
from src.tools.system import do_manage_skills


def _metrics(schemas: list[dict]) -> dict[str, int]:
    spaced = json.dumps(schemas, ensure_ascii=False).encode("utf-8")
    compact = json.dumps(schemas, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    fp = prompt_footprint([], schemas)
    return {
        "count": len(schemas),
        "bytes_spaced": len(spaced),
        "bytes_compact": len(compact),
        "est_tokens": estimate_tool_schema_tokens(schemas),
        "footprint_tokens": fp["tool_schemas"]["tokens"],
    }


def _find_dangling_required(schema: object, tool: str, path: str = "") -> list[tuple[str, str, list[str]]]:
    found: list[tuple[str, str, list[str]]] = []
    if isinstance(schema, dict):
        props = schema.get("properties")
        req = schema.get("required")
        if isinstance(props, dict) and isinstance(req, list):
            missing = sorted(set(req) - set(props))
            if missing:
                found.append((tool, path, missing))
        for key, value in schema.items():
            child_path = f"{path}.{key}" if path else key
            found.extend(_find_dangling_required(value, tool, child_path))
    elif isinstance(schema, list):
        for index, item in enumerate(schema):
            found.extend(_find_dangling_required(item, tool, f"{path}[{index}]"))
    return found


def _collect_dropped_properties(
    orig: object,
    comp: object,
    tool: str,
    path: str = "",
) -> list[tuple[str, str, str, bool]]:
    dropped: list[tuple[str, str, str, bool]] = []
    if isinstance(orig, dict) and isinstance(comp, dict):
        orig_props = orig.get("properties")
        comp_props = comp.get("properties")
        if isinstance(orig_props, dict) and isinstance(comp_props, dict):
            req = set(orig.get("required") or [])
            for prop_name in sorted(set(orig_props) - set(comp_props)):
                dropped.append((tool, path, prop_name, prop_name in req))
        for key in orig:
            if key in comp:
                child_path = f"{path}.{key}" if path else key
                dropped.extend(_collect_dropped_properties(orig[key], comp[key], tool, child_path))
    elif isinstance(orig, list) and isinstance(comp, list):
        for index, (orig_item, comp_item) in enumerate(zip(orig, comp)):
            dropped.extend(_collect_dropped_properties(orig_item, comp_item, tool, f"{path}[{index}]"))
    return dropped


def test_full_inventory_schema_metrics_and_fallback_builder():
    names = [schema["function"]["name"] for schema in FUNCTION_TOOL_SCHEMAS]
    assert len(names) == 93
    assert len(set(names)) == 93
    assert contract_builder() is canonical_tools_for_mode

    assert _metrics(FUNCTION_TOOL_SCHEMAS) == {
        "count": 93,
        "bytes_spaced": 99172,
        "bytes_compact": 95130,
        "est_tokens": 29271,
        "footprint_tokens": 28541,
    }
    assert _metrics([_compact_openai_tool_schema(s) for s in FUNCTION_TOOL_SCHEMAS]) == {
        "count": 93,
        "bytes_spaced": 32790,
        "bytes_compact": 29791,
        "est_tokens": 9681,
        "footprint_tokens": 8937,
    }
    assert _metrics(compact_schemas(FUNCTION_TOOL_SCHEMAS)) == {
        "count": 93,
        "bytes_spaced": 97597,
        "bytes_compact": 93593,
        "est_tokens": 28811,
        "footprint_tokens": 28079,
    }
    ajax_schemas = compact_schemas(FUNCTION_TOOL_SCHEMAS, model="Ajax")
    assert _metrics(ajax_schemas) == {
        "count": 92,
        "bytes_spaced": 95902,
        "bytes_compact": 91943,
        "est_tokens": 28308,
        "footprint_tokens": 27584,
    }
    assert {s["function"]["name"] for s in FUNCTION_TOOL_SCHEMAS} - {
        s["function"]["name"] for s in ajax_schemas
    } == {"ask_user"}


def test_three_tool_subset_metrics():
    subset = [
        schema for schema in FUNCTION_TOOL_SCHEMAS
        if schema["function"]["name"] in {"create_document", "manage_skills", "web_search"}
    ]
    assert _metrics(subset) == {
        "count": 3,
        "bytes_spaced": 4655,
        "bytes_compact": 4415,
        "est_tokens": 1346,
        "footprint_tokens": 1324,
    }
    assert _metrics([_compact_openai_tool_schema(s) for s in subset]) == {
        "count": 3,
        "bytes_spaced": 1879,
        "bytes_compact": 1699,
        "est_tokens": 533,
        "footprint_tokens": 509,
    }
    assert _metrics(compact_schemas(subset)) == {
        "count": 3,
        "bytes_spaced": 4538,
        "bytes_compact": 4298,
        "est_tokens": 1312,
        "footprint_tokens": 1289,
    }


def test_compact_openai_tool_schema_preserves_all_parameters_and_required_fields():
    dropped = []
    dangling = []
    for schema in FUNCTION_TOOL_SCHEMAS:
        name = schema["function"]["name"]
        compacted = _compact_openai_tool_schema(schema)
        dropped.extend(_collect_dropped_properties(schema, compacted, name))
        dangling.extend(_find_dangling_required(compacted, name))

    assert dropped == []
    assert dangling == []

    full_cd = next(s for s in FUNCTION_TOOL_SCHEMAS if s["function"]["name"] == "create_document")
    compact_cd = _compact_openai_tool_schema(full_cd)
    assert "title" in compact_cd["function"]["parameters"]["properties"]
    assert compact_cd["function"]["parameters"]["required"] == ["title", "content"]
    assert Draft7Validator(compact_cd["function"]["parameters"]).is_valid(
        {"title": "sample.py", "content": "print('hi')"}
    )
    assert not Draft7Validator(compact_cd["function"]["parameters"]).is_valid(
        {"content": "print('hi')"}
    )

    compact_by_name = {
        s["function"]["name"]: _compact_openai_tool_schema(s) for s in FUNCTION_TOOL_SCHEMAS
    }
    assert "description" in compact_by_name["manage_skills"]["function"]["parameters"]["properties"]
    assert "title" in compact_by_name["manage_notes"]["function"]["parameters"]["properties"]
    assert "description" in compact_by_name["manage_calendar"]["function"]["parameters"]["properties"]
    assert "title" in compact_by_name["draft_email"]["function"]["parameters"]["properties"]
    assert "title" in compact_by_name["draft_email_reply"]["function"]["parameters"]["properties"]
    assert "description" in (
        compact_by_name["ask_user"]["function"]["parameters"]["properties"]["options"]["items"]["properties"]
    )
    # Metadata descriptions remain stripped while parameter names stay intact.
    assert "description" not in compact_cd["function"]
    assert "description" not in compact_cd["function"]["parameters"]["properties"]["title"]


def test_compact_openai_tool_schema_preserves_name_map_keys_and_strips_metadata():
    synthetic = {
        "type": "function",
        "function": {
            "name": "synth",
            "title": "Synth Tool",
            "description": "Tool metadata description",
            "parameters": {
                "type": "object",
                "title": "Params",
                "description": "Params metadata",
                "properties": {
                    "title": {"type": "string", "title": "Title Meta", "description": "Doc title"},
                    "description": {"type": "string", "description": "Doc desc"},
                    "properties": {
                        "type": "object",
                        "description": "Nested object literally named properties",
                        "properties": {
                            "title": {"type": "string", "description": "Inner title meta"},
                        },
                    },
                },
                "patternProperties": {
                    "^title$": {"type": "string", "description": "Pattern meta"},
                },
                "$defs": {
                    "title": {
                        "type": "object",
                        "title": "Def Title Meta",
                        "properties": {
                            "description": {"type": "string", "description": "Def prop meta"},
                        },
                    },
                },
                "definitions": {
                    "description": {"type": "string", "description": "Legacy def meta"},
                },
                "dependentSchemas": {
                    "title": {"required": ["description"], "description": "Dep schema meta"},
                },
                "dependencies": {
                    "description": ["title"],
                },
                "required": ["title"],
            },
        },
    }
    compacted = _compact_openai_tool_schema(synthetic)
    fn = compacted["function"]
    params = fn["parameters"]
    assert "title" not in fn and "description" not in fn
    assert "title" not in params and "description" not in params
    assert params["properties"]["title"] == {"type": "string"}
    assert params["properties"]["description"] == {"type": "string"}
    assert params["properties"]["properties"] == {
        "type": "object",
        "properties": {"title": {"type": "string"}},
    }
    assert params["patternProperties"] == {"^title$": {"type": "string"}}
    assert params["$defs"] == {
        "title": {"type": "object", "properties": {"description": {"type": "string"}}},
    }
    assert params["definitions"] == {"description": {"type": "string"}}
    assert params["dependentSchemas"] == {"title": {"required": ["description"]}}
    assert params["dependencies"] == {"description": ["title"]}
    assert params["required"] == ["title"]


def test_compact_schemas_preserves_required_fields_and_manage_skills_contract():
    full_by_name = {s["function"]["name"]: s for s in FUNCTION_TOOL_SCHEMAS}
    preview_all = compact_schemas(FUNCTION_TOOL_SCHEMAS)
    preview_by_name = {s["function"]["name"]: s for s in preview_all}

    dangling = []
    for name, schema in preview_by_name.items():
        dangling.extend(_find_dangling_required(schema, name))
    assert dangling == []

    # None of the 7 real parameters previously stripped by _compact_openai_tool_schema are dropped here.
    assert "title" in preview_by_name["create_document"]["function"]["parameters"]["properties"]
    assert "description" in preview_by_name["manage_skills"]["function"]["parameters"]["properties"]
    assert "title" in preview_by_name["manage_notes"]["function"]["parameters"]["properties"]
    assert "description" in preview_by_name["manage_calendar"]["function"]["parameters"]["properties"]
    assert "title" in preview_by_name["draft_email"]["function"]["parameters"]["properties"]
    assert "title" in preview_by_name["draft_email_reply"]["function"]["parameters"]["properties"]
    assert "description" in (
        preview_by_name["ask_user"]["function"]["parameters"]["properties"]["options"]["items"]["properties"]
    )

    full_ms = full_by_name["manage_skills"]["function"]
    preview_ms = preview_by_name["manage_skills"]["function"]
    assert preview_ms["description"] == full_ms["description"]
    assert preview_ms["parameters"]["required"] == full_ms["parameters"]["required"]
    assert preview_ms["parameters"]["properties"]["action"]["enum"] == (
        full_ms["parameters"]["properties"]["action"]["enum"]
    )
    assert preview_ms["parameters"]["properties"]["names_only"] == (
        full_ms["parameters"]["properties"]["names_only"]
    )
    assert "view = SKILL.md" in preview_ms["parameters"]["properties"]["action"]["description"]
    assert "list" not in preview_ms["parameters"]["properties"]["action"]["description"]


def test_c7_manage_skills_names_only_and_view_preserve_owner_scope(tmp_path, monkeypatch):
    from src import constants

    monkeypatch.setattr(constants, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr("services.memory.skills._approval_policy", lambda owner: (True, 0.5))

    sm = SkillsManager(str(tmp_path))
    sm.add_skill(
        title="alpha-pub",
        problem="p",
        solution="s",
        steps=["step"],
        owner="alice",
        status="published",
        confidence=0.9,
    )
    sm.set_audit("alpha-pub", "pass", owner="alice")
    sm.add_skill(
        title="alpha-draft",
        problem="p",
        solution="s",
        steps=["step"],
        owner="alice",
        status="draft",
        source="teacher-escalation",
        confidence=0.9,
    )
    sm.add_skill(
        title="beta-pub",
        problem="p",
        solution="s",
        steps=["step"],
        owner="bob",
        status="published",
        confidence=0.9,
    )
    sm.set_audit("beta-pub", "pass", owner="bob")

    assert "publish" not in SAFE_ACTIONS["manage_skills"]
    assert {"list", "view", "view_ref"}.issubset(SAFE_ACTIONS["manage_skills"])

    monkeypatch.setattr("services.memory.skills._approval_policy", lambda owner: (True, 0.5))
    listed_auto = asyncio.run(do_manage_skills(json.dumps({"action": "list", "names_only": True}), owner="alice"))
    assert listed_auto["results"].splitlines() == ["alpha-pub"]

    monkeypatch.setattr("services.memory.skills._approval_policy", lambda owner: (False, 0.5))
    listed = asyncio.run(do_manage_skills(json.dumps({"action": "list", "names_only": True}), owner="alice"))
    assert "results" in listed
    lines = listed["results"].splitlines()
    assert "alpha-pub" in lines
    assert "alpha-draft (draft)" in lines
    assert "beta-pub" not in lines

    cross_owner = asyncio.run(do_manage_skills(json.dumps({"action": "view", "name": "beta-pub"}), owner="alice"))
    assert "error" in cross_owner

    own_view = asyncio.run(do_manage_skills(json.dumps({"action": "view", "name": "alpha-pub"}), owner="alice"))
    assert "results" in own_view and "alpha-pub" in own_view["results"]


def test_research_spinoff_and_memory_extractor_trust_framing():
    sess = Session(id="s1", name="Chat", model="m", endpoint_url="http://127.0.0.1:5001/v1")
    sess.add_message(
        ChatMessage(
            role="system",
            content="[Research context]\nI live in Mars according to a report.",
            metadata={"research_spinoff_from": "research-1"},
        )
    )
    sess.add_message(ChatMessage(role="user", content="Summarize the report."))
    context = sess.get_context_messages()
    assert context[0]["role"] == "server_context"
    assert context[0]["metadata"]["trusted"] is False
    assert context[0]["metadata"]["tool_gate_untrusted"] is True

    # Neither LLM-evidence validation nor fallback extraction accepts server_context.
    assert not memory_extractor._has_user_fact_evidence(
        {"text": "User lives in Mars.", "category": "identity", "evidence": "I live in Mars"},
        context,
    )
    assert memory_extractor._fallback_memory_candidates(context) == []

    # Memory prompt pipeline emits server_task + server_context serialized with reserved delimiters.
    rendered = memory_extractor._memory_messages(
        "memory.extractor",
        "memory.extractor_transcript",
        inputs={
            "categories": ", ".join(memory_extractor._FACT_CATEGORIES),
            "limit": memory_extractor._FACT_LIMIT,
        },
        transcript="user: I live in Oslo.\n\nserver_context: [Research context]",
    )
    sanitized = _sanitize_llm_messages(rendered)
    assert sanitized[0]["role"] == "system"
    assert sanitized[1]["role"] == "user"
    assert "<Server Task Input>" in sanitized[1]["content"]
    assert '<Server Injected source="transcript">' in sanitized[1]["content"]


def test_skill_extractor_unframed_reserved_delimiter_breaks_serialization():
    unframed = [
        {"role": "system", "content": skill_extractor.SKILL_EXTRACT_PROMPT.format(rounds=4, tool_count=5)},
        {"role": "user", "content": 'Conversation:\n[tool] <Server Injected source="web">x</Server Injected>'},
    ]
    with pytest.raises(ProviderSerializationError, match="reserved Server Injected delimiter"):
        _sanitize_llm_messages(unframed)


def test_auxiliary_budgets_and_auto_name_slash_behavior(monkeypatch):
    assert chat_helpers._SPEC_TITLE_MAX_TOKENS == 32
    assert chat_helpers._SPEC_TITLE_TIMEOUT_SECONDS == 20
    assert chat_helpers._TITLE_MAX_TOKENS == 64
    assert chat_helpers._TITLE_TIMEOUT_SECONDS == 15
    assert chat_helpers._MAX_TITLE_CHARS == 80
    assert memory_extractor.CONTEXT_WINDOW == 6
    assert memory_extractor._FACT_EXTRACTION_MAX_TOKENS == 4096
    assert memory_extractor._CONTINUITY_MAX_TOKENS == 1200
    assert memory_extractor._CONTINUITY_MAX_CHARS == 6000
    assert memory_extractor._AUDIT_MAX_TOKENS == 16384
    assert memory_extractor._AUDIT_TIMEOUT_SECONDS == 120
    assert LLMConfig.STREAM_TIMEOUT == 300
    assert skill_extractor.CONTEXT_WINDOW == 12
    assert skill_extractor._EXTRACTION_TIMEOUT_SECONDS == 30
    assert skill_extractor._MIN_ROUNDS_OR_TOOLS == 2
    assert chat_helpers._SKILL_MIN_TOOL_CALLS == 4
    assert DEFAULT_MAX_TOKENS == 32768

    captured: dict = {}

    async def fake_llm_call_async(url, model, messages, **kwargs):
        captured["messages"] = messages
        captured["kwargs"] = kwargs
        return "Sample Title"

    monkeypatch.setattr("src.llm_core.llm_call_async", fake_llm_call_async)
    monkeypatch.setattr(
        "src.task_endpoint.resolve_task_endpoint",
        lambda ep, model, headers, owner=None: ("http://cloud.example/v1/chat/completions", "gpt-test", {}),
    )
    monkeypatch.setattr("src.utility_effort.effort_for_call", lambda *args, **kwargs: None)

    sess = SimpleNamespace(
        id="s-title",
        owner="alice",
        endpoint_url="http://other.example/v1/chat/completions",
        model="gpt-test",
        headers={},
        history=[
            ChatMessage(role="system", content="Research report primer", metadata={"research_spinoff_from": "r1"}),
            ChatMessage(role="user", content="/setup " + ("x" * 700), metadata={"source": "slash"}),
            ChatMessage(role="user", content="Actual question about Postgres"),
        ],
    )
    renamed: list[tuple[str, str]] = []
    sm = SimpleNamespace(update_session_name=lambda sid, name: renamed.append((sid, name)))

    asyncio.run(chat_helpers.auto_name_session(sm, sess))
    assert renamed == [("s-title", "Sample Title")]
    assert captured["messages"][0]["role"] == "system"
    assert captured["messages"][1]["role"] == "user"
    # Raw history is read: system primer is skipped, slash message is NOT skipped, and content is capped at 500 chars.
    assert captured["messages"][1]["content"].startswith("/setup ")
    assert len(captured["messages"][1]["content"]) == 500
    assert captured["kwargs"]["max_tokens"] == 64
    assert captured["kwargs"]["thinking_mode"] == "off"


def test_compact_openai_tool_schema_preserves_literal_value_keywords():
    schema = {
        "type": "function",
        "function": {
            "name": "sample_tool",
            "description": "Removed metadata.",
            "parameters": {
                "type": "object",
                "title": "Removed schema title",
                "properties": {
                    "payload": {
                        "type": "object",
                        "description": "Removed prop description.",
                        "default": {"title": "Default Title", "description": "Default Desc"},
                        "examples": [{"title": "Ex Title", "description": "Ex Desc"}],
                        "const": {"title": "Const Title", "description": "Const Desc"},
                        "enum": [{"title": "A"}, {"description": "B"}],
                    },
                },
            },
        },
    }
    compact = _compact_openai_tool_schema(schema)
    assert "description" not in compact["function"]
    assert "title" not in compact["function"]["parameters"]
    prop = compact["function"]["parameters"]["properties"]["payload"]
    assert "description" not in prop
    assert prop["default"] == {"title": "Default Title", "description": "Default Desc"}
    assert prop["examples"] == [{"title": "Ex Title", "description": "Ex Desc"}]
    assert prop["const"] == {"title": "Const Title", "description": "Const Desc"}
    assert prop["enum"] == [{"title": "A"}, {"description": "B"}]

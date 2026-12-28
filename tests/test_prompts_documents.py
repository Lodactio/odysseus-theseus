"""Exercise editor prompts through the renderer, parsers and active context."""
import json
from types import SimpleNamespace

import jsonschema
import pytest

from src import agent_loop as loop
from src.agent_tools.document_tools import parse_edit_blocks, parse_suggest_blocks
from src.tool_parsing import parse_tool_blocks
from src.tool_schemas import FUNCTION_TOOL_SCHEMAS, function_call_to_tool_block


@pytest.mark.parametrize("name", [
    "create_document", "edit_document", "update_document", "suggest_document", "manage_documents",
])
def test_examples_match_native_editor_calls(name, monkeypatch):
    monkeypatch.setattr(loop, "get_builtin_overrides", lambda: {})
    schema, = [s["function"] for s in FUNCTION_TOOL_SCHEMAS if s["function"]["name"] == name]
    prompt = loop._assemble_prompt({name})
    assert schema["description"] in prompt
    assert schema["description"] not in loop._assemble_prompt({name}, {name})
    block, = parse_tool_blocks(prompt)
    assert block.tool_type == name
    if name == "create_document":
        title, language, content = block.content.split("\n", 2)
        args = dict(title=title, language=language, content=content)
    elif name == "edit_document":
        edit, = parse_edit_blocks(block.content)
        args = {"edits": [edit]}
    elif name == "suggest_document":
        suggestion, = parse_suggest_blocks(block.content)
        args = {"suggestions": [{k: suggestion[k] for k in ("find", "replace", "reason")}]}
    elif name == "update_document":
        args = {"content": block.content}
    else:
        args = json.loads(block.content)
    jsonschema.validate(args, schema["parameters"])
    native = function_call_to_tool_block(name, json.dumps(args))
    assert native.tool_type == name and native.content == block.content


@pytest.mark.parametrize("marker, form, pdf", [
    ("", False, False),
    ('<!-- pdf_source upload_id="' + "a" * 32 + '" -->', False, True),
    ('<!-- pdf_form_source upload_id="' + "b" * 32 + '" fields="2" -->', True, True),
    ('<!-- pdf_form_source upload_id="../bad" -->', False, False),
])
def test_editor_target_and_trust_boundary(monkeypatch, marker, form, pdf):
    monkeypatch.setattr(loop, "get_setting", lambda key, default=None: default)
    monkeypatch.setattr(loop, "get_builtin_overrides", lambda: {})
    monkeypatch.setattr(loop, "set_active_document", lambda doc_id: None)
    monkeypatch.setattr("src.document_writing_style.document_style_for_owner", lambda owner: "style-marker")
    doc = SimpleNamespace(id="test", title="title-marker", language="markdown",
                          current_content=marker + "\n  body-marker")
    messages, _ = loop._build_system_prompt(
        [{"role": "user", "content": "Improve this and apply the edits."}],
        "local-model", doc, None, relevant_tools={"edit_document", "suggest_document"},
        suppress_skills=True,
    )
    system = "\n".join(m["content"] for m in messages if m["role"] == "system")
    assert ("### PDF form fields" in system) == form
    assert ("### Imported PDF" in system) == pdf
    assert all(value not in system for value in ("title-marker", "body-marker", "style-marker"))
    context, = [m for m in messages if "body-marker" in m["content"]]
    assert context["_protected"] and context["metadata"]["trusted"] is False
    assert "Trusted instruction" not in context["content"]
    if not form:
        assert "2\t  body-marker" in context["content"]
        style, = [m for m in messages if "style-marker" in m["content"]]
        assert style["role"] == "server_context"
        assert style["metadata"]["tool_gate_untrusted"] is True


def test_minimal_editor_keeps_distinct_streaming_transport():
    messages = [{"role": "user", "content": "Revise this"}]
    system = loop._minimal_odysseus_doc_messages(messages, None)[0]["content"]
    assert [b.tool_type for b in parse_tool_blocks(system)] == [
        "edit_document", "update_document", "suggest_document",
    ]
    stream = loop._minimal_odysseus_doc_messages(messages, None, stream_create=True)[0]["content"]
    assert "```document\n" in stream and "```edit_document" not in stream

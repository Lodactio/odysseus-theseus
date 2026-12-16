"""Over-limit tool results: preview for the model, full text kept, paged back.

Covers ``src.tool_utils._truncate`` (head/tail/JSON preview and the note),
``src.tool_output_store`` (scoped, bounded retention) and the
``read_tool_output`` agent tool (src/agent_tools/tool_output_tools.py).
"""
import asyncio
import json
import os
import re
from types import SimpleNamespace

import pytest

from src import tool_output_store, tool_utils
from src.agent_runtime import authority as authority_mod
from src.agent_tools import tool_output_tools
from src.agent_tools.tool_output_tools import (
    ReadToolOutputTool,
    conversation_has_retained_output,
    offer_read_tool_output,
    read_page,
)

ID_RE = re.compile(r"result_id (tr_[0-9a-f]{20})")


@pytest.fixture
def store(tmp_path, monkeypatch):
    settings = {}
    monkeypatch.setattr(tool_output_store, "STORE_DIR", str(tmp_path / "store"))
    monkeypatch.setattr(tool_output_store, "_setting", lambda key, default: settings.get(key, default))
    current = {"value": SimpleNamespace(owner="alice", session_id="chat-1", request_id="r1")}
    monkeypatch.setattr(authority_mod, "active_request_authority", lambda: current["value"])
    tool_utils.set_tool_output_retainer(tool_output_store.retain)
    return SimpleNamespace(settings=settings, authority=current, root=tmp_path / "store")


def _numbered_lines(count: int) -> str:
    return "".join(f"line {i:05d} some log text here\n" for i in range(1, count + 1))


def test_under_limit_is_unchanged_and_not_stored(store):
    text = "short output\n" * 10
    assert tool_utils._truncate(text, limit=10_000) == text
    assert not store.root.exists()


def test_over_limit_gives_head_tail_note_and_id(store):
    text = _numbered_lines(2000)
    out = tool_utils._truncate(text, limit=5000)
    assert len(out) <= 5000
    assert out.startswith("line 00001")
    assert out.rstrip().endswith("line 02000 some log text here")
    assert f"{len(text):,} chars, 2,000 lines in total" in out
    assert "omitted chars" in out
    result_id = ID_RE.search(out).group(1)
    assert tool_output_store.load(result_id).text == text


def test_paging_by_offset_reconstructs_the_full_text(store, monkeypatch):
    text = _numbered_lines(3000)
    result_id = ID_RE.search(tool_utils._truncate(text, limit=5000)).group(1)
    monkeypatch.setattr(tool_output_tools, "tool_output_chars", lambda: 4000)
    pieces, offset = [], 0
    while offset is not None:
        page = read_page({"result_id": result_id, "offset": offset})
        assert page["exit_code"] == 0
        body = page["output"].split("\n", 1)[1]
        assert len(body) <= tool_output_tools.max_page_chars()
        pieces.append(body)
        offset = page["next_offset"]
    assert "".join(pieces) == text


def test_line_range_read(store):
    text = _numbered_lines(500)
    result_id = ID_RE.search(tool_utils._truncate(text, limit=3000)).group(1)
    page = read_page({"result_id": result_id, "start_line": 250, "line_count": 3})
    body = page["output"].split("\n", 1)[1]
    assert body == "".join(f"line {i:05d} some log text here\n" for i in (250, 251, 252))
    assert "lines 250-252 of 500" in page["output"]


def test_fence_form_arguments(store):
    text = _numbered_lines(500)
    result_id = ID_RE.search(tool_utils._truncate(text, limit=3000)).group(1)
    result = asyncio.run(ReadToolOutputTool().execute(f"{result_id} 100", {}))
    assert result["exit_code"] == 0
    assert result["output"].split("\n", 1)[1].startswith(text[100:120])


def test_other_owner_or_chat_cannot_read(store):
    text = _numbered_lines(500)
    result_id = ID_RE.search(tool_utils._truncate(text, limit=3000)).group(1)
    store.authority["value"] = SimpleNamespace(owner="bob", session_id="chat-1", request_id="r2")
    assert read_page({"result_id": result_id})["exit_code"] == 1
    store.authority["value"] = SimpleNamespace(owner="alice", session_id="chat-2", request_id="r3")
    assert tool_output_store.load(result_id) is None
    store.authority["value"] = SimpleNamespace(owner="alice", session_id="chat-1", request_id="r4")
    assert tool_output_store.load(result_id) is not None


def test_invalid_ids_are_rejected(store):
    assert read_page({})["exit_code"] == 1
    assert tool_output_store.load("../../etc/passwd") is None
    assert read_page({"result_id": "tr_" + "0" * 20})["exit_code"] == 1


def test_without_request_authority_nothing_is_kept(store):
    store.authority["value"] = None
    out = tool_utils._truncate(_numbered_lines(500), limit=3000)
    assert "result_id" not in out
    assert "not kept" in out
    assert not store.root.exists()


def test_retention_off_when_max_mb_is_zero(store):
    store.settings[tool_output_store.MAX_MB_SETTING_KEY] = 0
    out = tool_utils._truncate(_numbered_lines(500), limit=3000)
    assert "not kept" in out


def test_expired_result_is_gone(store):
    text = _numbered_lines(500)
    result_id = ID_RE.search(tool_utils._truncate(text, limit=3000)).group(1)
    path = tool_output_store._entry_path(tool_output_store.current_scope(), result_id)
    old = os.path.getmtime(path) - tool_output_store.store_ttl_seconds() - 10
    os.utime(path, (old, old))
    assert tool_output_store.load(result_id) is None
    assert not os.path.exists(path)


def test_size_bound_prunes_oldest(store):
    store.settings[tool_output_store.MAX_MB_SETTING_KEY] = 1
    first_id = tool_output_store.retain("a" * 700_000)
    path = tool_output_store._entry_path(tool_output_store.current_scope(), first_id)
    older = os.path.getmtime(path) - 100  # still inside the TTL, just older
    os.utime(path, (older, older))
    second_id = tool_output_store.retain("b" * 700_000)
    assert second_id is not None
    assert not os.path.exists(path)
    assert tool_output_store.load(second_id).text == "b" * 700_000


def test_settings_are_clamped(store):
    store.settings[tool_output_store.TTL_SETTING_KEY] = 1
    assert tool_output_store.store_ttl_minutes() == tool_output_store.MIN_STORE_TTL_MINUTES
    store.settings[tool_output_store.MAX_MB_SETTING_KEY] = "junk"
    assert tool_output_store.store_max_bytes() == tool_output_store.DEFAULT_STORE_MAX_MB * 1024 * 1024


def test_json_result_gets_structure_digest(store):
    payload = {"status": "ok", "items": [{"id": i, "body": "x" * 500} for i in range(200)]}
    text = json.dumps(payload)
    out = tool_utils._truncate(text, limit=4000)
    assert len(out) <= 4000
    assert "JSON structure digest" in out
    assert "array length 200" in out
    result_id = ID_RE.search(out).group(1)
    assert tool_output_store.load(result_id).text == text


def test_offer_adds_schema_only_after_a_cut(store):
    base = [{"type": "function", "function": {"name": "bash"}}]
    plain = [{"role": "tool", "content": "ok"}]
    assert offer_read_tool_output(base, plain) == base
    cut = tool_utils._truncate(_numbered_lines(500), limit=3000)
    messages = plain + [{"role": "tool", "content": cut}]
    assert conversation_has_retained_output(messages)
    names = [s["function"]["name"] for s in offer_read_tool_output(base, messages)]
    assert names == ["bash", "read_tool_output"]
    assert offer_read_tool_output(base, messages, {"read_tool_output"}) == base
    assert offer_read_tool_output([], messages) == []


def test_tool_is_registered():
    from src.agent_tools import TOOL_HANDLERS, TOOL_TAGS
    from src.tool_capabilities import TOOL_CAPABILITIES, ResultIntegrity, ToolEffect
    from src.tool_schemas import FUNCTION_TOOL_SCHEMAS
    from src.tool_security import PLAN_MODE_READONLY_TOOLS

    assert "read_tool_output" in TOOL_HANDLERS
    assert "read_tool_output" in TOOL_TAGS
    assert "read_tool_output" in PLAN_MODE_READONLY_TOOLS
    caps = TOOL_CAPABILITIES["read_tool_output"]
    assert caps.effects == frozenset({ToolEffect.READ_PRIVATE})
    assert caps.result_integrity is ResultIntegrity.EXTERNAL_UNTRUSTED
    assert any(s["function"]["name"] == "read_tool_output" for s in FUNCTION_TOOL_SCHEMAS)

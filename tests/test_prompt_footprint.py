"""Per-part prompt footprint (M20): sizes per named part, never text."""

import logging

from src.prompt_footprint import (
    PART_ORDER,
    classify_message,
    format_footprint,
    log_prompt_footprint,
    prompt_footprint,
)
from src.prompt_security import untrusted_context_message

SECRET = "zebra-unicorn-secret-phrase"


def _messages():
    return [
        {"role": "system", "content": "You are Odysseus."},
        {"role": "system", "content": "Preset persona text"},
        untrusted_context_message("saved memory: retrieved context", f"likes tea {SECRET}"),
        untrusted_context_message("retrieved documents", "doc body"),
        untrusted_context_message("available skills index", "skill list"),
        {"role": "user", "content": "earlier question"},
        {"role": "assistant", "content": "earlier answer"},
        {"role": "user", "content": "[Context — current date/time]\nToday is 2026-12-16."},
        {"role": "user", "content": "current question é"},
    ]


def test_footprint_names_each_part_in_order():
    tools = [{"type": "function", "function": {"name": "bash", "parameters": {}}}]
    fp = prompt_footprint(_messages(), tools, preset_text="Preset persona text")

    assert list(fp) == [p for p in PART_ORDER if p in fp]
    assert set(fp) == {
        "system", "persona_preset", "memory", "rag", "skills",
        "runtime", "history", "current_user", "tool_schemas",
    }
    assert fp["history"]["messages"] == 2
    assert fp["current_user"]["messages"] == 1
    # Exact UTF-8 byte count ("é" is two bytes).
    assert fp["current_user"]["bytes"] == len("current question é".encode("utf-8"))
    assert fp["tool_schemas"]["messages"] == 1
    assert all(v["tokens"] > 0 for v in fp.values())


def test_footprint_and_log_line_never_carry_text(caplog, monkeypatch):
    import src.settings as settings

    monkeypatch.setattr(settings, "get_setting", lambda key, default=None: True if key == "log_prompt_part_sizes" else default)
    log = logging.getLogger("test.footprint")
    with caplog.at_level(logging.INFO, logger="test.footprint"):
        fp = log_prompt_footprint("chat", _messages(), log=log, session="s1")
    assert fp is not None
    assert SECRET not in repr(fp)
    assert SECRET not in caplog.text
    assert "[prompt-parts] path=chat session=s1" in caplog.text
    assert "memory=" in caplog.text and "total=" in caplog.text
    assert all(r.levelno == logging.INFO for r in caplog.records)


def test_log_is_debug_by_default_and_skips_work_when_disabled(caplog, monkeypatch):
    import src.prompt_footprint as pf
    import src.settings as settings

    monkeypatch.setattr(settings, "get_setting", lambda key, default=None: default)
    calls = []
    monkeypatch.setattr(pf, "prompt_footprint", lambda *a, **k: calls.append(1) or {})
    log = logging.getLogger("test.footprint.quiet")
    with caplog.at_level(logging.INFO, logger="test.footprint.quiet"):
        assert pf.log_prompt_footprint("agent", _messages(), log=log) is None
    assert calls == []
    assert caplog.text == ""


def test_log_never_raises_on_bad_input():
    # Non-dict entries and None content are skipped, not fatal.
    log_prompt_footprint("chat", [object(), {"role": "user", "content": None}])
    log_prompt_footprint("chat", None, [object()])


def test_classify_tool_results_summary_and_images():
    assert classify_message({"role": "tool", "content": "x"}) == "tool_results"
    assert classify_message({"role": "system", "content": "[Conversation summary] ..."}) == "summary"
    assert classify_message({"role": "system", "content": "s", "metadata": {"compacted": True}}) == "summary"
    image_msg = {"role": "user", "content": [
        {"type": "text", "text": "look"},
        {"type": "image_url", "image_url": {"url": "data:..."}},
    ]}
    fp = prompt_footprint([image_msg])
    assert fp["current_user"]["images"] == 1
    assert fp["current_user"]["bytes"] == 4


def test_format_footprint_totals():
    line = format_footprint({"system": {"bytes": 10, "tokens": 3}, "history": {"bytes": 5, "tokens": 2}})
    assert line == "system=10B/~3t history=5B/~2t total=15B/~5t"


def test_request_snapshot_includes_prompt_parts():
    from src.agent_loop import _model_request_snapshot

    snap = _model_request_snapshot(
        round_num=1, model="m", messages=_messages(), tools=[],
        temperature=0.1, max_tokens=10, prompt_type=None, agent_prompt_mode="agent",
    )
    assert "memory" in snap["prompt_parts"]
    assert SECRET not in repr(snap["prompt_parts"])

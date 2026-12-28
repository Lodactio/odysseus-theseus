"""Compacting in the middle of an agent run keeps the tool work."""
import asyncio
import json

import pytest

from core.models import ChatMessage, Session
from src import context_compactor as cc
from src.llm_core import _sanitize_llm_messages
from src.prompt_security import untrusted_context_message

REQUEST = "rename foo to bar in app.py, do not touch the tests"


def _native(rounds, calls=1):
    messages = [{"role": "system", "content": "sys"}, {"role": "user", "content": REQUEST}]
    for r in range(rounds):
        ids = [f"c{r}-{n}" for n in range(calls)]
        messages.append({"role": "assistant", "content": None, "tool_calls": [
            {"id": i, "type": "function",
             "function": {"name": "bash", "arguments": json.dumps({"command": f"CMD-{i}"})}}
            for i in ids]})
        messages.extend({"role": "tool", "tool_call_id": i, "content": f"OUT-{i} " + "x " * 600}
                        for i in ids)
    return messages


def _fenced(rounds):
    messages = [{"role": "system", "content": "sys"}, {"role": "user", "content": REQUEST}]
    for r in range(rounds):
        messages.append({"role": "assistant", "content": f"```bash\nCMD-{r}\n```"})
        messages.append(untrusted_context_message("tool execution results", f"OUT-{r} " + "x " * 600))
    return messages


def _compact(monkeypatch, messages, state=None):
    seen = {}

    async def fake_llm(url, model, prompt, **kwargs):
        seen["input"] = prompt[1]["content"]
        return "summary"

    monkeypatch.setattr(cc, "llm_call_async", fake_llm)
    monkeypatch.setattr(cc, "resolve_endpoint", lambda *a, **k: (None, None, None))
    monkeypatch.setattr(cc, "effort_for_call", lambda *a, **k: None)
    out, _, compacted = asyncio.run(cc.maybe_compact(
        None, "http://127.0.0.1:1/v1", "m", messages, persist=False, context_length=2000,
        compaction_state=state))
    return out, compacted, seen.get("input", "")


@pytest.mark.parametrize("rounds,calls", [(6, 1), (5, 2), (4, 3)])
def test_every_tool_exchange_is_summarized_or_sent(monkeypatch, rounds, calls):
    out, compacted, summarizer_input = _compact(monkeypatch, _native(rounds, calls))
    assert compacted
    wire = json.dumps(_sanitize_llm_messages(out))
    for r in range(rounds):
        for n in range(calls):
            call = f"c{r}-{n}"
            assert f"OUT-{call}" in wire or (
                f"OUT-{call}" in summarizer_input and f"CMD-{call}" in summarizer_input)


def test_prior_turns_are_summarized_without_consuming_current_tool_results(monkeypatch):
    messages = [
        {"role": "user", "content": "PRIOR chatter " * 80},
        {"role": "assistant", "content": "FINALANSWER"},
        *_native(4)[1:],
    ]
    out, compacted, summarizer_input = _compact(monkeypatch, messages)
    assert compacted
    assert "PRIOR chatter" in summarizer_input
    assert REQUEST not in summarizer_input
    wire = json.dumps(_sanitize_llm_messages(out))
    for round_index in range(4):
        assert f"OUT-c{round_index}-0" in wire
    assert any(
        isinstance(message.get("content"), str)
        and message["content"].startswith("[Conversation summary")
        for message in out
    )


def test_request_stays_so_the_trimmer_keeps_the_tool_exchanges(monkeypatch):
    out, _, _ = _compact(monkeypatch, _native(6))
    assert [m["content"] for m in out if m["role"] == "user"] == [REQUEST]
    trimmed = cc.trim_for_context(out, cc.estimate_tokens(out), reserve_tokens=100)
    assert any(m["role"] == "tool" for m in trimmed)


def test_textual_tool_results_stay_with_their_call(monkeypatch):
    out, compacted, summarizer_input = _compact(monkeypatch, _fenced(6))
    assert compacted
    wire = json.dumps(_sanitize_llm_messages(out))
    for r in range(6):
        assert f"OUT-{r}" in wire or f"OUT-{r}" in summarizer_input
    after_request = out[[m.get("content") for m in out].index(REQUEST) + 1]
    assert after_request["role"] == "assistant"


def test_one_batch_that_fills_the_run_is_left_alone(monkeypatch):
    messages = _native(1, calls=8)
    out, compacted, _ = _compact(monkeypatch, messages)
    assert not compacted
    assert out is messages


def test_record_goes_before_the_request_the_model_still_reads(monkeypatch):
    """Mid-run the stored request can be the last stored message summarized."""
    history = [ChatMessage(role, text, {"_db_id": str(i)}) for i, (role, text) in enumerate(
        [("user", "earlier"), ("assistant", "done"), ("user", REQUEST)])]
    session = Session(id="s", name="n", endpoint_url="http://127.0.0.1:1/v1", model="m",
                      history=list(history))
    messages = [m.to_dict() for m in history] + _native(6)[2:]
    out, compacted, _ = _compact(monkeypatch, messages, state := {})

    assert compacted
    assert cc.apply_compaction_state(session, state)
    assert [m.content for m in session.model_history()][1:] == [REQUEST]
    assert session.history[2].metadata.get("compacted")

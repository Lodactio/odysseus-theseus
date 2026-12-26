"""M27: replay an overflowed agent turn once, only if nothing ran after the
user's request in that turn."""

import json

import src.agent_loop as al
from tests.test_agent_rounds_exhausted import _collect, _patch_common, _types

OVERFLOW = (
    "event: error\ndata: "
    + json.dumps({
        "error": "This model's maximum context length is 6000 tokens. "
        "However, your messages resulted in 9000 tokens.",
        "status": 400,
    })
    + "\n\n"
)


def _big_history():
    msgs = [{"role": "system", "content": "You are Odysseus."}]
    for i in range(30):
        msgs.append({"role": "user", "content": f"old question {i} " + "word " * 120})
        msgs.append({"role": "assistant", "content": f"old answer {i} " + "word " * 120})
    msgs.append({"role": "user", "content": "do a long multi-step task"})
    return msgs


def _replay(messages, **overrides):
    kwargs = dict(
        tools_ran=False,
        output_emitted=False,
        already_replayed=False,
        rounds_remaining=True,
        fallback_context_length=0,
    )
    kwargs.update(overrides)
    return al._overflow_replay_messages(OVERFLOW, messages, **kwargs)


def test_replay_trims_when_nothing_ran():
    messages = _big_history()
    trimmed = _replay(messages)
    assert trimmed is not None
    assert len(trimmed) < len(messages)
    assert trimmed[-1]["content"] == "do a long multi-step task"
    assert trimmed[0]["content"] == "You are Odysseus."


def test_replay_refused_after_side_effects_or_output_or_second_time():
    messages = _big_history()
    assert _replay(messages, tools_ran=True) is None
    assert _replay(messages, output_emitted=True) is None
    assert _replay(messages, already_replayed=True) is None
    assert _replay(messages, rounds_remaining=False) is None


def test_replay_refused_for_non_overflow_error_or_no_shrink():
    messages = _big_history()
    other = 'event: error\ndata: {"error": "rate limited", "status": 429}\n\n'
    assert al._overflow_replay_messages(
        other, messages, tools_ran=False, output_emitted=False,
        already_replayed=False, rounds_remaining=True, fallback_context_length=2000,
    ) is None
    small = [{"role": "user", "content": "hi"}]
    assert _replay(small) is None


def test_window_falls_back_to_known_context_length():
    no_limit = 'event: error\ndata: {"error": "context length exceeded"}\n\n'
    messages = _big_history()
    common = dict(tools_ran=False, output_emitted=False, already_replayed=False, rounds_remaining=True)
    assert al._overflow_replay_messages(no_limit, messages, fallback_context_length=0, **common) is None
    assert al._overflow_replay_messages(no_limit, messages, fallback_context_length=2000, **common) is not None


def test_stream_agent_loop_replays_overflowed_turn_once(monkeypatch):
    _patch_common(monkeypatch)
    calls = []

    async def _fake_stream(_candidates, messages, **kwargs):
        calls.append(len(messages))
        if len(calls) == 1:
            yield OVERFLOW
            return
        yield 'data: {"delta": "Here is the answer."}\n\n'
        yield "data: [DONE]\n\n"

    monkeypatch.setattr(al, "stream_llm_with_fallback", _fake_stream, raising=False)
    raw = _collect(al.stream_agent_loop("http://x/v1", "m", _big_history(), max_rounds=3, relevant_tools={"bash"}))
    assert len(calls) == 2
    assert calls[1] < calls[0]
    assert not any(c.startswith("event: error") for c in raw)
    assert any(e.get("delta") == "Here is the answer." for e in _types(raw))


def test_stream_agent_loop_does_not_replay_after_a_tool_ran(monkeypatch):
    _patch_common(monkeypatch)
    calls = []

    async def _fake_stream(_candidates, messages, **kwargs):
        calls.append(len(messages))
        if len(calls) == 1:
            yield 'data: ' + json.dumps({"delta": '```update_plan\n{"plan":"- [ ] step"}\n```'}) + "\n\n"
            yield "data: [DONE]\n\n"
            return
        yield OVERFLOW

    monkeypatch.setattr(al, "stream_llm_with_fallback", _fake_stream, raising=False)
    raw = _collect(al.stream_agent_loop("http://x/v1", "m", _big_history(), max_rounds=4, relevant_tools={"bash"}))
    assert len(calls) == 2
    assert any(c.startswith("event: error") for c in raw)

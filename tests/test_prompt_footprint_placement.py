"""``volatile_context_placement``: per-turn memory/RAG before history (default)
or next to the latest user turn (prompt-cache friendly)."""

import pytest

from src.prompt_security import untrusted_context_message
from tests.test_kv_cache_invalidation_2927 import _build_context_harness, _install_chat_helpers_stubs


def _set_placement(monkeypatch, value):
    import src.settings as settings

    monkeypatch.setattr(
        settings,
        "get_setting",
        lambda key, default=None: value if key == "volatile_context_placement" else default,
    )


def _harness(monkeypatch, recalled):
    chat_helpers = _install_chat_helpers_stubs(monkeypatch)
    import src.user_time as user_time

    user_time.clear_user_time_context()
    monkeypatch.setattr(
        user_time, "current_datetime_context_message",
        lambda now_utc=None: {"role": "user", "content": "[Context — current date/time]\nToday."},
        raising=False,
    )
    history = [
        {"role": "user", "content": "first question"},
        {"role": "assistant", "content": "first answer"},
    ]
    sess, request, chat_handler, chat_processor = _build_context_harness(monkeypatch, chat_helpers, history)

    def preface(**kwargs):
        return [
            {"role": "system", "content": "You are Odysseus."},
            untrusted_context_message("saved memory: pinned context", "pinned fact"),
            untrusted_context_message("saved memory: retrieved context", recalled["memory"]),
            untrusted_context_message("retrieved documents", recalled["rag"]),
        ], [], []

    chat_processor.build_context_preface = preface
    return chat_helpers, sess, request, chat_handler, chat_processor


async def _turn(chat_helpers, sess, request, chat_handler, chat_processor, message):
    ctx = await chat_helpers.build_chat_context(
        sess=sess, request=request, chat_handler=chat_handler, chat_processor=chat_processor,
        message=message, session_id="s-place",
    )
    sess.messages.append({"role": "assistant", "content": "ok"})
    return ctx


def _sources(messages):
    out = []
    for m in messages:
        src = (m.get("metadata") or {}).get("source")
        out.append(src or f"{m['role']}:{str(m.get('content'))[:20]}")
    return out


@pytest.mark.asyncio
async def test_default_keeps_volatile_context_before_history(monkeypatch):
    _set_placement(monkeypatch, None)
    recalled = {"memory": "m1", "rag": "r1"}
    parts = _harness(monkeypatch, recalled)
    ctx = await _turn(*parts, "new question")
    order = _sources(ctx.messages)
    assert order.index("retrieved documents") < order.index("user:first question")
    assert ctx.volatile_context == []
    assert "retrieved documents" in _sources(ctx.preface)


def test_unknown_value_falls_back_to_default(monkeypatch):
    _set_placement(monkeypatch, "somewhere_else")
    chat_helpers = _install_chat_helpers_stubs(monkeypatch)
    assert chat_helpers.volatile_context_placement() == "before_history"


@pytest.mark.asyncio
async def test_before_latest_user_keeps_prefix_stable_across_turns(monkeypatch):
    _set_placement(monkeypatch, " Before_Latest_User ")
    recalled = {"memory": "m1", "rag": "r1"}
    parts = _harness(monkeypatch, recalled)
    ctx1 = await _turn(*parts, "second question")

    order = _sources(ctx1.messages)
    # Stable preface (incl. pinned memory), then history, then the per-turn
    # context, then the date/time note, then the latest user turn.
    assert order[:2] == ["system:You are Odysseus.", "saved memory: pinned context"]
    assert order.index("user:first question") < order.index("saved memory: retrieved context")
    assert order[-4:-2] == ["saved memory: retrieved context", "retrieved documents"]
    assert ctx1.messages[-1]["content"] == "second question"
    assert _sources(ctx1.preface) == order[:2]
    assert _sources(ctx1.volatile_context) == ["saved memory: retrieved context", "retrieved documents"]

    # Next turn recalls something different: the prefix up to the end of the
    # earlier history is byte-identical, so a prompt cache survives.
    recalled.update(memory="m2", rag="r2")
    ctx2 = await _turn(*parts, "third question")
    stable1 = ctx1.messages[:-4]
    assert ctx2.messages[: len(stable1)] == stable1
    assert "m2" in ctx2.messages[-4]["content"]


def test_split_volatile_context_preserves_order(monkeypatch):
    chat_helpers = _install_chat_helpers_stubs(monkeypatch)
    preface = [
        {"role": "system", "content": "s"},
        untrusted_context_message("web search results", "w"),
        untrusted_context_message("available skills index", "k"),
        untrusted_context_message("youtube transcript", "y"),
    ]
    stable, volatile = chat_helpers.split_volatile_context(preface)
    assert stable == [preface[0], preface[2]]
    assert volatile == [preface[1], preface[3]]
    assert chat_helpers._insert_before_latest_user([{"role": "assistant", "content": "a"}], volatile)[-1] is preface[3]


def test_volatile_context_is_associated_with_the_following_user(monkeypatch):
    from src.llm_core import _sanitize_llm_messages

    chat_helpers = _install_chat_helpers_stubs(monkeypatch)
    block = untrusted_context_message("retrieved documents", "current evidence")
    history = [
        {"role": "user", "content": "Earlier"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "read", "arguments": "{}"}}
        ]},
        {"role": "tool", "tool_call_id": "c1", "content": "Earlier result"},
        {"role": "user", "content": "Current"},
    ]
    result = _sanitize_llm_messages(chat_helpers._insert_before_latest_user(history, [block]))
    assert result[2]["content"] == "Earlier result"
    assert result[3]["content"].startswith("Current\n")
    assert "current evidence" in result[3]["content"]
    assert "association" not in block["metadata"]

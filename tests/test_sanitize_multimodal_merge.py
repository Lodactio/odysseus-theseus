"""Sanitization preserves consecutive authored turns and multimodal content."""

from src.llm_core import _sanitize_llm_messages


def test_multimodal_user_message_keeps_image_block_and_separate_turn():
    image_msg = {"role": "user", "content": [
        {"type": "text", "text": "look at this"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
    ]}
    tool_result = {"role": "user", "content": "Tool result: 42"}
    out = _sanitize_llm_messages([image_msg, tool_result])

    assert len(out) == 2
    content = out[0]["content"]
    assert isinstance(content, list)
    assert any(b.get("type") == "image_url" for b in content)
    assert out[1] == tool_result
    assert image_msg["content"] == content


def test_string_only_user_turns_remain_distinct():
    a = {"role": "user", "content": "first"}
    b = {"role": "user", "content": "second"}
    out = _sanitize_llm_messages([a, b])
    assert out == [a, b]

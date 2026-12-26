"""Pasted code and logs are material for a request, not requests of their own."""
import pytest

from src.agent_evidence import infer_completion_requirements
from src.message_text import without_pasted_blocks
from src.turn_contract import requested_capabilities

CODE = """def load(path):
    # Output tokens of the other calls (src/limits.py)
    saved = json.load(handle)
    # look up the docs online with web_search
    for row in saved:
        if row:
            send(row)
    return saved
"""


@pytest.mark.parametrize("pasted", [CODE, "```python\n" + "# search online with web_search\n" * 9 + "```\n"])
def test_pasted_code_asks_for_nothing(pasted):
    message = "why does this fail?\n\n" + pasted
    assert requested_capabilities(message) == requested_capabilities("why does this fail?")
    assert not infer_completion_requirements(message).required_artifacts


def test_a_request_beside_pasted_code_still_counts():
    message = "Write the fix to fixed.py\n\n" + CODE + "\nThen look online for the docs."
    assert infer_completion_requirements(message).required_artifacts == ("fixed.py",)
    assert "search_browser" in requested_capabilities(message)


@pytest.mark.parametrize("message", [
    "why does this fail?\n\nsave the result to out.csv",
    "Please do these:\n" + "\n".join(f"  - create file{i}.md" for i in range(10)),
    "Please do these:\n" + "\n".join(f"Then write part {i} to part{i}.md" for i in range(10)),
    "run this:\nx = 1\nprint(x)",
    "run this:\n```sh\nprintf ok; hostname\n```",
])
def test_ordinary_requests_are_read_whole(message):
    assert without_pasted_blocks(message) == message


@pytest.mark.parametrize("line", ["```x\n", "a(" + ")" * 40 + " x\n", "{" + " " * 40 + "x\n", "x\n\n\n"])
def test_reading_a_long_message_stays_proportional_to_its_length(line):
    import time

    def cost(size):
        message = line * (size // len(line))
        started = time.process_time()
        without_pasted_blocks(message)
        return time.process_time() - started

    assert cost(400_000) < cost(50_000) * 32 + 0.1


@pytest.mark.parametrize("between", [
    "search the web for the fix for this error",
    "search the web for the fix for this error\nand tell me what you find",
    "\nsearch the web for the fix for this error\n",
])
def test_a_sentence_between_two_pastes_is_still_read(between):
    block = "".join(f"    value_{i} = load({i})\n" for i in range(8))
    message = block + between + "\n" + block
    assert between.strip() in without_pasted_blocks(message)
    assert "search_browser" in requested_capabilities(message)

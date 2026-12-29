"""The follow-up probe distinguishes a correct choice from keyword overlap."""

import io
import json
import sys

from pathlib import Path

import pytest

from scripts import evaluate_c1_followup as probe
from scripts.evaluate_c1_followup import strict_answer_is_correct, strict_fixture_messages

BASELINE_FIXTURE = Path(__file__).parent / "fixtures" / "c10" / "follow_up_context_baseline_90ef6816.json"


@pytest.mark.parametrize(("finish", "answer", "correct"), [
    ("stop", "Amber.\n", True),
    ("stop", "The blue classifier broke. The amber classifier worked.", False),
    ("stop", "blue", False),
    ("length", "amber", False),
])
def test_closed_answer_probe(finish, answer, correct):
    assert strict_answer_is_correct(finish, answer) is correct


def test_strict_probe_changes_only_the_authored_question():
    authored = "Which classifier was broken?"
    context = '\n\n<Server Injected source="example">evidence</Server Injected>'
    messages = [
        {"role": "system", "content": "system"},
        {"role": "user", "content": authored + context},
        {"role": "user", "content": "trailing synthetic context"},
    ]
    result = strict_fixture_messages(messages)
    assert result[0] == messages[0]
    assert result[2] == messages[2]
    assert result[1]["content"] == authored + " Reply with one word: amber or blue." + context
    assert messages[1]["content"] == authored + context


def test_comparator_scores_both_arms_with_the_same_closed_question(monkeypatch, capsys):
    payloads = []
    replies = iter(("The blue classifier broke. Amber worked.", "Amber"))
    baseline_bytes = BASELINE_FIXTURE.read_bytes()
    monkeypatch.setattr(probe.subprocess, "check_output", lambda *args, **kwargs: baseline_bytes)
    monkeypatch.setattr(sys, "argv", ["evaluate_c1_followup.py", "--strict-answer"])

    def mock_provider(request, timeout):
        payloads.append(json.loads(request.data))
        return io.StringIO(json.dumps({"choices": [{
            "finish_reason": "stop", "message": {"content": next(replies)},
        }]}))

    monkeypatch.setattr(probe.urllib.request, "urlopen", mock_provider)
    probe.main()

    summary = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [(row["case"], row["correct_choice"], row["has_separator"]) for row in summary] == [
        ("baseline", False, True), ("candidate", True, False),
    ]
    assert len(payloads[0]["messages"]) == 12
    assert len(payloads[1]["messages"]) == 4
    assert all(body["messages"][3]["content"].startswith(
        "Which classifier was broken? Reply with one word: amber or blue."
    ) for body in payloads)
    assert "Source: current date and time" in payloads[0]["messages"][-1]["content"]
    assert '<Server Injected source="current date and time">' in payloads[1]["messages"][3]["content"]

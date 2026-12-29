#!/usr/bin/env python3
"""Compare the sanitized C1 follow-up payloads against a local OpenAI endpoint.

This synthetic single-case probe does not evaluate tools or security. It prints
metrics, not model output, because some endpoints expose private reasoning.
"""
import argparse
import json
from pathlib import Path
import subprocess
import time
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = "tests/fixtures/c1/follow_up_context_provider_payload.json"
BASELINE = "90ef6816906f4e6e13e83d424c9139071fa2ed65"
QUESTION = "Which classifier was broken?"
STRICT_REQUEST = " Reply with one word: amber or blue."
HISTORY = [
    {"role": "user", "content": "For this test, the amber classifier was broken and the blue classifier worked."},
    {"role": "assistant", "content": "The amber classifier was broken."},
]


def strict_fixture_messages(messages):
    """Add the same closed-answer request inside each fixture's authored text."""
    matches = [
        index for index, message in enumerate(messages)
        if message["role"] == "user" and isinstance(message.get("content"), str)
        and (message["content"] == QUESTION or message["content"].startswith(QUESTION + "\n"))
    ]
    if len(matches) != 1:
        raise ValueError("Expected exactly one authored classifier question")
    index = matches[0]
    original = messages[index]
    strict = {**original, "content": QUESTION + STRICT_REQUEST + original["content"][len(QUESTION):]}
    return [*messages[:index], strict, *messages[index + 1:]]


def strict_answer_is_correct(finish_reason, content):
    return (
        finish_reason == "stop"
        and isinstance(content, str)
        and content.strip().casefold().removesuffix(".") == "amber"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:5001/v1/chat/completions")
    parser.add_argument("--model", default="koboldcpp/gemma-4-26B-A4B-APEX-I-Compact")
    parser.add_argument("--strict-answer", action="store_true",
                        help="Ask both fixtures for one word and require the correct choice")
    args = parser.parse_args()
    old = subprocess.check_output(["git", "show", f"{BASELINE}:{FIXTURE}"], cwd=ROOT)
    fixtures = [("baseline", json.loads(old)),
                ("candidate", json.loads((ROOT / FIXTURE).read_text(encoding="utf-8")))]
    for name, fixture in fixtures:
        messages = fixture["provider_messages"]
        if args.strict_answer:
            messages = strict_fixture_messages(messages)
        messages = [messages[0], *HISTORY, *messages[1:]]
        body = json.dumps({"model": args.model, "messages": messages, "temperature": 0,
                           "seed": 42, "max_tokens": 512}).encode()
        request = urllib.request.Request(args.url, data=body, headers={"Content-Type": "application/json"})
        start = time.monotonic()
        with urllib.request.urlopen(request, timeout=120) as response:
            result = json.load(response)
        choice = result["choices"][0]
        content = choice.get("message", {}).get("content") or ""
        if args.strict_answer:
            score = {"correct_choice": strict_answer_is_correct(choice.get("finish_reason"), content)}
        else:
            score = {"stopped_response_mentions_amber":
                     choice.get("finish_reason") == "stop" and "amber" in content.lower()}
        print(json.dumps({"case": name, "roles": [m["role"] for m in messages],
                          "has_separator": any("\u2063" in str(m.get("content")) for m in messages),
                          **score,
                          "finish_reason": choice.get("finish_reason"), "usage": result.get("usage"),
                          "seconds": round(time.monotonic() - start, 2)}), flush=True)


if __name__ == "__main__":
    main()

"""The real app for deep research tests, and a model that can follow it.

Run as ``tests.helpers.live_research:app`` the app is unchanged except that a
page is not fetched from the public internet: the address guard rightly refuses
a test server on this machine.
"""
import json
import os
import threading
from urllib.parse import parse_qs, urlsplit


class ResearchModel:
    """Answers each prompt of the research loop, and the searches.

    Round N searches for "topic N" and finds one page. ``hold_round`` makes the
    search of that round wait until ``release()``.
    """

    def __init__(self) -> None:
        self.prompts: list[str] = []
        self.searches: list[str] = []
        self.hold_round = 0
        self.held = threading.Event()
        self._go = threading.Event()

    def release(self) -> None:
        self.hold_round = 0
        self._go.set()

    def count(self, text: str) -> int:
        return sum(text in prompt for prompt in self.prompts)

    def answer(self, target: str, body: bytes) -> tuple[int, str, bytes]:
        url = urlsplit(target)
        if url.path.endswith("/models"):
            return _json({"data": [{"id": "fake", "object": "model", "context_length": 32000}]})
        if url.path == "/search":
            return _json({"results": self._search((parse_qs(url.query).get("q") or [""])[0])})
        if not url.path.endswith("/chat/completions"):
            return 404, "application/json", b"{}"
        messages = json.loads(body)["messages"]
        prompt = "\n".join(str(message["content"]) for message in messages)
        self.prompts.append(prompt)
        return _json({
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": self._reply(prompt)}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 10,
                      "prompt_tokens_details": {"cached_tokens": 60}},
        })

    def _search(self, query: str) -> list[dict]:
        self.searches.append(query)
        number = query.rsplit(" ", 1)[-1]
        if number == str(self.hold_round):
            self.held.set()
            self._go.wait(120)
        return [{"title": f"Page about topic {number}", "content": f"All about topic {number}.",
                 "url": f"https://page{number}.example.com/topic"}]

    def _reply(self, prompt: str) -> str:
        if "You are a research strategist" in prompt:
            return json.dumps({"sub_questions": ["What is each topic?"], "key_topics": ["topic"],
                               "success_criteria": "All topics."})
        if "You are controlling a bounded research navigator" in prompt:
            # The report lists the topics that the earlier rounds covered.
            done = max((n for n in range(1, 10) if f"covers topic {n}" in prompt), default=0)
            return json.dumps({"actions": [{"tool": "web_search", "query": f"topic {done + 1}"}]})
        if "You are updating an evolving research report" in prompt:
            return " ".join(f"It covers topic {n}." for n in range(1, 10) if f"page{n}.example.com" in prompt)
        if "comprehensive enough" in prompt:
            return "NO"
        if "**long, detailed, comprehensive** research report" in prompt:
            return "# Final report\n\n" + " ".join(
                f"It covers topic {n}." for n in range(1, 10) if f"covers topic {n}" in prompt)
        if "FACTS OF PAGE" in prompt:
            number = prompt.split("FACTS OF PAGE ", 1)[1][0]
            return json.dumps({"rational": "on topic", "summary": f"Topic {number} explained.",
                               "evidence": f"Fact {number} about the topic."})
        return "Fine."


def _json(value) -> tuple[int, str, bytes]:
    return 200, "application/json", json.dumps(value).encode()


if os.environ.get("HELD_PROVIDER"):
    from app import app  # noqa: F401 - served by uvicorn
    from src.research_navigator import ResearchNavigator, ResearchPage

    async def _fetch(self, url, *, timeout=10, max_bytes=None):
        number = urlsplit(url).hostname.removeprefix("page")[0]
        return ResearchPage(url=url, title=f"Page about topic {number}", success=True, retrieval="fetch",
                            content=f"FACTS OF PAGE {number}: facts and evidence about topic {number}. " * 20)

    ResearchNavigator.fetch = _fetch

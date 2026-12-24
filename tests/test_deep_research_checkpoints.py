"""A research loop that goes on from a checkpoint, and sources it could not reach."""
import json

import pytest

from src.deep_research import DeepResearcher
from src.research_navigator import ResearchNavigator, ResearchPage
from tests.helpers.live_research import ResearchModel

QUESTION = "Compare each topic of the topic list with facts"


class _Navigator(ResearchNavigator):
    def __init__(self, broken=()):
        super().__init__()
        self.broken = broken

    async def search(self, query, *, count=10):
        number = query.rsplit(" ", 1)[-1]
        self.failed_searches.pop(query, None)
        if f"search {number}" in self.broken:
            self.failed_searches[query] = "searxng: timed out"
            return []
        return [{"title": f"Page about topic {number}", "content": f"All about topic {number}.",
                 "url": f"https://page{number}.example.com/topic"}]

    async def fetch(self, url, *, timeout=10, max_bytes=None):
        number = url.split("page", 1)[1][0]
        if f"page {number}" in self.broken:
            return ResearchPage(url=url, title="", content="", success=False, retrieval="fetch", error="HTTP 503")
        return ResearchPage(url=url, title=f"Page about topic {number}", success=True, retrieval="fetch",
                            content=f"FACTS OF PAGE {number}: facts and evidence about topic {number}. " * 20)

    async def browser_read(self, url, *, timeout=45):
        return ResearchPage(url=url, title="", content="", success=False, retrieval="browser", error="no browser")


def _researcher(model, broken=(), **kwargs):
    researcher = DeepResearcher(llm_endpoint="http://local.test/v1", llm_model="m", max_rounds=3, min_rounds=3,
                                **kwargs)
    researcher.navigator = _Navigator(broken)

    async def reply(messages, **_kwargs):
        prompt = "\n".join(str(m["content"]) for m in messages)
        model.prompts.append(prompt)
        return model._reply(prompt)

    researcher._llm = reply
    return researcher


@pytest.mark.asyncio
@pytest.mark.parametrize("after", [1, 2, 3])
async def test_a_resumed_run_ends_like_an_uninterrupted_one(after):
    saved = []

    async def save(state):
        saved.append(json.loads(json.dumps(state)))  # it must survive the database

    whole = _researcher(ResearchModel(), checkpoint_callback=save)
    expected = await whole.research(QUESTION)
    assert [state["round"] for state in saved] == [1, 2, 3]

    model = ResearchModel()
    resumed = _researcher(model)
    assert await resumed.research(QUESTION, resume_state=saved[after - 1]) == expected
    assert model.count("You are a research strategist") == 0
    assert model.count("You are controlling a bounded research navigator") == 3 - after
    for name in ("findings", "urls_fetched", "queries_used", "round_count", "research_plan", "category"):
        assert getattr(resumed, name) == getattr(whole, name), name


@pytest.mark.asyncio
async def test_time_spent_before_the_interruption_counts():
    researcher = _researcher(ResearchModel(), max_time=300)
    researcher._restore({"round": 1, "elapsed_seconds": 290})
    assert 290 <= researcher.elapsed_seconds() < 295
    assert not researcher._time_exceeded()
    researcher._restore({"round": 1, "elapsed_seconds": 301})
    assert researcher._time_exceeded()


@pytest.mark.asyncio
@pytest.mark.parametrize("broken,name,reason", [
    ("search 2", "topic 2", "searxng: timed out"),
    ("page 1", "https://page1.example.com/topic", "no browser"),
])
async def test_what_could_not_be_reached_is_listed(broken, name, reason):
    researcher = _researcher(ResearchModel(), broken={broken})
    await researcher.research(QUESTION)
    listed = {item["name"]: item["reason"] for item in researcher.unavailable_sources()}
    assert listed == {name: reason}
    assert researcher.get_stats()["Unavailable"] == 1


def test_nothing_found_says_when_sources_could_not_be_reached():
    researcher = _researcher(ResearchModel())
    assert researcher._nothing_gathered_report() == "No information could be gathered for this question."
    researcher._mark_unavailable("topic 1", "web_search", "timed out")
    report = researcher._nothing_gathered_report()
    assert "does not mean that nothing exists" in report and "topic 1: timed out" in report


@pytest.mark.asyncio
async def test_an_empty_search_is_not_a_failed_one(monkeypatch):
    from services.search import providers
    from src.search import core

    def call(provider, query, count):
        if query == "broken":
            providers._note_failure(provider, "Client error '403' for url 'https://api.test/v1?key=SECRET&q=broken'")
        return []

    monkeypatch.setattr(core, "_build_provider_chain", lambda provider: ["google_pse"])
    monkeypatch.setattr(core, "_call_provider", call)
    navigator = ResearchNavigator(search_provider="google_pse")
    assert await navigator.search("empty") == await navigator.search("broken") == []
    assert list(navigator.failed_searches) == ["broken"]
    assert "403" in navigator.failed_searches["broken"]
    assert "SECRET" not in navigator.failed_searches["broken"]


def test_a_provider_that_cannot_be_reached_is_noted(monkeypatch):
    import httpx
    from services.search import providers

    def refuse(*args, **kwargs):
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(providers.httpx, "get", refuse)
    monkeypatch.setattr(providers, "_get_provider_key", lambda *a, **k: "key", raising=False)
    monkeypatch.setattr(providers.httpx, "post", refuse)
    with providers.collect_search_failures() as failures:
        providers.serper_search("q")
    assert failures == ["serper: connection refused"]
    providers.serper_search("q")
    assert len(failures) == 1

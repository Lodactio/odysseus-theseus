import json
from types import SimpleNamespace

import pytest

from src.deep_research import DeepResearcher
from src.research_navigator import ResearchAction, ResearchNavigator, ResearchPage


class _LoopNavigator(ResearchNavigator):
    def __init__(self):
        super().__init__()
        self.searches = []
        self.fetches = []
        self.browser_reads = []

    async def search(self, query: str, *, count: int = 10):
        self.searches.append(query)
        if query == "official docs":
            return [{
                "url": "https://docs.example.com/tool/release-notes",
                "title": "Official release notes",
                "snippet": "Official documentation.",
            }]
        return [{
            "url": "https://example.com/app",
            "title": "App page",
            "snippet": "Interactive app page.",
        }]

    async def fetch(self, url: str, *, timeout: int = 10, max_bytes: int | None = None) -> ResearchPage:
        from urllib.parse import urlsplit
        self.fetches.append(url)
        if urlsplit(url).hostname == "docs.example.com":
            return ResearchPage(
                url=url,
                title="Official release notes",
                content="Official documentation with concrete facts about the question.",
                success=True,
                retrieval="fetch",
            )
        return ResearchPage(
            url=url,
            title="App page",
            content="Cookie banner Navigation Sign in Search Menu",
            success=True,
            retrieval="fetch",
        )

    async def browser_read(self, url: str, *, timeout: int = 45) -> ResearchPage:
        self.browser_reads.append(url)
        return ResearchPage(
            url=url,
            title="Rendered app page",
            content="Browser-rendered evidence with concrete facts about the question.",
            success=True,
            retrieval="browser",
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("link_has_evidence", [True, False])
async def test_fast_fact_uses_search_only_when_supplied_link_yields_no_evidence(link_has_evidence):
    source = "https://example.test/supplied"
    fallback_source = "https://example.test/fallback"
    researcher = DeepResearcher(
        llm_endpoint="http://local.test/v1", llm_model="fixture-4B", max_content_chars=4000,
    )
    queries = []

    async def planner(*_args, **_kwargs):
        return '["Sweden geography"]'

    async def search(query):
        queries.append(query)
        return [{"url": fallback_source, "title": "Sweden geography"}]

    async def read(url, *_args):
        if url == source and not link_has_evidence:
            return None
        return {"url": url, "summary": "Sweden is in Northern Europe."}

    researcher._llm = planner
    researcher._search = search
    researcher._fetch_and_extract = read

    report = await researcher.research(f"Where is Sweden? Check {source}")

    assert researcher.round_count == 1
    assert queries == ([] if link_has_evidence else ["Sweden geography"])
    assert (source if link_has_evidence else fallback_source) in report


@pytest.mark.asyncio
@pytest.mark.parametrize(("max_rounds", "stop_rounds"), [(2, []), (3, [2])])
async def test_stop_decision_runs_only_when_another_round_remains(max_rounds, stop_rounds):
    researcher = DeepResearcher(
        llm_endpoint="http://local.test/v1", llm_model="fixture",
        category="general", min_rounds=2, max_rounds=max_rounds, max_content_chars=4000,
    )
    decisions = []

    async def plan(_question):
        return "Gather evidence."

    async def actions(_question, _report, round_num):
        return [ResearchAction("web_search", {"query": f"topic {round_num}"})]

    async def acquire(_actions, _question):
        return [{"url": f"https://example.test/{researcher.round_count}", "summary": "Evidence"}]

    async def synthesize(*_args):
        return "Draft"

    async def decide(_question, _report, round_num):
        decisions.append(round_num)
        return False

    async def finalize(*_args):
        return "Final"

    researcher._create_plan = plan
    researcher._plan_research_actions = actions
    researcher._execute_research_actions = acquire
    researcher._synthesize = synthesize
    researcher._needs_more_evidence_before_stop = lambda _round: ""
    researcher._should_stop = decide
    researcher._final_report = finalize

    assert await researcher.research("Compare both topics") == "Final"
    assert decisions == stop_rounds


@pytest.mark.asyncio
@pytest.mark.parametrize(("scenario", "expected"), [
    ("analysis_failure", "analysis failed: fixture timeout"),
    ("provider_failure", "Search unavailable"),
    ("empty_search", "No information could be gathered"),
    ("mixed", "analysis failed: fixture timeout"),
])
async def test_empty_round_reports_the_stage_that_failed(monkeypatch, scenario, expected):
    monkeypatch.setattr("src.settings.get_setting", lambda _key, default=None: default)
    researcher = DeepResearcher(
        llm_endpoint="http://local.test/v1", llm_model="fixture",
        category="general", max_rounds=1, max_empty_rounds=1, max_content_chars=4000,
    )
    navigator = _LoopNavigator()

    async def search(query, *, count=10):
        if scenario == "provider_failure" or query == "failed query":
            navigator.failed_searches[query] = "provider unavailable"
            return []
        if scenario == "empty_search":
            return []
        return [{"url": "https://example.test/page", "title": "Fixture page"}]

    async def respond(messages, **_kwargs):
        if "research strategist" in messages[0]["content"]:
            return '{"sub_questions": ["What happened?"]}'
        if "bounded research navigator" in messages[0]["content"]:
            actions = [{"tool": "web_search", "query": "test query"}]
            if scenario == "mixed":
                actions.append({"tool": "web_search", "query": "failed query"})
            return json.dumps({"actions": actions})
        raise TimeoutError("fixture timeout")

    navigator.search = search
    researcher.navigator = navigator
    researcher._llm = respond

    report = await researcher.research("Explain the fixture question")

    assert expected in report
    if scenario != "provider_failure":
        assert "**Search unavailable**" not in report
    if scenario == "mixed":
        assert "failed query: provider unavailable" in report
    if scenario == "empty_search":
        assert not researcher.unavailable_sources()


@pytest.mark.asyncio
async def test_successful_empty_fallback_provider_is_not_a_search_outage(monkeypatch):
    from src.search import core, providers

    attempts = []

    def call_provider(provider, query, count):
        attempts.append(provider)
        if provider == "brave":
            providers._note_failure(provider, "fixture connection refused")
        return []

    async def call_inline(function, *args):
        return function(*args)

    monkeypatch.setattr("src.research_navigator.asyncio", SimpleNamespace(to_thread=call_inline))
    monkeypatch.setattr("src.settings.get_setting", lambda _key, default=None: default)
    monkeypatch.setattr(providers, "_get_search_settings", lambda: {})
    monkeypatch.setattr(core, "_build_provider_chain", lambda _provider: ["brave", "duckduckgo"])
    monkeypatch.setattr(core, "_call_provider", call_provider)
    researcher = DeepResearcher(
        llm_endpoint="http://local.test/v1", llm_model="fixture",
        category="general", max_rounds=1, max_empty_rounds=1, max_content_chars=4000,
    )

    async def respond(messages, **_kwargs):
        if "research strategist" in messages[0]["content"]:
            return '{"sub_questions": ["What happened?"]}'
        return '{"actions": [{"tool": "web_search", "query": "test query"}]}'

    researcher._llm = respond
    report = await researcher.research("Explain the fixture question")

    assert attempts == ["brave", "duckduckgo"]
    assert "No information could be gathered" in report
    assert not researcher.unavailable_sources()


@pytest.mark.asyncio
async def test_research_loop_continues_past_weak_fetch_and_uses_browser():
    nav = _LoopNavigator()
    researcher = DeepResearcher(
        llm_endpoint="http://local.test/v1/chat/completions",
        llm_model="local-model",
        max_rounds=3,
        min_rounds=1,
        max_urls_per_round=1,
        max_content_chars=4000,
        extraction_concurrency=1,
    )
    researcher.navigator = nav
    llm_calls = {"actions": 0}

    async def _fake_llm(messages, **kwargs):
        prompt = messages[0]["content"]
        if "You are a research strategist" in prompt:
            return json.dumps({
                "sub_questions": ["Find rendered evidence", "Verify official source"],
                "key_topics": ["rendered page", "official docs"],
                "success_criteria": "Use rendered and official evidence.",
            })
        if "Classify this research question" in prompt:
            return "general"
        if "You are controlling a bounded research navigator" in prompt:
            llm_calls["actions"] += 1
            query = "interactive app page" if llm_calls["actions"] == 1 else "official docs"
            return json.dumps({"actions": [{"tool": "web_search", "query": query}]})
        if "You are updating an evolving research report" in prompt:
            return "Synthesized report with gathered facts."
        if "You are deciding whether a research report is comprehensive enough" in prompt:
            return "YES — rendered and official evidence are both present."
        if "Write a **long, detailed, comprehensive** research report" in prompt:
            return "Final report with rendered and official evidence."

        content = messages[1]["content"]
        if "Cookie banner" in content:
            return json.dumps({
                "rational": "boilerplate",
                "summary": "No relevant information found.",
                "evidence": "",
            })
        if "Browser-rendered evidence" in content:
            return json.dumps({
                "rational": "rendered evidence",
                "summary": "Useful browser-rendered evidence.",
                "evidence": "Browser-rendered evidence with concrete facts.",
            })
        return json.dumps({
            "rational": "official evidence",
            "summary": "Useful official evidence.",
            "evidence": "Official documentation with concrete facts.",
        })

    researcher._llm = _fake_llm

    result = await researcher.research("Research the app and verify with official docs.")

    assert result == "Final report with rendered and official evidence."
    assert nav.searches == ["interactive app page", "official docs"]
    assert nav.browser_reads == ["https://example.com/app"]
    assert researcher.round_count == 2
    assert [a["query"] for a in researcher.action_trace] == [
        "interactive app page",
        "official docs",
    ]
    assert any(f["retrieval"] == "browser" for f in researcher.findings)
    assert any(f["source_kind"] == "primary" for f in researcher.findings)

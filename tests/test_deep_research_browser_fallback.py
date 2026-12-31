import asyncio
import json

import pytest

from src.deep_research import DeepResearcher
from src.research_navigator import ResearchNavigator, ResearchPage


class _FallbackNavigator(ResearchNavigator):
    def __init__(self):
        super().__init__()
        self.browser_called = False

    async def fetch(self, url: str, *, timeout: int = 10, max_bytes: int | None = None) -> ResearchPage:
        return ResearchPage(url=url, success=False, error="no readable text content")

    async def browser_read(self, url: str, *, timeout: int = 45) -> ResearchPage:
        self.browser_called = True
        return ResearchPage(
            url=url,
            title="Browser page",
            content="Browser-only evidence about the question.",
            success=True,
            retrieval="browser",
        )


class _WeakFetchNavigator(ResearchNavigator):
    def __init__(self):
        super().__init__()
        self.fetch_called = False
        self.browser_called = False

    async def fetch(self, url: str, *, timeout: int = 10, max_bytes: int | None = None) -> ResearchPage:
        self.fetch_called = True
        return ResearchPage(
            url=url,
            title="Weak fetch page",
            content="Cookie banner Navigation Sign in Search Menu",
            success=True,
            retrieval="fetch",
        )

    async def browser_read(self, url: str, *, timeout: int = 45) -> ResearchPage:
        self.browser_called = True
        return ResearchPage(
            url=url,
            title="Browser page",
            content="Browser-rendered evidence about the actual question.",
            success=True,
            retrieval="browser",
        )


class _FailingBrowserNavigator(ResearchNavigator):
    def __init__(self):
        super().__init__()
        self.browser_called = False

    async def fetch(self, url: str, *, timeout: int = 10, max_bytes: int | None = None) -> ResearchPage:
        return ResearchPage(url=url, success=False, error="fetch blocked")

    async def browser_read(self, url: str, *, timeout: int = 45) -> ResearchPage:
        self.browser_called = True
        return ResearchPage(
            url=url,
            title="Blocked browser page",
            content="",
            success=False,
            retrieval="browser",
            error="bot check",
        )


def _researcher_for_fetch(nav: ResearchNavigator) -> DeepResearcher:
    researcher = DeepResearcher.__new__(DeepResearcher)
    researcher.max_content_chars = 15000
    researcher.extraction_timeout = 30
    researcher.search_provider_override = None
    researcher.navigator = nav
    researcher.urls_fetched = set()
    researcher.analyzed_urls = [{"url": "https://example.com/app", "title": "Example App"}]
    researcher._progress = None
    return researcher


@pytest.mark.parametrize("reply", [
    None,
    "",
    "  \n ",
    '{"summary": "", "evidence": "  "}',
    "No relevant information was found on this page.",
    "I could not find anything on this page that answers the question.",
    "Nothing on this page answers the research goal.",
    "I couldn’t find anything on this page that answers the question.",
    "I cannot answer the question from this page.",
    "I couldn't find any information about the app in the source.",
    "I’m sorry, but I can’t answer the question from the provided source.",
    "I don't have enough information to answer this question.",
    "Sorry — I cannot answer the question from this source.",
    "**I cannot answer the question from this source.**",
    "N/A",
    "This page does not contain information about the app.",
    "The provided article does not contain details on the app.",
    "This provided page does not contain any information about the app.",
    '{"summary":"This page does not contain information about the app."}',
    '[{"summary": "The app opens a shared catalog."}',
    "Here is the extracted evidence: []",
    'Here is the extracted evidence: [{"summary": "First"}, {"summary": "Second"}]',
    'Here is the extracted evidence [{"summary": "First"}, {"summary": "Second"}]',
    "{'summary': 'The catalog supports imports.'}",
    "{summary: \"The catalog supports imports.\"}",
    "{“summary”: “The catalog stores product records.”}",
    "```json\n{'summary': 'The catalog supports imports.'}\n```",
    '```json\n{"summary": "First"}\n```\n```json\n{"summary": "Second"}\n```',
    '{"summary": "First"}\n```json\n{"summary": "Second"}\n```',
    '[{"summary": "First claim"}, {"summary": "Second claim"}]',
    '{"summary": [], "evidence": "A textual claim"}',
])
def test_unusable_extraction_is_not_a_finding_after_browser_recovery(monkeypatch, reply):
    monkeypatch.setattr("src.settings.get_setting", lambda key, default=None: True)
    navigator = _WeakFetchNavigator()
    researcher = _researcher_for_fetch(navigator)
    calls = []

    async def extract(messages, **_kwargs):
        calls.append(messages[1]["content"])
        return reply

    researcher._llm = extract
    finding = asyncio.run(researcher._fetch_and_extract(
        "https://example.com/app", "What does the app do?", "Example App",
    ))

    assert navigator.browser_called
    assert len(calls) == 2
    assert finding is None
    assert researcher.analyzed_urls[0]["outcome"] == "low_quality"
    rejected_reads = [
        entry["tool"] for entry in researcher.navigation_trace
        if entry["status"] == "low_quality"
    ]
    assert rejected_reads == ["web_fetch", "browser_read"]


@pytest.mark.parametrize(("reply", "summary"), [
    ("The app opens a shared catalog.", "The app opens a shared catalog."),
    ("The compiler generates boilerplate for each endpoint.", "The compiler generates boilerplate for each endpoint."),
    (
        'The catalog accepts [{"sku":"A-1"},{"sku":"B-2"}] as the import format.',
        'The catalog accepts [{"sku":"A-1"},{"sku":"B-2"}] as the import format.',
    ),
    ("The catalog carries two SKUs: [A-1] and [B-2].", "The catalog carries two SKUs: [A-1] and [B-2]."),
    ('The catalog accepts ["A-1", "B-2"] as product IDs.', 'The catalog accepts ["A-1", "B-2"] as product IDs.'),
    (
        "The local data store does not contain customer passwords.",
        "The local data store does not contain customer passwords.",
    ),
    (
        "The battery alone is insufficient to power both motors.",
        "The battery alone is insufficient to power both motors.",
    ),
    (
        '[{"summary": "The app opens a shared catalog.", "url": "https://model.example"}]',
        "The app opens a shared catalog.",
    ),
    (
        'Extracted evidence:\n```json\n{"summary": "The app opens a shared catalog."}\n```',
        "The app opens a shared catalog.",
    ),
    ('{"summary": "The app opens a shared catalog."} Extraction complete.', "The app opens a shared catalog."),
])
def test_usable_extraction_keeps_retrieved_source(monkeypatch, reply, summary):
    monkeypatch.setattr("src.settings.get_setting", lambda key, default=None: True)
    navigator = _WeakFetchNavigator()
    researcher = _researcher_for_fetch(navigator)

    async def extract(*_args, **_kwargs):
        return reply

    researcher._llm = extract
    finding = asyncio.run(researcher._fetch_and_extract(
        "https://example.com/app", "What does the app do?", "Example App",
    ))

    assert finding["url"] == "https://example.com/app"
    assert finding["summary"] == summary
    assert finding["retrieval"] == "fetch"
    assert not navigator.browser_called


@pytest.mark.parametrize("punctuation", ["-", "—"])
def test_topic_filter_rejects_unrelated_page_with_either_dash(monkeypatch, punctuation):
    monkeypatch.setattr("src.settings.get_setting", lambda key, default=None: False)
    navigator = _WeakFetchNavigator()
    researcher = _researcher_for_fetch(navigator)
    researcher.simple_research_mode = True

    async def fetch(url, **_kwargs):
        return ResearchPage(
            url=url, title="Boston weather", content=f"Boston {punctuation} cloudy today.",
            success=True, retrieval="fetch",
        )

    async def extract(*_args, **_kwargs):
        pytest.fail("An unrelated weather page reached the extraction model")

    navigator.fetch = fetch
    researcher._llm = extract
    finding = asyncio.run(researcher._fetch_and_extract(
        "https://example.com/app", "How long do Boston Terriers live?", "Boston weather",
    ))

    assert finding is None
    assert researcher.analyzed_urls[0]["outcome"] == "topic_mismatch"


@pytest.mark.parametrize("question, content", [
    ("How long do Boston Terriers live?", "Boston Terriers — this breed can live for years."),
    ("犬の寿命は？", "犬の寿命には品種による違いがあります。"),
])
def test_topic_filter_leaves_usable_pages_to_the_extractor(monkeypatch, question, content):
    monkeypatch.setattr("src.settings.get_setting", lambda key, default=None: False)
    navigator = _WeakFetchNavigator()
    researcher = _researcher_for_fetch(navigator)
    researcher.simple_research_mode = True

    async def fetch(url, **_kwargs):
        return ResearchPage(url=url, content=content, success=True, retrieval="fetch")

    async def extract(*_args, **_kwargs):
        return json.dumps({"summary": content})

    navigator.fetch = fetch
    researcher._llm = extract
    finding = asyncio.run(researcher._fetch_and_extract(
        "https://example.com/app", question, "Example App",
    ))

    assert finding["summary"] == content


def test_fetch_and_extract_uses_private_browser_when_fetch_has_no_text(monkeypatch):
    monkeypatch.setattr("src.settings.get_setting", lambda key, default=None: True)

    nav = _FallbackNavigator()
    researcher = _researcher_for_fetch(nav)

    async def _fake_llm(messages, **kwargs):
        assert "Browser-only evidence" in messages[1]["content"]
        return json.dumps({
            "rational": "browser fallback",
            "summary": "Useful browser-only evidence.",
            "evidence": "Browser-only evidence about the question.",
        })

    researcher._llm = _fake_llm

    finding = asyncio.run(researcher._fetch_and_extract(
        "https://example.com/app",
        "What does the app do?",
        "Example App",
    ))

    assert nav.browser_called is True
    assert finding["retrieval"] == "browser"
    assert finding["summary"] == "Useful browser-only evidence."
    assert researcher.analyzed_urls[0]["retrieval"] == "browser"


def test_fetch_and_extract_respects_browser_fallback_setting(monkeypatch):
    monkeypatch.setattr("src.settings.get_setting", lambda key, default=None: False)

    nav = _FallbackNavigator()
    researcher = _researcher_for_fetch(nav)

    async def _fake_llm(messages, **kwargs):
        raise AssertionError("LLM extraction should not run without readable content")

    researcher._llm = _fake_llm

    finding = asyncio.run(researcher._fetch_and_extract(
        "https://example.com/app",
        "What does the app do?",
        "Example App",
    ))

    assert finding is None
    assert nav.browser_called is False


def test_browser_fallback_failure_is_visible_to_next_planner(monkeypatch):
    monkeypatch.setattr("src.settings.get_setting", lambda key, default=None: True)

    nav = _FailingBrowserNavigator()
    researcher = _researcher_for_fetch(nav)

    async def _fake_llm(messages, **kwargs):
        raise AssertionError("LLM extraction should not run without readable content")

    researcher._llm = _fake_llm

    finding = asyncio.run(researcher._fetch_and_extract(
        "https://example.com/app",
        "What does the app do?",
        "Example App",
    ))

    assert finding is None
    assert nav.browser_called is True
    assert researcher.navigation_trace == [
        {
            "tool": "web_fetch",
            "status": "error",
            "url": "https://example.com/app",
            "title": "Example App",
            "retrieval": "fetch",
            "error": "fetch blocked",
        },
        {
            "tool": "browser_read",
            "status": "error",
            "url": "https://example.com/app",
            "title": "Example App",
            "retrieval": "browser",
            "error": "bot check",
        },
    ]
    summary = researcher._navigation_trace_summary()
    assert "browser_read https://example.com/app -> error; bot check" in summary


def test_fetch_and_extract_uses_private_browser_when_text_extraction_is_weak(monkeypatch):
    monkeypatch.setattr("src.settings.get_setting", lambda key, default=None: True)

    nav = _WeakFetchNavigator()
    researcher = _researcher_for_fetch(nav)
    calls = []

    async def _fake_llm(messages, **kwargs):
        calls.append(messages[1]["content"])
        if "Cookie banner" in messages[1]["content"]:
            return json.dumps({
                "rational": "boilerplate",
                "summary": "No relevant information found.",
                "evidence": "",
            })
        return json.dumps({
            "rational": "browser fallback",
            "summary": "Useful browser-rendered evidence.",
            "evidence": "Browser-rendered evidence about the actual question.",
        })

    researcher._llm = _fake_llm

    finding = asyncio.run(researcher._fetch_and_extract(
        "https://example.com/app",
        "What does the app do?",
        "Example App",
    ))

    assert nav.fetch_called is True
    assert nav.browser_called is True
    assert len(calls) == 2
    assert finding["retrieval"] == "browser"
    assert finding["summary"] == "Useful browser-rendered evidence."
    assert researcher.analyzed_urls[0]["retrieval"] == "browser"
    assert researcher.navigation_trace[0]["tool"] == "web_fetch"
    assert researcher.navigation_trace[0]["status"] == "low_quality"
    assert researcher.navigation_trace[-1]["tool"] == "browser_read"
    assert researcher.navigation_trace[-1]["status"] == "ok"

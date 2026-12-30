"""Slice 2 tests: search query fidelity and truthful fetch/browser recovery (Part of #290)."""
from __future__ import annotations

import asyncio
from unittest.mock import patch

import src.deep_research as dr
from services.search import query as search_query
from src.research_navigator import ResearchNavigator, ResearchPage


def test_enhance_query_preserves_geography_and_boolean_or():
    raw = "Northern Island or Southern Island monthly fee"
    enhanced, site = search_query.enhance_query(raw)
    assert enhanced == raw
    assert site is None
    assert "AND" not in enhanced
    assert '"Northern" OR "Island"' not in enhanced


def test_enhance_query_normalizes_whitespace_and_keeps_site_filter():
    raw = "  San   Francisco   ferry   schedule  site:agency.invalid  "
    enhanced, site = search_query.enhance_query(raw)
    assert enhanced == "San Francisco ferry schedule site:agency.invalid"
    assert site == "agency.invalid"


def test_adapt_query_for_provider_brave_avoids_duplicate_after_operator():
    result = search_query.adapt_query_for_provider(
        "Northern Island or Southern Island pricing",
        provider="brave",
        time_filter="month",
    )
    assert result["original_query"] == "Northern Island or Southern Island pricing"
    assert result["submitted_query"] == "Northern Island or Southern Island pricing"
    assert "after:" not in result["submitted_query"]
    assert result["adaptation_reason"] == "time_filter_via_provider_param"

    generic = search_query.adapt_query_for_provider(
        "Northern Island or Southern Island pricing",
        provider="searxng",
        time_filter="month",
    )
    assert generic["submitted_query"] == "Northern Island or Southern Island pricing after:m"
    assert generic["adapted"] is True

    empty_q = search_query.adapt_query_for_provider("", provider="searxng", time_filter="month")
    assert empty_q["submitted_query"] == ""
    assert empty_q["adapted"] is False


def test_normalize_fetch_page_handles_malformed_empty_challenge_and_redirected_pages():
    malformed = ResearchNavigator._normalize_fetch_page("https://a.invalid", "not-a-dict")
    assert malformed.success is False
    assert malformed.failure_kind == "malformed_fetch_result"
    assert malformed.retryable is False

    empty = ResearchNavigator._normalize_fetch_page(
        "https://b.invalid", {"success": True, "content": "   ", "status_code": 200}
    )
    assert empty.success is False
    assert empty.error == "no readable text content"
    assert empty.status_code == 200

    challenge = ResearchNavigator._normalize_fetch_page(
        "https://d.invalid", {"success": False, "error": "blocked", "error_kind": "access_challenge"}
    )
    assert challenge.success is False
    assert challenge.failure_kind == "access_challenge"
    assert challenge.retryable is False

    redirected = ResearchNavigator._normalize_fetch_page(
        "https://c.invalid/old",
        {
            "success": True,
            "content": "Actual content",
            "final_url": "https://c.invalid/new",
            "status_code": 200,
        },
    )
    assert redirected.success is True
    assert redirected.final_url == "https://c.invalid/new"
    assert redirected.redirected is True


def test_browser_read_caches_non_retryable_capability_denial():
    calls = 0

    class _DeniedBrowserTool:
        async def execute(self, payload, ctx):
            nonlocal calls
            calls += 1
            return {
                "exit_code": 1,
                "error": "local-launch mode cannot bind captured page",
                "failure_kind": "browser_page_authority_unavailable",
                "retryable": False,
                "executed": False,
            }

    nav = ResearchNavigator()
    with patch("src.agent_tools.web_tools.PrivateBrowserTool", _DeniedBrowserTool):
        first = asyncio.run(nav.browser_read("https://one.invalid"))
        second = asyncio.run(nav.browser_read("https://two.invalid"))

    assert calls == 1
    assert first.success is False
    assert first.failure_kind == "browser_page_authority_unavailable"
    assert first.retryable is False
    assert second.success is False
    assert second.failure_kind == "browser_page_authority_unavailable"
    assert second.retryable is False


def test_fetch_and_extract_skips_redundant_browser_fallback_after_denial():
    browser_calls = 0

    class _Nav(ResearchNavigator):
        async def fetch(self, url, *, timeout=10, max_bytes=None):
            return ResearchPage(url=url, success=False, error="HTTP 403", status_code=403)

        async def browser_read(self, url, *, timeout=45):
            nonlocal browser_calls
            browser_calls += 1
            self.browser_unavailable_reason = "browser authority unavailable"
            return ResearchPage(
                url=url,
                success=False,
                retrieval="browser",
                error=self.browser_unavailable_reason,
                failure_kind="browser_page_authority_unavailable",
                retryable=False,
            )

    r = dr.DeepResearcher.__new__(dr.DeepResearcher)
    r.max_content_chars = 15000
    r.extraction_timeout = 30
    r.search_provider_override = None
    r.navigator = _Nav()
    r.urls_fetched = set()
    r.analyzed_urls = [
        {"url": "https://one.invalid", "title": "One"},
        {"url": "https://two.invalid", "title": "Two"},
    ]
    r.navigation_trace = []
    r.unavailable = {}
    r._progress = None

    with patch("src.settings.get_setting", return_value=True):
        assert asyncio.run(r._fetch_and_extract("https://one.invalid", "q", "One")) is None
        assert asyncio.run(r._fetch_and_extract("https://two.invalid", "q", "Two")) is None

    assert browser_calls == 1
    assert r.analyzed_urls[0]["outcome"] == "fetch_error"
    assert r.analyzed_urls[1]["outcome"] == "fetch_error"
    assert "https://one.invalid" in r.unavailable
    assert "https://two.invalid" in r.unavailable
    assert all(item.get("status") == "browser_unavailable" for item in r.navigation_trace if item.get("tool") == "browser_read")
    assert all(item.get("retryable") is False for item in r.navigation_trace if item.get("tool") == "browser_read")


def test_retryable_failure_trace_omits_retryable_key_and_no_double_browser_read():
    browser_calls = 0

    class _Nav(ResearchNavigator):
        async def fetch(self, url, *, timeout=10, max_bytes=None):
            return ResearchPage(url=url, success=False, error="fetch blocked")

        async def browser_read(self, url, *, timeout=45):
            nonlocal browser_calls
            browser_calls += 1
            return ResearchPage(url=url, success=False, retrieval="browser", error="bot check")

    r = dr.DeepResearcher.__new__(dr.DeepResearcher)
    r.max_content_chars = 15000
    r.extraction_timeout = 30
    r.search_provider_override = None
    r.navigator = _Nav()
    r.urls_fetched = set()
    r.analyzed_urls = [{"url": "https://one.invalid", "title": "One"}]
    r.navigation_trace = []
    r.unavailable = {}
    r._progress = None

    with patch("src.settings.get_setting", return_value=True):
        assert asyncio.run(r._fetch_and_extract("https://one.invalid", "q", "One")) is None
    assert r.navigation_trace == [
        {
            "tool": "web_fetch",
            "status": "error",
            "url": "https://one.invalid",
            "title": "One",
            "retrieval": "fetch",
            "error": "fetch blocked",
        },
        {
            "tool": "browser_read",
            "status": "error",
            "url": "https://one.invalid",
            "title": "One",
            "retrieval": "browser",
            "error": "bot check",
        },
    ]
    assert browser_calls == 1

    browser_calls = 0
    r.navigation_trace = []
    with patch("src.settings.get_setting", return_value=True):
        assert asyncio.run(r._fetch_and_extract("https://one.invalid", "q", "One", prefer_browser=True)) is None
    assert browser_calls == 1


def test_submitted_query_recorded_when_adapted_and_outcome_updated_after_browser_fallback():
    class _SearchNav(ResearchNavigator):
        async def search(self, query, *, count=10):
            self.last_submitted_queries[query] = "adapted query site:vendor.invalid"
            self.providers_used = ["searxng"]
            return [{"url": "https://vendor.invalid", "title": "Vendor"}]

    r = dr.DeepResearcher.__new__(dr.DeepResearcher)
    r.navigator = _SearchNav()
    r.providers_used = []
    r.navigation_trace = []
    r.unavailable = {}
    r.search_provider_override = None
    r.session_id = "s1"

    hits = asyncio.run(r._search("  adapted   query  site:vendor.invalid  "))
    assert len(hits) == 1
    assert r.navigation_trace[-1]["submitted_query"] == "adapted query site:vendor.invalid"

    # Exercise real ResearchNavigator.search(): sent query matches last_submitted_queries,
    # and stale entries are cleared before a new search.
    import contextlib, sys, types

    sent: list[tuple[str, str]] = []
    providers_mod = types.ModuleType("src.search.providers")
    providers_mod._get_search_settings = lambda: {"search_provider": "searxng"}
    providers_mod.collect_search_failures = lambda: contextlib.nullcontext([])
    core_mod = types.ModuleType("src.search.core")
    core_mod._build_provider_chain = lambda provider: ["searxng"]
    core_mod._call_provider = lambda provider, q, count: (
        sent.append((provider, q)) or [{"url": "https://vendor.invalid", "title": "V"}]
    )
    nav = ResearchNavigator()
    raw_q = "  Northern   Island  site:vendor.invalid  "
    nav.last_submitted_queries[raw_q] = "stale-value"
    with patch.dict(sys.modules, {"src.search.providers": providers_mod, "src.search.core": core_mod}):
        nav_hits = asyncio.run(nav.search(raw_q, count=5))
    assert len(nav_hits) == 1
    assert sent == [("searxng", "Northern Island site:vendor.invalid")]
    assert nav.last_submitted_queries[raw_q] == "Northern Island site:vendor.invalid"

    # Outcome transitions cleanly after fetch fails and browser fallback succeeds.
    class _RecoverNav(ResearchNavigator):
        async def fetch(self, url, *, timeout=10, max_bytes=None):
            return ResearchPage(url=url, success=False, error="HTTP 403")

        async def browser_read(self, url, *, timeout=45):
            return ResearchPage(url=url, title="Recovered", content="Real content about northern island.", success=True, retrieval="browser")

    r2 = dr.DeepResearcher.__new__(dr.DeepResearcher)
    r2.max_content_chars = 15000
    r2.extraction_timeout = 30
    r2.search_provider_override = None
    r2.navigator = _RecoverNav()
    r2.urls_fetched = set()
    r2.analyzed_urls = [{"url": "https://one.invalid", "title": "One"}]
    r2.navigation_trace = []
    r2.unavailable = {}
    r2._progress = None
    r2.simple_research_mode = True

    # topic_mismatch updates outcome instead of leaving stale fetch_error
    with patch("src.settings.get_setting", return_value=True):
        assert asyncio.run(r2._fetch_and_extract("https://one.invalid", "quantum optics laser", "One")) is None
    assert r2.analyzed_urls[0]["outcome"] == "topic_mismatch"

    # extraction_error updates outcome instead of leaving stale fetch_error
    async def _boom(*args, **kwargs):
        raise RuntimeError("llm down")

    r2._llm = _boom
    r2.analyzed_urls = [{"url": "https://one.invalid", "title": "One"}]
    with patch("src.settings.get_setting", return_value=True):
        assert asyncio.run(r2._fetch_and_extract("https://one.invalid", "northern island", "One")) is None
    assert r2.analyzed_urls[0]["outcome"] == "extraction_error"

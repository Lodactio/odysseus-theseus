"""Research navigation primitives.

Deep Research historically had its own narrow Search -> Fetch path.  This
module gives the research engine a small normalized surface for richer web
navigation while still reusing Odysseus' existing web tooling.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import urllib.parse
from dataclasses import dataclass
from typing import Any

from src.tool_output_limit import tool_output_chars

logger = logging.getLogger(__name__)


# Reasons kept for one failed search.
_MAX_FAILURE_CHARS = 500
_DEFAULT_SEARCH_COUNT = 10
_DEFAULT_FETCH_TIMEOUT_SECONDS = 10
_BROWSER_READ_TIMEOUT_SECONDS = 45


@dataclass(frozen=True)
class ResearchAction:
    """A bounded navigation action the research planner can request."""

    tool: str
    args: dict[str, Any]


@dataclass
class ResearchPage:
    """Normalized readable page content for research extraction."""

    url: str
    title: str = ""
    content: str = ""
    og_image: str = ""
    success: bool = False
    retrieval: str = "fetch"
    error: str = ""
    failure_kind: str = ""
    retryable: bool = True
    final_url: str = ""
    redirected: bool = False
    status_code: int | None = None


@dataclass(frozen=True)
class ResearchSourceAssessment:
    """Simple quality metadata for a gathered research source."""

    kind: str
    score: int
    reason: str


def parse_research_actions(text: str, *, allowed_tools: set[str] | None = None) -> list[ResearchAction]:
    """Parse a model reply into bounded research actions.

    Accepts either a JSON array directly or an object with an ``actions`` array.
    This is intentionally small and strict so a later model-planned research
    loop can be added without giving the research model arbitrary tool access.
    """
    allowed = allowed_tools or {
        "web_search",
        "web_fetch",
        "browser_open",
        "browser_read",
        "browser_snapshot",
        "private_browser",
    }
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = raw.removeprefix("```json").removeprefix("```").strip()
        if raw.endswith("```"):
            raw = raw[:-3].strip()
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if isinstance(parsed, dict):
        parsed = parsed.get("actions")
    if not isinstance(parsed, list):
        return []
    actions: list[ResearchAction] = []
    for item in parsed:
        if not isinstance(item, dict):
            continue
        has_tool_field = "tool" in item
        tool = str(item.get("tool") or item.get("action") or "").strip()
        if tool not in allowed:
            continue
        args = item.get("args")
        if not isinstance(args, dict):
            excluded = {"tool"} if has_tool_field else {"action"}
            args = {k: v for k, v in item.items() if k not in excluded}
        actions.append(ResearchAction(tool=tool, args=args))
    return actions


def assess_source(url: str, *, title: str = "", retrieval: str = "", summary: str = "") -> ResearchSourceAssessment:
    """Estimate source usefulness for planning and reporting.

    This is deliberately coarse. The model still judges evidence content; this
    only gives the planner a compact map of whether it has official/primary
    sources or mostly secondary/search-result material.
    """
    parsed = urllib.parse.urlparse(str(url or ""))
    host = (parsed.netloc or parsed.path.split("/", 1)[0]).lower().removeprefix("www.")
    path = (parsed.path or "").lower()
    text = " ".join([host, path, str(title or ""), str(summary or "")]).lower()
    retrieval = (retrieval or "fetch").lower()

    kind = "secondary"
    score = 55
    reason = "secondary web source"

    if host.endswith((".gov", ".edu", ".ac.uk")) or ".gov." in host:
        kind, score, reason = "official", 90, "government/academic domain"
    elif any(part in host for part in ("github.com", "huggingface.co", "docs.", "developer.", "support.")):
        kind, score, reason = "primary", 82, "primary project/vendor source"
    elif any(token in text for token in ("official", "documentation", "docs", "release notes", "press release")):
        kind, score, reason = "primary", 78, "primary-source wording"
    elif any(part in host for part in ("reddit.com", "quora.com", "stackoverflow.com", "news.ycombinator.com")):
        kind, score, reason = "community", 45, "community/forum source"
    elif any(token in text for token in ("affiliate", "coupon", "best-", "top-", "review")):
        kind, score, reason = "commercial", 40, "commercial/listicle source"

    if retrieval == "browser":
        score = min(100, score + 5)
        reason += "; browser-read"
    if not str(summary or "").strip():
        score = max(10, score - 20)
        reason += "; weak extraction"

    return ResearchSourceAssessment(kind=kind, score=score, reason=reason)


def _failure_text(failures: list[str]) -> str:
    # An HTTP error quotes the request URL, and some providers take the API key
    # in its query string.
    text = "; ".join(dict.fromkeys(failures))
    return re.sub(r"\?[^\s'\"]+", "", text)[:_MAX_FAILURE_CHARS]


class ResearchNavigator:
    """Small web-navigation facade used by Deep Research.

    It delegates to the same search/fetch/browser implementations the chat
    agent uses, but normalizes results for the research extraction pipeline.
    """

    def __init__(
        self,
        *,
        progress_callback=None,
        session_id: str = "",
        search_provider: str | None = None,
    ) -> None:
        self._progress = progress_callback
        self.session_id = session_id
        self.search_provider = (search_provider or "").strip()
        self.providers_used: list[str] = []
        self.last_search_error = ""
        # Why a query got no answer, for the searches that failed. A search that
        # worked and found nothing is not in it.
        self.failed_searches: dict[str, str] = {}
        self.last_submitted_queries: dict[str, str] = {}
        self.browser_fetches = 0
        # Set when the browser producer reports a non-retryable capability
        # denial so later fallback calls in the same run fail truthfully
        # without repeating denied invocations.
        self.browser_unavailable_reason = ""

    async def search(self, query: str, *, count: int = _DEFAULT_SEARCH_COUNT) -> list[dict[str, Any]]:
        """Run a provider-chain web search and return structured results."""
        self.failed_searches.pop(query, None)
        self.last_submitted_queries.pop(query, None)
        try:
            from src.search.providers import _get_search_settings, collect_search_failures
            from src.search.core import _build_provider_chain, _call_provider
            from services.search.query import adapt_query_for_provider

            settings = _get_search_settings()
            provider = self.search_provider or (settings.get("research_search_provider") or "").strip()
            if not provider:
                provider = settings.get("search_provider", "searxng")
            if provider == "disabled":
                logger.info("Search is disabled for research")
                self.last_search_error = "web search is turned off"
                self.failed_searches[query] = self.last_search_error
                return []

            chain = _build_provider_chain(provider)
            provider_answered = False
            failures: list[str] = []
            for prov in chain:
                try:
                    adapted = adapt_query_for_provider(query, provider=prov)
                    submitted_query = str(adapted["submitted_query"])
                    self.last_submitted_queries[query] = submitted_query
                    with collect_search_failures() as provider_failures:
                        try:
                            results = await asyncio.to_thread(_call_provider, prov, submitted_query, count)
                        finally:
                            failures.extend(provider_failures)
                    if results:
                        if prov not in self.providers_used:
                            self.providers_used.append(prov)
                        return results
                    if not provider_failures:
                        provider_answered = True
                except Exception as e:
                    logger.warning("Research search provider %s failed: %s", prov, e)
                    failures.append(f"{prov}: {e}")
            if failures and not provider_answered:
                self.last_search_error = _failure_text(failures)
                self.failed_searches[query] = self.last_search_error
            else:
                self.last_search_error = "no results from search provider(s): " + (
                    ", ".join(chain) if chain else provider
                )
                if failures:
                    self.last_search_error += f"; some providers failed: {_failure_text(failures)}"
            return []
        except Exception as e:
            logger.error("Research search failed for %r: %s", query, e)
            self.last_search_error = str(e)
            self.failed_searches[query] = str(e)
            return []

    async def fetch(self, url: str, *, timeout: int = _DEFAULT_FETCH_TIMEOUT_SECONDS, max_bytes: int | None = None) -> ResearchPage:
        """Fetch readable text from a URL using Odysseus' web fetcher."""
        try:
            from src.search.content import fetch_webpage_content

            kwargs: dict[str, Any] = {"timeout": timeout}
            if max_bytes is not None:
                kwargs["max_bytes"] = max_bytes
            page = await asyncio.to_thread(fetch_webpage_content, url, **kwargs)
        except Exception as e:
            return ResearchPage(url=url, success=False, error=str(e))
        return self._normalize_fetch_page(url, page)

    async def browser_read(self, url: str, *, timeout: int = _BROWSER_READ_TIMEOUT_SECONDS) -> ResearchPage:
        """Read a JS-heavy page through the private browser tool."""
        if self.browser_unavailable_reason:
            return ResearchPage(
                url=url,
                success=False,
                retrieval="browser",
                error=self.browser_unavailable_reason,
                failure_kind="browser_page_authority_unavailable",
                retryable=False,
            )
        from src.agent_tools.web_tools import PrivateBrowserTool

        if self._progress:
            self._progress({"phase": "navigating", "url": url, "title": url})
        tool = PrivateBrowserTool()
        result = await tool.execute(
            json.dumps({"action": "read", "url": url, "timeout_ms": int(timeout * 1000)}),
            {"session_id": self.session_id or "research"},
        )
        output = str(result.get("output") or "").strip()
        if result.get("exit_code") != 0 or not output:
            error = str(result.get("error") or output or "browser returned no readable content")
            failure_kind = str(result.get("failure_kind") or "")
            retryable = bool(result.get("retryable", True))
            if failure_kind == "browser_page_authority_unavailable" and not retryable:
                self.browser_unavailable_reason = error
            return ResearchPage(
                url=url,
                success=False,
                retrieval="browser",
                error=error,
                failure_kind=failure_kind,
                retryable=retryable,
            )
        self.browser_fetches += 1
        return ResearchPage(
            url=url,
            title=url,
            content=output[:tool_output_chars()],
            success=True,
            retrieval="browser",
        )

    @staticmethod
    def _normalize_fetch_page(url: str, page: Any) -> ResearchPage:
        if not isinstance(page, dict):
            return ResearchPage(
                url=url,
                success=False,
                error="fetch returned non-object result",
                failure_kind="malformed_fetch_result",
                retryable=False,
            )
        content = str(page.get("content") or "").strip()
        success = bool(page.get("success") and content)
        error = str(page.get("error") or "")
        if not success and not error:
            error = "no readable text content"
        final_url = str(page.get("final_url") or "")
        redirected = bool(page.get("redirected") or (final_url and final_url != url))
        raw_status = page.get("status_code")
        status_code = raw_status if isinstance(raw_status, int) and not isinstance(raw_status, bool) else None
        # Bridge content fetcher's `error_kind` (e.g., "access_challenge") into failure_kind.
        failure_kind = str(page.get("failure_kind") or page.get("error_kind") or "")
        retryable = bool(page.get("retryable", True))
        if failure_kind == "access_challenge" and "retryable" not in page:
            retryable = False
        return ResearchPage(
            url=url,
            title=str(page.get("title") or ""),
            content=content,
            og_image=str(page.get("og_image") or ""),
            success=success,
            retrieval="fetch",
            error=error,
            failure_kind=failure_kind,
            retryable=retryable,
            final_url=final_url,
            redirected=redirected,
            status_code=status_code,
        )

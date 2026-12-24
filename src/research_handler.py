# src/research_handler.py
"""Handler for research service integration with expandable UI support.

Uses the IterResearch-style DeepResearcher (LLM-in-the-loop) as the primary
engine, falling back to the legacy ResearchOrchestrator or basic web search
if needed.

Includes a task registry so research survives page refreshes and can be cancelled.
"""
import asyncio
import json
import logging
import re
import threading
import time
from pathlib import Path
from typing import Optional, Dict

from src.llm_timeouts import quick_llm_timeout
from src.provider_wait import provider_wait
from src.research_utils import normalize_report_markdown, strip_thinking, is_low_quality
from src.constants import DEEP_RESEARCH_DIR
from src.settings import DEFAULT_SETTINGS

logger = logging.getLogger(__name__)

RESEARCH_DATA_DIR = Path(DEEP_RESEARCH_DIR)
_RESEARCH_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9-]{1,128}$")

# Deep-research job states (in-memory entry and saved report "status";
# read by routes.research.research_routes and services.research.research_handler)
RESEARCH_STATUS_RUNNING = "running"
RESEARCH_STATUS_DONE = "done"
RESEARCH_STATUS_ERROR = "error"
RESEARCH_STATUS_CANCELLED = "cancelled"
RESEARCH_STATUSES = frozenset({RESEARCH_STATUS_RUNNING, RESEARCH_STATUS_DONE, RESEARCH_STATUS_ERROR, RESEARCH_STATUS_CANCELLED})
RESEARCH_FINISHED_STATUSES = frozenset({RESEARCH_STATUS_DONE, RESEARCH_STATUS_ERROR, RESEARCH_STATUS_CANCELLED})

_SEARCH_CONTINUATIONS = {
    "search",
    "search this",
    "can you search",
    "can you search this",
    "please search",
    "look it up",
    "look this up",
    "web search",
    "use web",
    "search online",
}


# Legacy research engine fallback.
_LEGACY_MAX_SEARCHES = 12
_LEGACY_MAX_CONTENT_PER_PAGE = 15000
# Query synthesis, plan preview and endpoint probe LLM calls.
_QUERY_SYNTH_TEMPERATURE = 0.1
_QUERY_SYNTH_MAX_TOKENS = 200
# Floor for the query-synthesis call; research_query_timeout_seconds raises it.
_QUERY_SYNTH_TIMEOUT_SECONDS = 15
_PLAN_TEMPERATURE = 0.3
_PLAN_MAX_TOKENS = 1024
# Floor for the plan-preview call; research_planning_timeout_seconds raises it.
_PLAN_TIMEOUT_SECONDS = 30
_PROBE_MAX_TOKENS = 5
_PROBE_TIMEOUT_SECONDS = 15
_MIN_QUERY_CHARS = 5
# Research run defaults; max_rounds is a safety cap, the model normally
# stops earlier. _DEFAULT_MAX_TIME_SECONDS is also the floor of the research
# round budget derived from research_run_timeout_seconds.
_DEFAULT_MAX_TIME_SECONDS = 300
_DEFAULT_MAX_ROUNDS = 20
# Bounds for the research_run_timeout_seconds setting (0 means no cap).
_DEFAULT_RUN_TIMEOUT_SECONDS = 1800
_MIN_RUN_TIMEOUT_SECONDS = 60
MAX_RUN_TIMEOUT_SECONDS = 86400
# Share of the hard run timeout (and at least this many seconds) kept back
# from the research rounds for the last synthesis and the final report.
_REPORT_MARGIN_FRACTION = 0.25
_MIN_REPORT_MARGIN_SECONDS = 120
# Research round budget when the run has no hard timeout (setting 0): the
# longest budget a capped run may have, so "no cap" is never tighter than a cap.
_UNCAPPED_RUN_MAX_TIME_SECONDS = MAX_RUN_TIMEOUT_SECONDS
# Fallbacks for the research_* stage settings when a value is unusable.
_DEFAULT_MAX_REPORT_TOKENS = DEFAULT_SETTINGS["research_max_tokens"]
_DEFAULT_EXTRACTION_TIMEOUT_SECONDS = 90
_DEFAULT_EXTRACTION_CONCURRENCY = 3


def _bounded_int(value, *, default: int, minimum: int, maximum: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return max(minimum, min(maximum, n))


def resolve_run_timeout() -> Optional[int]:
    """Hard wall-clock cap for one research run from research_run_timeout_seconds.

    0 (or less) means no cap and returns None; any other value is bounded to
    [_MIN_RUN_TIMEOUT_SECONDS, MAX_RUN_TIMEOUT_SECONDS].
    """
    from src.settings import get_setting
    try:
        raw_timeout = int(get_setting("research_run_timeout_seconds", _DEFAULT_RUN_TIMEOUT_SECONDS))
    except (TypeError, ValueError, OverflowError):
        raw_timeout = _DEFAULT_RUN_TIMEOUT_SECONDS
    if raw_timeout <= 0:
        return None
    return _bounded_int(
        raw_timeout,
        default=_DEFAULT_RUN_TIMEOUT_SECONDS,
        minimum=_MIN_RUN_TIMEOUT_SECONDS,
        maximum=MAX_RUN_TIMEOUT_SECONDS,
    )


def default_max_time(hard_timeout: Optional[int]) -> int:
    """Research round budget (max_time) for a run with this hard timeout.

    Keeps a margin for the final synthesis and report, never drops below the
    historical 300 s default, and uses the largest allowed budget when uncapped.
    """
    if hard_timeout is None or hard_timeout <= 0:
        return _UNCAPPED_RUN_MAX_TIME_SECONDS
    margin = max(_MIN_REPORT_MARGIN_SECONDS, int(hard_timeout * _REPORT_MARGIN_FRACTION))
    return max(_DEFAULT_MAX_TIME_SECONDS, int(hard_timeout) - margin)


def resolve_research_settings(
    extraction_timeout: Optional[int] = None,
    extraction_concurrency: Optional[int] = None,
) -> Dict[str, int]:
    """Resolve the research_* stage settings once, with bounded, crash-proof reads.

    Explicit arguments override the stored extraction settings. Returns
    max_report_tokens, extraction_timeout, extraction_concurrency,
    planning_timeout and query_timeout, ready for DeepResearcher.
    """
    from src.deep_research import (
        MAX_EXTRACTION_CONCURRENCY, MAX_STAGE_TIMEOUT_SECONDS, MIN_STAGE_TIMEOUT_SECONDS,
    )
    from src.settings import get_setting

    try:
        max_report_tokens = int(get_setting("research_max_tokens", _DEFAULT_MAX_REPORT_TOKENS))
    except (TypeError, ValueError, OverflowError):
        max_report_tokens = _DEFAULT_MAX_REPORT_TOKENS
    _extraction_timeout = _bounded_int(
        extraction_timeout if extraction_timeout is not None
        else get_setting("research_extraction_timeout_seconds", _DEFAULT_EXTRACTION_TIMEOUT_SECONDS),
        default=_DEFAULT_EXTRACTION_TIMEOUT_SECONDS,
        minimum=MIN_STAGE_TIMEOUT_SECONDS,
        maximum=MAX_STAGE_TIMEOUT_SECONDS,
    )
    _extraction_concurrency = _bounded_int(
        extraction_concurrency if extraction_concurrency is not None
        else get_setting("research_extraction_concurrency", _DEFAULT_EXTRACTION_CONCURRENCY),
        default=_DEFAULT_EXTRACTION_CONCURRENCY,
        minimum=1,
        maximum=MAX_EXTRACTION_CONCURRENCY,
    )
    planning_timeout = _bounded_int(
        get_setting("research_planning_timeout_seconds", _extraction_timeout),
        default=_extraction_timeout,
        minimum=MIN_STAGE_TIMEOUT_SECONDS,
        maximum=MAX_STAGE_TIMEOUT_SECONDS,
    )
    query_timeout = _bounded_int(
        get_setting("research_query_timeout_seconds", _extraction_timeout),
        default=_extraction_timeout,
        minimum=MIN_STAGE_TIMEOUT_SECONDS,
        maximum=MAX_STAGE_TIMEOUT_SECONDS,
    )
    return {
        "max_report_tokens": max_report_tokens,
        "extraction_timeout": _extraction_timeout,
        "extraction_concurrency": _extraction_concurrency,
        "planning_timeout": planning_timeout,
        "query_timeout": query_timeout,
    }


def _format_probe_failure(model: str, exc: Exception) -> str:
    """Turn a failed research model probe into a user-facing message."""
    detail = getattr(exc, "detail", None)
    status = getattr(exc, "status_code", None)
    err = str(detail if detail is not None else exc).strip()

    if status in {401, 403} or "401" in err or "API key" in err or "Unauthorized" in err:
        return f"Model '{model}' requires an API key. Check your endpoint configuration."

    if status and err:
        return f"Model '{model}' probe failed: {err}"

    if err:
        return f"Cannot reach model '{model}' — {err}"

    return f"Cannot reach model '{model}' — check that the endpoint is running and accessible."


def _research_json_path(session_id: str) -> Optional[Path]:
    if not isinstance(session_id, str) or not _RESEARCH_SESSION_ID_RE.fullmatch(session_id):
        return None
    root = RESEARCH_DATA_DIR.resolve()
    path = (RESEARCH_DATA_DIR / f"{session_id}.json").resolve()
    try:
        path.relative_to(root)
    except ValueError:
        return None
    return path


class ResearchHandler:
    """Handles research service operations with iterative deep research."""

    # Orders saving a report against the purge of its owner's account.
    _save_lock = threading.Lock()

    def __init__(self):
        self._legacy_engine = None
        self._active_tasks: Dict[str, dict] = {}
        self._initialize_legacy_engine()
        RESEARCH_DATA_DIR.mkdir(parents=True, exist_ok=True)

    def _initialize_legacy_engine(self):
        """Initialize the legacy research engine as a fallback."""
        try:
            from research_engine import ResearchOrchestrator, Config
            config = Config(max_searches=_LEGACY_MAX_SEARCHES, max_content_per_page=_LEGACY_MAX_CONTENT_PER_PAGE)
            self._legacy_engine = ResearchOrchestrator(config)
            logger.info("Legacy ResearchOrchestrator initialized (fallback)")
        except ImportError:
            logger.info("Legacy research_engine.py not found — DeepResearcher only")
            self._legacy_engine = None
        except Exception as e:
            logger.warning(f"Legacy research engine init failed: {e}")
            self._legacy_engine = None

    # ------------------------------------------------------------------
    # Query synthesis & planning
    # ------------------------------------------------------------------

    async def synthesize_query(
        self, sess, latest_message: str,
        llm_endpoint: str, llm_model: str, llm_headers: dict = None,
    ) -> str:
        """Synthesize the conversation into a single focused research query.

        Reads the session history and latest message to produce a clear,
        specific research question that captures the user's full intent.
        Falls back to the latest message if synthesis fails.
        """
        # Build conversation context from history
        history = getattr(sess, 'history', [])

        # A bare affirmation ("yes", "ok", "go ahead") is the user accepting the
        # clarifying-question round, NOT a research topic — researching the word
        # "yes" is the classic failure here. When synthesis can't run or fails,
        # fall back to the earliest substantive user message (the original ask)
        # rather than the literal follow-up.
        #
        # Match on an explicit affirmation/continuation phrase only (plus the
        # empty/punctuation-only case). We deliberately do NOT use a length
        # heuristic: a short answer like "UK", "C++", or "Rust" is a real topic
        # in a clarification flow and must be left untouched.
        _AFFIRMATIONS = {
            "yes", "y", "yeah", "yep", "yup", "sure", "sure thing", "ok", "okay",
            "k", "kk", "go", "go ahead", "go for it", "do it", "please",
            "yes please", "sounds good", "continue", "proceed", "lets go",
            "let's go", "yes go ahead",
        }

        def _normalize(text: str) -> str:
            return (text or "").strip().lower().strip("!.? ")

        def _is_continuation(text: str) -> bool:
            normalized = re.sub(r"\s+", " ", _normalize(text))
            return normalized in _AFFIRMATIONS or normalized in _SEARCH_CONTINUATIONS

        def _fallback() -> str:
            normalized = _normalize(latest_message)
            if normalized and not _is_continuation(latest_message):
                return latest_message  # short or long, it's a real topic
            # Affirmation, or empty/punctuation-only: use the original ask.
            for m in history:
                c = (m.content or "").strip()
                if m.role == "user" and c and not _is_continuation(c):
                    return c
            return latest_message

        if len(history) <= 1:
            return _fallback()  # No conversation to synthesize

        # Take last 6 messages max for context
        recent = history[-6:]
        convo = "\n".join(
            f"{'User' if m.role == 'user' else 'Assistant'}: {m.content[:500]}"
            for m in recent if m.content
        )
        convo += f"\nUser: {latest_message}"

        try:
            from src.llm_core import llm_call_async

            response = await llm_call_async(
                url=llm_endpoint,
                model=llm_model,
                messages=[{"role": "user", "content":
                    "Read this conversation and write a single, specific research query that captures "
                    "what the user wants to know. Include all relevant context, constraints, and preferences "
                    "they mentioned. Output ONLY the research query — nothing else.\n\n"
                    f"Conversation:\n{convo}"
                }],
                temperature=_QUERY_SYNTH_TEMPERATURE,
                max_tokens=_QUERY_SYNTH_MAX_TOKENS,
                headers=llm_headers,
                timeout=max(_QUERY_SYNTH_TIMEOUT_SECONDS, resolve_research_settings()["query_timeout"]),
                max_retries=1,
            )
            query = strip_thinking(response).strip().strip('"\'')
            if query and len(query) > _MIN_QUERY_CHARS:
                return query
        except Exception as e:
            logger.warning(f"Query synthesis failed: {e}")

        return _fallback()

    async def generate_plan(
        self, query: str, llm_endpoint: str, llm_model: str, llm_headers: dict = None,
    ) -> Optional[dict]:
        """Generate a research plan for user review before starting research."""
        try:
            from src.deep_research import RESEARCH_PLAN_PROMPT, current_date_context
            from src.llm_core import llm_call_async

            prompt = current_date_context() + RESEARCH_PLAN_PROMPT.format(question=query)
            response = await llm_call_async(
                url=llm_endpoint,
                model=llm_model,
                messages=[{"role": "user", "content": prompt}],
                temperature=_PLAN_TEMPERATURE,
                max_tokens=_PLAN_MAX_TOKENS,
                headers=llm_headers,
                timeout=max(_PLAN_TIMEOUT_SECONDS, resolve_research_settings()["planning_timeout"]),
                max_retries=1,
            )
            response = strip_thinking(response)

            # Try to parse structured plan
            import json as _json
            parsed = None
            try:
                # Try to extract JSON from response
                _clean = response.strip()
                if _clean.startswith("```"):
                    _clean = re.sub(r'^```(?:json)?\s*', '', _clean)
                    _clean = re.sub(r'\s*```$', '', _clean)
                import re as _re
                _match = _re.search(r'\{[\s\S]*\}', _clean)
                if _match:
                    parsed = _json.loads(_match.group())
            except Exception:
                pass

            return {
                "sub_questions": parsed.get("sub_questions", []) if parsed else [],
                "key_topics": parsed.get("key_topics", []) if parsed else [],
                "success_criteria": parsed.get("success_criteria", "") if parsed else "",
                "raw": response,
            }
        except Exception as e:
            logger.warning(f"Research plan generation failed: {e}")
            return None

    # ------------------------------------------------------------------
    # Task registry — background research with persistence
    # ------------------------------------------------------------------

    def rename_owner(self, old_owner: str, new_owner: str) -> int:
        """Move in-flight research tasks from one owner key to another."""
        old_key = str(old_owner or "").strip().lower()
        new_key = str(new_owner or "").strip().lower()
        if not old_key or not new_key:
            return 0

        changed = 0
        for entry in list(self._active_tasks.values()):
            if not isinstance(entry, dict):
                continue
            if str(entry.get("owner", "")).strip().lower() == old_key:
                entry["owner"] = new_key
                changed += 1
        return changed

    def purge_owner(self, owner: str) -> int:
        """Cancel and forget a deleted account's research.

        ``owner`` is the normalized username. Called from a worker thread. Once
        this returns, no report of these tasks can be saved any more.
        """
        with self._save_lock:
            owned = [
                (sid, entry) for sid, entry in list(self._active_tasks.items())
                if isinstance(entry, dict) and str(entry.get("owner") or "").strip().lower() == owner
            ]
            for _sid, entry in owned:
                entry["owner_deleted"] = True
        for sid, entry in owned:
            researcher = entry.get("researcher")
            if researcher and entry.get("status") == RESEARCH_STATUS_RUNNING:
                researcher.cancel()
            task = entry.get("task")
            if task is not None and not task.done():
                task.get_loop().call_soon_threadsafe(task.cancel)
            self._active_tasks.pop(sid, None)
        return len(owned)

    def start_research(
        self,
        session_id: str,
        query: str,
        llm_endpoint: str,
        llm_model: str,
        max_time: Optional[int] = None,
        hard_timeout: int = None,
        llm_headers: dict = None,
        on_complete: callable = None,
        prior_report: str = "",
        prior_findings: list = None,
        prior_urls: set = None,
        max_rounds: int = _DEFAULT_MAX_ROUNDS,
        search_provider: str = None,
        category: str = None,
        extraction_timeout: int = None,
        extraction_concurrency: int = None,
        owner: str = "",
        min_rounds: Optional[int] = None,
    ) -> dict:
        """Start research as a background task. Returns task info dict.

        max_rounds is the safety cap; the AI's _should_stop decision (after
        min_rounds) terminates the loop earlier in normal operation.
        max_time=None derives the research round budget from the hard run
        timeout (research_run_timeout_seconds), keeping a margin for the report.
        """
        if _research_json_path(session_id) is None:
            raise ValueError("Invalid research session_id")

        # Resolve the hard wall-clock timeout from settings when the caller
        # didn't pin one. Local / edge models routinely need more than the
        # old 600s default to finish a deep-research synthesis. A setting of
        # 0 disables the cap entirely (unlimited run); any other value is
        # bounded to [60, 86400] so a misconfigured settings.json can't
        # explode into a multi-day hang.
        if hard_timeout is None:
            # None = no wall-clock cap (asyncio.wait_for timeout=None)
            hard_timeout = resolve_run_timeout()
        if max_time is None:
            max_time = default_max_time(hard_timeout)

        # Cancel any existing research for this session
        if session_id in self._active_tasks:
            existing = self._active_tasks[session_id]
            if existing.get("status") == RESEARCH_STATUS_RUNNING:
                self.cancel_research(session_id)

        entry = {
            "task": None,
            "researcher": None,
            "query": query,
            "status": RESEARCH_STATUS_RUNNING,
            "progress": {},
            "result": None,
            "started_at": time.time(),
            "category": category,
            "mode": "research",
            # SECURITY: track ownership so all reads / saves can filter by user.
            "owner": owner or "",
        }
        self._active_tasks[session_id] = entry

        def on_progress(event):
            entry["progress"] = event

        _completed = False

        def _guarded_complete(*args, **kwargs):
            nonlocal _completed
            if _completed:
                return
            _completed = True
            if on_complete and not entry.get("owner_deleted"):
                on_complete(*args, **kwargs)

        async def _run():
            # Hard wall-clock timeout — saves partial results if an LLM call hangs
            # hard_timeout passed from start_research()
            _hard_deadline = time.time() + hard_timeout if hard_timeout else None
            try:
                result = await asyncio.wait_for(
                    self.call_research_service(
                        query, llm_endpoint, llm_model,
                        max_time=max_time,
                        progress_callback=on_progress,
                        _task_entry=entry,
                        llm_headers=llm_headers,
                        prior_report=prior_report,
                        prior_findings=prior_findings,
                        prior_urls=prior_urls,
                        max_rounds=max_rounds,
                        search_provider=search_provider,
                        category=category,
                        session_id=session_id,
                        extraction_timeout=extraction_timeout,
                        extraction_concurrency=extraction_concurrency,
                        min_rounds=min_rounds,
                        _hard_deadline=_hard_deadline,
                    ),
                    timeout=hard_timeout,
                )
                entry["result"] = result
                entry["status"] = RESEARCH_STATUS_DONE
                self._save_result(session_id, entry)
                # Persist to DB via callback (ensures result survives even if SSE disconnected)
                try:
                    sources = entry.get("sources", [])
                    researcher = entry.get("researcher")
                    findings = self._extract_raw_findings(researcher.findings) if researcher and researcher.findings else []
                    _guarded_complete(session_id, result, sources, findings)
                except Exception as cb_err:
                    logger.error(f"on_complete callback failed: {cb_err}")
            except asyncio.TimeoutError:
                logger.error(f"Research hard timeout ({hard_timeout}s) for session {session_id}")
                entry["status"] = RESEARCH_STATUS_ERROR
                # If we have partial results, save what we have
                researcher = entry.get("researcher")
                if researcher and researcher.evolving_report:
                    entry["result"] = self._format_research_report(
                        query, researcher.evolving_report,
                        researcher.get_stats(), hard_timeout,
                    )
                    entry["status"] = RESEARCH_STATUS_DONE
                    self._save_result(session_id, entry)
                    try:
                        sources = self._extract_sources(researcher.findings) if researcher.findings else []
                        findings = self._extract_raw_findings(researcher.findings) if researcher.findings else []
                        _guarded_complete(session_id, entry["result"], sources, findings)
                    except Exception as e:
                        logger.warning(f"on_complete callback failed in timeout branch: {e}")
                else:
                    entry["result"] = f"Research timed out after {hard_timeout}s. The model may be too slow for deep research."
                on_progress({"phase": "error", "message": f"Research timed out after {hard_timeout}s"})
            except asyncio.CancelledError:
                entry["status"] = RESEARCH_STATUS_CANCELLED
                raise
            except Exception as e:
                logger.error(f"Background research failed: {e}", exc_info=True)
                # Preserve partial findings if available (mirrors timeout branch)
                researcher = entry.get("researcher")
                if researcher and researcher.evolving_report:
                    _elapsed = time.time() - entry["started_at"]
                    entry["result"] = self._format_research_report(
                        query, researcher.evolving_report,
                        researcher.get_stats(), _elapsed,
                    )
                    entry["status"] = RESEARCH_STATUS_DONE
                    self._save_result(session_id, entry)
                    try:
                        sources = self._extract_sources(researcher.findings) if researcher.findings else []
                        findings = self._extract_raw_findings(researcher.findings) if researcher.findings else []
                        _guarded_complete(session_id, entry["result"], sources, findings)
                    except Exception as cb_err:
                        logger.warning(f"on_complete callback failed in error branch: {cb_err}")
                    on_progress({"phase": "warning", "message": f"Research finished with errors — partial results saved ({_elapsed:.0f}s elapsed)"})
                else:
                    entry["result"] = str(e)
                    entry["status"] = RESEARCH_STATUS_ERROR

        task = asyncio.create_task(_run())
        entry["task"] = task
        return {"session_id": session_id, "status": RESEARCH_STATUS_RUNNING, "query": query}

    def get_status(self, session_id: str) -> Optional[dict]:
        """Get current research status for a session."""
        if session_id in self._active_tasks:
            entry = self._active_tasks[session_id]
            result = {
                "status": entry["status"],
                "progress": entry["progress"],
                "query": entry["query"],
                "started_at": entry["started_at"],
                "category": (
                    getattr(entry.get("researcher"), "category", None)
                    or entry.get("category")
                    or ""
                ),
                "mode": entry.get("mode") or "research",
            }
            # avg_duration is a historical figure over completed reports on
            # disk; get_avg_duration() globs and JSON-parses the whole research
            # dir, so compute it at most once per active stream (memoized on the
            # entry) instead of on every ~1s SSE poll. The disk branch below
            # never used it, so it no longer pays that cost at all.
            if "_avg_duration" not in entry:
                entry["_avg_duration"] = self.get_avg_duration()
            avg = entry["_avg_duration"]
            if avg is not None:
                result["avg_duration"] = round(avg, 1)
            return result
        # Check disk for completed research (skip consumed results)
        path = _research_json_path(session_id)
        if path is None:
            return None
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if data.get("consumed"):
                    return None
                return {
                    "status": data.get("status", RESEARCH_STATUS_DONE),
                    "progress": {},
                    "query": data.get("query", ""),
                    "started_at": data.get("started_at", 0),
                    "category": data.get("category") or "",
                    "mode": data.get("mode") or "research",
                }
            except Exception:
                pass
        return None

    def get_category(self, session_id: str) -> str:
        """Return the requested or auto-resolved report format."""
        if session_id in self._active_tasks:
            entry = self._active_tasks[session_id]
            researcher = entry.get("researcher")
            return str(
                getattr(researcher, "category", None)
                or entry.get("category")
                or ""
            )
        data = self._get_session_json(session_id)
        return str(data.get("category") or "") if isinstance(data, dict) else ""

    def get_mode(self, session_id: str) -> str:
        """Return whether the task performs research or a model-only explanation."""
        if session_id in self._active_tasks:
            return str(self._active_tasks[session_id].get("mode") or "research")
        data = self._get_session_json(session_id)
        return str(data.get("mode") or "research") if isinstance(data, dict) else "research"

    def cancel_research(self, session_id: str) -> bool:
        """Cancel running research for a session."""
        if session_id not in self._active_tasks:
            return False
        entry = self._active_tasks[session_id]
        if entry["status"] != RESEARCH_STATUS_RUNNING:
            return False
        researcher = entry.get("researcher")
        if researcher:
            researcher.cancel()
        task = entry.get("task")
        if task and not task.done():
            task.cancel()
        entry["status"] = RESEARCH_STATUS_CANCELLED
        return True

    def get_result(self, session_id: str) -> Optional[str]:
        """Get the completed research result."""
        if session_id in self._active_tasks:
            entry = self._active_tasks[session_id]
            if entry["status"] in RESEARCH_FINISHED_STATUSES:
                return entry.get("result")
        # Check disk (skip consumed results)
        path = _research_json_path(session_id)
        if path is None:
            return None
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if data.get("consumed"):
                    return None
                return data.get("result")
            except Exception:
                pass
        return None

    def get_sources(self, session_id: str) -> Optional[list]:
        """Get deduplicated source list from research findings."""
        # Check in-memory first
        if session_id in self._active_tasks:
            entry = self._active_tasks[session_id]
            if entry.get("sources"):
                return entry["sources"]
            researcher = entry.get("researcher")
            if researcher and researcher.findings:
                return self._extract_sources(researcher.findings)
        # Check disk
        path = _research_json_path(session_id)
        if path is None:
            return None
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                return data.get("sources")
            except Exception:
                pass
        return None

    def get_raw_findings(self, session_id: str) -> Optional[list]:
        """Get raw per-source findings for display."""
        if session_id in self._active_tasks:
            entry = self._active_tasks[session_id]
            researcher = entry.get("researcher")
            if researcher and researcher.findings:
                return self._extract_raw_findings(researcher.findings)
        # Check disk
        path = _research_json_path(session_id)
        if path is None:
            return None
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                return data.get("raw_findings")
            except Exception as e:
                logger.warning(f"Failed to read raw findings for {session_id}: {e}")
        return None

    def get_analyzed_urls(self, session_id: str) -> Optional[list]:
        """Get all analyzed URLs, including pages that did not yield findings."""
        if session_id in self._active_tasks:
            researcher = self._active_tasks[session_id].get("researcher")
            if researcher:
                return list(getattr(researcher, "analyzed_urls", []) or [])
        data = self._get_session_json(session_id)
        if isinstance(data, dict):
            return data.get("analyzed_urls")
        return None

    def get_source_state(self, session_id: str) -> str:
        """Get compact source-quality/gap state for UI/debug display."""
        if session_id in self._active_tasks:
            researcher = self._active_tasks[session_id].get("researcher")
            if researcher:
                try:
                    return researcher._source_state_summary()
                except Exception:
                    return ""
        data = self._get_session_json(session_id)
        if isinstance(data, dict):
            return str(data.get("source_state") or "")
        return ""

    def get_source_coverage(self, session_id: str) -> dict:
        """Get machine-readable source coverage stats for UI/debug display."""
        if session_id in self._active_tasks:
            researcher = self._active_tasks[session_id].get("researcher")
            if researcher:
                try:
                    coverage = researcher._source_coverage()
                    return coverage if isinstance(coverage, dict) else {}
                except Exception:
                    return {}
        data = self._get_session_json(session_id)
        if isinstance(data, dict):
            coverage = data.get("source_coverage")
            return coverage if isinstance(coverage, dict) else {}
        return {}

    def get_navigation_trace(self, session_id: str) -> list:
        """Get bounded research navigation/tool observations for debugging."""
        if session_id in self._active_tasks:
            researcher = self._active_tasks[session_id].get("researcher")
            if researcher:
                trace = getattr(researcher, "navigation_trace", []) or []
                return list(trace) if isinstance(trace, list) else []
        data = self._get_session_json(session_id)
        if isinstance(data, dict):
            trace = data.get("navigation_trace")
            return trace if isinstance(trace, list) else []
        return []

    def get_action_trace(self, session_id: str) -> list:
        """Get bounded research planner actions for debugging."""
        if session_id in self._active_tasks:
            researcher = self._active_tasks[session_id].get("researcher")
            if researcher:
                trace = getattr(researcher, "action_trace", []) or []
                return list(trace) if isinstance(trace, list) else []
        data = self._get_session_json(session_id)
        if isinstance(data, dict):
            trace = data.get("action_trace")
            return trace if isinstance(trace, list) else []
        return []

    @staticmethod
    def _source_metadata(f: dict) -> dict:
        meta = {}
        for key in ("retrieval", "source_kind", "source_reason"):
            value = f.get(key)
            if value:
                meta[key] = value
        try:
            score = int(f.get("source_score"))
            meta["source_score"] = score
        except (TypeError, ValueError):
            pass
        return meta

    @staticmethod
    def _extract_sources(findings: list) -> list:
        """Extract deduplicated [{url, title}] from findings, filtering low-quality ones."""
        seen = set()
        sources = []
        for f in findings:
            if not isinstance(f, dict):
                continue
            url = f.get("url", "")
            title = f.get("title", "") or url
            summary = f.get("summary", "") or f.get("evidence", "")
            if url and url not in seen and not is_low_quality(summary):
                seen.add(url)
                entry = {"url": url, "title": title}
                og_img = f.get("og_image", "")
                if og_img:
                    entry["image"] = og_img
                entry.update(ResearchHandler._source_metadata(f))
                sources.append(entry)
        return sources

    @staticmethod
    def _extract_raw_findings(findings: list) -> list:
        """Extract [{url, title, summary}] for per-source findings display, filtering junk."""
        try:
            items = []
            for f in findings:
                if not isinstance(f, dict):
                    continue
                url = f.get("url", "")
                title = f.get("title", "") or "Untitled"
                summary = f.get("summary", "")
                evidence = f.get("evidence", "")
                content = summary if summary else (evidence[:2000] if evidence else "")
                if url and content and not is_low_quality(content):
                    item = {"url": url, "title": title, "summary": content}
                    item.update(ResearchHandler._source_metadata(f))
                    items.append(item)
            return items
        except Exception as e:
            logger.warning(f"Failed to extract raw findings: {e}")
            return []

    def get_avg_duration(self) -> Optional[float]:
        """Compute average research duration from completed results on disk."""
        durations = []
        try:
            for p in RESEARCH_DATA_DIR.glob("*.json"):
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                    if data.get("status") == RESEARCH_STATUS_DONE:
                        started = data.get("started_at", 0)
                        completed = data.get("completed_at", 0)
                        if started and completed and completed > started:
                            durations.append(completed - started)
                except Exception:
                    continue
        except Exception:
            pass
        if durations:
            return sum(durations) / len(durations)
        return None

    def clear_result(self, session_id: str):
        """Mark result as consumed so it won't be re-rendered on refresh.

        Keeps the JSON on disk so visual reports can be generated later.
        """
        self._active_tasks.pop(session_id, None)
        path = _research_json_path(session_id)
        if path is None:
            return
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                data["consumed"] = True
                path.write_text(json.dumps(data), encoding="utf-8")
            except Exception:
                pass

    def _save_result(self, session_id: str, entry: dict):
        """Persist completed research result to disk."""
        try:
            path = _research_json_path(session_id)
            if path is None:
                logger.error("Refusing to save research result for invalid session_id: %r", session_id)
                return
            # Extract and cache sources + raw findings
            sources = []
            raw_findings = []
            researcher = entry.get("researcher")
            if researcher and researcher.findings:
                sources = self._extract_sources(researcher.findings)
                raw_findings = self._extract_raw_findings(researcher.findings)
            entry["sources"] = sources
            source_state = ""
            source_coverage = {}
            analyzed_urls = []
            navigation_trace = []
            action_trace = []
            if researcher:
                analyzed_urls = list(getattr(researcher, "analyzed_urls", []) or [])
                trace = getattr(researcher, "navigation_trace", []) or []
                navigation_trace = list(trace) if isinstance(trace, list) else []
                planned = getattr(researcher, "action_trace", []) or []
                action_trace = list(planned) if isinstance(planned, list) else []
                try:
                    source_state = researcher._source_state_summary()
                    coverage = researcher._source_coverage()
                    source_coverage = coverage if isinstance(coverage, dict) else {}
                except Exception:
                    source_state = ""
                    source_coverage = {}

            data = {
                "query": entry["query"],
                "status": entry["status"],
                "result": entry["result"],
                "raw_report": entry.get("raw_report", ""),
                "sources": sources,
                "raw_findings": raw_findings,
                "analyzed_urls": analyzed_urls,
                "source_state": source_state,
                "source_coverage": source_coverage,
                "navigation_trace": navigation_trace,
                "action_trace": action_trace,
                "stats": entry.get("stats"),
                "category": entry.get("category"),
                "mode": entry.get("mode") or "research",
                "started_at": entry["started_at"],
                "completed_at": time.time(),
                # SECURITY: stamp owner so route handlers can filter by user.
                "owner": entry.get("owner", ""),
            }
            with self._save_lock:
                if entry.get("owner_deleted"):
                    logger.info("Research result dropped: its account was deleted")
                    return
                path.write_text(json.dumps(data), encoding="utf-8")
            logger.info(f"Research result saved to {path}")
            try:
                from src.event_bus import fire_event
                fire_event("research_completed", entry.get("owner") or None)
            except Exception:
                logger.debug("research_completed event dispatch failed", exc_info=True)
        except Exception as e:
            logger.error(f"Failed to save research result: {e}")

    def _get_session_json(self, session_id: str) -> Optional[dict]:
        """Load the saved research JSON for a session, if it exists."""
        path = _research_json_path(session_id)
        if path is None:
            return None
        if path.exists():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                pass
        return None

    @staticmethod
    def _format_trace_value(value) -> str:
        text = re.sub(r"\s+", " ", str(value or "")).strip()
        return text.replace("`", "'")

    @staticmethod
    def _research_diagnostics_markdown(data: dict) -> str:
        """Collapsed debug section for visual research reports."""
        if not isinstance(data, dict):
            return ""
        action_trace = data.get("action_trace") if isinstance(data.get("action_trace"), list) else []
        navigation_trace = data.get("navigation_trace") if isinstance(data.get("navigation_trace"), list) else []
        source_state = str(data.get("source_state") or "").strip()
        if not action_trace and not navigation_trace and not source_state:
            return ""

        lines = [
            "",
            "---",
            "",
            '<details markdown="1">',
            "<summary>Research trace</summary>",
            "",
        ]
        if action_trace:
            lines.extend(["### Planned Actions", ""])
            for item in action_trace[-20:]:
                if not isinstance(item, dict):
                    continue
                round_label = f"Round {item.get('round')}" if item.get("round") else "Round"
                source = ResearchHandler._format_trace_value(item.get("source") or "planner")
                tool = ResearchHandler._format_trace_value(item.get("tool") or "tool")
                requested_by = ResearchHandler._format_trace_value(item.get("requested_by") or "")
                target = ResearchHandler._format_trace_value(item.get("query") or item.get("url") or "")
                if item.get("status") == "skipped":
                    reason = ResearchHandler._format_trace_value(item.get("reason") or "skipped")
                    lines.append(f"- **{round_label}** `{source}` skipped `{tool}` {target} — {reason}")
                else:
                    alias = f" via `{requested_by}`" if requested_by and requested_by != tool else ""
                    lines.append(f"- **{round_label}** `{source}` -> `{tool}`{alias} {target}")
            lines.append("")
        if navigation_trace:
            lines.extend(["### Navigation", ""])
            for item in navigation_trace[-20:]:
                if not isinstance(item, dict):
                    continue
                tool = ResearchHandler._format_trace_value(item.get("tool") or "tool")
                status = ResearchHandler._format_trace_value(item.get("status") or "unknown")
                target = ResearchHandler._format_trace_value(item.get("query") or item.get("title") or item.get("url") or "")
                meta = []
                if item.get("results") is not None:
                    meta.append(f"{item.get('results')} results")
                if item.get("source_kind"):
                    meta.append(ResearchHandler._format_trace_value(item.get("source_kind")))
                if item.get("source_score") is not None:
                    meta.append(f"{item.get('source_score')}/100")
                suffix = f" ({'; '.join(meta)})" if meta else ""
                lines.append(f"- `{tool}` {target} -> **{status}**{suffix}")
            lines.append("")
        if source_state:
            lines.extend(["### Source State", "", "```text", source_state[:2000], "```", ""])
        lines.append("</details>")
        return "\n".join(lines)

    def get_report_html(self, session_id: str) -> Optional[str]:
        """Generate the visual HTML report for a session (always fresh from JSON)."""
        json_path = _research_json_path(session_id)
        if json_path is None:
            return None
        if not json_path.exists():
            logger.warning(f"No JSON found for visual report: {json_path}")
            return None

        try:
            from src.visual_report import generate_visual_report

            data = json.loads(json_path.read_text(encoding="utf-8"))
            report_md = data.get("raw_report") or data.get("result", "")
            diagnostics = self._research_diagnostics_markdown(data)
            if diagnostics:
                report_md = f"{report_md.rstrip()}\n{diagnostics}"
            html_content = generate_visual_report(
                question=data.get("query", ""),
                report_markdown=report_md,
                sources=data.get("sources"),
                stats=data.get("stats"),
                category=data.get("category"),
                session_id=session_id,
                hidden_images=data.get("hidden_images") or [],
            )
            logger.info(f"Visual report generated for {session_id}")
            return html_content
        except Exception as e:
            logger.error(f"Failed to generate visual report: {e}")
            return None

    def hide_image(self, session_id: str, image_url: str) -> bool:
        """Add image_url to the persisted hidden_images list for a research."""
        path = _research_json_path(session_id)
        if path is None:
            return False
        if not path.exists():
            return False
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            hidden = data.get("hidden_images") or []
            if image_url not in hidden:
                hidden.append(image_url)
                data["hidden_images"] = hidden
                path.write_text(json.dumps(data), encoding="utf-8")
                logger.info(f"Hid image {image_url[:80]} for research {session_id}")
            return True
        except Exception as e:
            logger.error(f"Failed to hide image: {e}")
            return False

    def unhide_all_images(self, session_id: str) -> bool:
        """Clear the hidden_images list for a research."""
        path = _research_json_path(session_id)
        if path is None:
            return False
        if not path.exists():
            return False
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            data["hidden_images"] = []
            path.write_text(json.dumps(data), encoding="utf-8")
            logger.info(f"Cleared hidden_images for research {session_id}")
            return True
        except Exception as e:
            logger.error(f"Failed to unhide images: {e}")
            return False

    @staticmethod
    async def _probe_endpoint(endpoint: str, model: str, headers: dict = None):
        """Quick probe to verify the LLM endpoint/model responds before research."""
        from src.llm_core import llm_call_async
        try:
            logger.info(f"Probing {model} at {endpoint} (has_auth={bool(headers and 'Authorization' in (headers or {}))})")
            await llm_call_async(
                url=endpoint,
                model=model,
                messages=[{"role": "user", "content": "hi"}],
                temperature=0,
                max_tokens=_PROBE_MAX_TOKENS,
                headers=headers,
                timeout=quick_llm_timeout(_PROBE_TIMEOUT_SECONDS, endpoint),
                max_retries=1,
            )
            logger.info(f"Endpoint probe OK: {model}")
        except Exception as e:
            logger.error(f"Probe failed for {model}: {e}")
            raise RuntimeError(_format_probe_failure(model, e)) from e

    async def call_research_service(
        self,
        query: str,
        llm_endpoint: str,
        llm_model: str,
        max_time: Optional[int] = None,
        progress_callback=None,
        _task_entry: dict = None,
        llm_headers: dict = None,
        prior_report: str = "",
        prior_findings: list = None,
        prior_urls: set = None,
        max_rounds: int = _DEFAULT_MAX_ROUNDS,
        search_provider: str = None,
        category: str = None,
        extraction_timeout: int = None,
        extraction_concurrency: int = None,
        session_id: str = "",
        min_rounds: Optional[int] = None,
        _hard_deadline: Optional[float] = None,
    ) -> str:
        """
        Run iterative deep research using the LLM-in-the-loop DeepResearcher.

        Args:
            query: Research question
            llm_endpoint: LLM endpoint URL for chat completions
            llm_model: Model name/ID
            max_time: Research round budget in seconds; None derives it from
                research_run_timeout_seconds with a margin for the report.
            min_rounds: Rounds before the model may stop; None keeps the
                default of max(2, max_rounds - 2).
            _task_entry: Internal - registry entry to store researcher ref
            prior_report: Previous report to continue from.
            prior_findings: Previous findings to build on.
            prior_urls: URLs already visited (won't re-fetch).

        Returns:
            Formatted research report with expandable section and summary
        """
        if max_rounds < 0:
            raise ValueError("max_rounds must be 0 or greater")
        if max_time is None:
            # Direct callers (inline chat research context, diagnostics) wait
            # on this call, so they keep the short default. Background runs
            # get their budget from the run timeout via start_research().
            max_time = _DEFAULT_MAX_TIME_SECONDS
        allowed_categories = {None, "product", "comparison", "howto", "factcheck"}
        if category not in allowed_categories:
            raise ValueError(f"Unsupported research category: {category}")

        is_continuation = bool(prior_report)
        logger.info(f"{'Continuing' if is_continuation else 'Starting'} IterResearch Deep Research")
        logger.info(f"Query: {query}")
        logger.info(f"LLM: {llm_endpoint} / {llm_model}")
        logger.info(f"Max time: {max_time}s")
        if is_continuation:
            logger.info(f"Prior: {len(prior_findings or [])} findings, {len(prior_urls or set())} URLs")

        # Probe the endpoint before committing to a long research run.
        if progress_callback:
            progress_callback({"phase": "probing", "model": llm_model})
        await self._probe_endpoint(llm_endpoint, llm_model, llm_headers)

        try:
            from src.deep_research import DeepResearcher

            _settings = resolve_research_settings(extraction_timeout, extraction_concurrency)

            researcher = DeepResearcher(
                llm_endpoint=llm_endpoint,
                llm_model=llm_model,
                llm_headers=llm_headers,
                max_rounds=max_rounds,
                min_rounds=min_rounds if min_rounds is not None else max(2, max_rounds - 2),
                max_time=max_time,
                progress_callback=progress_callback,
                search_provider=search_provider,
                category=category,
                session_id=session_id,
                hard_deadline=_hard_deadline,
                **_settings,
            )
            if _task_entry is not None:
                _task_entry["researcher"] = researcher

            start_time = time.time()
            report = await researcher.research(
                query,
                prior_report=prior_report,
                prior_findings=prior_findings,
                prior_urls=prior_urls,
            )
            elapsed = time.time() - start_time

            stats = researcher.get_stats()
            logger.info("IterResearch completed successfully")
            for key, value in stats.items():
                logger.info(f"  {key}: {value}")

            # Store raw report and stats for visual report generation
            if _task_entry is not None:
                _task_entry["raw_report"] = strip_thinking(report)
                _task_entry["stats"] = stats
                # Auto classification happens inside DeepResearcher. Keep the
                # resolved format on the task so it survives every UI path.
                _task_entry["category"] = researcher.category or category

            return self._format_research_report(query, report, stats, elapsed)

        except Exception as e:
            logger.error(f"DeepResearcher failed: {e}", exc_info=True)
            return await self._fallback_research(query, llm_endpoint, llm_model, max_time, str(e))

    async def _fallback_research(
        self, query: str, llm_endpoint: str, llm_model: str,
        max_time: int, primary_error: str,
    ) -> str:
        """Fall back to legacy engine, then to basic web search."""
        # Try legacy orchestrator
        if self._legacy_engine:
            try:
                import asyncio
                logger.info("Falling back to legacy ResearchOrchestrator...")
                loop = asyncio.get_running_loop()
                result = await loop.run_in_executor(
                    None, self._legacy_engine.start_research, query, max_time
                )
                stats = self._get_legacy_stats()
                elapsed = float(stats.get("Duration", "0").rstrip("s") or 0)
                return self._format_research_report(query, result, stats, elapsed)
            except Exception as e:
                logger.error(f"Legacy engine also failed: {e}")

        # Fall back to basic web search
        return await provider_wait(self._handle_research_failure, query, primary_error)

    def _get_legacy_stats(self) -> dict:
        """Get statistics from the legacy research engine."""
        if not self._legacy_engine:
            return {}
        try:
            tracker = self._legacy_engine.progress_tracker
            return {
                "Findings": len(self._legacy_engine.findings),
                "Sources": len(self._legacy_engine.source_reports),
                "Searches": tracker.counters['searches_executed'],
                "URLs": tracker.counters['urls_processed'],
            }
        except Exception:
            return {}

    def _format_research_report(
        self, query: str, full_report: str, stats: dict, elapsed: float,
    ) -> str:
        """Format research report (markdown only — sources/findings handled by frontend)."""
        full_report = strip_thinking(full_report)
        full_report = normalize_report_markdown(full_report)
        summary_lines = [
            f"**Duration:** {elapsed:.1f}s",
            f"**Rounds:** {stats.get('Rounds', stats.get('Findings', '?'))}",
            f"**Queries:** {stats.get('Queries', stats.get('Searches', '?'))}",
            f"**URLs Analyzed:** {stats.get('URLs', '?')}",
        ]
        summary_text = " | ".join(summary_lines)

        formatted = f"""---

## Research Summary

{summary_text}

---

{full_report}
"""
        return formatted

    def _format_error_response(self, error_msg: str, query: str) -> str:
        """Format error response in a user-friendly way."""
        return f"""## Research Engine Unavailable

**Query:** {query}

**Error:** {error_msg}

**Please check:**
1. LLM endpoint is reachable
2. SearXNG is running at the configured instance
3. Application logs for detailed error information

**Troubleshooting:**
- Test basic search: Try the web search toggle first
- Check search config: `/api/search/config`
- Review logs for initialization errors
"""

    def _handle_research_failure(self, query: str, error: str) -> str:
        """Handle research failure with fallback to basic search."""
        try:
            logger.info("Attempting fallback to basic web search...")
            from src.search import comprehensive_web_search

            search_result = comprehensive_web_search(query)

            return f"""## Research Failed - Basic Search Fallback

**Query:** {query}

**Error:** {error}

**Note:** The deep research engine encountered an error. Here are basic search results instead:

---

### Basic Web Search Results

{search_result}

---

**To fix deep research:**
1. Check that your LLM endpoint and search provider are properly configured
2. Verify network connectivity
3. Review application logs for detailed error information

Try the web search toggle for simpler queries, or fix the research engine for comprehensive analysis.
"""

        except Exception as e2:
            logger.error(f"Fallback search also failed: {e2}", exc_info=True)
            return f"""## Complete Research Failure

**Primary Error:** {error}
**Fallback Error:** {str(e2)}

**Please check:**
1. Search provider configuration in Settings -> Search Settings
2. Network connectivity to search APIs
3. Application logs for detailed error information
4. That SearXNG is running (if using SearXNG)

**Debug Info:**
- Search config endpoint: `/api/search/config`
- Test basic search toggle with a simple query first
"""

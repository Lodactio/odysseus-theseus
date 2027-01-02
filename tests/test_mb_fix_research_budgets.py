"""Magic Begone fixes S1/B3, S2/B4, S3, S8, S9: research time and round budgets.

S1: a research run with no explicit max_time takes its round budget from
    research_run_timeout_seconds (minus a report margin) instead of 300 s,
    and the panel accepts max_time up to the run-timeout bound.
S2: panel "Auto" rounds lets the model stop after DEFAULT_MIN_ROUNDS.
S3: synthesis / final-report timeouts scale with the token budget, are capped
    by the time left before the hard timeout, and are not retried.
S8: scheduled research uses the same resolved settings as chat research.
S9: plan preview and query synthesis honor the planning / query timeouts.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import httpx
import pytest

import src.settings as settings_mod
from src import research_handler as rh
from src import deep_research as dr


@pytest.fixture
def use_settings(monkeypatch):
    def _apply(values):
        monkeypatch.setattr(
            settings_mod, "get_setting", lambda key, default=None: values.get(key, default)
        )

    return _apply


# ---------------------------------------------------------------- S1 / B3

def test_default_max_time_follows_run_timeout():
    assert rh.default_max_time(1800) == 1350  # 25 % kept for the report
    assert rh.default_max_time(7200) == 5400
    assert rh.default_max_time(300) == 300  # never below the old default
    assert rh.default_max_time(None) == rh._UNCAPPED_RUN_MAX_TIME_SECONDS


def test_start_research_without_max_time_uses_run_timeout(use_settings, monkeypatch, tmp_path, job_database):
    use_settings({"research_run_timeout_seconds": 7200})
    monkeypatch.setattr(rh, "RESEARCH_DATA_DIR", tmp_path)
    seen = {}

    async def fake_service(self, query, ep, model, **kwargs):
        seen.update(kwargs)
        return "report"

    monkeypatch.setattr(rh.ResearchHandler, "call_research_service", fake_service)
    handler = rh.ResearchHandler.__new__(rh.ResearchHandler)
    handler._active_tasks = {}

    async def run():
        handler.start_research("sess-1", "q", "http://m.test", "m")
        await handler._active_tasks["sess-1"]["task"]

    asyncio.run(run())
    assert seen["max_time"] == 5400
    assert seen["_hard_deadline"] is not None


def test_direct_call_research_service_keeps_short_default(use_settings, monkeypatch):
    use_settings({"research_run_timeout_seconds": 3600})
    seen = {}

    class FakeResearcher:
        def __init__(self, **kwargs):
            seen.update(kwargs)
            self.findings = []
            self.category = None

        async def research(self, query, **kwargs):
            return "report"

        def get_stats(self):
            return {}

    async def no_probe(*a, **k):
        return None

    monkeypatch.setattr(dr, "DeepResearcher", FakeResearcher)
    monkeypatch.setattr(rh.ResearchHandler, "_probe_endpoint", staticmethod(no_probe))
    monkeypatch.setattr(rh.ResearchHandler, "_format_research_report", staticmethod(lambda *a: "ok"))
    handler = rh.ResearchHandler.__new__(rh.ResearchHandler)
    asyncio.run(handler.call_research_service("q", "http://m.test", "m"))
    # Inline chat research and diagnostics wait on this call, so a direct
    # call keeps the short default; start_research() derives the budget
    # for background runs from the run timeout.
    assert seen["max_time"] == rh._DEFAULT_MAX_TIME_SECONDS


# ---------------------------------------------------------------- S1 + S2 (route)

def _app(started):
    from fastapi import FastAPI
    from routes.research import research_routes

    class ResearchService:
        def start_research(self, **kwargs):
            started.append(kwargs)
            return {"session_id": kwargs["session_id"], "status": "running"}

    app = FastAPI()

    @app.middleware("http")
    async def identify(request, call_next):
        request.state.current_user = "alice"
        return await call_next(request)

    app.include_router(research_routes.setup_research_routes(ResearchService()))
    return app


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rounds,expected_min",
    [(None, dr.DEFAULT_MIN_ROUNDS), (0, dr.DEFAULT_MIN_ROUNDS), (8, None)],
)
async def test_panel_auto_rounds_use_normal_minimum(monkeypatch, rounds, expected_min):
    from routes.research import research_routes

    monkeypatch.setenv("AUTH_ENABLED", "false")
    assert research_routes._auth_disabled()
    monkeypatch.setattr(research_routes, "resolve_endpoint", lambda *a, **kw: ("http://m.test", "m", {}))
    monkeypatch.setattr("src.model_policy.require_model_allowed_for_owner", lambda *a, **k: None)
    started = []
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(started)), base_url="http://t") as c:
        body = {"query": "q"}
        if rounds is not None:
            body["max_rounds"] = rounds
        r = await c.post("/api/research/start", json=body)
        assert r.status_code == 200, r.text
    assert started[0]["min_rounds"] == expected_min
    # No max_time in the request: start_research derives it from
    # research_run_timeout_seconds instead of a fixed 300 s.
    assert started[0]["max_time"] is None


@pytest.mark.asyncio
async def test_panel_accepts_max_time_beyond_1800(monkeypatch):
    from routes.research import research_routes

    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setattr(research_routes, "resolve_endpoint", lambda *a, **kw: ("http://m.test", "m", {}))
    monkeypatch.setattr("src.model_policy.require_model_allowed_for_owner", lambda *a, **k: None)
    started = []
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(started)), base_url="http://t") as c:
        ok = await c.post("/api/research/start", json={"query": "q", "max_time": 5400})
        assert ok.status_code == 200, ok.text
        too_big = await c.post("/api/research/start", json={"query": "q", "max_time": rh.MAX_RUN_TIMEOUT_SECONDS + 1})
        assert too_big.status_code == 422
    assert started[0]["max_time"] == 5400


def test_call_research_service_honors_min_rounds(use_settings, monkeypatch):
    use_settings({})
    seen = {}

    class FakeResearcher:
        def __init__(self, **kwargs):
            seen.update(kwargs)
            self.findings = []
            self.category = None

        async def research(self, query, **kwargs):
            return "report"

        def get_stats(self):
            return {}

    async def no_probe(*a, **k):
        return None

    monkeypatch.setattr(dr, "DeepResearcher", FakeResearcher)
    monkeypatch.setattr(rh.ResearchHandler, "_probe_endpoint", staticmethod(no_probe))
    monkeypatch.setattr(rh.ResearchHandler, "_format_research_report", staticmethod(lambda *a: "ok"))
    handler = rh.ResearchHandler.__new__(rh.ResearchHandler)
    asyncio.run(handler.call_research_service("q", "http://m", "m", max_rounds=20, min_rounds=2))
    assert seen["min_rounds"] == 2
    asyncio.run(handler.call_research_service("q", "http://m", "m", max_rounds=20))
    assert seen["min_rounds"] == 18  # explicit rounds keep max_rounds - 2


# ---------------------------------------------------------------- S3

def _researcher(**kwargs):
    return dr.DeepResearcher(llm_endpoint="http://m.test", llm_model="test-70b", **kwargs)


def test_heavy_timeout_scales_with_report_tokens():
    r = _researcher(max_report_tokens=16384)
    assert r._heavy_generation_timeout() == 16384 / dr._HEAVY_GENERATION_SLOW_TOKENS_PER_SECOND
    assert r._heavy_generation_timeout() > 180
    assert _researcher(max_report_tokens=1024)._heavy_generation_timeout() == 180


def test_heavy_timeout_capped_by_time_left():
    r = _researcher(max_report_tokens=16384, hard_deadline=time.time() + 300)
    assert 290 <= r._heavy_generation_timeout() <= 300
    late = _researcher(max_report_tokens=16384, hard_deadline=time.time() - 5)
    assert late._heavy_generation_timeout() == dr.MIN_STAGE_TIMEOUT_SECONDS


def test_heavy_calls_pass_derived_timeout_and_single_attempt():
    r = _researcher(max_report_tokens=16384)
    calls = []

    async def fake_llm(messages, **kwargs):
        calls.append(kwargs)
        return "word " * 500

    r._llm = fake_llm
    asyncio.run(r._synthesize("q", [], ""))
    asyncio.run(r._final_report("q", "report"))
    assert len(calls) == 2
    for kw in calls:
        assert kw["timeout"] == 16384 / dr._HEAVY_GENERATION_SLOW_TOKENS_PER_SECOND
        assert kw["max_retries"] == 1


# ---------------------------------------------------------------- S8

def test_scheduled_research_passes_resolved_settings(use_settings, monkeypatch):
    use_settings({
        "research_run_timeout_seconds": 3600,
        "research_planning_timeout_seconds": 240,
        "research_query_timeout_seconds": 200,
        "research_extraction_timeout_seconds": 150,
        "research_extraction_concurrency": 5,
        "research_max_tokens": 12000,
    })
    import inspect
    from src import task_scheduler

    src = inspect.getsource(task_scheduler.TaskScheduler._execute_research_task)
    assert "resolve_research_settings()" in src
    assert "resolve_run_timeout()" in src
    settings = rh.resolve_research_settings()
    assert settings == {
        "max_report_tokens": 12000,
        "extraction_timeout": 150,
        "extraction_concurrency": 5,
        "planning_timeout": 240,
        "query_timeout": 200,
    }
    # The scheduled round budget is what the run timeout leaves (no 600 s cap).
    assert "max_time=default_max_time(run_timeout)" in src
    assert rh.default_max_time(rh.resolve_run_timeout()) == 2700


# ---------------------------------------------------------------- S9

def test_plan_and_query_synthesis_use_stage_settings(use_settings, monkeypatch):
    use_settings({
        "research_planning_timeout_seconds": 240,
        "research_query_timeout_seconds": 200,
    })
    calls = []

    async def fake_call(**kwargs):
        calls.append(kwargs)
        return "a detailed research query about things"

    import src.llm_core as llm_core
    monkeypatch.setattr(llm_core, "llm_call_async", fake_call)
    handler = rh.ResearchHandler.__new__(rh.ResearchHandler)
    asyncio.run(handler.generate_plan("q", "http://m", "m"))
    msg = lambda role, content: SimpleNamespace(role=role, content=content)
    sess = SimpleNamespace(history=[msg("user", "tell me about x"), msg("assistant", "ok")])
    asyncio.run(handler.synthesize_query(sess, "more detail please", "http://m", "m"))
    assert calls[0]["timeout"] == 240
    assert calls[1]["timeout"] == 200


def test_plan_and_query_keep_floors(use_settings, monkeypatch):
    use_settings({
        "research_extraction_timeout_seconds": 15,
        "research_planning_timeout_seconds": 15,
        "research_query_timeout_seconds": 15,
    })
    calls = []

    async def fake_call(**kwargs):
        calls.append(kwargs)
        return "a detailed research query about things"

    import src.llm_core as llm_core
    monkeypatch.setattr(llm_core, "llm_call_async", fake_call)
    handler = rh.ResearchHandler.__new__(rh.ResearchHandler)
    asyncio.run(handler.generate_plan("q", "http://m", "m"))
    assert calls[0]["timeout"] == rh._PLAN_TIMEOUT_SECONDS

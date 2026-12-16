"""B8: web_search reports the measured elapsed time when it completes."""
import asyncio
import itertools
import json
import time as _real_time
from types import SimpleNamespace

import src.search as search
import src.agent_tools.web_tools as web_tools


def test_completion_progress_reports_measured_elapsed(monkeypatch):
    clock = itertools.chain([100.0], itertools.repeat(102.5))
    fake_time = SimpleNamespace(**{k: getattr(_real_time, k) for k in dir(_real_time) if not k.startswith("_")})
    fake_time.monotonic = lambda: next(clock)
    monkeypatch.setattr(web_tools, "time", fake_time)
    sources = [{"title": "Example", "url": "https://example.org"}]
    monkeypatch.setattr(search, "comprehensive_web_search", lambda *a, **kw: ("Search completed.", sources))

    events = []

    async def progress_cb(event):
        events.append(event)

    result = asyncio.run(web_tools.WebSearchTool().execute(
        json.dumps({"query": "example query"}), {"progress_cb": progress_cb}
    ))

    assert result["exit_code"] == 0
    assert events[0]["elapsed_s"] == 0
    assert events[-1]["tail"].startswith("Search completed")
    assert events[-1]["elapsed_s"] == 2.5

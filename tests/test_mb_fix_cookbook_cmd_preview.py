"""B12: serve-preset command previews add "…" only when something was cut."""
import asyncio

import httpx

from src.tools import cookbook


class _Resp:
    def __init__(self, presets):
        self._presets = presets

    def json(self):
        return {"presets": self._presets}


def _preview_line(monkeypatch, cmd):
    presets = [{"name": "p", "model": "m", "cmd": cmd}]

    class _Client:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, *a, **kw):
            return _Resp(presets)

    monkeypatch.setattr(httpx, "AsyncClient", _Client)
    result = asyncio.run(cookbook.do_list_serve_presets("{}"))
    return next(line for line in result["output"].splitlines() if line.strip().startswith("cmd:")).split("cmd: ", 1)[1]


def test_exactly_limit_chars_gets_no_ellipsis(monkeypatch):
    cmd = "x" * cookbook._CMD_PREVIEW_CHARS
    assert _preview_line(monkeypatch, cmd) == cmd


def test_longer_than_limit_is_cut_with_ellipsis(monkeypatch):
    cmd = "x" * (cookbook._CMD_PREVIEW_CHARS + 1)
    assert _preview_line(monkeypatch, cmd) == "x" * cookbook._CMD_PREVIEW_CHARS + "…"

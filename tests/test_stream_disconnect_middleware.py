"""Health audit: SSE client disconnects (e.g. /api/editor/bridge/events) surface
as anyio.EndOfStream through Starlette's BaseHTTPMiddleware. The slow-request
middleware must map that to a client-side 499, not a logged 500 traceback."""
import asyncio

import anyio
import pytest
from starlette.requests import Request

from tests.helpers.app_import_state import bind_app_upload_handler, preserve_upload_handler


@pytest.fixture(scope="module")
def slow_request_log_middleware():
    """Import the middleware without leaving the application upload handler set."""
    with preserve_upload_handler():
        import app as app_module

        bind_app_upload_handler(app_module)
        yield app_module._SlowRequestLogMiddleware


def _request(path):
    return Request({"type": "http", "method": "GET", "path": path, "headers": []})


def test_stream_disconnect_is_mapped_to_499(slow_request_log_middleware):
    async def call_next(_request):
        raise anyio.EndOfStream

    mw = slow_request_log_middleware(lambda *a: None)
    resp = asyncio.run(mw.dispatch(_request("/api/editor/bridge/events"), call_next))
    assert resp.status_code == 499


def test_real_responses_pass_through(slow_request_log_middleware):
    from starlette.responses import JSONResponse

    async def call_next(_request):
        return JSONResponse({"ok": True}, status_code=200)

    mw = slow_request_log_middleware(lambda *a: None)
    resp = asyncio.run(mw.dispatch(_request("/api/health"), call_next))
    assert resp.status_code == 200

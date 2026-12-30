"""Run the real app against a model/search provider the test can hold open.

Use this to check that one slow request does not freeze the others. The tests
start ``uvicorn app:app`` in a child process, because the fault they look for
(a blocking call on the server's event loop) does not exist in ``TestClient``.

``HeldProvider`` answers every request only after the test releases it, so a
check never depends on how long a provider "usually" takes: while a provider
request is held, an unrelated request either gets an answer or the server is
blocked. ``unrelated_request_report`` does that for every provider request one
feature makes.

Do not stretch this to cover ordinary route tests; ``TestClient`` is far
cheaper. The app runs with login off, without the tool index, and without MCP
servers unless a test asks for them; ``client()`` proves that the test is its
person.
"""
from __future__ import annotations

import json
import hashlib
import hmac
import os
import queue
import socket
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

import httpx

from src.local_operator import _COOKIE_PURPOSE, COOKIE, KEY_FILE

ROOT = Path(__file__).resolve().parents[2]

# An idle server answers in about 0.01 seconds; the rest is room for a busy CI
# machine. A blocked server never answers, because the test holds the provider.
RESPONSIVE_SECONDS = 2.0
_HOLD_LIMIT_SECONDS = 30.0
_START_LIMIT_SECONDS = 120.0
_FEATURE_LIMIT_SECONDS = 120.0
# The app runs with login off; this proves that the test is its person.
_LOCAL_KEY = "live-app-test-key-that-guards-nothing-at-all"
_LOCAL_SESSION = f"{int(time.time()) + 24 * 60 * 60}.{'0' * 32}"
_LOCAL_COOKIE = f"{_LOCAL_SESSION}.{hmac.new(_LOCAL_KEY.encode(), _COOKIE_PURPOSE + _LOCAL_SESSION.encode(), hashlib.sha256).hexdigest()}"
# For a test that writes its own request instead of using LiveApp.client().
SESSION_COOKIE = f"{COOKIE}={_LOCAL_COOKIE}"

_SEED = """
import os
from core.database import ModelEndpoint, SessionLocal, init_db
init_db()
db = SessionLocal()
db.add(ModelEndpoint(id="fake", name="Fake", base_url=os.environ["HELD_PROVIDER"] + "/v1",
                     cached_models='["fake"]', is_enabled=True, endpoint_kind="local"))
db.commit()
from src.settings import load_settings, save_settings
settings = load_settings()
settings.update(stt_enabled=True, stt_provider="endpoint:fake", tts_provider="endpoint:fake",
                vision_model="fake", search_provider="searxng",
                search_url=os.environ["HELD_PROVIDER"], search_fallback_chain=[])
save_settings(settings)
"""


@dataclass
class HeldRequest:
    path: str
    body: bytes = b""
    _release: threading.Event = field(default_factory=threading.Event)
    drop: bool = False

    def release(self, *, drop: bool = False) -> None:
        """Let the provider answer, or close the connection without an answer."""
        self.drop = drop
        self._release.set()


class HeldProvider:
    """OpenAI-compatible model server, speech API and SearXNG in one."""

    def __init__(self, answer: Callable[[str, bytes], tuple[int, str, bytes]] | None = None) -> None:
        answer = answer or _answer
        self.arrivals: queue.Queue[HeldRequest] = queue.Queue()
        self.holding = False
        self.served: list[str] = []
        # Extra answers: path -> (status, JSON value).
        self.replies: dict[str, tuple[int, object]] = {}
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def _serve(self):
                body = self.rfile.read(int(self.headers.get("content-length") or 0))
                path = urlsplit(self.path).path
                if provider.holding:
                    held = HeldRequest(path, body)
                    provider.arrivals.put(held)
                    held._release.wait(_HOLD_LIMIT_SECONDS)
                    if held.drop:
                        self.close_connection = True
                        self.connection.shutdown(socket.SHUT_RDWR)
                        return
                provider.served.append(path)
                if path in provider.replies:
                    status, value = provider.replies[path]
                    kind, payload = "application/json", json.dumps(value).encode()
                else:
                    status, kind, payload = answer(self.path, body)
                try:
                    self.send_response(status)
                    self.send_header("content-type", kind)
                    self.send_header("content-length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                except OSError:
                    pass  # the app gave up on this request

            do_GET = do_POST = _serve

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def next_request(self, path: str, containing: str = "") -> HeldRequest:
        """The next held request to ``path`` with ``containing`` in its body.
        Other requests, such as a chat's background work, are answered."""
        while True:
            held = self.arrivals.get(timeout=20)
            if held.path == path and containing.encode() in held.body:
                return held
            held.release()

    def stop_holding(self) -> None:
        self.holding = False
        while True:
            try:
                self.arrivals.get_nowait().release()
            except queue.Empty:
                return

    def close(self) -> None:
        self.stop_holding()
        self._server.shutdown()
        self._server.server_close()


def _answer(target: str, body: bytes) -> tuple[int, str, bytes]:
    path = urlsplit(target).path

    def as_json(value) -> tuple[int, str, bytes]:
        return 200, "application/json", json.dumps(value).encode()

    if path.endswith("/models"):
        return as_json({"data": [{"id": "fake", "object": "model", "context_length": 32000}]})
    if path.endswith("/audio/speech"):
        return 200, "audio/wav", b"RIFF" + b"\0" * 100
    if path.endswith("/audio/transcriptions"):
        return as_json({"text": "transcribed"})
    if path == "/search":
        return as_json({"results": [{"title": "t", "url": "http://page.invalid/", "content": "c"}]})
    if path.endswith("/chat/completions"):
        if json.loads(body).get("stream"):
            chunks = [
                {"choices": [{"index": 0, "delta": {"content": "hello"}}]},
                {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            ]
            text = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"
            return 200, "text/event-stream", text.encode()
        return as_json({"choices": [{"index": 0, "finish_reason": "stop",
                                     "message": {"role": "assistant", "content": "hello"}}]})
    return 404, "application/json", b"{}"


class LiveApp:
    """The app in a child process, with its own data directory."""

    def __init__(self, provider: HeldProvider, *, module: str = "app:app", mcp: bool = False,
                 env: dict[str, str] | None = None) -> None:
        self._module = module
        self._dir = tempfile.TemporaryDirectory(prefix="live-app-")
        self.data_dir = data = Path(self._dir.name)
        extra = env
        env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
        env.update(
            ODYSSEUS_DATA_DIR=str(data), DATABASE_URL=f"sqlite:///{data / 'app.db'}",
            AUTH_ENABLED="false", ODYSSEUS_DISABLE_MCP="0" if mcp else "1", ODYSSEUS_TOOL_INDEX_PREWARM="0",
            SEARXNG_INSTANCE=provider.url, HELD_PROVIDER=provider.url,
            PYTHONPATH=str(ROOT), PYTHONDONTWRITEBYTECODE="1", PYTHON_DOTENV_DISABLED="1",
        )
        env.update(extra or {})
        subprocess.run([sys.executable, "-c", _SEED], cwd=ROOT, env=env, check=True,
                       capture_output=True, timeout=_START_LIMIT_SECONDS)
        (data / KEY_FILE).write_text(_LOCAL_KEY)
        self._env = env
        self._log = open(data / "app.log", "w+b")
        self.start()

    def start(self) -> None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"
        self._process = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", self._module, "--host", "127.0.0.1", "--port", str(port),
             "--no-access-log"],
            cwd=ROOT, env={**self._env, "APP_PORT": str(port), "ODYSSEUS_INTERNAL_BASE": self.url}, stdout=self._log, stderr=subprocess.STDOUT,
        )
        try:
            self._wait_until_ready()
        except BaseException:
            self.close()
            raise

    def _wait_until_ready(self) -> None:
        deadline = time.monotonic() + _START_LIMIT_SECONDS
        pause = threading.Event()
        while time.monotonic() < deadline and self._process.poll() is None:
            try:
                if self.client(timeout=5).get("/api/health").status_code == 200:
                    return
            except httpx.HTTPError:
                pause.wait(0.2)
        raise RuntimeError("The app did not start:\n" + self.log_tail())

    @property
    def pid(self) -> int:
        return self._process.pid

    def log_tail(self) -> str:
        self._log.flush()
        return Path(self._log.name).read_text(errors="replace")[-4000:]

    def client(self, timeout: float = _FEATURE_LIMIT_SECONDS) -> httpx.Client:
        return httpx.Client(base_url=self.url, timeout=timeout, trust_env=False,
                            cookies={COOKIE: _LOCAL_COOKIE})

    def answers_unrelated_request(self) -> bool:
        try:
            with self.client(timeout=RESPONSIVE_SECONDS) as client:
                return client.get("/api/health").status_code == 200
        except httpx.TimeoutException:
            return False

    def kill(self) -> None:
        """End the app with SIGKILL, so that nothing in it can clean up."""
        self._process.kill()
        self._process.wait()

    def stop(self) -> None:
        """End the app as a normal restart does."""
        self._process.terminate()
        try:
            self._process.wait(15)
        except subprocess.TimeoutExpired:
            self.kill()

    def close(self) -> None:
        self.stop()
        self._log.close()
        self._dir.cleanup()


class Background:
    """One feature request running in a thread."""

    def __init__(self, call: Callable[[], object]) -> None:
        self._result: object = None
        self._error: BaseException | None = None

        def run():
            try:
                self._result = call()
            except BaseException as exc:
                self._error = exc

        self._thread = threading.Thread(target=run, daemon=True)
        self._thread.start()

    @property
    def running(self) -> bool:
        return self._thread.is_alive()

    def result(self):
        self._thread.join(_FEATURE_LIMIT_SECONDS)
        assert not self.running, "the feature request did not finish"
        if self._error:
            raise self._error
        return self._result


def unrelated_request_report(app: LiveApp, provider: HeldProvider, feature: Callable[[], object]):
    """Run ``feature`` and hold each provider request it makes until an
    unrelated request was answered or timed out.

    Returns ``(feature result, provider paths called, paths that froze the app)``.
    """
    called: list[str] = []
    froze: list[str] = []
    provider.holding = True
    try:
        request = Background(feature)
        while request.running or not provider.arrivals.empty():
            try:
                held = provider.arrivals.get(timeout=0.05)
            except queue.Empty:
                continue
            called.append(held.path)
            if not app.answers_unrelated_request():
                froze.append(held.path)
            held.release()
        return request.result(), called, froze
    finally:
        provider.stop_holding()


def longest_unrelated_wait(app: LiveApp, feature: Callable[[], object]) -> tuple[float, float]:
    """``(seconds the feature took, longest unrelated request meanwhile)``."""
    longest = 0.0
    with app.client() as client:
        started = time.monotonic()
        request = Background(feature)
        while request.running:
            sent = time.monotonic()
            client.get("/api/health")
            longest = max(longest, time.monotonic() - sent)
        request.result()
        return time.monotonic() - started, longest

"""A stand-in model server that keeps the exact bytes of each request.

``answers`` holds one function per expected request. When it is empty, the
server says "hello" in whichever format the path calls for.
"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Iterable, Optional
from urllib.parse import urlsplit

Answer = tuple[int, str, bytes]


def events(chunks: Iterable[Any], *, done: bool = True) -> Answer:
    text = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks)
    return 200, "text/event-stream", (text + ("data: [DONE]\n\n" if done else "")).encode()


def openai_answer(text: str = "hello", *, tool: Optional[tuple[str, dict]] = None,
                  usage: Optional[dict] = None) -> Callable[[dict], Answer]:
    delta: dict[str, Any] = {"content": text}
    if tool is not None:
        delta = {"tool_calls": [{"index": 0, "id": f"call_{tool[0]}", "type": "function", "function": {
            "name": tool[0], "arguments": json.dumps(tool[1])}}]}
    last: dict[str, Any] = {"choices": [
        {"index": 0, "delta": {}, "finish_reason": "tool_calls" if tool else "stop"}]}

    def answer(payload: dict) -> Answer:
        extra = [{"choices": [], "usage": usage}] if usage is not None else []
        if payload.get("stream"):
            return events([{"choices": [{"index": 0, "delta": delta}]}, last, *extra])
        body = {"choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": text}}]}
        if usage is not None:
            body["usage"] = usage
        return 200, "application/json", json.dumps(body).encode()
    return answer


def anthropic_answer(text: str = "hello", *, start: Optional[dict] = None,
                     end: Optional[dict] = None) -> Callable[[dict], Answer]:
    message: dict[str, Any] = {"model": "claude", "role": "assistant"}
    if start is not None:
        message["usage"] = start
    delta: dict[str, Any] = {"type": "message_delta", "delta": {"stop_reason": "end_turn"}}
    if end is not None:
        delta["usage"] = end
    return lambda payload: events([
        {"type": "message_start", "message": message},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}},
        {"type": "content_block_stop", "index": 0},
        delta,
        {"type": "message_stop"},
    ], done=False)


def too_big(limit: int) -> Callable[[dict], Answer]:
    """The refusal an OpenAI-style server gives a request over its window."""
    message = (f"This model's maximum context length is {limit} tokens. "
               f"However, your messages resulted in {limit * 2} tokens.")
    body = {"error": {"message": message, "type": "invalid_request_error",
                      "code": "context_length_exceeded"}}
    return lambda payload: (400, "application/json", json.dumps(body).encode())


class ModelServer:
    def __init__(self, context_length: int = 32000) -> None:
        self.context_length = context_length
        self.bodies: list[bytes] = []
        self.answers: list[Callable[[dict], Answer]] = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def _serve(self):
                body = self.rfile.read(int(self.headers.get("content-length") or 0))
                status, kind, payload = server._answer(urlsplit(self.path).path, body)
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

    def _answer(self, path: str, body: bytes) -> Answer:
        if path.endswith(("/chat/completions", "/messages")):
            self.bodies.append(body)
            if self.answers:
                answer = self.answers.pop(0)
            else:
                answer = anthropic_answer() if path.endswith("/messages") else openai_answer()
            return answer(json.loads(body))
        if path.endswith("/models"):
            return 200, "application/json", json.dumps({"data": [
                {"id": "fake", "object": "model", "context_length": self.context_length}]}).encode()
        return 404, "application/json", b"{}"

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

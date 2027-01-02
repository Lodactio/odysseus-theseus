"""Record what each model request held, without slowing or changing it.

A feature opens a :class:`ContextRun` for a chat turn or an agent run and
tells it what was found, what was cut, and which messages it is about to send.
The HTTP client's hooks then hand over the exact bytes. Every call only puts a
reference on a queue. Hashing, comparing and saving happen on one background
thread, so records are made in order.

Nothing here raises into the caller. If the thread falls behind, records are
dropped and the next one is marked incomplete.
"""
from __future__ import annotations

from collections import deque
import copy
from dataclasses import dataclass, field
import json
import logging
import threading
import time
from typing import Any, Callable, Mapping, Optional, Protocol, Sequence
import uuid

from src.context import wire
from src.context.builder import FoundItem, RunState, view_of
from src.context.types import (
    ContextRequest, Fit, LeftOutWhy, ProviderUsage, SourceReport, Target, plain,
)

logger = logging.getLogger(__name__)

EXTENSION_KEY = "theseus_context_run"

# Memory guards for a disk that stops answering. In normal use the queue holds
# a handful of entries.
_MAX_WAITING_EVENTS = 2048
_MAX_WAITING_BODY_BYTES = 256 * 1024 * 1024


@dataclass(frozen=True)
class SavedRecord:
    id: str
    owner: str
    chat_id: str
    run_id: str
    run_started_at: float
    sent_at: float
    manifest: Mapping[str, Any]
    trace: Mapping[str, Any]
    text: Optional[str] = None     # only when saving full text is on


class RecordSink(Protocol):
    def save(self, record: SavedRecord) -> None: ...
    def finish(self, record_id: str, result: Mapping[str, Any]) -> None: ...


def _frozen(messages: Sequence[Any]) -> list[dict]:
    """A copy that later edits to the message list or its entries don't reach."""
    copies = []
    for message in messages or ():
        if isinstance(message, Mapping):
            copy = dict(message)
            if isinstance(copy.get("content"), list):
                copy["content"] = list(copy["content"])
            copies.append(copy)
    return copies


def _quietly(method):
    """Recording must never break a reply."""
    def wrapped(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        except Exception as error:
            logger.warning("[context-record] %s failed: %s", method.__name__, type(error).__name__)
            return None
    wrapped.__name__ = method.__name__
    wrapped.__doc__ = method.__doc__
    return wrapped


@dataclass
class _RunData:
    """What the background thread knows about one run."""

    state: RunState
    last_id: str = ""
    target: Target = Target()
    result: dict[str, Any] = field(default_factory=dict)
    queries: dict[str, str] = field(default_factory=dict)
    original_history: Optional[list[dict]] = None
    offered_messages: Optional[list[dict]] = None
    latest_offered_messages: Optional[list[dict]] = None
    prepared_messages: Optional[list[dict]] = None
    rendered_messages: Optional[list[dict]] = None


def _without_inline_media(value: Any) -> Any:
    """Remove recognized inline media forms from an inspection copy."""
    from src.attachment_refs import strip_inline_data_urls

    if isinstance(value, str):
        return strip_inline_data_urls(value)
    if isinstance(value, Mapping):
        kind = value.get('type')
        if isinstance(kind, str) and kind in {'audio', 'input_audio', 'file', 'input_file', 'document', 'base64'}:
            return {'type': kind, 'content': '[inline media removed]'}
        return {str(k): ('[inline media removed]' if k in {
                             'input_audio', 'file_data', 'fileData', 'b64_json', 'inline_data', 'inlineData'
                         }
                         else _without_inline_media(v)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_without_inline_media(item) for item in value]
    return value


def _inspection_messages(messages: Sequence[Mapping[str, Any]]) -> list[dict]:
    """Copy inspectable fields, removing inline media and private bookkeeping."""

    result = []
    for message in messages or ():
        if not isinstance(message, Mapping):
            continue
        item = {key: message[key] for key in ('role', 'content', 'name', 'tool_call_id', 'tool_calls')
                if key in message}
        metadata = message.get('metadata')
        if isinstance(metadata, Mapping):
            item['metadata'] = {key: metadata[key] for key in (
                '_db_id', 'source', 'provenance_origin', 'instructional_authority',
                'association', 'trusted', 'tool_gate_untrusted', 'tool_call_id',
            ) if key in metadata}
        result.append(_without_inline_media(wire.without_images(item)))
    return result


class ContextRun:
    """One chat turn or agent run. Requests in a run are sent one at a time."""

    def __init__(
        self,
        recorder: "Recorder",
        request: ContextRequest,
        *,
        save_text: bool,
        canonical_shadow_sink: Optional[Callable[[Any], None]] = None,
    ) -> None:
        self.id = uuid.uuid4().hex
        self.started_at = recorder.clock()
        self.request = request
        self.save_text = save_text
        self._recorder = recorder
        self._canonical_shadow_sink = canonical_shadow_sink
        self._data = _RunData(RunState(self.id, request))
        # The newest usage object of the last request, until the thread reads it.
        self._usage: dict[str, Any] = {}

    def _later(self, work: Callable[[], None], size: int = 0) -> None:
        self._recorder.put(self, work, size)

    # ── What was found and what was cut ──

    @_quietly
    def original(self, messages: Sequence[Mapping[str, Any]]) -> None:
        """Keep the first available history view only for opt-in inspection."""
        if not self.save_text:
            return
        snapshot = _inspection_messages(messages)
        size = len(json.dumps(snapshot, ensure_ascii=False).encode('utf-8'))
        def work() -> None:
            if self._data.original_history is None:
                self._data.original_history = snapshot
        self._later(work, size)

    @_quietly
    def offer(self, messages: Sequence[Mapping[str, Any]]) -> None:
        """Messages this run has to choose from. Report them if they go missing."""
        copies = _frozen(messages)
        snapshot = _inspection_messages(messages) if self.save_text else None
        size = len(json.dumps(snapshot, ensure_ascii=False).encode('utf-8')) if snapshot is not None else 0
        def work() -> None:
            self._data.state.offer([view_of(m) for m in copies])
            if snapshot is not None:
                if self._data.offered_messages is None:
                    self._data.offered_messages = snapshot
                self._data.latest_offered_messages = snapshot
        self._later(work, size)

    @_quietly
    def found(self, items: Sequence[FoundItem]) -> None:
        items = list(items)
        self._later(lambda: self._data.state.found.extend(items))

    @_quietly
    def source(self, report: SourceReport, *, query: str = "") -> None:
        """``query`` is kept only when saving full text is on."""
        def work() -> None:
            self._data.state.sources.append(report)
            if query and self.save_text:
                self._data.queries[report.name] = query
        self._later(work)

    @_quietly
    def stage(
        self, name: str, before: Sequence[Mapping[str, Any]], after: Sequence[Mapping[str, Any]],
        *, why: LeftOutWhy = LeftOutWhy.UNKNOWN, context_why: Optional[LeftOutWhy] = None,
        ms: Optional[float] = None, model_calls: int = 0,
    ) -> None:
        """A step replaced ``before`` with ``after``.

        ``why`` covers conversation turns. ``context_why`` covers instructions
        and added context, when the reason differs. A step before the first
        ``begin`` counts for every request of the run.
        """
        if before is after:
            return
        old, new = _frozen(before), _frozen(after)
        self._later(lambda: self._data.state.add_stage(
            name, [view_of(m) for m in old], [view_of(m) for m in new],
            why=why, context_why=context_why or why,
            ms=ms, model_calls=model_calls,
        ))

    # ── The request ──

    @_quietly
    def begin(self, path: str, round_number: int = 1) -> None:
        """A new round. Its own cuts start from an empty list."""
        def work() -> None:
            state = self._data.state
            state.path, state.round = path, round_number
            state.round_stages = []
        self._later(work)

    @_quietly
    def prepared(self, messages: Sequence[Mapping[str, Any]], *, provider: str = "", harness: str = "") -> None:
        """The last list of messages before it is turned into the provider's format."""
        copies = _frozen(messages)
        snapshot = _inspection_messages(messages) if self.save_text else None
        size = len(json.dumps(snapshot, ensure_ascii=False).encode('utf-8')) if snapshot is not None else 0
        def work() -> None:
            self._data.state.prepared = [view_of(m) for m in copies]
            self._data.target = Target(provider=provider, harness=harness)
            self._data.prepared_messages = snapshot
        self._later(work, size)

    @_quietly
    def rendered(self, messages: Sequence[Mapping[str, Any]]) -> None:
        """Record the disposable rendered messages before provider conversion."""
        if not self.save_text:
            return
        snapshot = _inspection_messages(messages)
        size = len(json.dumps(snapshot, ensure_ascii=False).encode('utf-8'))
        self._later(lambda: setattr(self._data, 'rendered_messages', snapshot), size)

    @_quietly
    def shadow_canonical(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        tools: Optional[Sequence[Mapping[str, Any]]] = None,
        provider: str = "",
        model: str = "",
        session_id: str = "",
        prompt_slots: Sequence[Any] = (),
    ) -> None:
        """Opt-in read-only canonical projection. Does nothing unless a shadow sink is set."""
        sink = self._canonical_shadow_sink
        if sink is None:
            return
        snapshot = copy.deepcopy(list(messages or ()))
        tools_snapshot = copy.deepcopy(list(tools)) if tools else None
        slots_snapshot = tuple(prompt_slots) if prompt_slots else ()

        def work() -> None:
            try:
                from src.context.canonical import project_canonical_request

                canonical = project_canonical_request(
                    snapshot,
                    request=self.request,
                    run_id=self.id,
                    session_id=session_id,
                    tools=tools_snapshot,
                    prompt_slots=slots_snapshot,
                    provider=provider,
                    model=model,
                )
                sink(canonical)
            except Exception as error:
                # Shadow failures must never mark the real request Manifest incomplete.
                logger.warning("[context-record] shadow_canonical failed: %s", type(error).__name__)

        self._later(work)

    def extensions(self) -> dict[str, Any]:
        """Pass to the HTTP client with the request, so its hooks find this run."""
        return {EXTENSION_KEY: self}

    @_quietly
    def sent(self, request: Any) -> None:
        """``request`` is the httpx.Request about to go out."""
        body = request.content
        sent_at = self._recorder.clock()
        self._usage = {}
        self._later(lambda: self._save(body, sent_at), len(body))

    @_quietly
    def answered(self, status: int) -> None:
        self._later(lambda: self._finish(status=status))

    @_quietly
    def usage(self, raw: Any, api: str) -> None:
        """The provider's own usage object for the last request, unchanged.

        Some servers repeat it with every piece of the answer. The last counts.
        """
        latest = self._usage
        waiting = "raw" in latest
        latest["raw"] = dict(raw) if isinstance(raw, Mapping) else None
        if not waiting:
            self._later(lambda: self._finish(usage=plain(wire.read_usage(latest.pop("raw"), api))))

    @_quietly
    def too_big(self) -> None:
        """The provider refused the last request because of its size."""
        self._later(lambda: self._finish(fit=Fit.DOES_NOT_FIT.value))

    # ── On the background thread ──

    def _save(self, body: bytes, sent_at: float) -> None:
        started = time.perf_counter()
        data, recorder = self._data, self._recorder
        data.last_id, data.result = "", {}
        record_id = uuid.uuid4().hex
        manifest, trace, payload = data.state.build(record_id, body, sent_at, data.target)
        text = None
        if self.save_text:
            text = recorder.redact(json.dumps(
                {"original_history": data.original_history, "offered_messages": data.offered_messages,
                 "latest_offered_messages": data.latest_offered_messages,
                 "prepared_messages": data.prepared_messages, "rendered_messages": data.rendered_messages,
                 "request": _without_inline_media(wire.without_images(payload)), "search_queries": data.queries},
                ensure_ascii=False,
            ))
        manifest_data = plain(manifest)
        # The store knows the owner, so that renaming a user changes one place.
        manifest_data["request"]["caller"].pop("user", None)
        trace_data = plain(trace)
        trace_data["record_ms"] = round((time.perf_counter() - started) * 1000, 2)
        recorder.sink.save(SavedRecord(
            id=record_id, owner=self.request.caller.user,
            chat_id=self.request.caller.chat_id or "", run_id=self.id,
            run_started_at=self.started_at, sent_at=sent_at,
            manifest=manifest_data, trace=trace_data, text=text,
        ))
        data.state.incomplete = False
        data.last_id = record_id

    def _finish(self, **result: Any) -> None:
        data = self._data
        if data.last_id:
            # Said outright, because a missing count must never read as zero.
            data.result.setdefault("usage", plain(ProviderUsage(reported=False)))
            data.result.update(result)
            self._recorder.sink.finish(data.last_id, data.result)


class Recorder:
    """The queue and the one thread that empties it."""

    def __init__(
        self, sink: RecordSink, *, redact: Callable[[str], str],
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.sink = sink
        self.redact = redact
        self.clock = clock
        self._ready = threading.Condition()
        self._waiting: deque[tuple[ContextRun, Callable[[], None], int]] = deque()
        self._waiting_bytes = 0
        self._busy = False
        self._thread: Optional[threading.Thread] = None

    def run(
        self,
        request: ContextRequest,
        *,
        save_text: bool = False,
        canonical_shadow_sink: Optional[Callable[[Any], None]] = None,
    ) -> ContextRun:
        return ContextRun(
            self,
            request,
            save_text=save_text,
            canonical_shadow_sink=canonical_shadow_sink,
        )

    def put(self, run: ContextRun, work: Callable[[], None], size: int) -> None:
        with self._ready:
            if (len(self._waiting) >= _MAX_WAITING_EVENTS
                    or self._waiting_bytes + size > _MAX_WAITING_BODY_BYTES):
                run._data.state.incomplete = True
                return
            self._waiting.append((run, work, size))
            self._waiting_bytes += size
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._empty, name="context-recorder", daemon=True)
                self._thread.start()
            self._ready.notify_all()

    def _empty(self) -> None:
        while True:
            with self._ready:
                while not self._waiting:
                    self._ready.wait()
                run, work, size = self._waiting.popleft()
                self._busy = True
            try:
                work()
            except Exception as error:
                run._data.state.incomplete = True
                logger.warning("[context-record] not saved: %s", type(error).__name__)
            finally:
                # Let go of the request before waiting for the next one.
                del run, work
                with self._ready:
                    self._waiting_bytes -= size
                    self._busy = False
                    self._ready.notify_all()

    def flush(self, timeout: Optional[float] = None) -> bool:
        """Wait until everything queued so far is saved. False if it took too long."""
        with self._ready:
            return self._ready.wait_for(lambda: not self._waiting and not self._busy, timeout)


async def _on_request(request: Any) -> None:
    run = request.extensions.get(EXTENSION_KEY)
    if run is not None:
        run.sent(request)


async def _on_response(response: Any) -> None:
    run = response.request.extensions.get(EXTENSION_KEY)
    if run is not None:
        run.answered(response.status_code)


def http_hooks() -> dict[str, list]:
    """``event_hooks`` for an httpx.AsyncClient that sends model requests."""
    return {"request": [_on_request], "response": [_on_response]}

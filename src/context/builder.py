"""Work out what one request held and what was left out.

:class:`RunState` follows one run (a chat turn or an agent run) through the
messages it was offered, the steps that cut them down, and each request that
was sent. An item counts as included only when its text is found in the body
that was sent, whatever the earlier steps said.

Only the recorder's own thread uses this module.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, replace
import hashlib
import json
from typing import Any, Mapping, Optional, Sequence

from src.context import wire
from src.context.types import (
    AssemblyTrace, ContextRequest, Coverage, Fit, IncludedItem, ItemRef,
    LeftOutItem, LeftOutWhy, Level, Manifest, Reason, SourceReport,
    SourceState, StageReport,
)

# Enough characters to recognise the shortened copy of a message.
_SAME_START_CHARS = 32
# Shorter text can turn up in a request by chance, so finding it proves nothing.
_FOUND_BY_CHANCE_CHARS = 32

_SUMMARY_STARTS = ("[Conversation summary", "Conversation Summary")
_SOURCE_LINE = "\nSource: "

# metadata.source labels, up to the first colon. The rest of a label can hold
# a web address or a title, so an unlisted label is recorded as "other".
_SOURCE_NAMES = frozenset({
    "active editor document", "active email reader", "agents.md",
    "available skills index", "backend runtime context", "background job output",
    "client runtime context", "completed background research",
    "current chat uploaded files", "current date and time",
    "document writing style", "email writing style",
    "injected research context", "integrations", "internal tool request",
    "mcp tools", "persona memory", "prefetched search context",
    "previous turn source references", "recent tool context",
    "research context", "research report", "retrieved documents", "saved memory",
    "selected notes and todos", "skills", "tool execution results",
    "tool visual evidence", "web page", "web page fetch failure",
    "web search results", "youtube transcript",
})
_FOUND_BY_SEARCH = frozenset({
    "retrieved documents", "saved memory: retrieved context", "web search results",
})
_CHOSEN_BY_USER = frozenset({"selected notes and todos", "current chat uploaded files"})
_KNOWN_AUTHORITIES = frozenset({"scoped_skill_procedure", "scoped_writing_style", "task"})
_KNOWN_ASSOCIATIONS = frozenset({"following_user", "previous_tool_result", "auxiliary_task_input"})


def _source_name(label: str) -> str:
    name = label.split(":", 1)[0].strip()
    return name if not label or name in _SOURCE_NAMES else "other"


@dataclass(frozen=True)
class View:
    """One message as some step saw it."""

    role: str
    texts: tuple[str, ...]
    call_ids: tuple[str, ...]
    images: int
    image_bytes: int
    row_id: str
    label: str                     # metadata.source, lower case
    trusted: Optional[bool]
    instructional_authority: str
    association: str
    injected: bool                 # added by the harness for one round
    is_summary: bool
    digest: str

    @property
    def text(self) -> str:
        return "\n".join(self.texts)

    @property
    def own_text(self) -> str:
        """The text without the warning that wraps every untrusted message."""
        text = self.text
        start = text.find(_SOURCE_LINE) if self.label else -1
        return text[text.find("\n", start + 1) + 1:] if start >= 0 else text


def view_of(message: Mapping[str, Any]) -> View:
    # Not every provider is sent earlier reasoning, so it doesn't decide a match.
    part = wire.read_message(
        "messages", {key: value for key, value in message.items() if key != "reasoning_content"})
    metadata = message.get("metadata")
    metadata = metadata if isinstance(metadata, Mapping) else {}
    text = "\n".join(part.texts)
    return View(
        role=part.role,
        texts=tuple(part.texts),
        call_ids=tuple(sorted(part.call_ids)),
        images=part.images,
        image_bytes=part.image_bytes,
        row_id=str(metadata.get("_db_id") or ""),
        label=str(metadata.get("source") or "").strip().lower(),
        trusted=metadata.get("trusted") if isinstance(metadata.get("trusted"), bool) else None,
        instructional_authority=(metadata.get("instructional_authority")
                                 if isinstance(metadata.get("instructional_authority"), str)
                                 and metadata["instructional_authority"] in _KNOWN_AUTHORITIES else ""),
        association=(metadata.get("association") if isinstance(metadata.get("association"), str)
                     and metadata["association"] in _KNOWN_ASSOCIATIONS else ""),
        injected=bool(message.get("_agent_injected") or message.get("_harness_control")),
        is_summary=metadata.get("compacted") is True or text.lstrip().startswith(_SUMMARY_STARTS),
        digest=wire.digest(text if text else f"images:{part.images}:{part.image_bytes}"),
    )


@dataclass
class Known:
    """A message this run was offered, in its longest form."""

    view: View
    tracked: bool                  # report it when it is missing
    offered: bool = False          # chosen before the first request
    why: Optional[LeftOutWhy] = None
    stage: str = ""


@dataclass(frozen=True)
class FoundItem:
    """An item inside a message, such as one memory among several."""

    ref: ItemRef
    text: str
    source: str
    label: str                     # metadata.source of the message that carries it
    reason: Reason = Reason.UNKNOWN
    method: str = ""


@dataclass
class RunState:
    run_id: str
    request: ContextRequest
    path: str = ""
    round: int = 0
    sequence: int = 0
    known: list[Known] = field(default_factory=list)
    found: list[FoundItem] = field(default_factory=list)
    sources: list[SourceReport] = field(default_factory=list)
    turn_stages: list[StageReport] = field(default_factory=list)
    round_stages: list[StageReport] = field(default_factory=list)
    prepared: list[View] = field(default_factory=list)
    incomplete: bool = False
    _by_row: dict[str, list[int]] = field(default_factory=lambda: defaultdict(list))
    _by_call: dict[tuple[str, str], list[int]] = field(default_factory=lambda: defaultdict(list))
    _by_digest: dict[str, list[int]] = field(default_factory=lambda: defaultdict(list))

    # ── Following messages from step to step ──

    def _add(self, view: View, tracked: bool) -> int:
        index = len(self.known)
        self.known.append(Known(view, tracked))
        if view.row_id:
            self._by_row[view.row_id].append(index)
        for call_id in view.call_ids:
            self._by_call[view.role, call_id].append(index)
        self._by_digest[view.digest].append(index)
        return index

    def _candidates(self, view: View):
        rows = self._by_row.get(view.row_id, ()) if view.row_id else ()
        yield from (i for i in reversed(rows) if self.known[i].view.digest == view.digest)
        yield from (i for i in reversed(rows) if self.known[i].view.role == view.role)
        for call_id in view.call_ids:
            yield from reversed(self._by_call.get((view.role, call_id), ()))
        yield from reversed(self._by_digest.get(view.digest, ()))

    def match(self, views: Sequence[View]) -> list[int]:
        """The known message behind each view. New ones are added.

        Works from the end, because trimming drops the oldest of two equal
        messages first.
        """
        claimed: set[int] = set()
        result: list[int] = [-1] * len(views)
        for position in range(len(views) - 1, -1, -1):
            for index in self._candidates(views[position]):
                if index not in claimed:
                    claimed.add(index)
                    result[position] = index
                    break
        for position, view in enumerate(views):
            if result[position] >= 0:
                continue
            index = self._shortened_from(view, claimed)
            if index is None:
                index = self._add(
                    view, not view.injected and (view.role in ("assistant", "tool") or bool(view.label)))
            claimed.add(index)
            result[position] = index
        return result

    def _shortened_from(self, view: View, claimed: set[int]) -> Optional[int]:
        start = view.own_text[:_SAME_START_CHARS]
        if len(start) < _SAME_START_CHARS or view.is_summary:
            return None
        for index in range(len(self.known) - 1, -1, -1):
            other = self.known[index].view
            if (index not in claimed and other.role == view.role and other.label == view.label
                    and len(other.text) > len(view.text) and other.own_text.startswith(start)):
                return index
        return None

    def offer(self, views: Sequence[View]) -> None:
        for index in self.match(views):
            self.known[index].tracked = self.known[index].offered = True

    def add_stage(
        self, name: str, before: Sequence[View], after: Sequence[View], *,
        why: LeftOutWhy, context_why: LeftOutWhy,
        ms: Optional[float], model_calls: int,
    ) -> None:
        had = self.match(before)
        kept = set(self.match(after))
        for index in had:
            item = self.known[index]
            if index not in kept:
                in_conversation = item.view.role != "system" and not item.view.label
                item.why, item.stage = (why if in_conversation else context_why), name
        report = StageReport(
            name=name, messages_before=len(before), messages_after=len(after),
            tokens_before=sum(wire.text_tokens(view.text) for view in before),
            tokens_after=sum(wire.text_tokens(view.text) for view in after),
            ms=ms, model_calls=model_calls,
        )
        (self.round_stages if self.path else self.turn_stages).append(report)

    # ── One request ──

    def build(self, manifest_id: str, body: bytes, sent_at: float, target) -> tuple[Manifest, AssemblyTrace, Any]:
        """The manifest, its trace, and the decoded body."""
        self.sequence += 1
        payload = json.loads(body)
        parts = wire.read_parts(payload)
        finder = _Finder(parts, self.prepared)
        included: list[IncludedItem] = []
        carriers: list[tuple[int, View]] = []
        left_out: list[LeftOutItem] = []
        shortened: dict[str, Known] = {}

        sent = self.match(self.prepared)
        newest_user = max(
            (i for i, view in enumerate(self.prepared)
             if view.role == "user" and not view.label and not view.injected),
            default=-1,
        )
        missing = set(range(len(self.known))) - set(sent)
        for position, (index, view) in enumerate(zip(sent, self.prepared)):
            item = self.known[index]
            where = finder.find(view)
            if where is None:
                missing.add(index)
                continue
            full = item.view
            whole = full.digest == view.digest or len(view.text) >= len(full.text)
            if not whole:
                shortened[view.label] = item
            included.append(IncludedItem(
                ref=self._ref(full, version=view.digest),
                level=(Level.SUMMARY if view.is_summary else Level.FULL if whole else Level.EXCERPT),
                reason=self._reason(full, newest=position == newest_user),
                bytes=len(wire.text_bytes(view.text)),
                tokens=wire.text_tokens(view.text),
                parts=(where,),
                source=_source_name(view.label),
                images=view.images,
                images_left_out=max(0, full.images - view.images),
                original_bytes=None if whole else len(wire.text_bytes(full.text)),
                trusted=view.trusted,
                instructional_authority=view.instructional_authority,
                association=view.association,
            ))
            carriers.append((len(included) - 1, view))

        sent_labels = {view.label for view in self.prepared if view.label}
        for index in sorted(missing):
            item = self.known[index]
            view = item.view
            if not item.tracked:
                continue
            where = finder.find(view) if len(view.text) >= _FOUND_BY_CHANCE_CHARS else None
            if where is not None:
                included.append(IncludedItem(
                    ref=self._ref(view, version=view.digest),
                    level=Level.SUMMARY if view.is_summary else Level.FULL,
                    reason=self._reason(view, newest=False),
                    bytes=len(wire.text_bytes(view.text)), tokens=wire.text_tokens(view.text),
                    parts=(where,), source=_source_name(view.label), trusted=view.trusted,
                    instructional_authority=view.instructional_authority, association=view.association,
                ))
                carriers.append((len(included) - 1, view))
                continue
            if item.why is None and not item.offered and view.label in sent_labels:
                # A newer copy of the same block was sent, so nothing is missing.
                item.tracked = False
                continue
            left_out.append(LeftOutItem(
                ref=self._ref(view, version=view.digest),
                why=item.why or LeftOutWhy.UNKNOWN,
                bytes=len(wire.text_bytes(view.text)), tokens=wire.text_tokens(view.text),
                source=_source_name(view.label), at=item.stage,
            ))

        self._add_found(included, carriers, left_out, shortened, finder)
        cut = (LeftOutWhy.SPACE, LeftOutWhy.SUMMARIZED)
        reduced = any(item.why in cut for item in left_out) or any(
            item.level is Level.EXCERPT or item.images_left_out for item in included)
        manifest = Manifest(
            id=manifest_id, run_id=self.run_id, sequence=self.sequence,
            path=self.path, round=self.round, sent_at=sent_at,
            request=replace(self.request, target=replace(target, model=str(payload.get("model") or ""))),
            body_sha256=hashlib.sha256(body).hexdigest(), body_bytes=len(body),
            parts=tuple(part.report() for part in parts),
            tools=tuple(wire.read_tools(payload)),
            items=tuple(included), left_out=tuple(left_out),
            fit=Fit.REDUCED if reduced else Fit.COMPLETE,
            coverage=self._coverage(),
            has_untrusted_text=any(item.trusted is False for item in included),
            incomplete=self.incomplete,
        )
        trace = AssemblyTrace(
            id=manifest_id, stages=tuple(self.turn_stages + self.round_stages),
            sources=tuple(self.sources),
        )
        return manifest, trace, payload

    def _add_found(self, included, carriers, left_out, shortened, finder) -> None:
        for item in self.found:
            size = len(wire.text_bytes(item.text))
            carrier = next((
                (index, view) for index, view in carriers
                if view.label == item.label and item.text[:_SAME_START_CHARS] in view.text
            ), None)
            text = item.text if carrier is None else _longest_start(item.text, carrier[1].text)
            where = None
            if carrier is None and len(item.text) >= _FOUND_BY_CHANCE_CHARS:
                where = finder.find_text(item.text)
            if carrier is None and where is None:
                source = shortened.get(item.label) or next(
                    (known for known in reversed(self.known) if known.view.label == item.label), None)
                cut_here = source is not None and source is shortened.get(item.label)
                left_out.append(LeftOutItem(
                    ref=item.ref,
                    why=LeftOutWhy.SPACE if cut_here else (source and source.why) or LeftOutWhy.UNKNOWN,
                    bytes=size, tokens=wire.text_tokens(item.text),
                    source=item.source, method=item.method, at=source.stage if source else "",
                ))
                continue
            whole = len(text) == len(item.text)
            included.append(IncludedItem(
                ref=item.ref, level=Level.FULL if whole else Level.EXCERPT,
                reason=item.reason, bytes=len(wire.text_bytes(text)), tokens=wire.text_tokens(text),
                parts=included[carrier[0]].parts if carrier else (where,),
                source=item.source, method=item.method,
                within=carrier[0] if carrier else None,
                original_bytes=None if whole else size,
                trusted=False,
            ))

    @staticmethod
    def _ref(view: View, *, version: str) -> ItemRef:
        if view.is_summary:
            return ItemRef("summary", view.row_id, version)
        if view.label:
            return ItemRef("context", view.row_id, version)
        if view.role == "system":
            return ItemRef("instructions", "", version)
        if view.role == "tool":
            return ItemRef("tool_result", view.call_ids[0] if view.call_ids else "", version)
        return ItemRef("message", view.row_id, version)

    @staticmethod
    def _reason(view: View, *, newest: bool) -> Reason:
        if newest or view.label in _CHOSEN_BY_USER:
            return Reason.REQUIRED
        if view.label in _FOUND_BY_SEARCH:
            return Reason.RELEVANT
        if view.role == "system" and not view.label and not view.is_summary:
            return Reason.REQUIRED
        return Reason.UNKNOWN

    def _coverage(self) -> Coverage:
        states = [source.state for source in self.sources]
        weak = [s for s in states if s in (SourceState.UNAVAILABLE, SourceState.DEGRADED)]
        if weak:
            return Coverage.NONE if all(s is SourceState.UNAVAILABLE for s in states) else Coverage.PARTIAL
        if not states or SourceState.UNKNOWN in states:
            return Coverage.UNKNOWN
        return Coverage.FULL


def _longest_start(text: str, within: str) -> str:
    """The longest start of ``text`` that appears in ``within``."""
    if text in within:
        return text
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if text[:middle] in within:
            low = middle
        else:
            high = middle - 1
    return text[:low]


class _Finder:
    """Finds a message's text in the sent parts, starting near the last hit."""

    def __init__(self, parts: Sequence[wire.ReadPart], prepared: Sequence[View] | None = None) -> None:
        self.parts = parts
        self.prepared = prepared
        self.last = 0

    def _order(self):
        yield from range(self.last, len(self.parts))
        yield from range(0, self.last)

    @staticmethod
    def _role_matches(view: View, part: wire.ReadPart) -> bool:
        if part.role == view.role:
            return True
        # Anthropic encodes tool results as tool_result blocks on a user message.
        if view.role == "tool" and part.role == "user" and bool(view.call_ids):
            return any(call_id in part.call_ids for call_id in view.call_ids)
        return False

    def find_text(self, text: str, *, role: Optional[str] = None) -> Optional[int]:
        for index in self._order():
            part = self.parts[index]
            if role is not None and part.role != role:
                continue
            if any(text in sent for sent in part.texts):
                self.last = index
                return index
        return None

    def find(self, view: View) -> Optional[int]:
        from html import escape, unescape
        import re

        texts = [text.strip() for text in view.texts if text.strip()]
        is_compaction_summary = view.is_summary and view.role == "system" and not view.label
        for index in self._order():
            part = self.parts[index]
            if view.role == "server_context" or (is_compaction_summary and part.role != "system"):
                if self.prepared is not None and part.role not in {"user", "assistant", "tool"}:
                    continue
                rendered = "\n".join(part.texts)
                if self.prepared is not None:
                    authored = [item.text for item in self.prepared
                                if item.role in {"user", "assistant", "tool"} and item.text
                                and rendered.startswith(item.text)]
                    if authored:
                        rendered = rendered[len(max(authored, key=len)):]
                    elif rendered.startswith("<Server Task Input>"):
                        end = rendered.find("</Server Task Input>")
                        if end < 0:
                            continue
                        rendered = rendered[end + len("</Server Task Input>"):]
                    else:
                        continue
                blocks = re.finditer(r'<Server Injected source="([^\"]*)">(.*?)</Server Injected>', rendered, re.DOTALL)
                expected = [escape(text, quote=False) for text in texts]
                expected_label = "conversation compaction summary" if is_compaction_summary else view.label
                hit = any(
                    unescape(block.group(1)).strip().lower() == expected_label
                    and all(text in block.group(2) for text in expected)
                    for block in blocks
                )
                if hit:
                    self.last = index
                    return index
                continue
            if not self._role_matches(view, part):
                continue
            if view.call_ids:
                # Some providers get tool arguments in another form, so the
                # call's ID decides.
                hit = any(call_id in part.call_ids for call_id in view.call_ids) and (
                    view.role != "tool" or all(any(t in sent for sent in part.texts) for t in texts))
            elif texts:
                hit = all(any(t in sent for sent in part.texts) for t in texts)
            else:
                hit = bool(view.images) and part.images >= view.images
            if hit:
                self.last = index
                return index
        # Responses-style requests carry no call IDs.
        if view.call_ids and texts:
            return self.find_text(texts[0], role=view.role)
        return None

# src/chat_processor.py
import logging
import math
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple
from src.llm_timeouts import quick_llm_timeout
from src.chat_helpers import extract_urls
from src.youtube_handler import is_youtube_url
from src.context.builder import FoundItem
from src.context.types import ItemRef, Reason, SourceReport, SourceState
from src.context.wire import digest
from src.search import comprehensive_web_search, fetch_webpage_content
from src.context_receipts import carry
from src.prompt_security import UNTRUSTED_CONTEXT_POLICY, untrusted_context_message
from src.memory import MemoryStoreUnreadable, memory_version
from src.skill_catalog import format_skill_catalog, skill_context_message
from src.text_helpers import strip_think
from src.constants import MEMORY_RECALL_COUNT

logger = logging.getLogger(__name__)

_SEARCH_QUERY_HISTORY_TURNS = 4
_SEARCH_QUERY_HISTORY_TURN_CHARS = 500

_SEARCH_QUERY_MAX_CHARS = 200
_GENERATED_SEARCH_QUERY_MAX_CHARS = 150
_SEARCH_QUERY_TEMPERATURE = 0.1
_SEARCH_QUERY_MAX_TOKENS = 50
_SEARCH_QUERY_TIMEOUT_SECONDS = 15
# Memory retrieval relevance gates: a memory needs this much vector or keyword
# match to be considered, and this final score to be kept.
_HYBRID_RETRIEVE_DEFAULT_K = MEMORY_RECALL_COUNT
_MIN_VECTOR_SCORE = 0.20
_MIN_KEYWORD_SCORE = 0.08
_MIN_FINAL_SCORE = 0.12
# Retrieved-document text for a 128,000-token model; scales with the chat
# model's window and never goes below this (src/context_share.py).
_MAX_RAG_CONTEXT_CHARS = 10000
# Skip URL fetching for long or link-heavy pastes.
_URL_FETCH_MAX_MESSAGE_CHARS = 2000
_URL_FETCH_MAX_URLS = 3

def _search_query_messages(message: str, history: List[Any]) -> List[Dict[str, str]]:
    """Build the query extraction prompt, with recent turns to resolve references.

    A follow-up such as "Does he work with Jane?" has no searchable subject on
    its own. The current turn is already the last history entry when the session
    persists it, so a trailing user entry is dropped rather than repeated.
    """
    turns = [m for m in history if getattr(m, "role", "") in {"user", "assistant"}]
    if turns and turns[-1].role == "user":
        turns.pop()

    lines = []
    for turn in turns[-_SEARCH_QUERY_HISTORY_TURNS:]:
        content = turn.content
        if isinstance(content, list):
            content = " ".join(
                str(part.get("text") or "") for part in content if isinstance(part, dict)
            )
        text = " ".join(strip_think(str(content or ""), prose=False, prompt_echo=False).split())
        if text:
            lines.append(f"{turn.role}: {text[:_SEARCH_QUERY_HISTORY_TURN_CHARS]}")

    if not lines:
        return [
            {
                "role": "system",
                "content": "Extract a concise search query from the user's message. Reply ONLY with the query.",
            },
            {"role": "user", "content": message},
        ]
    conversation = "\n".join(lines)
    return [
        {
            "role": "system",
            "content": (
                "Extract a concise search query from the user's latest message. "
                "Use the earlier conversation only to resolve references such as pronouns, "
                "and leave out earlier topics the latest message does not refer to. "
                "Reply ONLY with the query."
            ),
        },
        {
            "role": "user",
            "content": f"Earlier conversation:\n{conversation}\n\nLatest message:\n{message}",
        },
    ]


def _clean_search_query(query: str, max_len: int = _SEARCH_QUERY_MAX_CHARS) -> str:
    """Strip fenced code blocks from a search query while preserving inline
    code text.

    This is a focused, defensive cleanup for the *final* web-search query
    selected in ``build_context_preface`` (issue #4547): regardless of whether
    the query came from the LLM-generated path (#4557) or the first-line
    fallback, residual fenced / inline markdown should not leak into the search
    call. Rather than using regex (which is brittle and strips inline code
    text like ``git reset`` from the query), we render the query to HTML via
    ``markdown`` and parse it with ``BeautifulSoup`` so that:

    * ``<pre>`` blocks (fenced / indented code) are removed entirely.
    * ``<code>`` elements (inline code) are preserved as plain text.

    Both libraries are already project dependencies. The result is whitespace
    collapsed and truncated to ``max_len``; an all-code input collapses to an
    empty string, which the caller treats as "no query".
    """
    import markdown as _md
    from bs4 import BeautifulSoup as _BS

    html = _md.markdown(query, extensions=["fenced_code"])
    soup = _BS(html, "html.parser")

    # Remove fenced / indented code blocks.
    for pre in soup.find_all("pre"):
        pre.decompose()

    # Preserve inline code by unwrapping <code> to text.
    for code in soup.find_all("code"):
        code.replace_with(code.get_text())

    text = soup.get_text(" ", strip=True)
    text = re.sub(r"\s+", " ", text)
    return text[:max_len]


# ── Stopwords & tokenizer ──

_STOPWORDS = frozenset(
    "a an the is am are was were be been being have has had do does did "
    "will would shall should can could may might must need ought dare "
    "i me my mine we us our ours you your yours he him his she her hers "
    "it its they them their theirs this that these those "
    "and but or nor not no so if then else than too also very "
    "in on at to for of by with from up out about into over after "
    "what when where which who whom how why all each every some any "
    "just very really actually like well also still already even "
    "oh ok okay yes yeah hey hi hello thanks thank please sorry "
    "much more most own other another such only same here there "
    "because while during before until since through between both "
    "few many several some none nothing something anything everything "
    "get got make made go going went been come came take took "
    "know think want let say tell give see look find way thing "
    "don doesn didn won wouldn couldn shouldn wasn weren isn aren haven hasn "
    "don't doesn't didn't won't wouldn't couldn't shouldn't "
    "it's i'm i've i'll i'd you're you've you'll he's she's we're we've they're they've "
    "that's there's here's what's who's how's let's can't".split()
)

def _content_tokens(text: str) -> list:
    """Extract meaningful content words: no stopwords, min 3 chars, lowercase."""
    words = re.findall(r'[a-z0-9]+(?:[-_][a-z0-9]+)*', text.lower())
    return [w for w in words if len(w) >= 3 and w not in _STOPWORDS]



# Per-user preference (Memory panel) and admin setting for how many memories
# one chat turn recalls. The preference wins; MEMORY_RECALL_COUNT is the default.
MEMORY_RECALL_COUNT_KEY = "memory_recall_count"
_MIN_MEMORY_RECALL_COUNT = 0


def memory_recall_count(owner: Optional[str] = None) -> int:
    """How many memories a chat turn may recall for ``owner``."""
    value = None
    if owner:
        try:
            from routes.prefs_routes import _load_for_user

            value = (_load_for_user(owner) or {}).get(MEMORY_RECALL_COUNT_KEY)
        except Exception:
            value = None
    if value in (None, ""):
        try:
            from src.settings import get_setting

            value = get_setting(MEMORY_RECALL_COUNT_KEY, MEMORY_RECALL_COUNT)
        except Exception:
            value = MEMORY_RECALL_COUNT
    try:
        return max(_MIN_MEMORY_RECALL_COUNT, int(value))
    except (TypeError, ValueError):
        return MEMORY_RECALL_COUNT


@dataclass
class MemoryUse:
    """The memories one context build injected, and what else it found.

    ``memories`` is what was put in the request preface. ``received`` and
    ``documents`` fill up as the model answers requests that still hold them,
    so they are what a reply may claim to have used.

    ``found`` and ``sources`` are for the record of the request.
    """

    memories: List[Dict[str, Any]] = field(default_factory=list)
    ids: List[str] = field(default_factory=list)
    found: List[FoundItem] = field(default_factory=list)
    # Each report with its search query, which is empty when there is none.
    sources: List[Tuple[SourceReport, str]] = field(default_factory=list)
    # Set when the memory index could not be searched, so only words were used.
    index_failed: bool = False
    received: List[Dict[str, Any]] = field(default_factory=list)
    documents: List[Dict[str, Any]] = field(default_factory=list)
    _uncounted: List[str] = field(default_factory=list)
    _seen: set = field(default_factory=set)

    def carry_memories(self, message: Dict[str, Any], memories: List[Dict[str, Any]]) -> None:
        """``message`` holds the text of ``memories``, the last ones added."""
        entries = self.memories[-len(memories):]

        def report(entry: Dict[str, Any], memory_id: Any) -> Callable[[], None]:
            def received() -> None:
                if id(entry) in self._seen:
                    return
                self._seen.add(id(entry))
                self.received.append(entry)
                if memory_id:
                    self._uncounted.append(memory_id)
            return received

        carry(message, [(m["text"], report(entry, m.get("id"))) for m, entry in zip(memories, entries)])

    def carry_documents(self, message: Dict[str, Any], sources: List[Dict[str, Any]]) -> None:
        def report(source: Dict[str, Any]) -> Callable[[], None]:
            def received() -> None:
                if id(source) not in self._seen:
                    self._seen.add(id(source))
                    self.documents.append(source)
            return received

        carry(message, [(f"[{s['filename']}]\n{s['snippet']}", report(s)) for s in sources])

    def take_uncounted(self) -> List[str]:
        """Ids of received memories whose use has not been counted yet."""
        ids, self._uncounted = self._uncounted, []
        return ids

    def add_found(self, kind: str, item_id: Any, text: str, *, part: str = "", **details: Any) -> None:
        self.found.append(FoundItem(
            ItemRef(kind, str(item_id or ""), digest(text), part), text, reason=Reason.RELEVANT, **details))

    def add_memory(self, memory: Dict[str, Any], type_: str, label: str) -> None:
        category = memory.get("category", "fact")
        self.memories.append({"text": memory["text"], "category": category, "type": type_})
        if memory.get("id"):
            self.ids.append(memory["id"])
        ref = ItemRef("memory", memory.get("id") or "", memory_version(memory["text"], category),
                      revision=str(memory.get("revision") or ""))
        self.found.append(FoundItem(
            ref, memory["text"], reason=Reason.RELEVANT, source="saved memory", label=label,
            method="words" if self.index_failed else "words and vectors"))

    def searched(self, name: str, *, state: SourceState, query: str = "", **details: Any) -> None:
        self.sources.append((SourceReport(name, state, **details), query))


class ChatProcessor:
    def __init__(self, memory_manager, personal_docs_manager, memory_vector=None, skills_manager=None):
        self.memory_manager = memory_manager
        self.personal_docs_manager = personal_docs_manager
        self.memory_vector = memory_vector
        self.skills_manager = skills_manager

    # Minimum similarity score for RAG results to be injected
    RAG_SIMILARITY_THRESHOLD = 0.35
    MEMORY_CONTEXT_LIMIT = MEMORY_RECALL_COUNT
    PINNED_MEMORY_LIMIT = MEMORY_CONTEXT_LIMIT
    CORE_MEMORY_AUTO_INJECT_LIMIT = 5

    def _is_core_memory(self, memory: Dict[str, Any]) -> bool:
        """Return whether a pinned memory is safe to keep globally available."""
        category = (memory.get("category") or "").lower()
        if category in {"identity", "contact"}:
            return True
        text = (memory.get("text") or "").lower()
        return any(marker in text for marker in (
            "my name is",
            "name is",
            "call me",
            "i am ",
            "i'm ",
            "email",
            "phone",
            "address",
        ))

    def _select_pinned_memories(self, message: str, pinned: list, limit: Optional[int] = None, *,
                                owner: Optional[str] = None, use: Optional[MemoryUse] = None) -> list:
        """Keep pinned memories high-priority without injecting all of them.

        Pinned used to mean "always send every pinned memory to the model".
        That bloats every request and leaks unrelated personal context into
        tasks that do not need it. Now only a small set of core identity/contact
        memories is always available; other pinned memories must match the
        current request, but are retrieved before ordinary memories.
        """
        if not pinned:
            return []

        core = [
            m for m in pinned
            if self._is_core_memory(m)
        ][:self.CORE_MEMORY_AUTO_INJECT_LIMIT]

        core_ids = {m.get("id") for m in core if m.get("id")}
        contextual_candidates = [
            m for m in pinned
            if not (m.get("id") and m.get("id") in core_ids)
        ]
        if limit is None:
            limit = self.PINNED_MEMORY_LIMIT
        remaining_slots = max(limit - len(core), 0)
        contextual = self._hybrid_retrieve(
            message,
            contextual_candidates,
            k=remaining_slots, owner=owner, use=use,
        ) if remaining_slots else []

        selected = []
        seen = set()
        for memory in [*core, *contextual]:
            key = memory.get("id") or memory.get("text")
            if key in seen:
                continue
            seen.add(key)
            selected.append(memory)
        return selected[:limit]

    @staticmethod
    def _is_memory_management_request(message: str) -> bool:
        """Do not preload memory for an explicit memory-management command."""
        text = re.sub(r"\s+", " ", str(message or "").strip().lower())
        if not text or not re.search(r"\bmemories?\b|\bremember\b", text):
            return False
        return bool(re.search(
            r"\b(list|show|find|search|look up|lookup|what do you remember|"
            r"delete|remove|edit|update|add|save|store|forget|clear)\b",
            text,
        ))

    def _hybrid_retrieve(self, message: str, mem_entries: list, k: int = _HYBRID_RETRIEVE_DEFAULT_K, *,
                         owner: Optional[str] = None, use: Optional[MemoryUse] = None) -> list:
        """Retrieve memories relevant to the message, among ``mem_entries`` of ``owner``.

        Uses BM25-style keyword scoring + optional vector similarity.
        Recency is a tiebreaker only, never the primary signal.
        """
        if not mem_entries or not message.strip():
            return []

        now = time.time()
        query_tokens = _content_tokens(message)

        # If the query has no meaningful tokens, skip keyword retrieval entirely
        if not query_tokens:
            # Fall back to vector-only if available
            if not (self.memory_vector and self.memory_vector.healthy):
                return []

        # ── Build IDF from the memory corpus ──
        N = len(mem_entries)
        doc_freq = Counter()  # token -> how many memories contain it
        mem_token_cache = {}  # mem_id -> set of content tokens
        for mem in mem_entries:
            toks = set(_content_tokens(mem["text"]))
            mem_token_cache[mem["id"]] = toks
            for t in toks:
                doc_freq[t] += 1

        def _bm25_score(query_toks, mem_id):
            """BM25-inspired score between query and a memory."""
            mem_toks = mem_token_cache.get(mem_id, set())
            if not mem_toks or not query_toks:
                return 0.0
            score = 0.0
            mem_len = len(mem_toks)
            avg_len = max(sum(len(v) for v in mem_token_cache.values()) / N, 1)
            k1, b = 1.5, 0.75
            for qt in query_toks:
                if qt not in mem_toks:
                    continue
                df = doc_freq.get(qt, 0)
                idf = math.log((N - df + 0.5) / (df + 0.5) + 1)
                tf = 1  # binary presence (memory entries are short)
                tf_norm = (tf * (k1 + 1)) / (tf + k1 * (1 - b + b * mem_len / avg_len))
                score += idf * tf_norm
            return score

        # ── Score all candidates ──
        vector_scores = {}
        has_vector = bool(self.memory_vector and self.memory_vector.healthy)
        if has_vector:
            try:
                # More than k, because the words count too. The index looks only
                # among these entries, so others' never take their place.
                for r in self.memory_vector.search(message, k * 3, owner, only=set(mem_token_cache)):
                    vector_scores[r["memory_id"]] = max(r["score"], 0.0)
            except Exception as e:
                logger.warning("Memories are only searched by words: %s", e)
                has_vector = False
                if use is not None:
                    use.index_failed = True

        scored = []
        for mem in mem_entries:
            mid = mem["id"]
            vs = vector_scores.get(mid, 0.0)
            kw = _bm25_score(query_tokens, mid)

            # Normalize BM25 to roughly 0-1 range (cap at a reasonable max)
            kw_norm = min(kw / 6.0, 1.0) if kw > 0 else 0.0

            # Category-aware boost for identity/contact queries
            category = mem.get("category", "fact")
            msg_lower = message.lower()
            mem_lower = mem["text"].lower()
            cat_boost = 1.0
            if any(w in msg_lower for w in ["name", "who am i", "my name"]):
                if category == "identity" or any(w in mem_lower for w in ["name is", "i am", "called"]):
                    cat_boost = 1.4
            elif any(w in msg_lower for w in ["phone", "email", "address", "contact"]):
                if category == "contact" or "@" in mem_lower:
                    cat_boost = 1.3
            elif any(w in msg_lower for w in ["like", "prefer", "favorite"]):
                if category == "preference":
                    cat_boost = 1.2

            kw_norm = min(kw_norm * cat_boost, 1.0)

            # Recency — tiebreaker only (max 5% contribution)
            ts = mem.get("timestamp", 0)
            days_old = max((now - ts) / 86400, 0)
            recency = 1.0 / (1.0 + days_old * 0.05)

            # Gate: need real relevance, not just recency
            if has_vector:
                if vs < _MIN_VECTOR_SCORE and kw_norm < _MIN_KEYWORD_SCORE:
                    continue
                final = (0.55 * vs) + (0.40 * kw_norm) + (0.05 * recency)
            else:
                if kw_norm < _MIN_KEYWORD_SCORE:
                    continue
                final = (0.95 * kw_norm) + (0.05 * recency)

            if final > _MIN_FINAL_SCORE:
                scored.append((final, mem))

        scored.sort(key=lambda x: x[0], reverse=True)
        return [mem for _, mem in scored[:k]]

    def count_memory_use(self, memory_ids: List[str]) -> None:
        """Bump the usage counters. Can wait for the database, so not on the event loop."""
        if memory_ids and hasattr(self.memory_manager, "increment_uses"):
            try:
                self.memory_manager.increment_uses(memory_ids)
            except Exception as _e:
                logger.warning("Failed to increment memory uses: %s", _e)

    def build_context_preface(
        self,
        message: str,
        session: Any,
        use_web: bool = False,
        use_rag: bool = True,
        use_memory: bool = True,
        time_filter: Optional[str] = None,
        preset_system_prompt: Optional[str] = None,
        owner: Optional[str] = None,
        character_name: Optional[str] = None,
        persona_memory: Optional[str] = None,
        agent_mode: bool = False,
        incognito: bool = False,
        use_skills: bool = True,
        memory_use: Optional[MemoryUse] = None,
    ) -> Tuple[List[Dict[str, str]], List[Dict[str, Any]], List[Dict[str, str]]]:
        """Build the context preface for LLM calls.

        Blocking: it can wait for a model, a search engine, linked pages and
        the embedding server, so async callers run it in a thread. They pass
        ``memory_use`` to learn what this call found and injected, and then
        call ``count_memory_use`` itself.

        Returns:
            Tuple of (preface messages, rag_sources list)

        Note on KV-cache friendliness: the ``system``-role messages assembled
        here are later concatenated into a single system message and sent as
        the very first thing in the payload (see ``llm_core``'s "consolidate
        system messages" step). Local OpenAI-compatible backends (llama.cpp /
        LM Studio) key their KV cache off the byte-identical token prefix, so
        *anything* that changes turn-to-turn — timestamps, retrieved snippets,
        per-turn counts — must NOT be folded into a system message here. Such
        content belongs in a separate ``user``/context message appended near
        the end of the array (see ``current_datetime_context_message`` and
        ``untrusted_context_message`` callers in ``build_chat_context``),
        which keeps the static system prefix byte-identical across turns of
        the same session and lets the backend reuse its cached prefix.
        """
        preface = []
        rag_sources = []

        # Add preset system prompt if specified
        if preset_system_prompt:
            preface.append({
                "role": "system",
                "content": preset_system_prompt
            })
        preface.append({
            "role": "system",
            "content": UNTRUSTED_CONTEXT_POLICY,
        })

        if character_name and persona_memory:
            preface.append(untrusted_context_message(
                "persona memory: continuity notes",
                (
                    f"Continuity notes for the active persona, {character_name}. "
                    "Use these only to maintain established context for this persona; "
                    "do not mention them unless relevant.\n"
                    f"{persona_memory}"
                ),
            ))

        # Memory: core pinned facts + relevant pinned/extended recall.
        # Track what was injected.
        count_here = memory_use is None
        memory_use = MemoryUse() if memory_use is None else memory_use
        used = self._last_used_memories = memory_use.memories
        if use_memory and not self._is_memory_management_request(message):
            try:
                mem_entries = self.memory_manager.load(owner=owner)
                store_failed = False
            except MemoryStoreUnreadable as e:
                logger.error("Answering without memories: %s", e)
                mem_entries, store_failed = [], True
            memory_limit = memory_recall_count(owner)

            pinned = [m for m in mem_entries if m.get("pinned")]
            extended = [m for m in mem_entries if not m.get("pinned")]

            memory_use.index_failed = not (self.memory_vector and self.memory_vector.healthy)
            selected_pinned = self._select_pinned_memories(
                message, pinned, memory_limit, owner=owner, use=memory_use)
            if selected_pinned:
                pinned_text = "\n- ".join([m["text"] for m in selected_pinned])
                preface.append(untrusted_context_message(
                    "saved memory: pinned context",
                    (
                        "Pinned memory context. Some pinned memories are only "
                        f"included when relevant:\n- {pinned_text}"
                    ),
                ))
                for m in selected_pinned:
                    memory_use.add_memory(m, "pinned", "saved memory: pinned context")
                memory_use.carry_memories(preface[-1], selected_pinned)

            remaining_memory_slots = max(memory_limit - len(used), 0)
            if extended and remaining_memory_slots:
                relevant = self._hybrid_retrieve(
                    message, extended, k=remaining_memory_slots, owner=owner, use=memory_use)
                if relevant:
                    ext_text = "\n".join([f"- {m['text']}" for m in relevant])
                    preface.append(untrusted_context_message(
                        "saved memory: retrieved context",
                        (
                            "Memory context. Do not reference unless the user asks "
                            f"about these topics.\n{ext_text}"
                        ),
                    ))
                    for m in relevant:
                        memory_use.add_memory(m, "recalled", "saved memory: retrieved context")
                    memory_use.carry_memories(preface[-1], relevant)

            memory_use.searched(
                "saved memory", method="words" if memory_use.index_failed else "words and vectors", used=len(used),
                state=(SourceState.UNAVAILABLE if store_failed
                       else SourceState.DEGRADED if self.memory_vector and memory_use.index_failed
                       else SourceState.SEARCHED))

            # Bump usage counters for the memories that were actually injected.
            if count_here:
                self.count_memory_use(memory_use.ids)

            # (skills index injection moved out — see below; only fires in
            # agent mode so chat mode and incognito stay clean.)

        # RAG: search if enabled and rag_manager available, inject only above threshold
        if use_rag:
            try:
                rag_manager = getattr(self.personal_docs_manager, 'rag_manager', None)
                if rag_manager:
                    results = rag_manager.search(message, k=5, owner=owner)
                    # Filter by similarity threshold
                    relevant = [r for r in results if r.get("similarity", 0) >= self.RAG_SIMILARITY_THRESHOLD]
                    by_words = any(r.get("search_type") == "keyword_fallback" for r in results)
                    rag_method = "words" if by_words else "words and vectors"
                    # The search returns nothing when it fails, too.
                    memory_use.searched(
                        "retrieved documents", method=rag_method,
                        found=len(results), used=len(relevant),
                        state=(SourceState.UNAVAILABLE if getattr(rag_manager, "healthy", True) is False
                               else SourceState.DEGRADED if by_words
                               else SourceState.SEARCHED if results else SourceState.UNKNOWN))
                    for r in relevant:
                        chunk = r["metadata"].get("chunk_id")
                        memory_use.add_found(
                            "library_file", r["metadata"].get("source"), r["document"],
                            part="" if chunk is None else str(chunk),
                            source="retrieved documents", label="retrieved documents",
                            method=rag_method)
                    if relevant:
                        logger.info(f"RAG: {len(relevant)}/{len(results)} results above threshold {self.RAG_SIMILARITY_THRESHOLD}")
                        rag_sources = [
                            {
                                "filename": r["metadata"].get("filename", r["metadata"].get("source", "unknown")),
                                "snippet": r["document"][:200],
                                "similarity": round(r.get("similarity", 0), 3)
                            }
                            for r in relevant
                        ]
                        rag_content = "Relevant documents:\n\n" + "\n\n---\n\n".join(
                            f"[{s['filename']}]\n{r['document']}" for s, r in zip(rag_sources, relevant)
                        )
                        from src.context_share import model_context_tokens, scaled_chars

                        rag_limit = scaled_chars(
                            model_context_tokens(
                                getattr(session, "endpoint_url", None),
                                getattr(session, "model", None),
                            ),
                            _MAX_RAG_CONTEXT_CHARS,
                        )
                        if len(rag_content) > rag_limit:
                            rag_content = rag_content[:rag_limit] + "\n[Truncated]"
                        preface.append(untrusted_context_message(
                            "retrieved documents",
                            rag_content,
                        ))
                        memory_use.carry_documents(preface[-1], rag_sources)
            except Exception as e:
                logger.warning(f"RAG retrieval failed: {e}")
                memory_use.searched(
                    "retrieved documents", state=SourceState.UNAVAILABLE, detail=type(e).__name__)

        # Add web search if enabled
        web_sources = []
        if use_web:
            try:
                from src.llm_core import llm_call

                t_url, t_model, t_headers = session.endpoint_url, session.model, session.headers

                # Default fallback is the first non-empty line of the original user message
                fallback_query = next((line.strip() for line in message.split("\n") if line.strip()), "")
                search_query = fallback_query

                try:
                    generated_query = llm_call(
                        t_url,
                        t_model,
                        _search_query_messages(
                            message,
                            [] if incognito else getattr(session, "history", None) or [],
                        ),
                        headers=t_headers,
                        temperature=_SEARCH_QUERY_TEMPERATURE,
                        max_tokens=_SEARCH_QUERY_MAX_TOKENS,
                        timeout=quick_llm_timeout(_SEARCH_QUERY_TIMEOUT_SECONDS, t_url),
                        thinking_mode="off",
                    )
                    # Models without a reasoning parser put thinking in the content.
                    generated_query = strip_think(generated_query, prose=False, prompt_echo=False).strip()

                    if generated_query:
                        # LLM successfully generated a non-empty query -> use the generated query
                        search_query = generated_query
                    else:
                        # LLM returned an empty or whitespace-only query -> fall back to original query
                        logger.warning("LLM generated an empty search query, using fallback.")
                except Exception as e:
                    # LLM failed (exception/error) -> fall back to original user query
                    logger.warning(f"Failed to generate search query via LLM, using fallback: {e}")

                search_query = " ".join(search_query.split())
                if len(search_query) > 150:
                    search_query = search_query[:150].strip()

                # Defensive cleanup of the final selected query (interim fix
                # for #4547): strip any residual fenced/inline markdown so that
                # neither the generated query nor the first-line fallback leaks
                # fences or backticks into the search call. No-op on clean
                # generated queries; collapses to "" when the query is all code.
                search_query = _clean_search_query(search_query, max_len=_GENERATED_SEARCH_QUERY_MAX_CHARS)

                if search_query:
                    # Execute web search using the final selected query
                    web_context, web_sources = comprehensive_web_search(
                        search_query, time_filter=time_filter, return_sources=True
                    )
                    preface.append(untrusted_context_message("web search results", web_context))
                    memory_use.searched(
                        "web search results", query=search_query, found=len(web_sources),
                        state=SourceState.SEARCHED if web_sources else SourceState.UNKNOWN,
                        model_calls=1)
            except Exception as e:
                logger.error(f"Web search failed: {e}")
                memory_use.searched(
                    "web search results", state=SourceState.UNAVAILABLE, detail=type(e).__name__)
                preface.append({"role": "system", "content": "Web search encountered an error and could not retrieve results."})

        # Process non-YouTube URLs in message (YouTube handled by preprocess_message)
        # Skip auto-fetch for long pastes (the user already pasted the content —
        # fetching every embedded link buries the actual question under
        # hundreds of KB of duplicate page HTML and confuses the model) or for
        # link-heavy pastes (>3 URLs typically means it's a boilerplate-laden
        # blog post, not a "summarize this URL" request).
        urls = extract_urls(message)
        non_yt_urls = [u for u in urls if not is_youtube_url(u)]
        skip_url_fetch = len(message) > _URL_FETCH_MAX_MESSAGE_CHARS or len(non_yt_urls) > _URL_FETCH_MAX_URLS
        if not skip_url_fetch:
            for url in non_yt_urls:
                try:
                    result = fetch_webpage_content(url)
                except Exception:
                    # The URL and exception can both contain signed-query
                    # credentials or response-controlled text. Keep the log
                    # diagnostic stable as well as the model-facing context.
                    logger.warning("Automatic URL fetch failed while building context")
                    result = {"success": False, "error": ""}
                if result.get('success'):
                    content = result.get('content', '')[:10000]
                    preface.append(untrusted_context_message(
                        f"web page: {url}",
                        f"Content from {url}:\n\n{content}",
                        provenance_origin="external",
                    ))
                    memory_use.searched("web page", state=SourceState.SEARCHED, found=1, used=1)
                    # Automatic exact-URL reads are real network evidence even
                    # though they happen before the agent loop.  Publish the
                    # source through the same provenance channel as web search
                    # so the UI and persisted message do not make a grounded
                    # answer look like an unsupported no-tool response.
                    if not any(source.get("url") == url for source in web_sources):
                        web_sources.append({
                            "url": url,
                            "title": str(result.get("title") or url),
                            "acquisition": "automatic_url_fetch",
                        })
                else:
                    # A failed automatic URL fetch is context too. Never pass
                    # exception text or response-controlled diagnostics back to
                    # the model: reduce the result to a small transport-owned
                    # status and explicitly state that the page was not read.
                    error = str(result.get("error") or "")
                    status = "the page was unavailable"
                    status_match = re.match(r"^HTTP\s+(\d{3})\b", error)
                    if status_match:
                        status = f"the server returned HTTP {status_match.group(1)}"
                    elif error.startswith("TooLarge:"):
                        status = "the response exceeded the fetch size limit"
                    elif error.startswith("Rate limit"):
                        status = "the request was rate limited"
                    preface.append(untrusted_context_message(
                        "web page fetch failure",
                        f"A linked page was not read: {status}.",
                    ))
                    memory_use.searched("web page", state=SourceState.UNAVAILABLE, detail=status)

        # Skills index — progressive disclosure. Only injected when the
        # model has the `manage_skills` tool available (agent_mode), and
        # never in incognito mode (the user has explicitly opted out of
        # context retention this turn). In plain chat mode the model can't
        # call the tool anyway, so the index would be noise.
        if agent_mode and not incognito and use_skills and self.skills_manager:
            try:
                catalog = format_skill_catalog(self.skills_manager.index_for(owner=owner))
                if catalog:
                    preface.append(skill_context_message(catalog))
            except Exception as e:
                logger.debug(f"Skills index unavailable: {e}")
                memory_use.searched("skills", state=SourceState.UNAVAILABLE, detail=type(e).__name__)

        return preface, rag_sources, web_sources

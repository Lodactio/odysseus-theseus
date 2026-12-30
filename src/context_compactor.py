"""
context_compactor.py

Auto-compacts conversation history when approaching context window limits.
Summarizes older messages via the same LLM, preserving key context.
"""

import json
import logging
import re
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from src.llm_timeouts import background_llm_timeout
from src.model_context import estimate_text_tokens, get_context_length, estimate_tokens
from src.provider_wait import provider_wait
from src.text_helpers import strip_think
from src.llm_core import llm_call_async
from src.endpoint_resolver import resolve_endpoint
from src.user_time import CURRENT_DATETIME_HEADER
from src.utility_effort import effort_for_call
from src.settings import get_setting
from src.prompt_security import GUARD_CLOSE, GUARD_OPEN, RESEARCH_SPINOFF_METADATA_KEY
from core.models import COMPACTION_RECORD_KEY, ChatMessage

logger = logging.getLogger(__name__)


_DEFAULT_MAX_IMAGES = 8
_DEFAULT_KEEP_IMAGE_TURNS = 2
_MIN_TRUNCATION_TOKEN_BUDGET = 32
# The least a shortened message of the current turn can usefully hold, its
# truncation notice included.
_MIN_TURN_MESSAGE_TOKENS = 128
_OMITTED_TOOL_RESULT = "[Tool result left out to fit the context window]"
_TRUNCATED_SYSTEM_NOTICE = "\n[System prompt truncated for context limits]"
_TRUNCATED_CONTENT_NOTICE = "\n[Content truncated for context limits]"
_TRUNCATED_TURN_NOTICE = (
    "\n\n[Notice: the pasted message was too large for this model's context "
    "window, so Odysseus kept the beginning and end.]"
)
# Conversation compaction (summary) call. Its timeout is a background-class
# LLM call (background_llm_timeout_seconds); 30 s is only the floor.
_MIN_MESSAGES_TO_COMPACT = 4
_COMPACT_TEMPERATURE = 0.2
_COMPACT_TIMEOUT_SECONDS = 30


class InstructionsDoNotFit(HTTPException):
    """The window cannot hold the instructions beside even a shortened turn.

    Instructions carry the safety rules, so the request is refused rather than
    sent without part of them. Another model with a larger window may take it.
    """

    fallback_eligible = True

    def __init__(self, needed: int, window: int):
        super().__init__(413, detail=(
            "This model's context window is too small: it has room for about "
            f"{window:,} tokens, and Theseus' instructions, the open document and "
            f"your message need at least {needed:,}. Nothing was sent. Choose a model "
            "with a larger context window, or shorten your instructions."
        ))


def _content_as_text(content: Any) -> str:
    """Flatten a message's content to plain text.

    Handles the three shapes that flow through history: a plain string, a
    multimodal list of content blocks (vision/image attachments), and None
    (assistant turns that carried only native tool_calls persist content as
    None). Returns "" for anything without text so callers can safely slice
    the result.
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(
            b.get("text", "") for b in content
            if isinstance(b, dict) and b.get("text")
        )
    return ""


_MULTIMODAL_IMAGE_TYPES = {"image_url", "input_image", "image"}


def _has_preservable_content(content: Any) -> bool:
    """Retain nonblank text or nonempty multimodal blocks after tool-call removal."""
    if isinstance(content, str):
        return bool(content.strip())
    if isinstance(content, list):
        return bool(content)
    return False


def prune_multimodal_images(
    messages: List[Dict],
    *,
    max_images: int = _DEFAULT_MAX_IMAGES,
) -> List[Dict]:
    """Keep uniformly sampled visual blocks across a multimodal history."""

    image_locations = []
    for message_index, message in enumerate(messages):
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            continue
        for content_index, item in enumerate(content):
            if isinstance(item, dict) and item.get("type") in _MULTIMODAL_IMAGE_TYPES:
                image_locations.append((message_index, content_index))

    limit = max(0, int(max_images))
    if len(image_locations) <= limit:
        return list(messages)
    if limit == 0:
        selected = set()
    elif limit == 1:
        selected = {image_locations[-1]}
    else:
        last = len(image_locations) - 1
        selected = {
            image_locations[round(index * last / (limit - 1))]
            for index in range(limit)
        }

    pruned = []
    for message_index, message in enumerate(messages):
        if not isinstance(message, dict):
            pruned.append(message)
            continue
        cloned = dict(message)
        content = message.get("content")
        if isinstance(content, list):
            cloned["content"] = [
                item for content_index, item in enumerate(content)
                if not (
                    isinstance(item, dict)
                    and item.get("type") in _MULTIMODAL_IMAGE_TYPES
                    and (message_index, content_index) not in selected
                )
            ]
        pruned.append(cloned)
    return pruned


_IMAGE_TURN_LABEL_RE = re.compile(r"\[Image(?:s)?(?:[ \t]{1,64}attached)?:[ \t]{0,64}([^\]]{1,512})\]", re.IGNORECASE)


def _image_turn_label(message: Dict) -> str:
    """Best-effort '[Image: name]' label for a message whose image parts are dropped."""
    name = ""
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and item.get("type") in _MULTIMODAL_IMAGE_TYPES:
                image_url = item.get("image_url")
                candidate = item.get("name") or (image_url.get("name") if isinstance(image_url, dict) else None)
                if candidate:
                    name = str(candidate)
                    break
        if not name:
            text = _content_as_text(content)
            match = _IMAGE_TURN_LABEL_RE.search(text)
            if match:
                name = match.group(1).strip()
    return f"[Image: {name}]" if name else "[Image]"


def keep_recent_image_turns(messages: List[Dict], *, keep: int = _DEFAULT_KEEP_IMAGE_TURNS) -> List[Dict]:
    """Keep image parts only for the last `keep` messages that carry an image.

    Older image blocks are dropped and replaced with a short ``[Image: name]``
    text label so the model still knows a picture was shared (and its name)
    without paying the image tokens on every later turn. Non-text, non-image
    multimodal blocks (e.g. audio) are left untouched.
    """
    limit = max(0, int(keep))
    image_messages = [
        index for index, message in enumerate(messages)
        if isinstance(message, dict)
        and isinstance(message.get("content"), list)
        and any(
            isinstance(item, dict) and item.get("type") in _MULTIMODAL_IMAGE_TYPES
            for item in message["content"]
        )
    ]
    if len(image_messages) <= limit:
        return list(messages)
    selected = set(image_messages[len(image_messages) - limit:]) if limit else set()

    trimmed: List[Dict] = []
    for message_index, message in enumerate(messages):
        if message_index in selected or not isinstance(message, dict):
            trimmed.append(message)
            continue
        content = message.get("content")
        if not isinstance(content, list):
            trimmed.append(message)
            continue
        kept_blocks = [
            dict(item) if isinstance(item, dict) else item for item in content
            if not (isinstance(item, dict) and item.get("type") in _MULTIMODAL_IMAGE_TYPES)
        ]
        if len(kept_blocks) == len(content):
            trimmed.append(message)
            continue
        label = _image_turn_label(message)
        # Attach the label to the trailing text block when possible so we do not
        # introduce an extra content block; otherwise append a fresh text block.
        labelled = False
        for item in reversed(kept_blocks):
            if isinstance(item, dict) and item.get("type") == "text":
                item["text"] = (item.get("text") or "").rstrip() + f"\n{label}"
                labelled = True
                break
        if not labelled:
            kept_blocks.append({"type": "text", "text": label})
        cloned = dict(message)
        cloned["content"] = kept_blocks
        trimmed.append(cloned)
    return trimmed


COMPACT_THRESHOLD = 0.85  # Trigger compaction at 85% of context window
SUMMARY_MAX_TOKENS = 1024
SMALL_CONTEXT_LIMIT = 8192  # Models with context <= this get aggressive trimming


def auto_compact_threshold_percent() -> int:
    """Configured auto-compaction threshold, clamped to a sane UI range."""
    try:
        value = int(get_setting("auto_compact_threshold_percent", int(COMPACT_THRESHOLD * 100)) or 85)
    except (TypeError, ValueError):
        value = int(COMPACT_THRESHOLD * 100)
    return max(50, min(95, value))

# Cursor-style self-summarization prompt — produces structured, dense summaries
SELF_SUMMARY_SYSTEM_PROMPT = """You are summarizing a conversation with Ajax, the user's AI assistant, to preserve context after compaction. Produce a structured summary that lets Ajax continue seamlessly. Ajax is the assistant's name; Odysseus is the app name.

Use this format:

## Conversation Summary
**Turns summarized:** {count}  |  **Compactions so far:** {n}

### User Goal
One sentence describing what the user is trying to accomplish.

### What Was Done
- Bullet points of completed actions, decisions made, and key outputs
- Include specific file paths, function names, variable names, URLs, and config values
- Note any errors encountered and how they were resolved

### Current State
What is the system/code/task state right now? What was the last thing discussed?

### Pending / Next Steps
- What remains to be done
- Any open questions or blockers

### Key Context
- Important constraints, preferences, or decisions that must not be forgotten
- Specific values: model names, ports, paths, credentials references, versions

Keep the summary under 1000 tokens. Be dense — every token should carry information. Do not include pleasantries or meta-commentary."""


def normalize_compaction_summary(summary: str) -> str:
    """Remove redundant leading title text before adding our wrapper."""
    text = (summary or "").strip()
    text = re.sub(r"^(?:#{1,3}\s*)?Conversation Summary\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"^\*\*Conversation Summary\*\*\s*", "", text, flags=re.IGNORECASE)
    return text.lstrip()


def summary_from_answer(answer: str) -> str:
    """The summary in a model's answer. Raises when there is none.

    An empty or reasoning-only answer must count as a failed summary: recording
    it would take the older messages out of the model's view for nothing.
    """
    summary = normalize_compaction_summary(strip_think(answer or "", prompt_echo=False))
    if not summary:
        raise ValueError("the model returned no summary text")
    return summary


def _sanitize_tool_messages(msgs: List[Dict]) -> List[Dict]:
    """Normalize tool-call message ordering so strict providers accept the transcript.

    OpenAI's API requires every `role:"tool"` message to immediately
    follow an assistant message that carries `tool_calls` (or another
    tool message in the same batch). Gemini and some other providers
    additionally require a function call turn to come immediately after
    a user turn or a function response turn. Trimming the history can
    break either rule, which triggers errors such as "messages with role
    'tool' must be a response to a preceding message with 'tool_calls'"
    and "Please ensure that function call turn comes immediately after
    a user turn or after a function response turn."

    The transcript is normalized against its own effective output: each
    pass repairs the violations it can see and the passes repeat until
    the result is stable, so the returned transcript itself satisfies
    the ordering contract and sanitizing it again is a no-op. A
    completed call/result batch whose predecessor is an adjacent
    assistant text turn keeps its calls by merging that text into the
    call message instead of dropping executed-tool evidence; a batch
    that cannot get a user/tool predecessor (e.g. a transcript that
    starts mid-history) is the only one dropped.
    """
    work = list(msgs)
    for _ in range(2 * len(work) + 2):
        normalized = _normalize_tool_messages_once(work)
        if normalized == work:
            break
        work = normalized
    return work


def _normalize_tool_messages_once(msgs: List[Dict]) -> List[Dict]:
    """One normalization pass over an already-trimmed message list."""
    # Merge the run of assistant text turns directly before an assistant
    # tool_calls turn into a single assistant message carrying both, so the
    # batch inherits the text run's predecessor (a user or tool message)
    # instead of losing its tool_calls. Only plain-text content is merged;
    # multimodal content stays untouched and falls through to the strip logic.
    merged: List[Dict] = []
    for m in msgs:
        cur_text = m.get("content")
        if (
            m.get("role") == "assistant"
            and m.get("tool_calls")
            and (cur_text is None or isinstance(cur_text, str))
        ):
            text_run: List[Dict] = []
            while (
                merged
                and merged[-1].get("role") == "assistant"
                and not merged[-1].get("tool_calls")
                and isinstance(merged[-1].get("content"), str)
            ):
                text_run.append(merged.pop())
            if text_run:
                text_parts = [
                    msg["content"].strip()
                    for msg in reversed(text_run)
                    if msg["content"].strip()
                ]
                if isinstance(cur_text, str) and cur_text.strip():
                    text_parts.append(cur_text.strip())
                merged_msg = dict(m)
                if text_parts:
                    merged_msg["content"] = "\n\n".join(text_parts)
                merged.append(merged_msg)
                continue
        merged.append(m)

    # Strip tool_calls from assistant messages whose predecessor is not a
    # user or tool message, then drop orphan tool messages and dangling
    # tool_calls whose responses are gone.
    cleaned: List[Dict] = []
    in_batch = False  # are we right after an assistant tool_calls (or mid-batch)?
    for m in merged:
        role = m.get("role")
        if role == "server_context":
            cleaned.append(m)
            continue
        if role == "tool":
            if in_batch:
                cleaned.append(m)
            # else: orphan — drop
            continue
        if role == "assistant" and m.get("tool_calls"):
            prev_role = next((item.get("role") for item in reversed(cleaned)
                              if item.get("role") != "server_context"), None)
            if prev_role not in ("user", "tool"):
                # Invalid predecessor — strip tool_calls to avoid provider
                # errors; keep the message only if it still carries content.
                m = {k: v for k, v in m.items() if k != "tool_calls"}
                in_batch = False
                if not _has_preservable_content(m.get("content")):
                    continue  # nothing left worth keeping
                cleaned.append(m)
                continue
            in_batch = True
        else:
            in_batch = False
        cleaned.append(m)

    out: List[Dict] = []
    for i, m in enumerate(cleaned):
        if m.get("role") == "assistant" and m.get("tool_calls"):
            nxt = next((item for item in cleaned[i + 1:]
                        if item.get("role") != "server_context"), None)
            if not (nxt and nxt.get("role") == "tool"):
                # Dangling tool_calls — keep the message but strip the
                # tool_calls so it's a plain assistant turn (preserves any
                # text content the model produced alongside the calls).
                m = {k: v for k, v in m.items() if k != "tool_calls"}
                if not _has_preservable_content(m.get("content")):
                    continue  # nothing left worth keeping
        out.append(m)
    return out


def _message_text_token_estimate(text: str) -> int:
    if not isinstance(text, str):
        return 4
    return estimate_text_tokens(text) + 4


def _truncate_text_to_token_budget(text: str, token_budget: int) -> str:
    """Trim a too-large current user message instead of dropping it entirely."""
    if token_budget <= _MIN_TRUNCATION_TOKEN_BUDGET:
        return "[Current user message omitted: it exceeded the model context window.]"

    if not isinstance(text, str):
        # This helper is typed/used as text downstream, so return an empty
        # string rather than the raw non-string (which would move the crash
        # into the caller that concatenates/measures the result).
        return ""
    if estimate_text_tokens(text) <= token_budget - 16:
        return text

    notice = _TRUNCATED_TURN_NOTICE
    # Binary replacement characters and dense scripts can approach one token
    # per character, while ASCII prose is closer to the historical 0.3 ratio.
    # Find the largest head/tail sample that fits the shared estimator instead
    # of guessing a character count from one language family.
    target = max(64, token_budget - estimate_text_tokens(notice) - 16)
    low, high = 1, len(text)
    best = 1
    while low <= high:
        keep_chars = (low + high) // 2
        head_len = max(1, int(keep_chars * 0.7))
        tail_len = max(0, keep_chars - head_len)
        sample = text[:head_len]
        if tail_len:
            sample += text[-tail_len:]
        if estimate_text_tokens(sample) <= target:
            best = keep_chars
            low = keep_chars + 1
        else:
            high = keep_chars - 1
    head_len = max(1, int(best * 0.7))
    tail_len = max(0, best - head_len)
    tail = text[-tail_len:].lstrip() if tail_len else ""
    return text[:head_len].rstrip() + notice + ("\n\n" + tail if tail else "")


def tool_text_keeps_identity(original, retained) -> bool:
    """Exact tool text, or an explicit omission or head-and-tail cut of it.

    Sharing a prefix without the truncation notice is a different result.
    """
    if original == retained:
        return True
    if not isinstance(original, str) or not isinstance(retained, str):
        return False
    if retained == _OMITTED_TOOL_RESULT:
        return True
    if _TRUNCATED_TURN_NOTICE not in retained:
        return False
    head, _, rest = retained.partition(_TRUNCATED_TURN_NOTICE)
    # The truncator strips the cut ends, so compare the unpadded source.
    head = head.rstrip()
    tail = rest.strip()
    source = original.rstrip()
    if not head or not source.startswith(head):
        return False
    if not tail:
        return True
    return source.endswith(tail) and len(head) + len(tail) <= len(source)


def _truncate_tool_call_args(msg: Dict[str, Any], token_budget: int) -> Dict[str, Any]:
    """Shrink oversized assistant ``tool_calls`` arguments to fit ``token_budget``.

    A tool-only turn persists ``content=None`` with its whole payload in
    ``tool_calls[].function.arguments`` (e.g. a large create_document body), which
    the text-content truncation can't reach — so the message could stay over
    budget and the upstream call would 400. Replace each argument string that
    overflows its share of the budget with a small valid-JSON placeholder,
    preserving ``id``/``type``/``function.name`` so tool/result pairing and
    provider validation are unaffected. Returns msg unchanged when there is
    nothing oversized.
    """
    tool_calls = msg.get("tool_calls")
    if not isinstance(tool_calls, list) or not tool_calls:
        return msg
    # Budget left after whatever content survived (estimate_tokens counts tool
    # arguments too, so measure content alone here).
    content_tokens = estimate_tokens([{"role": msg.get("role", "assistant"), "content": msg.get("content")}])
    per_call = max(16, (max(0, token_budget - content_tokens)) // len(tool_calls))
    new_calls = []
    changed = False
    for tc in tool_calls:
        fn = tc.get("function") if isinstance(tc, dict) else None
        args = fn.get("arguments") if isinstance(fn, dict) else None
        if isinstance(args, str) and estimate_text_tokens(args) > per_call:
            new_fn = dict(fn)
            new_fn["arguments"] = json.dumps({"_truncated_for_context": len(args)})
            new_tc = dict(tc)
            new_tc["function"] = new_fn
            new_calls.append(new_tc)
            changed = True
        else:
            new_calls.append(tc)
    if not changed:
        return msg
    out = dict(msg)
    out["tool_calls"] = new_calls
    return out


def _truncate_message_to_token_budget(msg: Dict[str, Any], token_budget: int) -> Dict[str, Any]:
    """Return a copy of msg whose text content (and tool-call args) fit token_budget."""
    out = dict(msg)
    content = out.get("content", "")
    if isinstance(content, str):
        out["content"] = _truncate_text_to_token_budget(content, token_budget)
    elif isinstance(content, list):
        remaining = token_budget
        new_content = []
        for item in content:
            if not isinstance(item, dict) or item.get("type") != "text":
                new_content.append(item)
                continue
            text = item.get("text", "")
            truncated = _truncate_text_to_token_budget(text, remaining)
            cloned = dict(item)
            cloned["text"] = truncated
            new_content.append(cloned)
            remaining -= _message_text_token_estimate(truncated)
        out["content"] = new_content
    # A tool-only turn (content=None) carries its payload in tool_calls args,
    # which the branches above can't shrink — handle it so the message can fit.
    return _truncate_tool_call_args(out, token_budget)


def _is_context_block(message: Dict) -> bool:
    """Reference data gathered for a turn: memory, documents, web results.

    Tool-result context is part of the execution history, not turn preface.
    Older requests may still contain legacy user-role reference blocks.
    """
    if message.get("role") == "server_context":
        return not str((message.get("metadata") or {}).get("source") or "").startswith("tool ")
    if message.get("role") != "user":
        return False
    content = message.get("content")
    if isinstance(content, str) and content.startswith(CURRENT_DATETIME_HEADER):
        return True
    metadata = message.get("metadata") or {}
    source = str(metadata.get("source") or "")
    return metadata.get("trusted") is False and bool(source) and not source.startswith("tool ")


def _context_block_indexes(convo_msgs: List[Dict], latest_user_idx: int) -> List[int]:
    """Where the turn's context blocks sit: ahead of the history (the default
    placement) and right before the latest user message."""
    found = set()
    for index, message in enumerate(convo_msgs):
        if not _is_context_block(message):
            break
        found.add(index)
    for index in range(latest_user_idx - 1, -1, -1):
        if not _is_context_block(convo_msgs[index]):
            break
        found.add(index)
    # With no direct user turn, a context block can be the anchor itself.
    return sorted(i for i in found if latest_user_idx < 0 or i < latest_user_idx)


def _is_clock(message: Dict) -> bool:
    content = message.get("content")
    return isinstance(content, str) and content.startswith(CURRENT_DATETIME_HEADER)


def _is_direct_user_message(message: Dict) -> bool:
    # Qwen transports runtime corrections as user-role messages. Their
    # server-owned provenance must not make them replace the real request
    # as the protected tail's anchor. Never infer this from prompt wording.
    if message.get("role") != "user" or message.get("_harness_control"):
        return False
    metadata = message.get("metadata") or {}
    # Textual tool transports intentionally wrap external results as user
    # messages. They are context for the request, not a new request.
    return not (
        metadata.get("trusted") is False
        and bool(metadata.get("source"))
    )


def _is_approved_continuation_task(message: Dict) -> bool:
    """The current-run auxiliary server_task created for an approved continuation."""
    if not isinstance(message, dict) or message.get("role") != "server_task":
        return False
    metadata = message.get("metadata")
    return (
        message.get("_current_request_objective") is True
        and isinstance(metadata, dict)
        and metadata.get("request_kind") == "auxiliary"
        and metadata.get("source") == "approved tool continuation"
    )


def _latest_user_index(convo_msgs: List[Dict]) -> int:
    from src.group_task_context import valid_group_task_message

    for index in range(len(convo_msgs) - 1, -1, -1):
        if (_is_direct_user_message(convo_msgs[index])
                or valid_group_task_message(convo_msgs[index], check_generation=False)
                or _is_approved_continuation_task(convo_msgs[index])):
            return index
    # Preserve the historical fallback for callers that only supply
    # synthetic context and no direct user turn.
    for index in range(len(convo_msgs) - 1, -1, -1):
        if convo_msgs[index].get("role") == "user":
            return index
    return -1


def _truncate_instruction(message: Dict, token_cap: int) -> Dict:
    """Keep the start of an oversized system or primer message, and say it was cut."""
    text = message.get("content")
    if not isinstance(text, str):
        return message
    guard_suffix = f"\n{GUARD_CLOSE}" if text.endswith(f"\n{GUARD_CLOSE}") else ""
    body = text[:-len(guard_suffix)] if guard_suffix else text
    is_guarded = bool(guard_suffix)
    notice = (
        _TRUNCATED_CONTENT_NOTICE
        if (is_guarded or message.get("role") != "system")
        else _TRUNCATED_SYSTEM_NOTICE
    )
    # 4 per message, and 1 for rounding where the two texts join.
    target = token_cap - 5 - estimate_text_tokens(notice + guard_suffix)
    low, high = 0, len(body)
    while low < high:
        middle = (low + high + 1) // 2
        if estimate_text_tokens(body[:middle]) <= target:
            low = middle
        else:
            high = middle - 1
    if is_guarded:
        open_pos = body.find(GUARD_OPEN)
        if open_pos < 0 or low < open_pos + len(GUARD_OPEN):
            # Budget cannot retain the opening guard marker; drop the closer
            # as well so markers stay balanced and no untrusted body leaks.
            cut = min(low, open_pos) if open_pos >= 0 else 0
            prefix = body[:cut].rstrip("\n")
            content = f"{prefix}{notice}" if prefix else notice.lstrip("\n")
            return {**message, "content": content}
    return {**message, "content": body[:low] + notice + guard_suffix}


def _share_cap(sizes: List[int], budget: int) -> int:
    """The most one message may take so that all fit ``budget``, when small
    ones stay whole and large ones share what is left."""
    remaining = budget
    ordered = sorted(sizes)
    for position, size in enumerate(ordered):
        share = remaining // (len(ordered) - position)
        if size > share:
            return share
        remaining -= size
    return ordered[-1] if ordered else budget


def _shrink_turn(turn: List[Dict], budget: int) -> List[Dict]:
    """Make the current turn fit ``budget``.

    Large messages are cut to a shared size. When a tool batch has too many
    results for each to keep a useful part, the oldest become a one-line note.
    """
    turn = list(turn)
    sizes = [estimate_tokens([message]) for message in turn]
    results = [i for i, message in enumerate(turn) if message.get("role") == "tool"]
    cap = _share_cap(sizes, budget)
    for index in results[:-1]:
        if cap >= _MIN_TURN_MESSAGE_TOKENS:
            break
        turn[index] = {**turn[index], "content": _OMITTED_TOOL_RESULT}
        sizes[index] = estimate_tokens([turn[index]])
        cap = _share_cap(sizes, budget)
    cap = max(cap, _MIN_TURN_MESSAGE_TOKENS)
    return [
        _truncate_message_to_token_budget(message, cap - 4) if size > cap else message
        for message, size in zip(turn, sizes)
    ]


def _fit_instructions(messages: List[Dict], can_cut: List[bool], room: int, floor: int) -> List[Dict]:
    """Fit the system messages into ``room``.

    Instructions stay whole, however little room is left. Only what may be cut,
    a conversation summary or a research report, shares what remains, and no
    less than ``floor``.
    """
    sizes = [estimate_tokens([message]) for message in messages]
    if sum(sizes) <= room:
        return list(messages)
    cuttable = [size for size, cut in zip(sizes, can_cut) if cut]
    if not cuttable:
        return list(messages)
    cap = _share_cap(cuttable, max(room - (sum(sizes) - sum(cuttable)), floor))
    if not any(size > cap for size in cuttable):
        return list(messages)
    logger.warning("Summary or research context cut to fit the context window")
    return [
        _truncate_instruction(message, cap) if cut and size > cap else message
        for message, cut, size in zip(messages, can_cut, sizes)
    ]


def trim_for_context(
    messages: List[Dict],
    context_length: int,
    reserve_tokens: Optional[int] = None,
    *,
    hard_limit: Optional[int] = None,
) -> List[Dict]:
    """Trim a request to fit within context_length.

    Room goes to the system messages (instructions) and the current turn
    first, then to the last exchange, then to the turn's context blocks
    (memory, documents, web results), and then to older history, newest
    first. Old messages are therefore dropped first.

    Instructions are never cut or left out. When ``context_length`` is a
    budget smaller than the model's window, pass the window as ``hard_limit``
    (0 when unknown): instructions may run past the budget, and
    ``InstructionsDoNotFit`` is raised only when they cannot fit the window.
    Reserves space for the response: by default the reasoning reserve plus a
    short answer, capped at a quarter of the window (src/reasoning_reserve.py).
    """
    if reserve_tokens is None:
        from src.reasoning_reserve import output_reserve_for_trim

        reserve_tokens = output_reserve_for_trim(0, context_length)
    budget = context_length - reserve_tokens
    used = estimate_tokens(messages)
    if used <= budget:
        return messages

    logger.info(f"Trimming messages: {used} tokens > {budget} budget (ctx={context_length})")

    # Separate system messages from conversation.
    # Messages marked _protected (e.g. active document) are never trimmed.
    system_msgs = []
    spinoff_msgs = []
    protected_msgs = []
    convo_msgs = []
    for msg in messages:
        if msg.get("_protected"):
            protected_msgs.append(msg)
        elif msg.get("role") == "system":
            system_msgs.append(msg)
        elif (
            msg.get("role") == "server_context"
            and (msg.get("metadata") or {}).get(RESEARCH_SPINOFF_METADATA_KEY)
        ):
            spinoff_msgs.append(msg)
        else:
            convo_msgs.append(msg)
    # Keep real system messages before projected spinoff server_context rows
    # while letting both share the existing cuttable-primer budgeting rules.
    system_msgs = system_msgs + spinoff_msgs

    window_budget = budget
    if hard_limit is None:
        hard_limit = context_length
    # Protected messages count toward budget but are never dropped
    protected_tokens = estimate_tokens(protected_msgs)
    budget -= protected_tokens

    # A research-spinoff primer (the seeded report that grounds a "Discuss"
    # chat) and the conversation summary are content, so they may be shortened.
    # Every other system message is an instruction and stays whole.
    def _can_cut(message):
        content = message.get("content")
        return bool(
            (message.get("metadata") or {}).get("research_spinoff_from")
            or (isinstance(content, str) and content.lstrip().startswith(
                ("[Conversation summary", "Conversation Summary")
            ))
        )

    can_cut = [_can_cut(m) for m in system_msgs]

    latest_user_idx = _latest_user_index(convo_msgs)
    if latest_user_idx < 0:
        latest_user_idx = max(0, len(convo_msgs) - 1)
    current_tail = convo_msgs[latest_user_idx:]
    context_indexes = _context_block_indexes(convo_msgs, latest_user_idx)
    in_context = set(context_indexes)
    history_indexes = [i for i in range(latest_user_idx) if i not in in_context]
    exchange_start = next(
        (i for i in reversed(history_indexes) if _is_direct_user_message(convo_msgs[i])), None
    )

    # Precompute per-message token counts once so trimming runs in O(n) instead
    # of re-tokenizing the entire conversation on every dropped message.
    # estimate_tokens() is strictly additive over message lists.
    tokens = [estimate_tokens([m]) for m in convo_msgs]
    system_tokens = estimate_tokens(system_msgs)
    tail_tokens = sum(tokens[latest_user_idx:])

    clock_indexes = [i for i in context_indexes if _is_clock(convo_msgs[i])]
    clock_tokens = sum(tokens[i] for i in clock_indexes)
    mandatory_tokens = sum(
        estimate_tokens([m]) for m, cut in zip(system_msgs, can_cut) if not cut
    )
    request_tokens = tokens[latest_user_idx] if convo_msgs else 0
    smallest_turn = min(request_tokens, _MIN_TURN_MESSAGE_TOKENS)
    needed = mandatory_tokens + protected_tokens + smallest_turn + clock_tokens
    if hard_limit and needed > hard_limit:
        raise InstructionsDoNotFit(needed, hard_limit)

    # The current turn gives way only when it cannot sit beside the
    # instructions. It may still take half the budget, as far as the window
    # itself has room.
    tail_budget = max(budget - system_tokens, budget // 2)
    if hard_limit:
        in_window = hard_limit - protected_tokens - mandatory_tokens - clock_tokens
        tail_budget = max(min(tail_budget, in_window), smallest_turn)
    shrunk = bool(current_tail) and tail_tokens > tail_budget
    if shrunk:
        # Native tool responses can be huge (web search/fetch), and a truncated
        # source block is better than a prompt with no active user request.
        current_tail = _shrink_turn(current_tail, tail_budget)
        # Last ditch: keep only the latest user message. Losing source output is
        # bad; losing the user request is worse and caused visibly crossed
        # answers.
        if estimate_tokens(current_tail) > tail_budget:
            latest_user = next(
                (m for m in convo_msgs[latest_user_idx:] if _is_direct_request(m)),
                next((m for m in current_tail if m.get("role") in ("user", "server_task")), current_tail[0]),
            )
            trailing_clocks = [m for m in convo_msgs[latest_user_idx:]
                               if m is not latest_user and m.get("role") == "server_context" and _is_clock(m)]
            trailing_clock_tokens = estimate_tokens(trailing_clocks)
            minimum = mandatory_tokens + protected_tokens + clock_tokens + trailing_clock_tokens + smallest_turn
            if hard_limit and minimum > hard_limit:
                raise InstructionsDoNotFit(minimum, hard_limit)
            current_tail = [
                _truncate_message_to_token_budget(latest_user, max(64, tail_budget - trailing_clock_tokens)),
                *trailing_clocks,
            ]
        tail_tokens = estimate_tokens(current_tail)

    # The date and time is a few tokens and nothing else tells the model, so it
    # is never what gives way. Nor is a short last exchange when the system
    # messages alone overrun the budget and the window still has room for it:
    # a follow-up must not be read without what it answers.
    instruction_room = budget - tail_tokens - clock_tokens
    exchange = [i for i in history_indexes if exchange_start is not None and i >= exchange_start]
    exchange_tokens = sum(tokens[i] for i in exchange)
    reserved = []
    if (
        system_tokens > instruction_room
        and not shrunk
        and exchange_tokens <= window_budget // 4
        and (not hard_limit or needed - smallest_turn + tail_tokens + exchange_tokens <= hard_limit)
    ):
        reserved = exchange
        instruction_room -= exchange_tokens
    floor = window_budget // 4
    if hard_limit:
        floor = min(floor, hard_limit - needed)
    instructions = _fit_instructions(system_msgs, can_cut, instruction_room, floor)
    room = budget - tail_tokens - clock_tokens - exchange_tokens * bool(reserved)
    room -= estimate_tokens(instructions)
    kept = set(reserved)

    def _take(index):
        nonlocal room
        if tokens[index] > room:
            return False
        room -= tokens[index]
        kept.add(index)
        return True

    # Counted above, and kept even when the instructions run past the budget.
    kept.update(clock_indexes)
    older = [i for i in history_indexes if i not in kept]
    # History is kept as one unbroken run back from the current turn, and gets
    # no room that was freed by cutting the current turn.
    unbroken = not shrunk
    while unbroken and not reserved and exchange and older and older[-1] >= exchange_start:
        unbroken = _take(older[-1])
        if unbroken:
            older.pop()
    for index in context_indexes:
        if index not in clock_indexes:
            _take(index)
    while unbroken and older:
        unbroken = _take(older.pop())
    convo_msgs = [convo_msgs[i] for i in sorted(kept)] + current_tail

    result = _sanitize_tool_messages(instructions + protected_msgs + convo_msgs)
    logger.info(f"Trimmed to {estimate_tokens(result)} tokens ({len(result)} messages)")
    return result


# How much of one message, or of one tool call's arguments, the summarizer reads.
_SUMMARY_INPUT_CHARS = 2000
# Sources the agent loop puts on messages that carry tool output.
_TOOL_OUTPUT_SOURCES = ("tool execution results", "tool visual evidence")


def _is_tool_output(message: Dict) -> bool:
    """A native tool result or a provenance-bearing textual tool result."""
    if message.get("role") == "tool":
        return True
    metadata = message.get("metadata") or {}
    return (message.get("role") in ("user", "server_context")
            and metadata.get("source") in _TOOL_OUTPUT_SOURCES)


def _is_direct_request(message: Dict) -> bool:
    """A user request or bound internal objective, never ordinary context."""
    from src.group_task_context import valid_group_task_message

    if (valid_group_task_message(message, check_generation=False)
            or _is_approved_continuation_task(message)):
        return True
    if message.get("role") != "user":
        return False
    if message.get("_harness_control") or message.get("_agent_injected"):
        return False
    metadata = message.get("metadata") or {}
    return not (metadata.get("trusted") is False and metadata.get("source"))


def _compaction_split(convo_msgs: List[Dict]) -> int:
    """Where the recent half starts, never between a tool call and its results.

    The cut moves back to the call. When that would leave nothing but the
    first message to summarize, it moves past the results instead.
    """
    middle = len(convo_msgs) // 2
    # Server context can sit inside a native batch without being a tool
    # response itself. Do not split that batch at such a context block.
    for index, message in enumerate(convo_msgs[:middle]):
        if message.get("role") != "assistant" or not message.get("tool_calls"):
            continue
        end = index + 1
        has_result = False
        while end < len(convo_msgs) and convo_msgs[end].get("role") in ("tool", "server_context"):
            has_result |= convo_msgs[end].get("role") == "tool"
            end += 1
        if has_result and index < middle < end:
            return index if index > 1 else end
    split = middle
    while split > 0 and _is_tool_output(convo_msgs[split]):
        split -= 1
    if split > 1:
        return split
    split = middle
    while split < len(convo_msgs) and _is_tool_output(convo_msgs[split]):
        split += 1
    return split


def _summary_input_line(message: Dict) -> str:
    """One message as the summarizer reads it, tool calls included."""
    parts = [_content_as_text(message.get("content"))[:_SUMMARY_INPUT_CHARS]]
    for call in message.get("tool_calls") or []:
        function = call.get("function") or {}
        arguments = str(function.get("arguments") or "")[:_SUMMARY_INPUT_CHARS]
        parts.append(f"[called {function.get('name') or 'tool'} {arguments}]")
    body = "\n".join(part for part in parts if part)
    return f"{message.get('role', 'user').upper()}: {body}"


async def maybe_compact(
    session,
    endpoint_url: str,
    model: str,
    messages: List[Dict],
    headers: Optional[Dict] = None,
    owner: Optional[str] = None,
    *,
    persist: bool = True,
    compaction_state: Optional[Dict[str, Any]] = None,
    deterministic: bool = False,
    context_length: Optional[int] = None,
) -> tuple:
    """Check context usage and compact if above threshold.

    ``context_length`` lets a caller that already resolved the turn's window
    supply it, so this helper does not query the endpoint a second time.

    Returns (messages, context_length, was_compacted).
    """
    if context_length is None:
        context_length = await provider_wait(get_context_length, endpoint_url, model)
    used = estimate_tokens(messages)
    pct = (used / context_length) * 100 if context_length else 0
    threshold = auto_compact_threshold_percent()

    if pct < threshold:
        return messages, context_length, False

    logger.info(
        f"Context at {pct:.1f}% ({used}/{context_length} tokens, threshold={threshold}%) — compacting"
    )

    if deterministic:
        # Unattended workers must not compete with policy generation for the
        # same saturated endpoint just to summarize their own transcript. Trim
        # to 75% so the next tool round has useful headroom. This path is not
        # persisted into interactive history and preserves the active request
        # through trim_for_context's protected-tail rules.
        reserve_tokens = max(512, int(context_length * 0.25))
        compacted = trim_for_context(
            messages,
            context_length,
            reserve_tokens=reserve_tokens,
        )
        changed = compacted != messages
        if changed:
            logger.info(
                "Deterministically compacted: %s -> %s tokens (%s -> %s messages)",
                used,
                estimate_tokens(compacted),
                len(messages),
                len(compacted),
            )
        return compacted, context_length, changed

    # Split into system preface and conversation. Earlier compaction summaries
    # are folded into the new summary instead of being kept beside it, so the
    # model sees one summary however often a chat is compacted.
    system_msgs = []
    prior_summaries = []
    convo_msgs = []
    for msg in messages:
        if msg.get("role") == "system":
            if _is_prior_summary(msg):
                prior_summaries.append(msg)
            else:
                system_msgs.append(msg)
        else:
            convo_msgs.append(msg)

    # The turn's memory, documents and web results are not conversation: they
    # stay as they are instead of being folded into the summary.
    context_indexes = set(_context_block_indexes(convo_msgs, _latest_user_index(convo_msgs)))
    history = [m for i, m in enumerate(convo_msgs) if i not in context_indexes]
    if len(history) < _MIN_MESSAGES_TO_COMPACT:
        return messages, context_length, False

    # Split conversation: summarize older half, keep recent half.
    # When earlier turns exist, stop at the current request. Summarizing
    # into its tool results would drop evidence the next round still needs.
    # A run that is only that request plus its tool work still uses the
    # half-split, which keeps the request and summarizes the older calls.
    split_point = _compaction_split(history)
    request_index = next(
        (index for index in range(len(history) - 1, -1, -1)
         if _is_direct_request(history[index])),
        None,
    )
    if request_index not in (None, 0) and request_index < split_point:
        split_point = request_index
    older = history[:split_point]
    if split_point >= len(history):
        # One batch of calls is most of the conversation. Summarizing all of it
        # would leave the model nothing exact to work from.
        return messages, context_length, False
    older_ids = {id(m) for m in older}
    # Context blocks ahead of the history stay ahead of it.
    ahead = 0
    while ahead in context_indexes:
        ahead += 1
    recent = [m for m in convo_msgs[ahead:] if id(m) not in older_ids]

    # In a long agent run the request falls in the older half. Keep it verbatim:
    # without it the trimmer drops every tool exchange that follows the summary.
    kept_request = []
    if not any(_is_direct_request(msg) for msg in history[split_point:]):
        kept_request = next(
            ([msg] for msg in reversed(older) if _is_direct_request(msg)), []
        )
        if len(older) <= len(kept_request):
            return messages, context_length, False

    # Build the text to summarize: the previous summary (whole; it is already
    # bounded by SUMMARY_MAX_TOKENS) followed by the older half.
    convo_text = "\n".join(
        [
            f"PREVIOUS SUMMARY: {_content_as_text(msg.get('content'))}"
            for msg in prior_summaries
        ]
        + [_summary_input_line(msg) for msg in older]
    )

    compaction_count = _prior_compaction_count(prior_summaries)
    # The record goes before a kept request, so the model view still holds the
    # request after a reload.
    covered = older
    if kept_request:
        covered = older[:next(i for i, msg in enumerate(older) if msg is kept_request[0])]
    covers_through_id = _last_stored_message_id(covered)

    # Use utility model if configured, otherwise fall back to session model
    util_url, util_model, util_headers = resolve_endpoint(
        "utility",
        fallback_url=endpoint_url,
        fallback_model=model,
        fallback_headers=headers,
        owner=owner,
    )
    compact_url = util_url or endpoint_url
    compact_model = util_model or model
    compact_headers = util_headers if util_url else headers

    prompt = SELF_SUMMARY_SYSTEM_PROMPT.replace(
        "{count}", str(len(older) + len(prior_summaries))
    ).replace(
        "{n}", str(compaction_count + 1)
    )
    summary_messages = [
        {"role": "system", "content": prompt},
        {"role": "user", "content": convo_text},
    ]

    try:
        summary = await llm_call_async(
            compact_url,
            compact_model,
            summary_messages,
            temperature=_COMPACT_TEMPERATURE,
            max_tokens=SUMMARY_MAX_TOKENS,
            headers=compact_headers,
            timeout=background_llm_timeout(_COMPACT_TIMEOUT_SECONDS, compact_url),
            reasoning_effort=effort_for_call(compact_url, compact_model, owner, session),
            answer_only=True,
        )
        summary = summary_from_answer(summary)
    except Exception as e:
        logger.error(f"Compaction summary failed: {e}")
        # Degrade gracefully: keep the conversation intact rather than
        # silently dropping the older half. was_compacted=False signals the
        # caller nothing was summarized; trim_for_context handles length.
        return messages, context_length, False

    summary_msg = {
        "role": "system",
        "content": f"[Conversation summary — earlier messages were compacted]\n{summary}",
        # Preserve derived-artifact identity until the shared provider
        # sanitizer turns this into scoped server context. This summary is an
        # ephemeral model view; the durable transcript record is built below.
        "metadata": {"compacted": True},
    }

    compacted = system_msgs + [summary_msg] + convo_msgs[:ahead] + kept_request + recent

    # Update session history to match. Pass len(system_msgs) so the
    # recent_history slice in _update_session_history uses the correct
    # offset — session.history INCLUDES the system messages, but
    # split_point is indexed against convo_msgs which does NOT. Without
    # this, the slice drops the leading system message(s).
    # With nothing before the kept request, there is no stored turn to stand in for.
    record = bool(covered)
    if compaction_state is not None and record:
        compaction_state.update({
            "split_point": len(covered),
            "summary": summary,
            "system_msg_count": len(system_msgs),
            "covers_through_id": covers_through_id,
            "compaction_number": compaction_count + 1,
            "applied": False,
        })
    if persist and record:
        _update_session_history(
            session,
            len(covered),
            summary,
            system_msg_count=len(system_msgs),
            covers_through_id=covers_through_id,
            compaction_number=compaction_count + 1,
        )
        if compaction_state is not None:
            compaction_state["applied"] = True

    new_used = estimate_tokens(compacted)
    logger.info(
        f"Compacted: {used} -> {new_used} tokens "
        f"({len(older)} messages summarized, {len(recent)} kept)"
    )

    return compacted, context_length, True


def apply_compaction_state(session, compaction_state: Optional[Dict[str, Any]]) -> bool:
    """Persist a route-specific compaction after that route commits output.

    Candidate prompts may be compacted speculatively while an explicit
    foreground fallback chain is being tried.  Persisting at construction time
    would let an unavailable route rewrite history before another route answers,
    so callers hold this small plan and apply only the winning route's plan.
    """

    state = compaction_state if isinstance(compaction_state, dict) else None
    if not state or state.get("applied"):
        return False
    summary = state.get("summary")
    split_point = state.get("split_point")
    system_msg_count = state.get("system_msg_count", 0)
    if not isinstance(summary, str) or not isinstance(split_point, int):
        return False
    covers_through_id = state.get("covers_through_id")
    compaction_number = state.get("compaction_number")
    _update_session_history(
        session,
        split_point,
        summary,
        system_msg_count=system_msg_count if isinstance(system_msg_count, int) else 0,
        covers_through_id=covers_through_id if isinstance(covers_through_id, str) else None,
        compaction_number=compaction_number if isinstance(compaction_number, int) else None,
    )
    state["applied"] = True
    return True


def apply_compaction_state_for_session(
    session_id: Optional[str],
    compaction_state: Optional[Dict[str, Any]],
) -> bool:
    """Resolve an in-memory session and apply a deferred compaction plan."""

    if not session_id:
        return False
    try:
        from core.models import get_session_manager_instance

        manager = get_session_manager_instance()
        session = manager.get_session(session_id) if manager else None
    except Exception:
        session = None
    return apply_compaction_state(session, compaction_state) if session else False


def _is_prior_summary(message: Dict) -> bool:
    """A conversation summary already present in the prompt."""
    metadata = message.get("metadata") if isinstance(message, dict) else None
    if isinstance(metadata, dict) and metadata.get("compacted") is True:
        return True
    content = message.get("content") if isinstance(message, dict) else None
    return isinstance(content, str) and content.lstrip().startswith("[Conversation summary")


def _prior_compaction_count(prior_summaries: List[Dict]) -> int:
    """How many compactions the summaries in the prompt already represent."""
    count = 0
    for message in prior_summaries:
        metadata = message.get("metadata") if isinstance(message, dict) else None
        record = metadata.get(COMPACTION_RECORD_KEY) if isinstance(metadata, dict) else None
        number = record.get("number") if isinstance(record, dict) else None
        count = max(count, number if isinstance(number, int) and number > 0 else 1)
    return count


def _last_stored_message_id(messages: List[Dict]) -> Optional[str]:
    """``_db_id`` of the last message in ``messages`` that came from storage."""
    for message in reversed(messages):
        metadata = message.get("metadata") if isinstance(message, dict) else None
        row_id = metadata.get("_db_id") if isinstance(metadata, dict) else None
        if isinstance(row_id, str) and row_id:
            return row_id
    return None


def build_compaction_record(
    summary: str,
    *,
    summarized_count: int,
    covers_through_id: Optional[str] = None,
    compaction_number: Optional[int] = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> ChatMessage:
    """The stored summary record that marks a compaction boundary.

    It is inserted into the transcript right after the last summarized
    message; ``Session.model_history`` shows the model this record plus the
    messages after it, while the transcript itself keeps every message.
    """
    record_meta = dict(metadata or {})
    record_meta.update({
        "compacted": True,
        "summarized_count": summarized_count,
        COMPACTION_RECORD_KEY: {
            "version": 1,
            "number": compaction_number if isinstance(compaction_number, int) and compaction_number > 0 else 1,
            "covers_through_id": covers_through_id,
        },
    })
    return ChatMessage(
        role="system",
        content=f"[Conversation summary]\n{normalize_compaction_summary(summary)}",
        metadata=record_meta,
    )


def _compaction_boundary(session, split_point: int, system_msg_count: int,
                         covers_through_id: Optional[str]) -> Optional[int]:
    """Index in ``session.history`` where the compaction record belongs."""
    history = session.history
    if covers_through_id:
        for index, message in enumerate(history):
            metadata = getattr(message, "metadata", None)
            if isinstance(metadata, dict) and metadata.get("_db_id") == covers_through_id:
                return index + 1
        return None
    # No stored id in the summarized half (unsaved/in-memory messages): fall
    # back to the positional estimate, measured on the model view.
    view = session.model_history() if hasattr(session, "model_history") else list(history)
    effective_split = system_msg_count + split_point
    if effective_split >= len(view):
        return None
    first_recent = view[effective_split]
    for index, message in enumerate(history):
        if message is first_recent:
            return index
    return None


def _update_session_history(session, split_point: int, summary: str,
                            system_msg_count: int = 0,
                            covers_through_id: Optional[str] = None,
                            compaction_number: Optional[int] = None):
    """Record a compaction in the session without deleting stored messages.

    A summary record is inserted right after the last summarized message
    (located by its stored ``_db_id``; positional fallback for unsaved
    messages). The model then sees system messages + that summary + the
    messages after it (``Session.model_history``); UI, export, search and
    recall keep the full transcript. Nothing is recorded when no stored
    message follows the boundary.
    """
    if not session or not hasattr(session, "history"):
        return

    boundary = _compaction_boundary(session, split_point, system_msg_count, covers_through_id)
    if boundary is None or boundary >= len(session.history):
        return

    record = build_compaction_record(
        summary,
        summarized_count=split_point,
        covers_through_id=covers_through_id,
        compaction_number=compaction_number,
    )
    try:
        from core.models import get_session_manager_instance
        manager = get_session_manager_instance()
    except Exception:
        manager = None
    if manager and getattr(session, "id", None):
        try:
            if manager.insert_message_at(session.id, boundary, record):
                if not any(message is record for message in session.history):
                    # The manager holds a different cached object; keep the
                    # caller's copy consistent with what was stored.
                    session.history.insert(boundary, record)
                return
        except Exception:
            logger.warning("Could not store compaction record", exc_info=True)
    session.history.insert(boundary, record)

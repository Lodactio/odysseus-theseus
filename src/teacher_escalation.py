"""Teacher takeover for an enabled agent after regex or optional utility evaluation.

Inline runs may propose a reusable draft after the teacher succeeds. Only
an exact interactive approval can authorize saving it. Background learning
without an approval UI is disabled.
"""
from __future__ import annotations

from src.llm_timeouts import background_llm_timeout, quick_llm_timeout
import asyncio
import json
from contextlib import aclosing
from contextvars import ContextVar
from copy import deepcopy
from functools import wraps
import logging
import re
from typing import Annotated, Any, Dict, List, Literal, Optional, Tuple
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field

from services.memory.skill_format import DEFAULT_SKILL_CONFIDENCE
from services.memory.skill_lifecycle import SKILL_STATUS_DRAFT
from src.context_records import NEW_RUN
from src.prompts import PromptAssembler, render_messages
from src.prompts.responses import proposal_decoder

logger = logging.getLogger(__name__)


_TAKEOVER: ContextVar[dict | None] = ContextVar('teacher_takeover_request', default=None)


_TEACHER_TIMEOUT_SECONDS = 120
_REPLY_SNIPPET_CHARS = 800
_TOOL_SNIPPET_CHARS = 400
_NO_SKILL = "NO_SKILL"
_FAILURE = "failure"
_OK = "ok"
_EVALUATE_TIMEOUT_SECONDS = 20


def request_teacher_takeover(**parameters):
    """Record a finished student's handoff; execution waits for its gate to close."""
    from src.agent_runtime.journal import current_journal
    request = _TAKEOVER.get()
    if request is not None:
        journal = current_journal()
        request.update(parameters, parent_run_id=journal.run_id if journal is not None else None)


def with_teacher_takeover(func):
    """Orchestrate gated invocations and own the single outer stream terminator."""
    @wraps(func)
    async def wrapped(*args, **kwargs):
        request = {}
        token = _TAKEOVER.set(request)
        done = False
        failed = False
        try:
            async with aclosing(func(*args, **kwargs)) as stream:
                async for chunk in stream:
                    if chunk.strip() == 'data: [DONE]':
                        done = True
                        continue
                    failed |= chunk.startswith('event: error')
                    yield chunk
            # The parent generator and gate have both unwound. Child control
            # events now belong only to the child, never to the parent gate.
            if request and not failed:
                try:
                    async with aclosing(run_teacher_inline(**request)) as stream:
                        async for chunk in stream:
                            if chunk.strip() == 'data: [DONE]':
                                continue
                            failed |= chunk.startswith('event: error')
                            yield chunk
                except Exception as exc:
                    logger.warning('teacher escalation hook failed: %s', exc, exc_info=True)
                    if not failed:
                        yield 'data: ' + json.dumps({'type': 'escalation_failed', 'reason': str(exc),
                                                    'teacher': True}) + '\n\n'
            if done and not failed:
                yield 'data: [DONE]\n\n'
        finally:
            _TAKEOVER.reset(token)

    return wrapped


# Hosts considered SOTA / paid APIs — if the student's endpoint URL
# hits one of these, the loop is OFF (the user is already paying for
# a top-tier model; no need to escalate).
_SOTA_HOSTS = frozenset({
    "api.openai.com", "api.anthropic.com",
    "api.deepseek.com", "deepseek.com",
    "api.mistral.ai", "api.cohere.com",
    "api.together.xyz", "api.fireworks.ai",
    "api.perplexity.ai", "api.x.ai",
    "generativelanguage.googleapis.com", "api.groq.com",
    "openrouter.ai", "ollama.com", "api.venice.ai", "api.kimi.com",
})


def is_self_hosted(endpoint_url: str) -> bool:
    """True if the endpoint is NOT a known SOTA cloud API.

    Conservative — anything we don't positively recognise as SOTA is
    treated as self-hosted. Better to over-escalate than to silently
    add latency to a paid-API user's chat.
    """
    if not endpoint_url:
        return True
    try:
        host = (urlparse(endpoint_url).hostname or "").lower()
    except Exception:
        return True
    if not host:
        return True
    return host not in _SOTA_HOSTS


# ── Tier 1: regex-based failure detection ──────────────────────────

# Patterns that show up in tool RESULTS when the call failed.
_TOOL_ERROR_PATTERNS = [
    re.compile(r"^Unknown action\b", re.IGNORECASE),
    re.compile(r"^Failed to\b", re.IGNORECASE),
    re.compile(r"\bnot found\b", re.IGNORECASE),
    re.compile(r"^Invalid\b", re.IGNORECASE),
    re.compile(r"\berror:\s", re.IGNORECASE),
]

# Patterns that show up in the AGENT'S REPLY when it gave up or
# couldn't pick a path. Different list — these aren't tool errors,
# they're the model verbally admitting it doesn't know.
_REPLY_GIVE_UP_PATTERNS = [
    re.compile(r"\bI don't have (?:a )?tool\b", re.IGNORECASE),
    re.compile(r"\bI can(?:'t|not) (?:do|find|figure)\b", re.IGNORECASE),
    re.compile(r"\bI'?m not sure (?:which|how|what)\b", re.IGNORECASE),
    re.compile(r"\b[Cc]ould you (?:tell me|specify|clarify)\b"),
    re.compile(r"\bunable to (?:open|find|switch|complete)\b", re.IGNORECASE),
    re.compile(r"\bdoesn'?t (?:exist|appear to be|seem to)\b", re.IGNORECASE),
]


def evaluate_turn_regex(
    tool_results: List[Dict[str, Any]],
    agent_reply: str,
) -> Tuple[str, Optional[str]]:
    """Cheap regex check on a finished turn.

    Returns ("failure", reason) on a detected problem, ("ok", None)
    otherwise. The caller decides whether to short-circuit or fall
    back to an LLM self-eval.
    """
    # Any tool returned an explicit error field?
    for r in tool_results or []:
        if not isinstance(r, dict):
            continue
        if r.get("error"):
            return ("failure", f"tool returned error: {r.get('error')!r}")
        text = r.get("results") or r.get("output") or r.get("response") or ""
        if isinstance(text, str):
            for pat in _TOOL_ERROR_PATTERNS:
                if pat.search(text):
                    snippet = text[:120].strip()
                    return ("failure", f"tool result matched error pattern {pat.pattern!r}: {snippet!r}")

    # Agent verbally gave up?
    if isinstance(agent_reply, str) and agent_reply:
        for pat in _REPLY_GIVE_UP_PATTERNS:
            m = pat.search(agent_reply)
            if m:
                return ("failure", f"agent reply matched give-up pattern {pat.pattern!r}")

    return ("ok", None)


# ── Teacher escalation ────────────────────────────────────────────

_Text = Annotated[str, Field(min_length=1)]
_Slug = Annotated[str, Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")]


class _TeacherDraft(BaseModel):
    """Subset of manage_skills(add) allowed to reach the approval card."""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True, allow_inf_nan=False)

    name: _Slug
    description: _Text
    when_to_use: _Text
    procedure: list[_Text] = Field(min_length=1)
    verification: list[_Text] = Field(min_length=1)
    pitfalls: list[_Text] = Field(default_factory=list)
    category: _Slug = "general"
    confidence: float = Field(default=DEFAULT_SKILL_CONFIDENCE, ge=0, le=1)
    # Accept prior drafts only with the exact permitted operation and provenance.
    action: Literal["add"] = "add"
    status: Literal[SKILL_STATUS_DRAFT] = SKILL_STATUS_DRAFT
    source: Literal["teacher-escalation"] = "teacher-escalation"


TEACHER_DRAFT_SCHEMA = _TeacherDraft.model_json_schema()


def _teacher_messages(record: dict, *, distill: bool) -> list[dict]:
    assembler = PromptAssembler()
    instruction = (
        assembler.slot("teacher.distill", decline=_NO_SKILL) if distill
        else assembler.slot("teacher.evaluate", failure=_FAILURE, success=_OK)
    )
    context = assembler.slot("teacher.trace", turn_record=json.dumps(record, ensure_ascii=False))
    return render_messages(assembler.assemble([instruction, context]), mode="auxiliary", merge_system=True)


async def _call_teacher(teacher_model_spec: str, record: dict,
                        owner: Optional[str] = None) -> Optional[str]:
    """Request a draft separately from the interactive mentor's prose advice."""
    from src.llm_core import llm_call_async
    from src.ai_interaction import _resolve_model
    try:
        url, model, headers = await asyncio.to_thread(_resolve_model, teacher_model_spec, owner=owner)
    except Exception as e:
        logger.warning(f"teacher endpoint not resolvable ({teacher_model_spec!r}): {e}")
        return None
    try:
        return await llm_call_async(
            url, model,
            _teacher_messages(record, distill=True),
            headers=headers,
            timeout=background_llm_timeout(_TEACHER_TIMEOUT_SECONDS, url),
        )
    except Exception as e:
        logger.warning(f"teacher call failed: {e}")
        return None


def _extract_skill_json(teacher_response: str) -> Optional[Dict[str, Any]]:
    """Accept one complete draft only. Never extract partial proposals from prose."""
    if not isinstance(teacher_response, str):
        return None
    match = re.fullmatch(r"```(?:json)?[ \t]*\r?\n(.*)\r?\n```", teacher_response.strip(), re.DOTALL)
    if not match:
        return None
    try:
        data = proposal_decoder().decode(match[1])
        return _TeacherDraft.model_validate(data).model_dump()
    except (ValueError, RecursionError):
        return None


def _snippet(value: Any, limit: int) -> str:
    text = str(value)
    return text[:limit] + "..." if len(text) > limit else text


def _turn_record(user_request: str, tool_results: list[dict], reply: str) -> dict:
    """Separate observed fields and keep tool bodies bounded on both paths."""
    tools = []
    for result in tool_results or []:
        if not isinstance(result, dict):
            continue
        name = result.get("tool") or result.get("action") or "(unknown tool)"
        error = result.get("error")
        body = error or result.get("results") or result.get("output") or result.get("response") or ""
        tools.append({
            "tool": str(name),
            "exit_code": result.get("exit_code"),
            "error" if error else "output": _snippet(body, _TOOL_SNIPPET_CHARS),
        })
    return {"request": user_request, "tools": tools, "reply": reply}


async def evaluate_turn_llm(
    user_request: str,
    tool_results: List[Dict[str, Any]],
    agent_reply: str,
    student_endpoint_url: str,
    owner: Optional[str] = None,
) -> Tuple[str, Optional[str]]:
    """Use a fast LLM (resolved via utility endpoint) to evaluate a turn."""
    from src.endpoint_resolver import resolve_endpoint
    from src.llm_core import llm_call_async

    # Resolve utility model (falls back to default model, then student_endpoint_url)
    url, model, headers = resolve_endpoint(
        "utility",
        fallback_url=student_endpoint_url,
        owner=owner
    )
    if not url or not model:
        return ("ok", None)

    record = _turn_record(user_request, tool_results, agent_reply)
    try:
        response = await llm_call_async(
            url, model,
            _teacher_messages(record, distill=False),
            headers=headers,
            timeout=quick_llm_timeout(_EVALUATE_TIMEOUT_SECONDS, url),
        )
        if isinstance(response, str):
            cleaned_response = response.strip().strip("'\"").lower()
            if cleaned_response == _FAILURE:
                return ("failure", f"LLM evaluation flagged failure: {response.strip()}")
    except Exception as e:
        logger.warning(f"Tier 2 LLM self-eval failed: {e}")

    return ("ok", None)



async def escalate_and_learn(
    user_request: str,
    tool_results: List[Dict[str, Any]],
    agent_reply: str,
    failure_reason: str,
    owner: Optional[str] = None,
) -> Optional[str]:
    """Retire legacy background learning when no approval UI is available."""
    logger.info(
        "background teacher learning skipped: generated skills require an "
        "interactive exact approval"
    )
    return None


def maybe_escalate(
    *,
    student_endpoint_url: str,
    mode: str,
    user_request: str,
    tool_results: List[Dict[str, Any]],
    agent_reply: str,
    owner: Optional[str] = None,
) -> Optional[asyncio.Task]:
    """Fire-and-forget entrypoint called by the agent loop end-of-turn.

    Returns the created asyncio.Task (so tests can await it) or None
    if escalation didn't fire. Safe to call unconditionally — does
    its own gating.
    """
    # Gate 1: only in agent mode.
    if mode != "agent":
        return None

    # Gate 2: feature is enabled AND a teacher endpoint is configured.
    # (No self-hosted-only gate — users run cheap cloud students like
    # deepseek-v4-flash with a SOTA teacher; the toggle is the control.)
    try:
        from src.settings import get_setting
        if not get_setting("teacher_enabled", False):
            return None
        if not (get_setting("teacher_model", "") or "").strip():
            return None
    except Exception:
        return None

    # Gate 3: regex eval — only escalate on detected failure.
    status, reason = evaluate_turn_regex(tool_results, agent_reply)
    if status == "failure":
        # Fire async — don't block the user's chat.
        return asyncio.create_task(
            escalate_and_learn(user_request, tool_results, agent_reply, reason or "", owner),
            name="teacher_escalation",
        )

    # Gate 4: Tier 2 LLM self-evaluation requires teacher_tier2_enabled
    if not get_setting("teacher_tier2_enabled", False):
        return None

    # Tier 2: LLM self-evaluation background task
    async def evaluate_and_maybe_escalate():
        llm_status, llm_reason = await evaluate_turn_llm(
            user_request=user_request,
            tool_results=tool_results,
            agent_reply=agent_reply,
            student_endpoint_url=student_endpoint_url,
            owner=owner,
        )
        if llm_status == "failure":
            await escalate_and_learn(user_request, tool_results, agent_reply, llm_reason or "", owner)

    return asyncio.create_task(
        evaluate_and_maybe_escalate(),
        name="teacher_escalation_tier2",
    )


# ── Inline teacher takeover (visible in chat stream) ───────────────

async def run_teacher_inline(
    *,
    student_endpoint_url: str,
    student_messages: List[Dict[str, Any]],
    student_tool_events: List[Dict[str, Any]],
    student_reply: str,
    owner: Optional[str] = None,
    session_id: Optional[str] = None,
    workspace: Optional[str] = None,
    disabled_tools: Optional[set[str]] = None,
    tool_policy: Any = None,
    active_document: Any = None,
    active_email: Optional[Dict[str, str]] = None,
    turn_contract=None,
    parent_run_id: Optional[str] = None,
    external_untrusted_context_seen: bool = False,
    client_runtime_context: Optional[Dict[str, Any]] = None,
    plan_mode: bool = False,
    request_authority=None,
    delegated_credential: bool = False,
    context_run=NEW_RUN,
):
    """Async generator. Yields SSE event strings.

    If escalation gates pass, runs the teacher inside the same chat
    stream — the user sees the teacher's tool calls and reply live.
    Saves a skill only if the teacher actually succeeded.

    Gates (all must hold): agent mode (caller guarantees), teacher
    toggle on, teacher_model configured, Tier 1 regex flags failure.
    """
    from src.settings import get_setting

    # Gates
    try:
        if not get_setting("teacher_enabled", False):
            return
        teacher_spec = (get_setting("teacher_model", "") or "").strip()
        if not teacher_spec:
            return
    except Exception:
        return

    # Retrieved context is also sent in user-role messages. Never promote
    # one of those messages into a new instruction for the teacher.
    from src.agent_loop import _extract_last_user_message, stream_agent_loop
    user_request = _extract_last_user_message([
        message for message in student_messages if not message.get("_agent_injected")
    ])

    status, reason = evaluate_turn_regex(student_tool_events, student_reply)
    if status != "failure":
        # Tier 2: LLM self-evaluation check requires teacher_tier2_enabled
        if not get_setting("teacher_tier2_enabled", False):
            return
        status, reason = await evaluate_turn_llm(
            user_request=user_request,
            tool_results=student_tool_events,
            agent_reply=student_reply,
            student_endpoint_url=student_endpoint_url,
            owner=owner,
        )
        if status != "failure":
            return

    # Resolve teacher endpoint
    try:
        from src.ai_interaction import _resolve_model
        teacher_url, teacher_model, teacher_headers = await asyncio.to_thread(_resolve_model, teacher_spec, owner=owner)
    except Exception as e:
        logger.warning(f"teacher endpoint not resolvable ({teacher_spec!r}): {e}")
        yield (
            'data: ' + json.dumps({
                "type": "escalation_failed",
                "reason": f"teacher endpoint not resolvable: {e}",
            }) + '\n\n'
        )
        return

    # Announce takeover so the frontend can render a banner
    yield (
        'data: ' + json.dumps({
            "type": "teacher_takeover",
            "teacher_model": teacher_spec,
            "student_failure": reason,
        }) + '\n\n'
    )

    # Build teacher messages. Strip the student's leading system
    # prompts (the teacher's run will build its own fresh) but keep the
    # user/assistant/tool history so the teacher sees what the student
    # tried. The appended note leads with the user request text so RAG
    # tool selection picks the right tools for the teacher's turn.
    history = deepcopy([m for m in student_messages if m.get("role") != "system"])
    note_content = (
        f"{user_request or '(no user request captured)'}\n\n"
        "[teacher-takeover] The previous attempt by the student model "
        "failed.\n"
        "Please solve the request above using your own tools. The user "
        "is watching your tool calls live."
    )
    teacher_messages = history + [{"role": "user", "content": note_content}]

    # Recursively invoke the agent loop with the teacher's params.
    # The _is_teacher_run flag prevents infinite recursion (the teacher
    # run will skip its own escalation hook).
    captured_tool_events: List[Dict[str, Any]] = []
    captured_text_parts: List[str] = []
    captured_metrics: Dict[str, Any] = {}
    captured_decision: Dict[str, Any] = {}

    async with aclosing(stream_agent_loop(
        endpoint_url=teacher_url,
        model=teacher_model,
        messages=teacher_messages,
        headers=teacher_headers,
        owner=owner,
        session_id=session_id,
        workspace=workspace,
        disabled_tools=set(disabled_tools) if disabled_tools is not None else None,
        tool_policy=tool_policy,
        active_document=active_document,
        active_email=active_email,
        turn_contract=turn_contract,
        _parent_run_id=parent_run_id,
        request_authority=request_authority,
        external_untrusted_context_seen=external_untrusted_context_seen,
        client_runtime_context=deepcopy(client_runtime_context),
        plan_mode=plan_mode,
        delegated_credential=delegated_credential,
        _is_teacher_run=True,
        context_run=context_run,
    )) as stream:
        async for evt_str in stream:
            # Swallow teacher's own [DONE] — outer loop emits the real one
            if evt_str.strip() == 'data: [DONE]':
                continue
            if evt_str.startswith('event: error'):
                yield evt_str
                return
            if evt_str.startswith("data: "):
                try:
                    payload = json.loads(evt_str[6:].strip())
                except Exception:
                    yield evt_str
                    continue
                if isinstance(payload, dict):
                    payload["teacher"] = True
                    typ = payload.get("type")
                    if typ == 'completion_decision' and isinstance(payload.get('data'), dict):
                        captured_decision = payload['data']
                    if typ == "metrics" and isinstance(payload.get("data"), dict):
                        # The outer chat route persists only the last metrics
                        # payload. Keep a copy so any approval produced after the
                        # recursive teacher run's metrics remains reloadable.
                        captured_metrics = dict(payload["data"])
                    if typ == "tool_output":
                        captured_tool_event = {
                            "tool": payload.get("tool"),
                            "command": payload.get("command"),
                            "output": payload.get("output"),
                            "exit_code": payload.get("exit_code"),
                        }
                        if isinstance(payload.get("ask_user"), dict):
                            captured_tool_event["ask_user"] = payload["ask_user"]
                        captured_tool_events.append(captured_tool_event)
                    if "delta" in payload and isinstance(payload["delta"], str):
                        if payload.get("thinking"):
                            continue
                        captured_text_parts.append(payload["delta"])
                    yield 'data: ' + json.dumps(payload) + '\n\n'
                    continue
            yield evt_str

    # A takeover that paused for a question or exact action has not completed
    # yet. Its server-owned approval card is already in the live/persisted tool
    # events; do not evaluate the partial trace or distill it into a skill.
    if (any(event.get("ask_user") for event in captured_tool_events)
            or (captured_decision and not captured_decision.get('can_complete', False))):
        return

    teacher_text = "".join(captured_text_parts).strip()
    t_status, t_reason = evaluate_turn_regex(captured_tool_events, teacher_text)
    if t_status == "failure":
        logger.info(f"teacher also failed: {t_reason}")
        yield (
            'data: ' + json.dumps({
                "type": "escalation_failed",
                "reason": t_reason,
            }) + '\n\n'
        )
        return

    # Teacher succeeded — distill its successful trace into a skill
    record = _turn_record(user_request, captured_tool_events, _snippet(teacher_text, _REPLY_SNIPPET_CHARS))
    record["student_failure"] = reason
    skill_response = await _call_teacher(teacher_spec, record, owner=owner)
    if isinstance(skill_response, str) and skill_response.strip() == _NO_SKILL:
        logger.info("teacher declined to write a skill (NO_SKILL)")
        yield (
            'data: ' + json.dumps({
                "type": "skill_save_failed",
                "reason": "teacher said NO_SKILL (problem not reproducible)",
            }) + '\n\n'
        )
        return
    skill = _extract_skill_json(skill_response) if skill_response else None
    if not skill:
        yield (
            'data: ' + json.dumps({
                "type": "skill_save_failed",
                "reason": "teacher did not emit valid skill JSON",
            }) + '\n\n'
        )
        return

    skill["teacher_model"] = teacher_spec

    if not session_id:
        yield (
            'data: ' + json.dumps({
                "type": "skill_save_failed",
                "reason": (
                    "Teacher-generated skills require an interactive exact "
                    "approval before they can be saved."
                ),
            }) + '\n\n'
        )
        return

    import uuid as _uuid
    from src.tool_approvals import tool_approval_store
    from src.tool_capabilities import capabilities_for_action

    skill_content = json.dumps(skill, ensure_ascii=False)
    pending = tool_approval_store.create(
        owner=owner,
        session_id=session_id,
        origin_run_id=f"teacher-skill-{_uuid.uuid4().hex}",
        tool_name="manage_skills",
        content=skill_content,
        workspace=workspace,
        external_untrusted_context_seen=True,
        capabilities=capabilities_for_action("manage_skills", skill_content),
        request_authority=request_authority,
    )
    approval = pending.public_payload(
        reason=(
            "The teacher generated this reusable skill. Review and approve "
            "the complete skill definition before it is saved."
        ),
    )
    persisted_metrics = dict(captured_metrics)
    persisted_tool_events = list(persisted_metrics.get("tool_events") or [])
    persisted_round_texts = list(persisted_metrics.get("round_texts") or [])
    prior_rounds = [
        event.get("round")
        for event in persisted_tool_events
        if isinstance(event, dict) and isinstance(event.get("round"), int)
    ]
    approval_round = max([len(persisted_round_texts), *prior_rounds, 0]) + 1
    approval_tool_event = {
        "round": approval_round,
        "model": teacher_model,
        "tool": "manage_skills",
        "command": str(skill.get("name") or "teacher-generated skill"),
        "output": "Waiting for an exact user approval.",
        "exit_code": None,
        "ask_user": approval,
    }
    persisted_tool_events.append(approval_tool_event)
    persisted_metrics["tool_events"] = persisted_tool_events
    persisted_metrics.setdefault("model", teacher_model)
    yield (
        "data: "
        + json.dumps({"delta": "Review the teacher-generated skill before saving it."})
        + "\n\n"
    )
    yield (
        "data: "
        + json.dumps({
            "type": "tool_output",
            **approval_tool_event,
            "teacher": True,
        })
        + "\n\n"
    )
    yield (
        "data: "
        + json.dumps({"type": "ask_user", "data": approval, "teacher": True})
        + "\n\n"
    )
    # This must be the final metrics event: chat_routes saves only last_metrics
    # when the outer stream reaches [DONE]. Without it, the live approval card
    # disappears after a reload even though the server grant remains pending.
    yield (
        "data: "
        + json.dumps({"type": "metrics", "data": persisted_metrics, "teacher": True})
        + "\n\n"
    )

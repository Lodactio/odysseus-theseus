"""Model grading and advisory skill assessment with explicit offline call seams."""

import logging
import math
import re
from typing import Optional

from src.llm_timeouts import background_llm_timeout
from src.prompts import PromptAssembler, render_messages
from src.prompts.responses import proposal_decoder
from src.provider_wait import provider_wait
from src.text_helpers import strip_closed_think_blocks
from src.utility_effort import effort_for_call

logger = logging.getLogger(__name__)

# Last-resort verdict extraction from a teacher/verifier model's prose (run when
# JSON parsing fails). `["\'\s:]*` already consumes whitespace, so the original
# trailing `\s*` made two adjacent \s-matching quantifiers that backtrack O(n^2)
# on a `verdict` + whitespace flood in untrusted model output (CodeQL
# py/polynomial-redos). Without it a single unbounded quantifier remains — the
# matched text is identical, and the scan is linear.
_VERDICT_PROSE_RE = re.compile(
    r'verdict["\'\s:]*["\']?(pass|needs_work|fail|inconclusive)', re.I
)


# Judge input is clipped to this length, keeping head and tail. This is the
# value for a 128,000-token judge model; larger windows get proportionally
# more (src/context_share.py).
_TRANSCRIPT_CLIP_CHARS = 24000
_JUDGE_ATTEMPTS = 2
_VERDICTS = ("pass", "needs_work", "fail", "inconclusive")
_COMPARISONS = ("better", "same", "worse", "unknown")
_JUDGE_SKILL_CHARS = 4000
_NECESSITY_SKILL_CHARS = 3000
_NECESSITY_CATALOG_CHARS = 4000
_PRECISION_CHARS = 5000
_PRECISION_SKILLS = 80
_REVISION_TRANSCRIPT_CHARS = 6000
# LLM calls: judge, rubric, quick check (temperature, max tokens, timeout).
_JUDGE_TEMPERATURE = 0.1
_JUDGE_MAX_TOKENS = 32768
_JUDGE_TIMEOUT_SECONDS = 180
_RUBRIC_MAX_TOKENS = 8192
_RUBRIC_TIMEOUT_SECONDS = 120
_QUICK_CHECK_MAX_TOKENS = 4096
_QUICK_CHECK_TIMEOUT_SECONDS = 90
_REVISION_TEMPERATURE = 0.2
_REVISION_MAX_TOKENS = 16384


def verdict_efficiency(verdict: Optional[dict]) -> dict:
    if not isinstance(verdict, dict):
        return {}
    out = {"audit_summary": str(verdict.get("summary") or "")[:2000]}
    for key in ("saved_turns", "saved_tool_calls"):
        if key not in verdict:
            continue
        try:
            out[key] = int(verdict.get(key))
        except (TypeError, ValueError, OverflowError):
            pass
    baseline = str(verdict.get("baseline_verdict") or "").lower().strip()
    if baseline in _COMPARISONS:
        out["baseline_verdict"] = baseline
    if "usefulness" in verdict:
        try:
            out["usefulness"] = max(0.0, min(1.0, float(verdict.get("usefulness"))))
        except (TypeError, ValueError, OverflowError):
            pass
    return out


def _reply_text(raw: object) -> str:
    if not isinstance(raw, str):
        return ""
    return re.sub(r'<think(?:ing)?>[\s\S]*$', '', strip_closed_think_blocks(raw), flags=re.I).strip()


def _is_string_list(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _review_object(text: str) -> dict | None:
    """Keep the last complete object, including legacy fenced and trailing-comma replies."""
    if text.startswith("```") and text.endswith("```"):
        text = text.partition("\n")[2][:-3].strip()
    if not text.startswith("{"):
        return None
    decoder = proposal_decoder()
    # Legacy replies can contain an earlier verdict before the final one.
    start = 0
    while True:
        try:
            data, end = decoder.raw_decode(text, start)
        except (ValueError, RecursionError):
            try:
                data = decoder.decode(re.sub(r',(\s*[}\]])', r'\1', text[start:]))
            except (ValueError, RecursionError):
                return None
            end = len(text)
        if not isinstance(data, dict):
            return None
        if end == len(text) or not text[end:].strip():
            return data
        start = text.find("{", end)
        if start < 0:
            return None


def parse_run_verdict(raw: str):
    """Return a final result dict on success, or None if unparseable."""
    text = _reply_text(raw)
    data = _review_object(text)
    if data is None:
        # Allow the historical single prose verdict, never a fragment from
        # malformed JSON or a quote in commentary.
        match = _VERDICT_PROSE_RE.fullmatch(text.rstrip("."))
        if not match:
            return None
        data = {"verdict": match.group(1)}
    v = str(data.get("verdict", "")).lower().strip()
    if v not in _VERDICTS or not _is_string_list(data.get("issues", [])):
        return None
    try:
        conf = float(data.get("confidence", 0))
    except (TypeError, ValueError, OverflowError):
        conf = 0
    try:
        usefulness = float(data.get("usefulness", 0.0))
    except (TypeError, ValueError, OverflowError):
        usefulness = 0.0
    try:
        saved_turns = int(data.get("saved_turns", 0))
    except (TypeError, ValueError, OverflowError):
        saved_turns = 0
    try:
        saved_tool_calls = int(data.get("saved_tool_calls", 0))
    except (TypeError, ValueError, OverflowError):
        saved_tool_calls = 0
    if not math.isfinite(conf) or not math.isfinite(usefulness):
        return None
    return {
        "verdict": v,
        "confidence": max(0.0, min(1.0, conf)),
        "summary": str(data.get("summary", ""))[:400],
        "issues": [str(x)[:200] for x in (data.get("issues") or []) if str(x).strip()][:8],
        "baseline_verdict": (
            str(data.get("baseline_verdict", "unknown")).lower().strip()
            if str(data.get("baseline_verdict", "unknown")).lower().strip() in _COMPARISONS
            else "unknown"
        ),
        "usefulness": max(0.0, min(1.0, usefulness)),
        "saved_turns": saved_turns,
        "saved_tool_calls": saved_tool_calls,
    }


async def evaluate_run(skill_md: str, task: str, transcript: str,
                          url: str, model: str, headers: Optional[dict],
                          baseline_transcript: str = "",
                          skill_stats: Optional[dict] = None,
                          baseline_stats: Optional[dict] = None,
                          workload: str = "foreground", owner: Optional[str] = None,
                          *, _llm_call=None, _effort_for_call=None) -> dict:
    """LLM-as-judge: grade a skill test run from its transcript. Advisory only.

    Robust against local reasoning models (strips <think>, lenient JSON,
    generous token budget) — same defensive parsing used elsewhere.
    """
    if _llm_call is None:
        from src.llm_core import llm_call_async
        _llm_call = llm_call_async
    _effort_for_call = _effort_for_call or effort_for_call

    assembler = PromptAssembler()
    judge = assembler.slot(
        "skills.eval_judge", verdicts=", ".join(_VERDICTS), comparisons=", ".join(_COMPARISONS),
    )
    # Give the judge plenty of transcript, and when it must trim, keep the TAIL
    # (the final result lives at the end) plus a bit of the head — truncating to
    # a short prefix made the judge wrongly call complete runs "incomplete /
    # missing sections" because it never saw the end.
    from src.context_share import model_context_tokens, scaled_chars

    clip_chars = scaled_chars(await provider_wait(model_context_tokens, url, model), _TRANSCRIPT_CLIP_CHARS)

    def _clip(t: str, limit: int = clip_chars) -> str:
        t = (t or "").strip() or "(no output produced)"
        if len(t) <= limit:
            return t
        head = limit // 4
        return t[:head] + "\n\n…[transcript trimmed for length]…\n\n" + t[-(limit - head):]
    def _stats(stats):
        stats = stats or {}
        return f"turns={stats.get('turns', 'unknown')} tool_calls={stats.get('tool_calls', 'unknown')}"

    evidence = assembler.slot(
        "skills.eval_run", skill=(skill_md or "")[:_JUDGE_SKILL_CHARS], task=task,
        stats=_stats(skill_stats), transcript=_clip(transcript),
        baseline_stats=_stats(baseline_stats), baseline=_clip(baseline_transcript),
    )
    last_text = ""
    last_err = None
    for attempt in range(_JUDGE_ATTEMPTS):
        instructions = [judge]
        if attempt:
            instructions.append(assembler.slot("skills.eval_retry"))
        msgs = render_messages(assembler.assemble([*instructions, evidence]), mode="auxiliary", merge_system=True)
        try:
            raw = await _llm_call(
                # Generous budget so a heavy reasoner can think AND still have
                # room to emit the JSON afterwards (reasoning tokens come out of
                # this same cap; the server clamps to its own max).
                url, model, msgs,
                temperature=_JUDGE_TEMPERATURE, max_tokens=_JUDGE_MAX_TOKENS, headers=headers, timeout=background_llm_timeout(_JUDGE_TIMEOUT_SECONDS, url),
                workload=workload,
                reasoning_effort=_effort_for_call(url, model, owner),
            )
        except Exception as e:
            # Don't give up on a transient first-attempt error — let the second
            # (no-think) attempt run before reporting failure.
            last_err = e
            continue
        last_text = raw if isinstance(raw, str) else ''
        parsed = parse_run_verdict(raw)
        if parsed is not None:
            return parsed

    if last_err is not None and not last_text:
        return {"verdict": "unknown", "confidence": 0, "summary": f"Review call failed: {last_err}", "issues": []}
    return {"verdict": "unknown", "confidence": 0,
            "summary": "Reviewer returned unparseable output.", "issues": [], "raw": last_text[:300]}


async def evaluate_necessity(skill_md: str, others: list, url: str, model: str,
                                headers: Optional[dict],
                                workload: str = "foreground", owner: Optional[str] = None,
                          *, _llm_call=None, _effort_for_call=None) -> Optional[dict]:
    """Advisory judge: is this skill worth keeping, or is it redundant / trivially
    unnecessary? Sees the OTHER skills' names+descriptions so it can spot
    duplicates. Returns {necessary, redundant_with, reason} or None. Never acts —
    purely a flag the UI surfaces."""
    if _llm_call is None:
        from src.llm_core import llm_call_async
        _llm_call = llm_call_async
    _effort_for_call = _effort_for_call or effort_for_call

    catalog = "\n".join(f"- {o.get('name')}: {o.get('description', '')}" for o in others) or "(no other skills)"
    assembler = PromptAssembler()
    payload = assembler.assemble([
        assembler.slot("skills.eval_necessity"),
        assembler.slot("skills.eval_catalog", skill=(skill_md or "")[:_NECESSITY_SKILL_CHARS], catalog=catalog[:_NECESSITY_CATALOG_CHARS]),
    ])
    try:
        raw = await _llm_call(
            url, model, render_messages(payload, mode="auxiliary", merge_system=True),
            temperature=_JUDGE_TEMPERATURE, max_tokens=_RUBRIC_MAX_TOKENS, headers=headers, timeout=background_llm_timeout(_RUBRIC_TIMEOUT_SECONDS, url),
            workload=workload,
            reasoning_effort=_effort_for_call(url, model, owner),
        )
    except Exception as e:
        logger.warning(f"Necessity check failed: {e}")
        return None
    data = _review_object(_reply_text(raw))
    if not data or not isinstance(data.get("necessary"), bool) or not _is_string_list(data.get("redundant_with", [])):
        return None
    return {
        "necessary": bool(data.get("necessary", True)),
        "redundant_with": [str(x)[:80] for x in (data.get("redundant_with") or []) if str(x).strip()][:6],
        "reason": str(data.get("reason", ""))[:200],
    }


def should_check_retrieval_precision(skill: dict) -> bool:
    """Cheap prefilter for the expensive retrieval-precision judge.

    Skills with broad tags like "network" or "document" are the ones most likely
    to over-inject. Narrow command/vendor tags alone are fine.
    """
    broad = {
        "arch", "arch linux", "linux", "network", "networking", "wifi",
        "installation", "install", "system", "ssh", "document", "documents",
        "search", "email", "calendar", "gpu", "server", "python",
    }
    if not isinstance(skill, dict):
        return False
    tags = {str(t or "").strip().lower() for t in (skill.get("tags") or [])}
    if tags & broad:
        return True
    text = " ".join([
        str(skill.get("name") or ""),
        str(skill.get("description") or ""),
        str(skill.get("when_to_use") or ""),
    ]).lower()
    return sum(1 for t in broad if t in text) >= 2


async def evaluate_retrieval_precision(skill_md: str, others: list,
                                          url: str, model: str,
                                          headers: Optional[dict],
                                          workload: str = "foreground", owner: Optional[str] = None,
                          *, _llm_call=None, _effort_for_call=None) -> Optional[dict]:
    """Advisory judge: would this skill's metadata make retrieval over-select it?

    This is distinct from "does the procedure work?". It asks whether tags,
    description, and when_to_use are specific enough that the skill won't be
    injected into adjacent but wrong tasks.
    """
    if _llm_call is None:
        from src.llm_core import llm_call_async
        _llm_call = llm_call_async
    _effort_for_call = _effort_for_call or effort_for_call

    catalog = "\n".join(f"- {o.get('name')}: {o.get('description', '')}" for o in others[:_PRECISION_SKILLS]) or "(no other skills)"
    assembler = PromptAssembler()
    payload = assembler.assemble([
        assembler.slot("skills.eval_retrieval"),
        assembler.slot("skills.eval_catalog", skill=(skill_md or "")[:_PRECISION_CHARS], catalog=catalog[:_PRECISION_CHARS]),
    ])
    try:
        raw = await _llm_call(
            url, model, render_messages(payload, mode="auxiliary", merge_system=True),
            temperature=_JUDGE_TEMPERATURE, max_tokens=_QUICK_CHECK_MAX_TOKENS, headers=headers, timeout=background_llm_timeout(_QUICK_CHECK_TIMEOUT_SECONDS, url),
            workload=workload,
            reasoning_effort=_effort_for_call(url, model, owner),
        )
    except Exception as e:
        logger.warning(f"Retrieval precision check failed: {e}")
        return None
    data = _review_object(_reply_text(raw))
    if not data or not isinstance(data.get("ok"), bool) or not _is_string_list(data.get("issues", [])):
        return None
    if not data["ok"] and (not data.get("issues") or any(
        not issue.startswith("metadata: retrieval:") for issue in data["issues"]
    )):
        return None
    return {
        "ok": bool(data.get("ok")),
        "summary": str(data.get("summary", ""))[:300],
        "issues": [str(x)[:220] for x in (data.get("issues") or []) if str(x).strip()][:6],
    }


async def improve_markdown(skill_md: str, verdict: dict, transcript: str, url, model, headers,
                            workload: str = "foreground", owner: Optional[str] = None,
                          *, _llm_call=None, _effort_for_call=None):
    """Have a model rewrite SKILL.md to fix the reviewer's issues. Returns the
    corrected markdown, or None if it couldn't produce a usable change."""
    if _llm_call is None:
        from src.llm_core import llm_call_async
        _llm_call = llm_call_async
    _effort_for_call = _effort_for_call or effort_for_call
    issues = "\n".join("- " + str(i) for i in (verdict.get("issues") or []))
    assembler = PromptAssembler()
    scope = (
        "Only adjust retrieval metadata. Leave the procedure and remaining body unchanged."
        if verdict.get("verdict") == "pass" else
        "Make unclear steps reproducible. Correct missing tools and address the reported failures."
    )
    payload = assembler.assemble([
        assembler.slot("skills.eval_revision", scope=scope),
        assembler.slot("skills.eval_feedback", skill=skill_md, summary=verdict.get("summary", ""),
                       issues=issues, transcript=(transcript or "")[:_REVISION_TRANSCRIPT_CHARS]),
    ])
    try:
        raw = await _llm_call(
            url, model, render_messages(payload, mode="auxiliary", merge_system=True),
            temperature=_REVISION_TEMPERATURE, max_tokens=_REVISION_MAX_TOKENS, headers=headers,
            timeout=background_llm_timeout(_JUDGE_TIMEOUT_SECONDS, url), workload=workload,
            reasoning_effort=_effort_for_call(url, model, owner),
        )
    except Exception as e:
        logger.warning(f"Audit: improve call failed: {e}")
        return None
    text = _reply_text(raw)
    if text.startswith("```"):
        if not text.endswith("```"):
            return None
        text = text.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    # Some reasoning models still prepend analysis or echo the old skill before
    # the final corrected document. Keep only the last complete-looking
    # frontmatter document so reviewer prose never gets persisted into SKILL.md.
    starts = list(re.finditer(r'(?m)^---\s*\n(?=[\s\S]*?^name\s*:)', text))
    if starts:
        text = text[starts[-1].start():].strip()
    from services.memory.skill_format import parse_body, parse_frontmatter
    original, previous_body = parse_frontmatter(skill_md)
    updated, body = parse_frontmatter(text)
    if not updated.get("name") or not body.strip():
        return None
    if original.get("name") and updated["name"] != original["name"]:
        return None
    before, after = parse_body(previous_body), parse_body(body)
    if not (after["procedure"] or after["body_extra"]):
        return None
    for key, value in before.items():
        if value and not after[key]:
            return None
        if verdict.get("verdict") == "pass" and key != "when_to_use" and after[key] != value:
            return None
    return text

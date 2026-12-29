#!/usr/bin/env python3
"""Deterministic offline and opt-in live comparison suite for #291 C10.

Offline mode (default) requires zero network or GPU access and prints
deterministic JSON metrics comparing:
  (a) the pinned 90ef6816 baseline vs candidate chat follow-up payloads, and
  (b) the sanitized Deep Research #290 stage capture vs candidate chat assembly.

Live mode requires both --url and --model and runs the strict closed-answer
probe from scripts/evaluate_c1_followup.py without printing model content or
potentially private reasoning.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path
import subprocess
import sys
import time
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import evaluate_c1_followup as c1_probe  # noqa: E402

BASELINE_FIXTURE = "tests/fixtures/c10/follow_up_context_baseline_90ef6816.json"
CANDIDATE_FIXTURE = c1_probe.FIXTURE
DEEP_RESEARCH_FIXTURE = "tests/fixtures/c10/deep_research_stage_comparison.json"
BASELINE_REVISION = c1_probe.BASELINE
CANDIDATE_REVISION = "b063572ec1294e51ea96c841d51862825e2b422c"
U2063 = "\u2063"
UNTRUSTED_RAW = "<<<UNTRUSTED_SOURCE_DATA>>>"
UNTRUSTED_ESCAPED = "&lt;&lt;&lt;UNTRUSTED_SOURCE_DATA&gt;&gt;&gt;"
SERVER_INJECTED_OPEN = "<Server Injected"
PROMPT_SAFETY_POLICY_MARKER = "Prompt-safety policy"
DEFAULT_TIMEOUT_SECONDS = 120.0
STRICT_PROBE_SAMPLING = {"temperature": 0, "seed": 42, "max_tokens": 512}
REPORTED_TOKEN_COUNTS = ("prompt_tokens", "completion_tokens", "total_tokens")
FINISH_REASONS = ("stop", "length", "tool_calls", "content_filter", "function_call")


def _content_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(parts)
    if content is None:
        return ""
    return str(content)


def _canonical_bytes(messages: list[dict]) -> bytes:
    return json.dumps(messages, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _payload_metrics(messages: list[dict], *, authored_question: str | None = None) -> dict:
    payload_bytes = _canonical_bytes(messages)
    texts = [_content_text(message.get("content")) for message in messages]
    roles = [str(message.get("role") or "") for message in messages]
    u2063_count = sum(text.count(U2063) for text in texts)
    server_injected_openings = sum(text.count(SERVER_INJECTED_OPEN) for text in texts)
    untrusted_raw_count = sum(text.count(UNTRUSTED_RAW) for text in texts)
    untrusted_escaped_count = sum(text.count(UNTRUSTED_ESCAPED) for text in texts)
    system_texts = [
        text for message, text in zip(messages, texts) if message.get("role") == "system"
    ]
    user_indices = [
        index for index, message in enumerate(messages) if message.get("role") == "user"
    ]
    latest_user_starts = None
    if authored_question is not None:
        if user_indices:
            latest_user_text = texts[user_indices[-1]]
            latest_user_starts = (
                latest_user_text == authored_question
                or latest_user_text.startswith(authored_question + "\n")
            )
        else:
            latest_user_starts = False
    metrics = {
        "message_count": len(messages),
        "roles": roles,
        "has_system_message": "system" in roles,
        "server_context_count": roles.count("server_context"),
        "u2063_count": u2063_count,
        "has_u2063": u2063_count > 0,
        "server_injected_openings": server_injected_openings,
        "untrusted_source_markers": untrusted_raw_count + untrusted_escaped_count,
        "untrusted_source_markers_raw": untrusted_raw_count,
        "untrusted_source_markers_escaped": untrusted_escaped_count,
        "has_system_prompt_safety_policy": any(
            PROMPT_SAFETY_POLICY_MARKER in text for text in system_texts
        ),
        "trailing_role": roles[-1] if roles else None,
        "utf8_bytes": len(payload_bytes),
        "sha256": hashlib.sha256(payload_bytes).hexdigest(),
    }
    if latest_user_starts is not None:
        metrics["latest_user_starts_with_authored_question"] = latest_user_starts
    return metrics


def _load_json(relative_path: str) -> dict:
    return json.loads((ROOT / relative_path).read_text(encoding="utf-8"))


def build_offline_report() -> dict:
    baseline = _load_json(BASELINE_FIXTURE)
    candidate = _load_json(CANDIDATE_FIXTURE)
    deep_research = _load_json(DEEP_RESEARCH_FIXTURE)

    baseline_metrics = _payload_metrics(
        baseline["provider_messages"], authored_question=c1_probe.QUESTION
    )
    candidate_metrics = _payload_metrics(
        candidate["provider_messages"], authored_question=c1_probe.QUESTION
    )

    dr_stages = []
    for stage in deep_research["stages"]:
        assembled = stage["assembled_messages"]
        provider = stage["provider_messages"]
        provider_metrics = _payload_metrics(provider)
        assembled_roles = [str(m.get("role") or "") for m in assembled]
        dr_stages.append({
            "stage": stage["stage"],
            "builder": stage["builder"],
            "assembled_roles": assembled_roles,
            "assembled_server_context_count": assembled_roles.count("server_context"),
            "provider_roles": provider_metrics["roles"],
            "has_system_message": provider_metrics["has_system_message"],
            "u2063_count": provider_metrics["u2063_count"],
            "has_u2063": provider_metrics["has_u2063"],
            "server_injected_openings": provider_metrics["server_injected_openings"],
            "untrusted_source_markers": provider_metrics["untrusted_source_markers"],
            "untrusted_source_markers_raw": provider_metrics["untrusted_source_markers_raw"],
            "untrusted_source_markers_escaped": provider_metrics["untrusted_source_markers_escaped"],
            "objective_placement": stage["objective_placement"],
            "utf8_bytes": provider_metrics["utf8_bytes"],
            "sha256": provider_metrics["sha256"],
        })

    extract_stage = next(s for s in dr_stages if s["stage"] == "extract")
    return {
        "mode": "offline",
        "live_probe_executed": False,
        "chat_followup": {
            "authored_question": c1_probe.QUESTION,
            "baseline": {
                "fixture": BASELINE_FIXTURE,
                "pinned_revision": BASELINE_REVISION,
                **baseline_metrics,
            },
            "candidate": {
                "fixture": CANDIDATE_FIXTURE,
                "pinned_revision": CANDIDATE_REVISION,
                **candidate_metrics,
            },
            "delta": {
                "message_count": candidate_metrics["message_count"] - baseline_metrics["message_count"],
                "u2063_count": candidate_metrics["u2063_count"] - baseline_metrics["u2063_count"],
                "server_injected_openings": (
                    candidate_metrics["server_injected_openings"]
                    - baseline_metrics["server_injected_openings"]
                ),
                "utf8_bytes": candidate_metrics["utf8_bytes"] - baseline_metrics["utf8_bytes"],
            },
        },
        "deep_research_vs_chat": {
            "fixture": DEEP_RESEARCH_FIXTURE,
            "provenance": deep_research["provenance"],
            "question": deep_research["question"],
            "stages": dr_stages,
            "contrast": {
                "chat_has_system_message": candidate_metrics["has_system_message"],
                "dr_any_system_message": any(s["has_system_message"] for s in dr_stages),
                "chat_assembled_server_context_count": sum(
                    1 for m in candidate["assembled_messages"] if m.get("role") == "server_context"
                ),
                "dr_extract_assembled_server_context_count": extract_stage["assembled_server_context_count"],
                "chat_u2063_count": candidate_metrics["u2063_count"],
                "dr_total_u2063_count": sum(s["u2063_count"] for s in dr_stages),
                "chat_server_injected_openings": candidate_metrics["server_injected_openings"],
                "dr_extract_server_injected_openings": extract_stage["server_injected_openings"],
                "dr_extract_untrusted_source_markers": extract_stage["untrusted_source_markers"],
                "chat_latest_user_starts_with_question": candidate_metrics[
                    "latest_user_starts_with_authored_question"
                ],
                "dr_stages_starting_with_question": [
                    s["stage"] for s in dr_stages
                    if s["objective_placement"]["provider_message_starts_with_question"]
                ],
            },
        },
    }


def _git_status_info() -> dict:
    try:
        revision = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
        ).strip()
        status = subprocess.check_output(
            ["git", "status", "--porcelain"], cwd=ROOT, text=True
        )
        return {"revision": revision, "dirty": bool(status.strip())}
    except Exception:
        return {"revision": "unknown", "dirty": None}


def _redact_url(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{host}:{parsed.port}" if parsed.port is not None else host
    return urllib.parse.urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _is_local_probe_url(url: str) -> bool:
    try:
        parsed = urllib.parse.urlsplit(url)
        return (
            parsed.scheme == "http"
            and parsed.port is not None
            and parsed.netloc == f"127.0.0.1:{parsed.port}"
            and parsed.port > 0
            and parsed.path == "/v1/chat/completions"
            and url == parsed.geturl()
            and not (parsed.query or parsed.fragment)
        )
    except ValueError:
        return False


def run_live_strict_probe(
    url: str, model: str, *, timeout: float = DEFAULT_TIMEOUT_SECONDS, local_only: bool = False
) -> dict:
    """Run the opt-in strict closed-answer probe without printing raw model text."""
    urlopen = urllib.request.urlopen
    if local_only:
        if not _is_local_probe_url(url):
            raise ValueError("Expected a direct IPv4 loopback chat completion URL")
        urlopen = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect()).open
    baseline = _load_json(BASELINE_FIXTURE)
    candidate = _load_json(CANDIDATE_FIXTURE)
    results = []
    for name, fixture in (("baseline", baseline), ("candidate", candidate)):
        messages = c1_probe.strict_fixture_messages(fixture["provider_messages"])
        messages = [messages[0], *c1_probe.HISTORY, *messages[1:]]
        body = json.dumps({
            "model": model,
            "messages": messages,
            **STRICT_PROBE_SAMPLING,
        }).encode("utf-8")
        request = urllib.request.Request(
            url, data=body, headers={"Content-Type": "application/json"}
        )
        start = time.monotonic()
        with urlopen(request, timeout=timeout) as response:
            result = json.load(response)
        elapsed = round(time.monotonic() - start, 2)
        choice = result["choices"][0]
        finish_reason = choice.get("finish_reason")
        content = choice.get("message", {}).get("content") or ""
        usage = result.get("usage")
        if isinstance(usage, dict):
            usage = {
                key: usage[key] for key in REPORTED_TOKEN_COUNTS
                if type(usage.get(key)) is int and usage[key] >= 0
            }
        else:
            usage = None
        results.append({
            "case": name,
            "roles": [m["role"] for m in messages],
            "has_u2063": any(U2063 in _content_text(m.get("content")) for m in messages),
            "correct_choice": c1_probe.strict_answer_is_correct(finish_reason, content),
            "finish_reason": finish_reason if finish_reason in FINISH_REASONS else "unreported_or_other",
            "usage": usage,
            "message_sha256": hashlib.sha256(_canonical_bytes(messages)).hexdigest(),
            "seconds": elapsed,
        })
    return {
        "mode": "live_strict_probe",
        "live_probe_executed": True,
        "model": model,
        "url": _redact_url(url),
        **_git_status_info(),
        "strict_probe": results,
        "request_parameters": {**STRICT_PROBE_SAMPLING, "timeout_seconds": timeout},
        "offline_summary": build_offline_report(),
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Run deterministic offline fixture comparisons only (default when no --url/--model).",
    )
    parser.add_argument(
        "--url",
        default=None,
        help="Opt-in OpenAI-compatible chat completions URL (requires --model).",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Served model identifier for opt-in live probe (requires --url).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="HTTP timeout in seconds for opt-in live probe (default: 120).",
    )
    parser.add_argument(
        "--local-only",
        action="store_true",
        help="Require a direct IPv4 loopback chat completions URL, with proxies and redirects disabled.",
    )
    args = parser.parse_args(argv)
    if args.offline and (args.url is not None or args.model is not None):
        parser.error("--offline cannot be combined with --url or --model")
    if (args.url is not None or args.model is not None) and not (args.url and args.model):
        parser.error("--url and --model must both be non-empty and supplied together")
    if args.local_only and (not args.url or not _is_local_probe_url(args.url)):
        parser.error("--local-only requires http://127.0.0.1:<port>/v1/chat/completions")
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("--timeout must be a finite positive number")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.url and args.model:
        report = run_live_strict_probe(
            args.url, args.model, timeout=args.timeout, local_only=args.local_only
        )
    else:
        report = build_offline_report()
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

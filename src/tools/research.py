"""Research-domain tool implementations.

Extracted from tool_implementations.py as part of slice 1 (#4082/#4071).
Holds the manage_research (library CRUD) and trigger_research (live job)
tools.
``src.tool_implementations`` re-exports these for backward compatibility.
``_internal_headers`` and ``_INTERNAL_BASE`` still live in
tool_implementations.py and are pulled back function-locally where needed.
"""
import re
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from src.constants import DEEP_RESEARCH_DIR
from src.tools._common import _parse_tool_args


# Sources listed under a report read
_READ_MAX_SOURCES = 30
_READ_MAX_OUTPUT_CHARS = 16000
_LIBRARY_MAX_ITEMS = 50
# Quick-research round cap for jobs started from a chat. Their time budget
# comes from research_run_timeout_seconds (research_handler.default_max_time).
_CHAT_RESEARCH_MAX_ROUNDS = 2
_START_TIMEOUT_SECONDS = 30
_MAX_ERROR_CHARS = 200


def _dispatcher_owner(owner: Optional[str]) -> str:
    return str(owner or "").strip().casefold()


def _admitted_research_account(owner: Optional[str]) -> Optional[str]:
    """Return the account id this call may read, or None to fail closed.

    The dispatcher already holds the admission. This function must not take
    the account lifecycle lock: rename holds that lock while it waits for
    the admission to drain.
    """
    from src.agent_runtime.authority import active_request_authority
    from src.owner_identity import auth_disabled, normalize_owner
    from src.research_jobs import _valid_account_id

    authority = active_request_authority()
    if authority is None or _dispatcher_owner(owner) != authority.owner:
        return None
    if auth_disabled():
        if normalize_owner(authority.owner) is not None:
            return None
        return ""
    if not authority.owner_is_current():
        return None
    try:
        from core.auth import get_auth_manager
        account_id = get_auth_manager().signed_in_account_id(
            authority.owner, authority.owner_created)
    except Exception:
        return None
    if not _valid_account_id(account_id):
        return None
    return account_id


def _report_visible(document: object, account_id: str) -> bool:
    """The report JSON field is ``research_account_id``. The file's username is not identity.

    ``None`` is only the missing-key signal. A present key whose value is JSON
    null fails closed in both auth modes.
    """
    from src.research_jobs import RESEARCH_ACCOUNT_ID, research_identity_matches

    if not isinstance(document, dict):
        return False
    if RESEARCH_ACCOUNT_ID not in document:
        return research_identity_matches(document.get("owner"), None, account_id)
    stored = document[RESEARCH_ACCOUNT_ID]
    if stored is None:
        return False
    return research_identity_matches(document.get("owner"), stored, account_id)


async def do_manage_research(content: str, owner: Optional[str] = None) -> Dict:
    """List or read saved deep-research results for the admitted account.

    Args (JSON): {"action": "list|read|delete", "id": "<id>", "search": "..."}.
    An owner inside those arguments is ignored. Delete is refused.
    Research is stored as data/deep_research/<id>.json (query, summary, sources)."""
    import json as _json
    from pathlib import Path as _Path
    try:
        args = _parse_tool_args(content) if content.strip().startswith("{") else {}
    except ValueError:
        args = {}
    if not isinstance(args, dict):
        args = {}
    action = (args.get("action") or "list").lower()
    rid = (args.get("id") or args.get("session_id") or args.get("research_id") or "").strip()
    data_dir = _Path(DEEP_RESEARCH_DIR)

    # SECURITY: the research id is interpolated straight into a filesystem
    # path (data/deep_research/<rid>.json). Without this gate an
    # agent-supplied id like "../settings" escapes the research directory.
    # Allow only a bare token (research session ids are hex/uuid/slug).
    if action == "delete":
        return {"error": "Research delete is not available.", "exit_code": 1}

    if rid and not re.fullmatch(r"[A-Za-z0-9_-]+", rid):
        return {"error": "Invalid research id."}

    account_id = _admitted_research_account(owner)
    if account_id is None:
        return {"error": "Research is not available for this account.", "exit_code": 1}

    def _load(p):
        try:
            return _json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return None

    if action in ("read", "open", "view", "get"):
        if not rid:
            return {"error": "Provide the research id (from action='list')."}
        p = data_dir / f"{rid}.json"
        if not p.exists():
            return {"error": f"Research '{rid}' not found."}
        d = _load(p)
        if not _report_visible(d, account_id):
            return {"error": f"Research '{rid}' not found."}
        summary = d.get("result") or d.get("raw_report") or d.get("summary") or d.get("report") or "(no report body)"
        srcs = d.get("sources", []) or []
        out = f"# {d.get('query', '(untitled)')}\n\n{summary}"
        if srcs:
            out += "\n\nSources:\n" + "\n".join(
                f"- {s.get('title') or s.get('url', '')}: {s.get('url', '')}" for s in srcs[:_READ_MAX_SOURCES]
            )
        return {"output": out[:_READ_MAX_OUTPUT_CHARS], "exit_code": 0}

    # default: list — clickable [query](#research-<id>) rows, most-recent first
    search = (args.get("search") or "").lower()
    items = []
    if data_dir.exists():
        for p in data_dir.glob("*.json"):
            d = _load(p)
            if not _report_visible(d, account_id):
                continue
            q = d.get("query", "")
            if search and search not in q.lower():
                continue
            items.append((d.get("completed_at", 0) or 0, p.stem, q, len(d.get("sources", []) or [])))
    items.sort(reverse=True)
    if not items:
        return {"output": "No research found in the library." + (f" (search: {search})" if search else ""), "exit_code": 0}
    # Keep the UI anchor and the API read identifier distinct. The anchor has
    # the `research-` UI prefix, while action=read expects the underlying file
    # stem. Exposing the exact id prevents agents from guessing or retrying
    # alternate spellings after a list call.
    def _completed_label(value):
        try:
            return datetime.fromtimestamp(float(value), timezone.utc).isoformat().replace('+00:00', 'Z')
        except (TypeError, ValueError, OSError):
            return 'completion time unavailable'

    rows = "\n".join(
        f"- [{q or '(untitled)'}](#research-{sid}) — id: {sid} — completed {_completed_label(completed)} — {n} sources"
        for completed, sid, q, n in items[:_LIBRARY_MAX_ITEMS]
    )
    return {"output": f"Research library ({len(items)} item{'s' if len(items) != 1 else ''}):\n{rows}", "exit_code": 0}


async def do_trigger_research(content: str, owner: Optional[str] = None, *, chat_session_id: Optional[str] = None) -> Dict:
    """Start a live deep-research job that appears in the Deep Research
    sidebar. Hits /api/research/start (the same path the sidebar's
    'Research' button uses) so the session is discoverable + streamable
    there, rather than creating a scheduled task that never surfaces."""
    import httpx
    from src.tool_implementations import _internal_headers, _INTERNAL_BASE  # shared constants, still live in the facade
    try:
        args = _parse_tool_args(content)
    except ValueError:
        return {"error": "Invalid JSON arguments", "exit_code": 1}
    topic = args.get("topic", "") or args.get("query", "")
    if not topic:
        return {"error": "topic (or query) is required", "exit_code": 1}
    account_id = _admitted_research_account(owner)
    if account_id is None:
        return {"error": "Research is not available for this account.", "exit_code": 1}
    headers = _internal_headers(owner)
    if account_id:
        from src.agent_runtime.authority import active_request_authority
        from src.research_jobs import RESEARCH_OWNER_CREATED_HEADER

        created = getattr(active_request_authority(), "owner_created", None)
        if isinstance(created, bool) or not isinstance(created, (int, float)):
            return {"error": "Research is not available for this account.", "exit_code": 1}
        headers[RESEARCH_OWNER_CREATED_HEADER] = repr(float(created))
    payload: Dict[str, Any] = {"query": topic}
    if chat_session_id:
        # The dispatcher supplies the origin, never model-authored arguments.
        payload.update(origin_chat_id=chat_session_id, max_rounds=_CHAT_RESEARCH_MAX_ROUNDS)
    # Optional knobs the research panel supports.
    if args.get("max_rounds") is not None:
        try: payload["max_rounds"] = int(args["max_rounds"])
        except (ValueError, TypeError): pass
    if args.get("max_time") is not None:
        try: payload["max_time"] = int(args["max_time"])
        except (ValueError, TypeError): pass
    if args.get("category"):
        payload["category"] = args["category"]
    if args.get("search_provider"):
        payload["search_provider"] = args["search_provider"]
    try:
        async with httpx.AsyncClient(timeout=_START_TIMEOUT_SECONDS) as client:
            resp = await client.post(f"{_INTERNAL_BASE}/api/research/start",
                                     json=payload, headers=headers)
        if resp.status_code >= 400:
            return {
                "error": f"research/start returned HTTP {resp.status_code}: {resp.text[:_MAX_ERROR_CHARS]}",
                "exit_code": 1,
                "untrusted_content": True,
            }
        data = resp.json()
        sid = data.get("session_id", "?")
        return {
            "output": (
                f"Deep research started: [{topic}](#research-{sid}). "
                "Click to open the Deep Research sidebar and watch progress / read the report."
            ),
            "session_id": sid,
            "anchor": f"[{topic}](#research-{sid})",
            # UI hint so the frontend can open/refresh the research panel.
            "ui_event": "research_started",
            "research_session_id": sid,
            "exit_code": 0,
        }
    except Exception as e:
        return {"error": str(e), "exit_code": 1}

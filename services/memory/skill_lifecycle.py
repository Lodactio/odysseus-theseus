"""Bounded automatic review queue for user-owned procedural memory."""
import time


# Automatic re-audits: batch size, and retry delay after a failed repair
# (weekly) or a transient result (daily).
_AUDIT_CANDIDATE_LIMIT = 8
_FAILED_AUDIT_RETRY_SECONDS = 7 * 86400
_TRANSIENT_AUDIT_RETRY_SECONDS = 86400

# Skill lifecycle states (the stored skill record's "status"; read by
# services.memory.skills, services.skills.*, src.tools.system and src.agent_loop)
SKILL_STATUS_DRAFT = "draft"
SKILL_STATUS_PUBLISHED = "published"
SKILL_STATUS_BINNED = "binned"
SKILL_STATUSES = frozenset({SKILL_STATUS_DRAFT, SKILL_STATUS_PUBLISHED, SKILL_STATUS_BINNED})


def automatic_audit_candidates(skills, limit=_AUDIT_CANDIDATE_LIMIT, now=None):
    """Retry transient checks daily and failed repairs weekly, oldest first."""
    now = time.time() if now is None else now
    pending = []
    for skill in skills:
        if not skill.get("name") or skill.get("source") == "builtin" or skill.get("status") == SKILL_STATUS_BINNED:
            continue
        verdict = skill.get("audit_verdict")
        if verdict in {"pass", "skipped"}:
            continue
        checked = float(skill.get("audited_at") or 0)
        delay = _FAILED_AUDIT_RETRY_SECONDS if verdict in {"fail", "needs_work"} else _TRANSIENT_AUDIT_RETRY_SECONDS
        if not verdict or now - checked >= delay:
            pending.append(skill)
    pending.sort(key=lambda skill: float(skill.get("audited_at") or 0))
    return pending[:max(1, limit)]

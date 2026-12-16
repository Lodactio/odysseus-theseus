# B1 — Native agent round and output budget consolidation

Status: implementation candidate, not qualified for merge.

Base: `fbd99c767f3b399a50684e63dfacc174eaa7b8b0`. The original Phase 0 report and budget-policy patch used upstream main, 499 commits behind the fork's starting revision. This candidate is adapted from the earlier patch by matching the current source, not by replaying its old diff or test claims.

## Findings

| Location | Existing values | Verdict | Owner |
|---|---|---|---|
| Settings defaults and agent tools facade | 20 | FIX: independently maintained default | Agent runtime |
| Settings API clamp and chat request parsing/effective selection | 1, 200 | FIX / CONTRACT: shared configurable round range | Agent runtime |
| Interactive TUI ceiling | 20 | NAME: distinct policy even though its value equals the ordinary default | Agent runtime |
| Unattended native output parsing and effective selection | 256, 32768 | FIX / CONTRACT: shared request budget | Agent runtime |

The new dependency-free module is `src/agent_runtime/budgets.py`. The existing runtime package initializer is docstring-only. Legacy round-cap names and the route's lazy import are retained; control flow, wire values, settings keys and frontend files are unchanged. No unrelated literal cleanup.

## Verification

- Exact-match source transformations against the current fork: each substitution matched once.
- Added characterization tests in `tests/test_theseus_agent_budget_policy.py` for configured, unattended, interactive and workspace behavior and the legacy default export.
- Full source checkout, application imports, pytest, frontend and integration smoke: **not run** in this environment. Git remote access failed DNS resolution; the GitHub API is available. The original main-based test results are not current fork evidence.
- Before merge, reproduce the actual fork baseline, run the new tests plus existing settings, native and agent-round regression coverage, run the full parity suite, and compare failures and representative SSE behavior against the same base.

Remaining: provider fallback and timeout policy, broader Magic Begone inventory, then architectural consolidation and the harness boundary. Do not infer phase completion from this slice.

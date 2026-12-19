# Theseus progress

## 2026-12-15 — Project initialization

- Root AGENTS.md established in commit `1293c7faad2e5db58adabeffd1c2ff67a1e656c8`.
- Fork-specific documentation structure initialized.
- High-level execution plan recorded.
- Phase 0 evidence and any existing implementation work have not yet been reconciled into this repository record.

See [EXECUTION_PLAN.md](EXECUTION_PLAN.md) for the milestone roadmap. Current phase completion is not asserted here until reconciled against repository and validation evidence.

## 2026-12-15 — KASE and baseline reconciliation

- Installed all eight original KASE v1.0 skills under `.agents/skills/`; verified remote Git blob hashes against the original ZIP. Companion documents retained in [kase/](kase/). Runtime discovery in Codex is not yet exercised.
- Retained the original reconnaissance and resolved environment as [historical validation evidence](validation/upstream-main-9d0d372/RECONNAISSANCE.md).
- Actual fork base is `0c0309a147b96bdae32bd158464147be22be5c75`, 499 commits ahead of the previously audited upstream main. Phase 0 baseline qualification is open; source access through the GitHub API works but the local Git network query failed DNS resolution.
- Phase 1 initial scope: centralize native round and output budgets. Source inspection confirms duplicated policy values remain on the fork. The prior patch was prepared against the old baseline; adapt its bounded changes to the actual fork and keep them separate until validated.
- Later phases remain pending. No runtime tests or parity checks on the current fork are claimed in this entry.

### B1 candidate *(historical — superseded)*

[Draft PR #1](https://github.com/Lodactio/odysseus-theseus/pull/1), commit `820cafd2af9e5ed59382f5fa3a3464c0baa84b61`, contains the native round and output budget consolidation adapted to the actual fork. *(Superseded: merged into `dev` on 2026-12-16 as PR #1; see the entry below.)*

## 2026-12-16 — Magic Begone MB1–MB14 executed

- Branch `claude/project-thread-1kn4cy`: tuning values in about 190 backend files are named constants at the top of their file or imported from one shared owner; shared status vocabularies have one owner per store; a tool-name agreement test guards tool-name strings. Log: [PLAN.md](validation/phase-1-magic-begone/PLAN.md).
- Behavior preserved: an AST checker reports every changed file identical after inlining the new constants (one recorded int-to-float SQLite timeout); full test suite matches the baseline failure set in this environment.
- Findings by category (duplicated definitions, implicit contracts, buried configuration, inconsistent values, latent bugs): [FINDINGS.md](validation/phase-1-magic-begone/FINDINGS.md). None fixed yet; fixes change behavior and await the owner's decision.

## 2026-12-16 — Frontend responsibility audit

- Read-only audit of logic the static frontend performs that belongs in the backend or a shared contract: [research/2026-12-16-frontend-responsibility-audit.md](research/2026-12-16-frontend-responsibility-audit.md). About 32 findings, ranked in five tiers; the top items were spot-checked against source.
- Notable gaps confirmed in source: privileges enforced only in the UI (skills, document and memory routes), incoming email HTML sanitized only client-side, repeating note reminders advanced only by an open browser tab, and a 1:1 vs 4:5 "instagram" crop disagreement between JS and Python.
- Added as ordered planned work (H1–H5) in [EXECUTION_PLAN.md](EXECUTION_PLAN.md#planned-work-frontend-responsibility-handoff). No code changed; no item is implemented yet.

## 2026-12-16 — Magic Begone baseline inventory

- Audit-only inventory of the backend Python at `a4b92894dbdb516a2c84cb97a64c2e4883a10204`: [phase-1-magic-begone/INVENTORY.md](validation/phase-1-magic-begone/INVENTORY.md), reproducible with the read-only scanner beside it. Tests, frontend, scripts and vendored code are out of scope.
- Highest-priority findings: two `LLMConfig` classes with conflicting defaults, duplicated default/fallback values, inconsistent truthy-flag parsing, and provider timeouts outside `LLMConfig`.
- No application source changed. No tests run; Phase 0 parity qualification remains open.

## 2026-12-16 — Initial consolidation, settings, and Cindy batch 1

- [PR #1](https://github.com/Lodactio/odysseus-theseus/pull/1): Phase 1 / B1 native agent round and output budget consolidation.
- [PR #3](https://github.com/Lodactio/odysseus-theseus/pull/3): Magic Begone naming, shared vocabularies, and identified bug fixes.
- [PR #4](https://github.com/Lodactio/odysseus-theseus/pull/4): SillyTavern settings, connections, tokens, and defaults research.
- [PR #5](https://github.com/Lodactio/odysseus-theseus/pull/5)–[PR #6](https://github.com/Lodactio/odysseus-theseus/pull/6): model-dependent limits, reasoning reserve, timeouts, and context window defaults moved into settings.
- [PR #7](https://github.com/Lodactio/odysseus-theseus/pull/7)–[PR #8](https://github.com/Lodactio/odysseus-theseus/pull/8): Cindy harness study and quick wins (safer retries, MCP calls, approvals, compaction).
- [PR #9](https://github.com/Lodactio/odysseus-theseus/pull/9): README reorganized with a table of contents and Differences from upstream section.
- [PR #10](https://github.com/Lodactio/odysseus-theseus/pull/10): Cindy ranked items batch 1 — harness contract, durable runs (`src/agent_runs.py`), model failover (`src/llm_failover.py`), and tool output paging (`src/tool_output_store.py`).

## 2026-12-19 — Cindy batch 2, KASE 1.1, and research

- [PR #11](https://github.com/Lodactio/odysseus-theseus/pull/11): Cindy ranked items batch 2 — harness handoff, capability layers, workspace savepoints (`src/agent_runtime/savepoints.py`), migration ledger (`core/migrations.py`), and KASE 1.1 updates.
- [PR #12](https://github.com/Lodactio/odysseus-theseus/pull/12), [PR #14](https://github.com/Lodactio/odysseus-theseus/pull/14), [PR #15](https://github.com/Lodactio/odysseus-theseus/pull/15), and [PR #24](https://github.com/Lodactio/odysseus-theseus/pull/24): research on mature open-source references for built-in apps, roleplay systems and reusable harness engineering, KoboldCpp, and notebook OSS projects.

## 2026-12-19 — Built-in apps batches 1–6d and follow-up

- [PR #13](https://github.com/Lodactio/odysseus-theseus/pull/13): batch 1 correctness fixes (mail, documents, notes, tasks, webhooks).
- [PR #16](https://github.com/Lodactio/odysseus-theseus/pull/16): batch 2 time zones for events, scheduled tasks, and note reminders (including server-side recurrence for note reminders).
- [PR #17](https://github.com/Lodactio/odysseus-theseus/pull/17): batch 3 stop saves clobbering each other.
- [PR #18](https://github.com/Lodactio/odysseus-theseus/pull/18): batch 4 mature libraries replacing hand-rolled formats.
- [PR #19](https://github.com/Lodactio/odysseus-theseus/pull/19): batch 5 app limits moved into settings and hidden mail content stripped.
- [PR #20](https://github.com/Lodactio/odysseus-theseus/pull/20): batch 6a note FTS/trash, task retries, combined triage, and mail threads.
- [PR #21](https://github.com/Lodactio/odysseus-theseus/pull/21)–[PR #23](https://github.com/Lodactio/odysseus-theseus/pull/23): batches 6b–6d shared IMAP layer (`src/email_imap.py`, `src/email_imap_search.py`), all mail command sites migrated, and incremental mail sync with part fetches.
- [PR #25](https://github.com/Lodactio/odysseus-theseus/pull/25): agent email tools enforce the web app's private-address rule.
- [PR #26](https://github.com/Lodactio/odysseus-theseus/pull/26): follow-up covering outgoing webhook signing/retries/delivery logs (`src/webhook_signing.py`, `src/webhook_manager.py`), anchor/section note edits, contacts autocomplete, two-way calendar alarms (`src/calendar_alarms.py`), mail fixes, and repeat-from-completion notes.

## 2026-12-19 — UI design language guide & modern web standards modernization

- Merged [PR #28](https://github.com/Lodactio/odysseus-theseus/pull/28) (commit `d704b94`) onto `dev`.
- Added source-verified UI design language documentation under [ui/](ui/README.md) (6 documents) and path-scoped guardrails in [rules/ui-design-language.md](rules/ui-design-language.md).
- Implemented the 3-tier modern web standards pass evaluated in [research/2026-12-19-modern-web-standards-evaluation.md](research/2026-12-19-modern-web-standards-evaluation.md):
  - Modern Web Guidance `legacy-scan` findings dropped from `411 → 30` (`−92.7%`) in `static/` and `63 → 7` (`−88.9%`) in `frontend/src/` (all 7 remaining in `frontend/src/` are imported `isImeEvent(e)` calls).
  - Added and published shared platform helpers `frontend/src/shared/platform/ime.js` and `frontend/src/shared/platform/sanitize.js`; precached in `static/sw.js` (`odysseus-v1205-pr40-editor-precache`).
  - Re-baselined `tests/css_snapshot/baseline.json` (`digest 8719a81307abb2b7`) after confirming all 10 moved elements match intended `color-scheme`, `contrast-color()`, and `field-sizing` changes (`test_css_computed_style_snapshot.py` `18/18` passed).
- Follow-up docs reconciliation merged in [PR #29](https://github.com/Lodactio/odysseus-theseus/pull/29) (commit `fb2a05b`).
- Scope note: Phase 0 backend parity qualification and multi-harness architecture phases remain governed by [EXECUTION_PLAN.md](EXECUTION_PLAN.md).

## 2026-12-19 — Shared reminder service (calendar and email reminders without notes)

- Merged [PR #27](https://github.com/Lodactio/odysseus-theseus/pull/27) (commit `a3d3b7e`) onto `dev` (39 files changed, +2204 / −822, with 11 tests in `tests/test_shared_reminders.py`).
- Added shared reminder service under `src/reminders/` (`delivery.py`, `receipts.py`, `scheduler.py`), event-owned `src/calendar_reminders.py`, message-owned `src/email_reply_reminders.py`, and routes in `routes/reminder_routes.py` (`GET /api/reminders/upcoming`, `POST /api/reminders/test`) and `routes/email/email_reminder_routes.py` (`GET`/`POST /api/email/reminders`, `DELETE /api/email/reminders/{id}`, `POST /api/email/task-from-message`).
- Added DB tables `reminder_deliveries` and `email_reply_reminders` in `core/database.py` and startup migration `_migrate_calendar_reminder_notes()` moving app-generated calendar reminder notes onto `calendar_events.reminder_minutes` while preserving hand-edited notes.
- Removed `_event_pings_loop` and `action_ping_events`; notes retain `action_ping_notes`, and `routes/note/note_routes.py` re-exports `dispatch_reminder` from `src/reminders/delivery.py`.
- Added 5 settings (`reminder_scan_interval_seconds`, `reminder_receipt_retention_days`, `reminder_claim_timeout_seconds`, `reminder_synthesis_max_tokens`, `reminder_request_timeout_seconds`) and bumped `static/sw.js` `CACHE_NAME` to `odysseus-v1206-pr40-editor-precache`.

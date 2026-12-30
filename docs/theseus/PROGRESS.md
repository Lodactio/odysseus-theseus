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

## 2026-12-19 — UI design language, docs reconciliation, and research

Verified from `git log` and merged pull requests on `dev` through `e8f0bc964807f7d6ceea473c93ec4496b30bdda3`. This documentation pass did not re-run each pull request's original runtime suite.

- [PR #28](https://github.com/Lodactio/odysseus-theseus/pull/28) (merge `d704b945`): UI design language guide and modern web standards pass. Follow-up maintainer reconciliation: [PR #29](https://github.com/Lodactio/odysseus-theseus/pull/29) (merge `fb2a05be`).
- [PR #30](https://github.com/Lodactio/odysseus-theseus/pull/30) (merge `efeee73b`): maintainer docs and specs reconciled after the shared reminder service.
- [PR #31](https://github.com/Lodactio/odysseus-theseus/pull/31) (merge `c2d2797e`): research on communication and collaboration platforms.
- [PR #32](https://github.com/Lodactio/odysseus-theseus/pull/32) (merge `eb5c111e`): public Odysseus fork inventory and independent engineering findings.

## 2026-12-20 — SearXNG port, prompt architecture, and prompt migrations

- [PR #33](https://github.com/Lodactio/odysseus-theseus/pull/33) (merge `1856a09c`): bundled SearXNG default host/native port moved from `8080` to `7012`. User-facing notes are in the root README differences section.
- [PR #34](https://github.com/Lodactio/odysseus-theseus/pull/34) (merge `c8317da4`): [ADR 0003](decisions/0003-prompt-architecture.md) prompt architecture.
- [PR #35](https://github.com/Lodactio/odysseus-theseus/pull/35) (merge `c2a99d85`): ADR 0003 implemented and Email prompts migrated. [PROMPT_PILOT.md](PROMPT_PILOT.md) still says other domains retain their existing builders; later PRs in this section migrated additional domains. Treat that sentence as stale until a dedicated prompt-doc reconciliation.
- [PR #36](https://github.com/Lodactio/odysseus-theseus/pull/36) (merge `270b5dfd`) and [PR #37](https://github.com/Lodactio/odysseus-theseus/pull/37) (merge `4124f432`): Photo Editor server prompts migrated; scoped editor guards moved to the server.
- [PR #38](https://github.com/Lodactio/odysseus-theseus/pull/38) (merge `62217966`): Agent Loop migration started with base prompts and shared Bash guidance. Inventory: [research/2026-12-20-agent-prompts.md](research/2026-12-20-agent-prompts.md).
- [PR #39](https://github.com/Lodactio/odysseus-theseus/pull/39) through [PR #44](https://github.com/Lodactio/odysseus-theseus/pull/44): workspace, runtime, web/research, document, notes/calendar/task, and memory/skills/teacher prompt alignment. User-facing prompt differences are listed in the root README.

## 2026-12-21 — Documentation refactor plan

- [PR #46](https://github.com/Lodactio/odysseus-theseus/pull/46) (merge `e8f0bc964807f7d6ceea473c93ec4496b30bdda3`): added [DOCUMENTATION_REFACTOR_PLAN.md](DOCUMENTATION_REFACTOR_PLAN.md).
- [PR #47](https://github.com/Lodactio/odysseus-theseus/pull/47) (merge `2dd69b87`): Stage 1 documentation inventory under [documentation-inventory/](documentation-inventory/).
- [PR #48](https://github.com/Lodactio/odysseus-theseus/pull/48) (merge `9ad60541`): Stage 2 documentation entry points, including `docs/README.md` and provenance labels on inherited root plans.
- [PR #49](https://github.com/Lodactio/odysseus-theseus/pull/49) (merge `3d3e6680`): Stage 3 archives those inherited plans to [docs/archive/upstream/plans/](../archive/upstream/plans/README.md). The tools-hardening plan remains unadopted upstream history; current standing is in [ODYSSEUS_TOOL_HARDENING_RECONCILIATION.md](../archive/upstream/plans/ODYSSEUS_TOOL_HARDENING_RECONCILIATION.md).
- [PR #50](https://github.com/Lodactio/odysseus-theseus/pull/50) (merge `4d563966`): Stage 4 reconciles remaining topics in place against `dev` `3d3e6680`. Standing is recorded in the [documentation inventory](documentation-inventory/README.md).
- [PR #51](https://github.com/Lodactio/odysseus-theseus/pull/51) (merge `81d50350`): Stage 5 of the documentation refactor adds `python scripts/check_docs.py` against reviewed `dev` `4d56396657b7c029c5f4149884090c8bf23972f8`. Pre-existing broken relative links are recorded in `scripts/check_docs_baseline.json`. The contribution workflow now asks for documentation impact.
- Final acceptance walkthrough against that reviewed tree, after the Stage 5 documentation and checker updates:
  1. Repository root: [README.md](../../README.md) Quick Start gives clone, `.env`, local `ODYSSEUS_IMAGE`, and `http://localhost:7011`. [Differences from upstream Odysseus](../../README.md#differences-from-upstream-odysseus) lists shipped work. [Development roadmap](../../README.md#development-roadmap) and [docs/README.md](../README.md) reach [EXECUTION_PLAN.md](EXECUTION_PLAN.md) and [PROGRESS.md](PROGRESS.md) within two links.
  2. Direct historical search: `tools hardening` / `TOOL_HARDENING` lands on [docs/archive/upstream/plans/ODYSSEUS_TOOL_HARDENING_PLAN.md](../archive/upstream/plans/ODYSSEUS_TOOL_HARDENING_PLAN.md), labeled upstream history and not a Theseus assignment. Current standing is [ODYSSEUS_TOOL_HARDENING_RECONCILIATION.md](../archive/upstream/plans/ODYSSEUS_TOOL_HARDENING_RECONCILIATION.md). [EXECUTION_PLAN.md](EXECUTION_PLAN.md) does not list that upstream plan as Theseus work.
  3. Contribution guide: [CONTRIBUTING.md](../../CONTRIBUTING.md) and [`.github/pull_request_template.md`](../../.github/pull_request_template.md) send Theseus work to `dev` of Lodactio/odysseus-theseus and label the upstream route separately. Both now include the documentation-impact prompt.
  4. Component directory: [static/js/MODULE_SUMMARY.md](../../static/js/MODULE_SUMMARY.md) carries a Theseus standing notice and links to [specs/frontend.md](../../specs/frontend.md), [ADR-001](../frontend-architecture/ADR-001-source-and-deployment.md), and [notes-module-inventory.md](../frontend-architecture/notes-module-inventory.md). [specs/_readme.md](../../specs/_readme.md) states that `specs/` remains the implementation-truth map and points missing Theseus architecture at [ARCHITECTURE.md](ARCHITECTURE.md).
  5. Fresh agent session: [AGENTS.md](../../AGENTS.md) names the same human entry points, the conflict hierarchy, and `python scripts/rules_for.py <paths>`. [docs/theseus/README.md](README.md) is the engineering index. `python scripts/rules_for.py AGENTS.md docs/theseus/README.md CONTRIBUTING.md` reports no path-scoped rules for those entry files; changing `tests/test_check_docs.py` selects [engineering-guards.md](rules/engineering-guards.md).

## 2026-12-21 — Deep Research, card menus, and Harness V2 research

Verified from `git log` and merged pull requests on `dev` through `d1c7f02b748ef95d782af845c5314d0518524965`. This documentation pass did not re-run each pull request's original runtime suite.

- [PR #54](https://github.com/Lodactio/odysseus-theseus/pull/54) (merge `d597d6b3`): Deep Research markdown fix for doubled headings and tight lists in `src/research_utils.py`, `src/visual_report.py`, `src/research_handler.py`, `src/deep_research.py`, and `tests/test_visual_report.py`, plus five 2026-12-19 agent-chat research docs indexed from [research/README.md](research/README.md).
- [PR #53](https://github.com/Lodactio/odysseus-theseus/pull/53) (merge `1a552b01`): shared `frontend/src/shared/ui/portalMenu.js` helper, Deep Research clipped card-menu portal fix, sibling menu migrations, inverted `bindMenuDismiss` predicate fixes, `topPortalZ()` popover fix, and CSS token cleanup.
- [PR #52](https://github.com/Lodactio/odysseus-theseus/pull/52) (merge `d1c7f02b`): upstream Harness V2 research doc [research/2026-12-21-upstream-harness-v2.md](research/2026-12-21-upstream-harness-v2.md). Research only; unadopted.
- Open, not merged at this record: [PR #45](https://github.com/Lodactio/odysseus-theseus/pull/45) (test clamp bypass). It is not shipped work.
- Outstanding product work remains governed by [EXECUTION_PLAN.md](EXECUTION_PLAN.md). Phase completion is still not asserted here beyond the merged pull requests listed above.

## 2026-12-24 — Mail code KASE evaluation

- Audit of the mail code on `dev` at `6b2ff811`, with live IMAP, SMTP and CalDAV servers: [validation report](validation/2026-12-24-mail-kase-evaluation.md). No code was changed.
- Filed [#78](https://github.com/Lodactio/odysseus-theseus/issues/78) to [#87](https://github.com/Lodactio/odysseus-theseus/issues/87). [#78](https://github.com/Lodactio/odysseus-theseus/issues/78) comes first: mail could not be read on Python 3.14, which the Docker image ships.
- [#89](https://github.com/Lodactio/odysseus-theseus/pull/89), [#90](https://github.com/Lodactio/odysseus-theseus/pull/90) and [#91](https://github.com/Lodactio/odysseus-theseus/pull/91) fixed [#78](https://github.com/Lodactio/odysseus-theseus/issues/78) and [#80](https://github.com/Lodactio/odysseus-theseus/issues/80) to [#86](https://github.com/Lodactio/odysseus-theseus/issues/86) the same day. [#79](https://github.com/Lodactio/odysseus-theseus/issues/79) (permanent delete can remove other messages) and [#87](https://github.com/Lodactio/odysseus-theseus/issues/87) (mail limits and timeouts) were fixed after that.

## 2026-12-24 — Job store, with deep research as its first user

- Step 3 of [decision 0004](decisions/0004-execution-contract.md): tables for tasks, jobs, attempts, progress events and artifacts, and deep research that resumes after a crash or restart. Checked by killing (`kill -9`) and restarting the real app during the third round: `tests/test_research_restart_live.py`.

## 2026-12-24 — Memories move into the main database

- Step 3 of [decision 0006](decisions/0006-information-contract.md): memories in `memory_items` with history, a change log written by triggers, and a search index that follows it. The move from `memory.json`: [memory-store.md](../memory-store.md). Checked with SQLite, PostgreSQL 16 and a real Chroma 1.5.9 server, and by killing the app during the move: `tests/test_memory_move.py`.

## 2026-12-25 — Mail from scheduled tasks waits for approval

- [PR #175](https://github.com/Lodactio/odysseus-theseus/pull/175): results that a scheduled task sends by mail are held like the agent's mail. **Tasks that already existed changed too:** a task that mails its result, even only to its owner, no longer sends by itself. Reminders, urgency alerts and away replies do. [What was checked](validation/2026-12-25-task-mail-approval.md).
- Open: [#174](https://github.com/Lodactio/odysseus-theseus/issues/174) (permission for one task), [#178](https://github.com/Lodactio/odysseus-theseus/issues/178) (real provider).

## 2026-12-25 — External tool actions wait for approval

- [#177](https://github.com/Lodactio/odysseus-theseus/issues/177): a scheduled task can no longer hand its result to a tool on an external MCP server without a person. **Tasks that already existed changed too:** each run leaves its call in Tasks > Activity, unless the owner declared the tool or turned tool approval off. The agent always asks before it changes where reminders go, or adds a webhook, MCP server, model endpoint or API token, also when tool approval is off. Check-ins read only the external tools that the owner declared.
- Checked in the running app with a stand-in external server and model, before and after the change. No real external service was tried: [what is open](validation/2026-12-25-external-tool-approval.md).
- Open: [#174](https://github.com/Lodactio/odysseus-theseus/issues/174) (permission for one task).

## 2026-12-25 — All mail code behind one interface

- Step 8, the last that removes a second copy of the mail code: `mail_direct_access` in `scripts/check_rules.py` is at zero and strict, `mcp_servers/email_server.py` holds only tool descriptions and text, and the test mailbox stands in for a provider behind the interface.
- An indirect route closed on the way: through `app_api` an agent could change mail accounts and write away replies, which are sent without approval. Only a person can now. Still open: an agent that has a shell on the machine can run `scripts/odysseus-mail send`. (Changing where reminders go by ntfy or webhook now requires explicit approval; see #177 above and the later entries below.)
- A real provider is still to be tried ([#178](https://github.com/Lodactio/odysseus-theseus/issues/178)). `scripts/odysseus-mail-check` does most of it with messages that you send to yourself; the issue lists the rest.

## 2026-12-25 — First worker process

- First part of step 4 of [decision 0004](decisions/0004-execution-contract.md): a supervisor for worker processes, with image sharpening as its first user. This closes the last known freeze in `tests/test_slow_provider_responsiveness.py`. Checked by killing the worker, the app and the connection while a picture was sharpened: `tests/test_image_worker_live.py`.
- After a review by the owner, pictures no longer pass through the memory of the app, and a place is reserved before a picture is read. Eight uploads of 101 MB at once raised the app's memory by 6 MB instead of 874 MB.
- Next, each with its own go-ahead: service workers and grants, then the mail process, then the other local image tools.

## 2026-12-25 — The agent's shell and Theseus' own port

- [#181](https://github.com/Lodactio/odysseus-theseus/issues/181) was filed from reading the code. Running it showed that `bash`, `python` and background jobs cannot reach `scripts/odysseus-mail`, the databases or the keys: the sandbox hides them. Two other routes worked. With login off, a sandboxed command could call `/api/shell/exec` and `/api/email/send` on loopback, and `serve_model` started any Python script outside the sandbox. Both are closed, for the agent's browsers and for launches it schedules too.
- Open in [#181](https://github.com/Lodactio/odysseus-theseus/issues/181): `host_shell` on the computer that Theseus runs on, and code that a served model brings.

## 2026-12-25 — Commands outside the sandbox wait for approval

- [#181](https://github.com/Lodactio/odysseus-theseus/issues/181): each command on a connected terminal's computer, and each model server that an agent starts or schedules with its own command, needs a person's approval. No setting, earlier approval or unattended run skips it. It is part of `needs_a_person`, the rule from [#177](https://github.com/Lodactio/odysseus-theseus/issues/177).
- Found on the way: the approval card in the browser never showed why it asks. It does now, for every approval. On a turn from the terminal client, `bash` and `python` also run on that computer, outside the sandbox. They are covered. An agent could also write a model launch into a task through `app_api`; it must now use `manage_tasks`.
- Checked in the running app with a stand-in terminal and model, with login and every approval switch off. No real terminal client or model server was tried.
- Open in [#181](https://github.com/Lodactio/odysseus-theseus/issues/181): refusing to run when the port cannot be blocked, API tokens that may start models, and standing permissions together with [#174](https://github.com/Lodactio/odysseus-theseus/issues/174).

## 2026-12-26 — No agent commands when Theseus' port cannot be blocked

- [#181](https://github.com/Lodactio/odysseus-theseus/issues/181): with login off, blocking Theseus' own port is now a required protection. On a system that cannot do it (Linux before 6.7, or without Landlock), `bash`, `python`, background jobs and the agent's browsers do not start, and the answer says to turn login on. Before, they ran and the result only listed the gap. With login on nothing changes.
- Windows and macOS: commands already did not run there, because the sandbox is missing. With login off, the agent's browser no longer starts there either.
- The missing protection was simulated. No real kernel older than 6.7 was tried.
- Open in [#181](https://github.com/Lodactio/odysseus-theseus/issues/181): a reverse proxy on the same machine while login is off, API tokens that may start models, file edits through the terminal connection, and standing permissions together with [#174](https://github.com/Lodactio/odysseus-theseus/issues/174).

## 2026-12-26 — Login off: a browser proves once that it is yours

- [#181](https://github.com/Lodactio/odysseus-theseus/issues/181): with login off, a sandboxed command could go through a reverse proxy on the same machine and read settings and mail. Through a proxy that adds no forwarding header it could also run commands outside the sandbox. Now nothing about where a request comes from gives it authority. A person opens a one-time link and then holds a session, and every other request is refused (`src/local_operator.py`). There is still no password.
- There is no credential for programs while login is off. A key that a script or an agent integration could send was built first and removed before the merge: it carried the person's full rights, and only a person may create or widen permissions. API tokens, phone pairing and the Codex and Claude integrations now say that they need login on. With login off, a token was accepted before only because everything was; its permissions were not checked. [#277](https://github.com/Lodactio/odysseus-theseus/issues/277) proposes scoped tokens that work without a login.
- An independent check before the merge found that the key could be read from a restored backup and stayed in the browser history. The agent's file tools now refuse the key's name everywhere, backups and restores leave it out, and links work once and for 10 minutes.
- A command in the sandbox can still read the key, like any other secret, in a copy of the data folder that somebody puts into its workspace.
- With login on, an agent could create itself an API token through phone pairing (`app_api` to `/api/companion/pair`). The routes that create or widen tokens, and the one that saves settings, now refuse the agent's own requests.
- `LOCALHOST_BYPASS=true` needs the same proof. Refusing agent commands when the port cannot be blocked stays, as a second barrier.
- Checked in the running app: direct, through a proxy that marks its requests and one that does not, with forged headers, with `LOCALHOST_BYPASS`, and from inside the sandbox. Browser use, a chat command and a scheduled task still work. The proxies were stand-ins. No real nginx, Caddy or Traefik, no Docker and no Windows or macOS launcher was tried.
- Open in [#214](https://github.com/Lodactio/odysseus-theseus/issues/214): a browser sends Theseus' cookie also to a page that an agent's program serves on the same host name, with login on or off.
- Open in [#181](https://github.com/Lodactio/odysseus-theseus/issues/181): API tokens that may start models; file edits through the terminal connection; standing permissions together with [#174](https://github.com/Lodactio/odysseus-theseus/issues/174).

## 2026-12-26 — Review of December 23–25

- [Three-day development review](validation/2026-12-25-three-day-development-review.md): the project owner's milestone note on responsiveness, mail, agent authority, memory, durable jobs and what comes next, under the theme "Foundation for Autonomous Work". Statuses were checked on GitHub on 2026-12-26; many of the fixes it lists as open have pull requests that are not merged yet.

## 2026-12-26 — Tools of external servers are denied until a person decides

- [#215](https://github.com/Lodactio/odysseus-theseus/issues/215), step 1: connecting a server grants nothing. One check (`src/tool_permissions.py`) answers for chats, tasks, plan mode and check-ins, and `McpManager.call_tool` asks it again just before a call is sent. `ODYSSEUS_LOCAL_MCP_READ_TOOLS` and `_WRITE_TOOLS` grant nothing any more. **Existing setups change:** listed tools stop running, and tasks that hand results to an external tool keep the call in Tasks > Activity.
- Step 2: a person decides on the server's page in Settings > Integrations, or over the same routes. A chat says which tool it could not use and leads there. Tools that were switched off count as denied. A local server added or reconnected in Settings no longer stops when that request ends.
- Step 3: `scripts/odysseus-tool-permissions` decides from a terminal after an administrator signs in there. It shows a change first and refuses denied and high-impact tools. Tools in the older settings are shown as suggestions.
- Open: reviewed lists for known services, and permissions for `api_call`. A real sign-in with two accounts and a real provider were not tried.

## 2026-12-27 to 2026-12-29 — Campaign #278 authority hardening and `dev` syncs (branch `dev-external-tool-permissions`, not yet promoted to `dev`)

- Slice 5 ([#222](https://github.com/Lodactio/odysseus-theseus/issues/222), merge `ff12d98a`): routes that widen an agent's rights (settings, skills, email writing style and accounts, calendar, contacts, notes sharing, MCP servers, model endpoints, backups, vault, webhooks, personal directories, API tokens and task routes) require `person_only`, and `SettingsAuthorityMiddleware` (`core/settings_authority.py`) refuses settings writes from internal tool requests unless a server step confirms them. Default-changing scheduled `cookbook_serve` tasks require explicit approval.
- PR [#294](https://github.com/Lodactio/odysseus-theseus/pull/294) (merge `baecb609`): `PATCH /api/assistant/settings` resolves the proven local operator owner under `AUTH_ENABLED=false` and `LOCALHOST_BYPASS=true` while continuing to refuse internal tool requests (`403`).
- `dev` syncs: `34b7c8fe` (syncing `b2f40741`, including PR #296 / #284 and PR #292) and `4c62bae8` (syncing `46dd6a37`, PR #302 fixing the `anyio` 4.17.0 cancellation regression tracked in #301).
- Promotion of campaign [#278](https://github.com/Lodactio/odysseus-theseus/issues/278) into `dev` remains a separate owner gate.

## 2026-12-29 — Chat context campaign *(in progress on branch `dev-chat-context`, PR #293, not yet promoted to `dev`)*

> **Not shipped on `dev`.** Everything in this section lives on campaign branch `dev-chat-context` (PR [#293](https://github.com/Lodactio/odysseus-theseus/pull/293)) for [#291](https://github.com/Lodactio/odysseus-theseus/issues/291). It has not been promoted to `dev`, and `README.md` Differences intentionally omits it until promotion.

Branch `dev-chat-context` started from `216dc871` and synced with `dev` at `b2f40741`, which includes the [#284](https://github.com/Lodactio/odysseus-theseus/issues/284) Slice 3 recovery in [PR #296](https://github.com/Lodactio/odysseus-theseus/pull/296).

The [owner consolidated #276 into #293](https://github.com/Lodactio/odysseus-theseus/issues/291#issuecomment-8202040744). The branch carries the reviewed paste and summary changes. #276 tracks the remaining browser, IME, mobile, fork, arrow-up and incognito checks and the image-only `list` turn note. PRs #244 and #249 stay open until #293 is promoted.

- **C1 (audit & baseline fixtures):** mapped chat/agent/research context assembly and reconstructed sanitized fixtures in [2026-12-28-c1-chat-context-assembly.md](audits/2026-12-28-c1-chat-context-assembly.md) (`a3c65470`, `990392f5`, `a2db6abc`, `90ef6816`).
- **C2 (authorship, role integrity & no synthetic turns; paste/image/compaction under C2 / C7):** authorship preservation in provider serialization, turn and tool association integrity, lossy-serialization rejection and incompatibility reporting, ordered recovery controls, reserved task delimiters, crossing-association rejection, and auxiliary task association preservation (`88d70cd2`, `ab782ef7`, `96f5f0e3`, `f5cd90bd`, `3a18f495`, `8551be2c`, `caa7b160`, `f4093cc9`). Shared history projection, non-destructive summary serialization, current-turn tool evidence retention through compaction, and keeping empty `_MarkedText('')` paste markers on image rehydration span **C2 / C7** (`42b15f0d` / `f2b4f1a2`, `5f3ed768`, `438dc828`, `99650073`).
- **C3 (typed server context framing & Research Discuss projection):** working design in [2026-12-28-context-serialization-design.md](audits/2026-12-28-context-serialization-design.md); typed `<Server Injected source="...">` / `<Server Task Input>` framing with delimiter escaping, inline framing, idempotency, group task objective binding on the agent path, browser snapshot framing, and Research Discuss untrusted projection (`51de15c3` inline framing, `86d5a852`, `5176a62a`, `891d9d95`, `16397687`, `92d213fc`, `494577dc`, `8f5fff75` / `58da427d`, `2bd67fcc`). On the Research Discuss path, `routes/webhook/webhook_routes.py` preserves message metadata generally (not solely `research_spinoff_from`) and `manage_session('fork')` preserves stored roles and deep-copied metadata (excluding `_db_id` and slash chatter).
- **C4 (instructional authority & blanket distrust removal):** removed `UNTRUSTED_CONTEXT_POLICY` (`51de15c3`) and scoped selected email and document writing styles without a blanket preset-overriding wrapper (`096c7214`, `34e7ebae`); scoped selected skill guidance spans **C4 / C7** (`72204552`).
- **C5 (authorization & security boundaries):** the [scoped hostile-framing review](https://github.com/Lodactio/odysseus-theseus/issues/278#issuecomment-8193797742) passed for `bc76c3fa..494577dc`. The [joint review with #278](https://github.com/Lodactio/odysseus-theseus/issues/278#issuecomment-8202794693) still needs running-app evidence from a combined candidate pinned to both campaign heads.
- **C6 (document receipt & cross-turn receipt xfail):** `create_document` returns a producer exit code and records committed editor document evidence (`e274b460`). `tests/ci-skips.json` records the cross-turn receipt xfail under `"Historical tool receipts are not yet authenticated across turns"` (`8accbf54`). Separately, the `dev` sync at `b2f40741` merged [PR #296](https://github.com/Lodactio/odysseus-theseus/pull/296) (`#284` Slice 3 recovery); `tests/ci-skips.json` does not reference `#284`.
- **C7 (on-demand skills & deduplicated skill catalog):** deduplicated skill catalog (`98b68527`), task-scoped skill procedure guidance (**C4 / C7**, `72204552`), per-user preference `skill_auto_inject` (default `false`, fail-closed parsing via `TRUTHY_VALUES`), and `manage_skills` `list` `names_only=true` (marking eligible drafts `(draft)` and distinguishing ineligible-only libraries); documented in [CONFIGURATION.md](CONFIGURATION.md#on-demand-skill-injection) (`84ca3621` / `422c172f`, `b063572e`). Earlier reverted deferral experiments are recorded in [2026-12-28-skill-discovery.md](audits/2026-12-28-skill-discovery.md).
- **C8 (native tool schema surface probe & auxiliary budgets):** added `scripts/evaluate_c8_tool_schema.py` and recorded single-endpoint full vs compact probe findings for both the 3-tool (all six calls matched and schema-valid) and 93-tool surfaces in [2026-12-28-c1-local-comparison.md](audits/2026-12-28-c1-local-comparison.md) (`f771bb9f`). The [compact schema repair and auxiliary audit](audits/2026-12-29-c8-compact-toolbox-and-auxiliary-budgets.md) documents the restoration of seven parameters, including the required `create_document.title` (`1a30938c`, `32b65fbe`). Follow-up fixes honor `background_llm_timeout` in automatic memory updates (`86ce0e65`) and add untrusted transcript framing and `background_llm_timeout` to skill extraction (`7b30112d`). Live parity remains open.
- **C9 (owner-scoped context inspector):** expanded opt-in `context_record_full_text` snapshots (`original_history`, `offered_messages`, `latest_offered_messages`, `prepared_messages`, `rendered_messages`, redacted `request`, `search_queries`; see [CONFIGURATION.md](CONFIGURATION.md#runtime-behaviour)), stripped inline media, added later-round inspection, enforced strict wire role matching in `_Finder.find` (retaining Anthropic user-wrapped `tool_result` compatibility and serialized compaction summary attribution), and added `"current date and time"` and `"research report"` source labels (`13f1d2f5`, `87565050`, `3cf71bb5`, `f32b0989` / `74fc6f0a`, `32362d6d`, `2bd67fcc`).
- **C10 (evaluation scripts & closed-answer check):** added `scripts/evaluate_c1_followup.py`, `scripts/evaluate_c1_chat_app.py`, and `--strict-answer` closed-answer comparison mode (`ad5e02ed`, `69874dc3` / `bca8b4cc`). `scripts/evaluate_c10_suite.py --offline` compares pinned chat fixtures and the [eight-stage #290 fixture](https://github.com/Lodactio/odysseus-theseus/issues/290#issuecomment-8195376621) (`7c14f813`, `32b65fbe`), and `scripts/run_c10_live.sh` provides a loopback-only isolated host runner (`274cff5f`).

At `32b65fbeda35741a47ba21984dc6ddc7da310a81`, all six [pytest shards](https://github.com/Lodactio/odysseus-theseus/actions/runs/52584092378) and four [Chromium shards plus native suites](https://github.com/Lodactio/odysseus-theseus/actions/runs/52584092366) passed. In [Worker processes](https://github.com/Lodactio/odysseus-theseus/actions/runs/52584092335), Docker and Windows passed and macOS was cancelled without a runner.

Open / unverified before promotion:
- `#278` shared-contract review (C5 security/policy gate).
- Cross-turn historical receipt xfail resolution (`tests/ci-skips.json` reason `"Historical tool receipts are not yet authenticated across turns"`, inventoried in `8accbf54` under C6; separate from `#284` Slice 3 merged on `dev` at `b2f40741` / PR #296).
- C8 auxiliary budget work and a new live schema probe on the repaired projection.
- C10 live cross-model/cross-provider runs (including `--strict-answer` against a live endpoint).
- C11 macOS check disposition, exact-head independent combined validation and owner promotion approval for PR [#293](https://github.com/Lodactio/odysseus-theseus/pull/293).

## 2026-12-29 — Campaign #284 Slices 1–3 merged on `dev`

Verified from `git log` on `dev` through `b2f40741`, `46dd6a37` (PR `#302` / `#301` fix, synced to `dev-exec` at `fdf45bc7`), and `529db979` (PR `#303` reconciling `#278` + `#291`, synced to `dev-exec` at `1f896b77`; no runtime suites re-run during this documentation pass).

- [PR #296](https://github.com/Lodactio/odysseus-theseus/pull/296) (head `67e34820`, merge `b2f40741`, synced to `dev-exec` at `b134bccd`) merged Campaign [#284](https://github.com/Lodactio/odysseus-theseus/issues/284) Slices 1–3 into `dev`:
  - Slice 1 (`75d5ac28`): `#273`/`#274` verification and `#283` group client lifecycle polish (`static/js/group.js`, `scripts/verify_group_runtime.mjs`, `tests/test_group_routes.py`).
  - Slice 2 (`29c3672a`): [#261](https://github.com/Lodactio/odysseus-theseus/issues/261) atomic SQLite-backed single-use delegated ticket store (`src/delegated_ticket_store.py`, `core/database.py`, `src/agent_runtime/authority.py`).
  - Slice 3 (`67e34820`): cross-process per-owner lifecycle guard (`core/account_lifecycle.py`), group/job/research recovery fencing against account deletion (`src/group_jobs.py`, `src/job_store.py`, `routes/group_routes.py`, `routes/job_routes.py`, `routes/research/research_routes.py`), and removal of the stale strict `xfail` on `test_snapshot_admitted_before_delete_finishes_acquisition_before_delete` in `tests/test_group_restart.py`.
- Open residual on `dev`: `tests/ci-skips.json` tracks `tests.test_research_job_access::test_recreated_account_cannot_read_unstamped_research_job` for `#278`/`#290`. Slices 4 (`#256`) and 5 (`#219`) of `#284` are prepared on `dev-exec` (draft [PR #299](https://github.com/Lodactio/odysseus-theseus/pull/299)) and are not merged on `dev` yet.

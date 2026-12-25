# Odysseus-Theseus execution plan

## Objective

Transform Odysseus into a general-purpose, multi-harness AI execution environment. Preserve the existing workspace and functional contracts while separating presentation, orchestration, harness execution and shared infrastructure. The native Odysseus harness is the initial implementation, not the definition of the platform.

The following milestones are proposed targets; their implementation order and boundaries may be refined by source reconnaissance.

| Phase | Scope | Completion criteria |
| --- | --- | --- |
| 0 — Reconnaissance | Repository topology, dependencies, feature inventory, execution lifecycles, ownership, tests and performance baseline | Source-anchored architecture, prioritized backlog and reproducible baseline with gaps identified |
| 1 — Magic Begone | Consolidate inherited technical debt using the KASE maintenance skill | Reviewed, risk-prioritized findings and validated scoped repairs; no behavior changes outside authorized scope |
| 2 — Architectural consolidation | Establish ownership and boundaries between presentation, orchestration, execution, domain services and infrastructure | Responsibilities and contracts are explicit; migrations preserve existing behavior |
| 3 — Harness abstraction | Place native execution behind a harness contract covering capabilities, session lifecycle, events, approvals, cancellation, artifacts, recovery and usage | Existing native execution functions through the contract with functional parity |
| 4 — Shared infrastructure | Expose inference, storage, memory, retrieval, tools, permissions, scheduling, artifacts and telemetry to compatible harnesses | Harnesses can consume common services or supply their own via adapters |
| 5 — Registry and workspace integration | Harness discovery, configuration, capability-driven presentation and session selection | Multiple harnesses can be selected and operated without unrelated core changes |
| 6 — External harness integration | Evaluate OpenCode, Aider, OpenHands, SillyTavern-compatible systems and other candidates | At least one materially different external harness validates the contract; integration selection is evidence-based |
| 7 — Prompt and context engineering | Inspect prompt composition, variables, history, retrieval, tool schemas, budgets and final requests with appropriate redaction | Supported harness requests can be inspected and reproduced; supported resources can be edited and versioned |
| 8 — Custom harness development | Registration, manifests, lifecycle hooks, configuration and shared service interfaces | Third parties can register a harness without changing the core |
| 9 — Harness evaluation | Compare models, harnesses, prompt configurations and context strategies | Reproducible task comparisons with usage, latency, tool, cost and outcome evidence |
| 10 — Production hardening | Security, isolation, recovery, concurrency, migrations, deployment, accessibility and performance | Verified release criteria with unresolved limitations recorded |

## Planned work: frontend responsibility handoff

Source: [frontend responsibility audit](research/2026-12-16-frontend-responsibility-audit.md) (2026-12-16, read-only, `dev` at `a4b9289`). Item numbers refer to that audit. Each item moves logic out of the browser into the backend or a shared contract; none requires a frontend redesign, and each preserves observable behaviour unless the item is itself a bug fix. Work proceeds in this order:

| Order | Items | Scope | Phase | Effort / risk |
| --- | --- | --- | --- | --- |
| H1 | 1 | Enforce privileges the UI only hides: `can_manage_memory` on skills routes, `can_use_documents` on document edit/delete/AI routes, remaining memory and research routes | 10, brought forward | S / low |
| H2 | 3, 4, 5, 6 | Correctness: server-side recurrence for note reminders (and delete dead `calendar/reminders.js` poller); store task schedules with an IANA zone instead of browser-converted UTC; single editor format-crop rule; notifications not consumed by the first tab | 2 | M / med |
| H3 | 2 | Sanitize incoming email HTML on read and in `parse_thread`; keep the client pass as a second layer | 10, brought forward | M / med |
| H4 | 8, 13, 14, 16, 31 | Cheap drift removals: server decides chat vs agent mode; skills approval and duplicate grouping returned by the API; post-send email steps in `_deliver`; single pricing table and server session cost; bulk endpoints (and use the existing session bulk delete) | 2 | S–M / low–med |
| H5 | 7, 9, 10, 11, 29 | Architectural moves, each with its own plan: structured serve launch spec; editor agent guards and op catalog on the server; server-run group chat; per-message plan and server-side agent input queue; per-user push channel | 2–4 | L / med–high |
| Later | 12, 15, 17–28, 30, 32 and per-user state | Remaining duplicated tables, thinking-channel separation, cookbook state records, bootstrap endpoint, per-browser state that should be per-user (product decision) | 2, 4, 10 | mixed |

Items that change user-visible results (H2 bug fixes, H4 mode decision, per-user state) need the owner's confirmation of the intended behaviour before implementation.

**Status note (`dev` at `3d3e6680`, 2026-12-21):** Partial H2 progress has merged — [PR #16](https://github.com/Lodactio/odysseus-theseus/pull/16) implemented server-side recurrence for note reminders and IANA time zones for scheduled tasks, and [PR #27](https://github.com/Lodactio/odysseus-theseus/pull/27) moved calendar and email reminders off notes onto the shared reminder service (`src/reminders/`). `static/js/calendar/reminders.js` is still present and precached in `static/sw.js`. Later merges through [PR #44](https://github.com/Lodactio/odysseus-theseus/pull/44) delivered SearXNG port `7012` and the prompt-library migrations; they did not close H1 or H3. `routes/skills_routes.py` still has no `can_manage_memory` privilege check (some routes call `require_admin`; add/import/invoke remain available to a signed-in user), and inbound email HTML is still sanitized on compose/send rather than on the read path. Remaining H1–H5 items stay open unless separately marked in [PROGRESS.md](PROGRESS.md).

## Planned work: standing permission for a scheduled task to send mail

Every mail that a scheduled task sends waits for approval, by the same rule as the agent's mail (`_must_be_approved` in `src/mail/interface.py`). The only way to do without is to turn `agent_email_confirm` off for everything. A daily report that nobody has to approve needs a permission that is limited to that task. It is not built yet, because it belongs to the execution contract, not to the scheduler: the same record should later serve other kinds of work.

What the permission has to hold:

- the sending account, the exact recipients, the purpose of the task, whether attachments are allowed and which, and how often mail may go out;
- who granted it and when, an optional end, and a way to see and revoke it.

Rules:

- Only a person in a browser session grants or widens it, while configuring the task. An agent, a task, an API token or an imported task cannot, and editing a task as an agent never keeps a permission that the edit goes beyond.
- The mail interface compares each message with the permission before it is written to the outbox. A message that goes beyond any part of it, or a task whose prompt, type, action or schedule has changed since, waits for approval as today and says why.
- It extends the one approval check. There is no second check in the scheduler, and a permission that cannot be read counts as none.

To settle first: how a change of the task's purpose is recognised beyond a changed prompt, where the record lives next to `ScheduledTask.request_authority_json` and `src/agent_runtime/authority.py`, and whether results sent through other mail tools (external MCP servers), which do not pass through the outbox, should be refused or need a permission of their own.

## Architecture direction

Workspace → application orchestration → harness contract → native and external harness implementations. Shared services are available through defined interfaces; external harnesses may retain independent execution and infrastructure where necessary. The interface should support conversational, coding, simulation, research and asynchronous workflow execution rather than imposing one chat loop.

No unsolicited frontend redesigns. Preserve observable contracts during extraction. Prefer adapters to wholesale incorporation when practical. Preserve upstream compatibility and licensing obligations.

Magic Begone, documentation reconciliation and architectural conformance are independent KASE maintenance passes. No blanket magic-free implementation requirement.

## Definition of success

Adding or replacing a harness extends the platform without requiring redesign of unrelated harnesses or the core workspace. Existing Odysseus behavior remains available, and new harnesses can be configured, observed and evaluated independently.

# Theseus architecture

## Current evidence and baseline

The fork began at upstream `dev` commit [0c0309a](https://github.com/Lodactio/odysseus-theseus/tree/0c0309a147b96bdae32bd158464147be22be5c75). The original [Phase 0 reconnaissance](validation/upstream-main-9d0d372/RECONNAISSANCE.md) examined upstream `main` at `9d0d3720f4ca181d87bef94da826d730acc6d483`. GitHub's compare endpoint reports the fork base is 499 commits ahead and zero behind that revision. The old graph, test counts and timing measurements are historical evidence only.

### Verified source anchors on the fork *(historical Phase 0 baseline)*

Static inspection at `93d086df06b5f7958b01a1f437cf6f18520556fb` recorded:

- `routes/chat_routes.py` (5,552 lines in the retrieved file, including final blank line) owns request parsing and per-turn agent budget selection; `_effective_agent_rounds` and `_effective_native_output_tokens` remain in the route.
- `routes/auth_routes.py` clamps settings writes; `src/settings.py` owns defaults; `src/agent_tools/__init__.py` exports the default agent round limit. These independently encode matching round-budget values.
- `src/agent_runtime/` already contains authority, identity, resources, binding, effects, journal, completion, context resolution and runtime selection modules, plus local-model, owned-resource, path, process and remote-resource modules. Reuse upstream contracts rather than creating parallel abstractions.
- `src/agent_runtime/__init__.py` is a docstring-only module at the inspected revision. A dependency-free policy module can be added under that package without introducing an eager import chain through its initializer.
- The existing native and compact route-selection seam remains referenced by `routes/chat_routes.py`. Full caller inventory and execution characterization must be refreshed against the fork base.

## Current verified architecture on `dev` (`a3d3b7e`)

Verified directly against `dev` at `a3d3b7e` (after [PR #27](https://github.com/Lodactio/odysseus-theseus/pull/27), [PR #28](https://github.com/Lodactio/odysseus-theseus/pull/28), and [PR #29](https://github.com/Lodactio/odysseus-theseus/pull/29)):

- **Shared reminder service ([PR #27](https://github.com/Lodactio/odysseus-theseus/pull/27)):** `src/reminders/` (`delivery.py`, `receipts.py`, `scheduler.py`) owns scheduling, `reminder_deliveries` claim/confirm/release receipts, and outbound delivery (`dispatch_reminder()`, re-exported by `routes/note/note_routes.py`). Domain apps keep their own reminder data: `src/calendar_reminders.py` reads `calendar_events.reminder_minutes` (no note created), `src/email_reply_reminders.py` reads `email_reply_reminders` (skips `\Answered` mail; creates todo notes only via `POST /api/email/task-from-message`), and notes retain `action_ping_notes`. Routes live in `routes/reminder_routes.py` (`GET /api/reminders/upcoming`, `POST /api/reminders/test`) and `routes/email/email_reminder_routes.py`. `_event_pings_loop` and `action_ping_events` were removed.
- **Harness foundation (`src/harness/`):** contains `capabilities.py`, `contract.py`, `events.py`, `handoff.py`, `interactions.py`, `registry.py`, `transcript.py`, `usage.py`, and `adapters/` ([PR #10](https://github.com/Lodactio/odysseus-theseus/pull/10), [PR #11](https://github.com/Lodactio/odysseus-theseus/pull/11)). External harnesses are not yet wired into the workspace.
- **Runtime reliability, storage, and built-in app services:** `core/migrations.py` (migration ledger and pre-migration backups), `src/agent_runs.py` (durable runs and replay buffer), `src/tool_output_store.py` (paged truncated tool output), `src/llm_failover.py` (model failover policy), `src/model_context.py` (context limits and overrides), `src/agent_runtime/savepoints.py` (git-backed turn savepoints), `src/webhook_signing.py` and `src/webhook_manager.py` (Standard Webhooks signing, retries, delivery log), `src/email_imap.py` and `src/email_imap_search.py` (shared IMAP layer), and `src/calendar_ical.py` and `src/calendar_alarms.py` (recurrence and two-way `VALARM` mapping).
- **Mail (`src/mail/`):** `interface.py` is the one way in to mail for the app, agent tools, tasks, API tokens and the command line. `contract.py` holds the callers' permissions and the plain answers, and `server/` (accounts, Google sign-in, connections, folder roles, lists, search, reading, attachments, changes to messages, sending, contact lookup, saved rows, user data) is imported only by the interface. Attachments are handed over as files in the owner's own folder, not as bytes. Every message is written to one outbox there before it is sent. Newsletters, blocked senders and the test mailbox are there too, and background jobs use the interface like the app. A strict check refuses mail connections and mail tables anywhere else.
- **Frontend:** maintained ES module source under `frontend/src/` (193 `.js` files, built into `static/js/`), 21-file CSS cascade under `static/css/` with snapshot baseline `tests/css_snapshot/baseline.json` (`digest 8719a81307abb2b7`), UI design guide in [ui/](ui/README.md), and service worker precache version `odysseus-v1227-mail-lists` in `static/sw.js`.

## Later merges after `a3d3b7e` *(not a full re-audit)*

Stage 4 rechecked a few anchors at `dev` `3d3e6680` without repeating the whole `a3d3b7e` architecture pass:

- `frontend/src/` still has 145 `.js` files, matching `frontend/modules.json`.
- `static/sw.js` `CACHE_NAME` is now `odysseus-v1207-editor-contract`.
- Bundled SearXNG native/host port is `7012` ([PR #33](https://github.com/Lodactio/odysseus-theseus/pull/33)).
- Prompt architecture from [ADR 0003](decisions/0003-prompt-architecture.md) lives in `src/prompts/` and `resources/prompts/` ([PR #34](https://github.com/Lodactio/odysseus-theseus/pull/34) through [PR #44](https://github.com/Lodactio/odysseus-theseus/pull/44)). See [PROMPT_PILOT.md](PROMPT_PILOT.md).
- Chat still enters the native loop through `stream_agent_loop`; external harnesses remain unwired.

The `a3d3b7e` section above remains the last full verified architecture snapshot.

## Target architecture

See [EXECUTION_PLAN.md](EXECUTION_PLAN.md). Proposed boundaries are not evidence that those boundaries exist today.

## Open Phase 0 qualification *(historical note)*

At the time of initial reconnaissance, the complete checkout and dependency-backed runtime were unavailable (Git remote queries failed DNS resolution in that environment). Re-run full dependency inventory, runtime test baseline, route/event characterization and performance checks on a full dependency-backed environment before accepting universal behavioral-parity claims. Do not relabel upstream-main results as fork results.

Architectural decisions are retained in [decisions/](decisions/).

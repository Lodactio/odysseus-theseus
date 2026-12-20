# Theseus Communication Architecture Baseline Audit

- **Date:** 2026-12-19
- **Theseus commit:** `efeee73bca4eef0f0250f584bcd2d87836261401`
- **Branch:** `dev`
- **License:** `AGPL-3.0` (`LICENSE:1-12`)
- **Status:** research only — read-only source audit; no code or tests run

> **Cross-references (not duplicated here):**
> - Frontend logic/polling audit: [`docs/theseus/research/2026-12-16-frontend-responsibility-audit.md`](2026-12-16-frontend-responsibility-audit.md) (items 6, 10, 11, 29; spot-checked against `efeee73` below)
> - Mail transport, MIME, sync & threading audit: [`docs/theseus/research/2026-12-19-oss-email.md`](2026-12-19-oss-email.md)
> - Harness contract ADR: [`docs/theseus/decisions/0001-harness-contract.md`](../decisions/0001-harness-contract.md)
> - Transcript & deterministic handoff ADR: [`docs/theseus/decisions/0002-transcript-and-handoff.md`](../decisions/0002-transcript-and-handoff.md)
> - Execution plan: [`docs/theseus/EXECUTION_PLAN.md`](../EXECUTION_PLAN.md)

Every factual claim below is anchored to exact `path:line` evidence at `efeee73`. Runtime risks inferred from source code are labeled as **inferred**; behaviors not exercised at runtime are listed in §7.

---

## Executive Summary

Today, Odysseus-Theseus is **a mature single-user-per-session request/response AI workspace with strong security/correctness primitives at the edges, but no unified communication layer** capable of serving multi-human, multi-agent, or asynchronous autonomous workflows.

### What is unexpectedly strong
1. **Execution-safety & authority primitives:** Sealed exact-action approvals (`src/tool_approvals.py:116-164, 365-384`), immutable resource scopes (`OwnedResource`/`OwnedScope` in `src/agent_runtime/resources.py:663-744`), run-owned `ActionJournal` (`src/agent_runtime/journal.py:65`), and a durable, `flock`+`fsync`-serialized append-only `EffectLog` (`src/agent_runtime/effect_log.py:1-20`).
2. **Idempotent async delivery & outbound signing:** `BackgroundToolJob` uses deterministic `uuid.uuid5` message IDs and once-only idle delivery (`src/background_tool_jobs.py:188-200`); `reminder_deliveries` uses unique-constraint atomic `claim`/`confirm`/`release` receipts (`src/reminders/receipts.py:68-111`); outgoing webhooks implement Standard Webhooks HMAC-SHA256 signing (`src/webhook_signing.py:1-96`) with IP-pinned SSRF protection and per-attempt `WebhookDelivery` audit logs (`src/webhook_manager.py:554-566, 606-622`).
3. **Detached streaming foundation (single-process):** `src/agent_runs.py` decouples LLM generation from SSE client disconnects, provides bounded `deque` buffers with `since_seq` / `replay_lossy` cursor support (`:91-118, 195-200, 341-432`), writes per-run crash-recovery markers already carrying `harness_kind` and `native_session_id` (`:518-529`), and cleans up interrupted turns on restart (`:595-657`).
4. **Harness & handoff contracts exist and are well-scoped:** `src/harness/` already defines typed `HarnessEvent` envelopes, `InteractionRequest`/`ToolApprovalBridge`, capability negotiation, `UsageSnapshot`, canonical `Transcript`, and deterministic `build_handoff` (ADRs `0001` & `0002`).
5. **Per-object sharing model (notes only):** `core/notes_sharing.py:1-200` cleanly centralizes RBAC capabilities (`read`/`write`/`manage`/`share`), owner-only field guards, collaborator-private field stripping, and prompt-injection defense (`SHARING_UI_ONLY_ERROR`).
6. **Non-destructive compaction:** Compaction inserts a summary marker record into `chat_messages` while preserving the full transcript (`src/context_compactor.py:924-1010`, `core/models.py:68-94`).

### Six structural bottlenecks holding Theseus back
1. **Flat, timestamp-ordered, single-container message model.** `ChatMessage` has no `parent_id`, `thread_id`, `reply_to`, `actor_id`/`sender_id`, `seq`, `revision`, or `reaction` column (`core/database.py:346-373`). There is no Room/Channel/Topic/Thread hierarchy above `Session`, and ordering relies on naive UTC `DateTime` (`ix_messages_session_time`), forcing synthetic microsecond midpoint timestamps during compaction insertion (`core/session_manager.py:452-462`) and causing equal-timestamp blind spots in search context (`src/session_search.py:173-201`).
2. **Browser-orchestrated multi-agent group chat.** `static/js/group.js` creates `[GRP]` sessions (which backend `_is_hidden_session_name` does not filter), stores topology in a single global `localStorage` key (`odysseus-group-state`), performs `N² + N + 1` HTTP POSTs per round, leaks raw `<think>...</think>` blocks into peer prompts, masquerades peer identity via `[Name]: ` text prefixes under `role: 'user'`, reverses turn causality in round-robin mode, and never invokes server-side `/api/chat/stop/{sid}` on abort.
3. **No real-time push bus, zero WebSockets, and destructive notification polling.** There are **no** FastAPI WebSocket routes anywhere in `routes/` or `src/` (only a loopback CDP client in `src/browser_identity.py:295-357`). `src/event_bus.py` is a counter-only threshold trigger for `ScheduledTask` with a hardcoded 1 s `call_later` delay and no pub/sub payload delivery. `GET /api/tasks/notifications` pops an in-memory queue (capped at 50), so multiple tabs race and lose notifications (`routes/task/task_routes.py:690-699`, `src/task_scheduler.py:853-879`).
4. **In-memory single-process runtime state.** Detached run buffers (`_RUNS` in `src/agent_runs.py:120`), pending approvals (`ToolApprovalStore._pending` in `src/tool_approvals.py:398`), inbound webhook queues (`src/task_webhook_queue.py:15-16`), editor bridge subscribers/futures (`routes/editor_agent_routes.py:1381-1383`), and live task notification queues (`src/task_scheduler.py:710`) all vanish on restart and cannot span multiple worker processes. Additionally, `GET /api/chat/resume/{session_id}` rejects finished runs with HTTP 404 despite `_EVICT_GRACE_S = 180` retaining their buffer (`routes/chat_routes.py:5365-5367`), and the browser never passes `?since=` (`static/js/chat.js:6635`).
5. **Unwired harness layer.** Zero modules outside `src/harness/` import `src/harness` today (`rg` check). All chat execution still routes through `routes/chat_routes.py` (5,587 lines) and `src/agent_loop.py` (38,805 lines), emitting ad hoc SSE frames rather than `HarnessEvent` envelopes.
6. **Synchronous, unattributed agent-to-agent messaging.** The existing `send_to_session` tool (`src/agent_tools/session_tools.py:185-275`) performs a blocking stateless `llm_call_async` (no tool loop, no crew prompt, no streaming, no cycle guard), truncates replies at 10,000 chars, and persists messages with **no** sender/actor attribution.

---

## Detailed Subsystem Audits

### 1. Data Model (`core/database.py`, `core/migrations.py`, `core/notes_sharing.py`, `src/email_thread_parser.py`)

**SQLite / SQLAlchemy engine & concurrency (`core/database.py`):**
- Default backend is SQLite (`DATA_DIR/app.db`, `:59-60`), with bare `postgresql://` rewritten to `postgresql+psycopg2://` (`:88-93`).
- SQLite connects with `check_same_thread=False`, `timeout=30.0` (`:27, 100-104`), and per-connection pragmas `foreign_keys=ON`, `busy_timeout=30000`, `journal_mode=WAL` (`:167-174`).
- `EncryptedText` and `EncryptedJSON` (`TypeDecorator`, `:177-229`) transparently Fernet-encrypt sensitive columns (e.g., `Session.headers`, deferred at `:271`).
- **SQLite dialect leakage:** While core models use portable SQLAlchemy types, dozens of `_migrate_*` functions open raw `sqlite3.connect(db_path)` and run `PRAGMA table_info(...)` (`:1100-1735`), and `EmailAccount` locking explicitly executes `BEGIN IMMEDIATE` on SQLite (`:553, 619`). `_migrate_chat_messages_fts()` (`:3458-3545`) creates an SQLite FTS5 virtual table (`chat_messages_fts`) with `AFTER INSERT/DELETE/UPDATE` triggers (`message_id`, `session_id`, `role` stored `UNINDEXED`), returning early for non-SQLite URLs.

**Migration ledger (`core/migrations.py`):**
- `install_ledger(globals())` wraps all `_migrate_*` functions and `init_db` (`core/database.py:4452-4459`, `core/migrations.py:34-38, 544`).
- Maintains `schema_migrations` and `schema_meta` (`SCHEMA_VERSION = 1`, `core/migrations.py:64-68`), enforces downgrade protection (`DatabaseDowngradeError`, `:110`), creates pre-migration online SQLite backups (`BACKUP_INFIX = ".pre-migration-"`, `:79`, keep setting `db_migration_backups_keep`, default 3), and captures WARNING+ log lines on the startup thread to stop boot on silently swallowed migration failures (`:186-200`).
- Supports new-style transactional run-once migrations via `@register_migration` (`:165-176`).

**Core communication-relevant tables (`core/database.py`):**

| Table / Model | Line | Key Columns & FKs | Communication Notes / Gaps |
| --- | --- | --- | --- |
| `sessions` (`Session`) | `:232-308` | `id` PK, `name`, `endpoint_url`, `endpoint_id`, `model`, `owner` (nullable = legacy/shared), `archived`, `is_incognito`, `folder`, `cwd`, `mode`, `crew_member_id` (no FK constraint), `note_scope_id` (no FK), `note_focus_task`, `last_message_at`, `message_count`, `total_*_tokens`, `total_cost_usd` | Flat single-owner container. No `parent_session_id`, no `room_id`/`channel_id`, no `visibility`/`acl`, no `harness_kind`, no `native_session_id` column, no `read_cursor`. |
| `chat_messages` (`ChatMessage`) | `:346-373` | `id` PK, `session_id` FK (`CASCADE`), `role`, `content`, `metadata` (JSON `Text`), `timestamp` (`DateTime`, default `utcnow_naive`) | **Zero relational structure:** no `parent_id`, `thread_id`, `reply_to_id`, `actor_id`/`sender_id`, `seq`, `revision`/`edited_at`, or `reaction`. Only composite index is `ix_messages_session_time(session_id, timestamp)` (`:372`). |
| `background_tool_jobs` (`BackgroundToolJob`) | `:375-389` | `id` PK, `session_id` FK (`CASCADE`), `owner`, `tool`, `query`, `rounds`, `status`, `payload`, `summary`, `message_id` | Strong durable origin + once-only delivery link. Currently hardcoded to `research` in `tick()` (`src/background_tool_jobs.py:149`). |
| `crew_members` (`CrewMember`) | `:885-907` | `id` PK, `owner`, `name`, `avatar`, `user_name`, `personality`, `model`, `endpoint_url`, `greeting`, `enabled_tools`, `session_id` FK (`SET NULL`), `is_default_assistant`, `timezone` | Persona definition linked 1:1 to a `session_id` (`uselist=False`, `:906`). No multi-session roster or agent-addressing table. |
| `scheduled_tasks` (`ScheduledTask`) | `:909-966` | `id` PK, `owner`, `prompt`, `request_authority_json`, `task_type`, `action`, `schedule`, `scheduled_time`, `scheduled_day`, `scheduled_date`, `timezone`, `trigger_type`, `trigger_event`, `trigger_count`, `trigger_counter`, `then_task_id` self-FK, `webhook_token` unique, `crew_member_id`, `precheck_command`, `precheck_authority_json`, `webhook_pass_payload`, `notifications_enabled` | Rich automation model; `character_id` retained as dead column without FK (`:945-948`). |
| `task_runs` (`TaskRun`) | `:1001-1033` | `id` PK, `task_id` FK (`CASCADE`), `status`, `result`, `error`, `tokens_used`, `steps`, `model`, `scheduled_for`, `attempt`, `retry_at` | Strong unique slot index `uq_task_runs_task_slot(task_id, scheduled_for)` (`:1032`) prevents duplicate execution across processes. |
| `notification_logs` (`NotificationLog`) | `:1036-1050` | `id` PK, `owner`, `task_name`, `task_id`, `status`, `body`, `timestamp` | Durable append-only log indexed on `(owner, timestamp)`. **No** `read_at`/`acked_at`, category/source enum, or link target. |
| `webhooks` (`Webhook`) | `:805-821` | `id` PK, `name`, `url`, `secret`, `events` (comma-separated string), `is_active`, `owner`, `last_triggered_at`, `last_status_code`, `last_error` | Only outgoing hooks; events stored as CSV rather than normalized join table. |
| `webhook_deliveries` (`WebhookDelivery`) | `:823-840` | `id` autoincrement PK, `webhook_id`, `message_id`, `event`, `attempt`, `status_code`, `error`, `duration_ms`, `will_retry`, `created_at` | Good delivery audit log; pruned per hook to `webhook_delivery_log_max`. |
| `notes` / `note_shares` / `note_versions` / `note_completions` | `:2722-2831` | `note_shares` has unique `(note_id, shared_with)` with `ON DELETE CASCADE` (`:1891-2002, 2774-2783`) and `permission` (`view` \| `edit`) | **`note_shares` is the only sharing/ACL table in the entire database.** No document sharing, calendar sharing, session sharing, or comment tables exist (`rg` across `core/database.py`). |
| `reminder_deliveries` (`ReminderDelivery`) | `:2833-2858` | Unique `(owner, source, source_id, occurrence_key)`, `channel`, `status` (`sending`\|`sent`), `delivered_at` | Exemplary cross-process idempotency receipt table. |
| `email_reply_reminders` (`EmailReplyReminder`) | `:2860-2884` | `id`, `owner`, `account_id`, `folder`, `uid`, `message_id`, `remind_at`, `done_at`, `outcome` | Object-bound reminder pattern worth generalizing. |

**`src/email_thread_parser.py`:** Confirmed (per `2026-12-19-oss-email.md`) to be a single-message quote/signature splitter (`parse_thread`, `:608`), not conversation threading. No email `thread_id` table exists in `core/database.py`.

---

### 2. Chat & Session Lifecycle (`routes/chat_routes.py`, `routes/chat_helpers.py`, `routes/session_routes.py`, `routes/history/history_routes.py`, `src/chat_processor.py`, `src/chat_handler.py`, `src/agent_loop.py`, `src/context_compactor.py`, `src/session_search.py`)

- **Scale:** `src/agent_loop.py` is 38,805 lines; `routes/chat_routes.py` is 5,587 lines; `routes/session_routes.py` is 1,896 lines; `routes/history/history_routes.py` is 1,154 lines.
- **HTTP surface (`routes/chat_routes.py`):** `/api/chat` (`:2315`), `/api/chat_stream` (`:2532`), `/api/chat/resume/{session_id}` (`:5359`), `/api/chat/stop/{session_id}` (`:5394`), `/api/chat/finish/{session_id}` (`:5401`), `/api/chat/stream_status/{session_id}` (`:5412`), `/api/inject_context/{session_id}` (`:5435`), `/api/search` (`:5450`), `/api/rewrite` (`:5474`).
- **Append & ordering:** Messages append through `Session.add_message` → `session_manager._persist_message` (`core/models.py:218-219`), or bulk-inject via `POST /session/{sid}/inject_messages` (`routes/session_routes.py:834-868`), which validates upload references and passes client metadata through `sanitize_client_message_metadata`. Single-message slash-command persistence uses `POST /api/session/{session_id}/message` (`routes/history/history_routes.py:467-487`).
- **Edit (destructive in-place):** `POST /api/session/{session_id}/edit-message` (`routes/history/history_routes.py:571-623`) overwrites `db_msg.content` in place and sets `meta['edited'] = True`. **No revision history or edit event log.**
- **Delete & truncate (hard delete):** `POST /api/session/{session_id}/delete-messages` (`:491-569`) and `POST /api/session/{session_id}/truncate` (`:401-465`) permanently delete rows from `chat_messages` (also pruning matching SFT trace rows). No soft-delete/tombstone mechanism.
- **Fork (linear prefix copy, not DAG):** `POST /api/session/{session_id}/fork` (`routes/history/history_routes.py:825-900`) resolves `keep_count` (or `before_msg_id` / `through_msg_id`), creates a brand-new `Session` named `\u2ADD {source.name}`, and copies `source.history[:keep_count]` with shallow-copied metadata dicts (carefully preventing `_db_id` mutation across source and fork, `:877-883`). **Gaps:** No `parent_session_id` / `fork_point_msg_id` recorded, and `rag=False`, `mode`, `note_scope_id`, `note_focus_task`, `crew_member_id` are not inherited (`:864-872`).
- **Compaction (non-destructive marker):** `POST /session/{session_id}/compact` (`routes/session_routes.py:1285-1404`) rejects active runs (`_reject_compact_during_active_run`), summarizes `older` via utility LLM, and calls `session_manager.insert_message_at()` (`core/session_manager.py:404-470`) to insert a `system` message with `metadata.compacted = True` and `COMPACTION_RECORD_KEY` (`src/context_compactor.py:924-952`). `compaction_view()` (`core/models.py:68-94`) builds the model-facing slice (prior non-compaction system messages + latest summary record + messages after it) while preserving the full transcript. **Ordering fragility:** Because `chat_messages` has no `seq` column, `insert_message_at` computes a midpoint timestamp (`gap / 2`, minimum `1 µs`) between neighbors, falling back to `prev_time` when the gap is `< 2 µs` (`core/session_manager.py:452-461`).
- **Context assembly & windowing:**
  - `Session.get_context_messages()` (`core/models.py:229-281`) filters out `metadata.source == "slash"`, expands `background_tool_result` entries via `untrusted_context_message`, restores `reasoning_content` for the *latest* stopped thinking-only assistant message, and promotes resolved chat-session approval grants close to the latest user turn.
  - `src/chat_handler.py:364-366` truncates `session.history` in memory to `MAX_CONTEXT_MESSAGES = 90` (`src/constants.py:135`). (No other module references `MAX_CONTEXT_MESSAGES`.)
  - `src/chat_processor.py:39-84` builds web-search query context from the last 4 turns capped at 500 chars each, stripping `<think>` tags.
- **Note-scoped & object-bound sessions:** `sessions.note_scope_id` and `sessions.note_focus_task` (`core/database.py:287-291`, managed solely server-side by `core/note_agent_scope.py:5-9, 235, 261-262`) bind a chat session to one note and an optional checklist item. `routes/chat_routes.py:2898-2942` enforces that scope on every turn. For documents, `active_doc_id` is accepted from the client with an owner check (`routes/chat_routes.py:3261-3298`), even rebinding `doc.session_id` across sessions of the same owner.
- **Crew binding:** `sessions.crew_member_id` (`core/database.py:307`) and `scheduled_tasks.crew_member_id` (`:944`) link to `crew_members.id`, though `routes/chat_routes.py` does not reference `crew_member_id` directly (persona/task wiring lives in `src/task_scheduler.py:367, 2390, 2611, 3698` and `routes/assistant_routes.py:133-289`).
- **Search (`src/session_search.py`):**
  - Uses FTS5 (`_search_fts`, `:326-387`) joined with `chat_messages` and `sessions`, filtered by `owner` and `archived`, explicitly excluding `SFT trace batch%`.
  - **Two baseline defects:** (1) When `_search_fts` returns results, `search_session_messages` unconditionally *also* runs full-table `_search_like` (`:426-446`) to merge hits — defeating FTS performance gains. (2) `_context_for_message` queries `timestamp < msg.timestamp` and `timestamp > msg.timestamp` (`:173-201`), silently skipping any neighbor sharing an identical timestamp.

---

### 3. Multi-Model Group Chat (`static/js/group.js`, `routes/session_routes.py`)

Verified against `efeee73` (extends item 10 of `2026-12-16-frontend-responsibility-audit.md` with exact mechanics and defects):

- **Session topology & visibility:** `startGroup()` (`static/js/group.js:592-695`) creates 1 parent session (`[GRP] <names>`, `:599-609`) plus `N` per-model participant sessions (`[GRP] <display>`, `:622-642`) via `POST /api/session` with `skip_validation=true`. Parent ID is stored only in `localStorage['odysseus-group-sessions']` (`:612-614`) for sidebar icon rendering (`static/js/sessions.js:780`). **Backend `_is_hidden_session_name()` (`routes/session_routes.py:369-379`) does NOT hide `[GRP]` sessions**, so participant sessions leak into API session lists and search results.
- **Single-slot `localStorage` state:** `GROUP_STATE_KEY = 'odysseus-group-state'` (`:22, 980-1007`) holds one global object (`active`, `mode`, `models`, `participantSessions`, `parentSessionId`, `roundRobinIdx`). Two group chats cannot coexist cleanly, and switching to any other session triggers `stopGroup()` (`static/js/sessions.js:2474, 2603`, `static/js/presets.js:709, 806`), which **deletes `GROUP_STATE_KEY`** (`:703`). Note also a default mismatch: module init defaults `_mode = 'round-robin'` (`:19`), while `restoreState()` falls back to `'parallel'` (`:998`).
- **System prompt injection & same-model collision:** Each participant session receives a system prompt via `POST /api/session/{sid}/inject_messages` (`:666-670`). `otherNames` filters with `x.mid !== m.mid` (`:646`), so **two characters running the same model ID omit each other** from their peer lists.
- **Turn modes & HTTP fan-out:**
  - **Parallel (`_sendParallel`, `:752-767`):** Launches all `N` `/api/chat_stream` requests simultaneously via `Promise.allSettled`, then calls `_syncAllResponses()` (`:818-839`).
  - **Round-robin (`_sendRoundRobin`, `:769-815`):** Fisher–Yates shuffles turn order every message (`:775-779`; `_roundRobinIdx` is dead compatibility state), streams one participant at a time, and immediately injects its reply into the other `N-1` sessions before calling the next participant.
  - **Total POSTs per round:** `1` (user msg → parent, unawaited `:716`) + `N` (`/api/chat_stream`, `:857`) + `N` (assistant reply → parent, unawaited `:967`) + `N*(N-1)` (peer sync `/inject_messages`, sequential `await` inside nested loops, `:798, 826`) = **`N² + N + 1` POSTs**. (For 8 max participants, `:109`, that is **73 HTTP requests per turn**.)
- **Verified `<think>` leakage:** `_streamToHolder()` wraps `json.thinking` chunks directly into `<think>...</think>` inside `accumulated` (`:896-901`) and assigns `holderEl.dataset.raw = accumulated` (`:961`). Both `_sendRoundRobin` (`:793, 804`) and `_syncAllResponses` (`:820, 832`) inject `dataset.raw` **verbatim without stripping `<think>`**, sending one model's private reasoning chain as `role: 'user'` content (`[${name}]: <think>...</think>...`) to every other participant — and also saving it verbatim to the parent session (`:971`).
- **Role distortion & causality inversion (round-robin):** Peer responses are injected with `role: 'user'` and text-prefix masquerading (`[${name}]: ${response}`, `:803-805`). Because participant `k` receives peers' replies for the *current* round before `/api/chat_stream` sends the user's `msg` (`:848`), participant `k`'s prompt history contains `[peer_0]: <answer to msg>` **before** `user: msg` (consecutive `user` messages with reversed causality).
- **Abort & failure modes:**
  - `stopGroup()` (`:697-704`) only calls browser `AbortController.abort()`; it **never calls `POST /api/chat/stop/{sid}`**, so detached server runs in `src/agent_runs.py` keep executing and mutating participant histories!
  - `_syncAllResponses()` silently swallows network errors (`catch (e) { /* silent */ }`, `:836`); parent session writes ignore errors (`.catch(() => {})`, `:720, 974`); closing the tab mid-round leaves parent and participant sessions permanently diverged.
  - Multi-tab open has no lock or broadcast synchronization; concurrent tabs fight over `GROUP_STATE_KEY` and participant histories.

---

### 4. Streaming, Replay & Realtime Transport

**FastAPI WebSocket check:** **Zero** server WebSocket routes exist in `routes/`, `src/`, `core/`, `app.py`, or `main.py` (`rg` returned only a comment in `routes/chat_routes.py:2056` and the loopback CDP client in `src/browser_identity.py:295-357`).

**All backend SSE endpoints (`media_type="text/event-stream"`):**
1. `POST /api/chat_stream` (`routes/chat_routes.py:2532, 5330, 5345`) — detached via `agent_runs.start` + `subscribe`.
2. `GET /api/chat/resume/{session_id}` (`routes/chat_routes.py:5359-5388`) — replay/live attach with optional `?since=N`.
3. `POST /api/rewrite` (`routes/chat_routes.py:5474, 5585`) — inline rewrite stream.
4. `GET /api/research/stream/{job_id}` (`routes/research/research_routes.py:747-751`) — server-side polling loop yielding diffs.
5. `GET /api/editor/bridge/events` (`routes/editor_agent_routes.py:1592-1611`) — owner-scoped command push stream for image editor.
6. `POST /api/email/ai-reply` (`stream: true`) (`routes/email/email_routes.py:7380-7399`) — streaming email draft generation.
7. `routes/shell_routes.py:1244, 1265, 1268, 1366` — shell/command SSE output.
8. `routes/model_routes.py:2366, 2404, 2857` — model probe / stream endpoints.

**`src/agent_runs.py` (detached run manager):**
- **Strengths:** Per-session `_Run` holding `deque(maxlen=buffer_max)` (`:91-101`), `next_seq` / `first_seq` monotonic run-local sequence numbers (`:101, 114-117`), `replay_lossy` marker when trimmed (`:195-200, 332-338`), `id: <seq>` prefix in cursor mode (`:323-329`), `X-Odysseus-Run-Id` identity binding on `stop` / `request_finish` / `subscribe` (`:349-352, 435-460`), 10 s SSE comment heartbeats (`_HEARTBEAT_SECONDS = 10.0`, `:59, 409-417`), transitive predecessor drain barrier on rapid double-send (`:232-233, 261-265`), and atomic JSON crash-recovery markers (`DATA_DIR/agent_runs_inflight/<run_id>.json`) already carrying `harness_kind: "native"` and `native_session_id: None` (`:491-537, 595-657`).
- **Gaps & bugs verified in code:**
  - **Single-process in-memory dict (`_RUNS`, `:120`):** Cannot survive process restart or route across multiple workers/replicas.
  - **Eviction window unreachable from `/resume`:** Finished runs stay buffered for `_EVICT_GRACE_S = 180` (`:126, 150-171`), *but* `GET /api/chat/resume/{session_id}` calls `agent_runs.get_active_run(session_id)` (`routes/chat_routes.py:5365`), which returns `None` once `status != AGENT_RUN_RUNNING` (`src/agent_runs.py:208-211`) — returning HTTP 404 right after completion!
  - **Client does not use cursor mode:** `static/js/chat.js:6635` calls `GET /api/chat/resume/${sessionId}` with **no `?since=` parameter**, so replay-from-cursor is never used by the UI.
  - **Single run per session:** `_RUNS` is keyed by `session_id` (`:120, 317`), so starting a second run in a session cancels the first (`:299-314`). No concurrent sub-runs or topic-scoped runs inside one session.
  - **No event envelopes stored:** Buffer stores raw serialized SSE frame strings, not typed `HarnessEvent` objects.
  - **Setting-backed buffer bound:** `agent_run_event_buffer_max` defaults to `200_000` (clamped `[1_000, 10_000_000]`, `:64-67, 79-88`).

**`static/js/chatStream.js` (362 lines):**
- Handles `odysseus:tool-approval` synthetic click interception (`:18-39`) and `handleUIControl()` DOM mutations for `ui_control` SSE events (`toggle`, `set_mode`, `switch_model`, `set_theme`, `create_theme`, `highlight`, `open_panel`, etc., `:45-200`). Not a generic event client or multiplexed subscriber.

**`src/event_bus.py` (168 lines):**
- **Strictly a counter-only `ScheduledTask` trigger bus**, NOT a pub/sub event bus: `fire_event(event_name, owner)` (`:38-53`) takes no event payload, no correlation ID, and has no in-process or client subscriber registry.
- Schedules `_handle_event` via `loop.call_later(1.0, ...)` (`:50`) — a hardcoded 1 s delay outside the HTTP flush window.
- `_resolve_event_owner()` (`:56-79`) falls back to reading `AUTH_FILE` and picking the first `is_admin=True` user (or first user) for ownerless events.
- **Strength worth keeping:** `_advance_trigger_counter()` (`:82-121`) uses atomic conditional SQL `UPDATE` statements (`counter + 1 >= threshold`) so concurrent handlers cannot lose counts or double-fire, and persists `next_run = now` before calling `_task_scheduler.run_task_now(task_id)` (`:152-159`).

**Client-side polling vs `EventSource` inventory (`static/js/` and `frontend/src/`):**
- Only **two** `EventSource` consumers exist across the entire frontend:
  - `static/js/research/jobs.js:366` (`/api/research/stream/${job.id}`)
  - `static/js/editor/editor-bridge.js:25` (`/api/editor/bridge/events?session=...`)
- **Zero** browser `WebSocket` clients exist.
- Steady background polling loops verified at `efeee73`:

| File:Line | Interval | Purpose |
| --- | --- | --- |
| `static/js/backgroundToolJobs.js:124` | `3000 ms` | `/api/research/chat-jobs/{sid}` (skipped when hidden) |
| `static/js/sessions.js:3015, 3038` | `5000 ms` | Research status poll per session |
| `static/js/chat.js:6506` | `5000 ms` | Stall watchdog (`_probeStaleLocalStream`) |
| `static/js/tasks.js:3472` | `30000 ms` | `/api/tasks/notifications` (destructive pop) |
| `static/js/features/notes/application/reminders.js:125` | `30000 ms` | Note reminders check (also duplicated at `frontend/src/features/notes/application/reminders.js:125`) |
| `static/js/emailInbox.js:303` | `60000 ms` | Email unread count refresh |
| `static/js/research/jobs.js:82, 85` | `60000 ms` | Active research jobs poll |
| `static/js/calendar/reminders.js:113` | `60000 ms` | Legacy calendar reminder poller (noted dead in `EXECUTION_PLAN.md:38`, still present) |
| `static/js/features/notes/index.js:275` | `NOTES_REFRESH_MS` | Notes list refresh (mirrored in `frontend/src/features/notes/index.js:275`) |
| `static/js/cookbookRunning.js:4119`, `static/js/cookbook.js:3789`, `static/js/cookbookServe.js:2202` | (timers) | Model server status / VRAM polling (exact intervals not re-read in this pass) |

*(Plus UI-only animation/clock `setInterval` timers in `chat.js`, `chatRenderer.js`, `compare/*`, `calendar.js`, `tasks.js`, `spinner.js`, `researchSynapse.js`, `modalManager.js`, `censor.js`.)*

---

### 5. Async Work, Notifications, Reminders, Webhooks & Approvals

| Subsystem | Verified Strengths | Verified Gaps / Risks |
| --- | --- | --- |
| **Background tool jobs** (`src/background_tool_jobs.py`) | Durable `BackgroundToolJob` rows; owner verified on `register`/`list_for_chat`/`tick` (`:60, 87, 161, 186`); deterministic `uuid.uuid5` message ID for once-only delivery (`:188-199`); `untrusted_context_message` framing on context replay (`:35-36`); idle-guarded delivery (`:158, 182`); `strip_thinking` applied to summaries (`:179`). | `tick()` runs under process-local `asyncio.Lock` (`:46, 140`); only `tool == 'research'` is polled (`:149`); browser discovers completed jobs via 3 s polling (`static/js/backgroundToolJobs.js:124`) rather than push. |
| **Reminders** (`src/reminders/{delivery,receipts,scheduler}.py`, `routes/reminder_routes.py`) | Shared `Provider` registry for calendar + email reply reminders (`scheduler.py:59-99`); DB-backed `reminder_deliveries` unique constraint with atomic `claim`/`confirm`/`release` + stale-claim takeover (`receipts.py:68-111`); configurable scan interval, claim timeout, and retention (`scheduler.py:34-36`, `receipts.py:31-36`). | `delivery.py:98-120` layers a **second** dedupe store on disk (`DATA_DIR/note_pings_<slug>.json`, 25 min window) next to SQLite receipts. Browser channel still pushes into `TaskScheduler._pending_notifications` (`delivery.py:459-461`). `POST /api/reminders/test` requires admin or single-user (`routes/reminder_routes.py:40-44`). |
| **Notifications** (`routes/task/task_routes.py`, `src/task_scheduler.py`) | Strict owner scoping prevents cross-tenant drain (`task_routes.py:695-698`, `task_scheduler.py:869-879`). Durable `NotificationLog` copy is written alongside the live queue (`task_scheduler.py:833-847`). Non-consuming `GET /api/tasks/notification-logs` already exists (`task_routes.py:701-727`). | `GET /api/tasks/notifications` (`:690-699`) calls destructive `pop_notifications()` on an in-memory list capped at `_MAX_PENDING_NOTIFICATIONS = 50` (`task_scheduler.py:853-879`). Multiple tabs/devices race for delivery. `NotificationLog` lacks read/unread watermarks (`read_at`/`seen_at`) or client cursors. |
| **Outgoing webhooks** (`src/webhook_manager.py`, `src/webhook_signing.py`) | Standard Webhooks HMAC-SHA256 (`webhook-id`, `webhook-timestamp`, `webhook-signature`, `whsec_` prefix, `hmac.compare_digest` verify, `webhook_signing.py:1-96`); DNS-resolved private-IP blocking + `_PinnedAsyncTransport` + `follow_redirects=False` (`webhook_manager.py:154-174, 554-565`); bounded retries with `Retry-After` via `TaskRetryStrategy` (`:95-146`); owner-filtered delivery via `webhook_receives_event` (`:540`); `WebhookDelivery` audit log (`:606-622`). | Only 4 `ALLOWED_EVENTS` (`session.created`, `chat.completed`, `chat.message`, `webhook.test`, `:26-31`). Delivery tasks are spawned in-memory (`_spawn_tracked`, `:544`), so pending retries are lost on restart. |
| **Inbound task webhooks** (`src/task_webhook_queue.py`) | Dedupe by standard delivery-id headers (`x-github-delivery`, `x-webhook-id`, `idempotency-key`, etc.) or SHA-256 of body (`:54-62, 139-151`); configurable cap/debounce/payload truncation (`:38-44, 64-66`); payload wrapped with `untrusted_context_message(..., arm_tool_gate=True)` (`:131-136`). | Queue is process-local memory only (`:15-16`); waiting triggers vanish on restart. Scoped exclusively to `ScheduledTask`, not general rooms/threads. |
| **Tool approvals** (`src/tool_approvals.py`) | SHA-256 digest binds owner, session, run, tool, exact content, workspace, doc version/digest, selected tools, `RequestAuthority`, and typed Wave-3 resource operations (`:116-164`); thread-safe single-claim consumption (`:365-384`); TTL expiration (`DEFAULT_APPROVAL_TTL_SECONDS = 600`, `:42`); `max_pending = 2048` (`:43`). | **In-memory only** (`ToolApprovalStore._pending`, `:398`); pending approval cards cannot survive a restart or be answered from another worker. Native approvals remain turn-ending (per ADR `0001`). |

---

### 6. Harness & Runtime Foundation (`src/harness/*`, `src/agent_runtime/*`, ADRs `0001` & `0002`)

**Current implementation status (verified at `efeee73`):**
- `src/harness/` contains 9 modules: `contract.py`, `events.py`, `capabilities.py`, `interactions.py`, `registry.py`, `transcript.py`, `handoff.py`, `usage.py`, and `adapters/native.py`.
- **Adoption check:** **Zero** files outside `src/harness/` import `src.harness` today. Per ADRs `0001` and `0002`, `NativeHarness.start_session` still fails at `prepare`, and `build_handoff` has no chat-path callers yet.
- Key contracts ready for reuse:
  - `HarnessEvent`, `EventKind` (17 kinds + `extension`), `EventScope` (foreground/turn vs background), `TurnOrigin`, `is_terminal`, `is_liveness`, `belongs_to_turn`, `native_sse_frame` (`src/harness/events.py:40-81, 192-232, 485`).
  - `PermissionRequest`, `QuestionRequest`, `PlanReviewRequest`, `InteractionDecision`, `deny_all_resolver`, `checked_decision`, `ToolApprovalBridge` (`src/harness/interactions.py:59-179`).
  - `HarnessKind` (closed enum), `CloseReason`, `StartStage`, `HarnessStartOptions` (with separate `task_id` vs `native_session_id`), `TurnInput`, `HarnessSession`, `Harness`, `undeclared_overrides` (`src/harness/contract.py:49-290`).
  - `HarnessRegistry` with isolated `retire_kind` fault containment (`src/harness/registry.py:110-233`).
  - `EntryKind`, `TranscriptEntry`, `Transcript`, `from_session_messages`, `to_message_dicts`, `to_chat_messages` (`src/harness/transcript.py:40-352`).
  - Deterministic `build_handoff` consuming optional `ActionJournal` receipts and effect log paths (`src/harness/handoff.py`, ADR `0002`).
- Key `src/agent_runtime/` primitives ready for reuse:
  - `RequestAuthority` (`authority.py`), `digest` / `artifact_identity` (`identity.py`), typed resource refs including `OwnedResource`/`OwnedScope` covering `documents`, `threads`, `attachments`, `notes`, `memory`, `vault` (`resources.py:663-744`), `owned_resources.py` (pre-execution selector resolution), `ActionJournal` (`journal.py:65`), `EffectLog` (`effect_log.py`), `effects.py` (`ResourceRef` claim/outcome/observation/verification separation), `savepoints.py` (shadow-git per-turn undo/reapply), `runtime_selection.py` (`COMPACT_PREVIEW_MODE`).

**How a foundational communication layer should compose with (not duplicate) them:**
1. **Treat `Session` as a concrete binding/thread view — NOT the only container.** Keep `sessions` intact for upstream/UI compatibility while introducing an optional `Channel`/`Room`/`Topic` (or `ConversationSpace`) layer above or referencing `Session`, and binding `HarnessSession`s (`task_id` + `harness_kind` + `native_session_id`) to threads rather than conflating user room, agent turn, and model context into one row.
2. **Adopt `HarnessEvent` as the canonical event payload inside streams & journals.** Store typed `HarnessEvent` dicts (with `seq`, `turn_generation`, `attempt_token`, `scope`, `origin`, `source`) inside a durable replay log modeled after `src/agent_runtime/effect_log.py` rather than inventing a parallel event schema; project `native_sse_frame()` for the legacy UI.
3. **Unify interactive cards on `InteractionRequest` / `ToolApprovalBridge`.** Do not build a second approval or plan-review protocol for multi-agent rooms; route permission, question, and plan-review cards through `src/harness/interactions.py` backed by `ToolApprovalStore` (made durable if cross-restart approvals are required), enforcing ADR `0001`'s rule that approvals in history are never new permission.
4. **Reuse `Transcript` & `build_handoff` for context sharing between agents and harnesses.** When passing thread context to a peer agent, sub-agent, or switched harness, serialize via `src/harness/transcript.py` and condense deterministically via `src/harness/handoff.py` (never raw string-concatenated `[Name]: <think>...` copies).
5. **Preserve `OwnedResource` (`threads` namespace) & `note_agent_scope` patterns.** Extend `OWNED_TOOL_NAMESPACES` (`src/agent_runtime/resources.py:730-737`) for any new communication resources (rooms, topics, subscriptions) and follow `core/notes_sharing.py`'s rule that ACL/sharing mutations are human-only actions, never callable by prompt-exposed tools.
6. **Reuse `ActionJournal` & `EffectLog` for deterministic side-effect truth.** Communication messages carry untrusted text; authoritative claims about sent messages, webhooks, or tool runs belong in `ActionJournal`/`EffectLog`, never parsed from assistant prose.

---

### 7. Other Existing Communication-Adjacent Code

- **Agent-to-agent tool (`src/agent_tools/session_tools.py:185-275`):** `send_to_session(content, session_id, owner)` enforces exact owner matching (`:221-222`) and supports offline fixture inspection (`:232-248`), then runs a **blocking, stateless `llm_call_async`** (`:251-255`) — no tool loop, no crew personality, no `agent_runs` lifecycle, no streaming, no recursion/cycle cap — appends raw `ChatMessage("user", message)` / `ChatMessage("assistant", response)` with **no sender metadata** (`:258-259`), and truncates the returned string at `_SEND_RESPONSE_MAX_CHARS = 10000` (`:25, 262-263`).
- **Owner-scoped RPC-over-SSE bridge (`routes/editor_agent_routes.py:1381-1433, 1545-1625`, `static/js/editor/editor-bridge.js:1-50`):** Surprisingly clean pattern for bidirectional server→browser→server command dispatch: owner-scoped `_scoped(session, owner)` subscriber queues (`asyncio.Queue`), command IDs mapped to `asyncio.Future` with timeout & `429 max_pending` backpressure, SSE push via `/api/editor/bridge/events`, and owner-checked reply resolution via `POST /api/editor/bridge/result`. Currently in-memory and editor-specific, but directly illustrates the missing server-to-client command/response pattern.
- **Email (`routes/email/email_routes.py`, 8,460 lines; `src/email_thread_parser.py`):** Per `2026-12-19-oss-email.md`, email has no conversation threading table (`parse_thread` only splits quoted replies in one body), uses polling only (no `IDLE`), and streams AI drafts via an ad hoc SSE queue (`routes/email/email_routes.py:7380-7399`). `Document.source_email_*` (`core/database.py:414-417`) and `EmailReplyReminder` (`:2860-2884`) show good object-provenance links back to external messages.
- **Deep research (`src/deep_research.py`, `routes/research/research_routes.py:710-751`):** `DeepResearcher` runs background jobs whose SSE endpoint (`/api/research/stream/{job_id}`) polls in-memory `research_handler` state on `_POLL_DELAY_SECONDS` and emits JSON diffs (`payload != last_payload`). Combined with `BackgroundToolJob` it provides durable completion delivery back to the origin chat.

---

## Baseline Capability & Gap Inventory

| Communication Primitive | Current Theseus Location | Status | Concrete Debt / Opportunity | Cross-Ref |
| --- | --- | --- | --- | --- |
| **Container / Channel / Room** | `sessions` (`core/database.py:232-308`) | **Weak** | Single flat owner-scoped `Session`; no Room/Channel grouping; group chats hack `[GRP]` title prefixes (`static/js/group.js:599, 625`). | Phase 2 / Audit #10 |
| **Topic / Sub-topic** | `sessions.folder`, `/api/conversations/topics` (`routes/history/history_routes.py:902`) | **Missing** | Folders are coarse UI labels; no first-class Topic/sub-stream inside a room or session. | Phase 2 / Phase 4 |
| **Thread / Reply-to** | None (`src/email_thread_parser.py:608` is quote-splitting only) | **Missing** | No `thread_id`, `parent_id`, or `reply_to_id` on `ChatMessage` (`core/database.py:346-373`) or email index. | `2026-12-19-oss-email.md` §5 |
| **Message Tree / DAG Branching** | `POST /api/session/{id}/fork` (`routes/history/history_routes.py:825-900`) | **Weak** | Prefix-copies messages into an unlinked `Session` (drops `rag`, `mode`, `note_scope_id`, `crew_member_id`); edits mutate in place; deletes are hard deletes. | Phase 2 / ADR `0002` |
| **Actor / Agent Identity & Masquerade** | `ChatMessage.role`, `CrewMember` (`core/database.py:360, 885`), `group.js:804` | **Weak** | No `actor_id`/`sender_type`/`origin_session_id` column. Group chat masquerades peers via `[Name]: ` inside `role: 'user'`. `send_to_session` stamps zero sender metadata. | Phase 2–3 / Audit #10 |
| **Ordering & Monotonic Sequence** | `ChatMessage.timestamp` (`ix_messages_session_time`, `core/database.py:365, 372`), `agent_runs.next_seq` (`src/agent_runs.py:101`) | **Weak** | Persisted messages lack a monotonic `seq` (forcing `1 µs` midpoint hacks in `insert_message_at` and causing equal-timestamp context gaps in search). Monotonic `seq` exists only in-memory inside `agent_runs`. | Phase 2 / Phase 4 |
| **Resumable Stream / Replay** | `src/agent_runs.py:341-432`, `routes/chat_routes.py:5359-5388` | **Partial** | Strong in-memory `deque` + `since_seq` + `replay_lossy` + heartbeats, *but* single-process only, `/resume` returns 404 after run completion despite 180 s grace buffer, and `chat.js:6635` omits `?since=`. | Phase 3–4 / ADR `0001` |
| **Per-User Push / Presence / Typing** | None (only per-job SSE + 9 polling loops) | **Missing** | No per-user multiplexed SSE/WebSocket stream, no presence, no typing indicators, no cross-tab event sync. | Phase 2–4 / Audit #29 |
| **Read / Processed Watermarks** | `NotificationLog` (`core/database.py:1036`), `pop_notifications` (`src/task_scheduler.py:856`) | **Missing** | Live queue is destructive read-and-clear; `NotificationLog` has no `read_at`/`acked_at` cursor; no per-user/per-agent message read watermark. | Phase 2 / Audit #6 |
| **ACL / Sharing / Object-Binding** | `core/notes_sharing.py`, `note_shares` (`core/database.py:2774`), `note_scope_id` (`:287`), `OwnedScope` (`src/agent_runtime/resources.py:684`) | **Partial** | Notes sharing and `note_scope_id` are strong blueprints, *but* zero sharing exists for sessions, documents, calendars, or rooms. | Phase 4 / Audit #1 |
| **Interactive Approvals / Cards** | `src/tool_approvals.py`, `src/harness/interactions.py` | **Partial** | Exact-action sealing + single-claim semantics are strong; `ToolApprovalBridge` exists. *Gaps:* in-memory only, native approvals are turn-ending, plan approval is browser `localStorage` (`odysseus-active-plan`). | Phase 3 / ADR `0001` / Audit #11 |
| **Async Delivery / Notifications** | `src/background_tool_jobs.py`, `src/reminders/`, `src/task_scheduler.py` | **Partial** | `BackgroundToolJob` (`uuid5` once-only) and `reminder_deliveries` receipts are strong; task notifications still suffer destructive pop race and dual JSON/DB dedupe in `reminders/delivery.py`. | Phase 2 / Audit #6 |
| **Search / Narrow Filtering** | `src/session_search.py`, `chat_messages_fts` (`core/database.py:3458-3545`) | **Partial** | FTS5 triggers + owner/archive filters exist, *but* always runs redundant `LIKE` merge after FTS hits, lacks sender/topic/thread/has-attachment narrow operators, and breaks on tied timestamps. | Phase 2 / Phase 4 |
| **External Webhooks / Federation** | `src/webhook_manager.py`, `src/webhook_signing.py`, `src/task_webhook_queue.py` | **Partial** | Standard Webhooks HMAC + IP pinning + retry audit log are strong, *but* only 4 outbound event types, in-memory retry/inbound queues, no inbound room messaging or federation protocol. | Phase 4 / Phase 10 |
| **Harness Event Envelope & Handoff** | `src/harness/` (`events.py`, `transcript.py`, `handoff.py`) | **Partial** | Well-designed, tested standalone contracts implementing ADRs `0001` & `0002`, *but* **zero callers outside `src/harness/`** today. | Phase 3 / ADRs `0001`, `0002` |
| **Group / Multi-Agent Orchestration** | `static/js/group.js`, `src/agent_tools/session_tools.py:185` | **Weak** | Browser-driven `N²+N+1` fan-out with `<think>` leakage, no stop propagation, single `localStorage` slot; `send_to_session` is blocking, stateless, unattributed, and has no cycle guard. | Phase 2–4 / Audit #10 |

---

## Multi-Agent & Autonomous Workflow Readiness Assessment

Qualitative baseline scores (1 = absent/broken, 5 = production-ready for autonomous multi-agent work):

| Dimension | Score | Evidence-Backed Assessment |
| --- | --- | --- |
| **(a) Agent coordination** | **1.5 / 5** | Only two primitives exist: client-side `group.js` (`N²` fan-out, `<think>` leakage, no stop propagation) and blocking stateless `send_to_session` (no tool loop, no actor identity, no cycle/depth limit). No orchestrator, supervisor, mailbox, or room protocol. |
| **(b) Context isolation** | **3.0 / 5** | Strong owner isolation across sessions/notes/docs/webhooks/search; `note_scope_id` and `OwnedScope` provide tight object binding; `untrusted_context_message` separates external data. Weakened by `<think>` leakage across group peers, unhidden `[GRP]` sessions, and shared global `localStorage` keys (`odysseus-group-state`, `odysseus-active-plan`). |
| **(c) Asynchronous execution** | **3.0 / 5** | `agent_runs.py` detached drains, `BackgroundToolJob` durable once-only delivery, `TaskRun` unique slot claims, and `reminder_deliveries` receipts are genuinely solid. Held back by process-local in-memory state (`_RUNS`, `ToolApprovalStore`, `task_webhook_queue`, `editor_agent_routes` pending futures), missing per-user push, and single-run-per-session limit. |
| **(d) Information sharing** | **2.0 / 5** | `core/notes_sharing.py` is a strong ACL model for notes only, and `src/harness/handoff.py` can share context deterministically *once wired*. Today, sessions/docs/calendars cannot be shared across users, agents have no shared blackboard/room/topic, and `group.js` duplicates full text `N-1` times across hidden sessions. |
| **(e) Deterministic state management** | **3.5 / 5** | The strongest area in `src/agent_runtime/` and `src/harness/`: `ActionJournal`, `EffectLog` (`flock`+`fsync`), `savepoints.py`, `ToolApprovalStore` SHA-256 digests, `build_handoff` (zero-LLM, clock-free), `reminder_deliveries`, and `uq_task_runs_task_slot`. Eroded in chat storage by missing `seq` numbers, in-place message edits, non-atomic client-driven group sync, and unpersisted queues. |
| **(f) Resource efficiency** | **2.0 / 5** | `group.js` performs `N² + N + 1` HTTP POSTs and stores `N` duplicate transcript copies per round; `session_search` runs `LIKE` scans even when FTS5 succeeds; frontend runs ~9 steady polling loops instead of one multiplexed push stream; `routes/email` and `src/deep_research.py` rely on polling. |

---

## Preservation & Non-Duplication Checklist

Any future communication architecture **MUST reuse or compose with** these existing modules rather than replacing or duplicating them:

- [ ] **`src/harness/events.py`** — Canonical `HarnessEvent`, `EventKind`, `EventScope`, `TurnOrigin`, and `native_sse_frame` compatibility projection.
- [ ] **`src/harness/contract.py` & `src/harness/registry.py`** — `HarnessKind`, `CloseReason`, `HarnessStartOptions` (`task_id` vs `native_session_id`), capability negotiation, fault-isolated `retire_kind`.
- [ ] **`src/harness/interactions.py` & `src/tool_approvals.py`** — Unified `InteractionRequest` / `InteractionDecision` / `ToolApprovalBridge` backed by sealed exact-action `ToolApprovalStore` (history never grants permission).
- [ ] **`src/harness/transcript.py` & `src/harness/handoff.py`** — Canonical transcript interchange and deterministic, clock-free `build_handoff` (present summaries, never delete stored messages).
- [ ] **`src/agent_runtime/resources.py` & `src/agent_runtime/owned_resources.py`** — `OwnedResource` / `OwnedScope` / `OWNED_TOOL_NAMESPACES` (`threads` namespace) and pre-execution selector resolution.
- [ ] **`src/agent_runtime/journal.py`, `src/agent_runtime/effect_log.py`, `src/agent_runtime/effects.py`** — `ActionJournal`, `flock`+`fsync` append-only log pattern, and claim/outcome/observation/verification separation.
- [ ] **`core/notes_sharing.py`** — Reference ACL/capability matrix, owner-only field guard, collaborator-private field stripping, and human-only sharing mutation policy (`SHARING_UI_ONLY_ERROR`).
- [ ] **`core/note_agent_scope.py`** — Server-side immutable object-scoping pattern (`note_scope_id`, `note_focus_task`).
- [ ] **`src/background_tool_jobs.py`** — Deterministic `uuid.uuid5` once-only idle delivery and `untrusted_context_message` framing.
- [ ] **`src/reminders/receipts.py` & `src/reminders/scheduler.py`** — Unique-constraint atomic `claim`/`confirm`/`release` receipt table and pluggable `Provider` registry.
- [ ] **`src/webhook_signing.py` & `src/webhook_manager.py`** — Standard Webhooks HMAC-SHA256 signing, `_PinnedAsyncTransport` SSRF protection, and `WebhookDelivery` audit log.
- [ ] **`src/task_webhook_queue.py`** — Delivery-id / SHA-256 dedupe rules and `trigger_input_message(..., arm_tool_gate=True)`.
- [ ] **`core/migrations.py`** — `schema_migrations` ledger, downgrade protection, pre-migration backups, and `@register_migration`.
- [ ] **`src/agent_runs.py`** — Detached drain lifecycle, `X-Odysseus-Run-Id` fencing, `replay_lossy` cursor semantics, and `agent_runs_inflight` crash markers (extend to durable/typed events rather than discarding).
- [ ] **`src/event_bus.py` (`_advance_trigger_counter`)** — Atomic SQL counter update for threshold-triggered `ScheduledTask` rules.
- [ ] **`routes/editor_agent_routes.py` bridge pattern** — Owner-scoped SSE push + `id`-correlated future resolution (for live client RPCs).

---

## Open Questions & Unverified Items

1. **Runtime verification not performed:** This audit is strictly read-only source inspection. No server, database, browser, or pytest suite was executed. Multi-tab race conditions, WAL lock contention under concurrent agent fan-out, and crash-recovery marker replay were inferred from code, not reproduced live.
2. **Discrepancies with older docs spotted at `efeee73`:**
   - `2026-12-16-frontend-responsibility-audit.md` item 6 cites `task_routes.py:594`; at `efeee73`, `GET /api/tasks/notifications` is at `routes/task/task_routes.py:690-699`, and a non-consuming `GET /api/tasks/notification-logs` already exists at `:701-727` (still without read watermarks).
   - `static/js/calendar/reminders.js:113` (60 s poller) remains on disk, matching `EXECUTION_PLAN.md:38`.
   - Exact polling intervals for `cookbookRunning.js:4119`, `cookbook.js:3789`, `cookbookServe.js:2202`, and `NOTES_REFRESH_MS` in `features/notes/index.js:275` were not re-read in this pass.
3. **Uninspected internals of `src/agent_loop.py` (38,805 lines):** Only targeted `rg` lookups were performed (`send_to_session`, tool family sets). Detailed turn-internal message buffering, approval suspension/resumption, and SSE frame emission order inside `agent_loop.py` warrant a focused pass when wiring `NativeHarness`.
4. **PostgreSQL compatibility:** While `core/database.py:88-93` normalizes PostgreSQL URLs, full schema/migration parity under PostgreSQL was not verified — raw `sqlite3.connect` migrations and FTS5 triggers strongly imply SQLite is the only actively exercised backend today.
5. **Single- vs multi-user deployment policy:** `core/database.py`, `core/notes_sharing.py`, and `src/event_bus.py` carry legacy `owner IS NULL` semantics. A multi-human / multi-agent communication architecture needs an explicit owner/tenant boundary decision (ADR) covering anonymous/single-user mode, room membership, and whether agents hold first-class principal IDs distinct from human owners.
6. **External client / CLI / companion surfaces:** Any non-browser clients (CLI, MCP servers, companion apps) were not audited for how they consume `/api/chat_stream`, notifications, or approvals.

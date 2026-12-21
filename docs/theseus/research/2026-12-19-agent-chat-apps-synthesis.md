# 2026 Agent-Ready Chat Software Implementations: Master Synthesis for Odysseus-Theseus

- **Date:** 2026-12-19 *(source access window: 2026-12-19 / 2026-12-20 UTC)*
- **Theseus baseline:** [`c2d2797efccfe34c77c5525178594511be262409`](https://github.com/Lodactio/odysseus-theseus/tree/c2d2797efccfe34c77c5525178594511be262409) (`dev`; license: **AGPL-3.0**; stack: Python / FastAPI / SQLAlchemy / SQLite WAL + vanilla ES-module JS; local-first / self-hosted)
- **Status:** research only — no application code, tests, scripts, dependencies, configs, UI, or architectural decisions modified
- **Scope:** Strictly **chat software implementations built for humans and AI agents as participants** (messaging servers, storage/sync engines, identity/ACLs, rooms/threads, workspace fusion, plugin hosts, Chat-as-MCP-Server, and client architectures)—*not* standalone bot-orchestration frameworks.
- **Legal disclaimer:** All license classifications reflect direct verbatim inspection of root `LICENSE`, `NOTICE`, `LICENSING.md`, `REUSE.toml`, and `enterprise/` / `saas-platform/` carve-out files on `2026-12-19`/`2026-12-20` UTC—never GitHub SPDX badges alone. They are engineering triage notes, **not legal advice** or compliance certification; every copyleft, FSL, BSL, modified Commons Clause, IP-assignment, §7(b) UI-attribution, missing-license, or trademark issue requires qualified legal review prior to code reuse.

## Companion Documents

| Document | Targets Covered |
| --- | --- |
| [Native agent-first chat apps](2026-12-19-agent-chat-apps-native.md) | **Buzz** (`block/buzz` + `block/buzz-app`), **OpenMausBot**, **Agentes Chat**, **Switch** (`sandbox-quantum/switch`) |
| [Modern self-hosted chat servers](2026-12-19-agent-chat-apps-modern-selfhosted.md) | **Chatto**, **MindRoom** (`mindroom`, `mindroom-chat`, `mindroom-stack`), **Hazel**, **Fluxer** |
| [Workspace & plugin IM servers](2026-12-19-agent-chat-apps-workspace-im.md) | **Colanode**, **Tailchat**, **Chatwoot**, **Mattermost Agents Plugin** (built-in MCP server) |
| [Commercial agent-chat UX & contracts](2026-12-19-agent-chat-apps-commercial-ux.md) | **Ando**, **Orchestra**, **Sila / Soah**, **Slashwork**, plus brief **Grok Bot** benchmark note (*design & protocol inspiration only*) |

> **Prior series cross-referenced (not duplicated here):** [Communication & Collaboration Platforms: Master Synthesis](2026-12-19-comms-synthesis.md) (5-layer separation, **"unplug all the AI" litmus test**, P0–P5 roadmap, and prior audits of Mattermost, Zulip, Rocket.Chat, Stoat/Revolt, Matrix/Synapse/Tuwunel, Tinode, XMPP/Prosody, Discourse, Nextcloud Talk, Centrifugo, NATS/JetStream, LiveKit, LobeHub, LibreChat, Open WebUI, Discord, Slack, and Lark/Feishu).

---

## Executive Judgment: Four Competing 2026 Architectures — and Two Huge Warnings

Inspecting 16+ real-world 2026 chat implementations built for human+agent workspaces surfaces **two empirical warnings that directly validate Theseus's core design**—alongside four distinct architectural archetypes:

1. **Double Empirical Warning Against Matrix/Tuwunel as an Internal Core:**
   - **Switch** (`sandbox-quantum/switch`) originally ran on Tuwunel, **and removed it** (`deploy/local/standalone-docker-compose.yml:69-72`), migrating to a single-Postgres `(room_id, seq)` log across 12 chat platform adapters.
   - **MindRoom** (`mindroom-ai/mindroom` + `mindroom-chat`) kept Tuwunel as its chat server—**and had to fork BOTH Tuwunel (`mindroom-tuwunel`) AND `matrix-nio` (`mindroom-nio`) plus 7 `patch-package` patches** to survive 64 KB event limits, streaming `m.replace` edit churn, and production relation-walk truncation (missing 26 of 99 edits in one thread).
   - **Takeaway for Theseus:** This decisively confirms [the prior comms synthesis](2026-12-19-comms-synthesis.md): **keep Matrix/Tuwunel strictly as an optional external federation sidecar, never Theseus's internal chat core.**

2. **Four Distinct Chat-Software Archetypes Observed in 2026:**

| Archetype | Representative Implementations | Core Storage / Bus | Strength | Primary Trade-Off |
| --- | --- | --- | --- | --- |
| **1. Cryptographic Relay-Backed Chat** | **Buzz** (`block/buzz` + `buzz-app`) | Rust relay + Postgres + Redis + S3 (Nostr signed events) | Best unified human+agent cryptographic identity, write-only `writer` role, SHA-256 hash-chain audit, formal specs | Heavy infra; arrival-time ordering instead of per-room monotonic `seq`; v0.1 early maturity |
| **2. Single-Binary / Embedded-Bus / SQLite-Native Chat** | **Chatto**, **Fluxer**, **Hazel** *(CF DO)*, **OpenMausBot** *(dual SQLite)* | Embedded NATS JetStream (`Chatto`); PG17+embedded Caddy/NATS (`Fluxer`); SQLite DO (`Hazel`); dual SQLite WAL (`OpenMausBot`) | Dramatic ops simplification vs Stoat/Synapse; Chatto/Fluxer prove clean zero-AI cores; OpenMausBot & Hazel showcase SQLite-native sync/FTS5 tricks | Chatto has no SQL joins; Fluxer is single-machine polyglot; Hazel is `FSL-1.1-ALv2`; OpenMausBot is bot-centric |
| **3. Zero-AI Host + External Runtime / MCP Server** | **Mattermost + Agents Plugin**, **MindRoom + Tuwunel** | Mature zero-AI chat server + separate agent store + MCP/Matrix API | **Cleanest 5-layer separation**; Chat-as-MCP-Server (`mattermost-plugin-agents`) serves any external harness without coupling the chat DB | Matrix friction on MindRoom; Mattermost Go core heavier than SQLite |
| **4. Unified Workspace / Plugin / AI-Coupled All-in-One** | **Colanode**, **Tailchat**, **Chatwoot**, **Agentes Chat**, **Switch** | Unified `Node`+Yjs (`Colanode`); Moleculer+Mongo (`Tailchat`); Rails+PG (`Chatwoot`); Bun+PG+Yjs (`Agentes Chat`); FastAPI+PG (`Switch`) | Colanode unifies chat+docs+DBs; Chatwoot nails handoff SLA state machines; Tailchat nails dynamic panel plugins; Agentes Chat nails origin provenance | Agentes Chat & OpenMausBot leak AI into chat schema; Switch is Commons Clause; Chatwoot's MCP/Captain live in proprietary `enterprise/` |

3. **Hidden License Traps Are Now the Norm (Never Trust GitHub SPDX):**
   Across this single cohort, **six** major repositories carried license restrictions invisible to casual GitHub SPDX checks: **Switch** (`Apache-2.0 + modified Commons Clause v1.0`), **Hazel** (`FSL-1.1-ALv2`), **Chatwoot** (MIT + proprietary `enterprise/` with IP assignment), **OpenMausBot** (Apache-2.0 + proprietary `enterprise/`), **Mattermost Agents Plugin** (Apache-2.0 + 3-file MSAL `enterprise/`), and **MindRoom** (Apache-2.0 + `BSL-1.1` in `saas-platform/`, plus unlicensed `mindroom-stack`).

---

## "Unplug All the AI" Litmus Test Scorecard

Testing every researched chat implementation against the invariant from [2026-12-19-comms-synthesis.md](2026-12-19-comms-synthesis.md) (*if you unplug every inference provider, agent harness, and AI loop, does the chat software still work?*):

| Implementation | Verdict | Concrete Evidence |
| --- | --- | --- |
| **Chatto** | **PASS** | Zero LLM/AI SDK imports in core server; embedded NATS JetStream + Bleve + LiveKit + Authling + `CHIEF` archive work standalone. Bots are deny-by-default principals. |
| **Mattermost + Agents Plugin** | **PASS** | Exemplary 5-layer split: Mattermost core stays zero-AI; plugin stores `agents`/`conversations`/`turns` in its own `store/` and exposes Mattermost over a clean 3-transport MCP server. |
| **Colanode** | **PASS** | All 5 AI/embedding jobs are literally commented out (`apps/server/src/jobs/index.ts`); channels, DMs, pages, databases, files, and Yjs/SQLite sync run standalone *(minor remnant: `selectedContextNodeIds` in `message.ts`)*. |
| **Tailchat** | **PASS** | Zero AI/LLM references in `server/` or `client/web/src/`; pure extensible workspace chat microkernel. |
| **Fluxer** | **PASS** | Zero LLM imports; pure Discord-style messaging, VoIP, permissions, and bot API. |
| **Buzz** (`block/buzz`) | **PASS** *(minor leak)* | Zero LLM/inference SDKs in `buzz-relay`/`buzz-core`; minor schema leak from agent-turn telemetry/metric kinds (`44200` excluded from FTS). |
| **Hazel** | **PASS** *(core chat)* | Zero `@effect/ai` imports in core chat Durable Objects; optional `assistant` panel delegates externally (T3 Code). |
| **Orchestra** (`orch.so`) | **PASS** *(documented)* | Human-first 2025 core (7 chat types, 1:1 Task chats, promotions); `orch.so/next` beta adds external local CLI agents. |
| **Sila / Soah** | **PASS** *(pricing/UX)* | Free tier explicitly keeps messaging and calls alive when AI credits hit zero *(internal architecture closed-source/unknown)*. |
| **Slashwork** | **PASS** *(documented)* | Groups, Chats, and Channels operate today with personal AI agents still not GA (Oct 2026 roadmap). |
| **MindRoom** (`tuwunel` + `mindroom-chat`) | **PASS** *(server)* / **PARTIAL** *(client)* | Zero-AI Tuwunel server passes cleanly; custom `mindroom-chat` layers `io.mindroom.*` state and side HTTP API for agent UX. |
| **Switch** (`sandbox-quantum/switch`) | **PASS** *(bus)* / **PARTIAL** *(schema)* | Core `transport/postgres.py` `(room_id, seq)` log + 12 platform adapters stay AI-agnostic; room policy & orchestration sit cleanly above it. |
| **Chatwoot** | **PARTIAL** | Core rails inbox/assignments/`AgentBot` webhooks pass, *but* MIT tree retains `captain/` controllers/services, `openai` lib, `LlmFormattable`, and `BOT_SENDER_TYPES`. |
| **Agentes Chat** | **FAIL** *(structurally)* / **PARTIAL** *(ops)* | `no-ai.ts` degrades human messaging cleanly, *but* `messages`/`channels`/`threads` embed AI columns (`hop`, `agent_run_id`, `lead_agent_id`, `title_auto`) and `messages.ts` imports orchestration. |
| **OpenMausBot** | **FAIL** | Bot-centric schema (`role = 'user' | 'bot'`, `owner_kind IN ('bot', 'group')`) and direct agent-SDK dependencies inside the chat core. |
| **Ando** / **Grok Bot** | **PARTIAL** / **FAIL** *(inferred)* | Ando documents clean external-agent separation + `get_agent_inbox` *(closed-source)*. Grok Bot is explicitly built around persistent cloud AI Bots + one shared VM. |

---

## Deduplicated Chat-Implementation Patterns (New Beyond `2026-12-19-comms-synthesis.md`)

Only genuinely **new, high-leverage chat-implementation mechanics** not already captured in the prior synthesis are listed here, tagged by owning layer.

### 1. SQLite-Native & Single-Node Storage / Sync Engineering — *Comms Server*
- **Avoid `INSERT OR REPLACE` with FTS5 (`OpenMausBot`):** Use **`ON CONFLICT DO UPDATE`**, because SQLite's `INSERT OR REPLACE` silently skips FTS5 `AFTER DELETE` triggers in several setups, corrupting/bloating search indexes.
- **SQLite `VIRTUAL` generated columns + partial indexes over JSON (`OpenMausBot`):** Index hot filter fields inside JSON payloads without schema bloat or extra join tables; pair with `wal_autocheckpoint = 0` + idle `PASSIVE` checkpointing and `FILE_RECHECK_MS` for predictable tail latency.
- **Contentless FTS5 (`content='', contentless_delete=1`, `Colanode`):** Eliminates duplicate text storage in SQLite FTS indexes *(requires verifying deployed Python `sqlite3 >= 3.43.0`)*.
- **Trigger-populated `_changes` log + floor pruning (`Hazel` — *concept only, `FSL-1.1-ALv2`*):** Automatic SQLite `AFTER INSERT/UPDATE/DELETE` triggers writing `(seq AUTOINCREMENT, entity, op, id)` plus `changes.floor` retention guarantee zero missed mutations even when multiple handlers write tables directly.
- **Commit-ordered `+1` live / `-1` backfill `seq` (`Switch` — *clean-room concept only, Commons Clause*):** Allocate live `seq` inside the write transaction (**never** via a Postgres `SEQUENCE`, which can expose gaps/late commits to `seq > cursor` readers!), assign imported/backfilled history negative `seq` descending from `-1`, and maintain `seq_floor`.
- **`LISTEN/NOTIFY` outage hardening (`Agentes Chat` `ADR 0010`):** When adding Postgres/pub-sub hints later: treat notifications as hints *never* payloads (`Switch` `writer_announces` too), use a dedicated listen connection, detect silent drops with a replica-numbered heartbeat (`NOTIFY_LOST_MS = 60s`), close with `1012`/`1013` to force jittered catch-up, and keep ephemeral SSE buffer caps (`OpenMausBot`: `SSE_MAX_BUFFERED_BYTES = 4 MiB` drops ephemeral frames, preserves durable events).
- **Zero-DB-logic alternative (`Chatto`):** Embedded `nats-server/v2` JetStream (`EVT` + `NOTIFICATIONS` + `JOBS` + `LOG` + KV + ObjectStore) validates NATS as a *real* single-binary store—yet Chatto itself acknowledges losing SQL joins/ad-hoc queries, reinforcing **SQLite WAL primary + optional NATS sidecar** for Theseus.

### 2. Principal Identity, Provenance & Anti-Injection — *Comms Server*
- **Origin provenance blocking indirect prompt injection (`Agentes Chat` `ADR 0250`):** Tag every message with `origin` (`app` | `mcp` | `surface`/bridge | `api`) so **only `ownTyped` (`origin = 'app'` with no outside mark)** can alter memory, update instructions, or grant standing approvals—even when a script or bridge posts *using a human's own user token*.
- **Write-only `writer` role (`Buzz`):** Allow an integration/bot/agent to post, reply, react, and edit/delete its *own* messages in a private channel **without** read access to history, member lists, search, git, or huddles; switching a member to `writer` immediately closes open subscriptions.
- **Fact-derived thread ACL (`Chatto` `ADR-082` `message.read-interactions`):** Instead of storing thousands of per-thread ACL rows, derive `(principal, thread_root, room)` read eligibility from durable message facts (author, reply, direct mention, DM participant)—enforced identically across reads, search, realtime, files, and notifications.
- **Owner-capped & deny-by-default bot permissions (`Chatto` `ADR-080`, `Switch` `room_policy.py`, `Fluxer` `BotOwnerStanding`):** Bots do **not** inherit `@everyone`; effective authority is capped by the owner's/requester's standing (and multi-caller agents cap at `in_room`); refuse shared-account linkings (`Switch` `is_shared_account()`).
- **Tamper-evident hash-chain audit & owner-multiplexed presence (`Buzz`):** Per-community SHA-256 `(community_id, seq)` hash chain (`buzz-audit`, advisory-locked async append) and owner-signed heartbeats covering up to 256 owned agents in one event (`kind:20003`).
- **Storage-level FTS privacy exclusion (`Buzz`):** Return `NULL` in generated search columns for encrypted, private, and telemetry/metric kinds so sensitive payloads can never leak through search indexes.

### 3. Chat-as-MCP-Server & Push-Wake Contracts — *Comms Server ↔ Agent Harness Edge*
- **Built-in Chat-as-MCP-Server (`Mattermost Agents Plugin` `mcpserver/`):** Expose Theseus's **zero-AI Comms Server** to *any* external agent harness via **one typed tool catalog** served over `inmemory`, `stdio`, and `http`—featuring:
  - Per-request `allowStateChangingTools` predicate + `AccessModeLocal`/`AccessModeRemote` schema shaping,
  - **`create_post` requiring display-name confirmation** (prevents wrong-room LLM spam!),
  - **`create_draft`** for human-reviewed drafts,
  - Withheld-attachment redaction **without leaking filenames**,
  - Dynamic **BM25 `search_tools` / `load_tool` meta-tools** (avoids bloating context with 172 tool schemas!),
  - **Self-fencing streaming lease** (`turnLeaseMaxAge = 30s` = `StaleStreamThreshold / 2`, atomic `RecoverAbandonedStreams`), and requester-only stale-safe approval errors (`ErrNotRequester`, `ErrStaleToolClick`).
- **Live-resolved dual-enforced MCP auth + ephemeral run-scoped tools (`Sila / Soah`):** Resolve `read | member | admin` live from current DB state on *every* request (never freeze in tokens), enforce at **both** `tools/list` and `tools/call`, expose an explicit **human-only destructive allowlist** (archive room, remove member, invite guest, delete schedule), and attach run-scoped ephemeral tools only while an `@mention` turn is active.
- **MCP alone cannot wake a dormant agent (`Ando`):** Pair pull-based MCP with explicit push-wake (`ticket` WS with ordered ACK, persist cursor *only* on ACK/disconnect, `wake_policy_changed` reset, non-lossless coalescing `get_agent_inbox` separate from lossless history), enforce a **round-trip receiving check (`reply_verified: true`)** before exposing new external agents, and split attachment UX cleanly (*member seat with latency badge* vs *acting-as-human client `Sent via`* vs *device/runner tool*).
- **Bridge cross-org firewall (`Ando` Bridge) & claim-before-post (`Switch` `BridgeMessageMap`):** Messages from external orgs' agents are *context only, never triggers*; cross-platform posts claim a DB mapping row before sending and track `further_post_ids` for chunked replies.

### 4. Anti-Noise Containers, Handoff FSMs & Workspace Fusion — *Comms Server ↔ Frontend*
- **4-mode `RoomThreadingMode` (`Chatto`):** `REQUIRED | ENCOURAGED | ENABLED | DISABLED` — cleaner than a binary `flat | topic_first` flag.
- **3-container anti-noise split (`Slashwork`):** Async **Groups** (long-form posts) vs live **Chats** (informal) vs high-density **Channels** (machine/log streams with 2-level subthreading—keeping automation logs out of human rooms!).
- **Single-card collapsed multi-agent Workrooms (`Ando` `/workroom`):** Collapse multi-agent chatter into one in-place channel card (`Summary` / `Traces`, `Needs a person` / `Finished`).
- **Production ticket/handoff FSM (`Chatwoot` MIT CE):** 4-state `status` (`open | resolved | pending | snoozed`), **separate human `assignee` vs polymorphic `ai_assignee`**, `waiting_since` SLA clock + `preserve_waiting_since` (so bot acks don't hide unattended requests), `private: true` internal notes in shared timeline, and **fail-open-to-human bot webhook valve** (3 retries on `429`/`500`, then auto-flip `pending → open`).
- **1:1 Task chats & 2-click promotion (`Orchestra`):** Every task carries its own chat thread; promote messages straight into Task/Subtask/Description/Checklist with `shared_note` + optimistic `stateVersion` (`Ando`).
- **Typed cross-object node graph & plugin panels (`Colanode`, `Tailchat`, `buzz-app`):** `node_paths` closure table + `node_references` backlinks + typed ULIDs (`Colanode`); `GroupPanel` typed slots + `isInlineSafeContentType()` XSS guard forcing `html/svg/xml` download (`Tailchat` — *do NOT copy unsigned webhooks or un-sandboxed `mini-star`!*); strict host-noun-only plugin API (`buzz-app` Cordis).
- **Portable archive format (`Chatto` `CHIEF`):** Separate dated historical events from undated final snapshots so imports never fabricate history.
- **Quiet thread windows & durable searchable notifications (`Buzz`, `Slashwork`):** 30-day thread quiet window after `engaged_at` (`Buzz`); durable, searchable notifications replacing pop-and-clear queues (`Slashwork`).
- **Shared-VM anti-pattern (`Grok Bot`):** Putting all bots on one persistent cloud computer means separate bots are *not* a security boundary—keep Theseus's per-scope containment (`ToolApprovalStore` + requester-locked group approvals suppressing `Always allow` + expiring approval cards).

---

## Master Licensing, Maturity & Adopt-vs-Build Matrix

> **All licenses inspected verbatim (`2026-12-19` / `2026-12-20` UTC), NOT GitHub SPDX alone. Engineering triage only — NOT legal advice; flag every carve-out, dual-license, FSL/BSL/Commons Clause, IP assignment, and missing-license item for legal review.**

| Target | Stars / Activity *(maturity)* | Verified License & Critical Carve-Outs | Stack | Verdict for Theseus (AGPL-3.0) |
| --- | --- | --- | --- | --- |
| **Buzz** (`block/buzz` + `buzz-app`) | 38.2k / 374 *(v0.1 early; active)* | **Apache-2.0** (MIT sub-crate `app_attest`; third-party artwork/marks excluded in `buzz-app/NOTICE.md`) | Rust/PG/Redis/S3 + Tauri/React/Cordis | **Port patterns/specs** (`writer` role, hash-chain audit, FTS exclusion, host-noun plugin API, `20003` presence, quiet window); **Reject** PG/Redis/S3 runtime |
| **Chatto** (`chattocorp/chatto`) | 3.0k *(mid-2026; active)* | **REUSE mixed:** `AGPL-3.0-or-later` core; `Apache-2.0` clients/proto/pkg; `MIT` `runling`; trademarks in `NOTICE` | Go + embedded NATS JetStream + Bleve + LiveKit | **Port patterns/schemas** (`RoomThreadingMode`, `message.read-interactions`, deny-by-default bot cap, HMAC idempotency KV, `CHIEF`, Protocol 4 WS, LiveKit ACL sync); **Reject** replacing SQLite with NATS-only |
| **Mattermost Agents Plugin** | 259 *(official v2; active)* | **Apache-2.0** + **HIDDEN 3-file `enterprise/` MSAL carve-out** (IP assignment; stale `LICENSE.enterprise` pointer!) | Go + `sqlx` (SQLite/PG) + `go-sdk` MCP | **Top blueprint — port `mcpserver/` & streaming-lease patterns** (3-transport catalog, `create_post` confirm, `create_draft`, BM25 meta-tools, `turnLeaseMaxAge=30s`, requester-only approvals). **Strictly exclude `enterprise/`** |
| **Colanode** (`colanode/colanode`) | 5.3k *(stale ~8.5 mo, `2026-04-03`)* | **Apache-2.0** (clean) | TS/Fastify/PG/Redis/Yjs + client SQLite | **Port SQLite/graph patterns** (typed ULIDs, `node_paths` closure table, `node_references`, `contentless_delete=1` FTS5); **Reject** PG/Redis/Yjs stack & unmaintained upstream dep |
| **Chatwoot** (`chatwoot/chatwoot`) | 41.7k *(mature; very active)* | **MIT core** + **proprietary `enterprise/` carve-out** (`NOASSERTION`; paid seats + **IP assignment**; holds ALL 24 MCP client files + 350 Captain files) | Rails/PG/Redis/Sidekiq/Vue | **Port MIT CE patterns** (`open/resolved/pending/snoozed`, separate `ai_assignee`, `preserve_waiting_since`, `private` notes, fail-open bot webhook valve). **Strictly exclude `enterprise/`** |
| **Fluxer** (`fluxerapp/fluxer`) | 11.8k *(active 2026)* | **AGPL-3.0-or-later** (`fluxer_static/` artwork `CC BY-SA 4.0` + trademarks) | Rust `fluxerd` + PG17 + Gleam/BEAM + Node | **Design inspiration** (1-container self-host ergonomics, `BotOwnerStanding`, `canAuthorizeBotInvite`, active/passive guilds, 4 MiB/4k replay); **Reject** polyglot runtime |
| **Tailchat** (`msgbyte/tailchat`) | 3.7k *(active)* | **Apache-2.0** *(quirk: Jackrabbit/W3C tail lines 203–264 — legal review)*; sub-apps MIT/ISC | TS/Moleculer/Mongo4/Redis/MinIO/React | **Port small patterns** (`GroupPanel` types, `isInlineSafeContentType()` XSS guard); **Reject** Moleculer/Mongo, unsigned webhooks, un-sandboxed `mini-star` |
| **Agentes Chat** | 2.4k *(new Nov 2026; active)* | **`AGPL-3.0-only`** + §7 app-store exception + **§7(b) UI attribution mandate** + CLA + trademarks (`packages/setup` MIT) | Bun/Hono/PG18+pgvector/Yjs | **Port concepts** (`ADR 0250` `messages.origin`/`ownTyped`, `ADR 0010` `LISTEN/NOTIFY` outage hardening, `seen_at` vs `last_read_at`, TS/SQL ACL parity tests); flag `-only` & §7(b) before any code copy |
| **OpenMausBot** | 32.9k *(very active)* | **Apache-2.0** + **HIDDEN `enterprise/` proprietary carve-out** (`OMB_LICENSE_KEY`, no hosting/white-label; trademarks) | Node 24 (`node:sqlite` WAL+FTS5)/Electron/Caddy | **Port SQLite/SSE engineering tricks** (`ON CONFLICT DO UPDATE` FTS5 fix, `VIRTUAL` JSON generated columns, `wal_autocheckpoint=0`, `4 MiB` SSE drop-ephemeral backpressure); **Reject** bot-centric schema & `enterprise/` |
| **MindRoom** (`mindroom` / `chat` / `stack`) | 444 / **9** / **4** *(client/stack very early!)* | `mindroom`: **Apache-2.0** + **`saas-platform/` `BSL-1.1`** (`2030-02-06`); `mindroom-chat`: **Apache-2.0**; `mindroom-stack`: **NO LICENSE (all rights reserved!)** | Python/FastAPI/`mindroom-nio` + Tuwunel + React | **Empirical Matrix-friction reference only**; **never** copy `saas-platform/` (`BSL-1.1`) or `mindroom-stack` (unlicensed) |
| **Switch** (`sandbox-quantum/switch`) | 5.5k *(active)* | **Apache-2.0 + MODIFIED Commons Clause v1.0** *(extends no-sell/hosting to derivatives — **INCOMPATIBLE w/ AGPL-3.0**!)* | Python/FastAPI/PG16 RLS/12 SDKs | **HARD STOP on copying/porting code.** Clean-room architectural inspiration only (`+1`/`-1` commit-ordered `seq`, hint-only `NOTIFY`, `BridgeMessageMap`, `is_shared_account()`, 4-tier `room_policy`) |
| **Hazel** (`MapleTechLabs/hazel`) | 763 *(active)* | **`FSL-1.1-ALv2`** *(`NOASSERTION`; non-OSI; converts to Apache-2.0 after 2 yrs — **INCOMPATIBLE w/ AGPL-3.0 today**!)* | Effect-TS/CF Durable Objects/D1/R2 | **HARD STOP on copying/porting code.** Clean-room inspiration only (SQLite trigger `_changes` log + `changes.floor`, same-TX `_outbox`/`_inbox`, `MessageEmbedLiveState`, RFC 9700 `spent` refresh detection) |
| **Ando / Orchestra / Sila→Soah / Slashwork / Grok Bot** | Commercial SaaS *(closed-source)* | **Proprietary** | Closed SaaS | **Design & contract inspiration only — ZERO code adoption** (see [commercial agent-chat UX report](2026-12-19-agent-chat-apps-commercial-ux.md)) |

---

## Concrete Refinements to Theseus's Zero-AI Comms Core Roadmap

These findings directly strengthen (without replacing) Phases P1–P5 of [2026-12-19-comms-synthesis.md](2026-12-19-comms-synthesis.md). Every item remains backend-contract-first, ADR-gated, and free of unsolicited frontend redesigns:

- **P1 (Zero-AI SQLite WAL Event Log + SSE):**
  - Use **`ON CONFLICT DO UPDATE`** (never `INSERT OR REPLACE`) on FTS5-backed message tables (`OpenMausBot`); verify deployed Python `sqlite3 >= 3.43` before considering `contentless_delete=1` (`Colanode`).
  - Adopt **SQLite `VIRTUAL` generated columns** for hot JSON filters, idle `PASSIVE` checkpointing with configurable intervals (`OpenMausBot`), and **backpressure capping that drops ephemeral frames while preserving durable events** (`OpenMausBot` `4 MiB` pattern).
  - Allocate `+1` live / `-1` backfill **`seq` in commit order** inside the write transaction (`Switch` clean-room concept), paired with trigger-backed change capture or transactional outbox (`Hazel` clean-room concept / Chatto `EVT`).
  - Keep **notifications durable and searchable** (`Slashwork`), splitting `seen_at` vs `last_read_at` (`Agentes Chat`) with optional 30-day thread quiet window (`Buzz`).
- **P2 (Containers, Principals, Provenance & ACLs):**
  - Upgrade room threading mode to Chatto's **4-state `REQUIRED | ENCOURAGED | ENABLED | DISABLED`**.
  - Add **`origin` provenance (`app | mcp | bridge | api`)** to every message (`Agentes Chat` `ADR 0250`) so indirect token/bridged posts never carry `ownTyped` standing authority.
  - Add **write-only `writer` role** (`Buzz`), **deny-by-default bots capped by owner/requester standing** (`Chatto` `ADR-080`, `Switch`, `Fluxer`), **`message.read-interactions` fact-derived thread ACLs** (`Chatto` `ADR-082`), and **storage-level FTS exclusion** for private/secret/telemetry event kinds (`Buzz`).
  - Consider **typed monotonic ULIDs** + `node_paths` closure / `node_references` backlinks (`Colanode`), **inline-safe MIME download guard** (`Tailchat` `isInlineSafeContentType()`), and **non-fabricating archive export** (`Chatto` `CHIEF`).
- **P3 (Orchestrator, Handoff & Chat-as-MCP-Server):**
  - Add **Chat-as-MCP-Server** exposure on top of the zero-AI Comms Server following **`mattermost-plugin-agents`** (`inmemory`/`stdio`/`http`, single catalog, BM25 `search_tools`/`load_tool` meta-tools, `create_post` confirmation, `create_draft`, redacted withheld attachments) + **`Sila/Soah`** (live-resolved dual-enforced perms at `tools/list` + `tools/call`, human-only destructive allowlist, ephemeral run-scoped tools).
  - Adopt **separate human `assignee` vs `ai_assignee`**, 4-state `open | resolved | pending | snoozed` status, `preserve_waiting_since`, and **fail-open-to-human bot webhook valve** (`Chatwoot` MIT CE).
  - Enforce **round-trip receiving checks (`reply_verified`)** separating *can post* from *can wake while idle*, plus **requester-locked expiring approval cards** (`Ando`, `Grok Bot`, `Mattermost Agents`), and **self-fencing streaming leases** (`turnLeaseMaxAge = staleThreshold / 2`).
- **P4 (Workspace Fusion & Anti-Noise UX — Owner Sign-Off Required for UI):**
  - Support backend contracts for Slashwork-style **3-container split** (async Posts / live Chats / log Channels), Orchestra **1:1 Task chats & 2-click promotion**, Ando **Workroom single-card collapse**, and `buzz-app` **host-noun-only plugin API**.
- **P5 (Optional Sidecars & Federation):**
  - Re-confirmed: **keep Matrix/Tuwunel strictly optional at the edge** (validated by both Switch dropping Tuwunel and MindRoom forking Tuwunel + `matrix-nio`). Pair SQLite primary with optional **NATS/JetStream** + **LiveKit** (`Chatto` + `Fluxer` pattern).

## Open Decisions & Research Limitations

- **Open decisions needing ADRs:** (1) Should Theseus expose its zero-AI Comms Server via a built-in **Chat-as-MCP-Server** right after P2? (2) Adopt `origin` provenance (`ownTyped`) + write-only `writer` role as day-one P2 invariants? (3) Prefer `open | resolved | pending | snoozed` conversation states on *all* rooms/threads or only ticket/work-item rooms? (4) Check deployed Python `sqlite3` version for `contentless_delete=1` and `VIRTUAL` generated columns. (5) Require legal sign-off before borrowing *any* code vs strictly clean-room reimplementation (recommended for all FSL/Commons-Clause/proprietary-carve-out repos).
- **Verification caveats:** Strictly static source & public-doc research—no builds, servers, load tests, SQLite/NATS/PG benchmarks, or authenticated SaaS API calls were performed. Unaudited internals (e.g., Mattermost `plugin_handlers.go` / `bm25.go`, Hazel/Switch proprietary terms beyond root `LICENSE`, Ando SOC 2 Type I vs II discrepancy, Sila→Soah rebrand transition) are itemized in each companion report's §5.

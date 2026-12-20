# Communication architecture research: AI-native chat platforms and agent protocols

- **Date:** 2026-12-19
- **Theseus baseline:** [`efeee73bca4eef0f0250f584bcd2d87836261401`](https://github.com/Lodactio/odysseus-theseus/tree/efeee73bca4eef0f0250f584bcd2d87836261401) (`dev`; license: AGPL-3.0; stack: Python / FastAPI / SQLAlchemy / SQLite + vanilla ES-module JS, local-first/self-hosted)
- **Status:** research only — no application code, dependencies, UI, or decisions modified
- **Scope & cross-references:** This pass examines **non-linear AI-native chat topologies** and **emerging agent communication/UI protocols**, avoiding duplication of prior audits:
  - Harness contract & event envelope decisions: [ADR 0001](../decisions/0001-harness-contract.md), [Cindy patterns for Theseus](2026-12-16-cindy-patterns-for-theseus.md) (ACP **Agent Client Protocol** candidate, Lead/Worker orchestration, detachable runs, sealed approvals).
  - Provider limits, settings & context assembly: [SillyTavern patterns for Theseus](2026-12-16-sillytavern-patterns-for-theseus.md).
  - Branch-local RP state, audience-scoped recall & specialist pipelines: [Roleplay OSS synthesis](2026-12-19-roleplay-oss-synthesis.md) (already records Theseus's linear `core/models.py` transcript, prefix-copy fork at `routes/history/history_routes.py:825-895`, and browser-driven `static/js/group.js`).
- **Evidence discipline:** Claims are tagged where helpful as **Source** (verified in pinned files), **Doc** (documented in repo spec/README), **Inference** (architectural extrapolation), or **Unknown** (unverified at runtime). Static inspection only; no runtime benchmarks or end-to-end execution were performed.

## Sources & Licensing Table

Every license below was read **verbatim from the repository root `LICENSE` file** (plus `LICENSE_NOTICE` / `LICENSE_HISTORY` for Open WebUI), never inferred from GitHub SPDX badges alone.

| Target | Canonical repo URL (redirects noted) | Pinned ref / SHA (accessed `2026-12-19`) | Verified root license & exact custom clauses | Primary stack / language | Portability vs Theseus (AGPL-3.0) |
| --- | --- | --- | --- | --- | --- |
| **LobeHub** (formerly LobeChat) | https://github.com/lobehub/lobehub (`lobehub/lobe-chat` redirects here) | `canary` @ `89aa2179b1dcb527daac0621db4fa49f0a828f80` | **LobeHub Community License** (GitHub SPDX: `NOASSERTION`). Apache-2.0 base + **Clause 1.a** (commercial use allowed *without modifying source code*), **Clause 1.b** (*"a commercial license must be obtained from the producer if you want to develop and distribute a derivative work based on LobeChat"*), **Clause 2.a** (producer may make the agreement stricter or more relaxed), **Clause 2.b** (contributed code usable commercially incl. cloud). | TypeScript, Next.js, Drizzle ORM, PostgreSQL (`pgvector`), tRPC/REST | **Incompatible** for code porting or modified bundling (non-free derivative-work restriction, not OSI-approved). **Design inspiration only.** |
| **LibreChat** | https://github.com/LibreChat-AI/LibreChat (`danny-avila/LibreChat` redirects here) | `main` @ `f445c04b73675af84b80c66b4fa9c62a919620a8` | **MIT License** (`Copyright (c) 2026 LibreChat`). Standard permissive MIT, no custom restrictions. | TypeScript / JavaScript, Node.js, Express, MongoDB (Mongoose), Redis (optional), LangGraph (`@librechat/agents`), MeiliSearch | **Compatible** one-way (MIT → AGPL-3.0; retain copyright & license notice, track in provenance). Note heavy MongoDB/Node stack mismatch. |
| **Open WebUI** | https://github.com/open-webui/open-webui | `main` @ `8f8ff29b4c6e869049ccc915b2d73ab5ff3f03d4` | **Multi-license (`LICENSE_NOTICE`):** pre-`a76068d69cd59568b920dfab85dc573dbbb8f131` = **MIT**; `a76068d6...`–`60d84a3aae9802339705826e9095e272e3c83623` = **BSD 3-Clause**; post-`60d84a3a...` = **Open WebUI License** (GitHub SPDX: `NOASSERTION`). BSD-3-Clause base + **Clause 4 (material breach):** strictly prohibits altering/removing/obscuring/replacing any "Open WebUI" branding (name, logo, visual/textual/symbolic identifiers) in any deployment/distribution **unless** (i) ≤ **50** end users (natural persons with direct access) in any rolling **30-day** period, (ii) prior written permission, or (iii) enterprise license. Also requires CLA for contributions. | Python, FastAPI, SQLAlchemy (SQLite / PostgreSQL), Socket.IO (`python-socketio`), Redis (optional), `pycrdt` (Yjs), SvelteKit frontend | **Incompatible** for porting post-`60d84a3a` code (Clause 4 adds an additional restriction incompatible with AGPL-3.0 §7/§10 for >50 users / derivative redistribution). Pre-`60d84a3a` provenance is brittle per file. **Design inspiration only.** |
| **A2A** (Agent2Agent) | https://github.com/a2aproject/A2A (`google/A2A` redirects here) | `main` @ `bdd9c9edfaeb11c33714fee059bd73c65ddda4d9` | **Apache License 2.0** (Linux Foundation `lf.a2a.v1`). Standard Apache-2.0, no custom restrictions. | Protobuf (`a2a.proto`), JSON-RPC / gRPC / HTTP+JSON+SSE bindings; SDKs in Python, JS, Go, Java, .NET | **Compatible** (Apache-2.0 → AGPL-3.0; keep license/NOTICE on any ported artifacts). Best consumed as **wire protocol / SDK adapter**. |
| **AG-UI** (Agent-User Interaction) | https://github.com/ag-ui-protocol/ag-ui | `main` @ `1ff38611f020c2d171c289bcfe4e570b7927c269` | **MIT License** (`Copyright (c) 2025`). Standard permissive MIT, no custom restrictions. | JSON Schema (`spec/1.0/schema.json`) → generated TypeScript & Python (Pydantic) SDKs; SSE JSON encoder | **Compatible** one-way (MIT → AGPL-3.0). Best consumed as **optional external adapter / schema comparison**. |
| **A2UI** *(discovery)* | https://github.com/a2ui-project/a2ui (`google/A2UI` redirects here) | `main` @ `1ff5fdafe9b0d2d8ea310ef5e7ebc7742e12bd9d` | **Apache License 2.0** (with explicit MIT exception notice at tail of `LICENSE` for `eval/bin/transcrypt`). | Declarative JSON UI layout protocol + React/Angular/Lit/Flutter/SwiftUI/Compose renderers | **Compatible** (Apache-2.0 → AGPL-3.0). Complementary to MCP Apps. |
| **IBM ACP** *(discovery — consolidated)* | https://github.com/i-am-bee/acp | `main` @ `e5265ca9fa06c55cd011b1e81ee927f6d80af8f6` (last push `2025-08-25`) | **Apache License 2.0**. | REST / OpenAPI multi-agent messaging protocol | **Merged into A2A** under the Linux Foundation (per `README.md` top banner). *Do not confuse with Agent Client Protocol (ACP) in Cindy research.* |

---

## Executive Summary

The three leading AI-native self-hosted chat platforms have all moved **far beyond the linear 1:1 user-assistant message list** in 2026 — and converged on surprisingly distinct structural primitives rather than one unified model:

1. **Parent-pointer message trees** (LibreChat `parentMessageId`, Open WebUI `parent_id`/`childrenIds` + `currentId`, LobeHub `parentId`) are now the universal baseline for branching, editing, regeneration, and parallel comparison — replacing destructive truncation or whole-chat copying.
2. **Topics and typed Threads** (LobeHub `topics` + `threads` with `type: continuation | standalone | isolation | eval`) separate *conversational workspaces* from *branching sub-conversations*, preventing long sessions from collapsing into a single flat transcript while giving autonomous runs (`trigger: cron | api | eval`) first-class status (`running`, `waitingForHuman`, `scheduled`, `failed`, `completed`).
3. **Shared multi-human + multi-agent Channels** are implemented in **two fundamentally different ways**:
   - **LobeHub's dual-layer architecture (strongest conceptual pattern):** keeps a *public channel timeline* (`channel_messages`) strictly separate from each agent's private working transcript (`topics` + `agent_operations`), connected by durable `channel_jobs` with frozen claim-time manifests, explicit `requesterMemberId` execution identity, separate `sequence` vs sync-cursor `version`, and `writerHeld`/`isolatedAt`/`publicationRevoked` fencing.
   - **Open WebUI's unified room model:** puts humans and `app_id` bots in `channel_member` with Slack-style `parent_id` threads and `@model` / `@app` mentions, dispatching model replies straight into the room thread with `thread_history` formatted as speaker-prefixed text.
   - *Contrast:* **LibreChat's "Agent Channels"** (`routes/channels.js`) are **external Slack/Discord bridges** with tenant identity linking, *not* internal multi-user rooms.
4. **Resumable, multi-replica generation runtimes** have become mandatory infrastructure: LibreChat's `GenerationJobManager` + `queuedTurn` state machine (with Mongo partial-unique fences and bounded replay buffers), Open WebUI's `runs.py` (with Redis Lua byte-length CAS append + delta coalescing + pub/sub stop), and LobeHub's `channel_jobs` + `agent_operations` all decouple **generation lifetime** from **HTTP/WebSocket client lifetime**.
5. **Protocol convergence clarifies Theseus's boundaries:**
   - **MCP** = tool bus (already in Theseus).
   - **A2A v1.0** (`lf.a2a.v1`, now absorbing IBM's Agent Communication Protocol) = horizontal **agent-to-agent delegation** across opaque boundaries (`AgentCard`, `Task`, `context_id` vs `task_id`, `Artifact`, SSE/webhook).
   - **AG-UI v1.0** = vertical **agent-to-UI event stream** (31 event types, `subagent_run_id` attribution, RFC 6902 state deltas, interrupt/resume outcomes). It is **richer in subagent attribution and structured state patching** than Theseus's `src/harness/events.py` (`17 + extension`), while **weaker in staleness fencing (`turn_generation`/`attempt_token`), retry error taxonomy, sequence numbers, liveness predicates, and sealed exact-action approvals** — so Theseus should **keep its own envelope (`ADR 0001`)** and expose AG-UI only as an adapter/bridge if external UI interop is wanted.
   - **A2UI v1.0** = declarative JSON widget composition rendered natively by the host (no iframe/HTML), offering a lighter/safer alternative to MCP Apps iframes when only forms/cards are needed.

**Bottom line for Theseus:** Adopt **zero** wholesale platform codebases. Use **LobeHub** and **Open WebUI** strictly as *design inspiration* (both licenses block AGPL-3.0 code porting). **LibreChat** (MIT) is the strongest reference for *optional algorithm/schema adaptation* (parent-pointer message tree, durable turn queueing/lane fencing, versioned content-addressed artifacts, resumable replay buffer). **A2A** and **AG-UI** fit cleanly behind *external protocol adapters* without weakening `ADR 0001` or `ToolApprovalStore`.

---

## Per-Platform / Protocol Deep Dive

### 1. LobeHub (formerly LobeChat) — `lobehub/lobehub`

*Pinned:* `canary` @ `89aa2179b1dcb527daac0621db4fa49f0a828f80` (`2026-12-19`). *License:* **LobeHub Community License** (Apache-2.0 + non-free derivative-work restriction — see header table).

#### User-facing functionality
- **Agents, Sessions & Topics:** Conversations are organized under Agents/Assistants and Chat Groups, subdivided into **Topics** (`topics` table) that carry lifecycle status (`active`, `running`, `waitingForHuman`, `scheduled`, `failed`, `completed`, `archived`, `unread`), creation `trigger` (`cron`, `chat`, `api`, `eval`, `share`), `mode` (`temp`, `test`, `default`), `historySummary`, and promoted `model`/`provider`/cost rollups (**Source:** `packages/database/src/schemas/topic.ts:28-105`).
- **Threads & Branching:** Inside a Topic, **Threads** (`threads` table) branch off a `sourceMessageId` with explicit `type` ∈ `['continuation', 'standalone', 'isolation', 'eval']` and nested `parentThreadId` (**Source:** `topic.ts:136-184`). Messages also support tree-style `parentId` and `messageGroups` (`type: 'parallel' | 'compression'`) for multi-model parallel responses or compression summaries (**Source:** `packages/database/src/schemas/message.ts:37-76, 137-151`).
- **Group Chat & Shared Channels:** Two distinct multi-agent surfaces exist:
  1. `chatGroups` / `chatGroupsAgents` — single-owner (or workspace-visible) multi-agent rooms with a `supervisor` role and speaking `order` (**Source:** `packages/database/src/schemas/chatGroup.ts:24-120`).
  2. `channels` — shared rooms with **both humans and Agents** as members, supporting direct person↔agent, person↔person, group, and **agent↔agent pair channels** (`agentPairKey = "agentA:agentB"` with `agentPairOriginId` letting the originating group read the exchange without joining!) (**Source:** `packages/database/src/schemas/channel.ts:62-113`).
- **Portal / Documents / Artboards:** Separate `documents`, `artboards`, `liveSurfaces`, and `topicDocuments` tables back side-panel documents/artifacts linked many-to-many to topics (**Source:** `file.ts:105-145`, `topic.ts:224-249`, `artboard.ts:52`, `liveSurface.ts:21`).
- **Knowledge Base / RAG & FTS:** Postgres `pgvector` tables (`chunks`, `unstructuredChunks`, `embeddings`, `documentChunks`) plus an asynchronous full-text search sync outbox (**Source:** `rag.ts:19-120`, `ftsSearchSyncOutbox.ts:27-75`).
- **Plugins / MCP & Human Intervention:** `messagePlugins` links tool calls 1:1 to messages with an `intervention: ToolIntervention` JSON column for human-in-the-loop approval state (**Source:** `message.ts:195-217`).
- **Client-first + Server DB Sync:** Nearly every entity carries a nullable `clientId` with `uniqueIndex(clientId, userId)` so optimistic client writes deduplicate cleanly on sync (**Source:** `topic.ts:51, 107`, `message.ts:74, 79, 127, 159`, `chatGroup.ts:41, 66`, `rag.ts:29, 36`).

#### Underlying engineering (source-anchored)
- **Channel concurrency & sync cursor:** `channels.ts:65-71` documents a strict lock order: *lock the `channels` row first, then child rows*, with composite `unique (channel_id, id)` FKs preventing cross-channel references. `sequence` orders messages; **`version` (bigint) is a separate sync cursor** bumped on *every* visible mutation (edits, deletes, reactions, thread/member/job changes), so clients fetch deltas where `version > N` instead of reloading the room (**Source:** `channel.ts:121-129, 558, 622, 850`).
- **Public timeline vs private Agent topic (key pattern):** `channelMessages` explicitly states *"Public Channel timeline, independent of Agent conversation messages"* (**Source:** `channel.ts:579`). Each delivery creates a `channelJobs` row referencing the agent's private `topicId` and canonical `operationId` (`agent_operations`) (**Source:** `channel.ts:785-815`). A human message carries `requestKey` (idempotency), `routingAttempt` (integer fencing late router results), `recipientMemberIds`, and `CHECK (user_id IS NULL OR agent_id IS NULL)` (**Source:** `channel.ts:601-652`).
- **Claim-time freeze & termination fencing:** When a `channelJob` is claimed, `manifest` (input cutoff) and `executionConfig` (agent settings + channel env) are frozen so concurrent messages roll into the next job (**Source:** `channel.ts:817-820`). `writerHeld` is cleared **only** on physical stop confirmation (never lease expiry or interrupt); if stop cannot be confirmed in time, `isolatedAt` frees the branch while `publicationRevoked` blocks stale publication — keeping device-directory locks safe (**Source:** `channel.ts:830-847`).
- **Multi-agent Supervisor state machine:** `GroupOrchestrationSupervisor.decide()` is a pure-ish state-transition switch over `ExecutorResult` emitting typed instructions (`call_supervisor`, `call_agent`, `parallel_call_agents` with `disableTools: true` default, `delegate`, `exec_async_task`, `exec_client_async_task`, `batch_exec_async_tasks`, `finish`), bounded by `maxRounds` and driven by `GroupOrchestrationRuntime.step()` which clones `AgentState` and enforces `maxSteps` + `abortController` (**Source:** `packages/agent-runtime/src/groupOrchestration/GroupOrchestrationSupervisor.ts:38-184`, `GroupOrchestrationRuntime.ts:26-150`, `types.ts:1-60`).
- **Durable execution & usage rollups:** `agentOperations` tracks `parentOperationId` (for sub-agents), `interruption`, `humanWaitingTimeMs`, `processingTimeMs`, `totalCost` (nullable — `NULL` means *unmeasured*, never `0`), and `bigint` token counters (**Source:** `packages/database/src/schemas/agentOperations.ts:43-120`, `topic.ts:71-85`).
- **Search indexing outbox:** `ftsSearchSyncOutbox` uses a Postgres sequence `fts_search_sync_revision_seq`, unique `(entity, document_id)` coalescing rows, `priority = 0` for destructive/scope changes, `lockedUntil` lease-expiry settlement fencing, and `deadAt` inspection rows (**Source:** `ftsSearchSyncOutbox.ts:17-75`).
- **Access control:** `resourcePermission` is polymorphic over `['agent', 'agentGroup', 'document', 'knowledgeBase']` with `view`/`use`/`edit` levels (notably **inverting** knowledge bases to `use`/`edit` so mounting for RAG doesn't expose raw file browsing!). Grants are additive only (`max(workspace_level, grant)`), never pierce `private` visibility or RBAC ceilings, and are revoked on workspace departure (**Source:** `resourcePermission.ts:13-120`). Channel access is strictly membership-based with `requesterMemberId` supplying execution identity (**Source:** `channel.ts:65-66, 795-796`).
- **Cautionary detail (RAG):** `embeddings` uses a fixed `vector('embeddings', { dimensions: 1024 })` column (`rag.ts:83`), locking storage to one embedding dimension unless migrated — compare against Theseus's SillyTavern research recommendation (per-model embedding indexes).

#### Multi-agent & autonomous workflow evaluation
- **(a) Agent coordination:** **Strongest in cluster.** Both structured supervisor loops (`speak`/`broadcast`/`delegate`/`execute_tasks`) and mention-routed channel jobs with `agentPairKey` side-conversations.
- **(b) Context isolation:** **Excellent.** Channel timeline is decoupled from each agent's private `topic`; `THREAD_TYPE = 'isolation'` explicitly isolates branches; `requesterMemberId` separates *who triggered the run* from *who authored the agent*.
- **(c) Asynchronous execution:** **Excellent.** `channelJobs`, `agentOperations`, `topics.status` (`running`/`waitingForHuman`/`scheduled`), `ftsSearchSyncOutbox`, and `exec_async_task` all assume non-blocking, lease-fenced workers.
- **(d) Information sharing:** **Very good.** `topicDocuments`, `agentPairOriginId` read-only observation of agent-to-agent exchanges, and `use`-only RAG mounting let agents share knowledge without leaking raw files or tool traces.
- **(e) Deterministic state management:** **Very good.** `sequence` vs `version`, `routingAttempt`, `manifest` freeze, `writerHeld`/`isolatedAt`/`publicationRevoked`, and `structuredClone(state)` in `GroupOrchestrationRuntime.step()` prevent common race bugs. (Note: `GroupOrchestrationSupervisor` holds `round` and `skipCallSupervisor` in instance fields, not pure state — minor caveat if checkpointing mid-run.)
- **(f) Resource efficiency:** **Mixed.** `bigint` rollups, delta sync via `version`, and coalescing FTS outbox are efficient; however, Postgres + `pgvector` + large Next.js monorepo is heavy for Theseus's single-node SQLite target. Note `disableTools: true` default on `parallel_call_agents` (`GroupOrchestrationSupervisor.ts:83`) avoids redundant parallel side effects.

#### Licensing, dependencies & adopt-vs-build assessment
- **Classification:** **Design inspiration only.**
- **Why:** LobeHub Community License Clause 1.b explicitly requires a commercial license to develop/distribute derivative works, and Clause 2.a allows unilateral relicensing. Incompatible with Theseus's AGPL-3.0. Re-implement concepts natively in Python/SQLAlchemy/SQLite — especially: (1) public channel timeline decoupled from private agent `topic`/transcript, (2) separate `sequence` vs sync `version`, (3) `writerHeld`/`isolatedAt`/`publicationRevoked` fencing, (4) `requesterMemberId` execution identity, (5) `NULL`-means-unmeasured usage rollups, and (6) `ftsSearchSyncOutbox` coalescing queue.

---

### 2. LibreChat — `LibreChat-AI/LibreChat`

*Pinned:* `main` @ `f445c04b73675af84b80c66b4fa9c62a919620a8` (`2026-12-19`). *License:* **MIT License** (`Copyright (c) 2026 LibreChat`).

#### User-facing functionality
- **Parent-Pointer Message Tree:** Every message carries `messageId` and `parentMessageId` (**Source:** `packages/data-schemas/src/schema/message.ts:8-13, 43-45`). Editing a prompt or regenerating a reply creates a sibling branch under the same parent without deleting prior responses; the UI navigates siblings and forks from any node.
- **Agents, Graphs & Subagents:** Agents (`agent.ts`) define provider, model, instructions, tools, skills (`manualSkills`/`alwaysAppliedSkills`), `edges` (replacing deprecated `agent_ids` for multi-agent handoff graphs!), `recursion_limit`, `stateful_code_sessions`, and optional `sdk_runtime` (**Source:** `packages/data-schemas/src/schema/agent.ts:5-152`, `packages/api/src/agents/edges.ts:1-136`). Subagents run in child conversations linked by `subagentThread` (`rootConversationId`, `parentConversationId`, `parentMessageId`, `parentToolCallId`, `depth`) (**Source:** `convo.ts:136-149`).
- **Artifacts ("Exhibits"):** Dedicated versioned, content-addressed artifact store supporting `kind: 'html' | 'react' | 'document' | 'diagram'` with multi-file snapshots (`sha256`, `blobId`, `entry`) and origin tracking (`model` vs `person`, `conversationId`, `messageId`, `toolCallId`) (**Source:** `packages/data-schemas/src/schema/exhibit.ts:19-100`).
- **Agent Channels (clarification!):** Unlike Open WebUI and LobeHub, LibreChat's `routes/channels.js`, `channels-identity.js`, `slack-dispatch.js`, and `discord.js` are **external messaging-platform bridges** (Slack/Discord) with tenant identity verification (`inspectActor`, `ticket`, `confirm`, `reply`), **not** internal multi-user rooms (**Source:** `api/server/routes/channels-identity.js:8-12`, `api/server/routes/__tests__/channels.spec.js:118-178`).
- **Shared Links, RBAC, Balance & Search:**
  - `share.ts`: immutable shared-link snapshots with `targetMessageId`, `fixedMessageSet`, `publicParents`, `fileSnapshots` (no byte copy, bypasses live ACL safely), and idempotent `claim` unique index (**Source:** `share.ts:34-135`).
  - `aclEntry.ts`: bitmask RBAC/ACL (`permBits` integer, `principalType` incl. `PUBLIC`, `roleId`, `inheritedFrom`, `expiredAt` TTL) (**Source:** `aclEntry.ts:6-88`).
  - `balance.ts`: integer micro-credits (`1000 tokenCredits = 1 mill ($0.001 USD)`), auto-refill with anchor timestamps, **in-flight `reservations[]` with `expiresAt`**, and `pendingRefill` idempotency (**Source:** `balance.ts:12-88`).
  - Search: `meiliIndex: true` annotations on `messageSchema` & `convoSchema` synced via `_meiliIndex` flag index (**Source:** `message.ts:12, 18, 25, 54, 58, 152-157, 496`).
- **External Triggers & Schedules:** `message.trigger` records structured provenance for non-human turns (webhook, PR/issue, schedule, background completion wake-up) (**Source:** `message.ts:200-296`).

#### Underlying engineering (source-anchored)
- **Resumable Generation Streams (`GenerationJobManager` + `replay.ts`):**
  - Supports both in-memory (`InMemoryJobStore`/`InMemoryEventTransport`) and distributed Redis (`RedisJobStore`/`RedisEventTransport`) backends (**Source:** `packages/api/src/stream/implementations/`).
  - Bounds early-event replay buffer before first subscriber attaches (`EARLY_EVENT_BUFFER_MAX_EVENTS = 5_000`, `EARLY_EVENT_BUFFER_MAX_BYTES = 8 MiB`); on overflow, closes and recovers from durable Redis chunk log or in-memory resume snapshot (**Source:** `GenerationJobManager.ts:210-216`).
  - Coalesced publication backpressure cap (`MAX_OUTSTANDING_COALESCED_RECEIPTS = 256`) paces producer when Redis stalls (**Source:** `GenerationJobManager.ts:139-143`).
  - `SUBSCRIBER_LEASE_TTL_MS = 30_000`, `SUBSCRIBER_LEASE_REFRESH_MS = 10_000`, `IDEMPOTENCY_TTL_SECONDS = 25h` (exceeds 24h approval window; legacy tombstone 26h for rolling upgrades) (**Source:** `GenerationJobManager.ts:192-199, 218-219`).
  - **Proxy-safe reconnect EOF:** `closeReconnectableStream()` writes an SSE keepalive comment frame before `res.end()` so nginx/reverse proxies don't convert an aborted chunked body into HTTP 502; client treats EOF before `final` as reconnectable and sends `isResume` to receive `{ sync: true, resumeState, pendingEvents }` (**Source:** `replay.ts:69-121`).
  - Note: Also enforces `createAssistantReplayGuard` & `projectAssistantReplayEvent` during replay so assistant protection policies aren't bypassed on reconnect (**Source:** `replay.ts:23-51`).
- **Durable Queued Turns & Lane State Machine (`queuedTurn.ts`):**
  - Full state machine (`reserving` → `queued` → `claimed` → `admitted` | `cancelled` | `dead`) with `clientRequestId` idempotency, `fingerprint`, `laneId`, monotonic `sequence`, `activeSlot` (concurrency cap 0–99), `admissionSlot` cross-version fence after crossing provider boundary, `steerSource` (mid-run steer handoff), `claimId`/`claimUntil` leases, and `terminalReceipt` (**Source:** `queuedTurn.ts:44-212`).
- **Subagent Detached Retries & Control Receipts (`message.ts` + `subagentThreads.ts`):**
  - `subagentTask` records `attemptKey`, `requestFingerprint`, `resultClaim` (`manual` | `wakeup`) for at-most-once detached retries, and `controlReceipts[]` (`steer`, `queue`, `interrupt`, `cancel`, `cancel_message` across boundaries `preempt`/`tool`/`turn`) (**Source:** `message.ts:297-348`).
  - Mongo 16 MiB safety cap (`MAX_RESULT_DOCUMENT_BYTES = 15 MiB`) drops optional streamed `content` rather than losing the task result/transcript/projection (**Source:** `subagentThreads.ts:104-120`).
  - `convo.subagentThreadLease` provides replica-shared continuation leasing; `DEFAULT_MAX_THREAD_DEPTH = 1` (**Source:** `convo.ts:151-160`, `subagentThreads.ts:102`).
- **Artifact Optimistic Concurrency (`exhibit.ts`):**
  - `artifactVersionSchema` carries `call: { key, base }` with unique partial index `(artifactId, call.key, tenantId)` ensuring *exactly one version per tool call* across retries/replicas (**Source:** `exhibit.ts:80-99`).
- **Graph Edge Hygiene (`edges.ts`):**
  - `getEdgeKey` deduplicates edges; `filterOrphanedEdges` strips deleted agents from multi-source/destination arrays so LangGraph doesn't fail at compile time with unknown nodes (**Source:** `packages/api/src/agents/edges.ts:40-136`).

#### Multi-agent & autonomous workflow evaluation
- **(a) Agent coordination:** **Very strong.** Multi-agent handoff graphs (`edges`), child `subagentThread` conversations with depth cap, wake-up completion delivery, and `steer`/`queue`/`interrupt`/`cancel` control receipts.
- **(b) Context isolation:** **Strong.** Each subagent gets its own `conversationId` (`subagentThread`), separate `subagentTranscript`, and bounded `subagentActivityProjection`; `select: false` hides internal server-only fields (`privateText`, `subagentTask`, `generationWriteEpoch`) from client reads.
- **(c) Asynchronous execution:** **Best-in-class in cluster for reliability engineering.** `queuedTurn`, `GenerationJobManager`, lease-fenced `subagentThreadLease`, `resultClaim` at-most-once wake-up, and proxy-safe SSE resume.
- **(d) Information sharing:** **Good.** Immutable `fileSnapshots` on shared links, content-addressed `exhibit` versions, structured `trigger` provenance, and `aclEntry` bitmask sharing with `inheritedFrom`. (Lacks internal multi-human shared rooms — Channels are Slack/Discord bridges.)
- **(e) Deterministic state management:** **Best-in-class in cluster.** Partial-unique index fences (`laneId`, `admissionStartedAt`, `call.key`, `claim`), `generationWriteEpoch`, `codeAttachmentEpoch` (prevents moving workspace A→B→A from reviving stale reports!), and integer micro-credit `reservations`.
- **(f) Resource efficiency:** **Good in production scale, heavy in footprint.** Bounded replay buffer (5k events / 8 MiB), receipt pacing (256), cursor-sorted compound indexes avoiding in-memory sorts (`message.ts:457-484`), and 15 MiB payload trimming. Stack (MongoDB + optional Redis + MeiliSearch + Node) is heavier than Theseus's SQLite.

#### Licensing, dependencies & adopt-vs-build assessment
- **Classification:** **Port algorithm/schema** (selective, MIT → AGPL-3.0 with attribution) for:
  1. Parent-pointer message tree semantics + compound index pattern (SQLite port — note Theseus's RP synthesis R5 also calls for branch-local state).
  2. Bounded early-event replay buffer + proxy-safe keepalive-before-EOF SSE resume (`replay.ts:69-121`, `GenerationJobManager.ts:210-216`) — directly strengthens Cindy Rank 7 / `src/agent_runs.py`!
  3. Idempotent `queuedTurn` lane-fencing concepts (`clientRequestId`, `admissionSlot`, `terminalReceipt`, `steerSource`) and `subagentTask.controlReceipts`.
  4. Content-addressed versioned artifact schema (`exhibit.ts` `call.key`/`base` + `origin`) and `balance.ts` in-flight credit reservation pattern.
  5. `codeAttachmentEpoch`-style ABA-prevention counter for workspace/harness rebinding.
- **Reject as dependency:** Do **not** embed LibreChat's Node/MongoDB/Express runtime or `@librechat/agents` LangGraph stack into Theseus's Python/SQLite core.

---

### 3. Open WebUI — `open-webui/open-webui`

*Pinned:* `main` @ `8f8ff29b4c6e869049ccc915b2d73ab5ff3f03d4` (`2026-12-19`). *License:* **Open WebUI License** (post-`60d84a3aae9802339705826e9095e272e3c83623`: BSD-3-Clause + **Clause 4 branding restriction** — see verbatim details in header table & licensing section below).

#### User-facing functionality
- **Branching Chat Trees:** Individual 1:1 chats store messages as a normalized `chat_message` table and project a tree (`history: { messages: { id: { parentId, childrenIds } }, currentId }`) for editing, swiping alternatives, and branching (**Source:** `backend/open_webui/models/chats.py:508-553, 599-635, 1135-1192`, `models/chat_messages.py:272-319, 591-604`).
- **Slack-like Shared Channels:** Multi-user rooms (`channel` table: `type` incl. public/private/`group`/`dm`) with **both users and first-class Apps** as members, reactions (`message_reaction`), pins, channel files, inbound `channel_webhook`, quote-replies (`reply_to_id`), Slack-style thread roots (`parent_id`), and **`@user` / `@app` / `@model` mentions** (**Source:** `models/channels.py:40-225`, `models/messages.py:33-105`, `routers/channels.py:1160, 1217, 1341-1398`). Replying to a model's message automatically re-invokes that model in the thread (`channels.model_response_mode` defaults to `'thread'`).
- **Workspace Sharing, Notes, Canvases & Artifacts:** Unified `access_grant` table covers `knowledge`, `model`, `prompt`, `tool`, `note`, `channel`, and `file` with `user`, `group`, `team`, and wildcard `anyone` (`*`) principals (**Source:** `models/access_grants.py:14-45, 168-188`). Collaborative Notes & Canvases use **CRDTs (`pycrdt` / Yjs)** synced over Socket.IO (**Source:** `socket/main.py:14, 238-241`).
- **Functions (Pipes / Filters / Actions):** Database-stored Python source code (`function.content`) with version history (`function_history`), encrypted `valves` configuration, `is_active`, and `is_global` (**Source:** `models/functions.py:22-119`). *(Security note: executes arbitrary Python in-process — opposite of Theseus's bubblewrap containment.)*

#### Underlying engineering (source-anchored)
- **Channel Data Model & First-Class Bot Members:** `ChannelMember` enforces mutually exclusive human vs bot identity via `CheckConstraint('(user_id IS NULL) <> (app_id IS NULL)', name='ck_channel_member_identity')` and `UniqueConstraint('channel_id', 'app_id')` (**Source:** `models/channels.py:105-108`). `Message` stores both `reply_to_id` (quote-reply) and `parent_id` (thread root), indexed by `(channel_id, parent_id, created_at)` and exposes a computed `etag = str(updated_at)` (**Source:** `models/messages.py:52-104`).
- **Model Mention Dispatch & Subtle Privacy Finding:** `model_response_handler` (`routers/channels.py:1335-1430`):
  - Auto-routes replies targeting a model message (`reply_to_message.meta['model_id']`) plus explicit `id_type == 'M'` mentions.
  - Fetches thread messages in reverse, flattens them into `f'{username}: {replace_mentions(thread_message.content)}'`, and creates a streaming placeholder message (`meta: {'model_id', 'model_name'}`).
  - **Important security nuance (Source):** When collecting attached files from prior messages in the thread (`channels.py:1424-1430`), it calls `get_accessible_message_files(..., message_user)` using the *message author* rather than the *invoking user*. **Inference:** If a member posts a file reference they own inside a shared channel, another member mentioning `@model` in that thread could pull that author's file into model context unless posting already copies/grants channel-scoped access. (Check unverified outside `channels.py`.)
  - In-progress model replies in channels read live state directly from Redis response streams via `get_response_streams_by_chat_id(redis, f'channel:{message.channel_id}')` (**Source:** `routers/channels.py:161-169`).
- **Socket.IO Realtime Fan-out & Per-Room Redis Channels:** `socket/main.py` runs `python-socketio` ASGI with `JSONOnlyPacket` (skips binary scan per emit) and 16 MiB buffer (`main.py:89-105`), plus `AsyncRedisRoomChannelManager` (`socket/redis_room_channels.py:9-165`):
  - Publishes per-room Redis channels `{channel}#{namespace}#{room}` so worker instances with no local members **skip JSON decode and packet encode** completely!
  - Uses a `PING`/`PONG` barrier (`redis_room_channels.py:105-120`) before returning from `enter_room` / `connect` so Redis confirms subscription before events fire.
  - Note: Also uses `BEGIN IMMEDIATE` inside SQLite `_chat_transaction` (`models/chats.py:475`) and writer-serializing dummy `UPDATE` in `_lock_function` (`models/functions.py:116-119`) for SQLite compatibility — directly relevant to Theseus!
- **Background Runs & Append-Only Redis Streams (`runs.py`):**
  - `runs.py` tracks active `asyncio.Task`s by `run_id` and `item_id` locally and in Redis (with TTL heartbeat at `REDIS_TASK_TTL / 4` and distributed `stop` commands via Redis pub/sub, `runs.py:34-87`).
  - `append_response_stream()` appends NDJSON deltas via a **Redis Lua byte-length CAS** (`if redis.call('strlen', KEYS[1]) ~= tonumber(ARGV[1]) then return 0 end ... append ... expire`), preventing duplicate/corrupt appends across retries (**Source:** `runs.py:239-261`).
  - `apply_response_stream_events()` coalesces adjacent text deltas with `itertools.groupby`, and in-memory mode compacts the event list once length > 100 (`runs.py:268-291`).
- **Message Tree Hydration & Repair:** `ChatMessage` keeps `parent_id` indexed (`(chat_id, parent_id)`) plus an unfinished-assistant probe index `(chat_id, role, done)` (**Source:** `chat_messages.py:272-319`). On load, `childrenIds` is defensively *reconstructed* from `parentId` links (`chat_messages.py:591-604`) so legacy/migrated rows stay consistent.

#### Multi-agent & autonomous workflow evaluation
- **(a) Agent coordination:** **Basic.** Multiple `@model` / `@app` mentions can be triggered in one message (`for mention in model_mentions.values():`), and replies auto-route to the referenced model, but there is **no** built-in supervisor, turn-taking protocol, or inter-agent private channel like LobeHub.
- **(b) Context isolation:** **Weak in channels, standard in 1:1 chats.** Channel thread history is flattened into plain `username: text` lines sent to the model; no separate private agent working transcript per channel turn (compare LobeHub `channel_messages` vs `topics`).
- **(c) Asynchronous execution:** **Good.** `runs.py` decouples generation tasks from HTTP connections with Redis stream snapshots, heartbeat TTLs, and distributed cancel.
- **(d) Information sharing:** **Strong for humans + documents.** `access_grant` unifies sharing across notes, knowledge, models, prompts, tools, channels, and files; Yjs/pycrdt enables real-time collaborative note/canvas editing.
- **(e) Deterministic state management:** **Good for SQLite/Redis mechanics.** `BEGIN IMMEDIATE`, Lua `strlen` CAS append, `etag = updated_at`, and defensive `childrenIds` reconstruction from `parent_id` are pragmatic; less strict on turn/attempt fencing or claim-time input manifests than LibreChat/LobeHub.
- **(f) Resource efficiency:** **Very good.** `AsyncRedisRoomChannelManager` avoids wasted cluster fan-out; `JSONOnlyPacket` cuts Socket.IO CPU; `groupby` delta coalescing + >100-event compaction keeps stream memory bounded; `chat_message_chat_role_done_idx` accelerates unfinished-reply scans.

#### Licensing, dependencies & adopt-vs-build assessment
- **CRITICAL AGPL-3.0 Legal/License Analysis (Clause 4):**
  - Open WebUI's root `LICENSE` (governing all code contributed/modified after commit `60d84a3aae9802339705826e9095e272e3c83623`) imposes Clause 4 as a *"material condition"*: prohibiting altering/removing/obscuring/replacing any "Open WebUI" branding (name, logo, visual/textual/symbolic identifiers) unless (i) ≤ 50 natural-person end users in any rolling 30-day period, (ii) prior written permission, or (iii) enterprise license.
  - Because **AGPL-3.0** guarantees recipients the right to modify/redistribute (including removing non-legal UI branding) for *any* number of users without obtaining a separate enterprise license, Clause 4 is a classic **"additional restriction" incompatible with AGPL-3.0 §7/§10**.
  - Pre-`60d84a3a` code is MIT (`< a76068d6`) or BSD-3-Clause (`a76068d6..60d84a3a`), which are compatible in principle, but auditing individual files/lines across that commit boundary (especially for Channels, `runs.py`, and `chat_messages.py` which evolved heavily in 2025–2026) is brittle and high-risk.
- **Classification:** **Design inspiration only.**
- **Takeaways to re-implement natively (clean-room):** `ChannelMember` mutually exclusive human/bot constraint; `(channel_id, parent_id, created_at)` thread indexing + `reply_to_id` separation; Lua/CAS append-only stream log + delta coalescing + >100-event compaction; `BEGIN IMMEDIATE` / dummy-`UPDATE` SQLite writer lock pattern; per-room pub/sub topic filtering (if Theseus ever scales beyond single-process); **and** explicitly *avoid* in-process DB-stored Python execution (`Functions`) and implicit message-author file access inside shared rooms.

---

### 4. A2A (Agent2Agent Protocol v1.0) — `a2aproject/A2A`

*Pinned:* `main` @ `bdd9c9edfaeb11c33714fee059bd73c65ddda4d9` (`2026-12-19`). *License:* **Apache-2.0** (Linux Foundation `lf.a2a.v1`). *Note:* **IBM ACP (`i-am-bee/acp`) has merged into A2A** (`i-am-bee/acp/README.md` banner).

#### Protocol surface
- **Core RPCs (`specification/a2a.proto:19-140`):** `SendMessage` (`POST /message:send`), `SendStreamingMessage` (`POST /message:stream`), `GetTask`, `ListTasks` (new in v1.0, cursor-paginated + `status_timestamp_after` + `include_artifacts`), `CancelTask`, `SubscribeToTask` (fails with `UnsupportedOperationError` on terminal tasks), `GetExtendedAgentCard`, and Push Notification Config CRUD (`Create`/`Get`/`List`/`Delete`). Optional `{tenant}` route prefix across every method.
- **Discovery (`AgentCard`, `a2a.proto:362-453`):** Self-describing manifest (typically `/.well-known/agent-card.json`) with ordered `supported_interfaces` (`JSONRPC`, `GRPC`, `HTTP+JSON` + per-interface `protocol_version`), `capabilities` (`streaming`, `push_notifications`, `extensions[]`, `extended_agent_card`), `skills[]`, OpenAPI 3.2 `security_schemes` (API Key, HTTP Auth, OAuth 2.0 w/ `pkce_required` & Device Code RFC 8628, OIDC, mTLS), and **JWS `signatures[]`** (RFC 7515 + RFC 8785 canonicalization).
- **Data Model (`a2a.proto:167-322`):**
  - `Task` (`id`, `context_id`, `status: {state, message, timestamp}`, `artifacts[]`, `history[]`, `metadata`).
  - `TaskState`: `SUBMITTED`, `WORKING`, `COMPLETED`, `FAILED`, `CANCELED`, `INPUT_REQUIRED` (interrupted), `REJECTED` (terminal), `AUTH_REQUIRED` (interrupted).
  - `Message` (`message_id`, `context_id`, `task_id`, `role: USER|AGENT`, `parts[]`, `extensions[]`, `reference_task_ids[]`).
  - `Part`: `oneof { text, raw (bytes), url, data (JSON Value) }` + `filename`, `media_type`, `metadata`.
  - `Artifact` (`artifact_id`, `name`, `description`, `parts[]`, `extensions[]`).
  - `StreamResponse`: `oneof { task, message, status_update (TaskStatusUpdateEvent), artifact_update (TaskArtifactUpdateEvent w/ append & last_chunk) }`.

#### Underlying engineering (spec-anchored)
- **Universal protobuf source of truth:** v1.0 removed the v0.3 `kind` discriminator in favor of JSON member-based polymorphism and `SCREAMING_SNAKE_CASE` enums; removed `final` boolean on `TaskStatusUpdateEvent` in favor of binding-native stream closure (**Source:** `docs/whats-new-v1.md:11-73`).
- **Delivery guarantees (`docs/specification.md:623-682, 821-863`):** Three complementary modes: polling (`GetTask`), streaming (`SendStreamingMessage` / `SubscribeToTask`), and webhooks (`POST {webhook_url}` with `StreamResponse` JSON, **at-least-once delivery**, recommended 10–30 s timeout). Multiple concurrent streams per task **MUST** receive the same events in the same order; closing one stream MUST NOT affect others; task lifecycle is independent of stream lifecycle.
- **Key gaps in A2A v1.0:**
  - **No normative `Last-Event-ID` / `seq` replay cursor** in `a2a.proto` — `SubscribeToTaskRequest` carries only `(tenant, id)` (`a2a.proto:749-755`). Reconnection opens a fresh stream; missed intermediate deltas require polling `GetTask` (`history_length`)!
  - **No token-usage / cost envelope** in core `a2a.proto` (would need an extension URI).
  - **No fine-grained tool-call/thinking events** — A2A intentionally treats peer agents as *opaque* ("black-box") collaborators!
- **Security guidance (`docs/specification.md:3111-3131, 3251`):** Explicit SSRF validation requirements for both webhook URLs and `Part.url` file references, mandatory webhook auth credentials, client-side rate limiting, HTTPS requirement, and caller-scoped task visibility (`GetTask`/`ListTasks`).

#### Multi-agent & autonomous workflow evaluation
- **(a) Agent coordination:** **Purpose-built for horizontal inter-agent delegation** across vendors/frameworks (and now incorporates IBM ACP).
- **(b) Context isolation:** **Strong by design.** Agents are opaque peers; only explicit `Message.parts`, `reference_task_ids`, and `Artifact`s cross the boundary — never internal prompts or tool traces.
- **(c) Asynchronous execution:** **Strong.** `SendMessageConfiguration.return_immediately = true` (`a2a.proto:160`), `INPUT_REQUIRED`/`AUTH_REQUIRED` interrupt states, `SubscribeToTask`, and webhook push notifications.
- **(d) Information sharing:** **Good** for structured `data` JSON, files (`raw`/`url`), and chunked `Artifact`s (`append`/`last_chunk`). No shared workspace room/presence model.
- **(e) Deterministic state management:** **Good task FSM** (`TaskState`), weak on replay ordering after disconnect (no `seq` cursor).
- **(f) Resource efficiency:** **Good.** `ListTasks` defaults `include_artifacts = false` (`a2a.proto:699`) and bounds `history_length`; webhook mode avoids holding open idle SSE sockets for hours-long tasks.

#### Licensing, dependencies & adopt-vs-build assessment
- **Classification:** **Integrate via adapter/protocol/sidecar** (NOT core internal event bus).
- **Why:** Apache-2.0 compatible. Use A2A v1.0 **only at the inter-agent / remote-peer boundary** (e.g., exposing a Theseus agent/task as an A2A server or delegating to a remote A2A peer via `a2a-python` SDK, enforcing Theseus's existing SSRF rules and `ToolApprovalStore` for outbound delegation/webhooks). Do **not** use A2A for local UI streaming or replace `src/harness/contract.py` (A2A intentionally hides thinking/tools/usage that a harness UI needs).

---

### 5. AG-UI (Agent-User Interaction Protocol v1.0) — `ag-ui-protocol/ag-ui`

*Pinned:* `main` @ `1ff38611f020c2d171c289bcfe4e570b7927c269` (`2026-12-19`). *License:* **MIT License**.

#### Protocol surface
- **Single-source JSON Schema (`spec/1.0/schema.json`)** generating TypeScript and Python Pydantic models (`sdks/python/ag_ui/_generated/models.py`), with `extra="allow"`, `camelCase` wire aliases, and automatic omission of unset optional fields (`_omit_fields_without_value`, `models.py:18-84`).
- **31 Event Types (`EventType`, `models.py:87-120`):**
  - *Lifecycle:* `RUN_STARTED`, `RUN_FINISHED` (`outcome`: `success` w/ `pending_tool_call_ids` | `interrupt` w/ `Interrupt[]` | `cancelled`), `RUN_ERROR`, `STEP_STARTED`, `STEP_FINISHED`.
  - *Text:* `TEXT_MESSAGE_{START,CONTENT,END,CHUNK}`.
  - *Reasoning (replaced deprecated `THINKING_*` in 1.0):* `REASONING_{START,END}`, `REASONING_MESSAGE_{START,CONTENT,END,CHUNK}`, `REASONING_ENCRYPTED_VALUE`.
  - *Tools:* `TOOL_CALL_{START,ARGS,END,CHUNK,RESULT}`.
  - *State & Activity sync:* `STATE_SNAPSHOT`, `STATE_DELTA` (**RFC 6902 JSON Patch**), `MESSAGES_SNAPSHOT`, `ACTIVITY_SNAPSHOT`, `ACTIVITY_DELTA` (RFC 6902 patch).
  - *Multi-agent (new in 1.0):* `SUBAGENT_STARTED` (`subagent_run_id`, `parent_subagent_run_id`, `parent_tool_call_id`, `parent_message_id`), `SUBAGENT_FINISHED` (`success` | `suspended` w/ `interrupt_ids`), `SUBAGENT_ERROR` (non-fatal to parent run!).
  - *Escape hatches:* `RAW` (untranslated provider event + `source`), `CUSTOM`.
- **Roles & Multimodal Content:** `developer | system | assistant | user | tool | activity | reasoning`; typed media parts (`TextPart`, `ImagePart`, `AudioPart`, `VideoPart`, `DocumentPart`) with `DataSource`/`UrlSource`/`FileSource` (`types.py:26-59`).
- **Capabilities (`capabilities.py:26-41`):** Structured capability groups (`Identity`, `Transport`, `Tools`, `Output`, `State`, `MultiAgent`, `Reasoning`, `Multimodal`, `Execution`, `HumanInTheLoop`). Note a documented footgun in `capabilities.py:15-23`: because `extra="allow"` is set globally, passing the old `sub_agents` spelling silently succeeds as an extra field while `subagents` stays `None`!

#### Underlying engineering (source-anchored)
- **Versioning & unknown-field preservation:** `RunAgentInput.protocol_version` and `RunStartedEvent.protocol_version` negotiate versions in-band; Python SDK deliberately leaves `protocol_version` defaulting to `None` so producers must declare truthfully (`ag_ui/core/version.py:11-34`). Unknown fields survive round-trips via `extra="allow"`.
- **Subagent attribution (`Attributable`, `models.py:150-165`):** Every content/progress event, message, and interrupt carries optional `subagent_run_id`, allowing a client to demultiplex concurrent nested subagents on one SSE stream without replaying history.
- **Interrupt/Resume model (`models.py:1528-1746`):** Instead of holding an open RPC/socket during approval, the run ends with `RUN_FINISHED(outcome={type: "interrupt", interrupts: [{id, reason, message, tool_call_id, response_schema, expires_at}]})`. Resuming starts a **new run** carrying `resume: [{interrupt_id, status: "resolved"|"cancelled", payload, metadata}]`. Notice `expires_at` format is unconstrained in schema (documented divergence between TS/Python/.NET in `models.py:1690-1706`).
- **Non-double-counting `TokenUsage` (`models.py:1749-1808`):** Strictly defines `input_tokens` and `output_tokens` as *inclusive totals*, with `reasoning_tokens`, `cached_input_tokens`, and `cache_write_input_tokens` explicitly as *subsets* (never added on top), capped at JSON safe integer `9007199254740991`. Reported on `RUN_FINISHED.usage[]` per `(provider, model)` — includes subagents inside the run, excludes child runs spawned under `parent_run_id`.
- **Transport encoder (`encoder/encoder.py:7-36`):** Despite declaring `AGUI_MEDIA_TYPE = "application/vnd.ag-ui.event+proto"`, the Python `EventEncoder` **only encodes SSE JSON** (`data: ...\n\n`) with no SSE `id:` sequence numbers.

#### Multi-agent & autonomous workflow evaluation
- **(a) Agent coordination:** **Streaming observation only** (no routing/scheduling/delegation RPCs — pair with A2A or host orchestrator). Very clean representation of *nested* subagent streams.
- **(b) Context isolation:** **Good** for UI grouping (`subagent_run_id`), though all events share one stream unless filtered by the consumer.
- **(c) Asynchronous execution:** **Moderate.** Interrupt-as-terminal-run works cleanly over stateless HTTP, and `SUBAGENT_FINISHED(suspended)` propagates pause cleanly; lacks built-in reconnect `seq`/resume cursor or background-task webhook.
- **(d) Information sharing:** **Good** for shared app state (`STATE_DELTA` JSON Patch) and structured `ACTIVITY_*` widgets.
- **(e) Deterministic state management:** **Moderate.** Good `TokenUsage` invariants and `RunFinishedOutcome` discrimination, *but* lacks `turn_generation`/`attempt_token` staleness fencing, `seq` ordering IDs, retryable error taxonomy, and sealed single-claim permission semantics.
- **(f) Resource efficiency:** **Good.** `*CHUNK` shorthand events reduce wire chatter vs separate START/CONTENT/END; JSON Patch deltas avoid resending large state objects.

#### Licensing, dependencies & adopt-vs-build assessment
- **Classification:** **Integrate via adapter/protocol/sidecar** (optional translator at the edge) + **Design inspiration only** for two additive concepts.
- **Why:** MIT compatible. Do **not** replace `src/harness/events.py` with AG-UI (see comparison table below — Theseus's envelope is *stronger* on staleness fencing, error retries, liveness, and sealed approvals). *Worth considering as small additive improvements to Theseus (via future ADR):* (1) optional `subagent_run_id` / `parent_subagent_run_id` on `HarnessEvent` so nested subagents multiplex cleanly without falling back to `EXTENSION`, (2) optional `ACTIVITY_*` / RFC 6902 patch pattern for live workspace/doc panels, and (3) validating `TokenUsage` inclusive-total invariants against `src/harness/usage.py`.

---

### 6. Discovery Note: Emerging Complementary Protocols (No Filler)

Only two items discovered during the 2026 scan add genuinely distinct primitives beyond A2A, AG-UI, and MCP:

1. **A2UI v1.0 (`a2ui-project/a2ui`, Apache-2.0, `1ff5fdafe9b0d2d8ea310ef5e7ebc7742e12bd9d`):**
   - **Distinct primitive:** Declarative **UI-as-data** composition — agents stream layout JSON referencing a *host-owned component catalog*, rendered natively by the host (no executable HTML/JS, no WebView/iframe required) (**Source:** `README.md:1-55`).
   - **Fit for Theseus:** Lower-trust/lighter-weight complement to **MCP Apps** (sandboxed cross-origin iframes noted in Cindy research rank 26). Especially suited for structured approval/clarification forms, cards, and remote A2A subagents that cross trust boundaries. *Classification: Design inspiration / future optional adapter.*
2. **IBM ACP (`i-am-bee/acp`, Apache-2.0, `e5265ca9fa06c55cd011b1e81ee927f6d80af8f6`):**
   - **Status:** Officially **merged into A2A under the Linux Foundation** (last commit Aug 2025; `README.md` points to A2A migration guide). *Classification: Reject separately; track A2A instead.*
   - *Disambiguation:* Note that **ACP** in `docs/theseus/research/2026-12-16-cindy-patterns-for-theseus.md` refers to **Agent Client Protocol** (local coding-harness RPC), *not* IBM's Agent Communication Protocol.

*(Skipped as redundant/out-of-scope: ANP decentralized DID/JSON-LD discovery — unnecessary for local-first self-hosted Theseus; vendor-proprietary SDK protocols; enterprise-only SaaS platforms.)*

---

## Intra-Cluster Comparison & Deduplication Matrix

### A. Platform Primitives Side-by-Side

| Primitive / Concern | LobeHub (`canary`) | LibreChat (`main`) | Open WebUI (`main`) | Theseus Baseline (`efeee73b`) |
| --- | --- | --- | --- | --- |
| **License vs AGPL-3.0** | Community License (**incompatible** for porting) | **MIT** (compatible) | Open WebUI License Clause 4 (**incompatible** post-`60d84a3a`) | **AGPL-3.0** |
| **Conversation topology** | Session → **Topics** → **Threads** (4 types) + **Tree** (`parentId`) + `messageGroups` (`parallel`/`compression`) | **Message Tree** (`parentMessageId`) + child `subagentThread` convos | **Message Tree** (`parent_id`/`childrenIds` + `currentId`) + **Slack Channels** (`parent_id` thread + `reply_to_id`) | Linear message list + prefix-copy fork (`history_routes.py:825-895`) + browser `group.js` |
| **Multi-human + multi-agent rooms** | **Yes — dual-layer:** `channel_messages` (public) decoupled from agent `topics` (private) + `agentPairKey` | **No internal rooms** (`channels.js` = external Slack/Discord bridges) | **Yes — unified:** `channel_member` (`user_id` XOR `app_id`), `@model`/`@app` mentions, flattened thread prompt | Browser-coordinated group chat only |
| **Multi-agent orchestration** | `GroupOrchestrationSupervisor` (`speak`/`broadcast`/`delegate`/`exec_async_task`) + channel mention jobs | LangGraph `edges` handoffs + detached `subagentThread` + wake-up delivery | Parallel `@model` dispatch per message; no supervisor or turn-taking | Planned server-owned group orchestration ([EXECUTION_PLAN.md](../EXECUTION_PLAN.md) H5) |
| **Async / resumable streaming** | `channel_jobs` (`manifest` freeze, `writerHeld`/`isolatedAt`/`publicationRevoked`) + `agent_operations` | `GenerationJobManager` (5k/8 MiB buffer, 256 receipt pace, proxy-safe EOF, `sync` replay) + `queuedTurn` lane FSM | `runs.py` (Redis Lua `strlen` CAS append, `groupby` delta coalescing, >100 compaction, pub/sub stop) | In-memory `agent_runs` + SSE (detachable runs planned, Cindy rank 7) |
| **Search & indexing** | `ftsSearchSyncOutbox` (monotonic seq, coalescing, `priority=0` deletes, leases) + `pgvector` (fixed 1024-d) | MeiliSearch (`meiliIndex: true`, `_meiliIndex` sync flag) + compound sort indexes | SQL / vector RAG + SQLite `BEGIN IMMEDIATE` | SQLite + local RAG |
| **Artifacts / side-panel** | `documents`, `artboards`, `liveSurfaces`, `topicDocuments` | Content-addressed `exhibit` (`sha256`, `call.key`/`base` idempotent versions, `origin`) | Notes/Canvases (**Yjs/pycrdt** collaborative), Artifacts | Existing artifact/editor SSE extension events |
| **RBAC / Sharing / ACL** | `resourcePermission` (`view`/`use`/`edit`, KB inverts `use` vs `edit`) + channel membership + `requesterMemberId` | `aclEntry` bitmask (`permBits`, `inheritedFrom`, `expiredAt`) + immutable `share.fileSnapshots` | `access_grant` (`user`/`group`/`team`/`anyone:*`) across 7 resource types | Owner-scoped sessions + Fernet endpoints |
| **Usage & cost accounting** | `bigint` rollups, `NULL` = unmeasured, promoted `messages.usage` jsonb + expression indexes | Integer micro-credits (`1000 = \$0.001`), in-flight `reservations[]` w/ TTL | SQL json-extracted `input_tokens`/`output_tokens`, daily TZ buckets | `src/harness/usage.py` `CumulativeUsageTracker` (reset/epoch detection) |
| **Client sync** | `clientId` dedupe + channel `version` delta cursor vs `sequence` | `clientRequestId` + `fingerprint` idempotency + `generationWriteEpoch` | `etag = updated_at` + Socket.IO per-room Redis channels w/ `PING`/`PONG` barrier | Single-user local-first SSE |
| **Extensibility & safety** | `ToolIntervention` DB record; plugin/MCP | MCP + Skills (`manual`/`alwaysApplied`) + `codeAttachmentEpoch` | DB-stored in-process Python `Functions` (high risk) + MCP/OpenAPI | `ToolApprovalStore` sealed single-claim + bubblewrap containment |

### B. Focused Protocol Comparison: Theseus `src/harness/events.py` vs AG-UI v1.0 vs A2A v1.0

| Dimension | Theseus `HarnessEvent` ([`src/harness/events.py`](../../../src/harness/events.py)) | AG-UI v1.0 (`ag_ui/_generated/models.py`) | A2A v1.0 (`specification/a2a.proto`) |
| --- | --- | --- | --- |
| **Primary boundary** | Internal harness-to-core/UI contract (17 kinds + `extension`) | Vertical agent-to-frontend stream (31 event types) | Horizontal opaque agent-to-agent task delegation (`Task`/`Message`/`Artifact`) |
| **Turn / staleness fencing** | **Strong:** `turn_generation` + `attempt_token` + `belongs_to_turn()` (`events.py:232-244`) | Weak: `thread_id` + `run_id` + `parent_run_id` (no generation/attempt token) | Task-scoped (`task_id`, `context_id`, `reference_task_ids`); no generation fencing |
| **Ordering & replay cursor** | Optional `seq: int` (`events.py:89, 497`) + `parse_sse_frame` `id:` | **Absent** (no `seq` field on `BaseEvent`) | **Absent** (in-stream ordering MUST hold, no `Last-Event-ID` cursor) |
| **Subagent attribution** | **Gap:** single `AGENT_TASK_UPDATE` kind + coarse `scope: TURN \| BACKGROUND` | **Strong:** `subagent_run_id` mixin (`Attributable`) + `parent_subagent_run_id` + non-fatal `SUBAGENT_ERROR` | Separate child `Task` (linked via `reference_task_ids`); opaque internals |
| **Liveness & terminality** | **Strong:** normative `is_terminal()` & `is_liveness()` predicates (`events.py:192-230`) | `RUN_FINISHED`/`RUN_ERROR` terminality; no liveness predicate | `TaskState` terminal/interrupted enums; no liveness predicate |
| **Error & retry taxonomy** | **Strong:** `error_data()` w/ `reason`, `will_retry`, `retry_attempt`, `max_retries`, `terminal`, `status` | Minimal: `message` + open `code: str` | `TASK_STATE_FAILED` / `REJECTED` + binding-level `google.rpc.Status` / JSON-RPC errors |
| **Human-in-the-loop / approvals** | **Strongest:** `INTERACTION_REQUEST`/`RESOLVED` + `ToolApprovalBridge` (sealed single-claim, `history` never grants!) | `RUN_FINISHED(outcome="interrupt")` + `Interrupt` (`response_schema`, `expires_at`) + `resume[]` | `TASK_STATE_INPUT_REQUIRED` / `AUTH_REQUIRED` (no sealed action schema) |
| **Usage / cost accounting** | `USAGE` kind + `CumulativeUsageTracker` (reset detection, currency-tagged cost) | `RUN_FINISHED.usage[]` (`TokenUsage`: strict subset/inclusive invariant, no cost field) | **Absent** from core proto |
| **Structured UI / state sync** | `PLAN_UPDATE`, `TURN_DIFF`, `EXTENSION` (preserves native payloads) | `STATE_SNAPSHOT`/`STATE_DELTA` (RFC 6902), `ACTIVITY_SNAPSHOT`/`ACTIVITY_DELTA`, `MESSAGES_SNAPSHOT` | `TaskArtifactUpdateEvent` (`append`, `last_chunk`), `Part.data` JSON (pair w/ A2UI) |
| **Wire compatibility** | Strict additive, `unknown_kind` → `EXTENSION`, unknown `scope` → `BACKGROUND` (`events.py:129-158`) | `extra="allow"` + `protocol_version` (documented `sub_agents` silent-extra footgun!) | Proto3 + `A2A-Version` + `AgentExtension` URI (`required: bool`) |

**Key takeaway:** Do **not** adopt AG-UI or A2A as Theseus's core internal contract. Keep `src/harness/events.py` authoritative (per `ADR 0001`), optionally enrich it with **`subagent_run_id`** attribution and **bounded resumable replay** (LibreChat pattern), and add **A2A** (delegation) / **AG-UI** (external UI) / **A2UI** (declarative cards/forms) strictly as *edge adapters*.

---

## Open Questions & Verification Notes

### Open questions requiring design/ADR decisions before implementation
1. **Topology for Theseus:** Should Theseus standardize on a single **parent-pointer message tree** for 1:1 chats while introducing a **decoupled Channel/Thread model** (LobeHub-style public timeline vs private agent transcript) for multi-agent/multi-human rooms — and how does that interact with existing `routes/history/history_routes.py:825-895` fork semantics and RP branch-local state (Roleplay synthesis R5)?
2. **File/context authority in shared rooms:** If Theseus adds multi-user + `@agent` channels, should attached files follow **invoking-user ACL intersection** or **explicit room-scoped snapshotting** (LibreChat `fileSnapshots`) to avoid the Open WebUI `message_user` file-leakage nuance noted in `routers/channels.py:1424-1430`?
3. **Resumable stream storage on SQLite:** Without Redis, should Theseus back resumable generation logs with bounded in-memory ring buffers + SQLite checkpoint snapshots (LibreChat `GenerationJobManager` pattern), or periodic CAS-appended SQLite rows (Open WebUI `runs.py` pattern)?
4. **Nested subagent identity in `HarnessEvent`:** Should `src/harness/events.py` add optional `subagent_run_id` / `parent_subagent_run_id` fields (additive, `EVENT_SCHEMA_VERSION`-compatible) when implementing Lead/Worker orchestration (Cindy rank 27)?
5. **A2UI vs MCP Apps:** Evaluate whether lightweight declarative JSON forms (A2UI) cover Theseus's approval/question/card needs sooner and more safely than sandboxed MCP Apps iframes.

### Unverified at runtime & exact verification performed
- **Checks performed:**
  - Read Theseus `docs/theseus/decisions/0001-harness-contract.md`, `src/harness/events.py`, headers of `src/harness/usage.py` & `src/harness/interactions.py`, and skimmed `2026-12-16-cindy-patterns-for-theseus.md`, `2026-12-16-sillytavern-patterns-for-theseus.md`, and `2026-12-19-roleplay-oss-synthesis.md`. Verified HEAD `efeee73bca4eef0f0250f584bcd2d87836261401` on `dev`.
  - Verified exact root `LICENSE` texts via GitHub API for all 7 repos (plus Open WebUI `LICENSE_NOTICE` and `LICENSE_HISTORY`), confirming repo redirects (`lobe-chat` → `lobehub`, `danny-avila/LibreChat` → `LibreChat-AI/LibreChat`, `google/A2A` → `a2aproject/A2A`, `google/A2UI` → `a2ui-project/a2ui`).
  - Sparse-cloned (`--depth 1 --filter=blob:none --sparse`) into `/tmp/comms-research/ai-native-chat/` and inspected all cited schemas, routers, runtimes, protos, and generated models directly. Cleaned up `/tmp/comms-research/ai-native-chat/` after writing this report.
- **Not verified at runtime:**
  - No platform was booted or benchmarked (latency, memory, SQLite lock contention, Redis throughput, MeiliSearch sync lag).
  - Open WebUI's exact per-file commit provenance relative to `60d84a3aae9802339705826e9095e272e3c83623` was **not** audited — therefore all Open WebUI code is treated as non-portable.
  - Open WebUI's `get_accessible_message_files` implementation and channel upload ACL copy semantics were not traced past `routers/channels.py:1424-1430`.
  - LobeHub's client-side state store (`src/store/chat`) and `channel` runtime service implementation (beyond DB schemas & `GroupOrchestration*`) were not inspected in full.
  - LibreChat's `RedisJobStore` Lua scripts and `api/server/routes/channels.js` Slack/Discord internals were not inspected in full.
  - Legal compatibility conclusions are engineering licensing assessments, **not formal legal advice**.

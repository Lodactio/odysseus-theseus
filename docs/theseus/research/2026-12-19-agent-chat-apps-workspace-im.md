# Workspace & Plugin IM Chat Servers — Architectural Research for Odysseus-Theseus

- **Date:** 2026-12-19 *(access window: 2026-12-19 / 2026-12-20 UTC)*
- **Theseus baseline:** `c2d2797` on `dev` (license: **AGPL-3.0**; stack: Python / FastAPI / SQLAlchemy / SQLite WAL + vanilla ES-module JS; local-first / self-hosted)
- **Status:** research only — no application code, tests, scripts, dependencies, configs, `README.md`, UI, or architectural decisions modified
- **Companion / cross-referenced research:**
  - [Master Synthesis (`2026-12-19-comms-synthesis.md`)](2026-12-19-comms-synthesis.md) — baseline synthesis of the 5-layer separation and the **"Unplug All the AI" litmus test** *(written at earlier `dev` commit `efeee73`)*
  - [Team Messaging Platforms (`2026-12-19-comms-team-messaging.md`)](2026-12-19-comms-team-messaging.md) — **Mattermost core** (`mattermost/mattermost`) and Playbooks are already audited there and **not duplicated here**; this report focuses strictly on `mattermost/mattermost-plugin-agents` and its built-in MCP server.
- **Method & confidence:** Read-only shallow blobless clones (`git clone --depth 1 --filter=blob:none --no-checkout`) into `/tmp/agent-chat-apps/workspace-im/`, inspected via `git show` / `git grep` / `git ls-tree` (cleaned up after capture), plus GitHub API metadata for stars/push timestamps. Nothing was built, executed, deployed, or load-tested. Source readings reflect static files at the pinned SHAs below; runtime behavior, performance, and legal compliance are **not** certified.
- **Legal disclaimer:** All license entries reflect direct verbatim inspection of repository `LICENSE` / `LICENSE.txt` / `enterprise/LICENSE` / `README.md` files rather than GitHub SPDX badges. They are engineering triage notes, **not legal advice**; flag every carve-out, third-party notice, dual-license, or IP-assignment clause for qualified legal review before reusing code.

---

## Sources & Licensing Table

| Project | Repository URL | Pinned Commit / Version (Access Date) | Stars / Last Push (Maturity) | Verified Root License & Carve-Outs (Verbatim Inspection) | Primary Stack | Portability vs Theseus (AGPL-3.0) |
| --- | --- | --- | --- | --- | --- | --- |
| **Colanode** | [colanode/colanode](https://github.com/colanode/colanode) | `d649523637f0f059c936418488165d4a689da27c` (`1.0.0`, `package.json`; accessed 2026-12-20 UTC) | ~5,266 stars; last push `2026-04-03` (~8.5 mo inactive — maintenance risk) | **Apache-2.0** (`LICENSE`; no `enterprise/` or `ee/` carve-out found; no `NOTICE` file present) | TypeScript monorepo: Fastify 5, Kysely, Postgres (`pgvector`), Redis, BullMQ, `@tus/server`, Yjs CRDT; client SQLite (`better-sqlite3` desktop / `@sqlite.org/sqlite-wasm` web) | **Design/schema only** — Apache-2.0 is compatible with AGPL-3.0, but TS/Yjs/Postgres stack differs from FastAPI/SQLite. |
| **Tailchat** | [msgbyte/tailchat](https://github.com/msgbyte/tailchat) | `1525b3e1a4b5796b891537ecc79f7531f7153a02` (`v1.11.23`; accessed 2026-12-20 UTC) | ~3,651 stars; last push `2026-11-25` (active) | **Apache-2.0** (`LICENSE`, **with verbatim Apache Jackrabbit / W3C Software Notice boilerplate appended at lines 203–264** — likely copy-paste artifact, flag for legal review). Sub-app licenses: `apps/cli/LICENSE` (**MIT**, MsgByte), `apps/github-app/LICENSE` (**ISC**, moonrailgun), `client/desktop/LICENSE` (**MIT**, Electron React Boilerplate). No `enterprise/` or `ee/` carve-out. | TypeScript monorepo: Moleculer microservices, Mongoose/MongoDB 4, Redis, MinIO, Socket.IO (+ msgpack), `oidc-provider`, React + `mini-star` dynamic plugin microkernel | **Design/schema only** — Apache-2.0/MIT/ISC compatible with AGPL-3.0; Moleculer/MongoDB stack mismatch. Confirm `LICENSE` tail quirk with legal counsel. |
| **Chatwoot** | [chatwoot/chatwoot](https://github.com/chatwoot/chatwoot) | `d372548ec7fdbe71ca9a31fa50513a2578a28e39` (`4.21.0`, `VERSION_CW`; accessed 2026-12-20 UTC) | ~41,684 stars; last push `2026-12-18` (very active / mature) | **GitHub API reports `NOASSERTION` — verified MIT (Expat) core with proprietary `enterprise/` carve-out.** Root `LICENSE`: *"All content that resides under the `enterprise/` directory of this repository, if that directory exists, is licensed under the license defined in `enterprise/LICENSE`. ... Content outside of the above mentioned directories or restrictions above is available under the 'MIT Expat' license."* `enterprise/LICENSE` (**Chatwoot Enterprise License**, © 2017–2026 Chatwoot Inc.): production requires paid seat subscription + Chatwoot Enterprise Terms; **retains all right, title and interest in modifications/patches for Chatwoot Inc.**; dev/test allowed without subscription; redistribution/sublicensing forbidden. Third-party exception: `vendor/assets/stylesheets/selectize.LICENSE`. | Ruby on Rails, PostgreSQL (`pgvector:pg16`), Redis, Sidekiq, ActionCable, Vue/Vite frontend | **Conditional (MIT parts only — design/patterns)** — MIT outside `enterprise/` is compatible with AGPL-3.0 (Ruby → port patterns, not files). **NEVER copy, port, or derive from `enterprise/`** (incl. ALL MCP client code & 350 Captain files). |
| **Mattermost Agents Plugin** | [mattermost/mattermost-plugin-agents](https://github.com/mattermost/mattermost-plugin-agents) | `8693c3b220e6c2f83cc1b95970826978b0aa056a` (`v2`, `plugin.json` `id: "mattermost-ai"`, `min_server_version: "12.0.0"`; accessed 2026-12-20 UTC) | ~259 stars; last push `2026-12-19` (actively developed official plugin) | **GitHub API reports `Apache-2.0` — verified Apache-2.0 with `enterprise/` proprietary carve-out!** `LICENSE.txt` (Apache-2.0, © 2024 Mattermost; 1,329 files cite `LICENSE.txt`) + `NOTICE.txt` (large third-party attributions). **Carve-out:** `enterprise/` (3 Go files: `license.go`, `license_test.go`, `enterprisetest/checker.go`) cites `LICENSE.enterprise` *(whose root pointer text reads `./server/enterprise/LICENSE`, a stale path from `mattermost/mattermost`; actual file is `enterprise/LICENSE`)*. `enterprise/LICENSE` is the **Mattermost Source Available License (MSAL)**: requires paid E20 subscription for production; assigns IP of modifications/patches to Mattermost. `README.md` explicitly states Apache-2.0 except `enterprise/` under MSAL. | Go (`github.com/modelcontextprotocol/go-sdk v1.9.1`, `sqlx`, SQLite drivers + Postgres), Mattermost Plugin RPC, React/TS webapp | **Conditional (Apache-2.0 parts outside `enterprise/`)** — Go → port architecture/protocols, not files. Review `NOTICE.txt` before reusing any code. **NEVER copy or port from `enterprise/`** (MSAL). |

---

## Executive Summary

These four implementations represent the **four major patterns for extending real chat software with workspaces, plugins, automation queues, and agents**—without conflating LLM orchestration into a fragile monolith:

1. **Unified Local-First Node Graph + Yjs CRDT (`colanode`):** Colanode proves that channels, DMs, messages, rich-text pages, structured databases, records, files, and folders can share **one unified `nodes` table** (`id` = lowercase monotonic ULID + 2-char type suffix), **one `node_paths` closure table** for ACL/hierarchy queries, **one `node_updates` Yjs CRDT log** ordered by a Postgres sequence `revision`, and **one client SQLite + contentless FTS5 (`contentless_delete=1`)** mirror with offline `mutations` outbox and `cursors`. Equally striking: **all AI jobs (`assistant.respond`, `node.embed`, `document.embed`) are currently commented out** in `apps/server/src/jobs/index.ts`, leaving a working zero-AI local-first workspace (though remnants like `selectedContextNodeIds` remain in `message.ts`).
2. **Dynamic Frontend Microkernel + Panel-Typed Groups (`tailchat`):** Tailchat's "noIM" design turns every group into a drag-and-drop tree of typed `GroupPanel`s (`0` text channel, `1` folder, `2` plugin panel), letting third-party plugins inject panels, custom message renderers, chat input actions, inbox items, cards, routes, and permissions via `mini-star` (`@capital/common`, `@capital/component`) with **zero AI in core**. The trade-offs are instructive for Theseus: (a) **in-process plugin JS has no iframe/sandbox isolation**, (b) **Moleculer + MongoDB 4 + Redis + MinIO** is heavy for local-first single-node deployments, and (c) `openapi/bot.service.ts` posts raw webhook JSON with **no HMAC signature, retry queue, or SSRF guard** (much weaker than Theseus's existing `webhook_signing.py` and Chatwoot's `Webhooks::Trigger`).
3. **Production Conversation State Machine + Fail-Open Bot Handoff (`chatwoot`):** Chatwoot (MIT core) gives the cleanest battle-tested schema for human–bot ticket/inbox lifecycle: 4-state `status` (`open | resolved | pending | snoozed`), `priority`, **separate human `assignee` and polymorphic `ai_assignee` (`AgentBot` vs `Captain::Assistant`)**, `waiting_since` SLA clock with transient `preserve_waiting_since` so bot acknowledgements don't mask unattended conversations, **`bot_handoff!`**, `private: true` internal notes inside the shared timeline, `echo_id` optimistic UI reconciliation, HMAC-signed SSRF-guarded `AgentBot` webhooks (`SafeFetch.fetch`), and a **fail-open safety valve** that flips `pending → open` with an activity message if the bot webhook fails after retries. **Crucial boundary:** ALL Chatwoot MCP code (client-only, NOT a server) and 350 Captain files live in proprietary `enterprise/`.
4. **Zero-AI Host + Out-of-Process Plugin + Built-In Chat-as-MCP-Server (`mattermost-plugin-agents`):** This is the **single strongest architectural reference in this cluster** for Theseus's 5-layer invariant. Mattermost itself stays zero-AI; the Go plugin stores private AI state (`agents`, `agent_versions`, `conversations`, `turns`) in its own `store/`, projects streaming output onto normal Mattermost `Post`s with **self-fencing leases** (`turnLeaseMaxAge = 30s < StaleStreamThreshold = 60s`) and atomic `RecoverAbandonedStreams`, enforces **requester-only tool approval** (`ErrNotRequester`, `ErrStaleToolClick`), and exposes a **built-in Mattermost MCP Server** across **three transports** (`inmemory`, `stdio`, `http`) from **one typed `MattermostToolProvider` catalog** (172 documented tools in `docs/mcp_tools.md`, dynamic `search_tools`/`load_tool` BM25 meta-tools, per-request `allowStateChangingTools` predicate, and `create_post` requiring display-name confirmation to prevent wrong-room LLM spam).

---

## Per-Implementation Deep Dive

### 1. Colanode (`colanode/colanode` @ `d649523`)

> **Maintenance note:** Last pushed `2026-04-03` (~8.5 months prior to `2026-12-20 UTC`). Treat as a stable design reference rather than an actively evolving upstream dependency.

#### Product & Conversation Surface
- **Unified workspace ("Slack + Notion"):** Multi-server client connects to workspaces containing **Spaces**, **Channels** (`channel`), **1:1 DMs / Chats** (`chat`), **Messages** (`message`), **Folders** (`folder`), **Rich-Text Pages** (`page`), **Customizable Databases** (`database`, `database-view`, `field`, `field-value`, `record` with table/kanban/calendar views), and **Files** (`file`).
- **README vs. source discrepancy (verified):** `README.md` states *"Messages and file operations don't support concurrent edits and use simpler database tables."* In the actual schema at `d649523`, **`message` is a full unified `Node`** stored in `nodes` and backed by `node_updates` Yjs CRDT deltas just like pages and records (`packages/core/src/registry/nodes/message.ts`, `apps/server/src/lib/nodes.ts`).
- **Message shape (`packages/core/src/registry/nodes/message.ts:10-18`):**
  - `subtype: z.enum(['standard', 'question', 'answer'])` (`:12`)
  - `parentId: z.string()` (channel/chat/parent node)
  - `referenceId: z.string().nullable().optional()` (`:15`) — reply/reference linkage
  - `content: Record<string, Block> | null | undefined` (`blockSchema`)
  - **`selectedContextNodeIds: z.array(z.string()).optional().nullable()`** (`:17`) — first-class workspace-node context references attached directly to a message (remnant of the disabled AI assistant).
- **1:1 Chat constraint (`packages/core/src/registry/nodes/chat.ts:14-35`):** `chatModel.canCreate` strictly enforces `Object.keys(collaborators).length === 2` containing `context.user.id` — immutable once created (`canUpdateAttributes`, `canDelete`, `canReact` all return `false`).
- **No native topic/thread-resolution primitive** comparable to Zulip topics or Chatwoot statuses; messages live flat under a channel/chat node with optional `referenceId`.

#### Underlying Chat Server Engineering
- **Unified `Node` + `Document` data model (`apps/server/src/data/schema.ts`):**
  - Core server tables: `accounts`, `devices`, `workspaces`, `users`, **`nodes`**, **`node_updates`**, `node_interactions` (`first_seen_at`, `last_seen_at`, `first_opened_at`, `last_opened_at`), `node_reactions` (soft-deleted via `deleted_at`), `node_tombstones`, **`node_paths`** (closure table), `collaborations`, **`documents`**, **`document_updates`**, `uploads`, `counters`, plus pgvector `node_embeddings` / `document_embeddings` migrations (`00017`–`00019`).
  - **Typed monotonic ULIDs (`packages/core/src/lib/id.ts:1-60`):** `ulid().toLowerCase() + type` where `type` is a 2-character suffix (`ac`, `wc`, `us`, `sp`, `pg`, `ch`, `ct`, `nd`, `ms`, `db`, `rc`, `fl`, `fi`, `ud`, `mu`, `jb`, `sk`, etc.). Gives global sortability *and* instant type inspection without a DB lookup.
  - **Closure table with Postgres triggers (`apps/server/src/data/migrations/00010-create-node-paths-table.ts`):** `node_paths(ancestor_id, descendant_id, workspace_id, level)` maintained by `trg_insert_node_path` and `trg_update_node_path`. Makes ancestor ACL checks (`fetchNodeTree`) and recursive subtree queries (`fetchNodeDescendants`) single indexed joins (`apps/server/src/lib/nodes.ts:82-104`).
- **CRDT & Sync Engine (verified):**
  - **Yjs CRDT wrapped in Zod (`packages/crdt/src/index.ts`, `packages/crdt/package.json`):** `yjs ^13.6.30`, `diff ^8.0.4`, `zod ^4.3.6`. `YDoc.update(schema, object)` diffs a Zod-validated object into a `Y.Map('object')` transaction, re-validates `schema.safeParse(objectMap.toJSON())` before accepting, and emits a binary `Uint8Array` Yjs update delta. Includes `UndoManager` support.
  - **Compaction jobs:** `node.updates.merge` (`apps/server/src/jobs/node-updates-merge.ts`) and `document.updates.merge` periodically coalesce older Yjs deltas beyond `cutoffWindow` using `counters` cursors and `merged_updates` JSONB metadata.
  - **Monotonic sequence cursor sync (`apps/server/src/data/migrations/00006-create-node-updates-table.ts`, `apps/server/src/synchronizers/node-updates.ts`):** Postgres sequence `node_updates_revision_sequence` (starts at `1000000000`, `CACHE 1`) stamps every `node_updates` row with a monotonic `bigint revision`. Clients open cursor-based synchronizers (`BaseSynchronizer`) over WebSocket (`apps/server/src/api/client/routes/sockets/socket-open.ts`); `NodeUpdatesSynchronizer` pulls batches of 100 rows (`WHERE root_id = ? AND revision > ? ORDER BY revision ASC LIMIT 100`) on initial sync and whenever `eventBus` emits matching `node.created`/`node.updated` events.
  - **Notice migration `00027-remove-node-update-revision-trigger.ts`:** Replaced with a `noop` (comment: *"leaving just for backwards compatibility"*), while `00006` still defines `trg_update_node_update_revision` on fresh installs — minor schema-history drift worth noting if inspecting migration ordering.
  - **Offline-first client SQLite mirror (`packages/client/src/databases/workspace/migrations/`):**
    - Desktop: `better-sqlite3 ^12.8.0` (`apps/desktop/package.json`).
    - Web: `@sqlite.org/sqlite-wasm ^3.51.2-build8` (`apps/web/package.json`).
    - 20 migrations mirror `nodes`, `node_states`, `node_updates`, `node_interactions`, `node_reactions`, `documents`, `document_states`, `document_updates`, `collaborations`, `tombstones`, plus local-only **`mutations`** outbox (`id`, `type`, `data`, `created_at`, `retries`), **`cursors`** (`key`, `value`), **`node_references`** (cross-node backlink index `(node_id, reference_id, inner_id, type)`), `node_counters`, `local_files`, `uploads`, and `downloads`.
  - **Client mutation push (`apps/server/src/api/client/routes/workspaces/mutations/mutations-sync.ts`):** Single batched `POST` dispatches `node.create`, `node.update`, `node.delete`, `node.reaction.{create,delete}`, `node.interaction.{seen,opened}`, and `document.update`, returning per-mutation `MutationStatus` codes (including `403 WorkspaceReadonly`).
- **Transport & Event Bus (`apps/server/src/services/socket-service.ts`, `apps/server/src/lib/event-bus.ts`):**
  - Fastify 5 + `@fastify/websocket`. Client calls `socket-init` to mint a 60-second one-time `socketId` ticket stored in **Redis** (`redis.set(id, ..., EX 60)`), then opens `GET /:socketId` which deletes the ticket on accept.
  - `EventBusService` supports `config.mode === 'standalone'` (in-memory only, skipping Redis PubSub) or multi-node Redis PubSub with `hostId` self-echo suppression.
- **Storage & Search/Indexing:**
  - Client SQLite uses **contentless FTS5 with `contentless_delete=1`** (`00007-create-node-texts-table.ts`: `CREATE VIRTUAL TABLE node_texts USING fts5(id UNINDEXED, name, attributes, content='', contentless_delete=1);`) and parallel `document_texts` (`00011`) — avoids storing duplicate text blobs inside SQLite while supporting fast deletes (requires SQLite ≥3.43).
  - Server supports pgvector embeddings (`node_embeddings`, `document_embeddings`), currently disabled (jobs commented out).
- **ACLs:** Per-`NodeModel` policy callbacks (`canCreate`, `canUpdateAttributes`, `canUpdateDocument`, `canDelete`, `canReact`, `packages/core/src/registry/nodes/core.ts:62-75`) evaluating inherited `NodeRole` (`admin | editor | collaborator | viewer`) walked up `node_paths` (`extractNodeRole(context.tree, context.user.id)`).
- **Attachments/Media:** Resumable uploads via **`@tus/server ^2.3.0`** with pluggable `fs`, `s3`, `gcs`, and `azure` stores (`apps/server/package.json`, `apps/server/src/lib/storage/`), plus Redis KV/locker for multi-node tus uploads.
- **Deployment Footprint:** Self-hosted server requires **PostgreSQL (with `pgvector`) + Redis + file storage** (local FS default, or S3/GCS/Azure) + Fastify server (`bullmq` jobs). Note: client is genuinely SQLite-local-first, **but the server is Postgres + Redis** (not SQLite).

#### How Agents Plug Into the Chat Server
- **Built-in AI pipeline exists as dormant/commented-out code:** `apps/server/src/jobs/index.ts` comments out `'assistant.respond'`, `'node.embed'`, `'document.embed'`, `'node.embed.scan'`, and `'document.embed.scan'`. Both `apps/server/src/jobs/assistant-response.ts` and `apps/server/src/lib/ai/assistants.ts` (which imported LangGraph `StateGraph`, LangChain `OpenAIEmbeddings`, and Langfuse callbacks) are completely commented out.
- **Active AI surface at `d649523`:** Configuration schema (`apps/server/src/lib/config/ai.ts`, defaulting `enabled: false`, supporting `openai`/`google`) and message attributes (`subtype: 'question' | 'answer'`, `selectedContextNodeIds`) remain, but **no bot API, webhook system, MCP server, or external agent protocol** exists in the server routes inspected.

#### "Unplug All the AI" Litmus Test Assessment
- **Result: PASS (with minor schema remnants).**
- **Evidence:** The entire multi-user workspace—channels, DMs, messages, pages, databases, records, files, Yjs sync, FTS5 search, reactions, seen/opened interactions—runs with **zero active AI jobs** (`apps/server/src/jobs/index.ts` has all 5 AI/embed handlers commented out, and `config/ai.ts` defaults to `enabled: false`). Residual AI coupling is minor (`message.ts:12,17` carries `subtype: 'question' | 'answer'` and `selectedContextNodeIds`; `pgvector` migrations exist on server).

#### Licensing, Dependencies & Adopt-vs-Build Verdict
- **License:** Clean **Apache-2.0** (no `ee/` carve-out).
- **Port algorithm/schema (HIGH VALUE for Theseus's Notes + Documents + Chat unification):**
  1. **Typed monotonic ULID IDs** (`ulid().toLowerCase() + 2-char suffix`) for unambiguous cross-object references.
  2. **`node_references` cross-object backlink table** (`node_id, reference_id, inner_id, type`) to link chat messages ↔ Notes/Documents/Tasks cleanly.
  3. **Contentless FTS5 (`content='', contentless_delete=1`)** pattern (check installed SQLite version in Theseus Python build first!) to cut DB bloat in `chat_messages_fts`.
  4. **Offline `mutations` outbox + `cursors` checkpoint** + `node_updates` monotonic `revision` cursor sync (adapt directly to SQLite WAL on server — **skip** Postgres/Redis/Yjs unless multi-user concurrent rich-text editing is explicitly required!).
  5. **Per-type model policy table** (`canCreate`/`canUpdate`/`canDelete`/`canReact`) walking an ancestor path table.
  6. **Resumable `@tus` upload protocol** concept if large file attachments become a priority.
- **Reject:** Embedding Colanode server (Postgres + `pgvector` + Redis + BullMQ stack mismatch, plus 8.5-month inactivity gap since `2026-04-03`). Reject reviving its commented-out LangGraph assistant code.

---

### 2. Tailchat (`msgbyte/tailchat` @ `1525b3e`, `v1.11.23`)

#### Product & Conversation Surface
- **"noIM" (Not only IM) workspace:** Two-level group architecture (`Group` → draggable tree of `GroupPanel`s), plus 1:1 and multi-party DMs (`Converse` types: `'DM' | 'Multi' | 'Group'`, `server/models/chat/converse.ts:18-22`), friend requests (nickname + discriminator), and unified `Inbox`.
- **Panel-typed group spaces (`server/models/group/group.ts:47-105`):**
  - `type: 0` — text channel
  - `type: 1` — panel group (collapsible folder via `parentId`)
  - `type: 2` — **plugin panel** (`provider` + `pluginPanelName`, e.g., `com.msgbyte.webview/grouppanel`, `com.msgbyte.topic`, `com.msgbyte.tasks`, `com.msgbyte.mdpanel`, `com.msgbyte.draw`, `com.msgbyte.livekit`, `com.msgbyte.meeting`)
  - Per-panel permission overrides: `permissionMap?: Record<string, string[]>` (role ID or user ID → permission string array) and `fallbackPermissions?: string[]` (`:90-100`).
- **Topics & tasks as plugins:** Rather than baking forum topics or checklists into core IM, Tailchat ships `server/plugins/com.msgbyte.topic/` (own Mongoose `Topic` model + Moleculer `topic.service.ts` + web `GroupTopicPanelRender.tsx` + `TopicInboxItem.tsx`) and `server/plugins/com.msgbyte.tasks/`.
- **Message model (`server/models/chat/message.ts:18-103`):** Flat Mongoose document with `content`, `author`, `groupId`, required `converseId`, embedded `reactions[]`, `hasRecall` boolean, and untyped `meta?: MessageMetaStruct` (`allowMixed: Severity.ALLOW`). No native reply-tree or edit-history model in `message.ts`.

#### Underlying Chat Server Engineering
- **Microservice backend (Moleculer):** Split into three compose roles (`docker-compose.yml`):
  - `service-core` (`gateway`, `user`, `group`, `chat/{ack,converse,inbox,message}`, `file`, `plugin/registry`, `config`)
  - `service-openapi` (`openapi/app`, `openapi/bot`, `openapi/integration`, `openapi/oidc/oidc` — includes a full **`oidc-provider` v7.10.6**!)
  - `service-all-plugins` (`SERVICEDIR: plugins` running all 15 bundled backend plugins)
- **Ordering & unread watermarks:**
  - Messages paginated strictly by MongoDB `ObjectId` (`_id: { $lt: startId }`, `sort({ _id: -1 })`, `message.ts:80-100`).
  - Minimal per-`(userId, converseId)` watermark in `Ack` (`server/models/chat/ack.ts:17-37`: stores only `lastMessageId`), matching the compact watermark consensus in `2026-12-19-comms-synthesis.md`.
  - `Inbox` (`server/models/chat/inbox.ts:52-88`): untyped polymorphic `payload` (`allowMixed`) + `readed: boolean` (deprecated `message` subdoc retained for legacy items).
- **Real-time transport (`server/services/core/gateway.service.ts`, `server/package.json`):**
  - **Socket.IO 4.7.2** with optional `socket.io-msgpack-parser` (`disableMsgpack` flag) and `@socket.io/redis-adapter` for multi-node fan-out.
  - **Security detail worth noting (`gateway.service.ts:27-33`):** `isInlineSafeContentType()` only allows non-SVG `image/*`, `audio/*`, `video/*`, `application/pdf`, and `text/plain` to render inline; everything else (`html`, `svg`, `xml`, etc.) is forced to download as attachment to mitigate stored XSS.
  - **No resumable event replay log** verified in core gateway/ack models; reconnects rely on Socket.IO reconnect + REST history fetches.
- **Frontend Microkernel (`client/web/src/plugin/`):**
  - Powered by **`mini-star`** (`client/web/src/plugin/loader.ts:1-31`): registers shared runtime deps (`react`, `react-router`, `axios`, `styled-components`, `zustand`, `zustand/middleware/immer`) and shared host modules (`@capital/common`, `@capital/component`), then dynamically loads external plugin JS bundles described by `PluginManifest` (`server/models/plugin/manifest.ts`, served via `plugin.registry` cached 1 h; example `manifest.json` sets `"url": "{BACKEND}/plugins/com.msgbyte.topic/index.js"`, `"requireRestart": true`).
  - **Rich extension-point registry (`client/web/src/plugin/common/reg.ts`):** `regCustomPanel`, `regGroupPanel`, `regMessageInterpreter`, `regMessageRender`, `regMessageTextDecorators`, `regChatInputAction`, `regChatInputButton`, `regChatInputPasteHandler`, `regSocketEventListener`, `regPluginColorScheme`, `regInspectService`, `regMessageExtraParser`, `regPluginRootRoute`, `regPluginPanelRoute`, `regPluginPanelAction`, `regPluginPermission`, `regGroupPanelBadge`, `regUserExtraInfo`, `regPluginSettings`, `regPluginInboxItemMap`, `regPluginCardItem`, `regPluginGroupConfigItem`, `regLoginAction`.
  - **Isolation caveat:** Plugins execute **in-process inside the host browser JS realm** with full access to shared stores and tokens — there is **no iframe/CSP/WebWorker sandbox**! Acceptable only for trusted admin-installed plugins.
- **Storage, Attachments & Deployment Footprint:** MongoDB 4 + Redis + MinIO (S3) + Traefik + 3 Node.js service containers (`docker-compose.yml`). Also includes 28+ frontend plugins in `client/web/plugins/` (including `com.msgbyte.webview`, `com.msgbyte.mdpanel`, `com.msgbyte.openapi`, `com.msgbyte.notify`). **CORS caveat:** `gateway.service.ts:75-87` hardcodes `origin: '*'`.

#### How Agents Plug Into the Chat Server
- **Open Platform Bot hooks (`server/services/openapi/bot.service.ts`, `integration.service.ts`):**
  - OpenApps declare capability `'bot'`, mint bot accounts via `openapi.bot.getOrCreateBotAccount` (`email` / `botId` prefixed `open_`, `userInfo.type === 'openapiBot'`), and can be added to groups via `openapi.integration.addBotUser` (requires `PERMISSION.core.manageUser`).
  - **Event delivery (`bot.service.ts:18-67`):** Subscribes to internal Moleculer event `'chat.inbox.append'`, looks up `appInfo.bot.callbackUrl`, and fires `got.post(callbackUrl, { json: payload, headers: { 'X-TC-Payload-Type': 'inbox' } })`.
  - **Security & reliability gap (verified):** No HMAC signature header, no timestamp/replay protection, no retry/backoff queue (fire-and-forget `.catch(log)`), and no SSRF IP-pinning check in `bot.service.ts`!
- **Built-in OIDC provider** (`server/services/openapi/oidc/`) lets external apps authenticate users seamlessly.
- **No built-in AI, LLM, or MCP code** in `server/` or `client/web/src/`.

#### "Unplug All the AI" Litmus Test Assessment
- **Result: PASS (100% AI-free).**
- **Evidence:** `git grep -iE 'openai|langchain|anthropic|ollama|chatgpt'` across `server/` and `client/web/src/` returned zero matches. All workspaces, channels, plugin panels, topics, tasks, inbox, and OpenAPI bots operate entirely as participant-agnostic communications infrastructure.

#### Licensing, Dependencies & Adopt-vs-Build Verdict
- **License:** Apache-2.0 root (with anomalous Apache Jackrabbit / W3C Software Notice boilerplate appended to `LICENSE` lines 203–264 — **flag for legal review** if reusing text/files), MIT/ISC sub-apps.
- **Port algorithm/schema (SELECTIVE):**
  1. **Panel-typed container model** (`type: channel | folder | plugin_panel` with `provider` + `pluginPanelName` + per-panel `permissionMap`/`fallbackPermissions`) — clean way for Theseus to mount Notes, Documents, Tasks, or future plugin views inside a unified workspace space.
  2. **`isInlineSafeContentType()` upload-serving allowlist** (`gateway.service.ts:27-33`) — force `html`/`svg`/`xml` attachments to download rather than render inline (check Theseus upload routes!).
  3. **Minimal `Ack(userId, converseId, lastMessageId)` watermark** (already aligned with synthesis).
  4. **Explicit UI extension registry categories** (`regMessageRender`, `regChatInputAction`, `regPluginInboxItemMap`, `regPluginCardItem`) — *only* if Theseus later adopts a plugin UI contract (and note: sandbox untrusted plugins via iframe/MCP Apps rather than `mini-star` in-process JS).
- **Reject:** Moleculer/MongoDB/Redis/MinIO server stack; `openapi/bot.service.ts` unsigned fire-and-forget webhook pattern (Theseus's `src/webhook_signing.py` + `WebhookDelivery` is already substantially stronger); `origin: '*'` CORS.

---

### 3. Chatwoot (`chatwoot/chatwoot` @ `d372548`, `v4.21.0`)

#### CRITICAL License & CE-vs-Enterprise Boundary Verification
- **GitHub SPDX metadata is `NOASSERTION` — NEVER treat Chatwoot as pure MIT.**
- Root `LICENSE` (read verbatim) explicitly splits the repo:
  - **MIT (Expat):** everything outside `enterprise/` (except third-party components like `vendor/assets/stylesheets/selectize.LICENSE`).
  - **Chatwoot Enterprise License (`enterprise/LICENSE`, read verbatim):** requires a **paid per-seat subscription** and compliance with Chatwoot Terms of Service for production use; allows dev/test without a subscription; **grants Chatwoot Inc. all right, title and interest in any modifications/patches**; forbids copying, merging, publishing, distributing, sublicensing, or selling.
- **Verified Captain AI / MCP placement (CRITICAL):**
  - **All backend MCP code (24 files)** lives under **`enterprise/`**: `enterprise/app/controllers/api/v1/accounts/captain/mcp_servers_controller.rb`, `enterprise/app/models/captain/mcp_server.rb`, `mcp_tool.rb`, `enterprise/app/models/concerns/mcp_tool_approvable.rb`, `enterprise/app/jobs/captain/mcp/tool_change_check_job.rb`, `enterprise/app/services/captain/mcp/{agent_tools,connection,credential_store,discovery_service,safe_faraday_adapter,server_update_service}.rb`, `enterprise/lib/captain/tools/*mcp_tool.rb`, and views. **Also note:** Chatwoot's MCP is an **MCP client** (Captain connecting to external MCP servers), **NOT** a Chat-as-MCP-Server!
  - **350 files under `enterprise/`** match `captain` (Captain Assistants, Copilot runs/threads/tool_calls/review_findings, `article_embedding`, `conversation_outcome`, scenarios, playbooks).
  - **Important surprise:** MIT `app/` and `lib/` are **not** completely free of AI references — they contain `app/controllers/api/v1/accounts/captain/{preferences,tasks}_controller.rb`, `app/jobs/captain/reply_suggestion_job.rb`, `app/services/captain/*`, `lib/captain/*`, `lib/integrations/openai/*`, `include LlmFormattable` in `conversation.rb:68`, and `Message::BOT_SENDER_TYPES = %w[AgentBot Captain::Assistant]` in `message.rb:47`. Frontend Vue components for Captain also sit under `app/javascript/dashboard/components-next/captain/`. *(All reuse decisions below apply strictly to **non-`enterprise/` MIT code/concepts**.)*

#### Product & Conversation Surface
- **Unified multi-channel inbox model (`app/models/inbox.rb`, `app/models/channel/`):** An `Inbox` wraps one polymorphic `channel` across **13 built-in channel types**: `api`, `email`, `facebook_page`, `instagram`, `line`, `sms`, `telegram`, `tiktok`, `twilio_sms`, `twitter_profile`, `web_widget`, `whatsapp` *(12 files in `app/models/channel/`)*. Every inbound/outbound exchange normalizes into one `(Account → Inbox → ContactInbox → Conversation → Message)` hierarchy.
- **Conversation State Machine (`app/models/conversation.rb:92-93,178-198`):**
  - 4 statuses: `enum :status, { open: 0, resolved: 1, pending: 2, snoozed: 3 }` (default `open`).
  - 4 priorities: `enum :priority, { low: 0, medium: 1, high: 2, urgent: 3 }`.
  - Honest upstream comment at `conversation.rb:179`: `# FIXME: implement state machine with aasm` — transitions are imperative methods (`toggle_status`, `open!`, `bot_handoff!`) rather than a formal transition matrix.
  - **Dual-assignee split (`conversation.rb:121-127`):**
    - `assignee` → human `User`
    - `ai_assignee` → polymorphic `(assignee_agent_bot_id, ai_assignee_type)` allowing `AgentBot` (CE) *or* `Captain::Assistant` (Enterprise) without overloading `assignee_id`!
  - **Unattended / SLA clock:** Tracks `first_reply_created_at`, `waiting_since`, `snoozed_until`, `status_changed_at`, `last_activity_at`, `last_message_at`. Scopes `resolvable_not_waiting` vs `resolvable_all` drive auto-resolve jobs.
  - **`bot_handoff!` (`conversation.rb:190-198`):** Eligibility check (`return false unless pending?`), sets `waiting_since = Time.current` if blank, clears `self.ai_assignee = nil`, transitions `open!`, and dispatches `CONVERSATION_BOT_HANDOFF` event. *(Upstream comment candidly notes it is "best-effort ... not a lock against concurrent takeovers".)*
- **Rich Message Model (`app/models/message.rb:47-105`):**
  - `enum :message_type, { incoming: 0, outgoing: 1, activity: 2, template: 3 }`
  - `enum :content_type, { text: 0, input_text: 1, input_textarea: 2, input_email: 3, input_select: 4, cards: 5, form: 6, article: 7, incoming_email: 8, input_csat: 9, integrations: 10, sticker: 11, voice_call: 12 }`
  - `private: boolean` — **internal agent/bot notes inside the same conversation timeline**, hidden from external contacts.
  - `attr_accessor :echo_id` (`:85`) — echoes client temporary ID back over ActionCable for optimistic UI dedup.
  - `attr_accessor :preserve_waiting_since` (`:87`) — prevents automated/bot replies from clearing the human SLA `waiting_since` timer.
  - `external_source_ids` JSONB + `source_id` + `status` (`sent | delivered | read | failed`) + `sentiment` JSONB.

#### Underlying Chat Server Engineering
- **Data model & indexing (`conversation.rb`, `message.rb`):** PostgreSQL (`pgvector/pgvector:pg16` in `docker-compose.production.yaml`), Rails ActiveRecord, heavy composite B-tree indexes (`(account_id, inbox_id, status, assignee_id)`, `(account_id, last_message_at DESC NULLS LAST, display_id DESC)`, partial SLA index) + GIN index on `messages.content` and `additional_attributes -> 'campaign_id'`. Searchkick integration gated by `ChatwootApp.advanced_search_allowed?` (optional Elasticsearch/OpenSearch).
- **Real-time transport (`app/channels/room_channel.rb`):** Rails **ActionCable** over Redis pub/sub. Subscribes clients to `pubsub_token`, `account_<id>`, and `account_<id>_user_<id>` (closing socket on unauthorized stream callback). Presence tracked in Redis via `OnlineStatusTracker`. **No resumable event replay log / `Last-Event-ID` cursor** verified in `RoomChannel`.
- **Background jobs & storage:** Sidekiq queues (`config/sidekiq.yml`, e.g., `AgentBots::WebhookJob` on `:high`), Rails ActiveStorage (`/app/storage` volume or cloud object store), up to `NUMBER_OF_PERMITTED_ATTACHMENTS = 15` per message.
- **Deployment footprint (`docker-compose.production.yaml`):** 4 containers — `rails`, `sidekiq`, `pgvector/pgvector:pg16`, `redis:alpine`. Much heavier than local-first SQLite, appropriate for multi-tenant SaaS/support desks.

#### How Agents Plug Into the Chat Server
- **First-class `AgentBot` Webhook Integration (MIT CE — `app/models/agent_bot.rb`, `app/listeners/agent_bot_listener.rb`, `app/jobs/agent_bots/webhook_job.rb`, `lib/webhooks/trigger.rb`):**
  - Bots attach per-inbox (`agent_bot_inboxes`) and/or per-conversation (`ai_assignee`), with `account_id = nil` designating system bots.
  - `AgentBotListener` dispatches `conversation_resolved`, `conversation_opened`, `conversation_status_changed`, `conversation_updated`, `message_created`, `message_updated` (gated by `message.webhook_sendable?`), and `webwidget_triggered`.
  - **Signed, SSRF-guarded delivery (`lib/webhooks/trigger.rb:41-63`):** Uses `SafeFetch.fetch`, attaches `X-Chatwoot-Delivery` (UUID), `X-Chatwoot-Timestamp`, and **`X-Chatwoot-Signature: sha256=HMAC-SHA256(secret, "#{ts}.#{body}")`**.
  - **Retries + Fail-Open-to-Human Safety Valve (`webhook_job.rb:1-14`, `trigger.rb:3,77-84`):** Retries `429`/`500` up to 3 attempts (3 s wait). If delivery still fails on `message_created`/`message_updated`, **`update_conversation_status` automatically transitions `pending → open`** and posts an activity message (`conversations.activity.agent_bot.error_moved_to_open`) so a human agent takes over — unless the account sets `keep_pending_on_bot_failure`. *(Best operational reliability pattern in this cluster!)*
- **Captain AI & MCP Client (`enterprise/` — do not port):** Internal Copilot + customer-facing Captain Assistant with external MCP tool discovery/approval. **Not** a Chat-as-MCP-Server.

#### "Unplug All the AI" Litmus Test Assessment
- **Result: PARTIAL.**
- **Evidence:** The core `AgentBot` webhook + multi-channel inbox + 4-state conversation desk + ActionCable UI works **completely without any LLM or Captain Enterprise license** (external bots can be deterministic state machines or humans). However, the MIT core does **not** strictly enforce zero-AI hygiene: `conversation.rb:68` includes `LlmFormattable`, `message.rb:47` hardcodes `'Captain::Assistant'` in `BOT_SENDER_TYPES`, and `app/services/captain/` + `lib/captain/` + `lib/integrations/openai/` live inside MIT `app/`/`lib/` rather than cleanly isolated in a plugin.

#### Licensing, Dependencies & Adopt-vs-Build Verdict
- **License caution:** MIT core **ONLY outside `enterprise/`**. Legal review required before referencing any MIT `captain/` file; **zero reuse of `enterprise/`**.
- **Port algorithm/schema (HIGH VALUE, MIT concepts):**
  1. **4-state conversation lifecycle (`open | pending | resolved | snoozed`) + `priority` + `waiting_since` SLA clock + `preserve_waiting_since` flag** — ideal for Theseus's autonomous agent triage/escalation queues or async task-linked rooms. *(Fix Chatwoot's `# FIXME` by enforcing an explicit transition table!)*
  2. **Separate `assignee` (human) vs polymorphic `ai_assignee` (agent)** + atomic **`bot_handoff!`** *(upgrade with optimistic lock/CAS to avoid Chatwoot's noted race!)*.
  3. **Fail-open-to-human webhook safety valve:** on exhausted retries for an autonomous agent webhook, automatically flip `pending → open` and emit an activity event so work never stalls silently.
  4. **`echo_id` client-generated correlation ID** for optimistic UI send reconciliation.
  5. **`private: true` internal whisper/note messages** inside the same conversation timeline (reinforces Discourse `whisper` in `2026-12-19-comms-synthesis.md`).
  6. **Typed interactive `content_type` enum** (`input_text`, `input_select`, `cards`, `form`) as reference for minimal approval/intake cards.
- **Reject:** Full Rails/Sidekiq/Postgres/Redis deployment; **all `enterprise/` code** (proprietary Chatwoot Enterprise License, incl. all MCP client files); Chatwoot's client-only MCP direction (prefer Mattermost's Chat-as-MCP-Server pattern below).

---

### 4. Mattermost Agents Plugin (`mattermost/mattermost-plugin-agents` @ `8693c3b`, v2)

> **Deduplication note:** Mattermost **core** (`mattermost/mattermost`, `WebConn` `deadQueue`, CRT, Playbooks, `server/enterprise/`) is already audited in [Team Messaging Platforms (`2026-12-19-comms-team-messaging.md`)](2026-12-19-comms-team-messaging.md). This section audits **only the Agents plugin (`id: "mattermost-ai"`) and its built-in MCP server**.

#### License Verification (Critical Correction vs. GitHub SPDX Badge)
- GitHub API reports `Apache-2.0`, and `1,329` files reference `LICENSE.txt` (Apache-2.0, © 2024 Mattermost; third-party notices in `NOTICE.txt`).
- **However, the repo contains a proprietary `enterprise/` carve-out** (3 Go files: `enterprise/license.go`, `enterprise/license_test.go`, `enterprise/enterprisetest/checker.go`) governed by **`enterprise/LICENSE`** (**Mattermost Source Available License / MSAL** — paid E20 subscription for production; IP assignment of modifications to Mattermost). *Minor repo defect:* root pointer file `LICENSE.enterprise` contains `./server/enterprise/LICENSE` (stale path from `mattermost/mattermost`), whereas the actual file is `enterprise/LICENSE`.
- **Feature-tier gating (`enterprise/license.go:62-119`, Apache-2.0 callers fail closed to `LevelUnlicensed`):**
  - *Free (1 agent, 1 LLM service):* DM bots, embedded read-only Mattermost MCP tools.
  - *Professional (3 agents, 1 LLM service):* `multiplayer_channels`, `thread_summarization`, `channel_summarization`, `provider_web_search`, `agent_access_controls`, `token_accounting`.
  - *Enterprise (uncapped):* `multiple_llm_services`, `state_changing_tools` (MCP writes), `sovereign_web_search`, `tool_approval_policies`, `remote_mcp`, `semantic_search`, `meetings`, `mcp_service_account`, `shared_skills`, `dictation`.
  - *Enterprise Advanced:* `channel_auto_reply`, `attribute_based_access`, `model_fallback`.

#### Product & Conversation Surface (Plugin Layer Over Zero-AI Mattermost)
- **Agents as normal Mattermost Bot participants:** Bots appear in DMs, group messages, and (with Pro+) multiplayer channels via `@mention` or (Enterprise Advanced) ambient channel auto-reply (`conversations/auto_reply.go`, `conversations/ambient_limiter.go`), with Skills (`skills/`), agent versioning (`store/agent_versions.go`), meetings/dictation (`meetings/`, `dictation/`), semantic search (`indexer/`, `search/`), and HTML artifact rendering (`webapp/src/components/html_artifacts/`).
- **Rich turn & approval UX projected onto standard Mattermost `Post`s:**
  - Streaming replies edit a placeholder `Post` progressively over Mattermost WebSockets (`streaming/`).
  - Tool-call approvals render inline on the post; clicking Approve/Reject posts back to plugin HTTP handlers enforcing requester identity (`ErrNotRequester`, `conversations/tool_approval.go:43-46,149`), duplicate/stale click rejection (`ErrStaleToolClick`, `:36,182,752,1101`), and decision-time policy/license backstops (`ErrRemoteMCPNotLicensed`, `:54-65`).
  - Explicit rejection guidance (`toolRejectionGuidance`, `:74-77`) tells the LLM *"Do not repeat a rejected call with the same arguments"* — without leaking rejected tool arguments back into terminal channel notices.
- **Built-in Mattermost MCP Server (`mcpserver/`):** Exposes **172 documented tools** (`docs/mcp_tools.md`) across 19 categories: *Posts & messages, Scheduled posts/reminders/drafts, Reactions & emoji, Threads/mentions/unread state, Channels, Channel members/settings/sidebar, Bookmarks, Users/profiles/preferences, Status & presence, Teams, Files, Search, Integrations, Groups, Roles & permissions, Skills, Agents & versioning, Channel auto-reply, AI conversations*.

#### Underlying Engineering (Zero-AI Host + External Plugin + Built-In MCP Server)
- **Decoupled Plugin Persistence (`store/`):** The plugin maintains its **own** schema and migrations (`store/migrate.go`, `store/migrations/` via `github.com/mattermost/morph v1.1.0` + `sqlx`, with SQLite drivers `modernc.org/sqlite` / `go-sqlite3` present in `go.mod` alongside Postgres) for `agents`, `agent_versions`, `conversations`, `turns` (`stream_status`, `tool_run`), and `config`. **Mattermost's core database never learns about LLM turns, prompts, tool calls, or approvals.**
- **Self-Fencing Streaming & Crash Recovery (`streaming/streaming.go`, `streaming/recovery.go`):**
  - `StaleStreamThreshold = 60 * time.Second` (`streaming/streaming.go:64`)
  - **`turnLeaseMaxAge = StaleStreamThreshold / 2` (30 s)** (`streaming/streaming.go:125`) — the active generator halts itself *before* the 60 s abandoned-stream sweeper can claim the turn, preventing split-brain double-finalization!
  - `RecoverAbandonedStreams` (`streaming/recovery.go:54-83`) runs in batches (`DefaultRecoveryBatchSize = 200`), atomically claims stale streaming turns (`ClaimStaleStreamingTurn`), and marks posts interrupted with the last flushed partial content. Multi-node safe!
  - Distinguishes `errStoppedByUser` (`streaming/streaming.go:100`) from shutdown or superseded runs.
- **Triple-Transport Built-In MCP Server (`mcpserver/`, built on `github.com/modelcontextprotocol/go-sdk v1.9.1`):**
  - Single tool catalog (`tools.NewMattermostToolProvider`, `mcpserver/tools/provider.go:109`) registered identically across:
    1. **`inmemory_server.go`** — embedded in-process server with per-user `sessionID + tokenResolver` (`AccessModeRemote`) for internal agents (`CreateConnectionForUser`).
    2. **`stdio_server.go`** — standalone CLI binary (`mattermost-mcp-server`) authenticated by `MM_ACCESS_TOKEN` (`AccessModeLocal`, supports `-dev` tools `create_user`/`create_post_as_user`).
    3. **`http_server.go`** — Streamable HTTP / SSE with OAuth metadata, origin validation (requires `--site-url` if binding `0.0.0.0`), 1-hour idle session reaper (`mcpServerSessionTimeout = time.Hour`, `:30`), and optional `--stateless` HA mode. *(Docs note standalone HTTP is for dev/local; production external clients hit the embedded plugin endpoint `/plugins/mattermost-ai/mcp-server/mcp`, which also exposes plugin-backed Skills/Agents/Auto-reply/Conversations tools.)*
  - **Smart MCP ergonomics & guardrails:**
    - **Per-request write gate:** `allowStateChangingTools func() bool` (`mcpserver/server.go:36`, `provider.go:79-82`) dynamically filters read-only vs write tools per request.
    - **Typed `AccessMode` (`access_mode.go`):** `AccessModeLocal` vs `AccessModeRemote` shapes generated JSON schemas per transport.
    - **Wrong-room spam guardrail (`docs/mcp_tools.md`):** `create_post` *requires both channel and team display names as a safety check* alongside IDs so an LLM cannot silently hallucinate a wrong channel ID.
    - **Draft-first safety (`create_draft`):** Lets agents prepare messages for human review without sending.
    - **Dynamic meta-tool loading (`mcp/meta_tools.go:17-29` + `mcp/bm25.go`):** `search_tools` / `load_tool` prevents flooding LLM context windows with 172 full tool schemas; calling an unloaded tool returns a canonical hint (`UnloadedMCPToolUserHint`).
    - **AI-generated provenance:** Posts created via the MCP server are marked AI-generated (`GetTrackAIGenerated()`).
    - **File-access redaction:** Attachments withheld by file-access policy appear as unavailable *without leaking filenames*.

#### How Agents Plug Into the Chat Server
- **Two clean, symmetric boundaries (both respect zero-AI host):**
  1. **Inside Mattermost (hosted agents):** Plugin listens to Mattermost events/mentions, runs turns inside its own `store/` + `toolrunner/`, enforces `tool_approval.go`, calls Mattermost APIs via `mmapi/` + embedded `inmemory` MCP, and writes/updates ordinary `Post`s with `ai_generated_by` provenance.
  2. **Outside Mattermost (external agents):** Any MCP client (Claude Code, Claude Desktop, custom harness, Theseus!) connects to the **built-in Mattermost MCP Server** using the user's OAuth/PAT identity, reads rooms/threads/search/unread state, creates drafts/posts/reactions/bookmarks, and respects the exact same Mattermost ACLs and file-access policies.

#### "Unplug All the AI" Litmus Test Assessment
- **Result: PASS (exemplary reference architecture).**
- **Evidence:** Uninstalling or disabling `mattermost-ai` (`mattermost-plugin-agents`) leaves Mattermost 100% functional as a team chat platform with zero broken tables, schemas, or UI. AI turns, prompts, tool approvals, skills, and MCP configs live strictly inside the plugin's own `store/` and Go RPC boundary. The only coupling is Mattermost's generic `Bot` account + post `Props` provenance/streaming fields. *(Note: the plugin itself obviously contains AI logic — it IS the Harness/Orchestrator/MCP-Adapter layer sitting cleanly above a zero-AI Communications Server!)*

#### Licensing, Dependencies & Adopt-vs-Build Verdict
- **License:** Apache-2.0 outside `enterprise/` (3 MSAL files). **Flag `NOTICE.txt` and `enterprise/` carve-out for legal review; never port from `enterprise/`.**
- **Port architecture/patterns (HIGHEST VALUE in this cluster for Theseus):**
  1. **Chat-as-MCP-Server triple-transport pattern** (`inmemory` for internal harnesses + `stdio`/`http` with OAuth/token auth for external agents) backed by **one typed tool provider** with `ReadOnly` vs state-changing tags and per-request write-policy predicate. *(Directly complements Theseus's planned `Comms Server` API!)*
  2. **Display-name confirmation safety check on `create_post`** + **`create_draft`** for human-reviewed outbound agent messages.
  3. **BM25 `search_tools` / `load_tool` dynamic MCP meta-tool loading** (reduces prompt bloat once tool counts exceed ~20–30).
  4. **Self-fencing streaming lease (`turnLeaseMaxAge = StaleStreamThreshold / 2`) + batched `RecoverAbandonedStreams`** for crash-safe progressive draft updates on Theseus's SQLite WAL event log.
  5. **Requester-only, stale-safe tool approval errors** (`ErrNotRequester`, `ErrStaleToolClick`, `toolRejectionGuidance` without leaking rejected args) — aligns cleanly with Theseus's `src/tool_approvals.py`.
  6. **Separate plugin/harness DB tables** (`conversations`, `turns`, `agent_versions`) keeping the Comms Server schema AI-agnostic.
- **Reject:** `enterprise/` MSAL licensing code; Go plugin RPC tied to Mattermost host; bundling 172 tools eagerly without dynamic loading.

---

## Intra-Cluster Comparison & Deduplication Matrix

| Dimension | **Colanode** (`d649523`) | **Tailchat** (`1525b3e`) | **Chatwoot** (`d372548`) | **Mattermost Agents Plugin** (`8693c3b`) |
| --- | --- | --- | --- | --- |
| **Core Metaphor** | Unified local-first Slack + Notion node graph | "noIM" plugin microkernel workspace | Multi-channel conversational support inbox | Zero-AI chat plugin hosting agents + Chat-as-MCP-Server |
| **Verified License** | Apache-2.0 (clean) | Apache-2.0 *(Jackrabbit/W3C tail quirk)* + MIT/ISC sub-apps | **MIT core + proprietary `enterprise/`** (`NOASSERTION` on GH!) | **Apache-2.0 + proprietary `enterprise/` (3 MSAL files)** (`Apache-2.0` on GH!) |
| **Conversation Topology** | Spaces → Channels / 2-user Chats → flat Messages (`referenceId`) | Groups → Panel tree (`channel \| folder \| plugin`) + DMs | Account → 12-type Inbox → Contact → Conversation (`private` notes) | Delegates to Mattermost (Teams/Channels/CRT/DMs) |
| **Unified Workspace Objects?** | **Yes — strongest** (single `nodes` table for chat, docs, DBs, records, files + `node_references`) | **Via plugins** (`topic`, `tasks`, `mdpanel`, `webview` panels in same group) | No (inbox/help-center portal/contacts separate) | No (delegates to host plugins like Playbooks) |
| **Sync / Event Engine** | **Postgres seq `revision` + WS cursor sync + Yjs CRDT + client SQLite outbox** | Socket.IO (+ msgpack) + Redis adapter; no replay log | ActionCable + Redis; no replay log | Delegates WS to Mattermost + plugin `RecoverAbandonedStreams` (30s/60s lease) |
| **Client Local-First DB?** | **Yes** (`better-sqlite3` / `sqlite-wasm` + contentless FTS5 `contentless_delete=1`) | No (web SPA + REST/Socket.IO) | No (Vue SPA + ActionCable) | No (Mattermost web/desktop client) |
| **State Machine / Handoff** | None on chat (`node_interactions` seen/opened only) | None on chat (`Ack.lastMessageId` only) | **Best** (`open\|pending\|resolved\|snoozed`, `ai_assignee`, `bot_handoff!`, `preserve_waiting_since`, fail-open webhook) | Plugin `turns` (`stream_status`, `tool_run`, `ErrStaleToolClick`, `errStoppedByUser`) |
| **Agent / Bot Boundary** | Dormant/commented-out LangGraph job (`jobs/index.ts`) | `openapi/bot` webhook (**unsigned, no retry, no SSRF guard**) | **`AgentBot` HMAC+SSRF signed webhook** (CE) + Captain/MCP client (EE) | **Best** (in-process plugin + **172-tool built-in MCP Server** over `inmemory`/`stdio`/`http`) |
| **MCP Role** | None | None | **MCP Client only** (all 24 backend files in **`enterprise/`**) | **Both: MCP Client + Chat-as-MCP-Server** (Apache-2.0 outside `enterprise/`) |
| **Server Deployment Footprint** | Heavy: Fastify + Postgres (`pgvector`) + Redis + FS/S3 | Heavy: 3 Node services + MongoDB 4 + Redis + MinIO | Heavy: Rails + Sidekiq + `pgvector:pg16` + Redis | Add-on Go plugin to Mattermost (+ Postgres; SQLite driver in `go.mod`) |
| **"Unplug All the AI" Test** | **PASS** *(AI jobs commented out; minor `message.ts` remnants)* | **PASS** *(zero AI references)* | **PARTIAL** *(`AgentBot` AI-free; MIT `app/`/`lib/` still has Captain/OpenAI code)* | **PASS** *(exemplary plugin separation above zero-AI host)* |
| **Maintenance Signal** | Stale (~8.5 mo, last push `2026-04-03`) | Active (`2026-11-25`) | Very active (`2026-12-18`, 41.7k stars) | Very active (`2026-12-19`, official MM plugin) |
| **Top Unique Primitives to Port to Theseus** | Typed ULID suffixes; `node_references` backlinks; contentless FTS5 `contentless_delete=1`; offline `mutations`+`cursors` | `panel_type` (`channel\|folder\|plugin`); `isInlineSafeContentType()` attachment XSS guard; UI reg slots | `open\|pending\|resolved\|snoozed` FSM; `ai_assignee`+`bot_handoff!`; `preserve_waiting_since`; **fail-open webhook**; `echo_id` | **Chat-as-MCP-Server** (single provider, 3 transports, per-req write gate); `create_post` display-name check; `create_draft`; BM25 `search_tools`/`load_tool`; **30s/60s self-fencing stream lease** |

---

## Open Questions & Verification Notes

### Exact Checks Performed
1. Verified HEAD commits, directory trees, and GitHub API metadata (`stargazers_count`, `pushed_at`, `spdx_id`, `archived`) for all 4 repos on `2026-12-20 UTC`.
2. Read verbatim license files: `colanode/LICENSE`, `tailchat/LICENSE` (+ `apps/cli/LICENSE`, `apps/github-app/LICENSE`, `client/desktop/LICENSE`), `chatwoot/LICENSE` + `chatwoot/enterprise/LICENSE`, `mattermost-plugin-agents/LICENSE.txt` + `LICENSE.enterprise` + `enterprise/LICENSE` + `README.md` license block + header counts (`1,329` `LICENSE.txt` vs `3` `LICENSE.enterprise`).
3. Checked key source files via `git show`/`git grep`/`nl -ba` for every cited `path:line`, including cross-checking `README.md` claims against actual code (catching Colanode's `message`-as-Node discrepancy and `jobs/index.ts` commented-out AI pipeline, plus `mattermost-plugin-agents`'s stale `./server/enterprise/LICENSE` pointer and GitHub SPDX omissions).
4. Verified `python3 scripts/rules_for.py docs/theseus/research/2026-12-19-agent-chat-apps-workspace-im.md` → `no path-scoped rules match`.
5. Confirmed no application code, tests, scripts, configs, or `README.md` were touched; `/tmp/agent-chat-apps/workspace-im/` removed after capture.

### Runtime Unknowns & Follow-Up Questions
1. **Colanode Yjs/FTS5 behavior at scale:** Static inspection did not measure Yjs compaction (`node-updates-merge.ts`) latency, memory overhead of encoding every chat message as a `YDoc`, or SQLite `contentless_delete=1` availability inside Theseus's deployed Python `sqlite3` build (`SELECT sqlite_version();` must be ≥ `3.43.0`).
2. **Colanode project maintenance:** With no pushes since `2026-04-03`, clarify whether Colanode is actively maintained or archived/paused before relying on upstream bugfixes (e.g., migration `00027` noop drift).
3. **Chatwoot `bot_handoff!` race & transition matrix:** `conversation.rb:191-192` warns `bot_handoff!` lacks locking against concurrent takeovers. If Theseus adopts a conversation status/handoff FSM, enforce explicit allowed transitions + atomic SQL `UPDATE ... WHERE status = 'pending'` CAS.
4. **Chatwoot MIT `lib/captain/` usage:** We verified `enterprise/` holds all 24 MCP files and 350 Captain files, while MIT `app/`/`lib/` retains helper services (`reply_suggestion_service.rb`, `summary_service.rb`, etc.) — not inspected line-by-line for runtime coupling when `enterprise/` is absent.
5. **Mattermost Agents MCP `http_server.go` vs embedded `/plugins/mattermost-ai/mcp-server/mcp`:** Standalone `mcpserver/http_server.go` was read for auth/session-timeout details; exact plugin-side HTTP handler wiring (`api/mcp*`, `mcpserver/plugin_handlers.go`) and `mcp/bm25.go` ranking formula were not line-audited.
6. **Legal review flags (NOT legal advice):**
   - **Tailchat `LICENSE` lines 203–264:** Unexpected Apache Jackrabbit / W3C Software Notice boilerplate appended to Apache-2.0 — verify origin/scope before copying any files.
   - **Chatwoot `enterprise/`:** Strictly off-limits without paid Enterprise License (IP-assignment clause). Also confirm clean-room boundary if inspecting MIT `app/services/captain/` or `lib/captain/`.
   - **Mattermost Agents `enterprise/` & `NOTICE.txt`:** Strictly exclude the 3 MSAL files under `enterprise/`; satisfy `NOTICE.txt` attributions if reusing any Apache-2.0 snippets; respect Mattermost trademark rules.

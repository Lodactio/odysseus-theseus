# Commercial UX & Protocol Patterns for Multi-Agent Communication (Discord, Slack, Lark/Feishu)

- **Date:** 2026-12-19
- **Theseus baseline:** `efeee73bca4eef0f0250f584bcd2d87836261401` (`dev`; AGPL-3.0; Python/FastAPI/SQLAlchemy/SQLite + vanilla ES-module JS; local-first/self-hosted)
- **Status:** Research only — **design & protocol inspiration only; zero proprietary code adoption**
- **Scope note:** Discord, Slack, and Lark/Feishu are closed-source commercial platforms. No source code, SDKs, or proprietary schemas are proposed for incorporation. This pass documents public API contracts, protocol mechanics, UX patterns, and engineering-blog lessons to inform Theseus's communication architecture without assuming a linear 1:1 user–assistant conversation is the right foundation.

> **UI restraint note:** Theseus forbids unsolicited frontend redesigns (`AGENTS.md`). Every per-platform section separates **backend/protocol contracts** (data model, event bus, state machine, transport) from **UI surface ideas** (which require explicit owner authorization before implementation).

---

## Sources Table

All sources accessed **2026-12-19**. Verification level distinguishes pages fetched directly (`browse`), facts drawn from search snippets (`snippet`), and secondary/third-party references (`secondary`). **No live authenticated API calls were executed.**

| Platform | Document / Article | URL | API / Schema Version & Doc Date | Verification |
| --- | --- | --- | --- | --- |
| Discord | Gateway | `https://docs.discord.com/developers/events/gateway` | Gateway v10 (`?v=10`) | Direct browse |
| Discord | Threads | `https://docs.discord.com/developers/topics/threads` | REST/GW v9+ (current v10) | Direct browse |
| Discord | Channels Resource | `https://docs.discord.com/developers/resources/channel` | REST v10 (updated 2026-12-11 per index) | Direct browse |
| Discord | Permissions | `https://docs.discord.com/developers/topics/permissions` | REST v8+ stringified bitfields (bits 0–52) | Direct browse |
| Discord | Component Reference | `https://docs.discord.com/developers/components/reference` | Components v2 (`IS_COMPONENTS_V2 = 1 << 15`), 2026-12-18 | Direct browse |
| Discord | Receiving and Responding to Interactions | `https://docs.discord.com/developers/interactions/receiving-and-responding` | REST/GW v10 | Direct browse |
| Discord | Webhook Resource | `https://docs.discord.com/developers/resources/webhook` | REST v10 | Direct browse |
| Discord | API Reference (Snowflakes) | `https://docs.discord.com/developers/reference` | REST v10 | Search snippet |
| Discord | *How Discord Stores Trillions of Messages* (Bo Ingram) | `https://discord.com/blog/how-discord-stores-trillions-of-messages` | Engineering blog, 2023-03-06 | Direct browse |
| Slack | Developing an agent | `https://docs.slack.dev/ai/developing-agents/` | `agent_view` / `agents.sessions.*` / `chat.*Stream` | Direct browse |
| Slack | Agent sessions | `https://docs.slack.dev/ai/agent-sessions/` | `agents.sessions.*` (replaces `assistant.threads.*`) | Direct browse |
| Slack | Building agents for multiplayer | `https://docs.slack.dev/ai/building-for-multiplayer/` | Current AI Agents guide | Direct browse |
| Slack | Slack Code | `https://docs.slack.dev/ai/slack-code/` | `agents.conversations.*` (`code_channels:manage`) | Direct browse |
| Slack | `assistant.threads.setStatus` | `https://docs.slack.dev/reference/methods/assistant.threads.setStatus` | Legacy compatibility bridge | Direct browse |
| Slack | `assistant.threads.setSuggestedPrompts` | `https://docs.slack.dev/reference/methods/assistant.threads.setSuggestedPrompts` | Web API | Direct browse (truncated) + snippet |
| Slack | `assistant.threads.setTitle` | `https://docs.slack.dev/reference/methods/assistant.threads.setTitle` | Legacy compatibility bridge | Direct browse |
| Slack | `chat.startStream` | `https://docs.slack.dev/reference/methods/chat.startStream` | Web API (streaming) | Direct browse |
| Slack | `chat.postEphemeral` | `https://docs.slack.dev/reference/methods/chat.postEphemeral` | Web API | Direct browse |
| Slack | `chat.postMessage` & `message` event | `https://docs.slack.dev/reference/methods/chat.postMessage` / `https://docs.slack.dev/reference/events/message` | Web API / Events API | Search snippet |
| Slack | Block Kit | `https://docs.slack.dev/block-kit/` | Block Kit (incl. AI blocks) | Direct browse |
| Slack | The Events API | `https://docs.slack.dev/apis/events-api/` | Events API HTTP | Direct browse (truncated) |
| Slack | Comparing HTTP & Socket Mode | `https://docs.slack.dev/apis/events-api/comparing-http-socket-mode/` | Events API / Socket Mode | Direct browse |
| Slack | Using Socket Mode | `https://docs.slack.dev/apis/events-api/using-socket-mode/` | Socket Mode (`apps.connections.open`) | Direct browse |
| Slack | `conversations.canvases.create` | `https://docs.slack.dev/reference/methods/conversations.canvases.create/` | Canvases Web API | Direct browse |
| Slack | `slackLists.create` | `https://docs.slack.dev/reference/methods/slackLists.create/` | Lists Web API | Direct browse |
| Slack | `dnd.setSnooze` & Workflows | `https://docs.slack.dev/reference/methods/dnd.setSnooze/` / `https://docs.slack.dev/workflows/` | Web API / Deno & Bolt workflows | Search snippet |
| Lark/Feishu | Card JSON 2.0 structure | `https://open.larksuite.com/document/uAjLw4CM/ukzMukzMukzM/feishu-cards/card-json-v2-structure` | Card Schema `2.0` (2025-07-01) | Direct browse |
| Lark/Feishu | Streaming update card (CardKit v1) | `https://open.feishu.cn/document/cardkit-v1/streaming-updates-openapi-overview` | `cardkit/v1` (2025-06-26) | Direct browse |
| Lark/Feishu | Card callback communication | `https://open.feishu.cn/document/feishu-cards/card-callback-communication` | Callback `2.0` / `card.action.trigger` (2026-05-09) | Direct browse |
| Lark/Feishu | Receive events through WebSocket (CN) | `https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/event-subscription-guide/long-connection-mode` | Long-connection WS (2026-06-11) | Direct browse |
| Lark/Feishu | Topic overview | `https://open.feishu.cn/document/im-v1/message/thread-introduction` | `im/v1` (2024-08-30) | Direct browse |
| Lark/Feishu | Send buzz messages in apps | `https://open.larksuite.com/document/server-docs/im-v1/buzz-messages/urgent_app` | `im/v1` (2023-02-10) | Direct browse |
| Lark/Feishu | Query read status (`read_users`) | `https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/reference/im-v1/message/read_users` | `im/v1` (2026-04-09) | Search snippet (browse returned title only) |
| Lark/Feishu | Add chat tab / Sort chat tab / Add chat menu | `https://open.feishu.cn/document/server-docs/group/chat-tab/create`, `.../sort_tabs`, `https://open.larksuite.com/document/server-docs/group/chat-menu_tree/create` | `im/v1` (2024–2025) | Search snippet |
| Lark/Feishu | Reply message | `https://open.feishu.cn/document/server-docs/im-v1/message/reply` | `im/v1` (2026-04-09) | Search snippet |
| Lark/Feishu | Quick approval callback (CN vs global) | `https://open.feishu.cn/document/server-docs/approval-v4/external_approval/quick-approval-callback` / `https://open.larksuite.com/document/server-docs/approval-v4/external_approval/quick-approval-callback` | `approval-v4` (2025-04-20 / 2023-01-31) | Search snippet |
| Lark/Feishu | Create and manage tasks in Docs | `https://www.larksuite.com/hc/en-US/articles/484036199111-create-and-manage-tasks-in-docs` | Help Center (2025-05-19) | Search snippet |
| Linear (adj.) | Linear Review Agent / Reviews / Code & reviews | `https://linear.app/docs/review-agent`, `https://linear.app/docs/reviews`, `https://linear.app/docs/code-and-reviews` | Public product docs | Search snippet |
| Microsoft (adj.) | Loop components in Teams / Outlook | `https://support.microsoft.com/en-us/loop/get-to-know-loop-components`, `.../use-loop-components-in-outlook` | Public product docs | Search snippet |

---

## Executive Summary

Commercial chat platforms converged over 2024–2026 on a clear verdict: **flat, linear 1:1 chat breaks down once multiple humans, background jobs, tools, and agents share work.** The strongest architectural lessons for Odysseus-Theseus come from six recurring primitives across Discord, Slack, and Lark/Feishu:

1. **Multi-mode containers, not just linear chat logs.** Discord treats **threads as lightweight sub-channels** and adds thread-only **Forum/Media channels** with tags, sort order, pin-to-exempt-from-archive, and layout metadata. Feishu/Lark separates **flat groups** (`group_message_type: "chat"`) from **topic-first groups** (`group_message_type: "thread"`). Slack has moved from flat channels + thread replies to **Code Channels** (`agents.conversations.*`), where an entire channel *is* a single scoped agent session paired with a context bar and artifact tabs.
2. **Explicit agent session lifecycle state machines.** Slack's December 2026 `agents.sessions.*` API replaces implicit "typing indicator" heuristics with four explicit states (`processing`, `active`, `suspended`, `closed`), a native stop signal (`agent_session_stopped`) returning stopped stream IDs, and explicit `processing` lease renewal (1-hour timeout).
3. **Bounded, structured streaming into declarative UI cards.** Both Slack (`chat.startStream` / `chat.appendStream` / `chat.stopStream` with `task_update` and `plan_update` chunks) and Feishu/Lark (`CardKit v1` + Card JSON `2.0` with `streaming_mode`, prefix-diffed typewriter updates, and `sequence`/`uuid` idempotency) independently enforce a **10-minute total streaming duration cap** and recommend switching to discrete message/plan updates for longer multi-step agent runs. Discord's Components v2 (`IS_COMPONENTS_V2`) similarly moves messages from prose blobs to typed layout/content/interactive trees (up to 40 components).
4. **Outbound-initiated persistent transports for local-first/firewalled agents.** Slack Socket Mode (`apps.connections.open`) and Feishu/Lark Long-Connection WebSockets both eliminate the need for public webhook URLs, TLS ingress, or tunnels — a direct blueprint for self-hosted Theseus deployments and external harness adapters. Equally instructive is the subtle difference: both deliver events to *one* active worker (competing consumer / random connection), whereas Discord Gateway uses deterministic guild sharding + **monotonic sequence replay (`seq`, `session_id`)**.
5. **Artifact fusion right beside conversation.** Slack pairs channels with **Canvases** (1 MiB markdown docs inheriting channel access, comment-anchor-preserving agent edits via `setCanvasContent`) and **Lists** (typed tabular trackers with `todo_mode`); Lark/Feishu pins **Docs and URLs as Chat Tabs** and syncs inline Doc tasks bidirectionally with Lark Tasks. Chat coordinates work; durable state lives in typed artifacts.
6. **Multiplayer safety & strict identity separation.** Slack's *Building agents for multiplayer* guide highlights a subtle bug common in multi-agent systems: conflating `event.user` (who asked *this* turn), `initiator_user_id` (who opened the session), and `authorizations.user_id` (whose credential sees the event). Add Discord's immutable `EPHEMERAL` responses (`1 << 6`), deterministic allow/deny bitfield overwrites, and `allowed_mentions` hygiene, and Theseus gets a concrete checklist for multi-agent/multi-participant safety.

---

## 1. Discord — *Design & protocol inspiration only; zero code adoption*

### 1.1 User-Facing Functionality & Interaction Design

- **Hierarchical topology:** Guild (Server) → Categories (`GUILD_CATEGORY`, type `4`, max 50 child channels) → typed channels: `GUILD_TEXT (0)`, `DM (1)`, `GUILD_VOICE (2)`, `GROUP_DM (3)`, `GUILD_ANNOUNCEMENT (5)`, `GUILD_STAGE_VOICE (13)`, `GUILD_DIRECTORY (14)`, **`GUILD_FORUM (15)`**, and **`GUILD_MEDIA (16, beta)`**.
- **Forum & Media channels (structured topic boards):** Only threads ("posts") may exist in them; top-level flat messages are forbidden. Admins define `available_tags` (max 20, optional `moderated` flag restricting assignment to `MANAGE_THREADS`), enforce `REQUIRE_TAG (1 << 4)`, set `default_reaction_emoji`, `default_sort_order` (`LATEST_ACTIVITY = 0` / `CREATION_DATE = 1`), `default_forum_layout` (`NOT_SET = 0`, `LIST_VIEW = 1`, `GALLERY_VIEW = 2`), and separate slowmodes for post creation (`rate_limit_per_user`) vs replies (`default_thread_rate_limit_per_user`). First messages and channel `topic` (guidelines, up to 4096 chars) allow richer markdown (lists/headings). Posts can be `PINNED (1 << 1)`, preventing auto-archive.
- **Threads as sub-channels:** Three thread types (`ANNOUNCEMENT_THREAD = 10`, `PUBLIC_THREAD = 11`, `PRIVATE_THREAD = 12`). Public threads share the Snowflake ID of the parent message they branch from (and survive if that message is deleted — "orphaned"). Private threads behave like guild-scoped group DMs (`invitable` controls whether non-moderators can invite others). Threads track `archived`, `locked`, `archive_timestamp`, `auto_archive_duration` (`60`, `1440`, `4320`, `10080` min), `message_count`, and `total_message_sent` (which doesn't decrement on delete). Posting automatically unarchives a thread (unless `locked`).
- **Interactive surfaces — Components v2:** Activated irreversibly per message via flag `IS_COMPONENTS_V2 (1 << 15 = 32768)`, disabling legacy `content`, `embeds`, `poll`, and `stickers` fields in favor of up to **40 typed components** grouped into three categories:
  - *Layout:* `Action Row (1)`, `Section (9)` (1–3 `Text Display` children + accessory), `Separator (14)`, `Container (17)`, `Label (18)` (modal wrapper replacing deprecated Action Row text-input pattern), `Collapsible (24)` (expandable panel!), `Overflow Menu (25)`.
  - *Content:* `Text Display (10)` (markdown, 4000-char combined limit across message/modal), `Thumbnail (11)`, `Media Gallery (12)`, `File (13)` (explicit exposure required for attachments).
  - *Interactive:* `Button (2)` (Primary/Secondary/Success/Danger/Link/Premium; max 5 buttons/overflow items per row), `String Select (3)`, `Text Input (4)`, `User/Role/Mentionable/Channel Select (5–8)`, `File Upload (19)`, `Radio Group (21)`, `Checkbox Group (22)`, `Checkbox (23)`, `Menu Action Item (26)`, `Color Picker (28)`.
- **Interactions, ephemeral messages, & modals:** Five interaction types (`PING = 1`, `APPLICATION_COMMAND = 2`, `MESSAGE_COMPONENT = 3`, `APPLICATION_COMMAND_AUTOCOMPLETE = 4`, `MODAL_SUBMIT = 5`). Ephemeral responses use `EPHEMERAL = 1 << 6 (64)` — visible only to the invoking user; **cannot be toggled after a deferred response**. Modals can only be opened in response to a command or component interaction (callback type `9`).
- **Webhooks with per-message persona override:** Incoming (`1`), Channel Follower (`2`), and Application (`3`) webhooks accept per-request `username` and `avatar_url` overrides, `thread_id` (auto-unarchives target thread), or `thread_name` + `applied_tags` to open a new forum post. Also exposes Slack-compatible (`/slack`) and GitHub-compatible (`/github`) webhook adapters.
- **Notifications & read states:** Explicit `Thread Member` objects (`id`, `user_id`, `join_timestamp`, `flags`) exist specifically so clients can compute per-thread read states and notification flags without forcing every channel member into every thread. `SUPPRESS_NOTIFICATIONS` and `allowed_mentions` provide sender-side noise control.

### 1.2 Documented Protocol & Architecture

- **Identity & ordering (Snowflakes):** 64-bit integer IDs serialized as strings in JSON: bits 63–22 = milliseconds since Discord Epoch (`1420070400000`), 21–17 = internal worker ID, 16–12 = internal process ID, 11–0 = per-process increment. Chronologically sortable and directly usable for cursor pagination and deterministic shard hashing.
- **Gateway v10 lifecycle & resume semantics:** Persistent WSS (`wss://gateway.discord.gg/?v=10&encoding=json`, optional `etf` encoding and `zlib-stream` / `zstd-stream` transport compression).
  - Payload envelope: `{ "op": 0, "d": {}, "s": 42, "t": "GATEWAY_EVENT_NAME" }`.
  - Handshake: server sends `Hello (op 10)` with `heartbeat_interval` (ms); client waits `heartbeat_interval * jitter(0..1)` then sends `Heartbeat (op 1)` carrying last non-null `s`, expecting `Heartbeat ACK (op 11)`. Missing ACK indicates a zombie socket → close with non-`1000`/`1001` code and resume (`1000`/`1001` invalidates the session).
  - `Identify (op 2)` (strictly capped at **1,000 calls per 24h globally across all shards**; excess terminates sessions and resets bot token) returns `Ready (op 0)` with **`session_id`** and **`resume_gateway_url`**.
  - On disconnect, `Reconnect (op 7)`, or `Invalid Session (op 9)` with `d: true`, client reconnects to **`resume_gateway_url`** (same version/encoding) and sends **`Resume (op 6)`** with `{ token, session_id, seq }`. Server replays missed events in order, ending with `Resumed`. On `op 9` with `d: false`, client must re-`Identify` from scratch.
  - Client-to-server Gateway payloads are capped at **4,096 bytes** (`4002` close) and **120 events per 60 seconds** (avg 2/s).
- **Sharding:** Client-controlled via `shard: [shard_id, num_shards]` in `Identify`. Routing formula: `shard_id = (guild_id >> 22) % num_shards` (max **2,500 guilds per shard**; large bots >150,000 guilds receive fixed shard multipliers and scaled `max_concurrency`). Non-guild events (DMs, entitlements) route solely to `shard_id: 0`. Startup concurrency is bucketed by `shard_id % max_concurrency` per 5s window.
- **Selective event delivery (Gateway Intents):** Required since v8; bitwise OR mask passed in `Identify`. Examples: `GUILDS (1 << 0)`, `GUILD_MEMBERS (1 << 1)**`, `GUILD_MESSAGES (1 << 9)`, `GUILD_MESSAGE_REACTIONS (1 << 10)`, `GUILD_MESSAGE_TYPING (1 << 11)`, `DIRECT_MESSAGES (1 << 12)`, `MESSAGE_CONTENT (1 << 15)***`, `GUILD_MESSAGE_POLLS (1 << 24)`. Privileged intents (`GUILD_MEMBERS`, `GUILD_PRESENCES`, `MESSAGE_CONTENT`) close with `4014` if unapproved (invalid intents close with `4013`). `MESSAGE_CONTENT` gates *field population* (`content`, `embeds`, `attachments`, `components`, `poll`) rather than event names; apps without it still see content in their own messages, DMs, direct mentions, and context-menu targets.
- **Interaction transport & SLA:** Mutually exclusive delivery — either `INTERACTION_CREATE` over Gateway or outgoing HTTP webhook (never both). **Responses always go over HTTP**, even when received via Gateway. **3-second** initial ACK/response deadline (`DEFERRED_CHANNEL_MESSAGE_WITH_SOURCE = 5` or `DEFERRED_UPDATE_MESSAGE = 6`); continuation `interaction_token` stays valid for **15 minutes** for follow-ups/edits via webhook endpoints (`/@original`). User-installed apps not installed in the server are capped at 5 follow-up messages.
- **Permission bitfield & overwrite cascade:** Arbitrary-precision integer serialized as decimal string (bits 0–52 documented; e.g., `ADMINISTRATOR = 1 << 3`, `VIEW_CHANNEL = 1 << 10`, `SEND_MESSAGES = 1 << 11`, `MANAGE_THREADS = 1 << 34`, `SEND_MESSAGES_IN_THREADS = 1 << 38`, `USE_EXTERNAL_APPS = 1 << 50`, `PIN_MESSAGES = 1 << 51`, `BYPASS_SLOWMODE = 1 << 52`). Deterministic evaluation order:
  1. Guild owner or `ADMINISTRATOR` → `ALL` (bypasses overwrites).
  2. `@everyone` guild base permissions `|=` union of member role permissions.
  3. `@everyone` channel overwrite: `&= ~deny`, then `|= allow`.
  4. Specific role channel overwrites: OR all `deny` together and all `allow` together; apply `&= ~deny`, then `|= allow` (allow beats deny across equal-level roles regardless of hierarchy!).
  5. Member-specific channel overwrite: `&= ~deny`, then `|= allow`.
  6. Implicit masking: missing `VIEW_CHANNEL` hides everything (including threads, even if directly mentioned!); missing `SEND_MESSAGES` implicitly masks attachments/embeds/mentions. In threads, `SEND_MESSAGES` is ignored — `SEND_MESSAGES_IN_THREADS` is required (except creating a forum/media thread, which checks `SEND_MESSAGES`).
  7. Category **Permission Syncing** is snapshot-equality, not dynamic inheritance: editing a child channel de-syncs it from future category changes.
- **Gateway visibility & syncing edge cases:** Channels hidden by `VIEW_CHANNEL` appear over Gateway with `CHANNEL_OBFUSCATED (1 << 17)` (only `id`, `type`, `position`, `parent_id` reliable) and are omitted from HTTP. Active threads are synced up-front in `GUILD_CREATE`; **archived threads are not** (must be fetched via paginated REST routes). Gaining channel access emits `THREAD_LIST_SYNC` (clear-and-replace active threads per `channel_ids`); **losing access emits no `THREAD_DELETE`** — clients must recompute from role/member/channel update events.
- **Engineering-blog storage & scaling lessons** (*engineering-blog claim, 2023-03-06 — not a current SLA or benchmark*):
  - Discord migrated messages from Cassandra (12 nodes in 2017 → 177 nodes in early 2022) to ScyllaDB (72 nodes, 9 TB disk/node vs 4 TB avg; historical-read p99 40–125 ms → 15 ms; insert p99 5–70 ms → 5 ms).
  - Table layout: `PRIMARY KEY ((channel_id, bucket), message_id) WITH CLUSTERING ORDER BY (message_id DESC)` — partitioning by `(channel_id, time_bucket)` with chronologically sorted Snowflake clustering keys.
  - Core failure modes documented: **hot partitions** exacerbated by quorum reads, JVM **GC pauses**, SSTable compaction backlogs ("gossip dance"), slow **reverse-order scans**, and uncompacted **tombstone ranges** stalling migration at 99.9999%.
  - Mitigation: an intermediary **Rust Data Services** layer with zero business logic (1 gRPC endpoint per query), **consistent-hash routing on `channel_id`**, and **single-flight request coalescing** (first caller spawns fetch task; concurrent readers subscribe to the same result). Migration used a custom Rust migrator checkpointed locally in **SQLite** (3-month Spark estimate → 9 days, up to 3.2M messages/s).

### 1.3 Multi-Agent & Autonomous Workflow Evaluation

- **(a) Agent coordination:** Strong. `THREAD_LIST_SYNC`, `allowed_mentions`, Components v2 `Action Row` / `Button` / `Select` callbacks, and webhook persona overrides (`username`, `avatar_url`) let an orchestrator render distinct sub-agents inside a shared room without provisioning dozens of separate accounts — though attribution integrity requires separate internal actor IDs.
- **(b) Context isolation:** Very strong. Threads-as-sub-channels + private threads + Forum posts naturally partition context per work item. `MESSAGE_CONTENT` privileged-intent gating models least-privilege visibility (an agent only reads message bodies when mentioned, DM'd, or explicitly authorized).
- **(c) Asynchronous execution:** Solid for short/medium jobs via `DEFERRED_CHANNEL_MESSAGE_WITH_SOURCE` + 15-minute continuation token; weaker for hours-long tasks where the token expires and agents must fall back to standard channel/thread posting. No native "processing / suspended / stop" agent session state machine (unlike Slack).
- **(d) Information sharing:** Excellent via `GUILD_FORUM` tagged boards (active vs archived, pinned evergreen threads, sort by activity or creation) and Channel Follower webhooks (cross-posting announcement streams).
- **(e) Deterministic state management:** Strongest in this cluster. Monotonic Gateway sequence numbers (`s`), `session_id` + `resume_gateway_url` replay, deterministic bitwise overwrite evaluation, and Snowflake ordering give clean crash-recovery and auditability. Watch out for documented asymmetries (`THREAD_DELETE` not emitted on access loss; `auto_archive_duration` silently shortened under server thread-limit pressure).
- **(f) Resource efficiency:** Strong. Gateway Intents cut unwanted fan-out at the source; active-vs-archived thread separation caps the hot working set; `zlib-stream`/`zstd-stream` + `etf` shrink payloads; Rust Data Services' single-flight coalescing is directly relevant if multiple agents/tabs hammer the same local channel history.

### 1.4 Inspiration / Adopt-as-Pattern Assessment for Theseus

- **Zero code adoption.** Proprietary platform; inspiration only.
- **Backend / protocol contracts (compatible with Theseus's headless core):**
  - *Adopt pattern:* **Monotonic event sequence + resumable stream** (`seq`, `session_id`, bounded replay ring buffer) for Theseus's SSE/WebSocket clients and external harness adapters.
  - *Adopt pattern:* **Subscription intent/topic bitmask or typed event filter** so harness adapters and background observers only wake on events they actually need (and separate *event receipt* from *body/content access* where privacy matters).
  - *Adopt pattern:* **Unified container model** where threads are first-class sub-channels sharing the same message/event/permission APIs, plus an **active vs archived** flag to bound context/memory working sets.
  - *Adopt pattern:* **Deterministic allow/deny overwrite evaluation** (documented precedence cascade + explicit thread-send capability distinct from channel-send) if Theseus adds multi-user/multi-agent role permissions.
  - *Adopt pattern:* **Single-flight read coalescing** keyed by `channel_id` (and integer/ULID time-sortable message IDs) if concurrent agents read hot rooms from SQLite.
  - *Adopt pattern:* **Explicit `allowed_mentions` / loop-prevention** on automated and webhook-style posts, plus immutable visibility flags (ephemeral-to-actor messages never converted to public history mid-stream).
- **UI surface ideas (require explicit owner sign-off — do NOT build unprompted):**
  - Forum-style tagged topic boards with list/gallery views and pin-to-keep-active.
  - Collapsible structured message cards (`Collapsible`, `Section`, `Container` analogues) for tool traces/diffs.
  - Slash-command/modal interaction triggers for structured human approvals.

---

## 2. Slack — *Design & protocol inspiration only; zero code adoption*

### 2.1 User-Facing Functionality & Interaction Design

- **Topology:** Workspace (or Enterprise Grid) → public/private Channels, DMs, Group DMs, Slack Connect (cross-org shared channels flagged via `is_ext_shared_channel`), and **Code Channels** (`agents.conversations.*`, `properties.record_channel.record_type = "agent_channel"`).
- **Threading:** Every message is addressed by `(channel_id, ts)` (e.g., `"1717171717.123456"`). Replies carry `thread_ts` pointing to the parent message. Setting `reply_broadcast: true` surfaces a thread reply back into the main channel stream ("Also send to #channel"). Slack intentionally keeps threads one level deep (no nested sub-threads).
- **AI App / Agent UX evolution (2025 → Dec 2026):**
  - *Legacy `assistant_view`* (`assistant.threads.*`): split-view side panel with separate Chat/History tabs, `setSuggestedPrompts` (up to 4 prompts; `thread_ts` silently fails if sent under `agent_view`!), `setTitle`, and `setStatus` (free-text + up to 10 rotating `loading_messages`, 2-min auto-clear timeout). Still works via compatibility bridge.
  - *Current `agent_view`* (`agents.sessions.*`): unifies **thread-based sessions** and **channel-based Code Channels**! Threads appear in a timeline above the composer with explicit lifecycle statuses (`processing`, `active`, `suspended`, `closed`), pin/rename/archive controls, and a native **Stop button** (enabled only when subscribed to `agent_session_stopped`).
  - *Slack Code (dedicated project-scoped agent channels):* Created from an `@mention` (`agents.conversations.create` linking `origin_channel_id`, `origin_message_ts`, `session_id`, matching privacy). Displays a **context bar** above the composer (repo, branch, `pr_status`), runtime per-channel slash commands (`setCommands`), and **agent-managed view tabs** (`setView`: `html`, `diff`, `block_kit`, `canvas`, `list`, `pull_request`). The channel is *one* session (nested agent sessions in its threads are disallowed). Closed via `agents.conversations.archive` with `summary_message_ts`.
- **Interactive surfaces — Block Kit:** JSON block arrays across messages (max **50 blocks**), modals (max **100 blocks**), and Home tabs (max **100 blocks**). Recent AI-oriented blocks documented Dec 2026 include **`plan`** (grouped tasks with `pending` / `in_progress` / `complete` / `error`), **`task_card`**, **`alert`**, **`data_visualization`**, **`carousel`**, and **`context_actions`** (with **`feedback_buttons`** and **`icon_button`**).
- **Ephemeral messages (`chat.postEphemeral`):** Visible to one user in a channel/thread, **not persisted**, **delivery not guaranteed** (user must be active and in channel), vanish on reload/session switch, cannot be edited via `chat.update`. Thread ephemeral messages only render if the thread is already active. Only work-object `entities` metadata is supported (`event_type`/`event_payload` ignored).
- **Canvas & Lists (living artifacts beside chat):**
  - *Canvases:* `conversations.canvases.create` attaches one channel-scoped canvas (up to 1 MiB markdown; **access automatically tracks channel membership**, no separate sharing ACL). `agents.conversations.getCanvas` returns content *plus comment threads*; **`agents.conversations.setCanvasContent` replaces content while preserving comment anchors**.
  - *Lists:* `slackLists.create` creates typed relational trackers (`text`, `rich_text`, `message`, `number`, `select`, `multi_select`, `date`, `user`, `attachment`, `checkbox`, `channel`, `rating`, `vote`, `canvas`, `link`, plus `todo_mode` adding `todo_completed`, `todo_assignee`, `todo_due_date` and `subtask_schema`). Paid plan required.
- **Notifications, DND, & Workflows:** `dnd.setSnooze` / `dnd.endSnooze` (and `/dnd` slash command) govern notification pauses. (Keyword alert configuration exists in the client UX; no public Web API reference was verified in this pass.) Workflows combine ordered typed functions (`input_parameters`) with scheduled/event triggers — either Slack-hosted (Deno Slack SDK) or self-hosted (Bolt custom steps).

### 2.2 Documented Protocol & Architecture

- **Event envelope & identity:** Events API wraps inner events with globally unique `event_id`, `team_id`, `api_app_id`, `event_time`, `event_context`, `is_ext_shared_channel`, and **`authorizations`** (one visible installation, NOT necessarily the sender). Inner event carries `type`, `event_ts`, `ts`, and `user` (the actual actor). When multiple workspace users authorize an app, Slack sends *one* deduplicated event; callers query `apps.event.authorizations.list` to enumerate all visible installations. `message.session` filters strictly to Code Channels and deduplicates at-most-once if subscribed alongside `message.channels`/`message.groups`.
- **Events API (HTTP) vs Socket Mode (WebSocket):**
  - *HTTP:* Stateless, scales horizontally, **mandatory for public Slack Marketplace apps**. Must return `HTTP 2xx` within **3 seconds** (max 2 redirects followed). Retries **3 times** (immediate, +1 min, +5 min) with `x-slack-retry-num` and `x-slack-retry-reason` (`http_timeout`, `connection_failed`, `http_error`, etc.); suppress with `x-slack-no-retry: 1`. Optional *Delayed Events* continues hourly retries for 24h (default drops events >2h late). Cap: **30,000 events / workspace / app / 60 min** (emits `app_rate_limited`). Auto-disables if >95% fail over 60 min (≥1,000 events/hr).
  - *Socket Mode:* Eliminates public HTTP URLs (ideal behind firewalls / local dev). App calls `apps.connections.open` with an app-level token (`xapp-`, `connections:write`) to receive a transient `wss://` URL. Frames wrap standard payloads with `envelope_id`, `type`, and `accepts_response_payload`; app must ACK by echoing `envelope_id` (optional response `payload`). No HTTP request signing needed over the pre-authenticated WSS. **Limits & caveats:** max **10 concurrent connections** per app; Slack delivers each event to an arbitrary connection (no ordering/affinity guarantee across connections); containers recycle regularly (`disconnect` with `reason: "warning"` ~10s prior, `"refresh_requested"`, or `"link_disabled"`; `debug_reconnects=true` tests 360s rotation). No sequence-based resume protocol like Discord Gateway.
- **Session & streaming protocol:**
  - `agents.sessions.setStatus` creates or updates a session (`processing`, `active`, `suspended`, `closed`). **`processing` times out after 1 hour** (auto-transitions to `active`); re-send `processing` to keep alive. Unlike legacy `assistant.threads.setStatus`, posting a message does **not** implicitly clear `processing` — the agent *must* transition to `active`, `suspended`, or `closed`.
  - `agents.sessions.rename` updates title; user renames emit `agent_session_title_changed` (carrying `previous_title`).
  - `agent_session_stopped` fires when *any* user clicks Stop, delivering `streaming_message_ts[]` (empty array if no stream was active, still signaling cancellation of non-stream background work!). Agent remains responsible for setting status away from `processing`.
  - Streaming (`chat.startStream` → `chat.appendStream` → `chat.stopStream`, Tier 2: 20+/min, `chat:write`): supports either `markdown_text` OR structured `chunks` (`markdown_text`, `task_update`, `plan_update`, `blocks`), never mixed (`streaming_mode_mismatch`). `task_display_mode`: `timeline` (default; hides `pending` tasks) or `plan` (grouped block). **Hard 10-minute total stream duration cap** (non-sliding — appends do not extend it). On timeout, Slack finalizes content, marks `pending`/`in_progress` tasks as `error`, flips session to `active`, and rejects later writes with `message_not_in_streaming_state`. Hard limits: **12,000 markdown chars** total (`msg_too_long`), **50 unique tasks**, **50 sources/task**, **12,000 chars** per task `details`/`output` (silently omitted if exceeded!), **50 blocks** via chunks (+50 on `stopStream`). Only the creating app may append/stop (`message_not_owned_by_app`). To exceed 10 min, close with `stopStream(session_status="processing")` and open a chained stream!
- **Context awareness (`app_context_changed`):** Emits an ordered `entities` array describing what the user is currently viewing (channel, DM, thread, canvas, list); Slack also attaches `app_context` directly to `message.im` / `app_home_opened` so apps don't have to track state separately.
- **Multiplayer security & governance rules (documented official guidance):**
  - Read requester identity strictly from `event.user`, never from message text, `authorizations.user_id`, or `initiator_user_id`.
  - Search/RAG uses per-message `action_token` scoped to *that* user's access (never reuse another participant's token).
  - Channel streams require `recipient_user_id` and `recipient_team_id` — answer each user with their own stream.
  - Check `user.id` in `block_actions` against `approvers` metadata before executing destructive approvals (otherwise *anyone* in the channel can click Approve).
  - Ignore bot messages unless explicitly mentioned, and cap agent-to-agent reply loops.
  - Keep shared-channel memory strictly separate from 1:1 DM memory; treat Slack Connect channels as external/untrusted context boundaries.

### 2.3 Multi-Agent & Autonomous Workflow Evaluation

- **(a) Agent coordination:** Strongest documented multiplayer-agent design in this cluster. Code Channels isolate multi-turn collaborative work; `approvers` metadata gates HITL buttons; explicit anti-loop rules govern multi-bot channels; `event.user` vs `initiator_user_id` vs `authorizations.user_id` prevents confused-deputy bugs.
- **(b) Context isolation:** Very strong. Thread-scoped sessions (`thread_ts`), channel-scoped Code Channels (`agent_channel`), per-user `action_token` retrieval, and explicit guidance against leaking DM memory into shared channels.
- **(c) Asynchronous execution:** Very strong. Explicit `processing` (1h lease) / `suspended` (awaiting human) / `active` / `closed` lifecycle; split between streaming (<10 min) and `chat.postMessage` + `chat.update` with `plan` blocks (>10 min); native cancellation via `agent_session_stopped` even when no stream is open.
- **(d) Information sharing:** Excellent. `reply_broadcast` bridges thread deep-dives back to the channel timeline; Canvases & Lists live right alongside chat with channel-inherited ACLs; `setCanvasContent` preserves human comment anchors when agents rewrite living docs.
- **(e) Deterministic state management:** Good at the *agent session* layer (`processing`/`active`/`suspended`/`closed`, `envelope_id` ack, `event_id` dedup, `message.session` at-most-once), weaker at the *transport* layer (Socket Mode drops connections on container recycle with no `seq` replay; retrying HTTP envelopes can be silently dropped by naive adapters if not persisted).
- **(f) Resource efficiency:** Good. Event subscriptions + OAuth scopes filter noise; `plan`/`task_update` streaming avoids full-message churn; 10-minute stream caps and explicit `chat.update` rate-limit warnings prevent runaway token-by-token writes. Note that Socket Mode caps connections at 10 per app (vs Feishu's 50).

### 2.4 Inspiration / Adopt-as-Pattern Assessment for Theseus

- **Zero code adoption.** Proprietary platform; inspiration only.
- **Backend / protocol contracts (high value for Theseus's multi-harness core):**
  - *Adopt pattern:* **4-state session lifecycle** (`processing` with renewable lease, `active`, `suspended`, `closed`) decoupled from message emission, plus a **first-class `session.stop` event** returning active stream/run IDs.
  - *Adopt pattern:* **Dual delivery strategy with bounded streaming** — stream chunks (`markdown_text`, `task_update`, `plan_update`, `blocks`) with an explicit duration/size cap; chain streams or switch to discrete status-card updates for long autonomous runs.
  - *Adopt pattern:* **Three-way actor identity tuple** on every inbound message/action (`actor_id`, `session_initiator_id`, `auth_principal_id`) + explicit `approvers[]` authorization checks on interactive approval callbacks + agent-to-agent reply-depth/rate cap.
  - *Adopt pattern:* **Artifact tabs bound to a container's ACL**, specifically **comment-anchor-preserving doc updates** (`get` with threads, `set` preserving anchors) so agents can revise specs/plans without wiping human review comments!
  - *Adopt pattern:* **Outbound-initiated WS adapter transport** modeled on Socket Mode (`envelope_id` ack + durable retry/dedup queue by `event_id`) for remote/self-hosted harness bridges without public ingress — *combined* with Discord-style sequence replay so container restarts never drop events.
  - *Adopt pattern:* **Active-context entity list** attached to user turns (which workspace/doc/diff/thread the user is currently viewing) rather than polling or re-injecting the whole workspace.
  - *Adopt pattern:* **Structured feedback block** (`positive`/`negative` + optional reason modal) attached to agent outputs.
- **UI surface ideas (require explicit owner sign-off — do NOT build unprompted):**
  - Code-Channel-style context bar above the composer (repo/branch/harness/model/status) and attached view tabs (`diff`, `doc`, `html`, `list`).
  - Split-view agent side panel with suggested prompts and timeline of pinned/active/suspended sessions.
  - Inline `plan` / `task_card` visualization and `reply_broadcast` ("also post to main channel") toggle.

---

## 3. Lark / Feishu — *Design & protocol inspiration only; zero code adoption*

### 3.1 User-Facing Functionality & Interaction Design

- **All-in-one communication + workspace fusion:** Messenger sits natively inside the same tenant graph as Docs, Wiki, Base (Bitable structured database), Tasks, Calendar, Meetings/Minutes, and Approvals.
- **Topic Groups vs Topic-Format Groups:**
  - `chat_mode: "p2p"` (1:1 single chat), `chat_mode: "group"` (standard group), and `chat_mode: "topic"` (dedicated topic-only group where *every* message opens a topic thread; **client-only creation — cannot be created via OpenAPI**).
  - Crucially, Feishu recommends **topic-format groups** (`chat_mode: "group"` + `group_message_type: "thread"`), which achieve the same topic-first experience (every post aggregates replies inside its thread, silencing bystanders) while remaining API-creatable and toggleable between `"chat"` and `"thread"` formats. Topic IDs carry an `omt_` prefix (`chat_id`: `oc_`, `message_id`: `om_`).
  - Supports **quote-reply** and **forwarding entire topics** (`POST /open-apis/im/v1/threads/:thread_id/forward`) or **merge-forwarding** multiple messages directly into another topic (`receive_id_type: "thread_id"`).
- **Chat Tabs & Chat Menus:** Groups pin external/internal workspace surfaces as tabs across the top bar (message tab fixed first). OpenAPI (`chat_tabs`) only supports adding `doc` and `url` tabs (up to 60-char name; other native tab types like Wiki/Base/Tasks/Calendar are client-configured). Chat menus (`chat-menu_tree`, `chat_mode: "group"` only) add persistent quick-action menus (max 3 top-level × 5 second-level).
- **Chat-to-artifact promotion & synced objects:** Docs support creating inline tasks (`[]`, `/todo`, `/task`) that **sync bidirectionally with Lark Tasks** (edits to synced tasks are excluded from document revision history). Help Center / changelog references also describe comment review on synced tasks and CLI workflows for topic-based Drive/Wiki organization (`workspace-topic-move-collector`). *Unknown / unverified:* no public OpenAPI endpoint for one-click "Convert chat/thread to Doc" was verified in this pass (appears to be a client workflow).
- **Read receipts & Urgent ("Buzz") escalation:**
  - Per-participant read status via `GET /open-apis/im/v1/messages/:message_id/read_users` (sender-side query returning who has read the message).
  - **Buzz / Urgent escalation** (`PATCH /open-apis/im/v1/messages/:message_id/urgent_app`, plus `urgent_phone` / SMS): punches through normal notification muting to alert specific `user_id_list` recipients. Built-in abuse guard: **200 unread buzz cap per user** (error `230023`); bot must be the message sender and inside the group; SMS/phone buzzes consume tenant quota.
- **Approvals workflow (`approval-v4`):** Dedicated Approval Center synced with interactive message cards (Approve/Reject buttons in pending list call external callback URLs and sync state back).
- **Interactive Cards (Card JSON 2.0 + CardKit v1):** Richer layout/styling than legacy Slack Block Kit: explicit `header` (colored `template`, up to 3 `text_tag_list` badges, prefix icon), `body` with flex-like `direction`, `padding`, `horizontal_spacing`/`vertical_spacing`, `width_mode` (`compact` 400px / `default` 600px / `fill`), light/dark custom RGBA `style` tokens, per-platform `card_link` (`pc_url`/`ios_url`/`android_url`), `i18n` fields, form containers, charts, tables, and **shared (`update_multi: true`)** vs per-user cards (note: **JSON 2.0 currently requires `update_multi: true`**). Supports up to **200 elements/components** per card (vs Discord's 40 and Slack's 50/message).

### 3.2 Documented Protocol & Architecture

- **Card JSON 2.0 & CardKit v1 streaming protocol:**
  - Requires `schema: "2.0"` (Feishu/Lark client >= 7.20; older clients show title + upgrade fallback) and scope `cardkit:card:write`. Every mutable component gets a unique `element_id` (<= 20 chars, `[A-Za-z][A-Za-z0-9_]*`).
  - *Lifecycle:* Create card entity (`POST /open-apis/cardkit/v1/cards`, `type: "card_json"`, `config.streaming_mode: true`) → send once via IM Send Message (`msg_type: "interactive"`, `content: {"type":"card","data":{"card_id":"..."}}`; a card entity can only be sent once!) → call **Streaming Update Text** passing the *full accumulated text* to `plain_text` or `markdown` components.
  - *Typewriter diffing:* If old text is a prefix substring of new text, the platform renders only the suffix character-by-character using `streaming_config`: `print_frequency_ms` (e.g., 70 ms per platform), `print_step` (chars per tick), and `print_strategy` (`"fast"` flushes unrendered backlog immediately before typing new suffix; `"delay"` types backlog sequentially). Non-prefix edits replace immediately without typewriter animation.
  - *Ordering & idempotency:* CardKit config/update calls carry **`uuid`** (idempotency) and **`sequence`** (monotonic integer ordering). Same `uuid` pattern exists on `im/v1/messages/:message_id/reply`.
  - *Component-level partial updates:* Add/delete/modify individual elements (e.g., append feedback dropdown after text finishes) without retransmitting the whole card.
  - *Hard limits & gotchas:* **10 OpenAPI calls/sec per card entity**; `streaming_mode` **auto-closes 10 minutes** after last activation; while `streaming_mode: true`, chat bar preview defaults to `"[Generating...]"` (customizable via `summary.content`), **card forwarding is blocked**, and **synchronous updates via `card.action.trigger` callbacks are disallowed** (must set `streaming_mode: false` first!).
- **Card callbacks (`card.action.trigger`, schema `2.0`):**
  - Delivered via webhook or long-connection WebSocket. **3-second** response SLA (error `200341` on timeout); **HTTP `3xx` redirects forbidden**. Response can return a localized `toast` and/or updated `card` (`raw` JSON or `template`; JSON 2.0 cards **cannot downgrade to 1.0**, error `200830`).
  - Provides a continuation `event.token` valid for **30 minutes** (max **2 updates**). Form submissions arrive grouped under `event.action.form_value` keyed by unique component `name`.
- **Event delivery — Long-Connection WebSocket vs Webhook:**
  - *Long-Connection WS* (custom/self-built apps only; **not** store apps): outbound WSS via official SDKs (Go, Python `lark-oapi`, Java, Node.js). Built-in encryption & auth — no public IP, domain, tunnel, or manual signature verification needed. At least one live client must be connected to enable Long Connection in the console.
  - *Operational semantics:* **3-second processing SLA** before timeout redelivery; max **50 concurrent connections** per app; **cluster/competing-consumer push (NOT broadcast)** — when multiple clients connect for one app, *one random client* receives each event. Events carry versioned structures (`v1.0` vs `v2.0`, e.g., `im.message.receive_v1` via `P2ImMessageReceiveV1`).
- **Dual identity / access tokens & visibility controls:** Distinguishes **Tenant Access Token** (app/bot identity) from **User Access Token** (acting user identity) and three user ID scopes (`open_id` per-app, `union_id` per-developer, `user_id` per-tenant). Topic visibility caveat: if "new members can view history" is disabled, users who join later must be passively subscribed (e.g. `@`-mentioned inside the topic) to see older topics.
- **Querying topic-format groups:** Calling history with `container_id_type: "chat"` returns **only root messages**; callers then iterate each `thread_id` with `container_id_type: "thread"` — a clean two-level pagination contract that keeps channel feeds lightweight.
- **Approval callback timeout note (source discrepancy):** Feishu CN docs (`approval-v4` updated 2025-04-20) cite a **10-second** quick-approval callback timeout; older LarkSuite global docs (2023-01-31) cite **5 seconds**. Both report card errors without update on timeout.

### 3.3 Multi-Agent & Autonomous Workflow Evaluation

- **(a) Agent coordination:** Strong. Topic-format groups isolate each work order/task into its own `omt_` thread, `uuid` + `sequence` prevent duplicate/reordered card mutations from concurrent workers, and **competing-consumer long-connection WS** (up to 50 clients) natively supports horizontal worker pools — though without sticky routing, shared state must live in the DB rather than worker memory.
- **(b) Context isolation:** Strong. Two-level history (`chat` roots vs `thread` messages) lets an agent scan active topic summaries cheaply before drilling into one `omt_` thread's messages. `open_id`/`union_id`/`user_id` scoping separates app-local identities from tenant identities. Note: `update_multi: true` is mandatory in JSON 2.0, meaning *per-user private card updates* inside a shared chat are currently restricted compared to Discord ephemeral messages.
- **(c) Asynchronous execution:** Very strong. Prefix-diffed CardKit streaming (`fast`/`delay`) + component-level partial updates (append approval/feedback buttons post-stream) + explicit **Buzz escalation** (`urgent_app`/`urgent_phone` with 200-unread backpressure) handle both interactive latency and "wake a human when blocked" workflows.
- **(d) Information sharing:** Strongest workspace-fusion model in this cluster. Chat Tabs pin living Docs/URLs directly on the room; whole topics can be forwarded (`threads/:thread_id/forward`) or merge-forwarded into another topic; bidirectional Doc↔Task sync bridges prose and structured tracking.
- **(e) Deterministic state management:** Strong card-mutation determinism (`uuid` idempotency + monotonic `sequence` + explicit `streaming_mode` lock preventing conflicting callback writes during active streams + cannot downgrade card schema `2.0 → 1.0`). Less deterministic at event transport than Discord Gateway: no documented client-specified `seq` replay cursor on Long-Connection WS, and random client dispatch demands idempotent DB-backed handlers.
- **(f) Resource efficiency:** Very strong. Sending *full accumulated text* with server-side prefix diffing trades minor bandwidth for stateless simplicity on the agent side, while `10 ops/s` per card and `streaming_config` client-side typewriter throttling decouple UI smoothness from backend token bursts. Two-level `chat`/`thread` reads avoid pulling full transcripts into context.

### 3.4 Inspiration / Adopt-as-Pattern Assessment for Theseus

- **Zero code adoption.** Proprietary platform; inspiration only.
- **Backend / protocol contracts (high value for Theseus):**
  - *Adopt pattern:* **Mode flag on rooms** (`flat` vs `topic_first` — analogous to `group_message_type: "chat" | "thread"`) rather than rigid separate container types, letting one room primitive serve casual chat, issue triage, and multi-agent work-order boards.
  - *Adopt pattern:* **Two-level paginated read API** (`container_type: "room"` returns roots/topic headers only; `container_type: "thread"` fetches full replies) to slash LLM context bloat and UI payloads.
  - *Adopt pattern:* **Versioned card schema + component-level patches + `(uuid, sequence)` guards** — every streamed or mutated interactive card carries an idempotency key and monotonic sequence number, and **explicitly locks conflicting state-transition callbacks during active streaming** (or queues them cleanly instead of racing).
  - *Adopt pattern:* **Server-tracked prefix diffing / client typewriter cadence** to decouple model token bursts from SSE/WebSocket fan-out rate (preventing excessive DOM thrashing or SQLite write amplification).
  - *Adopt pattern:* **Escalation ("Buzz") tier with unread backpressure** for autonomous agents needing human approval (normal → mention → urgent/blocking with per-user unread cap so runaway agents can't spam-page).
  - *Adopt pattern:* **Read-receipt tracking** (`read_users` equivalent) generalized to *agent consumption cursors* — knowing deterministically which agent/worker has processed which message ID!
  - *Adopt pattern:* **Competing-consumer vs broadcast distinction** in event dispatch (workers should claim jobs once via competing consumer; UI tabs need broadcast with sequence replay).
- **UI surface ideas (require explicit owner sign-off — do NOT build unprompted):**
  - Pinned room tabs (Docs, Tasks, URLs) and compact quick-action room menus (`<=3` top-level).
  - Forwarding/merge-forwarding a topic or selected messages into another topic.
  - One-click "Promote message/thread to Doc or Task" and bidirectional inline doc-task sync.
  - Rich adaptive card widths (`compact` / `default` / `fill`) and header status tags.

---

## 4. Adjacent Commercial Patterns (Brief Cross-Cutting Notes)

Only genuinely distinct patterns *not* covered by Discord/Slack/Lark:

- **Linear (`Review Agent` / `Reviews`) — object-anchored async review & bot-noise control:**
  - Rather than hosting discussion in chat rooms, comments and agent findings attach **directly to structured work objects** (PR diffs, code lines, issues) with a dedicated **Guide** breakdown view for large changes.
  - Distinct governance primitives worth noting for Theseus: **explicit finding dispositions** (`Dismiss finding`, `Acknowledge and skip`, *send to cloud coding agent*, *create follow-up issue*, auto-reconciliation when fixes are pushed), **PR risk scores** (`Low` → `Very high`) paired with **agent attribution** (who the agent acted on behalf of), and a first-class **`Exclude Bots`** inbox/notification filter!
- **Microsoft Loop components — portable, single-source-of-truth micro-artifacts:**
  - Unlike Slack Canvases (1 per channel) or Lark Chat Tabs (pinned beside chat), a **Loop component** (task list, table, voting table, progress tracker, checklist) embeds *inline inside a chat message, email, whiteboard, or doc* and **stays live-synced across every place it is pasted** (backed by a single OneDrive file). That directly informs a "one canonical artifact, many embedded live views" model for Theseus if agents collaborate across chat, docs, and task views.

---

## 5. Intra-Cluster Comparison & Deduplication Matrix

| Dimension | Discord | Slack | Lark / Feishu |
| --- | --- | --- | --- |
| **Primary metaphor** | Persistent community rooms + threaded forums | Workplace channels + AI agent sessions / Code Channels | All-in-one chat + docs/base/tasks/approvals fusion |
| **Container hierarchy** | Guild → Category (≤50) → typed Channel (Text/Voice/Stage/Forum/Media) → Thread | Workspace/Org → Channel / DM / Connect / Code Channel → 1-level Thread | Tenant → Group (`p2p`, `group`, `topic`*) → Topic (`omt_`) |
| **Topic-first mode** | `GUILD_FORUM (15)` / `GUILD_MEDIA (16, beta)` — threads only, tags (`≤20`), `REQUIRE_TAG`, list/gallery | Code Channel = single session (no threads inside); standard channels are flat-first | `chat_mode: "topic"` (client-only) or `group_message_type: "thread"` (API-recommended) |
| **ID & ordering model** | 64-bit **Snowflake** (ms timestamp + worker + proc + inc) | `(channel_id, ts)` microsecond string (`thread_ts` parent) | Typed prefixed IDs (`oc_`, `om_`, `omt_`) + `uuid` idempotency + card `sequence` |
| **Transport & resume** | Stateful **Gateway v10** WSS + `seq`/`session_id`/`resume_gateway_url` replay + guild sharding | HTTP Events API (3s ACK, 3 retries + Delayed 24h) **or** Socket Mode (`envelope_id` ack, ≤10 conns, *no seq replay*) | Webhook **or** Long-Connection WSS (≤50 conns, 3s SLA, competing-consumer, *no seq replay*, custom apps only) |
| **Selective subscription** | Mandatory **Intents bitmask**; privileged `MESSAGE_CONTENT` gates field bodies | OAuth scopes + subscribed event names + `message.session` deduped w/ `message.channels` | Event v1/v2 subscriptions + granular scopes + app availability range |
| **Declarative UI surface** | **Components v2** (`IS_COMPONENTS_V2`, ≤40 components, permanent flag; Collapsible, Overflow, Modal inputs) | **Block Kit** (≤50/msg, ≤100/modal/Home; `plan`, `task_card`, `alert`, `carousel`, `data_visualization`, `feedback_buttons`) | **Card JSON 2.0** (≤200 elements, flex layout, light/dark tokens, i18n, shared-only in 2.0) |
| **Streaming AI model** | None native (defer + 15-min token webhook edits) | `chat.start/append/stopStream` (`markdown_text` or `chunks`; `timeline`/`plan`; **10-min hard cap**, 12k chars, 50 tasks) | **CardKit v1** `streaming_mode` (full-text prefix diff + `fast`/`delay` typewriter; **10-min auto-close**, 10 ops/s/card) |
| **Agent lifecycle & stop** | No native agent state machine; typing indicator (10s) | **Explicit:** `processing` (1h lease) / `active` / `suspended` / `closed` + `agent_session_stopped` | Card `streaming_mode` lock + `card.action.trigger` (3s SLA, 30m token, max 2 updates) |
| **Ephemeral / private reply** | **Yes:** `EPHEMERAL (1 << 6)`, immutable post-defer | **Yes:** `chat.postEphemeral`, non-persistent, uneditable, active-user-only | **Not in JSON 2.0** (`update_multi: true` only; 1.0 had non-shared cards) |
| **Per-message persona** | Webhook `username` + `avatar_url` override | `chat.postMessage` / `setStatus` `username` + `icon_emoji`/`icon_url` (`chat:write.customize`) | App/bot identity only (no documented arbitrary webhook persona override) |
| **Permissions model** | **Bitfields (bits 0–52) + deterministic allow/deny overwrite cascade** + category sync | OAuth scopes + channel membership + `approvers` metadata + per-user `action_token` | Tenant/User Access Token + scopes + group-owner/admin tab/menu gates + availability range |
| **Artifact / workspace fusion** | Forum posts + pinned threads + File/Gallery components (no native doc editor) | **Canvases** (1/channel, comment-anchor-preserving edits) + **Lists** (`todo_mode`) + Code view tabs (`diff`/`html`/`pr`) | **Chat Tabs** (`doc`/`url` via API; native Wiki/Base/Tasks/Calendar), Chat Menus, Doc↔Task bidirectional sync |
| **Read receipts & escalation** | Per-thread `Thread Member` flags (client read state) | DND/Snooze (`dnd.setSnooze`); no public per-user read-receipt API verified | **`read_users` API** + **Buzz/Urgent** (`urgent_app`/`phone`/SMS, 200-unread cap) |
| **Unique strength** | Best **resumable event log, permission calculus, forum taxonomy, & storage-coalescing lessons** | Best **multiplayer AI agent protocol** (4-state lifecycle, stop button, Code Channels, `action_token`, comment-preserving Canvas) | Best **card streaming UX, `(uuid, sequence)` mutation safety, read/buzz escalation, & chat+workspace tab fusion** |

### Deduplication Summary (Where Ideas Overlap)

- **Outbound WSS without public ingress:** Slack Socket Mode and Lark Long-Connection WS solve the exact same local-first/firewall problem; *Discord Gateway* is the outlier that adds monotonic `seq` replay. Combining *outbound WSS* + *`seq` replay* + *competing-consumer vs broadcast routing* gives Theseus the best of all three.
- **10-minute bounded streaming:** Both Slack (`chat.startStream`) and Lark (`streaming_mode`) independently cap live streams at **10 minutes** and tell agents to fall back to discrete status-card updates for long runs — strong empirical convergence against keeping single HTTP/UI streams open indefinitely.
- **3-second interaction ACK:** Discord, Slack HTTP Events API, and Lark `card.action.trigger` / Long-Connection WS **all** enforce a **3-second** SLA before timeout/retry. Lesson: *always decouple event ACK/enqueue from LLM or tool execution*.
- **Thread-first rooms:** Discord Forum channels and Lark topic-format groups solve the same anti-noise problem with slightly different ergonomics (tagged board vs chat-stream-of-topics).
- **Rich declarative message cards:** Discord Components v2, Slack Block Kit, and Lark Card 2.0 overlap heavily; Theseus should define *one minimal internal card/block contract* (text/markdown, collapsible trace, plan/task list, approval actions, feedback, structured form inputs) rather than mirroring any vendor schema.

---

## 6. Open Questions & Verification Notes

1. **Client-only / undocumented OpenAPI gaps:**
   - **Lark/Feishu "Convert chat/thread to Doc":** Widely used in the client UX, but no dedicated OpenAPI endpoint was verified in public docs during this pass; treat as *client workflow / unverified API*.
   - **Lark/Feishu `chat_mode: "topic"` & non-`doc`/`url` Chat Tabs:** Public OpenAPI explicitly blocks creating `topic`-mode groups and non-`doc`/`url` tab types (client-only).
   - **Slack notification keywords & `reply_broadcast` event:** Client-side keyword notifications have no verified Web API contract on `docs.slack.dev`; the `reply_broadcast` *message subtype* is explicitly marked "No longer served", though the `chat.postMessage` argument remains documented.
   - **Slack paid-plan / Marketplace gates:** Canvases, Lists, and some AI agent features require paid plans (or free Developer Program sandbox). Socket Mode is barred from the public Slack Marketplace.
   - **Discord `GUILD_MEDIA (16)`:** Marked beta and subject to change in official docs.
2. **Doc version discrepancy flagged:**
   - Lark/Feishu `approval-v4` external quick-approval callback timeout is documented as **10 seconds** on the newer Feishu CN page (2025-04-20) and **5 seconds** on the older LarkSuite global page (2023-01-31). Verify before building any Feishu approval adapter.
3. **Engineering-blog evidence boundaries:**
   - Discord's ScyllaDB / Rust Data Services latency and throughput numbers (2023-03-06) are historical self-reported blog claims, not current benchmarks, and were tuned for trillions of messages — Theseus (single-node SQLite) should borrow the *patterns* (time-sortable IDs, single-flight read coalescing, bounded active working sets), not distributed DB infrastructure.
4. **Access / verification boundaries:**
   - All `browse` calls used unauthenticated public web access on `2026-12-19`. Pages whose browse output was truncated or returned header-only (`assistant.threads.setSuggestedPrompts`, `receiving-and-responding`, `channels`, `component-reference`, `events-api`, `read_users`) were cross-checked with exact targeted search snippets and labeled in the Sources Table.
   - No Discord, Slack, or Lark developer-portal screens, private enterprise docs, or live API requests were accessed.
   - Terms-of-service and redistribution rules for any *future* official adapter integration (e.g., Slack API data-retention/no-broad-indexing rules noted in *Building agents for multiplayer*, Discord Developer Policy for Privileged Intents) require separate legal/compliance review prior to building connectors.
5. **Follow-up questions for Theseus design synthesis:**
   - Should Theseus treat *every* room as supporting switchable `flat | topic_first` message mode (Lark pattern) or keep distinct room types (`chat`, `forum`, `agent_session` — Discord + Slack Code pattern)?
   - Should internal agent-to-agent dispatch use Discord-style `seq` replay logs persisted in SQLite, plus Slack-style 4-state session leases (`processing`/`active`/`suspended`/`closed`)?
   - Which minimal card/block subset is enough for backend harness adapters (e.g., `plan`, `task_update`, `collapsible_trace`, `approval_actions`, `feedback`, `form`), keeping frontend rendering strictly gated behind owner authorization?

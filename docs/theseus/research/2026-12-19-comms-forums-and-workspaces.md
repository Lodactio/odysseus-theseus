# Communication Architecture Research: Forums, Object-Bound Workspaces, and Real-Time / Durable Messaging Infrastructure

- **Date:** `2026-12-19`
- **Theseus baseline:** `efeee73bca4eef0f0250f584bcd2d87836261401` on `dev` (license: **AGPL-3.0**, verified in [LICENSE](file:///home/antigravity/Lodactio/odysseus-theseus/LICENSE); stack: Python / FastAPI / SQLAlchemy / SQLite WAL + vanilla ES-module JS; local-first / self-hosted)
- **Status:** research only — no application code, dependencies, UI, or decisions modified
- **Scope note:** Evaluates communication as a foundational workspace primitive serving humans, autonomous agents, and collaborative multi-agent workflows — not assuming a linear 1:1 user–assistant chat loop is the right foundation.
- **Evidence discipline:** Claims are tagged where relevant as **verified source fact** (inspected directly at pinned SHA), **documented behavior** (upstream docs/README), **inference** (architectural reasoning for Theseus), or **unknown** (not verified at runtime). No claim here constitutes legal advice or a legal compliance determination; license compatibility flags require legal review before code reuse.

## Sources & Licensing Table

All repositories were inspected on `2026-12-19` via shallow blobless git clones in `/tmp/comms-research/forums-infra/` (cleaned up after inspection) and/or `gh api`. Root license texts were read directly rather than trusting GitHub SPDX metadata alone.

| Component / Repo | Pinned SHA / Doc URL (`2026-12-19`) | Verified Root License & Carve-Outs | Primary Stack | Code Portability vs Theseus (`AGPL-3.0`) |
| --- | --- | --- | --- | --- |
| [`discourse/discourse`](https://github.com/discourse/discourse) (includes `plugins/chat` and `plugins/discourse-ai`) | `caa0adc8fb0db8c22c22dd734e8ba3c5aab7ea06` (committed `2026-12-19T12:52:17Z`) | **GPL-2.0-or-later** (`LICENSE.txt` is GPLv2; `README.md` states *"GNU General Public License Version 2.0 (or later)"*; no separate `LICENSE` inside `plugins/chat` or `plugins/discourse-ai`). CLA required for upstream contributions. | Ruby on Rails, Ember.js, PostgreSQL (incl. pgvector for AI embeddings), Redis, Sidekiq | **Flag for legal review** if copying code (GPL-2.0+ is generally upgrade-compatible with GPL-3.0/AGPL-3.0 only under FSF §13 compatibility terms; Ruby vs Python makes direct copying impractical anyway). **Design inspiration / protocol integration.** |
| [`discourse/message_bus`](https://github.com/discourse/message_bus) | `97055fb0807e03d34ca09716b267d2303966547c` (committed `2026-11-19T16:22:50Z`) | **MIT** (`LICENSE`, © 2012 Sam Saffron). No commercial carve-outs observed. | Ruby gem (Rack middleware) + Redis / PostgreSQL / memory backends + vanilla JS client | Permissive; compatible for porting algorithms/wire design into Python/FastAPI (with MIT notice if porting code). |
| [`discourse/discourse-ai`](https://github.com/discourse/discourse-ai) | `05f827644cb6841a3a8e086383f94ca77457f726` (committed `2026-08-27T22:44:10Z`) | Standalone repo now contains only `README.md` redirecting to `discourse/discourse/tree/main/plugins/discourse-ai` (`license: null` on GitHub metadata). Governed by `discourse/discourse` (**GPL-2.0-or-later**). | Ruby / Rails plugin inside Discourse core | Same as `discourse/discourse` (**design inspiration / external API bot integration**). |
| [`nextcloud/spreed`](https://github.com/nextcloud/spreed) (Nextcloud Talk) | `f91c22241c9ac029def66943c54c8b1f0e504bc5` (committed `2026-12-19T14:38:38Z`) | **AGPL-3.0-or-later** (`COPYING` is AGPL-3.0; inspected PHP SPDX headers say `AGPL-3.0-or-later`). `LICENSES/` includes third-party/reference texts: `LicenseRef-NextcloudTrademarks.txt` (trademark restrictions), `LicenseRef-Discord.txt`, `LicenseRef-Mattermost.txt`, `LicenseRef-RocketChat.txt`, `LicenseRef-Nasa.txt`, `CC-BY-4.0`, `CC-BY-SA-4.0`, `MIT`, `Apache-2.0`. | PHP (Nextcloud app), Vue/JS, SQL (reuses Nextcloud `comments` table) | Same copyleft family (`AGPL-3.0`), though PHP→Python stack mismatch and Nextcloud trademarks carve-out mean **design inspiration / webhook adapter** is much cleaner than copying. |
| [`strukturag/nextcloud-spreed-signaling`](https://github.com/strukturag/nextcloud-spreed-signaling) (HPB) | `58137e1081424058c6aed988f43a102823dbba78` (committed `2026-12-17T21:05:01Z`) | **AGPL-3.0-or-later** (`LICENSE` is AGPL-3.0; inspected Go headers state `GNU AGPL version 3 or any later version`). | Go (`>= 1.26`), WebSocket/COMET, NATS pub/sub, optional etcd/Janus | Compatible copyleft license (`AGPL-3.0+`), usable as external sidecar/protocol reference, though tailored to Talk + WebRTC signaling. |
| [`centrifugal/centrifugo`](https://github.com/centrifugal/centrifugo) | `40919784e7163e5ec767b1e8fc49ad035f7bce9f` (committed `2026-12-15T19:09:23Z`) | **Apache-2.0** (`LICENSE`). **Commercial carve-out (`Centrifugo PRO`)**: OSS `internal/apiproto/api.proto` explicitly marks numerous RPCs/features as *"Centrifugo PRO only"* (see §3.3). Commercial pricing is sales-quoted (sandbox mode available for dev). | Go (`centrifuge v0.40.2`), HTTP/gRPC API, WS/SSE/HTTP-stream/gRPC transports; brokers: `memory`, `redis`, `nats`, `postgres` (no SQLite broker) | **Apache-2.0** core is compatible with AGPL-3.0 (flag patent/NOTICE review per standard practice). Best evaluated as an **external sidecar binary**, not a copied codebase. Avoid depending on PRO-only RPCs. |
| [`nats-io/nats-server`](https://github.com/nats-io/nats-server) | `99d56b4888e14d33fa42bae3cf9cc3e81607291f` (committed `2026-12-18T16:58:15Z`) | **Apache-2.0** (`LICENSE`). No commercial/PRO carve-outs in inspected root files. | Go single binary; embedded JetStream storage (`FileStorage` / `MemoryStorage`) | **Apache-2.0** compatible. Strong candidate for **external sidecar / optional multi-process backend**. |
| [`nats-io/nats.py`](https://github.com/nats-io/nats.py) | `f4f7c3766e25f42eb27f49a3d51c02adb1a930ac` (committed `2026-12-09T10:54:39Z`) | **Apache-2.0** (`LICENSE`). | Python (`asyncio` workspace: `nats`, `nats-server`, `nats-core`, `nats-jetstream`, `nats-key-value`, `nats-service`) | **Apache-2.0** compatible. **Adopt as optional dependency** if/when NATS sidecar is introduced. |
| [`livekit/livekit`](https://github.com/livekit/livekit) | `9402e1078037607177820cb7e824cb3ef3bf07c3` (committed `2026-12-18T19:11:45Z`) | **Apache-2.0** (`LICENSE` + `NOTICE`, © 2023 LiveKit, Inc.). Hosted LiveKit Cloud / Inference are separate commercial services. | Go WebRTC SFU (Pion), JWT auth, Redis (for multi-node), SIP, Agent Dispatch | **Apache-2.0** compatible. **Sidecar only** if/when real-time voice/video/multimodal rooms are needed; out of scope for durable text/event bus. |
| [`flarum/framework`](https://github.com/flarum/framework) (+ [`flarum/flarum`](https://github.com/flarum/flarum) skeleton) | `be84a4ea4792a8705e261ca15c625da9eb5271b2` (committed `2026-12-18T10:34:23Z`) | **MIT** (verified in `flarum/flarum/LICENSE`; note root `LICENSE` returned HTTP 404 in `flarum/framework` itself, README links to skeleton repo). | PHP + Mithril JS | Permissive MIT; **no distinct primitive** beyond Discourse (brief check only). |
| [`LemmyNet/lemmy`](https://github.com/LemmyNet/lemmy) | `998ee1426b70c600433b129f909ad9ccccd65d82` (committed `2026-12-18T17:12:56Z`) | **AGPL-3.0** (`LICENSE`). | Rust (`crates/apub`, Diesel, PostgreSQL) | Same copyleft family (`AGPL-3.0`). **Design inspiration only** for W3C ActivityPub actor-mailbox federation if public cross-instance forums are ever needed. |
| Centrifugo Docs (history/recovery) | https://centrifugal.dev/docs/server/history_and_recovery (retrieved via search `2026-12-19`) | Documentation reference | — | Design semantics reference (epoch/offset recovery, `force_positioning`). |

> **Baseline grounding (verified in Theseus `efeee73bca4eef0f0250f584bcd2d87836261401`):**
> - SQLite already runs in **WAL mode** with `PRAGMA busy_timeout=30000` (`core/database.py:168-173`).
> - Streaming push is currently **ad-hoc per route** via FastAPI `StreamingResponse(..., media_type="text/event-stream")` (`routes/chat_routes.py`, `routes/research/research_routes.py`, `routes/model_routes.py`, `routes/shell_routes.py`, `routes/editor_agent_routes.py`, `routes/email/email_routes.py`).
> - `src/agent_runs.py:91-125,195-210` already implements an **in-memory** per-session replay ring buffer (`deque(maxlen=buffer_max)` with monotonic `next_seq` / `first_seq`, `X-Odysseus-Replay-Lossy: 1` lossy detection, and `_EVICT_GRACE_S = 180`), exposed at `GET /api/chat/resume/{session_id}?since=N` (`routes/chat_routes.py:5360-5388`).
> - `routes/editor_agent_routes.py:1379-1415,1593-1610` maintains a **separate in-memory** `(owner, session)` subscriber queue list + backlog list (explicitly avoiding a single shared queue because overlapping `EventSource` reconnects would drop commands).
> - No `redis`, `nats`, or `centrifugo` dependency appears in `requirements.txt`.

---

## Executive Summary

1. **Separate *ephemeral/high-frequency collaboration* from *durable structured knowledge* — and build an explicit promotion bridge.** Discourse's hardest-won architectural insight is refusing to force live chat and long-form async deliberation into one timeline. `Chat::Channel` / `Chat::Thread` handle fast exchanges, while `Topic` / `Post` handle curated, searchable, wiki-editable, summary-bearing artifacts — with a background `Chat::ChannelArchiveService` promoting finished chat windows into a durable forum topic (`plugins/chat/app/jobs/regular/chat/channel_archive.rb`). For Theseus, this maps directly to **short-lived multi-agent scratchpads/channels vs. durable workspace Topics/Decisions/Artifacts**.
2. **Bind conversations to workspace objects as a first-class schema primitive, not an ad-hoc UI feature.** Nextcloud Talk (`spreed/lib/Room.php:34-52`) attaches rooms to arbitrary domain entities via `(object_type, object_id)` — files, calendar events, emails, teams, Matrix rooms, notes-to-self, and even **breakout rooms** (`object_type='room', object_id=parent_token`). That single pair eliminates bespoke per-app comment tables and lets Theseus attach human+agent threads uniformly to Notes, Documents, Calendar events, Emails, and Tasks.
3. **Never deliver silent gaps on reconnect; steal the `(epoch, offset)` + `recovered` contract.** Both MessageBus (`global_id`/`backlog_id` sorted-set or table catch-up) and Centrifugo (`StreamPosition{offset, epoch}` + `recovered: true|false` + `force_positioning` disconnect `3010`) converge on the same reliability contract: **either prove gap-free replay from the cursor, or explicitly signal unrecoverable loss so the client reloads authoritative state from the database.** Theseus already half-built this for single-session runs (`X-Odysseus-Replay-Lossy: 1` in `routes/chat_routes.py:5381-5382`); it just needs to be lifted into a **unified, durable SQLite WAL event table** instead of two separate in-memory dicts.
4. **Apply dual-layer access control and audience isolation to AI participants from day one.** Discourse AI's `BotContext` separates `:guardian` (who triggered the bot) from `:forum_read_guardian` (what the bot may read), explicitly enforces `whisper_reply` audience rules on versioned collaborative Artifacts (optimistic CAS via `base_version` → `409 Conflict`), and caps recursive multi-agent calls with `MAX_SUBAGENT_DEPTH = 2`, explicit `subagent_ids` allowlists, and inherited `work_budget.child(limit: effective_budget)`. Nextcloud Talk adds **HMAC-SHA256 signed bot webhooks**, **silent sends** (post without notifying), and **client-generated `referenceId` idempotency**.
5. **Recommended infrastructure sequencing for local-first Theseus (avoid premature daemons):**
   - **Phase 1 (Zero new daemons — Build in FastAPI + existing SQLite WAL):** Unify `src/agent_runs.py` and `routes/editor_agent_routes.py` onto a single **transactional SQLite WAL event log** (inspired by Centrifugo's `pgstreambroker` outbox pattern + MessageBus's dual cursor model) with a per-user/per-room **SSE endpoint** (`Last-Event-ID` + `(epoch, seq)` + `lossy` reset signal). This preserves Theseus's single-process local-first simplicity and survives restarts.
   - **Phase 2 (Optional sidecar when multi-worker / inter-process agent execution matters — NATS/JetStream):** Prefer **NATS + JetStream** (`Apache-2.0`, single tiny Go binary + official `nats.py`) over Centrifugo as the *first* optional sidecar if Theseus needs durable inter-agent work queues (`WorkQueuePolicy`, `AckWait`, `MaxDeliver`), deterministic KV state with CAS, or cross-process pub/sub — note even Nextcloud's Go HPB (`nextcloud-spreed-signaling`) chose NATS internally for room/user fan-out.
   - **Phase 3 (Only if high-concurrency browser fan-out exceeds FastAPI/SSE — Centrifugo OSS):** Introduce **Centrifugo OSS** (`Apache-2.0`, skipping all PRO-only RPCs) only when horizontal browser WebSocket fan-out justifies a dedicated edge push tier (and note Centrifugo has **no SQLite broker**, so it pairs with Postgres/Redis/NATS, not default single-node SQLite).
   - **Separate plane (Voice/Video only — LiveKit):** Keep LiveKit (`Apache-2.0`) strictly orthogonal as an optional WebRTC media plane if real-time voice/multimodal rooms are ever added.

---

## 3. Deep Dives

### 3.1 Discourse + MessageBus + Discourse AI

#### User-facing functionality
- **Structured async topology:** Hierarchical **Categories** (with permission groups and optional tag constraints) → cross-cutting **Tags** → **Topics** (including `regular`, `private_message`, and `banner` archetypes, `app/models/topic.rb:348,397,467`) → linear numbered **Posts** (`post_number`, optional `reply_to_post_number`, `post_type` enum covering `regular: 1`, `moderator_action: 2`, `small_action: 3`, `whisper: 4`, `app/models/post.rb:198-200`). Recent core also includes `nested_topics` for optional pinned/nested views (`app/models/nested_topic.rb:1-38`).
- **Collaborative editing & curation:** Posts support `wiki` mode (`wiki: boolean`, `app/models/post.rb:1581`), revision history (`post_revisions`, `version`, `public_version`, `last_version_at`, `app/models/post.rb:54-55,1555-1579`), polymorphic **Bookmarks** (covering both topics/posts and `Chat::Message`, `plugins/chat/app/models/chat/message.rb:52-59`), and persisted AI summaries (`AiSummary` with `source_sha` staleness detection, `plugins/discourse-ai/lib/summarization/fold_content.rb:29-65`). *Note:* Solved/accepted-answer plugin behavior exists in the Discourse ecosystem; not audited in this core slice (**unknown / unverified** at line level).
- **Attention & notification levels:** Explicit per-user level enum (`lib/notification_levels.rb:10-25`, `app/models/topic_user.rb:30-50`):
  - Category levels include `watching_first_post: 4` (notify only on new topic creation, not every reply — *great pattern for agent triage!*).
  - Topic levels: `muted: 0`, `regular`/`normal: 1`, `tracking: 2` (show unread count), `watching: 3` (notify on every post).
  - `TopicUser` also tracks `notifications_reason_id` (why a user is at that level: `created_topic`, `auto_watch_category`, `auto_track_tag`, `user_changed`, etc.), preventing auto-rules from overriding explicit user mutes/choices (`app/models/topic_user.rb:52-71`).
- **Trust levels (staged permissions):** `TrustLevel.levels` enum `0..4` (`:newuser`, `:basic`, `:member`, `:regular`, `:leader`, `lib/trust_level.rb:13-23`) with manual lock and group-granted floors (`lib/trust_level.rb:33-49`).
- **Discourse Chat vs Forum Topics boundary:** Live chat lives in `plugins/chat/` with `Chat::Channel` bound to either `Category` (public) or `DirectMessage` (`plugins/chat/app/models/chat/channel.rb:84-94`). Threads (`Chat::Thread`) are only surfaced when `force || channel.threading_enabled` (`plugins/chat/app/models/chat/thread.rb:70-72`), keeping replies inline otherwise. Chat memberships have a simpler 3-tier notification enum (`never: 0`, `mention: 1`, `always: 2`, `plugins/chat/app/models/chat/user_chat_channel_membership.rb:8`) plus `muted_until` expiry. Ephemeral chat channels can be promoted/archived into a Forum Topic via `Jobs::Chat::ChannelArchive` / `ChannelArchiveService` guarded by a 20-minute `DistributedMutex` (`plugins/chat/app/jobs/regular/chat/channel_archive.rb:19-36`).
- **Discourse AI (now in core at `plugins/discourse-ai/`):** Provides configurable agents/personas, summarization (`FoldContent` with `source_sha` invalidation and locale matching), semantic search/related topics, external bot integration over MessageBus, progressive tool loading (`AdminAssistant::TOOL_GROUPS` loaded on demand via `load_admin_tools`), invalid prompt-turn recovery, workflow-level LLM token/cost attribution, and **versioned collaborative HTML/CSS/JS Artifacts** embedded via `[ai-artifact id="42" version="1"]` shortcodes (`plugins/discourse-ai/README.md`).

#### Underlying engineering (source-anchored)
- **Data model & message identity:**
  - Forum posts have globally unique `id` plus topic-local monotonic `post_number` with unique index `(topic_id, post_number)` (`app/models/post.rb:1612`), plus `reply_to_post_number` index (`app/models/post.rb:1613`). Baked HTML is cached with `baked_version` for re-rendering migrations.
  - MessageBus messages carry **two monotonic integer IDs**: `global_id` (across all channels) and `message_id` (per-channel `backlog_id`), encoded on the wire as `global_id|message_id|channel_escaped|data` (`message_bus/lib/message_bus/message.rb:30-36`).
- **Ordering, concurrency & conflict resolution:**
  - In MessageBus Redis backend, `LUA_PUBLISH` executes atomically: increments `__mb_global_id_n` and `__mb_backlog_id_n_<channel>`, inserts into sorted sets via `ZADD` (scored by ID), sets `EXPIRE`, publishes to `_message_bus_<db>`, and trims via `ZREMRANGEBYSCORE` when `id % clear_every == 0` (`message_bus/lib/message_bus/backends/redis.rb:95-132`).
  - Default bounds: `max_backlog_size = 1000` per channel, `max_global_backlog_size = 2000`, `max_backlog_age = 604_800` (7 days), `max_in_memory_publish_backlog = 1000` for read-only failover buffering (`redis.rb:49-65`). Note documented caveat: `max_backlog_age` resets on publish, so either nothing expires while active or the entire backlog expires after 7 quiet days (`redis.rb:27-31`).
  - **Gap detection:** `process_global_backlog` checks `highest_id + 1 == old.global_id` and raises `BackLogOutOfOrder` on sequence holes (`redis.rb:388-400`).
  - Discourse AI Artifacts use **optimistic concurrency**: `POST /discourse-ai/artifacts/:id/versions.json` requires `base_version`; stale writes return `409 Conflict`, instructing the caller (human or bot) to fetch latest, reapply, and retry (`plugins/discourse-ai/README.md`).
- **Real-time transport & resumable catch-up:**
  - MessageBus supports long-polling and polling HTTP middleware (`message_bus/lib/message_bus/rack/middleware.rb:5-63`), **releasing the DB connection before holding open the HTTP connection** (`close_db_connection!`, `middleware.rb:105`).
  - Three pluggable backends: **Redis** (ZSET + PUB/SUB), **Postgres** (`message_bus(id bigserial, channel, value, added_at)` + `LISTEN`/`NOTIFY` with `wait_for_notify(10)`, `message_bus/lib/message_bus/backends/postgres.rb:176-194,227-229` — *note* Postgres backend omits per-channel IDs and uses global `bigserial`), and **Memory** (used in Discourse when `GlobalSetting.skip_redis?`, `config/initializers/004-message_bus.rb:3-6`).
  - External AI bots subscribe to MessageBus notification channels (`/chat/notification-alert/<bot_user_id>`) with their own cursor, poll/fetch full messages via REST, verify access via `GET /discourse-ai/ai-bot/check-access.json?username=<author>`, and optionally report online status (`Discourse-Present: true`) and typing presence (`POST /presence/update`) (`plugins/discourse-ai/README.md`).
- **Storage & indexing:**
  - PostgreSQL relational tables; partial covering index `idx_posts_search_covering (id) WHERE (deleted_at IS NULL AND NOT hidden)` (`app/models/post.rb:1599`).
  - Vector embeddings live in dedicated non-ActiveRecord tables (`ai_topics_embeddings`, `ai_posts_embeddings`, `ai_document_fragments_embeddings`, `ai_inferred_concepts_embeddings`) mapped by target class (`plugins/discourse-ai/lib/embeddings/schema.rb:11-41`).
- **ACL / permission model:**
  - Centralized `Guardian` checks (`can_see_topic?` handles admin override, deleted visibility, PM `all_allowed_users`, shared drafts; `can_see_whispers?` checks `@user.whisperer?`, `lib/guardian/topic_guardian.rb:38-40,254-263`).
  - MessageBus enforces ACLs *at publish and dispatch time*: Discourse wires `user_id_lookup`, `group_ids_lookup` (including pseudogroups `logged_in_users`, `everyone`, `anonymous_users`), `is_admin_lookup`, and `site_id_lookup` (`config/initializers/004-message_bus.rb:8-117`); `ConnectionManager#notify_clients` checks `client.allowed?(msg)` before writing (`message_bus/lib/message_bus/connection_manager.rb:30-36`). Posts skip publishing entirely if `opts[:user_ids] == [] && opts[:group_ids] == []` (`app/models/post.rb:300`).
  - AI bots enforce dual guardians (`:guardian` and `:forum_read_guardian` in `BotContext`, `plugins/discourse-ai/lib/agents/bot_context.rb:30-31`) plus `whisper_reply` audience scoping (`bot.rb:662`).
  - Artifact authoring separates **API key scope** (`ai:author_artifacts`) from **group membership** (`ai_artifact_authoring_allowed_groups`) and **post edit rights**; removing a bot from the group revokes authoring immediately (`plugins/discourse-ai/README.md`).
- **Fan-out, backpressure & resource efficiency:**
  - Queue-time shedding: if HTTP request queue time exceeds `GlobalSetting.reject_message_bus_queue_seconds`, Discourse returns `429` with jittered `Retry-After` (`30 + rand * 120` s) (`config/initializers/004-message_bus.rb:20-24,122-124`).
  - `SubagentRunner` enforces hard resource caps: `MAX_SUBAGENT_DEPTH = 2`, `MAX_PROMPT_LENGTH = 20_000`, `parent_record.subagent_ids.include?(@child_id)`, `user.in_any_groups?(child_record.allowed_group_ids)`, remaining completion count, and child token budget `[child_budget, remaining_tokens].min` via `work_budget.child(limit: effective_budget)` (`plugins/discourse-ai/lib/agents/subagent_runner.rb:6-7,80-118`).
  - `FoldContent` lazily instantiates the LLM bot (`@bot ||= @build_bot.call`) so reading persisted summaries incurs zero model/agent loading cost (`plugins/discourse-ai/lib/summarization/fold_content.rb:10-21`).

#### Multi-agent & autonomous workflow evaluation
- **(a) Agent coordination:** **Strong.** Structured topics/posts + explicit `subagent_ids` allowlist + `whisper` staff/agent side-channel + `watching_first_post` triage subscription + external bot MessageBus cursors map cleanly to supervisor/worker/reviewer workflows without spamming shared channels.
- **(b) Context isolation:** **Very strong.** Categories, PMs, whispers (`post_type = 4`), dual guardians (`guardian` vs `forum_read_guardian`), `history_snapshot` vs `parent_history_snapshot` in `BotContext`, and artifact audience rules (*"asking from a whisper does not make a revision to a regular post's artifact private"*) prevent accidental cross-audience context leakage.
- **(c) Asynchronous execution:** **Strong.** Topics are inherently async, durable, and decoupled from live sockets. `ChannelArchive` + `AiSummary` + `FoldContent` run out-of-band. MessageBus gives agents resumable cursors without requiring persistent WebSockets.
- **(d) Information sharing:** **Best-in-class for curated knowledge.** Wiki posts, numbered citations (`post_number`), versioned AI Artifacts, polymorphic bookmarks, and embedding tables spanning topics, posts, document fragments, and inferred concepts turn conversations into a searchable knowledge graph.
- **(e) Deterministic state management:** **Moderate-to-Strong.** Dual monotonic MessageBus IDs, `BackLogOutOfOrder` detection, `base_version` `409` CAS on artifacts, and `source_sha` summary invalidation are deterministic. However, Discourse's full Rails stack relies on eventual Sidekiq jobs and Redis/Postgres dual systems rather than a single ACID log.
- **(f) Resource efficiency:** **Mixed.** The *patterns* (lazy bot loading, `429` jittered backpressure, `close_db_connection!`, progressive tool loading, child token budgets) are highly efficient. The *runtime* (Rails + Postgres + Redis + Sidekiq) is heavy for a local-first single-user/small-team workspace.

#### Licensing, dependencies & adopt-vs-build assessment
- **Discourse core / Chat / Discourse AI:** **Design inspiration only** (plus optional *external bot adapter* if a user wants to connect Theseus to an existing Discourse server). Do **not** embed Rails/Postgres/Redis or copy Ruby code (GPL-2.0-or-later → AGPL-3.0 compatibility would require legal review anyway).
- **MessageBus (`MIT`):** **Port algorithm/schema** into Python/FastAPI + SQLite WAL (dual monotonic ID or `(epoch, seq)` table + per-user/group ACL filtering + `close_db` before holding SSE stream + `429` jittered backpressure).

---

### 3.2 Nextcloud Talk (`nextcloud/spreed`) + Signaling (`nextcloud-spreed-signaling`)

#### User-facing functionality
- **Conversation types (`spreed/lib/Room.php:26-32`, `docs/constants.md:5-11`):**
  - `1`: One-to-one
  - `2`: Group
  - `3`: Public
  - `4`: Changelog (system announcements)
  - `5`: Former one-to-one (when a participant is deleted — preserves transcript cleanly)
  - `6`: Note-to-self (personal scratchpad/inbox!)
- **Object-bound workspace conversations (`spreed/lib/Room.php:34-52`, `docs/constants.md:13-28`):** Every room may carry an `(object_type, object_id)` binding to another workspace entity: `file` (file ID), `event` (calendar `start#end` timestamp), `emails`, `team` (formerly Circles), `room` (**breakout room** pointing to parent room token!), `extended_conversation` (forked/upgraded from another room, e.g., adding a 3rd person to a 1:1), `external_call`, `classified` / `classified_persist` (retention-managed ephemeral rooms a moderator can explicitly "keep" by changing object type!), `share:password` (verification), `matrix` (mirrored Matrix room), `sample`, `note_to_self`.
- **Lobby & Breakout Rooms:**
  - Webinar lobby (`0`: no lobby, `1`: lobby for non-moderators) gates non-moderators with HTTP `412 Precondition Failed` (`docs/chat.md:107,176`; `lib/Middleware/Attribute/RequireModeratorOrNoLobby.php`).
  - Breakout rooms (`lib/Model/BreakoutRoom.php:11-26`, `docs/breakout-rooms.md:1-90`): `1–20` sub-rooms bound via `object_type = 'room'`, `object_id = parent_token`, with `automatic`, `manual` (`attendeeMap`), or `free` assignment modes, moderator inheritance, `started`/`stopped` lobby toggle, and `assistance_requested` status flag.
- **Chat ergonomics & rich objects:** Supports Markdown, reply quoting (`inReplyTo` / `replyTo`), **threads** (`threadId`, `threadTitle`), reactions, polls, `silent` send (suppresses notifications even on `@mentions`, `docs/chat.md:70,211`), client-supplied SHA-256 `referenceId` for deduplication/correlation (`docs/chat.md:168,199`), and **Rich Object sharing** (`POST /chat/{token}/share`, `docs/chat.md:153-186`) reusing Nextcloud's `RichObjectStrings` definitions (files, decks, notes, calendar events).
- **Bots & bridges:**
  - CLI-installed webhook bots (`./occ talk:bot:install`, restricted from UI for security, `docs/bots.md:7-13`) receiving **Activity Streams 2.0** JSON payloads (`Create` Note, `Like` reaction added in Talk 21+) signed with **HMAC-SHA256** (`X-Nextcloud-Talk-Random` + `X-Nextcloud-Talk-Signature`, `docs/bots.md:16-43,90-120`).
  - **Matterbridge** integration runs the external `42wim/matterbridge` binary (~120 MB separate app) per conversation (`docs/matterbridge.md:1-19`). Upstream explicitly documents internal-host **SSRF as an accepted risk** because the external binary performs its own DNS resolution/connections.
  - Native **Matrix bridge/mirroring** (`OBJECT_TYPE_MATRIX`, `lib/Controller/MatrixRoomController.php`, `docs/matrix.md`) and **Talk federation v1** (`HAS_FEDERATION_TALKv1`) are also present in-tree.

#### Underlying engineering (source-anchored)
- **Data model & reuse:** Nextcloud Talk **stores chat messages in Nextcloud's shared `comments` table** (`object_type='chat'`, `object_id=room.id`), extending it with Talk-specific parsing, reactions, and expiration queries (`lib/Chat/CommentsManager.php:63-90`). Shared objects can expire via `expire_date` (`ExpireObjectRooms`, `ExpireChatMessages` background jobs).
- **Read markers & ordering:** Messages have integer IDs per room/global comments sequence. Long-poll endpoint `GET /chat/{token}` supports `lookIntoFuture=1` (wait up to 30 s default / 60 s max), `limit` (100 default / 200 max), `lastKnownMessageId`, `includeLastKnown`, `setReadMarker`, `markNotificationsAsRead`, and `noStatusUpdate` (`docs/chat.md:20-28`). Responses return:
  - `X-Chat-Last-Given`: pagination cursor for next request.
  - `X-Chat-Last-Common-Read`: watermark of the last message read by *all* participants with public read privacy (explicitly passed back via `lastCommonReadId` because HTTP `304` strips custom headers! `docs/chat.md:23,41-42`).
- **Dual transport architecture (PHP polling fallback vs Go HPB):**
  - **Internal signaling (default / fallback):** PHP backend serves long-polling (`lookIntoFuture=1`) and database-backed signaling messages (`BackgroundJob/ExpireSignalingMessage.php`). Works with zero extra binaries, degrades poorly at high concurrency because PHP workers block on waits.
  - **High-Performance Backend (`nextcloud-spreed-signaling`):** Standalone Go binary speaking **WebSocket (preferred) or COMET long-polling** to clients (`docs/standalone-signaling-api-v1.md:10-15`). Authenticates backend↔signaling calls bidirectionally using **HMAC-SHA256** headers: `Spreed-Signaling-Random` (≥32 bytes) + `Spreed-Signaling-Checksum` (`docs/standalone-signaling-api-v1.md:96-100`).
  - **Internal fan-out uses NATS:** `async/events/async_events_nats.go:36-62` maps signaling events directly onto NATS subjects: `backend.room.<roomId>[|<backendId>]`, `room.<roomId>[|<backendId>]`, `user.<userId>[|<backendId>]`, and `session.<publicSessionId>`, allowing horizontally scaled Go signaling instances to share rooms without PHP polling.
- **ACL / permission model:** Room listability (`LISTABLE_NONE`, `LISTABLE_USERS`, `LISTABLE_ALL`), read-only state (`READ_WRITE`, `READ_ONLY`), `start_call` / `mention_permissions` (`EVERYONE` vs `MODERATORS`), participant types (`Owner`, `Moderator`, etc.), and lobby `412` middleware (`lib/Room.php:64-93`, `docs/constants.md:29-59,108-110`).

#### Multi-agent & autonomous workflow evaluation
- **(a) Agent coordination:** **Strong for workspace-native orchestration.** `object_type='room'` breakout rooms with `automatic`/`manual`/`free` modes and `assistance_requested` flags map directly to **spawning temporary parallel worker sub-rooms** from a coordinator room and signaling when an agent needs human escalation.
- **(b) Context isolation:** **Very strong.** Object-bound rooms scope context to a single File, Document, Calendar Event, Email thread, or Task. `classified` vs `classified_persist` models ephemeral scratchpad rooms that auto-expire unless a human/moderator promotes them. Lobby (`412`) cleanly gates agents/guests until approved.
- **(c) Asynchronous execution:** **Moderate.** `silent` send + `referenceId` idempotency + HMAC Activity Streams 2.0 webhooks make bot integration clean and retry-safe. However, webhook push assumes reachable HTTP endpoints and retries/DLQ are left to external bot workers.
- **(d) Information sharing:** **Very strong for workspace objects.** Reusing rich-object references (`objectType`, `objectId`, `metaData`) and a single `comments` / messages store lets chat, comments, and shared artifacts cross-link cleanly without duplicating attachments.
- **(e) Deterministic state management:** **Moderate.** Integer IDs + `X-Chat-Last-Given` + `referenceId` deduplication work well for ordered chat history, and `X-Chat-Last-Common-Read` gives an exact quorum read watermark. Signaling events over core NATS are ephemeral (not JetStream-persisted).
- **(f) Resource efficiency:** **Split.** PHP long-polling is inefficient for idle rooms; the Go HPB + NATS pattern is lean and scales well, but adds a separate Go binary + NATS (and optional Janus SFU for media).

#### Licensing, dependencies & adopt-vs-build assessment
- **Nextcloud Talk (`AGPL-3.0-or-later`, trademark carve-out):** **Design inspiration only** (port the `(object_type, object_id)` binding, `classified`/`classified_persist` auto-expiry-vs-keep lifecycle, `note_to_self`, `extended_conversation` lineage, `silent` send, `referenceId`, `X-Chat-Last-Common-Read`, breakout-room parent link, and HMAC-SHA256 webhook signing headers). Optionally **integrate via webhook adapter** if a user already runs Nextcloud Talk.
- **Matterbridge:** **Reject as bundled core dependency** (120 MB binary + documented internal-SSRF accepted risk conflicts with Theseus's local-first security posture; at most an optional external user-run bridge).
- **Nextcloud Spreed Signaling (`AGPL-3.0-or-later`):** **Design inspiration only** — specifically, its clean separation of *stateful app server* + *Go real-time fan-out over NATS subjects* + *HMAC-signed control webhooks*. Do not adopt the binary itself (it is WebRTC/Talk-specific).

---

### 3.3 Centrifugo (`centrifugal/centrifugo`)

#### Developer / operator surface
- Single Go binary acting as a **language-agnostic real-time edge server** sitting alongside FastAPI.
- **Dual client models:**
  1. **Bidirectional** (WebSocket, HTTP-streaming, WebTransport) via official client SDKs with automatic subscribe/presence/history recovery.
  2. **Unidirectional** (SSE `internal/unisse/handler.go`, WS, HTTP-streaming, gRPC) requiring zero SDK — standard `EventSource` works (`README.md`, `internal/unisse/handler.go:33-90`).
- **Backend control plane:** Shared HTTP & gRPC API schema (`internal/apiproto/api.proto:7-51`): `Publish`, `Broadcast`, `Subscribe`, `Unsubscribe`, `Disconnect`, `Presence`, `PresenceStats`, `History`, `HistoryRemove`, `Channels`, `Info`, `RPC`, `Refresh`, `Map*`, `SharedPollPublish`, and `Batch`.
- **Auth & proxy model:** JWT connection/subscription tokens **or** HTTP/gRPC backend proxy callbacks (`internal/proxy/connect_http.go:11-55`, plus subscribe/publish/RPC proxies) that delegate auth decisions directly to FastAPI.
- **Observability:** Prometheus metrics + Grafana dashboard + OpenTelemetry gRPC tracing (`go.mod`, `README.md`).

#### Underlying engineering (source-anchored)
- **Stream recovery & `(epoch, offset)` contract:**
  - Every publication in a history-enabled channel receives a monotonic `uint64 offset` paired with a stream `epoch` string (`internal/apiproto/api.proto:344-349,638-644`).
  - On reconnect, client sends `StreamPosition{offset, epoch}`. Centrifugo checks **both** same `epoch` and complete coverage in history (`history_size` / `history_ttl`). **Invariant:** *"Centrifugo never delivers a partial recovery"* — if continuity cannot be proven, it returns `recovered: false` so the client reloads authoritative state from the app DB (documented at `centrifugal.dev/docs/server/history_and_recovery`).
  - **`force_positioning`:** Periodically checks connected clients' offsets against stream top to catch silent pub/sub drops, disconnecting stale clients with code `3010` (*insufficient state*) so they reconnect and recover.
  - **Idempotent publishing:** `PublishRequest` and `BroadcastRequest` accept `version` + `version_epoch`; publications with `version <= seen` in the same epoch are deduplicated (`internal/apiproto/api.proto:327-332,377-382`).
  - `HistoryRemove` clears buffered publications while **preserving top stream position** so live clients are not falsely disconnected (`api.proto:693-699`).
  - **Unidirectional caveat:** Standard `EventSource`/unidirectional transports cannot drive bidirectional auto-recovery natively without passing position via query/POST `cf_connect` (`unisse/handler.go:33-65`); docs recommend `cache` recovery mode (`auto_cache_recover`) for latest-state snapshots on unidirectional streams.
- **Pluggable engines & brokers (`internal/app/engine.go:34-120`):**
  - `memory` (single-node, ephemeral — restarts change `epoch` and drop history)
  - `redis` (via `rueidis`)
  - `nats` (via `nats.go v1.56.0`)
  - `postgres` (`internal/pgstreambroker/pgstreambroker.go:1-18` — **transactional outbox** letting apps publish inside the same SQL transaction to eliminate dual-write, with daily partition rolling; requires PostgreSQL ≥ 13)
  - `redisnats` (experimental, gated by `enable_unreleased_features`)
  - **Gap for Theseus:** **No SQLite broker exists.**
- **Verified OSS (`Apache-2.0`) vs Centrifugo PRO carve-outs (`internal/apiproto/api.proto:84-140,212-268,404,456-861`):**
  - **OSS includes:** `Publish`, `Broadcast`, `Subscribe`, `Unsubscribe`, `Disconnect`, `Presence`, `PresenceStats`, `History`, `HistoryRemove`, `Info`, `RPC`, `Refresh`, `Channels`, `Batch`, `Map*`, `SharedPollPublish`, JWT & HTTP/gRPC proxy auth, all transports, Prometheus metrics, memory/redis/nats/postgres brokers.
  - **PRO-only (verified directly in `api.proto` comments):** `Connections`, `UpdateUserStatus`/`GetUserStatus`/`DeleteUserStatus`, `BlockUser`/`UnblockUser`, `RevokeToken`/`InvalidateUserTokens`, `DeviceRegister`/`Update`/`Remove`/`List`, `DeviceTopicList`/`Update`, `UserTopicList`/`Update`, `SendPushNotification`/`UpdatePushStatus`/`CancelPush`, `label_filter` selectors, and `Process` node resource usage (plus `gap_repair` in channel docs).

#### Multi-agent & autonomous workflow evaluation
- **(a) Agent coordination:** **Moderate.** Excels at pushing updates to human browsers and presence tracking, *not* at durable worker task routing or competing consumers (no ack/nack/redelivery work queues).
- **(b) Context isolation:** **Strong.** Channel namespaces + JWT/HTTP-proxy auth give crisp per-user, per-room, and per-object isolation.
- **(c) Asynchronous execution:** **Weak (by design).** Docs explicitly warn: *"Recovery is intentionally scoped to be a fast, broker-backed continuity mechanism, not a durable mailbox."* Not suited for offline agents catching up hours later.
- **(d) Information sharing:** **Moderate.** Transient fan-out + short TTL history (`history_size`, `history_ttl`) + `Map*` state primitives; authoritative history still lives in the app DB.
- **(e) Deterministic state management:** **Very strong for push continuity.** `(epoch, offset)`, `recovered` boolean, `3010` gap detection, and `version`/`version_epoch` idempotency are textbook deterministic client sync primitives.
- **(f) Resource efficiency:** **Very strong at scale** (Go goroutines, Protobuf/JSON batching, tens/hundreds of thousands of concurrent connections); **overkill / extra moving part** for a single-user local-first SQLite instance.

#### Licensing, dependencies & adopt-vs-build assessment
- **Classification:** **Port algorithm/schema now** (`(epoch, offset)` + `recovered: false` reset + transactional outbox pattern into Theseus's SQLite WAL event log). **Integrate via optional sidecar** (*Apache-2.0 OSS only, zero PRO-only RPCs*) **only in Phase 3** if multi-user/high-concurrency WebSocket fan-out outgrows FastAPI/SSE and a non-SQLite broker (NATS/Redis/Postgres) is already deployed.
- **Avoid:** Depending on `Centrifugo PRO` features (user status, push notifications, token revocation, `label_filter`) — keep those in Theseus's own DB/API.

---

### 3.4 NATS / JetStream (`nats-io/nats-server` + `nats-io/nats.py`)

#### Developer / operator surface
- **Single self-contained Go binary** (`nats-server`) with zero external dependencies; JetStream persistence is built in (embedded raft/file/memory store).
- **Hierarchical subject routing:** Dot-delimited subjects with wildcards (`*`, `>`) — e.g., `theseus.room.<id>.events`, `theseus.agent.<id>.inbox`, `theseus.artifact.<id>.v`.
- **Official async Python SDK (`nats.py`):** Workspace split into `nats`, `nats-server`, `nats-core`, `nats-jetstream`, `nats-key-value`, `nats-service` (`nats.py/pyproject.toml:22`), native `asyncio` (fits FastAPI natively; note `check` dev group targets Python `>=3.13`, `ruff` targets `py312`, `pyproject.toml:25,35`).

#### Underlying engineering (source-anchored)
- **Durable streams & retention policies (`nats-server/server/store.go:33-40,150-171`):**
  - `StorageType`: `FileStorage` (disk) or `MemoryStorage`.
  - `RetentionPolicy`:
    - `LimitsPolicy`: retain until `MaxMsgs`, `MaxBytes`, or `MaxAge` (event log / replayable channel).
    - `InterestPolicy`: delete once all known consumers acknowledge.
    - `WorkQueuePolicy`: delete once the **first** worker acknowledges (**exact fit for agent task queues!**).
  - `DiscardPolicy`: `DiscardOld` (ring buffer) or `DiscardNew` (apply backpressure by rejecting writes).
  - Additional stream features (`server/stream.go:58-95,173-197`): `MaxMsgsPer` (per-subject limit), `Duplicates` dedupe window (`Nats-Msg-Id`), `SubjectTransform` (rewrite subjects on ingest), `RePublish` (mirror sequenced writes back to core NATS for low-latency fans), `Sealed`/`DenyDelete`/`DenyPurge`, `AllowDirect` (O(1) latest-per-subject reads), and `PersistMode` (`DefaultPersistMode` fsync-before-ack vs `AsyncPersistMode`).
- **Consumer acks, replay & flow control (`nats-server/server/consumer.go:58-145,318-390`):**
  - `DeliverPolicy`: `DeliverAll`, `DeliverLast`, `DeliverNew`, `DeliverByStartSequence`, `DeliverByStartTime`.
  - `AckPolicy`: `AckNone`, `AckAll`, `AckExplicit` (per-message ack/nak), `AckFlowControl`.
  - Reliability & backpressure knobs: `AckWait`, `MaxDeliver` (dead-letter bound), `BackOff` schedule, `MaxAckPending` (in-flight cap per consumer), pull-based batching (`MaxRequestBatch`, `MaxRequestExpires`, `MaxRequestMaxBytes`), `PriorityGroups` with `PinnedTTL`, `InactiveThreshold`, `PauseUntil`, and `ReplayInstant` vs `ReplayOriginal`.
  - `ConsumerInfo` exposes `Delivered`, `AckFloor`, `NumAckPending`, `NumRedelivered`, and `NumPending` — exact observability for stuck autonomous agents.
- **Built-in KV & Object Store (`nats.py/src/nats/js/kv.py`, `object_store.py`):**
  - **KV Store:** Backed by a JetStream stream (`MaxMsgsPer` history per key). Supports **optimistic CAS** via `KeyValue.update(key, value, last=revision)` (`kv.py:274-292`), plus `KV-Operation` (`DEL`/`PURGE`) and nats-server 2.11+ `Nats-Marker-Reason` headers (`kv.py:32-37`).
  - **Object Store:** Chunks large blobs into `OBJ_{bucket}` (`$O.{bucket}.C.>`) with SHA-256 digest verification (`object_store.py:22,29,44-45`) — great for passing large agent artifacts/attachments without bloating message frames.
- **Per-agent ACLs & Auth Callout (`nats-server/server/auth_callout.go:30-37`):** Supports `$SYS.REQ.USER.AUTH` external auth callouts so Theseus's Python control plane can dynamically issue NATS JWTs restricting each agent harness/worker to exact publish/subscribe subject prefixes (e.g., only `agent.<self>.inbox` and assigned room subjects).

#### Multi-agent & autonomous workflow evaluation
- **(a) Agent coordination:** **Best-in-class.** Native request/reply, pub/sub, wildcard routing, `WorkQueuePolicy` competing consumers, `PriorityGroups`, and `nats.micro` service discovery cover every multi-agent coordination pattern cleanly.
- **(b) Context isolation:** **Very strong.** Subject namespaces + Auth Callout JWT permissions enforce hard broker-level publish/subscribe boundaries between untrusted or specialized agent harnesses.
- **(c) Asynchronous execution:** **Best-in-class.** Durable `FileStorage` streams + pull consumers + `AckExplicit` + `AckWait` + `MaxDeliver` + `BackOff` let autonomous agents crash, restart, or sleep offline for hours and resume deterministically without losing tasks.
- **(d) Information sharing:** **Strong (for operational state & artifacts).** KV (with watch streams + CAS) and chunked SHA-256 Object Store share agent state, locks, leases, and binary artifacts cleanly. *Not* a full-text/semantic search store — human-readable conversation history and search remain in SQLite/Theseus.
- **(e) Deterministic state management:** **Best-in-class.** Monotonic stream `seq`, `PubAck{stream, seq, duplicate}`, `Duplicates` dedupe window, `AckFloor`, `DiscardNew` backpressure, and KV revision CAS yield strictly deterministic at-least-once / effectively-once (with idempotent handlers) workflows.
- **(f) Resource efficiency:** **Excellent.** One lightweight Go binary (single-digit to low-tens MB RSS at small scale — *exact RSS unverified at runtime*), zero Redis/Postgres/JVM dependency, handles both inter-agent queues *and* room fan-out (as validated in production by `nextcloud-spreed-signaling`).

#### Licensing, dependencies & adopt-vs-build assessment
- **Classification:** **Integrate via optional sidecar (`nats-server`, Apache-2.0) + adopt `nats.py` (`Apache-2.0`) as optional dependency** in Phase 2 when Theseus needs multi-process agent harnesses, durable work queues, or horizontal push fan-out.
- **Boundary note:** Do **not** expose raw NATS directly to untrusted browsers as a primary app DB. Keep FastAPI + SQLite WAL as the authoritative conversation/workspace store and auth boundary; use NATS beneath FastAPI/agents (and optionally as Centrifugo's broker in Phase 3 if ever needed).

---

### 3.5 LiveKit (Brief Contrast — Real-Time Media & Voice Plane)

- **Source:** `livekit/livekit` @ `9402e1078037607177820cb7e824cb3ef3bf07c3`, verified **Apache-2.0** (`LICENSE` + `NOTICE`).
- **Architecture:** Go WebRTC SFU (Pion) moving real-time audio, video, and low-latency data tracks between people, devices, and AI agents (`README.md:11-18,74-91`). Features **Agent Dispatch** (`pkg/agent/`) so AI voice agents join the same room as first-class participants with JWT auth, E2EE, speaker detection, simulcast, SIP telephony, and webhooks. Companion `livekit/agents` SDK bundles STT/LLM/TTS/turn detection (and LiveKit Cloud / Inference are separate commercial offerings).
- **Why it is NOT a substitute for MessageBus / Centrifugo / NATS / SQLite:** LiveKit optimizes for **sub-second ephemeral WebRTC media** (UDP/TURN, loss-tolerant audio/video), not durable ordered text logs, search indexing, permissioned long-form forums, or transactional agent work queues.
- **Classification:** **Optional future sidecar (`Apache-2.0`)** strictly for a real-time voice/multimodal room plugin if Theseus expands beyond its existing batch/streaming `services/stt` + `services/tts`.

---

### 3.6 Flarum & ActivityPub / Lemmy (Brief Distinct-Pattern Check)

- **Flarum (`flarum/framework` @ `be84a4ea4792a8705e261ca15c625da9eb5271b2`, MIT in `flarum/flarum/LICENSE`):** Lightweight PHP + Mithril JS forum emphasizing clean flat-stream UX, nested tags, and an extension API (`README.md`). **Check result:** Does *not* contribute a distinct sync, durability, permission, or multi-agent pattern beyond Discourse (`Topic`/`Post`/`Category`/`Tag` + MessageBus + AI). **Skip / no further audit needed.**
- **ActivityPub via Lemmy (`LemmyNet/lemmy` @ `998ee1426b70c600433b129f909ad9ccccd65d82`, AGPL-3.0 in `LICENSE`):** Rust federated link-aggregator/forum with dedicated `crates/apub/` module. **Distinct pattern:** **W3C ActivityPub actor/inbox/outbox federation** pushes signed async JSON activities (`Create`, `Update`, `Delete`, `Like`, `Announce`) between independent servers — structurally distinct from Matrix's DAG-replicated rooms (better fit for public/semi-public forum posts & comments than low-latency encrypted group chat; note Nextcloud Talk bots also adopt Activity Streams 2.0 JSON for webhook payloads). **Classification:** **Design inspiration only** — adopt Activity Streams 2.0 vocabulary if designing external webhook/bot envelopes; defer ActivityPub federation unless cross-instance public forums become a requirement.

---

### 3.7 Adopt-vs-Build Synthesis: SQLite WAL Event Log + SSE vs Centrifugo vs NATS/JetStream

Grounded in Theseus's verified baseline (`core/database.py:168-173` WAL + `busy_timeout=30000`, `src/agent_runs.py:91-125` in-memory `_Run` replay deque, `routes/editor_agent_routes.py:1379-1415` in-memory pub/sub queue):

| Approach | Operational Footprint | Restart / Crash Durability | Multi-Process / Multi-Agent Queues | Browser Push & Recovery | Fit for Theseus |
| --- | --- | --- | --- | --- | --- |
| **Phase 1: Unified SQLite WAL event log + FastAPI SSE** (porting MessageBus + Centrifugo `(epoch, seq)` + `pgstreambroker` outbox pattern) | **Zero new binaries** (reuses existing SQLite WAL DB) | **Full** (persisted in same SQLite transaction as message/artifact writes — zero dual-write!) | **Limited** to single-node; polling/WAL wakeup works for local async tasks via `task_scheduler` | **Strong** for local/small-team scale (`EventSource` + `Last-Event-ID` + `(epoch, seq)` + explicit `lossy` reset flag) | **Build first (default).** Immediately fixes restart loss and unifies `agent_runs.py` + `editor_agent_routes.py` + future object-bound rooms. |
| **Phase 2: Optional NATS + JetStream sidecar + `nats.py`** | +1 single Go binary (no Redis/Postgres needed) | **Full** (`FileStorage` streams, fsync-before-ack option, dedupe window) | **Best-in-class** (`WorkQueuePolicy`, `AckExplicit`, `AckWait`, `MaxDeliver`, `PriorityGroups`, KV CAS, Object Store, Auth Callout) | Indirect (FastAPI bridges NATS → SSE/WS, or pairs with Centrifugo) | **Add optionally** when Theseus runs out-of-process agent harnesses, distributed workers, or multi-worker API deployments. |
| **Phase 3: Optional Centrifugo OSS sidecar** | +1 Go binary **plus** non-SQLite broker (`redis`, `nats`, or `postgres`) for durability/clustering | **Short-window continuity only** (not primary mailbox; relies on app DB on `recovered: false`) | **Weak** (no ack/nack work queues) | **Best-in-class** (WS/SSE/WebTransport, `(epoch, offset)`, `3010` positioning, presence, batching) | **Defer** until concurrent browser connections overwhelm FastAPI SSE/WS *and* Redis/NATS/Postgres is already present. Never use PRO-only RPCs. |

---

## 4. Intra-Cluster Comparison & Deduplication Matrix

| Dimension | Discourse + MessageBus + AI | Nextcloud Talk + HPB | Centrifugo (OSS) | NATS / JetStream | LiveKit |
| --- | --- | --- | --- | --- | --- |
| **Primary layer** | Async forum + live chat + AI app | Object-bound workspace chat + calls | Real-time browser push edge | Durable pub/sub, work queues, KV/Obj | WebRTC media/voice SFU |
| **Core unit / topology** | Category/Tag → Topic → Post (+ Chat Channel/Thread) | Room `(type, object_type, object_id)` → Comment/Message (+ Breakout) | Channel stream (Pub/Sub, Map, Presence) | Hierarchical dot-subject + Stream / Consumer / KV / Obj | Room → Participant → Track (audio/video/data) |
| **Object-bound threads?** | Partial (Chat ↔ Category; embeds) | **Yes (native `(object_type, object_id)`)** | N/A (channel naming convention) | N/A (subject naming convention) | N/A (room name convention) |
| **Message / event identity** | `post.id` + `(topic_id, post_number)`; MB `(global_id, message_id)` | `comment.id` + client `referenceId` (SHA-256) | `StreamPosition{offset, epoch}` | `(stream, uint64 seq)` + `Nats-Msg-Id` | Ephemeral RTP / data packet seq |
| **Catch-up / recovery** | MB Redis ZSET / PG table replay; `BackLogOutOfOrder` | `lookIntoFuture=1`, `lastKnownMessageId`, `X-Chat-Last-Given` | **No-partial-recovery** `(epoch, offset)` → `recovered: bool`, `3010` | `DeliverByStartSequence` / `Time`, durable consumer `AckFloor` | Ephemeral (re-subscribe live tracks) |
| **Conflict / concurrency** | Artifact `base_version` → `409`; `DistributedMutex` | `referenceId` dedupe; lobby `412` | Idempotent `version` + `version_epoch` | KV `update(last=rev)` CAS; `DiscardNew` | Room moderation / track permissions |
| **ACL / isolation** | `Guardian` + `group_ids`/`user_ids` + `whisper` + dual AI guardian | Room listability + participant roles + lobby + HMAC | JWT + HTTP/gRPC backend proxy | Subject ACLs + Auth Callout JWTs | Room-scoped JWT grants |
| **Notifications / unread** | 5-level category, 4-level topic (`watching_first_post`!), 3-level chat | Default/always/mention/never; `silent` send; `X-Chat-Last-Common-Read` | Push notifications are **PRO-only** | Consumer lag (`NumPending` / `NumAckPending`) | Room webhooks / active speaker events |
| **Bot / agent contract** | MB cursor + REST + `check-access.json` + subagent depth/budget caps | HMAC-SHA256 Activity Streams 2.0 webhooks | Backend HTTP/gRPC `RPC` & publish API | Native `nats.py` pub/sub, pull queues, `micro` services | First-class Agent Dispatch participants |
| **Storage & dependencies** | PostgreSQL (+pgvector), Redis, Sidekiq | SQL (`comments`), optional Go HPB + NATS | Memory / Redis / NATS / Postgres (**no SQLite**) | Single Go binary (`FileStorage` / `MemoryStorage`) | Go SFU (+ optional Redis for cluster) |
| **Verified license** | GPL-2.0-or-later (MB: MIT) | AGPL-3.0-or-later (trademark carve-out) | Apache-2.0 (**PRO carve-out**) | Apache-2.0 | Apache-2.0 |
| **Theseus action** | **Design inspiration** + **port MB pattern** | **Design inspiration** (object binding, lifecycle, HMAC) | **Port `(epoch, seq)` + outbox**; defer sidecar | **Optional Phase 2 sidecar + `nats.py`** | **Optional future voice sidecar** |

**Deduplication takeaway (overlapping primitives to unify once in Theseus):**
1. **Cursor-based resumable replay** appears in *four* forms (`MessageBus (global_id, message_id)`, `Talk lastKnownMessageId`, `Centrifugo (epoch, offset)`, `JetStream (stream, seq)`). Theseus should standardize **one** `(stream_epoch, seq)` envelope across SSE, rooms, object threads, and agent run logs.
2. **Idempotent mutation / submission** appears in *three* forms (`Talk referenceId`, `Centrifugo version/version_epoch`, `JetStream Nats-Msg-Id` dedupe window, plus `Discourse Artifact base_version` CAS). Standardize **one** optional `idempotency_key` + `expected_version` contract on room/artifact writes.
3. **Structured bot event envelope** appears in `Talk Activity Streams 2.0 + HMAC` and `Discourse MessageBus + check-access`. Standardize **one** internal event envelope usable by both in-process FastAPI SSE, optional NATS subjects, and external HMAC-signed webhooks.
4. **Epistemic / lifecycle promotion** is uniquely contributed by `Discourse Chat → Topic archive` and `Talk classified → classified_persist`. Adopt a single **"Promote / Pin / Archive"** transition rather than separate scratchpad vs doc silos.

---

## 5. Open Questions & Verification Notes

### Unverified at runtime / remaining unknowns
- **Memory & latency benchmarks:** No runtime benchmarks were executed for SQLite WAL event-log write throughput under concurrent FastAPI SSE readers, `nats-server` idle RSS, or `centrifugo` idle RSS. Measure before committing to Phase 2/3 thresholds.
- **Discourse plugins outside inspected slice:** Discourse `solved` / accepted-answer plugin behavior, Discourse `reactions`, and Discourse AI `discourse_workflows` internals were not inspected line-by-line (referenced only where seen in file trees or `README.md`).
- **Nextcloud Talk exact PHP `Room` lobby/expiration enforcement & `comments` DB indexing:** Verified constants in `lib/Room.php`, `lib/Model/BreakoutRoom.php`, `lib/Chat/CommentsManager.php`, and API docs in `docs/chat.md` / `docs/bots.md` / `docs/breakout-rooms.md`, but did not audit PHP SQL query plans or `nextcloud/server`'s `comments` table DDL.
- **Centrifugo `gap_repair` & PRO licensing terms:** Exact commercial terms and complete PRO-only feature list beyond annotations in OSS `internal/apiproto/api.proto` were not verified (pricing is sales-quoted; search snippet corroborated PRO push/tracing/sandbox).
- **Legal review required:** Before porting or translating any non-trivial code snippets (as opposed to high-level architectural patterns), have legal review confirm `GPL-2.0-or-later` (`discourse`), `AGPL-3.0-or-later` + trademark/reference notices (`nextcloud/spreed`), and `Apache-2.0` (`NOTICE` preservation for `livekit`, `nats`, `centrifugo`).
- **LiveKit Agents SDK:** Only `livekit/livekit` server was inspected; `livekit/agents` (Python/Node) was not cloned or license-checked here.

### Exact checks performed
- Inspected Theseus baseline: `git rev-parse HEAD` (`efeee73bca4eef0f0250f584bcd2d87836261401`), `git branch --show-current` (`dev`), `LICENSE`, `requirements.txt`, `core/database.py`, `src/agent_runs.py`, `src/agent_runtime/journal.py`, `routes/chat_routes.py`, `routes/editor_agent_routes.py`.
- Fetched metadata & HEAD SHAs via `gh api` and performed shallow blobless clones (`git clone --depth 1 --filter=blob:none --no-checkout`) into `/tmp/comms-research/forums-infra/` for `discourse/message_bus`, `discourse/discourse`, `nextcloud/spreed`, `strukturag/nextcloud-spreed-signaling`, `centrifugal/centrifugo`, `nats-io/nats-server`, `nats-io/nats.py`, and `livekit/livekit`.
- Verified root license/notice files directly via `git show` / `gh api`: `message_bus/LICENSE`, `discourse/LICENSE.txt` + `README.md`, `discourse/discourse-ai/README.md`, `spreed/COPYING` + `LICENSES/`, `nextcloud-spreed-signaling/LICENSE`, `centrifugo/LICENSE`, `nats-server/LICENSE`, `nats.py/LICENSE`, `livekit/LICENSE` + `NOTICE`, `flarum/flarum/LICENSE`, `LemmyNet/lemmy/LICENSE`.
- Inspected cited source lines using `git show HEAD:<path>` and `git grep`, plus `google_search` for Centrifugo PRO vs OSS overview and `centrifugal.dev/docs/server/history_and_recovery`.
- Verified no files inside `/home/antigravity/Lodactio/odysseus-theseus` were modified except creating this research document; temporary clone directory `/tmp/comms-research/forums-infra/` cleaned up on completion.

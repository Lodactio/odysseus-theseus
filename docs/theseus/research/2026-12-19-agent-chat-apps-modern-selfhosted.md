# Modern Self-Hosted Chat Implementations — Architectural Research for Odysseus-Theseus

- **Date:** 2026-12-19 (accessed 2026-12-19 / 2026-12-20 UTC)
- **Theseus baseline:** [`c2d2797efccfe34c77c5525178594511be262409`](https://github.com/Lodactio/odysseus-theseus/tree/c2d2797efccfe34c77c5525178594511be262409) (`dev`; license: **AGPL-3.0**; stack: Python / FastAPI / SQLAlchemy / SQLite WAL + vanilla ES-module JS; local-first / self-hosted)
- **Status:** research only — no application code, tests, scripts, dependencies, configs, UI, `README.md`, or architectural decisions modified
- **Scope:** Chat software implementations only (messaging servers, storage engines, sync protocols, data models, ACLs, rooms/threads, media/voice, client architecture, and bot/agent API surfaces) — not standalone LLM orchestration frameworks.
- **Cross-references (deduplicated; not re-audited here):**
  - [Master Synthesis](2026-12-19-comms-synthesis.md) (5-layer separation, "Unplug All the AI" litmus test, 11 deduplicated primitives, Theseus baseline defects)
  - [Federated & Modular Protocols](2026-12-19-comms-federated-protocols.md) (Matrix / Synapse / **Tuwunel** `v2.1.1` / Continuwuity / `matrix-nio` / `matrix-js-sdk`)
  - [Team Messaging Platforms](2026-12-19-comms-team-messaging.md) (Zulip, Mattermost, Rocket.Chat, **Stoat / ex-Revolt**, `threads.space`, `once-campfire`)
- **Method & legal disclaimer:** All repositories were inspected via read-only shallow metadata clones (`git clone --depth 1 --filter=blob:none --no-checkout`) in `/tmp/agent-chat-apps/modern-selfhosted/` (cleaned up after writing) plus `gh api` metadata queries on 2026-12-19 / 2026-12-20 UTC. Nothing was built, deployed, or load-tested. **All licensing observations below reflect direct inspection of repository `LICENSE`, `NOTICE`, `LICENSING.md`, and `REUSE.toml` files rather than GitHub SPDX badges alone.** They are engineering triage notes, **not legal advice** or compliance certification; every copyleft, BSL, FSL, missing-license, dual-license, or trademark question requires qualified legal review before reusing code.

---

## 1. Sources & Licensing Table

| Target | Repo URL | Pinned SHA (Access: 2026-12-20 UTC) | Verified Root License & Carve-Outs (Verbatim Inspection) | Stars / Created / Last Push | Primary Stack | Code Portability vs Theseus (AGPL-3.0) |
| --- | --- | --- | --- | --- | --- | --- |
| **Chatto** | [chattocorp/chatto](https://github.com/chattocorp/chatto) | `a0b6aba1445dfcf28c0cc01d3dfbb460dbea7bef` (2026-12-19) | **REUSE-annotated mixed license (`LICENSE`, `LICENSING.md`, `REUSE.toml`):** default **`AGPL-3.0-or-later`** (server/CLI/Authling); **`Apache-2.0`** carve-outs for `apps/{frontend,desktop,mobile,docs-website,whatto-chatto}/**`, `packages/{chatto-client,api-types,translatto}/**`, `pkg/{appconfig,datacrypto,events,jetstreamutil,jobs,natsruntime,ratelimit}/**`, `proto/chatto/**`, `schema/interchange/**`, `docs/**`, `examples/**`; **`MIT`** for `packages/runling/**` (Copyright 2026 Hendrik Mans); `CC0-1.0` seed fixtures; `OFL-1.1` font; `LicenseRef-Eurosky-Mu-Brand` for `mu-social.svg`. Trademark notice in `NOTICE` (ChattoCorp GmbH). | **3,036 ★** / 158 forks; created 2026-04-08; pushed 2026-12-19 | Go 1.26.4 (**embedded `nats-server/v2` JetStream** — no SQL!), ConnectRPC, Bleve v2, LiveKit, Svelte 5 / Capacitor / Electron | **Yes (compatible):** AGPL-3.0-or-later + Apache-2.0 + MIT all align with Theseus AGPL-3.0 (stack mismatch: Go/TS/NATS → port designs, schemas, and protocol contracts; confirm `NOTICE`/trademark obligations with legal). |
| **MindRoom** *(backend)* | [mindroom-ai/mindroom](https://github.com/mindroom-ai/mindroom) | `f605cdb0ebea4687075c1a7e3184a2216b3dccf8` (2026-12-19) | **Root `Apache-2.0`** (`LICENSE`, `pyproject.toml:9`). **PROPRIETARY/SOURCE-AVAILABLE CARVE-OUT:** `saas-platform/LICENSE` is **Business Source License 1.1 (`BSL-1.1`)**, Licensor Bas Nijholt (`© 2025`), Change Date **`2030-02-06`**, Change License `Apache-2.0` (forbids hosted/embedded commercial competing offerings). | **444 ★** / 40 forks; created 2026-01-19; pushed 2026-12-20 | Python 3.13–3.14, FastAPI, **`mindroom-nio==1.4.13`** (forked `matrix-nio`), LLM SDKs (`anthropic`, `openai`, `google-genai`, `ollama`), MCP | **Conditional:** root Apache-2.0 is compatible with AGPL-3.0. **Never copy or port** from `saas-platform/` (`BSL-1.1`). Treat `mindroom` itself as an agent runtime consumer of chat, not a chat server. |
| **MindRoom Chat** *(client)* | [mindroom-ai/mindroom-chat](https://github.com/mindroom-ai/mindroom-chat) | `0aa434cba62be9ddd60d32868a96164c52ec2004` (2026-12-19) | **`Apache-2.0`** (`LICENSE`, `package.json: "license": "Apache-2.0"`, `NOTICE`). Includes third-party notices in `licenses/` (Capacitor MIT, Inter/KaTeX OFL-1.1, T3 Code MIT, noVNC, onnxruntime MIT, vad-web ISC/Silero MIT, watch-sdk). | **9 ★** *(very low!)* / 3 forks; created 2026-11-07; pushed 2026-12-20 | React 19.3, TS, Vite, Jotai, vanilla-extract, `matrix-js-sdk` 45.2.0 (patched), Rust crypto WASM, LiveKit, noVNC, Capacitor 9 / Electron | **Yes (design/UX reference; Apache-2.0)** — but **flag very low adoption (9 stars, ~6 weeks old)** and React stack mismatch vs Theseus vanilla ESM. |
| **MindRoom Stack** *(compose)* | [mindroom-ai/mindroom-stack](https://github.com/mindroom-ai/mindroom-stack) | `452a5c36e9fc4b31165381b0b55260971f874fdf` (2026-11-13) | **NO `LICENSE` file** (`gh api` SPDX: `null`). Default copyright applies ("all rights reserved") until upstream adds a license. | **4 ★** *(very low!)* / 2 forks; created 2026-02-03; pushed 2026-11-13 | Docker Compose (`mindroom-tuwunel`, `mindroom`, `mindroom-chat`) | **Do NOT copy files** (unlicensed). Reference only for deployment topology and `TUWUNEL_MINDROOM_*` flags. |
| **Hazel** | [MapleTechLabs/hazel](https://github.com/MapleTechLabs/hazel) | `ba3ea98885d2b8137a54b6fafb8037b6ba0f5b8d` (2026-12-19) | **GitHub reports `NOASSERTION` — verified root `LICENSE` verbatim:** **`FSL-1.1-ALv2` (Functional Source License, Version 1.1, ALv2 Future License)**, Copyright 2026 David Granzin. Prohibits **Competing Use** (commercial product/service substituting for or offering substantially similar functionality). Automatically converts to **`Apache-2.0`** on the **2nd anniversary** of the date each version is made available. Trademark rights excluded. | **763 ★** / 58 forks; created 2025-04-24; pushed 2026-12-20 | Effect-TS 4.2.0, `@effect/ui` (Elm-style MVU), TanStack DB, ProseMirror, Cloudflare Workers + Durable Objects (`@effect/sql-sqlite-do`) + D1 + R2, Alchemy v2 | **NO direct copying/porting today (flag legal review):** `FSL-1.1-ALv2` is **non-OSI** and incompatible with redistributing code inside AGPL-3.0 Theseus until each version passes its 2-year conversion date to Apache-2.0. **Design/architecture inspiration only.** |
| **Fluxer** | [fluxerapp/fluxer](https://github.com/fluxerapp/fluxer) | `c845d61dbaa2284d5d54b3b3ea75da1c1a0de5b4` (2026-12-20) | **`AGPL-3.0-or-later`** (`LICENSE`, `Cargo.toml: license = "AGPL-3.0-or-later"`, SPDX headers). **Artwork carve-out:** `fluxer_static/LICENSE` licenses Fluxer-owned branding/logos/icons/default avatars under **`CC BY-SA 4.0`** (Copyright Fluxer Platform AB), with trademark policy at `fluxer.com/governance#name-and-marks`. | **11,785 ★** / 949 forks; created 2026-01-01; pushed 2026-12-20 | `fluxerd` (Rust, embeds Caddy + NATS), PostgreSQL 17 (or Cassandra/ScyllaDB), Node/TS API, **Gleam (BEAM)** gateway + Rust `perm_core`, Meilisearch, LiveKit, Go `rexctl` | **Yes (code license):** AGPL-3.0-or-later matches Theseus (exclude `fluxer_static/` trademarked artwork). Heavy polyglot runtime (PG/Gleam/Rust/Node) — port designs, do not embed. |

---

## 2. Executive Summary

Across this 2026 cohort of modern self-hosted chat implementations, four **non-obvious engineering findings** sharply refine Odysseus-Theseus's roadmap beyond the earlier [comms synthesis](2026-12-19-comms-synthesis.md):

1. **Chatto does NOT use SQLite or Postgres — it proves embedded NATS JetStream works as a single-binary primary store (with clear trade-offs).** Rather than adding Postgres or SQLite, Chatto embeds `nats-server/v2` (`v2.14.7`) directly inside one Go binary (`EVT` stream + in-memory projections + `RUNTIME_STATE` KV + Object Store + pluggable Bleve search over NATS request/reply + optional LiveKit). For Theseus, **do not rip out SQLite** (Chatto itself warns in `ADR-001` that NATS has no SQL joins or ad-hoc queries), but **Chatto is the single best 2026 blueprint** for: *(a)* `message.read-interactions` (narrow thread-scoped ACLs derived from message facts), *(b)* separating durable `EVT` from transient `PubSubEvent`, *(c)* 4-mode `RoomThreadingMode`, *(d)* HMAC-fingerprinted idempotency keys in KV, *(e)* stateless MCP `2026-07-28` as a thin RBAC-bounded adapter, and *(f)* periodic LiveKit permission reconciliation.
2. **MindRoom is a sobering real-world stress test of Matrix (Tuwunel) for human+agent rooms.** Even with a dedicated custom client (`mindroom-chat`), MindRoom **had to fork BOTH Tuwunel (`mindroom-tuwunel`) AND `matrix-nio` (`mindroom-nio`)** and patch `matrix-js-sdk` to survive AI agent workloads. Source-documented pain points include: Matrix's **64 KB event limit** (forcing JSON media sidecars + multi-message segmentation), **streaming `m.replace` edit churn** (requiring a custom Tuwunel background purge job), **production relation-walk truncation bugs** (missing 26 of 99 edits inside one thread while marking the walk "whole"!), **per-device transaction deduplication** (breaking retries on re-login), and an entire custom `io.mindroom.*` / `com.mindroom.*` state-event schema layered on top. This strongly validates the synthesis recommendation: **never make Matrix/Tuwunel Theseus's internal chat core; keep it strictly as an optional external federation sidecar.**
3. **Hazel demonstrates how absurdly clean SQLite-native real-time sync can be — and carries a critical `FSL-1.1-ALv2` license trap.** Root `LICENSE` (hidden behind GitHub's `NOASSERTION` badge) is **`FSL-1.1-ALv2`**, *not* permissive OSS — zero code may be copied/ported into AGPL-3.0 Theseus until 2 years post-release. Conceptually, however, Hazel's **`_changes` table populated by SQLite `AFTER INSERT/UPDATE/DELETE` triggers** (`seq AUTOINCREMENT` + `changes.floor` pruning) paired with a **transactional `_outbox`/`_inbox`** and **`MessageEmbedLiveState`** (`idle | active | completed | failed` + cached snapshot) maps *directly* onto Theseus's single-node SQLite WAL database without Cloudflare Durable Objects.
4. **Fluxer dramatically undercuts Stoat/Revolt's self-hosting operational footprint despite a wild polyglot stack.** Whereas Stoat/Revolt's Compose requires MongoDB RS + KeyDB + RabbitMQ + MinIO + Maildev + LiveKit, Fluxer collapses everything into **one container image** (`fluxerd` supervising embedded Caddy, embedded NATS, Postgres 17 running a Cassandra-compatible KV emulation layer, Node/TS API, **Gleam/BEAM gateway** with Rust `perm_core`, an 8-in-1 consolidated Rust service binary, filesystem uploads by default, and optional Meilisearch/LiveKit) — idling at **~550 MiB RAM** (2 GB min / 4 GB busy). Still far heavier than Theseus's SQLite core, and strictly single-machine, making it useful mainly for its **Discord-v1 Gateway resume/backpressure specs**, **`BotOwnerStanding` enforcement**, and **active/passive guild filtering**.

---

## 3. Per-Implementation Deep Dive

### 3.1 Chatto (`chattocorp/chatto`)

**Provenance:** `https://github.com/chattocorp/chatto` @ `a0b6aba1445dfcf28c0cc01d3dfbb460dbea7bef` (2026-12-19), 3,036 ★.

#### Product & Conversation Surface
- **Topology & threading spectrum:** Servers → Room Groups → Channel Rooms & Private Conversations (DMs are private rooms without a group per `ADR-134`). Introduces a smart **4-level `RoomThreadingMode`** (`apps/frontend/src/lib/roomThreadingMode.ts:10-21`): `REQUIRED`, `ENCOURAGED`, `ENABLED`, `DISABLED` — bridging the gap between Slack's loose flat channels and Zulip's strict mandatory topics.
- **Clients & multimodal:** Bundled Svelte 5 web client (`apps/frontend`, Apache-2.0), Electron desktop (`apps/desktop`), Capacitor mobile (`apps/mobile`, `ADR-099`), and headless TypeScript SDK **`@chatto/client`** (`packages/chatto-client`, Apache-2.0 — zero UI framework dependency, shared by frontend, bots, and Runling examples). Voice/video/screen-share via **LiveKit**; optional **Authling** SSO/OIDC portal; 25+ locales via `translatto` (Apache-2.0).
- **Portable history interchange:** Defines **`CHIEF`** (Chatto Import/Export Format, `ADR-119`, JSON Schema Draft 2020-12 in `schema/interchange/`), explicitly separating dated historical events from undated final snapshots so imports never fabricate history.

#### Underlying Chat Server Engineering
- **Storage engine (major correction — NO SQLite, NO Postgres):** `git grep -i sqlite -- cli/ pkg/ go.work` returns **zero matches**. Per `ADR-001` (`docs/adr/ADR-001-nats-jetstream-as-primary-data-store.md:1-45`) and `ADR-114`, **NATS JetStream** (embedded `github.com/nats-io/nats-server/v2 v2.14.7` in `cli/internal/embedded_nats/nats_server.go` via Apache-2.0 `pkg/natsruntime/server.go`) is the **sole persistent store**. Named resources (`cli/internal/natsresources/natsresources.go:18-45`):
  - Streams: **`EVT`** (single durable domain event log), **`NOTIFICATIONS`** (bounded notification lifecycle), **`JOBS`** (durable background jobs, `ADR-123`), **`LOG`** (retained operational diagnostics, `ADR-098`).
  - KV buckets: **`ENCRYPTION_KEYS`** (KMS KEKs), **`RUNTIME_STATE`** (persisted latest-value state, `ADR-036`), **`MEMORY_CACHE`** (volatile).
  - Object Stores: **`SERVER_ASSETS`** (default binaries; S3 optional), **`ASSET_CACHE`** (7-day resized/proxy cache), **`PROJECTION_SNAPSHOTS`** (encrypted projection snapshots, `ADR-050`).
  - **Consequence explicitly documented in `ADR-001`:** no SQL joins, no ad-hoc queries; all domain reads serve from **in-memory Go projections** rebuilt from `EVT` behind one apply barrier (`ServerContentView`, `ADR-089`). Note `ADR-115` explicitly rejects microservice splitting inside core — domain models (`RoomModel`, `MessageModel`, `ReactionModel`, `ReadStateModel`, `ThreadFollowModel`, `AuthorizationModel`, `CallModel`) remain **in-process Go method calls**!
- **Identity & SSO:** Supports **Authling** (standalone Go/templ/htmx OIDC provider temporarily inside `authling/`, event-sourced on NATS with hierarchical crypto-erasure), generic OIDC (`coreos/go-oidc/v3`), `markbates/goth`, and ATProto handle verification (`ADR-124`, `ADR-125`).
- **Ordering, idempotency & realtime transport:**
  - **Durable vs transient split (`ADR-094`):** `chatto.core.evt.v1.Event` lives in `EVT`; transient signals (typing, presence, session termination) use `chatto.core.pubsub.v1.PubSubEvent` on NATS Core `live.sync.>` and can *never* enter `EVT`.
  - **Realtime Protocol 4 (`ADR-094`, `ADR-091`):** One binary WebSocket client frame (`RealtimeSubscribe`), server responds with only 5 frame types: `snapshot` (atomic bounded state), `event` (authorized public union `chatto.realtime.v1.RealtimeEvent`), `caught_up` (recovery→live boundary), `heartbeat`, and `close`. Zero `hello`/`subscribed`/`error`/`pong` noise.
  - **Message post idempotency (`ADR-117`):** Optional UUID scoped to `message_post.{actorId}.{uuid}` in `RUNTIME_STATE` KV with a **30-minute TTL** and **HMAC request fingerprint** (so stored KV doesn't leak message plaintext). KV `Create` reserves a server-minted event ID; commit truth remains `EVT` alone under room OCC.
- **ACLs & permission model (`cli/internal/core/permission.go`, `ADR-080`, `ADR-082`):**
  - Scoped opaque permissions (`server`, `group`, `room`, `dm`): `room.list` is decoupled from `room.join` (directory discovery vs entry).
  - **`message.read` (`ADR-080`):** membership alone is insufficient in channel rooms (DMs remain membership-based). **Bots do NOT inherit `everyone`** (deny-by-default) and any bot grant is **capped by its owner's effective authority**.
  - **Interaction-scoped thread read (`message.read-interactions`, `ADR-082`):** A standout primitive! Rather than storing per-thread ACL rows in global RBAC, Chatto derives `(account, thread_root, room)` interaction membership from durable `EVT` message facts (author, reply, direct mention, DM recipient), letting a bot/human read *only* threads they actually participate in — enforced consistently across timeline reads, search, realtime, files, and notifications!
- **Search & indexing:** Pluggable search contract over NATS request/reply (`ADR-055`), shipping bundled **Bleve v2.6.1** (`cli/internal/search/bleve/unit.go`). Crucially, `MessageSearchReadModel` **re-authorizes every search hit** against current ACLs before returning.
- **LiveKit voice/video (`cli/internal/core/livekit_call_permissions.go:13-55`):** External optional LiveKit binary (`examples/dockercompose/compose.yml`). **Smart security insight:** *"Expiring a token does not revoke an established session."* Chatto runs periodic `reconcileParticipantPermissions` scans (checking logical owners for companion screen-share publishers and revoking/updating tracks server-side!).
- **Deployment footprint:** Single Go executable (`chatto run`) with embedded NATS + embedded frontend (or Docker Compose: `chatto` + external `nats` + optional `livekit` + `caddy`). Note: zero Postgres needed, zero Redis needed.

#### How Agents Plug Into the Chat Server
1. **Stateless MCP `2026-07-28` (`ADR-085`, `docs/MCP-INTEROPERABILITY.md`):** Opt-in at `/mcp` (`[mcp].enabled = true`), thin adapter over standard application operations (no internal NATS subjects/cursors exposed). Human clients use OAuth Authorization Code + PKCE + CIMD (tested with Codex CLI `0.162.0` and MCP Inspector `2.9.0`; note doc explicitly records Claude Code `2.1.295` rejected due to localhost callback validation!). Bots authenticate with API keys under their deny-by-default allowlist + owner ceiling. Tool descriptions/instructions never interpolate untrusted user data.
2. **Bot accounts & dual webhooks (`ADR-083`, `ADR-097`, `ADR-123`):**
   - **Incoming webhooks (`ADR-083`):** ≤20 per bot, Slack-compatible JSON (`text`/`channel` + `body`/`room_id`/`create_thread`), show-once three-part URL (`botID + webhookID + secret`), HMAC verifier stored (never raw secret), throttled last-use telemetry in `RUNTIME_STATE`.
   - **Outbound webhooks (`ADR-097`, upgraded to durable `JOBS` queue in `ADR-123`):** ≤20 encrypted endpoints/bot, **no plaintext stored in queue** (re-fetches currently readable content at send time so retractions/revocations take effect!), public HTTPS only (loopback allowed for `localhost`/`*.localhost`), connection-time IP pinning (SSRF protection), zero redirects, 10 s timeout, 30-min backoff cap.
3. **Headless SDK (`@chatto/client`) & Runling (`packages/runling`, MIT):** External TypeScript bots (`examples/botto`, `examples/runling-bot`) consume the exact same ConnectRPC + WebSocket Protocol 4 surface as human UIs. `Runling` is a completely separate workflow/steering orchestrator package.

#### "Unplug All the AI" Litmus Test Assessment
- **Verdict: PASS (cleanest in cohort).**
- **Verified evidence:** `git grep -iE '(openai|anthropic|gemini|ollama|llm)' -- cli/go.mod cli/internal/core/` returned **zero matches**. Chatto's chat server, projections, NATS store, auth, search, and LiveKit calls have zero dependency on any LLM, prompt, token, or turn concept. Agents are strictly external principals (`bot` accounts, webhooks, MCP clients).

#### Licensing, Dependencies & Adopt-vs-Build Verdict for Theseus
- **Code compatibility:** Excellent — `AGPL-3.0-or-later` core, `Apache-2.0` client/shared Go libs/protos/docs, `MIT` Runling.
- **Verdict:** **Reject embedding Chatto server / replacing SQLite with NATS JetStream** (Go stack + no SQL joins + RAM projections vs SQLite local-first constraints). **Port algorithms & contracts (HIGH VALUE):**
  1. `message.read-interactions` fact-derived narrow thread ACLs (`ADR-082`) + deny-by-default bot permissions capped by owner ceiling (`ADR-080`).
  2. `RoomThreadingMode` 4-state enum (`REQUIRED | ENCOURAGED | ENABLED | DISABLED`).
  3. Separate durable event stream vs transient `PubSubEvent` (`ADR-094`) + minimal 5-frame realtime WS/SSE catch-up protocol (`snapshot | event | caught_up | heartbeat | close`).
  4. `message_post.{actorId}.{uuid}` HMAC-fingerprinted idempotency claim (30-min TTL, `ADR-117`).
  5. Periodic LiveKit participant permission reconciliation (if Theseus ever adds LiveKit).
  6. Thin stateless MCP endpoint design (`ADR-085`, treating room/message text strictly as untrusted data) + zero-plaintext outbound webhook queue (`ADR-097`/`ADR-123`).
  7. **`CHIEF` portable archive schema** (`ADR-119`, Apache-2.0 `schema/interchange/`).

---

### 3.2 MindRoom (`mindroom-ai/mindroom`, `mindroom-chat`, `mindroom-stack`)

**Provenance:** `mindroom` @ `f605cdb0ebea4687075c1a7e3184a2216b3dccf8` (444 ★); `mindroom-chat` @ `0aa434cba62be9ddd60d32868a96164c52ec2004` (**9 ★**); `mindroom-stack` @ `452a5c36e9fc4b31165381b0b55260971f874fdf` (**4 ★**).

> **Maturity & licensing caveat:** `mindroom-chat` (created 2026-11-07, **9 stars**) and `mindroom-stack` (**4 stars**) are very early-stage/low-adoption repositories despite high commit velocity. `mindroom-stack` has **no `LICENSE` file** (default copyright). `mindroom/saas-platform/` is **`BSL-1.1`** (change date `2030-02-06`). Only `mindroom` root and `mindroom-chat` are verified `Apache-2.0`.

*(Note: Tuwunel's core Rust/RocksDB Matrix server architecture was already audited in [2026-12-19-comms-federated-protocols.md](2026-12-19-comms-federated-protocols.md) and is not duplicated here. This section focuses strictly on what MindRoom adds as a real-world human+agent Matrix deployment.)*

#### Product & Conversation Surface
- **Three-repo split (`mindroom-stack/compose.yaml`):**
  1. **`mindroom-tuwunel`** (`ghcr.io/mindroom-ai/mindroom-tuwunel:latest`) — **custom fork** of the Rust Tuwunel Matrix homeserver (zero AI).
  2. **`mindroom`** (Python 3.13–3.14 / FastAPI) — AI agent runtime joining rooms as ordinary Matrix user accounts (`@mindroom_router:...`, per-agent users) via **`mindroom-nio==1.4.13`** (custom `matrix-nio` fork).
  3. **`mindroom-chat`** (React 19.3 + Jotai + vanilla-extract + `matrix-js-sdk` 45.2.0 + Rust crypto WASM + Capacitor 9 + Electron) — dedicated Matrix client built for human+agent rooms (web, iOS, Android, macOS, Linux).
- **How `mindroom-chat` customizes Matrix UX for human+agent rooms (`mindroom-chat/README.md`, `docs/architecture.md`, `src/app/`):**
  - **Threads-first "Compact view":** renders one filterable card per Matrix thread (status, sort, tags, search, pending tool-approval badges, resolved/snoozed states) instead of a noisy flat room timeline.
  - **50+ domain feature modules** in `src/app/`: `approvals`, `background-jobs`, `canvas` (sandboxed HTML canvases), `computer` (**noVNC** remote desktop panel), `connections`, `local-mindroom` (pairing), `models`, `quick-capture`, `schedules`, `subagents`, `threads`, `triggers`, `usage`, `calls` (MatrixRTC/LiveKit + transcription via `vad-web`/Silero/onnxruntime).
  - **Spec-level innovations (`docs/baspowers/specs/`):** inline thinking, inline compaction marker, fold finished agent work, secret card inline, jobs bar rich rows, thread model activity line, subagent reply cost, cross-room thread forks, thread summary index.

#### Underlying Chat Server Engineering & Verified Matrix Friction
MindRoom is the **best empirical evidence available** on what actually breaks when you build a rich AI workspace on top of Matrix + Tuwunel:

1. **Both server AND Python client SDK had to be forked:**
   - `mindroom-stack/compose.yaml:18-20` passes a **fork-only env var** `TUWUNEL_MINDROOM_OPENID_AUDIENCE=true` to bind OpenID tokens to MindRoom servers.
   - `mindroom/pyproject.toml:51` pins **`mindroom-nio[e2e]==1.4.13`** (`# Owned to-device transport requires the durable NIO API`).
   - `mindroom-chat/patches/` carries **7 `patch-package` patches**, including `matrix-js-sdk+45.2.0.patch`, `folds+2.7.3.patch`, `livekit-client+2.26.2.patch`, and `@tanstack+virtual-core+3.19.16.patch`.
2. **64 KB Matrix event limit breaks LLM replies:**
   - `src/mindroom/matrix/large_messages.py:1-5` uploads oversized JSON payloads as media sidecars and posts a compact preview pointer.
   - `src/mindroom/matrix/segmented_messages.py:1-7` splits long rich-text replies across multiple thread reply events (first event edits placeholder, subsequent events are thread replies).
3. **Streaming edits cause massive storage churn:**
   - `docs/architecture/matrix-event-journal-contracts.md:45-53` documents that MindRoom's Tuwunel fork added a **custom background job purging superseded `m.replace` edits** (24 h minimum age, hourly, 10,000-event batch) specifically to reclaim MindRoom's streaming edit churn.
4. **Silent relation-walk truncation in production (verified quote):**
   - `docs/architecture/matrix-event-journal-contracts.md:55-68` documents inconsistent `recursion_depth` semantics between Synapse, upstream Tuwunel, and the fork (depth 3 cap; fork caps at **32,768 related events / 262,144 relation rows**), and records a real bug: *"On one production thread a backwards walk returned 356 of 419 events and missed 26 of 99 edits, and every affected streamed reply was stored at its placeholder under a marker that called the thread whole."* MindRoom now performs direct-edit point refetches and versions walk markers.
5. **Per-device transaction deduplication:**
   - `matrix-event-journal-contracts.md:70-74`: Both Synapse and Tuwunel dedupe transaction IDs **per sending device**, not per token. MindRoom refuses to start rather than replace a missing/changed device because re-login breaks idempotent outbox retries.
6. **Sliding Sync blind spot:**
   - `matrix-event-journal-contracts.md:76-82`: Under Sliding Sync, rooms outside the active window never deliver complete state or interrupted-join observations, forcing MindRoom to explicitly subscribe every joined room whose state `nio` still awaits.
7. **Heavy custom event layer over vanilla Matrix (`src/mindroom/matrix/event_types.py:42-73`, `mindroom-chat/docs/architecture.md:325-326`):**
   - State events: `io.mindroom.background_jobs`, `io.mindroom.active_runs`, `io.mindroom.server` (service origin discovery), `io.mindroom.auto_approve`, `io.mindroom.accounts`, `io.mindroom.router` (steward binding), `io.mindroom.room_settings` (incl. `thread_mode`), `io.mindroom.agent_call`, `com.mindroom.thread.tags` (`resolved`, `snoozed` with `until`).
   - Timeline/ephemeral events: `io.mindroom.workflow` (live graph frames), `io.mindroom.workflow_run` / `workflow_question` (content keys), `io.mindroom.workflow_answer` / `workflow_control`, `io.mindroom.model_selection`, `io.mindroom.conversation`.
8. **Matrix alone isn't enough for workspace features:** `mindroom-chat/docs/architecture.md:3` states plainly that the client talks to **both** the Matrix homeserver AND the MindRoom backend's HTTP API directly for agent computers (noVNC), Connections, and Local MindRoom pairing.
9. **Empirical SQL cursor note:** `matrix-event-journal-contracts.md:41` documents that paging with `created_ts < ? OR (created_ts = ? AND logical_event_id < ?)` took **130 s vs 0.57 s** for row-value comparison `(created_ts, logical_event_id) < (?, ?)` at 1M messages on Postgres — a useful indexing reminder for Theseus SQLite queries too.
10. **Minor doc drift spotted:** `mindroom-chat/docs/architecture.md:7` still cites `matrix-js-sdk 45.1`, React Router 6, and Slate while `package.json` pins `matrix-js-sdk 45.2.0` and `react-router-dom 7.18.7`.

#### How Agents Plug Into the Chat Server
- **Clean separation:** Each agent is an ordinary Matrix user account (`@agent:server`) running inside `mindroom`, which splits identity into **physical sender**, **effective requester**, **acting requester**, and **batching owner** (`docs/architecture/bot-runtime.md:44-50`) and uses a durable local event journal + outbox (`matrix-event-journal-contracts.md:14-35`).
- Agents publish live run/job status to Matrix state slots keyed by their own user ID (`io.mindroom.active_runs`, `io.mindroom.background_jobs`), while room stewards enforce `thread_mode` and trust bindings (`io.mindroom.router`, `io.mindroom.accounts`).

#### "Unplug All the AI" Litmus Test Assessment
- **Verdict: PASS for the homeserver (`mindroom-tuwunel`); PARTIAL for the full MindRoom Chat product.**
- **Evidence:** Tuwunel is zero-AI and continues serving Matrix rooms/DMs/Spaces/E2EE/LiveKit calls with `mindroom` stopped. `mindroom-chat` also connects to any Matrix homeserver (`README.md:39`). However, its signature workspace panels (agent computers, Connections, pairing, workflows, approvals, jobs bar) require the `mindroom` Python backend, which bundles LLM SDKs (`anthropic`, `openai`, `google-genai`, `ollama`, `pyproject.toml:26-53`).

#### Licensing, Dependencies & Adopt-vs-Build Verdict for Theseus
- **Reject** adopting Tuwunel/Matrix as Theseus's core chat store, and **reject** copying from `mindroom/saas-platform/` (`BSL-1.1`) or `mindroom-stack` (unlicensed).
- **Design/UX inspiration only (`Apache-2.0`):**
  1. MindRoom Chat's **Compact threads-first card view** (thread title, tags, `resolved`/`snoozed`, pending approval badge) and **collapsible/folded agent work** UX ideas (for any future authorized UI work).
  2. Splitting requester identity (`physical_sender` / `effective_requester` / `acting_requester` / `batching_owner`) for multi-agent relay safety.
  3. **Avoid Matrix's pain points** in Theseus's native SQLite core: no 64 KB message cap, no edit-purge jobs for streaming (use dedicated `draft_opened`/`draft_patched`/`finalized`), no recursive DAG relation walks (use monotonic `seq` + flat `topic_id`/`root_id`), and row-value cursor pagination `(seq, ...)`!

---

### 3.3 Hazel (`MapleTechLabs/hazel`)

**Provenance:** `https://github.com/MapleTechLabs/hazel` @ `ba3ea98885d2b8137a54b6fafb8037b6ba0f5b8d` (2026-12-19), 763 ★.

> **CRITICAL LICENSE WARNING (`FSL-1.1-ALv2`):** GitHub API reports `NOASSERTION`. Direct verbatim inspection of root `LICENSE` (lines 1–105) confirms **Functional Source License, Version 1.1, ALv2 Future License (`FSL-1.1-ALv2`)**, Copyright 2026 David Granzin. It permits internal/non-commercial research/education/professional-services use, **explicitly prohibits Competing Use** (offering a commercial product/service that substitutes for or offers substantially similar functionality), and grants **Apache-2.0 only on the 2nd anniversary** of each version's release date. Because Theseus is distributed publicly under **AGPL-3.0**, **do NOT copy or port code from Hazel** — design/architecture study only (flag for legal review).

#### Product & Conversation Surface
- **Slack-style developer team chat (`hazel.sh`):** Organizations → Sections → Channels (`public`, `private`, `thread`, `direct`, `single` in `packages/db/src/tables/channels.ts:12`), single-level threads (`NestedThreadError` in `apps/backend/src/routes/api-v1/bots.http.ts:13` — thread rows live as `type = "thread"` channels linked via `parentChannelId` / `threadChannelId`), customer-connect shared channels (`connect_conversations`, `customers-object.ts`), reactions, pins, presence/typing, notifications with mute-until & level (`all | mentions | nothing`), custom emojis, RSS/GitHub/Linear/Slack integrations, and voice calls (floating/surface overlay, **not** a route or dialog — `docs/voice-call-view.md:5-14`).
- **Frontend stack:** Effect UI (`@effect/ui`, Elm-style Model/Message/update/view), Vite, TailwindCSS v4, ProseMirror composer, **TanStack DB** reactive collections hydrated over WebSockets (`libs/effect-db-collection`).

#### Underlying Chat Server Engineering
- **Durable Object-per-entity architecture (`infra/README.md:5-16`):** Cloudflare Workers deployed with **Alchemy v2** (`alchemy.run.ts`). Data partitions across SQLite-backed Durable Objects via `@maple-dev/effect-orm/sqlite`:
  - **`OrgObject`** (org metadata, sections, DM last-message feed, `assistant_threads`/`assistant_items`/`assistant_followers`, bot install grants)
  - **`ChannelObject`** (messages, reactions, members, pins, thread projections, `message_agent_marks`)
  - **`UserObject`** (user-scoped state/notifications)
  - **`CustomersObject`**, **`MessageLive`** (live streamed embeds), **`RateLimiter`**, **`BotGateway`** (`apps/bot-gateway`: per-bot DO with SQLite event log relaying bot WebSockets!), **`DiscordGateway`**
  - **D1 `DIRECTORY_DB`** (users, auth, bots, routing indexes, OAuth/agent grants, email inboxes)
  - **R2** (uploads; MinIO stand-in in local `docker-compose.yaml`)
- **Standout sync pattern — SQLite trigger-based `_changes` log (`packages/sync-do/src/changes.ts:1-80`):**
  - Installs `AFTER INSERT / UPDATE / DELETE` triggers on every tracked table automatically appending `(seq INTEGER PRIMARY KEY AUTOINCREMENT, tbl, pk, op, at)` to `_changes`. Repository code never manually remembers to publish events!
  - Tracks `changes.floor` retention pruning (`DEFAULT_RETENTION = { keepLatest: 50_000, maxAgeMs: 7d }`); clients sending `since <= floor` must resync from snapshot.
- **Transactional `_outbox` + `_inbox` (`packages/sync-do/src/outbox.ts:1-58`):** Cross-object effects commit inside the caller's SQLite transaction (`id, target, kind, payload, attempts, next_at, last_error, status`), deliver in-order per `target` with alarm backoff, and receivers dedupe via `_inbox(key, at)`.
- **Generic streaming & interactive card schema (`packages/db/src/tables/messages.ts:36-78`):**
  - `MessageEmbed` supports **`liveState: { enabled: true, cached?: { status: "idle"|"active"|"completed"|"failed", data, text, progress, error } }`** backed by `MessageLive` Durable Object while streaming, writing `cached` on finalize!
  - Also supports **`html: { renderId, title, height }`** (sandboxed HTML embed) and **`actions[]`** buttons (`message.interact`).
- **ACLs & auth:** Policy modules in `apps/backend/src/policies/*.ts` (`channel-policy`, `message-policy`, `bot-policy`, `attachment-policy`, etc.) + `channelAccessTable` (`packages/db/src/tables/channel-access.ts`). Hazel auth (`@hazel/auth`), directory-backed sessions.

#### How Agents Plug Into the Chat Server
1. **External Bots API & `BotGateway` (`apps/backend/src/routes/api-v1/bots.http.ts`, `libs/bot-sdk`, `apps/bot-gateway`):** Bots have `apiTokenHash`, `scopes`, `installRedirectUris`, `mentionable`, and `allowedIntegrations` (`packages/db/src/tables/bots.ts:8-30`). A dedicated `BotGateway` DO maintains a per-bot SQLite event log for reliable bot WebSocket delivery. Also supports SSE bot commands (`bot-commands.sse.ts`, 25 s heartbeat).
2. **User-delegated MCP Server (`apps/backend/src/routes/mcp/route.ts:1-30`, `tools/index.ts`, `packages/db/src/tables/agents.ts`):**
   - Stateless Streamable HTTP at `POST /mcp` (protocol versions `2025-11-25`, `2025-06-18`, `2025-03-26`, 14 MB body cap for base64 uploads).
   - OAuth dynamic registration (RFC 7591 public PKCE clients) **and** personal access tokens; stores **SHA-256 hashes only** and marks rotated refresh tokens **`spent`** to detect replay/theft per **RFC 9700 §4.14.2**!
   - **Acting-as-user + transparent attribution:** MCP tools call the exact same RPCs/object methods under `CurrentUser` (scopes only limit visible tools), while carrying `CurrentAgent` so written messages record **`message_agent_marks`** rendering `"via <agent>"`!
3. **Side-panel Assistant decoupled from chat (`docs/assistant.md`, `packages/db/src/tables/assistant.ts`):** `assistant_threads` (`private | organization`), `assistant_items` (`user | assistant | reasoning | tool | question | approval | notice`, denormalizing `ownerId` + `visibility` to avoid sync joins), and `assistant_followers` (cursor/alarm state, never synced). Currently `engine = "t3code"` — delegates over MCP to the user's linked T3 Code environment rather than running an LLM inside Hazel.

#### "Unplug All the AI" Litmus Test Assessment
- **Verdict: PASS (core chat).**
- **Verified evidence:** `git grep -n "@effect/ai" -- apps/ packages/ libs/ bots/` returned **zero matches** (even though `@effect/ai-openrouter` sits in the root workspace catalog!). Core channels, DMs, threads, attachments, reactions, pins, presence, bots, webhooks, and voice work with zero AI. The optional `assistant` panel delegates externally to T3 Code.

#### Licensing, Dependencies & Adopt-vs-Build Verdict for Theseus
- **Verdict:** **Reject runtime/stack** (tight Cloudflare Workers/DO/D1/R2/Alchemy lock-in) and **DO NOT copy/port source code** (`FSL-1.1-ALv2` non-OSI, AGPL-3.0 incompatible until +2 years).
- **Clean-room concepts worth noting independently:**
  1. **SQLite `AFTER INSERT/UPDATE/DELETE` trigger → `_changes` log** + `AUTOINCREMENT seq` + `changes.floor` retention pruning + snapshot fallback (extremely natural fit for Theseus's SQLite WAL event log!).
  2. **Same-TX `_outbox`/`_inbox`** table for reliable async side-effects.
  3. **RFC 9700 `spent` refresh-token theft detection** on agent OAuth grants + `"via <agent>"` provenance mark when an agent acts on behalf of a human.
  4. **`liveState` (`idle | active | completed | failed` + finalized `cached` snapshot)** pattern for streaming message cards.
  5. **Call UI as non-route overlay surface** preserving draft/scroll state underneath (`docs/voice-call-view.md`).

---

### 3.4 Fluxer (`fluxerapp/fluxer`)

**Provenance:** `https://github.com/fluxerapp/fluxer` @ `c845d61dbaa2284d5d54b3b3ea75da1c1a0de5b4` (2026-12-20), **11,785 ★**.

*(Note: Discord-shaped Rust server Stoat/Revolt was already audited in [2026-12-19-comms-team-messaging.md](2026-12-19-comms-team-messaging.md). This section highlights Fluxer's architecture and specifically contrasts its operational footprint vs Stoat/Revolt.)*

#### Product & Conversation Surface
- **Discord-style communities & VoIP:** Guilds → Categories → Text/Voice/Stage/Forum/Media channels → **Threads** (public, private, announcement), DMs, saved messages, polls, audit logs, custom emojis/stickers, expressions, link unfurling, GIFs, entrance sounds, Web/Desktop (Electron + extensive native Rust desktop hooks in `Cargo.toml:21-40`)/iOS/Android.
- **Additional open-protocol hooks:** Built-in **ActivityPub** actor/WebFinger endpoints (`fluxer_api/src/api/activity_pub/ActivityPub.ts`) and **Bluesky** integration (`operator/bluesky.mdx`).

#### Underlying Chat Server Engineering
- **Unusual polyglot architecture collapsed into `fluxerd` (`fluxer_docs/src/content/docs/operator/how-it-works.mdx`):**
  - **`fluxerd`** (`fluxer_server`, Rust) — process supervisor embedding **Caddy** (TLS edge, auto Let's Encrypt even for public IPv4/IPv6, or self-signed CA with QR code!) and **NATS** (internal message queue).
  - **`fluxer_api`** (Node/TS) — HTTP API + background worker.
  - **`fluxer_gateway`** (**Gleam on Erlang/BEAM** + Rust crates `perm_core` & `ml_core`) — stateful WebSocket gateway! Sizes up to 16 threads, supports `zstd-stream` compression, sharding (`1..16,384` shards, `2,500` guilds/bot shard).
  - **`rust` 8-in-1 service binary** — consolidates `users`, `messages`, `admin`, `app_proxy`, `gifs`, `media_proxy`, `push`, and `unfurl` into one process (`fluxer_messages` handles mention extraction & reaction count stores; `fluxer_snowflakes` mints 64-bit string IDs).
  - **Optional sidecars bundled inside image:** **Meilisearch** (disable with `FLUXER_SEARCH_ENGINE=none`), **LiveKit** (disable with `FLUXER_LIVEKIT_ENABLED=false`).
  - **`fluxer_rexctl`** (Go) — self-host installer/manager CLI (`install`, `status`, `migrate`).
- **Dual-backend storage engineering (notable!):** Cloud deployments target **Cassandra/ScyllaDB** (`CassandraTableDsl.ts`, CDC write capture), while **self-hosted deployments run PostgreSQL 17 through a Cassandra-compatible KV query executor** (`fluxer_api/src/api/database/PostgresKvQueryExecutor.ts` + fuzz/parity tests!). **New installs drop Valkey and SeaweedFS:** KV/rate-limits live in Postgres, uploads default to `FLUXER_STORAGE_BACKEND=filesystem` (S3 optional).
- **Gateway protocol & replay (`fluxer_docs/src/content/docs/gateway/overview.md`, `limits-and-rate-limits.md`, `event-filtering.md`):**
  - Discord-v1-like JSON opcodes (`1` Heartbeat, `2` Identify, `6` Resume, `7` Reconnect, `9` Invalid Session, `10` Hello), **16,384-byte** client payload limit, **41,250 ms** heartbeat / **45,000 ms** timeout, **60,000 ms** resume window.
  - **Replay buffer:** **4,096 Dispatch events / ~16 MiB** per session (compare Mattermost's 128-event `deadQueue` and Stoat's 0-replay PubSub!).
  - **No gateway intents:** Fluxer ignores `intents` on Identify and instead uses `Lazy Request` subscriptions, `ignored_events`, `CHANNEL_THREADS` session flag (`1 << 2`), and **Active vs Passive guilds** (guilds >250 members stay passive sending 30 s `Passive Updates` until focused; bots are never passive).
- **Permissions (`fluxer_docs/src/content/docs/http-api/permissions.mdx`, `fluxer_gateway/rust/crates/perm_core/`):**
  - Discord-shaped **57+ bit permission bitfield** (`1 << 0` `CREATE_INSTANT_INVITE` … `1 << 56` `SEE_VOTES_ON_ANONYMOUS_POLLS`), with `SEND_MESSAGES_IN_THREADS` (`1 << 38`), `MANAGE_THREADS` (`1 << 34`), and **incremental Rust bitset evaluation** (`perm_core/src/bits.rs`, `diff.rs`, `budget.rs`, fuzz tests).
  - Note **feature-gated thread bits** cleared for clients without `CHANNEL_THREADS`.
- **Operational footprint vs Stoat/Revolt (verified from `requirements.mdx` & `how-it-works.mdx`):**
  - **Fluxer:** **1 Docker container** (`deploy/docker/compose.yaml`, `ghcr.io/fluxerapp/fluxer`), **2 CPU / 20 GB disk / 2 GB RAM min (4 GB busy; ~550 MiB idle with voice + search on!)**, Helm requests 1 GiB / limits 3 GiB, up to 39 PG connections. Limitation: *"one process tree and can't run as two copies, and it can't grow past one machine."*
  - **Stoat/Revolt** *(from [2026-12-19-comms-team-messaging.md](2026-12-19-comms-team-messaging.md))*: **6+ Compose services** (MongoDB `--replSet rs0`, KeyDB/Redis, RabbitMQ 4, Silo/MinIO, Maildev, optional LiveKit) + multiple Rust binaries.
  - **Comparison verdict:** Fluxer is **dramatically easier to self-host than Stoat/Revolt** despite its Gleam+Rust+Node+PG+Meilisearch+LiveKit internals — because `fluxerd` hides the wiring, drops Valkey/SeaweedFS, and embeds Caddy+NATS. However, Fluxer **still lacks SQLite compatibility** and carries a much heavier footprint than Theseus's single Python/SQLite process.

#### How Agents Plug Into the Chat Server
- **Applications & Bots (`fluxer_docs/src/content/docs/http-api/applications.mdx`, `fluxer_api/src/api/bot/`):** Up to 25 apps/user; OAuth2 client + 1 bot user (`bot_id == app_id`). Raw bot token auth (`Bot <token>`), `GET /v1/gateway/bot` sharding. Bots automatically get `CHANNEL_THREADS` and active-guild delivery (never passive).
- **Strong bot safety invariants (verified):**
  - **`BotOwnerStanding` (`fluxer_api/src/api/bot/tests/BotOwnerStanding.test.ts`):** bot tokens follow their owner's account standing (flags/bans propagate to bots!).
  - **`canAuthorizeBotInvite` (`BotPermissionUtils.ts:17-34`):** non-admin inviters (`MANAGE_GUILD`) cannot grant permissions they do not themselves hold (`(requested & ~userPermissions) === 0n`).
- **Incoming webhooks (`fluxer_api/src/api/webhook/`):** Built-in transformers for GitHub (commits/PRs/issues/checks), Instatus, Libredesk, SendGrid/Sweego, plus channel-follow announcement webhooks.
- **No built-in MCP server or AI runtime** verified in inspected docs/API tree.

#### "Unplug All the AI" Litmus Test Assessment
- **Verdict: PASS.**
- **Verified evidence:** `git grep -iE '(openai|anthropic|gemini|ollama)' -- fluxer_api/package.json Cargo.toml fluxer_api/src/api/` returned **zero matches**. Pure human/bot messaging & VoIP implementation.

#### Licensing, Dependencies & Adopt-vs-Build Verdict for Theseus
- **Code compatibility:** `AGPL-3.0-or-later` matches Theseus (exclude `fluxer_static/` `CC BY-SA 4.0` artwork and respect trademarks).
- **Verdict:** **Reject embedding/running Fluxer as Theseus's core** (polyglot PG/Gleam/Rust/Node stack, single-machine supervisor, Discord-community shape rather than workspace-object/topic-first chat). **Port specific designs (moderate value):**
  1. **Gateway replay buffer sizing & close-code taxonomy** (4,096 events / 16 MiB, 60 s resume, explicit `4007`/`4008`/`4009` close codes).
  2. **Active vs passive room subscriptions** (30 s coalesced summary updates for unfocused large rooms).
  3. **`BotOwnerStanding`** + **`canAuthorizeBotInvite` permission-ceiling** invariants.
  4. **Operator UX lesson:** consolidating optional sidecars behind a clean supervisor with local filesystem uploads default and self-signed IP-address TLS (`rexctl` pattern) if Theseus ever ships a multi-binary bundle.

---

## 4. Intra-Cluster Comparison & Deduplication Matrix

| Dimension | **Chatto** (`chattocorp/chatto`) | **MindRoom + Chat** (`mindroom-ai/*`) | **Hazel** (`MapleTechLabs/hazel`) | **Fluxer** (`fluxerapp/fluxer`) |
| --- | --- | --- | --- | --- |
| **Root License (verified)** | `AGPL-3.0-or-later` + `Apache-2.0` carve-outs + `MIT` (`runling`) | `Apache-2.0` (`mindroom` root, `mindroom-chat`); **`BSL-1.1`** (`saas-platform/`); **NO LICENSE** (`mindroom-stack`) | **`FSL-1.1-ALv2`** (non-OSI; ALv2 after 2 yrs!) | `AGPL-3.0-or-later` (`CC BY-SA 4.0` artwork in `fluxer_static/`) |
| **Maturity / Stars** | 3,036 ★ (Apr 2026; very active, 130+ ADRs) | 444 ★ backend / **9 ★ chat** / **4 ★ stack** | 763 ★ (Apr 2025; active) | **11,785 ★** (Jan 2026; very active) |
| **Primary Data Store** | **Embedded NATS JetStream** (`EVT` + KV + ObjectStore; **zero SQL**) | **RocksDB** (forked `mindroom-tuwunel` Matrix homeserver) | **SQLite** (per-DO via `@effect/sql-sqlite-do`) + **D1** + R2 | **PostgreSQL 17** (PG-KV emulation) or Cassandra/ScyllaDB + FS/S3 |
| **Search Engine** | Pluggable **Bleve v2** over NATS request/reply (re-ACL'd hits) | Matrix server search (broken if E2EE on) | Org search feed (SQLite DO) | **Meilisearch** (optional; `none` disables) |
| **Sync / Realtime Transport** | Binary WS Protocol 4 (`snapshot \| event \| caught_up \| heartbeat \| close`); `EVT` vs `PubSubEvent` | Matrix `/sync` & Sliding Sync (MSC4186) + `mindroom-nio` fork | DO WebSocket + **SQLite trigger `_changes` log** → TanStack DB | **Gleam/BEAM WS Gateway** (`zstd-stream`, 4,096/16 MiB replay, 60 s resume) |
| **Thread / Topic Model** | **4-mode `RoomThreadingMode`** (`REQUIRED \| ENCOURAGED \| ENABLED \| DISABLED`) | Matrix `m.thread` + Compact card view + `com.mindroom.thread.tags` | Single-level `type = "thread"` channel (`NestedThreadError`) | Discord-style public/private/announcement threads + forum posts |
| **ACL / Permission Model** | Scoped opaque perms, `message.read`, **fact-derived `message.read-interactions`**, deny-by-default bots capped by owner | Matrix Power Levels + `io.mindroom.router` binding | Policy modules + `channel_access` + acting-as-user MCP scopes | 57+ bit Discord bitfield (Rust `perm_core`), `BotOwnerStanding`, invite ceiling |
| **Voice / Media** | Optional **LiveKit** (+ periodic permission reconciliation) | MatrixRTC / **LiveKit** + call transcription | Voice overlay surface (non-route) | Bundled optional **LiveKit** (ports 7881/7882) |
| **Agent / Bot Plug-in Surface** | Stateless **MCP `2026-07-28`**, `@chatto/client`, incoming/durable outbound webhooks | Agents = ordinary Matrix users + `io.mindroom.*` state events + HTTP side-API | `BotGateway` DO + WS/SSE, user-delegated **MCP** (`message_agent_marks`, RFC 9700), T3 Code assistant | Discord-style Bot tokens (`Bot <tok>`), sharded Gateway, incoming webhooks; **no MCP** |
| **Self-Host Footprint** | **1 Go binary** (+ optional LiveKit) — leanest server in cohort | 3 containers (`mindroom-tuwunel` + `mindroom` + `mindroom-chat`) | **Cloudflare Workers/DO/D1/R2** (Alchemy; not single-node local) | **1 container** (`fluxerd`), 2 CPU / 2 GB RAM min (~550 MiB idle) |
| **"Unplug All the AI" Test** | **PASS** (zero LLM imports) | **PASS** (Tuwunel) / **PARTIAL** (Chat UX panels) | **PASS** (core chat; zero `@effect/ai` imports) | **PASS** (zero LLM imports) |
| **Top Lesson for Theseus** | `message.read-interactions`, 4-mode threading, durable vs pubsub split, MCP `2026-07-28` | Real-world Matrix friction proves **do not use Matrix as internal core**; Compact thread UX | SQLite trigger `_changes` log + same-TX `_outbox`/`_inbox` + `liveState` cards (concept only!) | Single-container supervisor ergonomics vs Stoat; 4k replay buffer; `BotOwnerStanding` |

### Deduplication vs Earlier Research
- **Vs [Tinode / Zulip / Matrix](2026-12-19-comms-synthesis.md):** Chatto is the first inspected platform to **prove embedded NATS JetStream as sole database** *and* to implement **fact-derived `message.read-interactions`** (no per-thread RBAC bloat). Hazel adds **automatic SQLite trigger `_changes` capture** (contrasting Tinode's manual app writes and Theseus's planned transactional event log).
- **Vs [Stoat / Revolt](2026-12-19-comms-team-messaging.md):** Fluxer matches Stoat's Discord-shaped UX and adds `CHANNEL_THREADS`, 4,096-event replay, `BotOwnerStanding`, and a **1-container `fluxerd` bundle** (replacing Stoat's 6-service MongoDB RS / KeyDB / RabbitMQ / MinIO setup).
- **Vs [Tuwunel](2026-12-19-comms-federated-protocols.md):** MindRoom contributes **empirical production failure modes** of Tuwunel under AI streaming workloads (edit purging, 64 KB limit, relation-walk truncation, fork drift).

---

## 5. Open Questions & Verification Notes

### Exact Checks Performed
- Shallow blobless clones (`git clone --depth 1 --filter=blob:none --no-checkout`) + `git rev-parse HEAD` + `git log -1` for all 6 repos; `gh api repos/<owner>/<repo>` metadata verified on 2026-12-20 UTC.
- Root `LICENSE` / `NOTICE` / `LICENSING.md` / `REUSE.toml` read verbatim for `chatto`, `mindroom`, `mindroom-chat`, `mindroom/saas-platform`, `hazel`, `fluxer`, and `fluxer/fluxer_static`; confirmed absence of `LICENSE` in `mindroom-stack`.
- Negative LLM-import greps verified:
  - `chatto`: `cli/go.mod`, `cli/internal/core/` → 0 matches for `openai|anthropic|gemini|ollama|llm`
  - `chatto`: `cli/`, `pkg/`, `go.work` → 0 matches for `sqlite`
  - `hazel`: `apps/`, `packages/`, `libs/`, `bots/` → 0 matches for `@effect/ai`
  - `fluxer`: `fluxer_api/package.json`, `Cargo.toml`, `fluxer_api/src/api/` → 0 matches for `openai|anthropic|gemini|ollama`
- Temporary clone directory `/tmp/agent-chat-apps/modern-selfhosted/` removed after writing this report.

### Runtime Unknowns (Not Measured — Static Reading Only)
- **Chatto:** Actual RAM/disk footprint of embedded NATS JetStream + in-memory projections + Bleve under 100k–1M messages (no load test run). Exact contents of `ADR-123` job-pool retries/dead-letter handling beyond its header and `ADR-097` cross-reference.
- **MindRoom:** Exact diff between `mindroom-ai`'s private/external `mindroom-tuwunel` fork and upstream `matrix-construct/tuwunel` `v2.1.1` (not cloned — only `mindroom-stack` env vars and `mindroom` contract docs inspected).
- **Hazel:** Whether `hazel.sh` self-hosting (`customer-deploy`) has any runtime cost or Cloudflare plan prerequisites beyond Workers Paid mentioned in `docs/self-hosting.md:62`; exact schema of `message_agent_marks` (referenced in `agents.ts` docstring and `agent-marks.test.ts` — definition file not located in `packages/db/src/`).
- **Fluxer:** Exact behavior of `PostgresKvQueryExecutor.ts` under high concurrent write contention vs native Cassandra/ScyllaDB; whether `fluxer_api/src/api/activity_pub/` is enabled by default or experimental.

### Legal Review Flags
1. **`MapleTechLabs/hazel` (`FSL-1.1-ALv2`):** **HIGH PRIORITY** — Non-OSI source-available license prohibiting Competing Use until the 2-year conversion to `Apache-2.0`. Confirm with counsel before referencing any implementation detail closely; **no code/file copying permitted**.
2. **`mindroom-ai/mindroom` (`saas-platform/LICENSE`, `BSL-1.1`):** Source-available carve-out (`Change Date: 2030-02-06`). Keep strictly isolated from any Apache-2.0 review of `mindroom`.
3. **`mindroom-ai/mindroom-stack` (no `LICENSE` file):** Unlicensed ("all rights reserved"). Do not copy Compose snippets or scripts without upstream license clarification.
4. **`chattocorp/chatto` (`AGPL-3.0-or-later` + `Apache-2.0` + `MIT`) & `fluxerapp/fluxer` (`AGPL-3.0-or-later` + `CC BY-SA 4.0` artwork):** Both compatible with Theseus `AGPL-3.0` on code terms; respect trademark notices (`NOTICE` in Chatto, `governance#name-and-marks` in Fluxer) and exclude `fluxer_static/` artwork and `mu-social.svg`. Confirm exact `-or-later` compatibility and `NOTICE` attribution requirements with legal counsel before porting any code verbatim.

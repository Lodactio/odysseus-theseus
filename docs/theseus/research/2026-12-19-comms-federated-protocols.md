# Federated & Modular Messaging Protocols: Architecture Research for Odysseus-Theseus

- **Date:** 2026-12-19
- **Theseus baseline:** `efeee73bca4eef0f0250f584bcd2d87836261401` (`dev`) — license **AGPL-3.0**, stack Python / FastAPI / SQLAlchemy / SQLite + vanilla ES-module JS, local-first / self-hosted
- **Status:** Research only — no application code, dependencies, UI, or decisions modified
- **Scope:** Evaluate Matrix (`synapse`, `element-web`, `matrix-js-sdk`, `matrix-rust-sdk`, `tuwunel`, `continuwuity`), Tinode (`tinode/chat`), XMPP / Prosody + core RFCs/XEPs, and adoptable Python ecosystem libraries (`matrix-nio`, `mautrix-python`, `slixmpp`) as foundational communication architectures serving humans, autonomous agents, and collaborative multi-agent workflows (not assuming a linear 1:1 user-assistant transcript).
- **Legal disclaimer:** License observations below reflect direct inspection of repository `LICENSE`/`COPYING` files, `README` notices, and file-level SPDX headers on 2026-12-19. They are **not legal advice** and do not certify legal compliance; every copyleft compatibility, tri-licensing, CLA, or dual-license question is flagged for qualified legal review.

---

## 1. Sources & Licensing Table

All repositories were inspected via shallow sparse clones in `/tmp/comms-research/federated-protocols/` (cleaned up after writing). Live protocol metadata was fetched from `hg.prosody.im`, `codeberg.org`, `prosody.im`, and `xmpp.org` on 2026-12-19.

| Target | Repo / Spec URL | Pinned SHA / Version (Access: 2026-12-19) | Verified Root License & Carve-Outs | Primary Stack / Language | Portability vs Theseus (AGPL-3.0) |
| --- | --- | --- | --- | --- | --- |
| **Synapse** | `https://github.com/element-hq/synapse` | `2c2045facfb70de89bbaf98ab8d7f46bd4e6151a` (`v1.167.1`, 2026-12-18) | **Dual:** `AGPL-3.0-or-later` (`LICENSE-AGPL-3.0`, `README.rst:109-115`) OR paid commercial (`LICENSE-COMMERCIAL`). Note: older Apache-2.0 lineage remains noted in file headers (e.g., `synapse/state/v2.py:14-18`). | Python ≥3.11 + Twisted + Rust (`setuptools_rust` / PyO3 workspace in `rust/`) + Postgres / SQLite | Same license family (AGPL-3.0); heavy runtime — prefer protocol/sidecar or algorithm port. Flag dual-license terms if redistributing forks. |
| **Element Web** | `https://github.com/element-hq/element-web` | `adb3e4fb7495e504881cae9c4e9d9fc62dc2f42f` (2026-12-18) | **Tri-licensed:** `LICENSE-AGPL-3.0`, `LICENSE-GPL-3.0`, `LICENSE-COMMERCIAL`. **Discrepancy flagged:** `README.md:110-112` states "version 3... or any later version" (`-or-later`), whereas source headers (e.g., `SpaceStore.ts:5`, `ElementWidgetCapabilities.ts:5`) state `SPDX-License-Identifier: AGPL-3.0-only OR GPL-3.0-only OR LicenseRef-Element-Commercial`. | TypeScript / React monorepo (`apps/web`, `apps/desktop`, pnpm) | Compatible under AGPL-3.0 **only after legal review** of `-only` vs `-or-later` header mismatch; UI stack diverges from Theseus vanilla ESM. |
| **matrix-js-sdk** | `https://github.com/matrix-org/matrix-js-sdk` | `dc96b8814c2216a54b7937447ffc43d11446acbe` (`v45.4.0`, 2026-12-18) | **`Apache-2.0`** (`LICENSE`, `package.json: "license": "Apache-2.0"`). (Note: Element's Sept 2024 blog discussed moving client SDKs to AGPL, but the verified repo root at this SHA remains Apache-2.0.) | TypeScript / JS + WASM Rust crypto (`src/rust-crypto/`) | Apache-2.0 → AGPL-3.0 compatible (one-way; confirm notice preservation). |
| **matrix-rust-sdk** | `https://github.com/matrix-org/matrix-rust-sdk` | `9d1a09c7908597a9f5180804d3ebe147d0a7f0b3` (2026-12-18, `rust-version = "1.96"`) | **`Apache-2.0`** (`LICENSE`, source headers) | Rust (Tokio, Ruma, `eyeball`/`imbl`, `vodozemac`) | Apache-2.0 → AGPL-3.0 compatible; Rust core requires FFI/WASM/sidecar bridge from Python/vanilla JS. |
| **Matrix Spec Proposals** | `https://github.com/matrix-org/matrix-spec-proposals` | `e0a9359671ada422a37fd73515dd3c76800e80cf` (2026-12-19) | Specification repo (Apache-2.0 spec text; not inspected line-by-line for every MSC) | Markdown MSC specs (MSC3440, MSC3575, MSC4186, MSC4289, MSC4297) | Open protocol design primitives — implement freely. |
| **Tinode (`tinode/chat`)** | `https://github.com/tinode/chat` | `fd8801cdea3f2984008b0cdf38a253060515ce04` (2026-11-22) | **Split:** Server is **`GPL-3.0`** (`LICENSE`, `README.md:3`). Clients (Android/iOS/Web/gRPC) stated **`Apache-2.0`** (`README.md:3`). Media/icons carry CC0/CC BY-SA 3.0/Apache-2.0 (`README.md:174-176`). Requires CLA (`docs/CLA.md`). | Go (server, WebSocket/long-poll/gRPC) + Protobuf (`pbx/model.proto`) + MySQL/Postgres/MongoDB/RethinkDB | **Flag legal review:** GPL-3.0 vs AGPL-3.0 linking/code copying requires careful `-or-later` / Section 13 analysis. Safe to port *ideas/schema* independently or integrate as separate process. |
| **Prosody IM** | `https://hg.prosody.im/trunk` (live; note `fastmailops/prosody` GH mirror is stale from 2013-07-30) | Changeset `5447c0d4c0108eb5e5a47c9004f1ec2e2c80bbff` (2026-12-18); latest release tag **`13.0.9`** (`d219997d8121de3449a26833615921add979887b`, 2026-12-18) | **`MIT`** (`COPYING` fetched live; non-core community modules may vary — check individually). Docs site `cc-by-sa`. | Lua (event-driven modular server; `internal` file store or SQL) | MIT is fully compatible with AGPL-3.0; ideal lightweight sidecar or reference. |
| **XMPP RFCs / XEPs** | `https://xmpp.org/extensions/` | Live index accessed 2026-12-19 (exact XEP versions & statuses tabulated in §3.4) | Open IETF RFCs & XSF XEPs | XML stanza streams over TCP / WebSocket (RFC 7395) / BOSH | Open protocol standards — reuse primitives freely. |
| **Tuwunel** | `https://github.com/matrix-construct/tuwunel` | `c279f2e5e2f359be3ae3aa1d1b02b52e47a04bec` (`v2.1.1`, 2026-12-17) | **`Apache-2.0`** (`LICENSE`, `Cargo.toml: license = "Apache-2.0"`) | Rust (edition 2024, Axum 0.8, Ruma, **RocksDB-only** via `rust-rocksdb`) | Apache-2.0 compatible; deploy as Matrix homeserver sidecar instead of embedding. |
| **Continuwuity** | `https://forgejo.ellis.link/continuwuation/continuwuity` (mirror: `https://github.com/continuwuity/continuwuity`) | `47256752cfe15e4a3465bd956f2f280b6a61837e` (`v26.11.1`, 2026-12-18) | **`Apache-2.0`** (`LICENSE`, `Cargo.toml:11`) | Rust (edition 2024, Axum, Ruma, **RocksDB-only** via `rust-rocksdb-zaidoon1`) | Apache-2.0 compatible; sidecar alternative to Synapse/Tuwunel. |
| **matrix-nio** | `https://github.com/matrix-nio/matrix-nio` | `2c13bf1aa91ab45a6371ded01e32a1a9bd1b6cfc` (`v0.26.0`, 2026-12-16) | **`ISC`** (`LICENSE.md`) + **4 files under `Apache-2.0`** (`apache_license.txt`; headers in `src/nio/crypto/attachments.py:6`, `key_export.py:5`, `src/nio/store/models.py:6`, `database.py:6`). | Python ≥3.10, sans-I/O core + `aiohttp` asyncio layer, optional `vodozemac>=0.9.0.post2` (`pyproject.toml:35-40`) | Very compatible (ISC + Apache-2.0 → AGPL-3.0). Direct Python dependency candidate for Matrix client/bot adapters. |
| **mautrix-python** | `https://github.com/mautrix/python` | `45be0874579c21ffbd10473d456b3e04cad65ccb` (`v0.21.2`, 2026-11-27) | **`MPL-2.0`** (`LICENSE`, `setup.py:42`) | Python ≥3.10, `aiohttp`, `attrs`, `yarl`; E2EE extra still pins deprecated `python-olm` (`setup.py:5`) | MPL-2.0 file-level copyleft is generally compatible with AGPL-3.0 when unmodified (confirm legal review). Maintenance shifted toward `mautrix-go` (documented 2024-06). |
| **Slixmpp** | `https://codeberg.org/poezio/slixmpp` (GH `poezio/slixmpp` archived 2024-01-10) | Live `pyproject.toml` fetched from Codeberg 2026-12-19 (archived GH mirror `7a0fb970833c778ed50dcb49c5b7b4043d57b1e5`) | **`MIT`** (`LICENSE` verified live on Codeberg & archived GH; GH copy also lists bundled BSD-3-Clause `dateutil`, `fixed_datetime`, `python-gnupg`, MIT `SUELTA`) | Python **≥3.13** (`pyproject.toml` on Codeberg!), `aiodns`, `setuptools-rust` build | MIT is fully compatible with AGPL-3.0; **watch Python ≥3.13 floor** against Theseus runtime. |

---

## 2. Executive Summary

Evaluating these three protocol families side-by-side reveals a sharp, non-obvious architectural axis that matters far more for Odysseus-Theseus than UI chat features: **where ordering and state authority live**.

1. **Matrix (`synapse`, `tuwunel`, `continuwuity`, `matrix-rust-sdk`, `matrix-js-sdk`) — Decentralized Room DAG + Deterministic State Resolution.**
   - Matrix treats every room as a replicated **Directed Acyclic Graph (DAG)** of immutable events (PDUs) whose state is deterministically converged across peers without a single leader via **State Resolution v2 / v2.1 (MSC4297)**.
   - **Key insight for Theseus:** Matrix's greatest strengths for multi-agent work are **(i) typed extensible events + relations** (`m.thread`, `m.annotation`, `m.replace`, `m.reference`), **(ii) Spaces** (recursive room-of-rooms hierarchy for context scoping), and **(iii) Application Services (AppServices)** (regex-namespaced virtual users/bots/rooms over push HTTP transactions — an almost 1:1 blueprint for plugging autonomous agents and external harnesses into a shared workspace).
   - **Key cost:** Full federation DAG + State Res v2/v2.1 + Olm/Megolm E2EE imposes enormous engineering and operational weight. Even Synapse itself (`v1.167.1`) now compiles hot paths (canonical JSON, bundled aggregations, thread aggregations, federation helpers) in **Rust** (`rust/src/`). Meanwhile, **Simplified Sliding Sync (MSC4186)** finally solved `/sync` v2's O(total rooms) scaling pathology by shifting room-list filtering, sorting, and state delta tracking to the server (`synapse/handlers/sliding_sync/`).

2. **Tinode (`tinode/chat`) — Single-Authority Actor-per-Topic + Monotonic `seq` + Two-Sided Bitmask ACLs.**
   - **Critical correction to common assumptions:** Despite README goals mentioning federation, **inter-domain federation is NOT implemented** in Tinode (`README.md:127` lists it under `### Planned`). `server/cluster.go` provides *intra-cluster* master/proxy sharding via consistent hashing, not cross-server federation.
   - **Key insight for Theseus:** Tinode is the **cleanest single-node/local-first data model** in this cohort. Each topic runs as a serialized actor (`runLocal`), assigns **strictly monotonic integer `seq` IDs**, tracks three compact watermarks (`read`, `recv`, `clear`/`delID`), and authorizes every action with an **8-bit `JRWPSADO` bitmask intersected as `modeGiven & modeWant`**. Its **4-table SQL schema** (`topics`, `subscriptions`, `messages`, `dellog`) maps directly onto SQLite with zero DAG complexity. And its gRPC `Plugin.FireHose` (`CONTINUE`/`DROP`/`RESPOND`/`REPLACE`) models *synchronous policy/guardrail interception* far more cleanly than Matrix webhooks.

3. **XMPP / Prosody — Lightweight Federated XML Stanza Streams + Composable XEPs.**
   - Prosody (`13.0.9`, MIT, Lua) proves that a federated, extensible communication router does **not** need Postgres or gigabytes of RAM. Its `module:hook(...)` event bus and **XEP-0114 external components** treat bots/agents/services as first-class addressable domain endpoints (`agent@agents.example.local`).
   - **Key insight for Theseus:** The XEP ecosystem is uneven in maturity — **verified live on `xmpp.org/extensions/` on 2026-12-19**, core transport/archive primitives (`XEP-0198` Stream Management, `XEP-0313` MAM, `XEP-0045` MUC, `XEP-0060` PubSub, `XEP-0163` PEP, `XEP-0280` Carbons, `XEP-0308` Correction, `XEP-0333` Displayed Markers) are **Stable**, whereas modern messaging UX extensions (`XEP-0359` Stanza IDs, `XEP-0369` MIX, `XEP-0444` Reactions, `XEP-0461` Replies, `XEP-0425` Moderation) remain **Experimental** and `XEP-0422` Message Fastening is **Deferred**. Borrow XMPP's *stream ack/resumption + archive catch-up + PubSub/PEP state channels + XEP-0114 component addressing*, not its raw XML wire format.

**Bottom line for Theseus (local-first Python/SQLite/vanilla JS):** Do **not** embed a full Matrix DAG or run Synapse as the internal core bus. Instead, **port Tinode's monotonic `seq` + `read`/`recv`/`del` watermarks + `modeGiven & modeWant` bitmask ACLs** (plus Matrix's **relation/thread/Space** typing and **AppService virtual-actor namespacing**, and XMPP's **PubSub/PEP + ack/resume cursor**) directly into Theseus's SQLite schema. Add **optional external federation/interop** as an adapter sidecar: `matrix-nio` (ISC/Apache-2.0) speaking to a **Tuwunel** or **Continuwuity** (Apache-2.0 Rust) homeserver, or `slixmpp` (MIT, if on Python ≥3.13) speaking to **Prosody** (MIT).

---

## 3. Per-Platform Deep Dive

### 3.1 Synapse (`element-hq/synapse`)

**Provenance:** `https://github.com/element-hq/synapse` @ `2c2045facfb70de89bbaf98ab8d7f46bd4e6151a` (`v1.167.1`, `pyproject.toml`). Hybrid Python ≥3.11 / Twisted + Rust (`Cargo.toml` workspace `rust/`).

#### User-facing functionality
- **Conversation topology:** Flat Rooms containing immutable timeline + state events; **Spaces** implemented as ordinary rooms carrying `m.space.child` / `m.space.parent` state events (`synapse/api/constants.py:177-178`) forming arbitrary DAGs/trees of rooms; **Threads** via **MSC3440** `m.thread` relation type (`synapse/api/constants.py:258`, `synapse/rest/client/thread_subscriptions.py`, `synapse/handlers/relations.py:59`).
- **Messaging UX & relations:** First-class `RelationTypes`: `m.annotation` (reactions), `m.replace` (edits), `m.reference` (links/replies), and `m.thread` (`synapse/api/constants.py:251-258`). Server computes bundled aggregations (`BundledAggregations`, `ThreadAggregation`) in Rust (`synapse/handlers/relations.py:40-45`).
- **Notifications & unread semantics:** Server-side push rules, read receipts, and thread subscriptions (`thread_subscriptions.py`); Sliding Sync delivers room-list ordering, `bump_event_types` (`SLIDING_SYNC_DEFAULT_BUMP_EVENT_TYPES`), and hero summaries.
- **Permissions & moderation:** Integer **Power Levels** (`m.room.power_levels`) with per-event-type send thresholds, `users_default`, kicks/bans/redactions, and **MSC4289 creator privileges** (`CREATOR_POWER_LEVEL`, `synapse/event_auth.py:1145-1147` — verified fact: fixes the historic flaw where creators could demote themselves or fail to demote peers!).
- **Bots, bridges & AppServices:** Application Services register exclusive/non-exclusive regex namespaces over `users`, `aliases`, and `rooms` (`synapse/appservice/__init__.py:113-119, 196-220`), plus proxy prefixes (**MSC4512**, e.g. `rtc/livekit`, lines `85-130`) and scopes (e.g., `msc4502:rooms:is_joined`, line `71`).
- **Search / filtering & multimodal:** Supports server-side room filtering (in `/sync` and MSC4186 lists), encrypted/unencrypted media, and WebRTC/LiveKit RTC proxying via AppService proxy prefix (`LIVEKIT_PROXY_PREFIX = "rtc/livekit"`, `synapse/appservice/__init__.py:122`). Note: when E2EE is enabled, the server cannot index message bodies for full-text search.

#### Underlying engineering (source-anchored)
- **Data model & event identity:** Rooms are DAGs of immutable events (PDUs) linked by `prev_events` (causal graph parents) and `auth_events` (state events justifying permission), keyed by content-addressed event IDs in modern room versions, with `state_key: str | None` distinguishing state events from timeline events (`synapse/events/__init__.py:154-249`).
- **Ordering & conflict resolution — State Res v2 & v2.1:**
  - `resolve_events_with_store` (`synapse/state/v2.py:89-243`) splits input state maps into `unconflicted_state` and `conflicted_state` (`_seperate`, line `131`), computes the auth chain difference (`_get_auth_chain_difference`, line `143`), builds `full_conflicted_set`, and supports a `ConflictCache` (`lines 206-228`) and **`StateResolutionVersions.V2_1`** (**MSC4297**, lines `140, 183` — verified fact: uses an empty `base_state` and conflicted subgraph to reduce "state resets"!).
  - `_resolve_conflicted_set` (`synapse/state/v2.py:287-370`) executes: (1) isolate power events (`_is_power_event`: `m.room.power_levels`, `m.room.join_rules`, `m.room.create`, and kick/ban `m.room.member` where `sender != state_key`, lines `688-709`), (2) `_reverse_topological_power_sort` (line `322`), (3) `_iterative_auth_checks` (line `329`), (4) `_mainline_sort` against the resolved power-level mainline (line `352`), (5) second `_iterative_auth_checks` (line `358`), and (6) layers unconflicted state back via `ChainMap` without copying (lines `240-243`).
  - Yields to the Twisted reactor every `_AWAIT_AFTER_ITERATIONS = 100` (line `81`) so giant room resolutions don't starve the event loop.
- **Auth rules (`event_auth.py`):** `get_user_power_level` (`event_auth.py:1128-1167`) enforces MSC4289 creator override before consulting `m.room.power_levels.content.users` / `users_default`, falling back to `100` for creator and `0` otherwise when no power-level event exists.
- **Real-time transport & resumable catch-up:**
  - Legacy `/sync` (`synapse/handlers/sync.py`, 4,399 lines) returns state across *all* joined rooms — scales poorly on accounts with thousands of rooms (documented explicitly in MSC4186 preamble).
  - **MSC4186 Simplified Sliding Sync** (`synapse/rest/client/sync.py:855` mounts `/org.matrix.simplified_msc3575/sync$` unstable; `synapse/handlers/sliding_sync/__init__.py`, 2,139 lines; `room_lists.py`, 2,505 lines; `store.py`). Uses long-polling with `SlidingSyncStreamToken` combining global `stream_token` + per-connection integer `connection_position` (`__init__.py:166-171`).
  - `SlidingSyncConnectionStore` (`store.py:34-89`) tracks what rooms/state keys were already sent per `(user_id, device_id, conn_id)` with **at most 2 active tokens** (previous + new) to support idempotent retry on dropped responses. Note: stale docstring (`store.py:36-39`) claims it is "In-memory... NOT safe to run in a worker setup", even though lines `83-88` persist/clear via `self.store.get_and_clear_connection_positions(...)` — a verified doc-vs-code discrepancy.
  - `MAX_NUMBER_PREVIOUS_STATE_KEYS_TO_REMEMBER = 100` (`__init__.py:97`) caps redundant member state suppression per `(room_id, user_id)`.
- **Storage & indexing:** Supports PostgreSQL and SQLite (`synapse/storage/engines/sqlite.py`). `Sqlite3Engine.single_threaded` returns `True` (`sqlite.py:64-65`) and lacks `ANY(?)` list binding (`sqlite.py:68-70`). Background schema updates recreate entire SQLite tables to alter schemas (`synapse/storage/background_updates.py:1132-1202`). **Documented/known operational reality:** Postgres is the production norm for Synapse; SQLite is mainly for tests/tiny single-user installs.
- **Extensibility / AppServices:** `ApplicationServiceScheduler` (`synapse/appservice/scheduler.py:98-170`) queues persistent `events`, `ephemeral`, `to_device_messages`, and `device_list_summary` per AppService ID, dispatches asynchronously over HTTP push transactions (`_ServiceQueuer`, `_TransactionController`), and marks unresponsive services `DOWN` with `_Recoverer` exponential-backoff recovery on restart (`lines 112-119`). Supports MSC3202 transaction extensions & MSC4190 device management (`__init__.py:145-146`).
- **Federation:** `synapse/handlers/federation.py` handles `maybe_backfill`, `on_get_missing_events`, `on_get_missing_events_state_dag`, `on_event_auth`, `do_invite_join`, `do_knock`, signature verification (`_check_signature`), and partial-state room sync (`_resume_partial_state_room_sync`).
- **Hybrid Rust offloads (`rust/src/`):** `canonical_json.rs`, `events`, `handlers` (bundled & thread aggregations), `federation_client`, `push`, `storage`, `segmenter.rs`, `msc4388_rendezvous`, `twisted_dispatch.rs`.

#### Multi-agent & autonomous workflow evaluation
- **(a) Agent coordination:** Strong — virtual users via AppService namespaces (`@agent_coder:local`) can join rooms, mention each other, react/edit/annotate, and hold distinct power levels.
- **(b) Context isolation:** Strong — Rooms + Spaces + MSC3440 Threads give clean 3-level context scoping (Workspace Space → Task Room → Sub-task Thread). Each thread/room can carry separate membership and state events.
- **(c) Asynchronous execution:** Good — immutable events + persistent AppService queues + `_Recoverer` tolerate sleeping/restarting agents without losing messages. Missing gap: no native task lease/lock/TTL semantics (must be built via custom state events or MSC delayed events).
- **(d) Information sharing:** Strong — typed JSON events (`m.room.message` + custom `org.theseus.*` state/timeline events) with `m.reference` / `m.replace` / `m.annotation` graph relations.
- **(e) Deterministic state management:** Very strong *for decentralized peers* (State Res v2/v2.1 + MSC4289 creator finality), though *overkill* for a single local SQLite workspace.
- **(f) Resource efficiency:** **Poor** for Theseus's local-first footprint — Python + Twisted + Rust build chain + heavy Postgres-oriented schema + DAG auth-chain storage + multi-worker architecture.

#### Licensing, dependencies & adopt-vs-build assessment
- **Synapse server runtime:** *Integrate via adapter/protocol/sidecar* **only if** external Matrix federation is explicitly enabled (and even then prefer Tuwunel/Continuwuity over Synapse for resource footprint). *Reject* embedding Synapse directly in Theseus.
- **State Res v2 / v2.1 & Power-Level / Relation / Space / AppService schemas:** *Port algorithm/schema* (only if federation or multi-node sync is later added) or *Design inspiration only* (specifically: `RelationTypes`, Spaces `m.space.child`/`parent`, AppService namespace regex + virtual actors, MSC4186 room-list subscriptions + 2-token retry window).
- **Legal note:** Dual-licensed `AGPL-3.0-or-later` / Commercial — compatible with Theseus AGPL-3.0, though upstream CLA enables Element's commercial dual-licensing.

---

### 3.2 Element (`element-web`, `matrix-js-sdk`, `matrix-rust-sdk`)

**Provenance:** `element-web` @ `adb3e4fb7495e504881cae9c4e9d9fc62dc2f42f`; `matrix-js-sdk` @ `dc96b8814c2216a54b7937447ffc43d11446acbe` (`v45.4.0`); `matrix-rust-sdk` @ `9d1a09c7908597a9f5180804d3ebe147d0a7f0b3`.

#### User-facing functionality
- **Spaces hierarchy:** `element-web` manages recursive Space trees, per-space notification rollups, and flattened views in `apps/web/src/stores/spaces/` (`SpaceStore.ts`, `SpaceTreeLevelLayoutStore.ts`, `flattenSpaceHierarchy.ts`).
- **Threads UX:** `matrix-js-sdk/src/models/thread.ts` (`Thread` extends `ReadReceipt`, 1,008 lines) tracks separate `EventTimelineSet` per thread, server-side thread list/pagination feature flags (`FeatureSupport`), and live replay buffering (`replayEvents`). `matrix-rust-sdk/crates/matrix-sdk-ui/src/timeline/thread_list_service.rs` provides reactive `ThreadListItem` streams pre-resolved with root event, latest reply (initialized from server bundled summary), and sender profile.
- **Client-side timeline & room-list state:**
  - `matrix-js-sdk`: `EventTimelineSet`, `Relations` (`src/models/relations.ts` — indexed by `getSortedAnnotationsByKey`, `getAnnotationsBySender`, `getLastReplacement`), `MSC3089TreeSpace` (file trees inside rooms), `room-sticky-events.ts`, and `StickyEventSendQueue.ts`.
  - `matrix-rust-sdk`: Next-gen **Element X** architecture splits into `matrix-sdk` (HTTP + `SlidingSync` MSC4186), `matrix-sdk-crypto` (sans-I/O encryption state machine), and `matrix-sdk-ui` (`RoomListService` with composable `filters/` and `sorters/`, plus `Timeline` with `date_dividers.rs`, `event_filter.rs`, `latest_event.rs`, `pagination.rs`, `virtual_item.rs`).
- **E2EE & verification:** Both SDKs now converge on **`vodozemac`** (Rust rewrite of deprecated `libolm`, Least Authority audited May 2022; `matrix-org/olm` deprecated July 2024 per official GitLab notice). `matrix-js-sdk/src/rust-crypto/` wraps `matrix-sdk-crypto` via WASM (`CrossSigningIdentity.ts`, `DehydratedDeviceManager.ts`, `KeyClaimManager.ts`, `PerSessionKeyBackupDownloader.ts`, `verification.ts`).
- **Widgets / integrations:** `element-web/apps/web/src/stores/widgets/` implements capability-negotiated iframe widgets (`ElementWidgetDriver.ts`, `ElementWidgetCapabilities.ts`, `WidgetPermissionStore.ts`, `WidgetLayoutStore.ts`, `WidgetMessagingStore.ts`) — users explicitly grant capabilities (e.g., `io.element.view_room`) before embedded tools act on room context.

#### Underlying engineering (source-anchored)
- **Sliding Sync client state (`matrix-rust-sdk`):** `crates/matrix-sdk/src/sliding_sync/mod.rs:43` speaks `ruma::api::client::sync::sync_events::msc4186` natively (MSC3575 proxy was deprecated Nov 2024 and client support sunset Jan 2025 per Matrix.org blog). Clients request named **lists** (filtered/sorted room subsets with index `ranges`), explicit **room subscriptions** (`required_state`, `timeline_limit`), and **extensions** (e2ee, to-device, account_data, typing, receipts). Reactive updates propagate via `eyeball` / `eyeball_im::ObservableVector` + `imbl::Vector` structural sharing (`thread_list_service.rs:17-19`).
- **JS SDK MSC4186 transition:** `matrix-js-sdk/src/sliding-sync.ts` carries `MSC4186Hero` (line `91`), `setMSC4186SummaryData` (`room.ts:1761`), and `use_state_after` semantics (`event-timeline.ts:40`). Note: legacy `MSC3575*` interface names persist in `sliding-sync.ts:35-60` with JSDoc explicitly calling out the legacy naming (`sliding-sync.ts:98`).
- **E2EE cost vs benefit:**
  - *Benefit:* End-to-end confidentiality via Olm (1:1 device channels) + Megolm (per-room ratcheted group cipher) + cross-signing + dehydrated devices (`matrix-sdk-crypto/src/dehydrated_devices.rs`).
  - *Cost:* Huge complexity for multi-agent workspaces — every headless agent becomes a cryptographic *device* needing key upload, device verification, session sharing on join/rotation, room key backups, and recovery if wiped. It also **breaks server-side search, indexing, moderation, and context assembly** unless keys are explicitly escrowed/shared with the server (defeating the E2EE threat model).

#### Multi-agent & autonomous workflow evaluation
- **(a) Agent coordination:** Strong UX idioms — capability-gated Widgets (`WidgetPermissionStore`) mirror tool/sandbox permission prompts for embedded agent apps.
- **(b) Context isolation:** Strong — `SpaceStore` rollups + per-`Thread` `EventTimelineSet` + `RoomListService` filters cleanly isolate active vs background agent streams without losing global unread awareness.
- **(c) Asynchronous execution:** Good — `SlidingSync` index-window pagination + cached timeline state (`event_cache`) + `StickyEventSendQueue` support disconnected/intermittent clients and resumable UI rendering.
- **(d) Information sharing:** Good — `Relations` container automatically folds edits (`getLastReplacement`), reactions (`getSortedAnnotationsByKey`), and thread replies onto target events; `MSC3089TreeSpace` models shared file trees in rooms.
- **(e) Deterministic state management:** Strong client-side reconciliation via `eyeball_im` diffs & `use_state_after` room summaries; E2EE introduces *fragile* crypto state (UTD — Unable To Decrypt — errors when devices lack Megolm keys).
- **(f) Resource efficiency:** `matrix-rust-sdk` is efficient natively, whereas `element-web` + `matrix-js-sdk` + WASM crypto is heavy for a vanilla ES-module frontend.

#### Licensing, dependencies & adopt-vs-build assessment
- **`element-web` UI:** *Reject* direct adoption (React/pnpm monorepo conflicts with Theseus's vanilla ESM frontend constraint, and **tri-license header mismatch** `-only` vs `-or-later` requires legal review). *Design inspiration only* for `SpaceStore` hierarchy rollups and `WidgetPermissionStore` capability prompts.
- **`matrix-js-sdk` (Apache-2.0):** *Adopt as dependency* **only** if Theseus ever builds a first-party browser Matrix client talking directly to a homeserver; otherwise *Design inspiration only* for `Relations` aggregation and `Thread` timeline separation.
- **`matrix-rust-sdk` (Apache-2.0):** *Design inspiration only* for `RoomListService` (filter/sorter pipelines + range windows) and `ThreadListService` (pre-resolved root + latest reply + sender summaries). *Reject* E2EE (`vodozemac` / Olm / Megolm) as default internal transport — enable *only* for external federated human rooms where end-to-end threat models justify key-management overhead.

---

### 3.3 Tinode (`tinode/chat`)

**Provenance:** `https://github.com/tinode/chat` @ `fd8801cdea3f2984008b0cdf38a253060515ce04` (2026-11-22). Go server (`GPL-3.0`), clients/gRPC (`Apache-2.0`).

#### User-facing functionality
- **Unified topic model:** Every communication surface is a **topic** with a semantic prefix (`docs/API.md:83-88`, `server/plugins.go:49-73`, `server/store/types/types.go:209-231`):
  - `me` — personal profile, contact list, and aggregated offline notifications (`perSubs`)
  - `fnd` — virtual in-memory tag-search topic (`docs/API.md:372`, not persisted separately)
  - `slf` — personal self/notes topic (`ModeCSelf = JRWDO`)
  - `usr` / `p2p` — strict 1:1 direct message topic (symmetric; each peer addresses the other's ID)
  - `grp` — multi-user group topic
  - `chn` — read-only broadcast channel view backed by a `grp` topic (`GrpToChn` replaces `grp`→`chn`, `ModeCChnReader = JRP`, `ModeCChnWriter = RWPS`)
  - `sys` — root administrative topic (`ModeCSys = JRWPD`)
- **Messaging UX:** JSON packets over WebSocket (`/v0/channels`) or long polling (`/v0/channels/lp`), or Protobuf over gRPC (`Node.MessageLoop`), plus out-of-band file upload/download (`/v0/file/u`, `/v0/file/s`, `docs/API.md:111-118`). Rich formatting uses Drafty (`docs/drafty.md`); extensible `Head` map carries metadata headers without modifying core message envelopes.
- **Search & filtering:** Tag-based boolean query language on `fnd` (`space` = AND, `comma` = OR with higher precedence; supports geohashing & binary-prefix numeric range tags, `docs/API.md:376-411`) — **no built-in full-text body search**, though `Plugin.Find` gRPC RPC lets plugins replace discovery (`pbx/model.proto:24-26`).
- **Notifications & unread semantics:** Server tracks exact integer watermarks per `(topic, user)`: `read` (seen; implies `recv`), `recv` (delivered to client), and `clear` (`delID` of latest deletion operation). Soft-delete (`hard=false`, requires `R`) hides messages per user; hard-delete (`hard=true`, requires `D`) wipes `head`/`content` leaving a stub (`docs/API.md:1118-1166`).
- **Permissions & moderation:** Compact **8-bit `AccessMode` bitmask `JRWPSADO`** (`server/store/types/types.go:534-576`):
  - `J` (`1`) Join/subscribe, `R` (`2`) Read broadcasts, `W` (`4`) Write/publish, `P` (`8`) Presence updates, `A` (`0x10`) Approve/evict, `S` (`0x20`) Share/invite, `D` (`0x40`) Hard-delete, `O` (`0x80`) Owner.
  - Presets: `ModeCPublic = JRWPS`, `ModeCP2P = JRWPA`, `ModeCReadOnly = JR`, `ModeCSelf = JRWDO`, `ModeCChnReader = JRP`, `ModeCChnWriter = RWPS` (note tiny code-vs-comment mismatch at `types.go:568`: comment says `"RWPD"`, actual expression is `ModeRead | ModeWrite | ModePres | ModeShare` = `RWPS`).
  - **Two-sided consent:** Effective permission is `modeGiven & modeWant` (`topic.go:1149`). Default topic access splits `accessAuth` vs `accessAnon`.
- **Bots & plugins:** External **gRPC `Plugin` service** (`pbx/model.proto:18-41`, `server/plugins.go`) with packet/topic/action filter strings (e.g., `"pub,sub;grp,p2p;cu"`):
  - **Synchronous `FireHose(ClientReq) → ServerResp`:** returns `CONTINUE` (`0`), `DROP` (`1`), `RESPOND` (`2`, short-circuit with custom `ServerMsg`), or `REPLACE` (`3`, rewrite `ClientMsg` before continuing) — `pbx/model.proto:498-515`, default deadline `5s` (`plugins.go:18`).
  - **Async lifecycle hooks:** `Account`, `Topic`, `Subscription`, `Message`, plus search override `Find`.
- **Federation status (verified gap):** **NOT implemented.** `README.md:127` explicitly lists Federation under `### Planned`. `server/cluster.go` + `server/topic_proxy.go` implement **intra-cluster master/proxy sharding** over consistent hashing (`ringhash`), *not* cross-domain federation. Note also `cluster.go:246` FIXME: node failure drains outbound RPC queue dropping unprocessed messages.

#### Underlying engineering (source-anchored)
- **Actor-per-topic concurrency:** `Topic.runLocal(hub)` (`server/topic.go:667-720`) owns all mutable state for a topic inside a single goroutine `select` loop (`reg`, `unreg`, `clientMsg`, `serverMsg`, `meta`, `supd`, `userStatus`, `userDelete`, `uaTimer`, `killTimer`, `callEstablishmentTimer`). Idle topics unload after inactivity timeout (`killTimer`). Zero per-message lock contention inside a topic!
- **Monotonic per-topic `seq` & delta sync:** On `{pub}`, the topic actor writes `SeqId: t.lastID + 1` to storage, increments `t.lastID`, advances sender's `readID`/`recvID`, replies `{ctrl}` with `params: {"seq": t.lastID}`, and fans out `{data}` + offline `{pres}` (`server/topic.go:1141-1195`). Clients catch up via `{get what="data" since=N before=M limit=K}` or ID ranges (`MsgGetOpts`, `datamodel.go:22-37`), and fetch deleted ranges via `{get what="del" since=delID}` (`topic.go:3264-3276`).
- **Storage schema (`server/db/postgres/adapter.go:420-588`):** Remarkably minimal and portable:
  - `topics(name, state, seqid, delid, ...)` indexed `(name, state, seqid)`
  - `subscriptions(topic, user, delid, recvseqid, readseqid, ...)`
  - `messages(topic, seqid, delid, ...)` with **`UNIQUE INDEX messages_topic_seqid ON messages(topic, seqid)`**
  - `dellog(topic, delid, deletedfor, ...)` indexed `(topic, delid, deletedfor)`
  - Plus `users`, `usertags`, `topictags`, `devices`, `auth`, `credentials`, `fileuploads`, `filemsglinks`, `kvmeta`.
  - Built-in DB adapters (`server/db/`): `mongodb`, `mysql`, `postgres`, `rethinkdb` — **no SQLite adapter in repo** (SQLite appears only in a client-side cursor comment in `tinode.conf:41`).
- **Fan-out & backpressure:** `Topic.runLocal` separates hot in-memory session broadcast from offline `me` topic presence pulses and batched push notifications (`pushForData`), with `defrNotifTimer` (500ms) deferring presence bursts (`topic.go:680`).

#### Multi-agent & autonomous workflow evaluation
- **(a) Agent coordination:** Strong — `usr` agents, `grp` team rooms, `chn` broadcast feeds, `sys` control topic, and **gRPC `FireHose` interception** (ideal for guardrail filtering, prompt rewriting, approval gates, and tool routing before a message hits a topic!).
- **(b) Context isolation:** Moderate — flat topic namespace lacks built-in Spaces/hierarchy or first-class nested threads (threads would need convention via `Head` metadata or child `grp` topics linked in `aux`/`tags`).
- **(c) Asynchronous execution:** Very strong — monotonic `seq` + `read`/`recv`/`del` watermarks + `since`/`before`/`ranges` queries make polling or reconnecting sleeping agents trivial and exact (zero missed events, idempotent catch-up).
- **(d) Information sharing:** Moderate — `Head` + `Content` JSON envelopes + out-of-band file links are clean, and `slf` gives every agent a private scratchpad topic! Lacks typed Matrix-style DAG relations (`m.annotation`, `m.replace`, `m.thread`) natively.
- **(e) Deterministic state management:** **Excellent for single-authority/local-first** — one serialized actor per topic + `UNIQUE (topic, seqid)` guarantees strict total order per conversation with zero conflict-resolution code. Cannot merge offline multi-master forks without adding a higher-level sync protocol.
- **(f) Resource efficiency:** **Excellent** — tiny schema, integer sequence IDs (no SHA-256 DAG graphs or auth chains), idle topic eviction, single-node friendly.

#### Licensing, dependencies & adopt-vs-build assessment
- **Tinode Go server (`GPL-3.0`):** *Reject* direct code embedding or runtime dependency (adds Go server + non-SQLite DB + no actual federation + **GPL-3.0 vs AGPL-3.0** requires legal review). *Integrate via adapter/protocol/sidecar* only if a standalone Go messaging daemon with gRPC clients is ever desired.
- **Tinode core data model & ACL primitives:** ***Port algorithm/schema*** (implemented cleanly from scratch in Python/SQLAlchemy/SQLite — no GPL code copied):
  - Monotonic per-topic integer `seq` + `UNIQUE(topic, seq)`
  - Watermarks: `read_seq`, `recv_seq`, `del_id` + `dellog` range table for tombstones
  - 8-bit `JRWPSADO` permission bitmask + **`mode_given & mode_want`** two-sided consent
  - Unified topic categories (`me`, `slf`, `p2p`, `grp`, `chn`, `sys`)
  - Synchronous `FireHose` middleware pattern (`CONTINUE` / `DROP` / `RESPOND` / `REPLACE`) for agent guardrails/routers.
- **Note:** Clients/gRPC stubs are stated `Apache-2.0` (`README.md:3`), though verify individual client files before reuse; CLA (`docs/CLA.md`) grants Tinode LLC broad relicensing rights for upstream contributions.

---

### 3.4 XMPP / Prosody (`prosody.im` & RFCs/XEPs)

**Provenance:** Prosody live trunk `https://hg.prosody.im/trunk` @ `5447c0d4c0108eb5e5a47c9004f1ec2e2c80bbff` (2026-12-18; release tag **`13.0.9`**), verified **MIT** (`COPYING`). Core module list verified via `https://prosody.im/doc/modules`, developer hook API via `https://prosody.im/doc/developers/modules`, storage via `https://prosody.im/doc/storage`. XEP versions/statuses verified live from `https://xmpp.org/extensions/` and individual `xep-*.html` pages on 2026-12-19. *(Note: GitHub mirror `fastmailops/prosody` is abandoned from 2013-07-30 and was NOT used for behavioral claims.)*

#### Authoritative XEP Status Matrix (verified 2026-12-19)

| Spec | Name | Version | Status | Date | Prosody Core Module | Relevance to Theseus |
| --- | --- | --- | --- | --- | --- | --- |
| **RFC 6120 / 6121 / 7395** | Core / IM & Presence / WebSocket | IETF RFC | Standard | — | `mod_c2s`, `mod_s2s`, `mod_iq`, `mod_message`, `mod_presence`, `mod_roster`, `mod_websocket` | Typed stanza triad (`message` fire-and-forget, `presence` state broadcast, `iq` request/response RPC). |
| **XEP-0045** | Multi-User Chat (MUC) | `1.35.6` | **Stable** | 2026-11-12 | `mod_muc`, `mod_muc_mam` | Classic federated room chat; roles & affiliations; presence-coupled membership. |
| **XEP-0060** | Publish-Subscribe (PubSub) | `1.30.0` | **Stable** | 2025-11-11 | `mod_pubsub` | Typed persistent event/item nodes with ACLs — ideal model for agent state/artifacts/feeds. |
| **XEP-0114** | Jabber Component Protocol | `1.6` | Historical / Active | 2012-01-25 | `mod_component` | External addressable subdomain (`agents.local`) for bots, bridges, and harness workers. |
| **XEP-0163** | Personal Eventing Protocol (PEP) | `1.2.2` | **Stable** | 2022-02-16 | `mod_pep` | Per-entity PubSub nodes (status, capabilities, avatars, bookmarks, OMEMO keys). |
| **XEP-0198** | Stream Management (`smacks`) | `1.6.3` | **Stable** | 2025-07-28 | `mod_smacks` | Monotonic stanza ack counters (`h`) + seamless session resumption without re-syncing. |
| **XEP-0280** | Message Carbons | `1.0.1` | **Stable** | 2021-12-26 | `mod_carbons` | Mirror sent/received 1:1 messages across all active client resources/devices. |
| **XEP-0308** | Last Message Correction | `1.2.1` | **Stable** | 2022-05-17 | Client/archive convention | Edit-last-message replacement pointer. |
| **XEP-0313** | Message Archive Management (MAM) | `1.1.3` | **Stable** | 2025-04-09 | `mod_mam`, `mod_muc_mam` | Server-side paginated archive catch-up (by stanza ID / timestamp / sender / RSM). |
| **XEP-0333** | Displayed Markers | `1.0.0` | **Stable** | 2024-04-17 | Client/archive convention | Explicit read/displayed markers referencing stanza IDs. |
| **XEP-0359** | Unique & Stable Stanza IDs | `0.7.0` | Experimental | 2023-02-20 | Used by `mod_mam` | Distinguishes client `origin-id` (dedup) from server-assigned `stanza-id` (archive key). |
| **XEP-0369** | Mediated Information eXchange (MIX) | `0.14.6` | Experimental | 2020-12-01 | *Not in core list* | Decouples group messaging from MUC presence using PubSub channels (unfinished adoption). |
| **XEP-0384** | OMEMO Encryption | `0.9.1` | Experimental | 2026-04-06 | Client-side (uses PEP) | Double Ratchet + X3DH E2EE stored via PEP; high complexity for agents. |
| **XEP-0422** | Message Fastening | `0.2.0` | **Deferred** | 2019-12-30 | *Not in core list* | Generic attachment mechanism — **stalled**; do not depend on it. |
| **XEP-0424** | Message Retraction | `0.6.0` | Proposed | 2026-07-20 | Client/archive | User-initiated message retraction. |
| **XEP-0425** | Moderated Message Retraction | `0.3.2` | Experimental | 2026-11-13 | MUC moderation | Moderator tombstone retraction (`apply-to`). |
| **XEP-0444** | Message Reactions | `0.2.1` | Experimental | 2024-04-15 | Client/archive | Emoji reaction sets referencing `stanza-id`. |
| **XEP-0461** | Message Replies | `0.2.1` | Experimental | 2026-02-25 | Client/archive | Reply-to referencing `stanza-id` + fallback body trimming. |

*(Also notable in Prosody 13.0 core: `mod_s2s_auth_dane_in` (RFC 6698), `mod_s2s_bidi` (XEP-0288), `mod_cloud_notify` (XEP-0357), `mod_csi` / `mod_csi_simple` (XEP-0352/0286), `mod_http_file_share` (XEP-0363), `mod_http_openmetrics`, `mod_admin_socket`, `mod_tokenauth`, `mod_tombstones`, `mod_mimicking` (UTS #39).)*

#### User-facing functionality
- **Conversation topology:** 1:1 chats (`bare` / `full` JID routing), **MUC** presence-coupled rooms (XEP-0045), **MIX** PubSub-backed channels (XEP-0369 — still Experimental and *absent from Prosody core*), plus **PubSub/PEP** arbitrary structured topic trees.
- **Messaging UX & relations:** Core IM is mature and interoperable; edits (XEP-0308), displayed markers (XEP-0333), replies (XEP-0461), reactions (XEP-0444), and retractions (XEP-0424/0425) layer onto message stanzas via XML namespaces and `stanza-id` references. No standardized room-hierarchy primitive equivalent to Matrix Spaces.
- **Search / filtering & catch-up:** **MAM (XEP-0313)** provides server-side filtered archive queries (time window, sender, `after`/`before` cursor via Result Set Management). No standard full-text body search in core MAM.
- **Permissions & moderation:** MUC distinguishes persistent **affiliations** (`owner`, `admin`, `member`, `outcast`, `none`) from ephemeral **roles** (`moderator`, `participant`, `visitor`, `none`). PubSub supports per-node access models (`open`, `presence`, `roster`, `authorize`, `whitelist`).
- **Bots, components & extensions:** **XEP-0114** routes *all* stanzas for an entire virtual subdomain (e.g., `tools.theseus.local`) to an external process — clean separation of routing server from agent/harness runtime.

#### Underlying engineering
- **Event-driven Lua plugin bus (`prosody.im/doc/developers/modules`):** Modules are single Lua scripts registering callbacks via `module:hook("message/bare", fn)` (returning `true` halts propagation, enabling middleware interception like Tinode's `FireHose`). Virtual hosts and `Component "echo.example.com" "hello"` share the same routing engine.
- **Stanza identity & ordering:** **No global DAG and no universal single-integer `seq` per room across clients.** Instead, XEP-0359 pairs client-generated `origin-id` (idempotent dedup) with archive-assigned `stanza-id` (per-archive stable cursor for MAM catch-up).
- **Resumable transport:** **XEP-0198 Stream Management** tracks two rolling stanza counters (`h`) per stream; on TCP/WebSocket drop, client resumes the same session (`<resume h='...' previd='...'/>`) and the server replays only unacknowledged stanzas — *dramatically simpler* than Matrix `/sync` token state or Sliding Sync connection stores.
- **Storage (`prosody.im/doc/storage`):** Ships `internal` (file-based default, supports archiving with limits), `sql` (SQL backend supporting archiving), `memory` (tests), `null`, and `none`.
- **Federation:** Mature DNS SRV + TLS + cert/DANE (`mod_s2s_auth_dane_in`) + Dialback (XEP-0220) server-to-server stanza forwarding. **Non-obvious trade-off:** Each server only stores what passed through it (no replicated room DAG convergence like Matrix), which keeps CPU/storage low at the cost of split-history edge cases when an S2S link drops.

#### Multi-agent & autonomous workflow evaluation
- **(a) Agent coordination:** Strong — **JID resource addressing** (`agent@local/run-42`) naturally separates identity from live execution instance, and the **RFC 6120 stanza triad** (`iq` RPC, `message` event/chat, `presence` availability/busy/error) maps cleanly to agent semantics without inventing custom envelopes.
- **(b) Context isolation:** Moderate — MUC rooms + JID resources + PubSub nodes provide good isolation, though no native nested Space/Thread hierarchy comparable to Matrix.
- **(c) Asynchronous execution:** Very strong — **XEP-0198 ack/resume** handles flaky links; **XEP-0313 MAM** + **XEP-0160 offline storage** handle sleeping agents; **XEP-0060 PubSub** retains persistent state items for late joiners.
- **(d) Information sharing:** Strong via **PubSub (XEP-0060) / PEP (XEP-0163)** — *the most underrated primitive in this entire study!* Persistent keyed items with typed payloads and subscriber fan-out let agents publish structured status, artifacts, plans, and capability manifests alongside chat rooms.
- **(e) Deterministic state management:** Weak for distributed consensus (no DAG/State Res), **good for hub-routed PubSub/MUC** where one room/node server serializes writes and assigns `stanza-id`.
- **(f) Resource efficiency:** **Excellent** — Prosody runs comfortably in tens of MB of RAM with Lua event dispatch and zero Postgres dependency (for small/local deployments).

#### Licensing, dependencies & adopt-vs-build assessment
- **Prosody (`MIT`, Lua):** *Integrate via adapter/protocol/sidecar* if Theseus wants lightweight federated XMPP interop (far lighter than Synapse). *Reject* embedding Lua server inside Python.
- **XMPP protocol primitives:** ***Port algorithm/schema*** / *Design inspiration only*:
  - **Stanza triad** (`message` / `presence` / `iq` request-reply RPC)
  - **`origin-id` (client idempotency) + `stanza-id` / `seq` (server archive key)** (XEP-0359)
  - **Stream ack counters (`h`) + session resume** (XEP-0198) over WebSocket/SSE
  - **Typed PubSub / PEP keyed state nodes** (XEP-0060 / XEP-0163) for agent capability/status/artifact sharing
  - **Subdomain component addressing** (XEP-0114) for external harness adapters
  - **Persistent affiliation vs ephemeral role split** (XEP-0045) — e.g., permanent human `owner` vs temporary agent `participant`/`moderator` during a run.

---

### 3.5 Discovered Ecosystem Candidates (Rust Matrix Servers & Python Libraries)

#### Lighter Rust Matrix Homeservers: Conduit → Conduwuit → **Tuwunel** & **Continuwuity**
- **Ecosystem lineage (verified 2026-12-19):** `conduwuit` (`x86pup/conduwuit`, archived April 2025) spawned **two actively maintained Apache-2.0 Rust successors** (both confirmed in active development as of Dec 2026):
  1. **Tuwunel** (`matrix-construct/tuwunel`, `v2.1.1`, `c279f2e5e2f359be3ae3aa1d1b02b52e47a04bec`, 2026-12-17) — enterprise-focused successor, listed on `matrix.org` ecosystem servers, sponsored/deployed by the Swiss government per `README.md` (documented claim).
  2. **Continuwuity** (`forgejo.ellis.link/continuwuation/continuwuity`, GH mirror `continuwuity/continuwuity`, `v26.11.1`, `47256752cfe15e4a3465bd956f2f280b6a61837e`, 2026-12-18) — community-driven continuation.
- **Shared architecture (source-verified):** Both use **Axum**, **Ruma**, **Rust edition 2024**, modular `src/service/*` layout (including native AppService namespace regex matching in `tuwunel/src/service/appservice/namespace_regex.rs` and proxy endpoints), and **MSC4186 Simplified Sliding Sync** (`src/api/client/sync/v5.rs` present in **both** repos!).
- **Critical constraint for Theseus:** **Both are RocksDB-only — NO SQLite support!** Verified verbatim in `tuwunel/docs/deploying.md:60-61` (*"**RocksDB is the only supported database.** SQLite databases are not supported."*) and in `Cargo.toml` (`rust-rocksdb` git forks in both repos). In-place RocksDB migration from Conduit/conduwuit works on boot.
- **Adopt-vs-build:** *Integrate via adapter/protocol/sidecar* (single static binary, Apache-2.0, orders of magnitude lighter than Synapse + Postgres) **if** Theseus adds opt-in Matrix federation. *Reject* embedding Rust/RocksDB directly into Theseus's SQLite core.

#### Python Client / Bridge / Protocol Libraries

| Library | Version & License | Verified Engineering Findings | Multi-Agent Fit | Adopt-vs-Build for Theseus |
| --- | --- | --- | --- | --- |
| **`matrix-nio`** (`matrix-nio/matrix-nio`) | `v0.26.0` (2026-12-16) — **`ISC`** + 4 files `Apache-2.0` (`attachments.py`, `key_export.py`, `models.py`, `database.py`) | Sans-I/O core + `aiohttp` asyncio layer; Python ≥3.10. **Source-verified doc drift:** `README.md` still mentions `python-olm`/`libolm`, but `pyproject.toml:35-40` and `src/nio/crypto/sessions.py:22` switched to **`vodozemac>=0.9.0.post2`**. **Gap:** no MSC4186 Sliding Sync found in `src/nio/` (uses `/sync` v2). | Good for lightweight async bot/adapter clients connecting to Matrix rooms; E2EE optional (`[e2e]` extra pulls `peewee`). | ***Adopt as dependency*** (optional extra!) for a Matrix client/bot harness adapter — clean license & modern `vodozemac`. |
| **`mautrix-python`** (`mautrix/python`) | `v0.21.2` (2026-11-27) — **`MPL-2.0`** | Full **AppService server + `IntentAPI` virtual-user puppet framework + bridge scaffolding** (`mautrix/appservice/`, `mautrix/bridge/`). Knows `m.thread` (`mautrix/types/event/message.py:66`). **Two caveats:** (1) `setup.py:5` still pins deprecated **`python-olm`** (not `vodozemac`), and (2) author documented in June 2024 that bridge development shifted to `mautrix-go` (though `mautrix-python` still receives maintenance releases, e.g., `v0.21.2` Nov 2026). No MSC4186 found in `mautrix/`. | Best-in-class Python abstraction for **multi-puppet virtual agent identities** bridging external tools into Matrix rooms (without E2EE). | *Adopt as dependency* (optional bridge extra, **no E2EE extra** to avoid deprecated `libolm`!) **or** *Design inspiration only* (`IntentAPI` lazy-provisioned virtual agent pattern). |
| **`slixmpp`** (`codeberg.org/poezio/slixmpp`) | Live Codeberg `master` (GH mirror archived 2024-01-10) — **`MIT`** (+ BSD-3-Clause/MIT bundled third-party in archived GH copy) | Asyncio-only (no threads) rewrite of SleekXMPP with broad XEP plugin architecture (`xep_0198`, `xep_0313`, `xep_0045`, `xep_0060`, `xep_0114`, etc. — note exact live plugin list not cloned because Codeberg git endpoint was not cloned). **Critical dependency catch:** Codeberg `pyproject.toml` now requires **`requires-python = ">=3.13"`** and builds with **`setuptools-rust`**! | Clean fit for Python XMPP client or **XEP-0114 external component** exposing Theseus agents as JIDs on a subdomain. | *Adopt as dependency* (optional XMPP adapter extra) **only if** Theseus targets Python ≥3.13 (otherwise pin older release or run in sidecar venv). |

---

## 4. Intra-Cluster Comparison & Deduplication Matrix

This matrix compares **overlapping primitives** across the three protocol families versus **genuine architectural trade-offs**, anchored to Theseus's local-first Python/SQLite/vanilla-JS baseline.

| Primitive / Dimension | Matrix (Synapse / Tuwunel / Continuwuity / SDKs) | Tinode (`tinode/chat`) | XMPP / Prosody (+ RFCs/XEPs) | Recommendation / Deduplication for Theseus |
| --- | --- | --- | --- | --- |
| **Authority & Topology** | Decentralized multi-server room **DAG**; Spaces (rooms-of-rooms); MSC3440 Threads | **Single-authority** actor-per-topic (`me`/`fnd`/`slf`/`usr`/`grp`/`chn`/`sys`); *no real federation* | Federated **hub-routed** domain/JID streams; MUC/MIX rooms; PubSub nodes | **Single-authority SQLite core** (Tinode model) + optional **federation sidecars** (Tuwunel/Continuwuity or Prosody). |
| **Message / Event Identity** | Content-addressed immutable Event ID + `prev_events` + `auth_events` | Monotonic per-topic integer **`seq`** (`UNIQUE(topic, seqid)`) | Client `origin-id` (dedup) + server archive `stanza-id` (XEP-0359) | **Combine:** monotonic integer `seq` per channel (storage/ordering/sync) + client `origin_id` (idempotent retry!). |
| **Ordering & Conflict Resolution** | **State Res v2 / v2.1 (MSC4297)**: power-event reverse topo sort + mainline sort + iterative auth | **Total order** via single topic goroutine (`runLocal`); zero conflict resolution needed | Server receipt order per MUC/PubSub node; no cross-server DAG merge | **Deduplicate:** skip DAG/State Res internally; adopt total-order integer `seq` per room/thread. Revisit State Res only if multi-master offline sync is introduced. |
| **Sync / Catch-Up Transport** | `/sync` v2 (O(all rooms)) → **MSC4186 Simplified Sliding Sync** (filtered lists, ranges, 2-token retry) | `{get since=N before=M limit=K}` + `{get what="del"}` + WebSocket/long-poll/gRPC | **XEP-0198** stream ack counter `h` + resume; **XEP-0313 MAM** archive pagination | **Hybrid win:** XEP-0198 rolling ack/resume on live WS/SSE + Tinode `since`/`before`/`del` integer cursors + MSC4186 **windowed list subscriptions** for UI room lists. |
| **Read / Delivery / Delete Watermarks** | Per-event read receipts + thread receipts + redaction tombstones | Compact integers per `(topic, user)`: **`read`**, **`recv`**, **`clear` (`delID`)** + `dellog` | **XEP-0333** Displayed Markers + **XEP-0424/0425** Retraction/Moderation | **Port Tinode's 3-integer watermarks + `dellog`** (dramatically faster & simpler in SQLite than per-event receipt rows). |
| **Permissions / ACL Model** | Integer **Power Levels** (0–100+ / MSC4289 creator finality) + `join_rules` | **8-bit `JRWPSADO` bitmask** + **`modeGiven & modeWant`** two-sided consent | MUC **affiliation** (persistent) vs **role** (ephemeral); PubSub access models | **Synthesize:** Tinode's `mode_given & mode_want` bitmask (lets agents hold caps while opting read-only!) + XMPP's persistent-owner vs ephemeral-run-role split. |
| **Structured Relations & Context Hierarchy** | **`RelationTypes`**: `m.thread`, `m.annotation`, `m.replace`, `m.reference`; **Spaces** DAG | Flat topics; metadata in `Head` JSON; no native Spaces/threads | Replies (XEP-0461), Reactions (XEP-0444), Edits (XEP-0308); Fastening (XEP-0422) **Deferred** | **Adopt Matrix's typing:** native `parent_id` / `root_id` / `rel_type` (`thread`, `reply`, `edit`, `reaction`, `reference`) + Space-style container rooms. |
| **Non-Chat Shared State** | Room **state events** keyed by `(type, state_key)` (last-writer-wins via DAG) | Topic `desc` (`public`, `trusted`, `private`, `aux`) + `tags` | **PubSub (XEP-0060) / PEP (XEP-0163)** typed persistent keyed nodes | **Combine:** Matrix `(type, state_key)` / XMPP PubSub keyed items for live plans, task state, agent capabilities, and artifacts inside every workspace room. |
| **Bot / Agent / Extension Model** | **AppServices**: regex namespaces (`users`/`aliases`/`rooms`) + async HTTP push queues + `IntentAPI` | **gRPC `Plugin.FireHose`**: synchronous `CONTINUE`/`DROP`/`RESPOND`/`REPLACE` + async hooks | **XEP-0114** subdomain components (`agents.local`) + `module:hook` event bus | **Both needed!** Use **AppService/XEP-0114 virtual addressing** for agent identities + **FireHose sync hooks** for policy/guardrails/approval gates. |
| **E2EE Trade-Off** | Olm/Megolm via **`vodozemac`** (mature, audited, heavy key/device state; kills server search) | None in server protocol | OMEMO (**XEP-0384**, Experimental, via PEP; heavy key/device state) | **Do NOT enable on internal agent bus.** Offer optional E2EE only at external human-federation boundary via client/sidecar. |
| **Storage Fit vs SQLite** | Synapse: Postgres norm (SQLite single-threaded); Tuwunel/Continuwuity: **RocksDB-only** | MySQL/Postgres/MongoDB/RethinkDB (no SQLite adapter; schema trivial to port!) | Prosody: `internal` file store or `sql` (lightweight) | **Native SQLite wins internally** using Tinode's 4 core tables + Matrix relation/state columns. |
| **Real-World Operational Weight** | Synapse: Heavy (Python+Twisted+Rust+Postgres); Tuwunel/Continuwuity: Light-Medium (Rust+RocksDB) | Light (single Go binary + DB) | **Very light** (Lua single process, tens of MB RAM) | For optional federation sidecar: **Tuwunel/Continuwuity** (Matrix) or **Prosody** (XMPP). |

---

## 5. Open Questions & Verification Notes

### Unverified at runtime (research-only pass)
- No homeserver (`synapse`, `tuwunel`, `continuwuity`, `prosody`, `tinode`) was built, started, or load-tested in this pass; resource footprints (RAM/CPU/disk) for Tuwunel vs Continuwuity vs Prosody vs Synapse are **documented/architectural characterizations**, not local benchmark measurements.
- Exact `prosody.im` Mercurial changeset code lines were not cloned locally (only live Atom tip `5447c0d4c0108eb5e5a47c9004f1ec2e2c80bbff`, live `COPYING`, and official `prosody.im/doc/*` pages were fetched); specific Lua file line numbers in `prosody-13.0.9` were therefore not cited.
- Exact live `slixmpp` plugin directory on Codeberg was not cloned (`git ls-remote` produced no output; `pyproject.toml` and `LICENSE` were fetched directly via HTTPS raw URLs). Exact Python 3.13 compatibility of Theseus's current deployment environments was not verified here.
- `continuwuity` vs `tuwunel` behavioral feature parity (beyond verified `Cargo.toml`, `LICENSE`, `README.md`, and presence of `src/api/client/sync/v5.rs`) was not exhaustively diffed.
- `matrix-nio` v0.26.0 and `mautrix-python` v0.21.2 runtime interoperability with Tuwunel v2.1.1 / Continuwuity v26.11.1 (especially MSC4186 vs `/sync` v2 fallback, authenticated media, and AppService endpoints) was not tested live.
- **Legal review items (do not treat as settled):**
  1. **`element-web` header mismatch:** `README.md:110-112` states `AGPL-3.0-or-later` / `GPL-3.0-or-later`, while source headers (`SpaceStore.ts:5`, `ElementWidgetCapabilities.ts:5`) state `AGPL-3.0-only OR GPL-3.0-only OR LicenseRef-Element-Commercial`.
  2. **`tinode/chat` GPL-3.0 vs AGPL-3.0:** Verify GPL-3.0-only/or-later compatibility before copying or linking any server code (irrelevant if only reimplementing concepts/schema independently, which is our recommendation).
  3. **`mautrix-python` MPL-2.0 & `python-olm`:** Confirm MPL-2.0 file-level obligation boundaries if bundled, and note deprecated `libolm` security maintenance status if `[encryption]` extra were ever considered.
  4. **`matrix-nio` mixed headers:** Four files (`src/nio/crypto/attachments.py`, `key_export.py`, `src/nio/store/models.py`, `database.py`) are Apache-2.0 inside an ISC-licensed root repo — preserve both `LICENSE.md` and `apache_license.txt` if vendoring/redistributing.

### Exact checks performed
- Baseline check: `git -C /home/antigravity/Lodactio/odysseus-theseus rev-parse HEAD` → `efeee73bca4eef0f0250f584bcd2d87836261401` (`dev`); `python3 scripts/rules_for.py docs/theseus/research/2026-12-19-comms-federated-protocols.md` → `no path-scoped rules match`.
- Sparse clones (`--depth 1 --filter=blob:none --no-checkout`) + targeted checkout and root license inspection for `element-hq/synapse`, `element-hq/element-web`, `matrix-org/matrix-js-sdk`, `matrix-org/matrix-rust-sdk`, `matrix-org/matrix-spec-proposals`, `tinode/chat`, `matrix-construct/tuwunel`, `continuwuity/continuwuity`, `matrix-nio/matrix-nio`, `mautrix/python`, `poezio/slixmpp` (archived GH mirror), and `fastmailops/prosody` (discarded for behavioral claims after discovering 2013-07-30 tip).
- Live HTTP checks: `https://hg.prosody.im/trunk/raw-file/tip/COPYING`, `https://hg.prosody.im/trunk/log?style=atom`, `https://prosody.im/source/`, `https://prosody.im/doc/modules`, `https://prosody.im/doc/developers/modules`, `https://prosody.im/doc/storage`, `https://codeberg.org/poezio/slixmpp/raw/branch/master/{pyproject.toml,LICENSE}`, `https://xmpp.org/extensions/` + individual `xep-*.html` pages, `https://continuwuity.org/introduction`, and `https://matrix.org/blog/2024/11/14/moving-to-native-sliding-sync/`.
- Verified source anchors cited inline (`synapse/state/v2.py`, `synapse/event_auth.py`, `synapse/api/constants.py`, `synapse/appservice/__init__.py`, `synapse/appservice/scheduler.py`, `synapse/handlers/relations.py`, `synapse/handlers/sliding_sync/{__init__,store}.py`, `synapse/rest/client/sync.py`, `synapse/storage/engines/sqlite.py`, `synapse/storage/background_updates.py`; `matrix-rust-sdk/crates/matrix-sdk/src/sliding_sync/mod.rs`, `matrix-sdk-ui/src/timeline/thread_list_service.rs`; `matrix-js-sdk/src/sliding-sync.ts`, `src/models/{thread,relations}.ts`; `element-web/apps/web/src/stores/{spaces/SpaceStore,widgets/ElementWidgetCapabilities}.ts`; `tinode-chat/server/{datamodel,topic,plugins,cluster}.go`, `server/store/types/types.go`, `server/db/postgres/adapter.go`, `pbx/model.proto`, `docs/{API,CLA}.md`; `tuwunel/{Cargo.toml,docs/deploying.md}`; `continuwuity/Cargo.toml`; `matrix-nio/{pyproject.toml,LICENSE.md,src/nio/crypto/sessions.py}`; `mautrix-python/{setup.py,mautrix/__init__.py,mautrix/types/event/message.py}`).

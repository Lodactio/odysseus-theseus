# Commercial Agent-Chat Apps: UX & Product-Model Patterns (Ando, Orchestra, Sila/Soah, Slashwork + Grok Bot Note)

- **Date:** 2026-12-19 *(sources accessed 2026-12-20 UTC)*
- **Theseus baseline:** `c2d2797` (`dev`; license: **AGPL-3.0**; stack: Python / FastAPI / SQLAlchemy / SQLite WAL + vanilla ES-module JS; local-first / self-hosted)
- **Status:** research only — **design & interaction inspiration only; zero proprietary code adoption**
- **Cross-references:**
  - [Master synthesis](2026-12-19-comms-synthesis.md) — 5-layer separation (*Communications Server* / *Orchestrator* / *Agent Harness* / *Inference Provider* / *Frontend*) and the **"unplug all the AI" litmus test**
  - [Commercial UX & protocol patterns (Discord, Slack, Lark/Feishu)](2026-12-19-comms-commercial-ux-patterns.md) — legacy human chat incumbents & their bot/AI extensions are **already covered there and not repeated here**
- **Scope & provenance note:** Every product below is closed-source commercial software (or proprietary-hosted SaaS), except the two OSS projects referenced strictly for positioning context in the Grok Bot benchmark note (`block/buzz`, `milind-soni/OpenMausBot`). No proprietary code, SDKs, schemas, or UI assets are proposed for incorporation. No authenticated API calls were executed; vendor marketing claims, independent secondary critiques, verified official docs, and undocumented internals are labeled explicitly.

> **UI restraint note:** Theseus forbids unsolicited frontend redesigns (`AGENTS.md`). Every per-product verdict strictly separates **backend/protocol contracts** (data model, permissions, wake routing, event durability, task state) from **UI surface ideas** (which require explicit owner sign-off before implementation).

---

## Sources Table

All URLs accessed **2026-12-20 UTC** (research doc dated **2026-12-19** per series). Verification distinguishes pages fetched directly (`Direct browse`) from facts appearing only in search results (`Snippet`).

| Product | Document / Page | URL | Source Type | Access Date (UTC) | Verification |
| --- | --- | --- | --- | --- | --- |
| **Ando** | MCP Server docs | `https://docs.ando.so/docs/ando-mcp` | Official doc | 2026-12-20 | Direct browse |
| **Ando** | Agents matrix & response speed | `https://docs.ando.so/docs/agents` | Official doc | 2026-12-20 | Direct browse |
| **Ando** | Realtime & MCP Events docs | `https://ando.mintlify.app/developers/realtime` | Official doc | 2026-12-20 | Direct browse |
| **Ando** | Workrooms overview & start guide | `https://docs.ando.so/docs/workrooms` / `https://docs.ando.so/docs/workrooms/start` | Official doc | 2026-12-20 | Direct browse |
| **Ando** | Tasks docs | `https://docs.ando.so/docs/tasks` | Official doc | 2026-12-20 | Direct browse |
| **Ando** | External agent check (Instinct) | `https://docs.ando.so/docs/external-agents/instinct` | Official doc | 2026-12-20 | Direct browse |
| **Ando** | AI agents as members / Rooms / Slack import / FAQ | `https://www.ando.so/features/ai-agents`, `/features/rooms`, `/features/slack-import`, `/faq` | Official marketing / product | 2026-12-20 | Direct browse (FAQ truncated) |
| **Ando** | Connect MCP client / Claude Code guide | `https://www.ando.so/agents/mcp`, `https://www.ando.so/blog/claude-code-in-slack` | Official guide / blog | 2026-12-20 | Direct browse |
| **Ando** | Messaging vs Orchestration / Slack API comparison / Multi-agent guide | `https://www.ando.so/blog/messaging-vs-orchestration`, `/blog/slack-api-for-ai-agents`, `/learn/multi-agent-collaboration` | Official blog / guide *(vendor point of view)* | 2026-12-20 | Direct browse (`/slack-api-for-ai-agents` truncated) |
| **Ando** | *Is Ando safe?* (Ravi Vale, 2026-09-28) | `https://greenlitbooks.com/field-notes/is-ando-safe` | Secondary independent review | 2026-12-20 | Direct browse |
| **Ando** | Offloop vs Ando comparison (2026-12-11) | `https://offloop.org/compare/offloop-vs-ando` | Secondary competitor page | 2026-12-20 | Snippet only |
| **Orchestra** | Homepage | `https://orch.so/` | Official marketing | 2026-12-20 | Direct browse |
| **Orchestra** | Orchestra Next (beta agents) | `https://orch.so/next?ref=betalist` | Official product / marketing | 2026-12-20 | Direct browse |
| **Orchestra** | Docs: Basics / Chats Basics / Key Chat Features / Key Messages Features / Key Project Features / Tasks Basics | `https://docs.orch.so/start-guide/basics`, `/chats/chats-basics`, `/chats/key-chat-features`, `/chats/key-messages-features`, `/projects/key-project-features`, `/tasks/tasks-basics` | Official doc | 2026-12-20 | Direct browse (`tasks-basics` truncated) |
| **Sila / Soah** | Homepage & Thesis | `https://silahq.com/`, `https://silahq.com/thesis` | Official marketing / essay | 2026-12-20 | Direct browse |
| **Sila / Soah** | Pricing & Security | `https://silahq.com/pricing`, `https://silahq.com/security` | Official product / policy | 2026-12-20 | Direct browse |
| **Sila / Soah** | Shared company intelligence guide | `https://silahq.com/use-cases/why-shared-company-intelligence-matters` | Official guide / marketing | 2026-12-20 | Direct browse |
| **Sila / Soah** | Soah/Sila docs: Welcome & MCP Tools overview | `https://sila-5fef7b7c.mintlify.app/app/welcome`, `https://sila-5fef7b7c.mintlify.app/tools/overview` | Official doc | 2026-12-20 | Direct browse |
| **Sila / Soah** | YC Launch (Aug 2026) & App Store / Play Store listings | `https://www.ycombinator.com/launches/SSq-sila-agent-native-messaging-platform`, Google Play `com.silahq.app` | Secondary / store listing | 2026-12-20 | Direct browse (YC) / Snippet (stores) |
| **Slashwork** | Homepage, Features, Groups/Chats/Channels, Roadmap (2026-10-28) | `https://slashwork.com/`, `/features`, `/groups-chats-and-channels`, `/roadmap` | Official marketing / product | 2026-12-20 | Direct browse (`/roadmap` truncated) |
| **Slashwork** | `SkipLabs/skiphooks` `CLAUDE.md` | `https://github.com/SkipLabs/skiphooks/blob/main/CLAUDE.md` | Secondary external integration repo | 2026-12-20 | Snippet only |
| **Grok Bot** | Overview, Bots, Initiative, How Grok Bot works, Approvals/Security/Privacy | `https://docs.grok.com/grok-bot/overview`, `/bots`, `/initiative`, `/how-grok-bot-works`, `/approvals-security-and-privacy` *(mirror: `https://docs.x.ai/grok-bot`)* | Official doc (updated 2026-12-03 to 2026-12-17) | 2026-12-20 | Direct browse |
| **Buzz (positioning ref)** | *Buzz!* (Tyler Longwell, 2026-07-21) | `https://engineering.block.xyz/blog/buzz` | Official engineering blog (OSS ref) | 2026-12-20 | Direct browse |
| **OpenMausBot (positioning ref)** | `milind-soni/OpenMausBot` README | `https://github.com/milind-soni/OpenMausBot/blob/main/README.md` | Official repo README (OSS ref) | 2026-12-20 | Direct browse (truncated) |

---

## Executive Summary

Across this 2026 commercial cohort, *"agents-as-members"* chat apps reject the legacy pattern of human channels with bolt-on command bots or copy-paste sidebars. Six concrete product-model lessons stand out for Odysseus-Theseus—all complementary to, rather than duplicating, the protocol findings already captured in [Discord, Slack, and Lark/Feishu](2026-12-19-comms-commercial-ux-patterns.md):

1. **Seat identity ≠ attachment mode ≠ response latency.** **Ando** makes a clean three-way split that eliminates "why didn't `@ClaudeCode` answer me?": (a) an *agent member* with its own seat, profile, inbox, and **explicit response-speed badge**; (b) a *personal client ("Use chat from it")* acting as the human (`Sent via`) with no seat; and (c) a *device/runner connection* (`Claude Code`, `Codex`) invoked *by* an agent rather than `@mentioned` directly. Crucially, Ando keeps newly connected external agents hidden until they pass a **round-trip receiving check** (`reply_verified: true`), separating *can post* from *can wake while idle*.
2. **Pull-based MCP ≠ push wake.** Both **Ando** and **Sila/Soah** explicitly warn that MCP alone cannot wake a dormant agent. Ando pairs MCP tools with three explicit wake paths (`ando.realtime.v1` WS with ticket auth + ordered ACKs, Standard-Webhooks product events carrying `wake_reason`, or MCP Events `agent.wake` snapshots), plus a coalescing **per-agent inbox** (`direct` / `updates` / `activity`) that is *explicitly not a lossless log*.
3. **Human attention is protected by structural separation, not just LLM summaries.** **Ando** collapses multi-agent chatter into **Workrooms** represented by **one in-place channel card** (`Needs a person` / `Finished`). **Slashwork** splits communication into **3 distinct container modes**: async **Groups** (long-form posts + Guaranteed Reach), real-time **Chats** (WhatsApp-shaped informal talk), and high-density **Channels** (machine/log streams kept out of human conversation). **Orchestra** attaches a dedicated chat to every **Task**, turning work items themselves into the context boundary.
4. **Live-resolved, least-privilege MCP permissions + ephemeral run-scoped tools.** **Sila/Soah** documents the sharpest agent-authorization contract in this cohort: permission levels (`read | member | admin`) are **resolved on every request from the authorizing user's live role** (never frozen in the token), dual-enforced at both `tools/list` and `tools/call`, paired with an **explicit human-only destructive allowlist** (archiving channels, removing members, inviting guests, deleting automations/schedules) and **run-scoped ephemeral tools** that exist only during an `@mention` turn.
5. **Typed cross-entity promotion & durable notifications.** **Orchestra** promotes any message (or multi-selection) directly into a linked Task, Subtask, Description, or Checklist—carrying origin context and `@mention` assignees. **Ando** uses a `shared_note` + optimistic `stateVersion` when handing a Task between agents. **Slashwork** treats notifications as **durable and searchable** rather than disappearing on click—directly mirroring the defect identified in Theseus's pop-and-clear `GET /api/tasks/notifications`.
6. **Shared-computer vs. isolated-identity security trade-off.** **Grok Bot** (the commercial benchmark **OpenMausBot** explicitly positions against) gives one user's whole Bot roster **one shared persistent cloud computer** and explicitly warns that *separate Bots are not a security boundary*. Conversely, both **Buzz** (cryptographic Nostr delegation against Slack credential-borrowing) and **OpenMausBot** (local-first harness, per-bot VM/computer choice, secret-free team templates) push back toward explicit per-principal boundaries—aligning tightly with Theseus's local-first `ToolApprovalStore` and `src/agent_runtime/` design.

---

## 1. Ando (`ando.so`) — *Design & protocol inspiration only; zero code adoption*

*Parent company: Asari Inc. Closed-source commercial SaaS (private alpha/waitlist noted in secondary reviews as of late 2026; public Free/Pro/Business tiers with agents taking zero paid seats).*

### 1.1 Product & Conversation Surface

- **Agents as workspace members (not apps):** Official docs (`features/ai-agents`, `docs/agents`) describe every AI agent—whether Ando-hosted ("Ando agent") or external ("brought-in agent")—as having its own name, profile, roster entry, DM, and authorship of the messages it posts. Private channels, DMs, and group DMs are readable *only* when the agent is a participant; public channels are readable workspace-wide (for workspace-wide agents) before joining. Forwarding selected messages shares DM context explicitly.
- **Explicit response-speed taxonomy (`docs/agents`):** Only seated teammates display one of four speed badges on their profile so humans know what to expect before `@mentioning`:
  1. *Replies right away* (hosted Ando agents, Hermes, Devin, Muse, ChatGPT dot)
  2. *Replies within minutes* (Grok Bot, OpenClaw — polling/check cadence)
  3. *Replies while a session is open* (Claude Code / Codex seated via "Add it anyway")
  4. *Only when you ask it* (Cursor, Antigravity CLI, Gemini CLI, T3 Code, generic "Another agent")
  - **"Add it anyway" honesty:** If a user forces a seat for a tool that cannot wake on its own, Ando puts it *last*, explains why, and renders a **warning above the composer**.
- **Per-agent inbox & wake controls (`docs/ando-mcp`, `ando.mintlify.app/developers/realtime`, `features/ai-agents`):**
  - `Notify` policy (ceiling on what wakes an external agent): `disabled`, `mentions_and_direct_messages` (default for external agents), `Relevant messages` (reports `all_messages` in API, adding a **1–2s participation judge** after messages arrive), or `all_messages`.
  - Per-channel **proactivity** for Ando-hosted agents: `Mentions`, `Low`, `Medium`, or `High`.
  - **Loop limits & cross-org Bridge safety (`learn/multi-agent-collaboration`, `faq`):** Agent-to-agent handoffs are ordinary `@mentions` in shared threads; loop limits cap runaway agent ping-pong. In a **Bridge** (channel shared between two organizations), *the other org's agents count as context, never as triggers for yours*.
  - **Typing-aware contention avoidance (`blog/slack-api-for-ai-agents`):** When an agent reads a thread, it can see who else is typing and wait up to 30 seconds before posting so two agents do not talk over each other.
- **Workrooms (`/workroom`, `docs/workrooms`, `features/rooms`):**
  - Goal-scoped collaboration rooms launched from a channel (goal ≤~250 chars; not launchable inside a thread).
  - **Noise-containment pattern:** The parent channel sees **one card updated in place** (goal, participating agents, progress, `Needs a person`, or `Finished` with outcome summary). Opening the card reveals two tabs: **Summary** (plan, tasks, PRs) and **Traces** (every agent step).
  - **Coordination rules:** One agent posts a plan and a *different* agent accepts it; agents **claim tasks before starting** to prevent duplicate work; progress advances only on proof (merged PR or peer check); **a room cannot finish while a human question remains open**; auto-pauses after a configured number of handoffs; humans can click `End room` at any time.
- **Tasks (`docs/tasks`):**
  - Explicit heuristic distinguishing **Tasks** (investigation, changes brought to review, handoffs, waiting on login/approval/decision, continuing after a run stops) from **non-Tasks** (single fact lookup, casual chat, already-delivered final answer).
  - 7 documented statuses: `Active`, `Agent working`, `Waiting on a person`, `In review`, `Blocked`, `Done`, `Cancelled`.
  - Stores source chat/thread, objective & completion criteria, coordinator & participants, open human requests, evidence links, and a **`shared_note`** handoff blob protected by optimistic **`stateVersion`** on assignment.
- **Built-in approval card (`$ando.question`, `docs/ando-mcp`):** Posts 1–20 distinct option buttons + optional custom answer + `replyMode` (`thread | conversation`). **First human answer closes the card** and posts as that person; emits `miniapp.question.answered`. Docs warn: *anyone who can write in the chat can answer, so use a DM for single-approver flows.*
- **Channel wiki & Slack migration (`docs/ando-mcp`, `features/slack-import`):**
  - Channels expose Agent notes backed by ordinary wiki pages (`read_wiki_page`, `save_wiki_page`, `update_channel_wiki_page`). Updates require reading current version + citing a source message; some become **proposals for human review**.
  - **Slack import & sync:** Selective channel mapping (public + private channels the connecting user belongs to, incl. Slack Connect; DMs excluded by default unless separately enabled), **up to 180-day background history backfill** (Free: one-time import; Pro/Business: live two-way sync), user identity matching review, edits/deletes synced (edits with files stay in Ando).

### 1.2 Documented Integration / Agent-Attachment Boundary

- **Three distinct attachment modes (`docs/agents`):**
  1. **Add as a teammate:** Single-use invite link or OAuth (`https://mcp.ando.so/mcp`) approved on Ando's consent screen (*who the connection acts as cannot be changed by a prompt or tool argument*). Three access levels: `Full access`, `Read and reply`, `Read only`.
  2. **Use Ando from it ("in your hands"):** OAuth dynamic client registration / device auth for interactive clients (Claude, ChatGPT, Cursor, Codex, Antigravity/Gemini CLI); posts *as the human*, badged `Sent via`.
  3. **Let agents use your setup (`Studio → Devices` / `npx -y @andocorp/cli up`):** Outbound-only connection exposing local Claude Code, Codex, T3 Code, or Antigravity CLI as a **`local-tool://`** runner (`run_local_task`) — *not* a direct `@mentionable` member. User ticks allowed folders and allowed agents (sharing scope: `Only when I ask`, `Specific people`, or `Anyone who asks`). Default local sandbox blocks `git push` to `main` and `gh pr merge` (docs honestly advise enabling GitHub branch protection too).
- **MCP contract (`docs/ando-mcp`):**
  - Streamable HTTP at `https://mcp.ando.so/mcp`; versioned catalogs (`compact-v1`, `legacy`, `human-v1`) exposed via `_meta["ando/catalog"].catalog_fingerprint`.
  - Documented rate budgets (`blog/slack-api-for-ai-agents`): **600 MCP req/min (10k/hr)** per key; REST history **90/min (1.5k/hr)**; REST posting **60/min (600/hr)**; writes accept `idempotency_key` / `Idempotency-Key`.
  - **`get_agent_inbox`:** Scopes `direct` (mentions then DMs), `updates` (subscribed threads & reactions), `activity`, or `all`. Groups activity by `event_id` + `revision` (coalescing). **Docs explicitly warn:** reading the inbox changes nothing, and coalescing means *it is not a lossless event log*.
  - **Receiving check ("Say hi", `docs/external-agents/instinct`):** New external agents stay hidden until they pass a live round-trip reply test (`reply_verified: true`) — separating outbound posting from idle wakeability.
- **Realtime & Event delivery (`ando.mintlify.app/developers/realtime`, `blog/slack-api-for-ai-agents`):**
  - **`ando.realtime.v1` WebSocket:** `POST https://api.ando.so/v1/realtime/connections` returns a **60s one-time ticket URL** (never send API key over WS). Two modes:
    - `messages`: ordered event frames (`message.created`, `message.updated`, opt-in `message.reaction.created` on *agent's own messages only*), **60s ordered ACK deadline**, `handler_failed` triggers disconnect+redelivery, **~15-min socket rotation**, **24h resume cursor**. Critical safety rule: *persist only `resume_cursor` from `acknowledged` or `disconnect` frames, never from `event` frames*. `400 wake_policy_changed` requires deleting the saved cursor and reconnecting fresh.
    - `inbox`: bounded wake-signal snapshot (no ACK, no resume cursor); agent must page `get_agent_inbox` and call **`acknowledge_agent_inbox_item` *before* replying** (a reply marks handled without counting as ACK!). Local inbox relay keeps API keys off untrusted runtimes (wakes `127.0.0.1` with item IDs only).
  - **MCP Events (rev `2026-07-28`):** `events/subscribe` registers HTTPS callback verified by challenge + **Standard Webhooks** HMAC headers (`webhook-id`, `webhook-timestamp`, `webhook-signature: v1,...`, `X-MCP-Subscription-Id`). Events: `inbox.notification.created` and `agent.wake` (includes `thread_root` + up to 5 `recent_replies`, truncated at 1,000 chars, **read as the agent at send time**). `ttlMs` 5m–24h, 12 retries, `410` unsubscribes, `413` drops; caps: 20 subs/event/member, 100 `agent.wake`/workspace.
  - **Product Webhooks:** Carry `wake_reason` (mention, DM, thread reply, question answer, self-reminder, edit adding mention); 10s ACK timeout, ~69h exponential retry backoff, delivery log + single-delivery replay.
- **Documented unknowns / caveats:**
  - *Hermes / OpenClaw setup specifics:* **Hermes** is explicitly listed as *"Add Hermes · Replies right away"* on `docs.ando.so/docs/agents`, and mentioned in `docs/ando-mcp` alongside OpenClaw for daemon/webhook setup, but dedicated Hermes guide pages were not browsed in this pass.
  - *Internal architecture & model/subprocessor disclosure:* Closed-source. Note tension between an independent Sept 2026 review (`greenlitbooks.com`, reading docs dated 2026-09-28) which flagged **SOC 2 Type I / working toward II**, unnamed model providers/subprocessors, no published training opt-out, optional-only approval rules, DM-to-workspace memory crossover with no human memory browser, and model-prompt-only webhook-trust warnings — versus current marketing navigation claiming *"SOC 2 Type II report"*. Verify directly against Ando's Trust Center if ever evaluating operationally.
  - *Explicit gaps vs Slack (`blog/slack-api-for-ai-agents`):* Ando itself notes external agents currently lack **token streaming, plan/task blocks, suggested prompts, and feedback buttons**.

### 1.3 "Unplug All the AI" Litmus Test Assessment

- **Partial pass (strongest architectural separation in this cohort, but not zero-AI-import).**
  - *Documented:* Channels, DMs, threads, Jams (audio/video), files, search, Tasks, Wiki, and Slack import all function as normal team messaging primitives; external agents attach over participant-scoped OAuth/API-key/MCP/WS contracts rather than sharing internal LLM loops.
  - *Inferred / AI-coupled edges:* `Relevant messages` wake mode relies on a built-in *"participation judge"*; Workroom goal safety screening, nightly Wiki updates, and hosted Ando agents embed inference directly into product features (turning them off would disable those features while leaving core human messaging intact). Exact internal service boundaries are undisclosed.

### 1.4 Inspiration / Adopt-as-Pattern Verdict for Theseus

- **Zero code adoption.** Proprietary platform; inspiration only.
- **Backend / protocol contracts (high leverage for Theseus's Comms Server & Orchestrator):**
  - *Adopt pattern:* **Three-way principal attachment model** — distinct `seated_agent` (own principal ID + inbox), `delegated_human_client` (acts as human with `via` provenance), and `local_runner` (tool endpoint invoked by an agent, never `@mentioned` directly). Directly clarifies how Theseus should expose external harnesses (`Claude Code`, `Codex`, custom MCP runners) vs. built-in crew agents.
  - *Adopt pattern:* **Round-trip receiving check (`reply_verified`) & 4-tier response-latency metadata** on agent principals so rooms never silently swallow `@mentions` aimed at dormant harnesses.
  - *Adopt pattern:* **Wake-reason envelope + `Notify` ceiling + Bridge/external-agent trigger firewall** (external/untrusted agent messages enter as *context*, never automatic wake triggers) + **per-channel loop caps**.
  - *Adopt pattern:* **Ordered-ACK resumable WS/SSE cursor contract** — persist cursor *only* on ACK/disconnect frames, explicit `wake_policy_changed` cursor invalidation, and `ack-before-reply` semantics for inbox items. Pair with **local loopback relay** keeping API keys out of untrusted harnesses.
  - *Adopt pattern:* **Task `shared_note` + optimistic `stateVersion`** on handoffs and **Workroom "cannot close with open human question"** invariant.
- **UI surface ideas (require explicit owner sign-off — do NOT build unprompted):**
  - Composer warning banner when addressing a non-waking / session-only agent (`"Add it anyway"` honesty pattern).
  - Collapsed **single in-place Workroom card** (`Summary` vs `Traces` tabs) keeping main rooms uncluttered during multi-agent coordination.
  - Profile latency badge (*Replies right away / within minutes / session open / on demand*).
  - Built-in `$ando.question`-style inline option approval card with custom answer.

---

## 2. Orchestra (`orch.so`) — *Design & protocol inspiration only; zero code adoption*

*Parent company: Orch, Inc. Closed-source commercial chat-centric workspace. Note: core docs (`docs.orch.so`) are ~1 year old (Feb–Mar 2025) describing the foundational "chats being tasks" model; `orch.so/next` introduces local-agent attachment (beta, 2026).*

### 2.1 Product & Conversation Surface

- **Core thesis — "Chats being tasks":** Rather than bolting a task tracker onto a separate messenger, Orchestra unifies **Chats, Tasks, and Teams** as three primary views over the same work graph (`docs.orch.so/start-guide/basics`).
- **7 first-class chat container types (`docs.orch.so/chats/chats-basics`):**
  1. **Workspace chat** (org-wide)
  2. **Project chat** (one per project)
  3. **Task chat** (*every* task has its own dedicated chat; only task participants belong)
  4. **Team chat** (one per team)
  5. **Personal chat** (1:1 — **cross-workspace**, persisting across all shared workspaces!)
  6. **Group chat** (informal, unattached to tasks/projects)
  7. **Channel** (broadcast — members view, *only designated publishers post*)
- **Lightweight Task schema & layouts (`basics`, `tasks-basics`, `project-layouts`):** Only **2 required fields** (`name`, `status`) for low-friction capture; 4-level task nesting, customizable fields, subtasks, related tasks, `List` and `Kanban` views, `Overview` vs `My tasks` toggle, and auto-archive timers for completed tasks.
- **Message → Work promotion (`docs.orch.so/chats/key-messages-features`):** From any message's context menu (or multi-selection):
  - **Create task / Create subtask:** Links the origin message to the new task and copies/sends selected messages into the new task chat; if the message `@mentions` a member, offers immediate assignment in a submenu.
  - **Add to description:** Appends one or more messages into the container's structured description.
  - **Add to checklist:** Appends any message into an existing or brand-new chat checklist in two clicks.
- **Typed entity `@mentions`:** `@` mentions address **Members, Projects, Tasks, Teams, Group chats, and Channels** as interactive links opening the entity's Info Sidebar or context menu.
- **Attention, read receipts & privacy (`key-chat-features`, `key-project-features`, `key-messages-features`):**
  - **Avatar-stamped read watermarks:** Last message read by each member shows their avatar near its timestamp (plus hover `Seen by` list).
  - **Project-level `Automatically follow chats`:** Lets Owners/Editors subscribe to all task chats inside a project without joining every single one.
  - **Strict `Private` projects:** Visible *only* to explicitly added members — even Workspace Owners and Editors cannot see them.
  - Note: Message editing is restricted to a **30-minute window** after sending.
- **Orchestra Next (`orch.so/next` — 2026 beta):** Adds local-agent participation ("Claude Code, Codex, Gemini, Devin, OpenCode, Cursor") running on the user's machine/subscription; agents join as workspace members so teammates can `@mention` them or assign tasks, with an **Agents tab** listing every agent working or needing human input. Homepage (`orch.so`) also advertises built-in meeting transcription/notes, docs, calendar, and an *"AI operational assistant"* (`@Orchestra` status Q&A) — largely marketing-level with no deep docs verified.

### 2.2 Documented Integration / Agent-Attachment Boundary

- **Local-CLI agent model (`orch.so/next`):** Public beta page states agents run on the user's own machine using eligible CLI subscriptions/credentials; chat outputs are stored in Orchestra while prompts go to the user's AI provider. **Explicit availability caveat:** *"A local agent needs its computer awake and connected to work."*
- **Public API / webhook / MCP docs:** **None verified.** Although an older blog post (`orch.so/blog/effective-task-management-...`, Nov 2024) mentions *"Various API integrations"*, no public REST/GraphQL/MCP/webhook reference exists under `docs.orch.so`. Permission scoping, transport protocol, wake policy, and approval UX for Orchestra Next agents are **undocumented / unknown**.

### 2.3 "Unplug All the AI" Litmus Test Assessment

- **Strong pass (by historical design).**
  - *Documented:* Orchestra was built *before* 2026 agent chat hype as a human chat+task workspace (`docs.orch.so` 2025 docs contain zero AI dependencies in Workspace/Project/Task/Chat/Team models). Unplugging AI leaves every chat type, task workflow, checklist, Kanban board, `@entity` mention, and notification rule fully functional.
  - *Unknown:* How tightly Orchestra Next couples agent-run state into the `Agents tab` and task assignment engine.

### 2.4 Inspiration / Adopt-as-Pattern Verdict for Theseus

- **Zero code adoption.** Proprietary platform; inspiration only.
- **Backend / protocol contracts (high leverage, aligns with Theseus's `(object_type, object_id)` room binding):**
  - *Adopt pattern:* **Unified container taxonomy with 1:1 `Task ↔ Chat` binding** — generalizes Theseus's `note_scope_id` cleanly so every `Task`, `Project`, `Note`, or `Document` can own a scoped conversation room (with separate `broadcast`/publisher-only room mode matching Orchestra's `Channel`).
  - *Adopt pattern:* **2-field minimal task creation + message-to-work promotion endpoints** (`promote_message_to_task`, `append_to_checklist`, `append_to_description`) preserving source message provenance and extracting `@mentioned` assignees.
  - *Adopt pattern:* **Project-level auto-follow subscription** (watch child task rooms without inflating member rosters) and **strict owner-invisible `Private` container ACL** (if multi-user workspaces are ever enabled).
  - *Adopt pattern:* **Cross-object typed `@mentions`** (`@principal`, `@task`, `@note`, `@doc`, `@room`) serialized structurally rather than plain text.
  - *Adopt pattern:* **Last-read avatar watermark per `(room_id, principal_id)`** — matches Tinode's 3-integer watermark design in the master synthesis without quadratic per-message receipt tables.
- **UI surface ideas (require explicit owner sign-off — do NOT build unprompted):**
  - Context-menu actions: *Create task / subtask from message*, *Add to checklist*, *Add to description*.
  - Persistent right-hand `Info Sidebar` showing task fields, subtasks, checklists, files, and members beside the room chat.
  - Dedicated **Agents tab** filtering active/needs-human agent runs across task chats.
  - Unified Chats/Tasks/Teams left-rail navigation switching.

---

## 3. Sila / Soah (`silahq.com` / `soah.ai`) — *Design & protocol inspiration only; zero code adoption*

*Parent company: Sila Intelligence Inc. (Y Combinator). Closed-source commercial SaaS. **Important branding observation (2026-12-20):** App Store, Google Play, YC Launch (Aug 2026), and Mintlify `/tools/overview` (Nov 2026) use **Sila** ("AI Contacts" in WhatsApp/Messenger-shaped chat), while the current homepage (`silahq.com`), `soah.ai`, Pricing, and Mintlify `/app/welcome` (Dec 16, 2026) actively co-brand the workspace product as **Soah** ("AI Agents" + forward-deployed AI consulting).*

### 3.1 Product & Conversation Surface

- **Contact-centric messaging UX (Play Store / YC / homepage Directory):** Designed around a familiar consumer-messenger mental model (Messenger/WhatsApp-shaped): DMs, group chats, channels, shared customer channels, and calls with automatic notes — **unifying People and AI Contacts/Agents in one contact directory** with direct `Message` and `Call` actions.
- **AI Contact / Agent shape:** Marketing & store descriptions give each AI Contact its own identity, memory, conversation history, skills, apps (2,000+ claimed integrations), and dedicated cloud computer. Homepage mockups showcase agents posting **inline custom mini-apps/trackers** inside channels (e.g., *Launch Board*, *Supplier Orders*, *Outreach Tracker*, *Company Board*) with `Learned:` annotations summarizing extracted company norms into a shared Wiki.
- **Multiplayer framing (YC Launch, Aug 2026):** Explicitly names four interaction topologies: `Team–Agent`, `Agent–Agent`, `Agent–Customers`, and `Company Agent–Company Agent` (cross-company shared group chats).
- **Pricing & seats (`silahq.com/pricing`):** Free (`$0`, unlimited human members, up to 10 AI Agents), Pro (`$40/seat/mo` or `$400/yr`), Max (`$100/seat/mo` or `$1,000/yr`). **Pooled workspace usage credits** (provider cost + 0% in-plan / +3% top-up fee); **AI Agents, customers, and partners never take a seat**. When credits run out on Free, AI Agents pause while *messaging, channels, and calls keep working*.
- **Controls & privacy claims (`use-cases`, `security`, `pricing`):** States agents read only channels they were added to; sending/publishing/spending asks first; data is never used to train models; GDPR compliant, HIPAA BAA on Enterprise, SOC 2 Type 1/2 + ISO 27001 + ISO 42001 marked *"in process"*.
- **Unverified / marketing-only:** Concrete UI mechanics for creating an AI Contact *"by sending a message"*, multi-agent conflict resolution, inline mini-app persistence/schema, and proactive heartbeat UX are illustrated in marketing examples without deep public product docs.

### 3.2 Documented Integration / Agent-Attachment Boundary

Unlike Orchestra, **Sila/Soah publishes an unusually crisp MCP permission contract** (`sila-5fef7b7c.mintlify.app/tools/overview`, Nov 30, 2026):

- **Dynamic, live-role permission resolution:**
  - Permission level (`read | member | admin`) is **NOT stored in the token**. It is **resolved on every request** from the authorizing user's live workspace role, capped to `read-only` if checked at OAuth consent. Role changes take effect on the very next request with zero reconnect.
  - **Dual enforcement:** filters `tools/list` *and* enforces the same allowlist on `tools/call` (returning which role would unlock a denied tool).
  - **`sila_whoami` introspection:** returns `authorizedByUserId`, role, effective level, read-only cap, channel scope, and exact readable/postable channels & DMs.
- **Tool tiers (highlights):**
  - `read`: `sila_search_messages`, `sila_semantic_search` (unified messages/files/knowledge graph), **`sila_context_query`** (filesystem-style `ls`, `cat`, `grep`, `resolve` over workspace context!), `sila_traverse_graph`, `sila_get_thread`, `sila_read_meeting_notes`, `sila_transcribe_message`, `sila_list_notifications`, etc.
  - `member`: posting/editing/deleting *own* messages only, `sila_send_dm` (*only to authorizing user!*), reactions, **`sila_save_channel_knowledge`** & **`sila_edit_channel_knowledge`** (surgical find-and-replace!), skill creation/edit, agent CRUD, **`sila_set_agent_heartbeat`** (toggle proactive check-ins), `sila_write_automation` + **`sila_test_automation`** (sandboxed test run), notification settings.
  - `admin`: channel create/update/nest (`sila_move_channel`), add members/agents, invites, pins, workspace rename/logo.
- **Ephemeral run-scoped tools for outside AI Agents:** When an external agent is `@mentioned`, it temporarily gains **6 run-only tools** for the duration of that run: `sila_ask_user`, `sila_wait_for_answer`, `sila_check_messages`, `sila_request_permission`, `sila_update_task_progress`, and `sila_attach_file`. **They disappear when the run ends.**
- **Explicit "Never available to connected agents" human-only allowlist:** Destructive/irreversible ops stay strictly human-only regardless of role: **archiving channels, removing channel members, inviting external guests, deleting automations, and deleting an AI Agent's scheduled dispatches**. Hosted-only runtime internals (task cards, agent computer/browser, internal handoffs, self-applying skills, self-scheduling wake-ups) are also excluded from external callers.
- **Documented unknowns:** No public WebSocket/SSE event-wire spec or webhook retry/signature spec was found in the browsed pages (`Authentication`, `Connect your agent`, `Errors`, and `run contract` pages were linked in nav but not browsed). Also unclear whether external MCP clients can participate as independent *seated* members vs. always acting under `authorizedByUserId`.

### 3.3 "Unplug All the AI" Litmus Test Assessment

- **Documented partial pass (billing-proven core survival, AI-heavy product framing).**
  - *Documented:* Pricing FAQ explicitly guarantees that when Free-tier AI credits run out, *"Messaging, channels and calls always keep working."* The human-only destructive allowlist and live-role permission check are clean participant-agnostic security mechanics.
  - *Unknown / tightly coupled:* Hosted AI Agents, inline generated mini-apps, automatic knowledge-graph extraction, and *"shared company intelligence"* are central to the Soah value proposition; how cleanly those decouple at the storage layer is undocumented.

### 3.4 Inspiration / Adopt-as-Pattern Verdict for Theseus

- **Zero code adoption.** Proprietary platform; inspiration only.
- **Backend / protocol contracts (standout security/auth blueprints for Theseus's MCP & harness layer):**
  - *Adopt pattern:* **Live-role permission resolution per request + dual `tools/list` & `tools/call` enforcement + `whoami` scope introspection** (never bake mutable roles into long-lived tokens; reflect revocations immediately).
  - *Adopt pattern:* **Explicit human-only destructive allowlist** extending Theseus's `core/notes_sharing.py` (`SHARING_UI_ONLY_ERROR`) to comms/automation ops: archiving rooms, removing members, inviting external guests, deleting schedules/automations.
  - *Adopt pattern:* **Ephemeral run-scoped interaction tools** (`ask_user`, `wait_for_answer`, `request_permission`, `update_task_progress`, `attach_file`) bound strictly to an active run lease and revoked when the run finishes.
  - *Adopt pattern:* **Filesystem-style `context_query` (`ls | cat | grep | resolve`)** + **surgical find-and-replace editing** for room knowledge docs (`channel_knowledge`) + **sandboxed `test_automation`** before enabling scheduled runs.
  - *Adopt pattern:* **`sila_send_dm` self-scope guard** (preventing a user-authorized external MCP client from DMing arbitrary third parties on the user's behalf without separate authorization).
- **UI surface ideas (require explicit owner sign-off — do NOT build unprompted):**
  - Unified **People + AI Contacts** directory with instant DM/Call actions (WhatsApp-shaped simplicity for non-technical users).
  - Compact inline `Learned: ...` footnote strip under agent messages showing distilled norms written to shared knowledge.
  - Inline generated mini-app/tracker summary cards inside conversations.

---

## 4. Slashwork (`slashwork.com`) — *Design & protocol inspiration only; zero code adoption*

*Closed-source commercial SaaS (London-based team, US parent; founded by former Facebook Workplace / News Feed / Groups engineers). Currently onboarding design partners via waitlist/demo.*

### 4.1 Product & Conversation Surface

- **Three explicit communication modes (`slashwork.com/groups-chats-and-channels`) — "separates the crucial from the casual":**
  1. **Groups (async-first):** Structured long-form posts (announcements, RFCs, brainstorms) with **multi-level discussion threads**, pinning, privacy tiers (`open`, `closed`, `secret`), activity-bumped ordering, and an AI-ranked feed (*"tuned for moving fast, not virality"*). Features **Detailed Seen State** (shipped Aug 6, 2026: who saw each post/comment) and roadmap **Guaranteed Reach** (keeps critical posts pinned at top-of-feed until definitely seen) + dwell-time analytics.
  2. **Chats (real-time, WhatsApp/Messenger-shaped):** Quick, informal, small-distribution messaging so lunch plans and rapid 1:1 back-and-forth never crowd out durable Group posts.
  3. **Channels (high-density automation & data streams):** Dedicated surface for error logs, website signups, GitHub commits, Linear task events, and deploy streams—**explicitly forbidding machine spam inside human-to-human Groups/Chats**. Adds **two levels of subthreading** (`features`) for incident-response clarity, and lets agents triage/filter log lines.
- **Durable, searchable notifications (`features`, `roadmap`):**
  - Explicitly rejects ephemeral notifications: *"Slashwork notifications are durable — they don't disappear the moment you touch them. They're searchable within themselves."*
  - Roadmap: **Stacked notifications with AI plain-English summaries** (grouped cards rather than a flat wall of pings).
  - Marketing claim (*unverified backend mechanics*): configuring notifications conversationally via a personal agent (*"no settings screens or mute controls"*).
- **Slack interoperability & migration (`features`):** Claims full Slack import with **AI-powered sub-thread detection** (reconstructing threads when people replied inline instead of threading in Slack) plus in-progress two-way sync mapping **Slashwork ranked posts ↔ Slack channels**.
- **AI status honesty (`roadmap`, Oct 28, 2026):** **Personal AI Agents** (OpenAI-backed, responding/commenting/reacting in Groups with custom prompt/personality) are explicitly marked ***"In Progress — still a work in progress and not generally available"*** (despite homepage copy sounding broadly live). **AI Post Drafting** is *"Not Yet Scoped"*.

### 4.2 Documented Integration / Agent-Attachment Boundary

- **100% dogfooded, introspectable GraphQL API (`features`, `roadmap`):**
  - Slashwork's own web and mobile apps consume **the exact same GraphQL API** exposed to developers (with an in-app GraphiQL playground at `https://<your-instance>.slashwork.com/graphiql.html`).
  - **Deliberate "LLM-introspectable API" stance:** Rather than rushing an MCP server, Slashwork keeps GraphQL introspection enabled so coding agents (Claude Code, Gemini) can read the schema and write integrations directly from an instance URL + access token.
  - **MCP Server Integration:** Explicitly marked ***"Scoped, Not Started"*** on the roadmap (Oct 28, 2026).
  - **API key management:** Self-service UI still rolling out; design partners receive manually provisioned keys.
- **Webhooks & external ecosystem:** Marketing names *"GraphQL API & Webhooks"*, **but no public webhook schema, signing scheme, retry policy, or GraphQL SDL/subscription docs** were found. Secondary evidence from an external open-source helper (`SkipLabs/skiphooks`) confirms Bearer-token GraphQL usage in practice (receiving GitHub webhooks with HMAC verification, forwarding markdown posts to Groups, paginated post fetches up to 10 pages × 100, and formatting `post → comments → replies` for Claude digests).

### 4.3 "Unplug All the AI" Litmus Test Assessment

- **Strong pass for the 3-mode core; AI is an overlay on ranking/triage.**
  - *Documented:* Groups/posts, Chats, Channels, two-level subthreading, Seen State, Guaranteed Reach, org charts, and the dogfooded GraphQL API all represent classic deterministic collaboration primitives (inheriting Facebook Workplace DNA). AI adds feed ranking, semantic/image search, notification summarization, log-stream filtering, and optional draft/agent features.
  - *Caveat:* If notification config truly abandoned manual mute/settings screens in favor of natural-language-only agent config (as marketing claims), unplugging AI would strand notification preferences — a good anti-pattern warning for Theseus!

### 4.4 Inspiration / Adopt-as-Pattern Verdict for Theseus

- **Zero code adoption.** Proprietary platform; inspiration only.
- **Backend / protocol contracts:**
  - *Adopt pattern:* **Three-mode container flag (`group_post | chat | log_channel`)** in Theseus's Comms Server so high-volume machine/tool/CI/webhook events stream into scannable `log_channel` containers instead of polluting human or agent dialogue rooms.
  - *Adopt pattern:* **100% API parity (dogfooded self-describing contract)** — keep FastAPI OpenAPI schemas clean, typed, and introspectable so coding agents can integrate cleanly even without dedicated MCP wrappers for every endpoint.
  - *Adopt pattern:* **Durable, searchable notifications with optional grouping/stacking keys** (already prioritized in synthesis to replace Theseus's destructive pop-and-clear `GET /api/tasks/notifications`). Keep **deterministic mute/subscription controls** underneath any natural-language agent helper—never hide settings behind an LLM!
  - *Adopt pattern:* **Guaranteed-Reach / ack-required broadcast flag** for critical workspace/system announcements (paired with `last_acked_seq` watermarks).
  - *Adopt pattern:* **Two-level reply depth cap** for structured incident/post threads (richer than Slack's 1-level, bounded enough to avoid infinite nesting).
- **UI surface ideas (require explicit owner sign-off — do NOT build unprompted):**
  - Distinct visual layouts for **Posts** (async doc-like feed) vs **Chats** (compact real-time bubbles) vs **Channels** (dense log/event viewer).
  - Stacked notification inbox with expandable summaries.
  - Post-level **Seen / Read reach analytics** drawer.

---

## 5. Brief Grok Bot Benchmark Note *(Positioning Anchor for Buzz & OpenMausBot)*

*Grok Bot (`docs.grok.com/grok-bot/*`, SpaceXSI/xAI, docs updated Dec 3–17, 2026) is included strictly to clarify what `block/buzz` and `milind-soni/OpenMausBot` publicly position against—not as a full platform audit.*

### 5.1 What Grok Bot Actually Documents

- **Product model:** A roster of durable named **Bots** (with skills, routines, voice notes/calls, and marketplace templates). One starred **primary Bot** handles proactive check-ins (*Suggested routine* cards with `Add`/`Dismiss`, auto-switching polling routines to event triggers and reporting after the move); **Team Bots** cannot be primary.
- **Key architectural trade-off — one shared cloud computer per user (`how-grok-bot-works`, `approvals-security-and-privacy`):** All of a user's Bots share *one* persistent cloud computer (files, terminal, browser logins, separate screens). Docs are commendably blunt: ***"Your Bots aren't separated from each other… Do not use separate Bots as a security boundary."*** Team Bots similarly expose the owner's added apps, secrets, skills, and files to every teammate chatting with them.
- **Memory model (`bots`):** Per-Bot memory + tiny cross-Bot profile (`name`, `timezone`). **No memory UI for personal Bots** (inspect/correct/forget via chat); Team Bot learnings require owner/manager approval.
- **Approvals & credential hygiene (`approvals-security-and-privacy`):**
  - **Auto Review** (model-based, on by default) + plain-word Custom Rules (`Ask first` beats `Allow automatically`, max 20 each).
  - **Multiplayer card locking:** In Slack threads and group chats, **only the person whose message triggered the Bot can approve**, and group cards suppress `Always allow`.
  - **Expiry asymmetry:** Chat-initiated approval cards do *not* expire; background/routine approval cards **expire after 30 minutes** (sending a new chat message also closes open cards!).
  - **Vault / Secure Form:** Logins and secrets fill **by reference**, masked and excluded from transcripts and model context (note caveat: saved payment card numbers *are* readable by the Bot in-app to type at checkout). Local-computer execution defaults to `Ask every time`.

### 5.2 What Buzz & OpenMausBot Explicitly Position Against

| OSS Project | Explicitly Positions Against? | Core Counter-Position (Verified from Primary Source) |
| --- | --- | --- |
| **Buzz** (`block/buzz`, Apache-2.0) | **No mention of Grok Bot** in Block's launch engineering blog (`engineering.block.xyz/blog/buzz`, 2026-07-21). Positions against **Slack + copy-paste middleware** and **credential-borrowing bots** (*"bots play dress-up as us"*). | Gives every human & agent a portable Nostr keypair + signed delegation (**"authorization does not erase authorship"**), ACP adapters (Claude Code / Codex / Goose), and TLA+-checked Git-on-object-storage inside channels. |
| **OpenMausBot** (`milind-soni/OpenMausBot`, Apache-2.0) | **YES — explicitly positions against Grok Bot** (plus Meta Muse, OpenAI dots, Cue by Manus, Instinct) in `README.md`. | Keeps the *"messaging app roster of bots"* UX shape, but rejects Grok-only cloud lock-in and shared vendor computers: **local-first harness** (`127.0.0.1:8799`, `~/.openmausbot`), BYO `claude`/`codex` CLIs + Grok Build SDK, **per-bot computer choice** (cloud desktop / local VM / opt-in host control, Wayland fail-closed), secret-free portable team Markdown+YAML packages (connections off, routines paused), and a **bounded stdio MCP control plane** that excludes approval grants, deletion, settings, credentials, and computer lifecycle. |

### 5.3 High-Leverage Pattern Takeaways from the Grok Bot Note

- **Backend contracts worth borrowing for Theseus:** **Group-chat requester-only approval locking + hiding `Always allow` in shared rooms**; **30-minute expiry on background-initiated approval cards** (vs. indefinite wait on interactive turns); **credential fill-by-reference** (never leaking raw secrets into transcripts); **explicit "bounded MCP control plane"** (OpenMausBot's exclusion of approval grants and credentials aligns with Sila/Soah's human-only allowlist!).
- **Anti-patterns to avoid:** Sharing one mutable filesystem/credential session silently across unrelated agents; dropping settings/memory UIs completely in favor of chat-only editing (personal Bot memory has no browser).

---

## 6. Intra-Cluster Comparison & Deduplication Matrix

*(Complements—does not repeat—the Discord / Slack / Lark comparison in [2026-12-19-comms-commercial-ux-patterns.md](2026-12-19-comms-commercial-ux-patterns.md) and the OSS matrix in [2026-12-19-comms-synthesis.md](2026-12-19-comms-synthesis.md).)*

| Dimension | Ando (`ando.so`) | Orchestra (`orch.so`) | Sila / Soah (`silahq.com`) | Slashwork (`slashwork.com`) | Grok Bot *(benchmark note)* |
| --- | --- | --- | --- | --- | --- |
| **Core metaphor** | Slack-like team chat; **agents are members**, not apps | **Chats *are* tasks** (7 chat types incl. Task/Project chats) | **WhatsApp/Messenger-shaped** People + AI Contacts/Agents | **3-mode comms:** async Groups + live Chats + log Channels | **Personal/team Bot roster** on a persistent cloud computer |
| **Agent seat & billing** | Own member, profile, inbox; **$0/agent seat** | Member in Orchestra Next beta; free tier + BYO CLI | Contact/member; **$0/agent seat**; pooled workspace credits | Personal AI agents (OpenAI-backed, *not GA*) | Tied to xAI/Grok Build plan + Team/Enterprise tiers |
| **Inbox / wake policy** | `Notify` ceiling (`disabled \| mentions_dm \| relevant [+1–2s judge] \| all`), per-channel proactivity, loop caps, Bridge trigger firewall, `reply_verified` check | Undocumented for beta; project `auto-follow` for humans | Proactive heartbeat toggle (`sila_set_agent_heartbeat`); external wake spec undocumented | Not publicly documented; durable searchable human notifications | Primary Bot proactive check-ins; Suggested Routine cards; auto-switch polling → event trigger |
| **Anti-noise / context container** | **Workrooms** (1 in-place card in channel; `Summary` / `Traces`) + **Tasks** (`shared_note` + `stateVersion`) | **1:1 Task ↔ Chat**; message → task/subtask/checklist/description | Channels, DMs, shared customer channels, channel knowledge docs | **Groups** (posts + Guaranteed Reach) vs **Chats** vs **Channels** (machine logs; 2-level subthreads) | Separate Bot threads + `Hide from sidebar` + primary Bot triage digest |
| **Agent attachment / API boundary** | **Best-documented transport:** OAuth/API-key MCP (`compact-v1`), `ando.realtime.v1` WS (60s ticket, ordered ACK, 24h resume), MCP Events (`agent.wake`, Standard Webhooks), `local-tool://` runner (`ando up`) | Local CLI runner (`orch.so/next`); **no public API/MCP/webhook docs found** | **Best-documented auth:** MCP with live-role resolution, dual `tools/list` + `tools/call`, `sila_whoami`, 6 ephemeral run-scoped tools, human-only destructive allowlist | **100% dogfooded introspectable GraphQL API** (`graphiql.html`); MCP *"Scoped, Not Started"*; webhook schema undocumented | Custom MCP/plugins, cloud computer, Vault by-ref, `Auto Review` + requester-locked group approvals |
| **"Unplug all the AI" test** | **Partial pass** (core chat/Jams/Wiki/Tasks work; hosted agents/judge/nightly wiki depend on AI) | **Strong pass** (human-first 2025 core; zero AI required) | **Partial pass** (Free tier explicitly keeps chat/calls alive when credits hit 0) | **Strong pass** for 3-mode core *(anti-pattern warning if mute prefs are chat-only)* | **Fails as comms core** (product *is* AI agents + computer) |
| **Migration / interop** | Selective Slack import/sync (180d backfill, 2-way on Pro/Business; DMs opt-in) | Import/sync undocumented | Cross-company shared channels; 2,000+ app connectors | Slack import (AI sub-thread detection) + in-progress 2-way sync | Slack/Teams/Meet/Zoom integrations (`Team Bots`) |
| **Unique idea NOT already in Discord/Slack/Lark** | **4-tier response-speed badge**, **`reply_verified` receiving check**, **Workroom 1-card collapse**, **`ack-before-reply` inbox WS**, **Bridge agent-as-context firewall** | **Every Task owns a chat** + **2-click message → checklist/description/task** + **cross-workspace Personal chat** | **Per-request live-role MCP resolution**, **6 ephemeral run-scoped tools**, **`sila_context_query` (`ls/cat/grep/resolve`)**, **human-only destructive allowlist** | **Explicit `log_channel` separation from human chat**, **durable searchable notifications**, **Guaranteed Reach**, **LLM-introspectable dogfooded GraphQL** | **Requester-locked group approvals**, **30-min background card expiry**, **Vault fill-by-reference** *(and explicit shared-VM non-boundary lesson)* |

---

## 7. Open Questions & Verification Notes

### 7.1 Pages Directly Browsed vs. Snippet-Only / Unreachable

- **Directly browsed (full or truncated by payload size):**
  - Ando: `docs.ando.so/docs/ando-mcp`, `docs.ando.so/docs/agents`, `ando.mintlify.app/developers/realtime`, `docs.ando.so/docs/workrooms`, `docs.ando.so/docs/workrooms/start`, `docs.ando.so/docs/tasks`, `docs.ando.so/docs/external-agents/instinct`, `www.ando.so/features/ai-agents`, `/features/rooms`, `/features/slack-import`, `/faq` *(truncated)*, `/agents/mcp`, `/blog/claude-code-in-slack`, `/blog/messaging-vs-orchestration`, `/blog/slack-api-for-ai-agents` *(truncated)*, `/learn/multi-agent-collaboration`, `greenlitbooks.com/field-notes/is-ando-safe`.
  - Orchestra: `orch.so/`, `orch.so/next?ref=betalist`, `docs.orch.so/start-guide/basics`, `/chats/chats-basics`, `/chats/key-chat-features`, `/chats/key-messages-features`, `/projects/key-project-features`, `/tasks/tasks-basics` *(truncated)*.
  - Sila / Soah: `silahq.com/`, `/thesis`, `/pricing`, `/security`, `/use-cases/why-shared-company-intelligence-matters`, `sila-5fef7b7c.mintlify.app/app/welcome`, `sila-5fef7b7c.mintlify.app/tools/overview`, `www.ycombinator.com/launches/SSq-sila-agent-native-messaging-platform`.
  - Slashwork: `slashwork.com/`, `/features`, `/groups-chats-and-channels`, `/roadmap` *(truncated)*.
  - Benchmark context: `docs.grok.com/grok-bot/overview`, `/bots`, `/initiative`, `/how-grok-bot-works`, `/approvals-security-and-privacy`, `docs.x.ai/grok-bot`, `engineering.block.xyz/blog/buzz`, `github.com/milind-soni/OpenMausBot/blob/main/README.md` *(truncated)*.
- **Unreachable / returned error via `google:browse`:** `docs.ando.so/llms.txt`, `/docs/realtime`, `/docs/webhooks`, `silahq.com/llms.txt`, `docs.orch.so/llms.txt`, and `raw.githubusercontent.com/...` URLs (Ando's realtime doc was fetched instead via its canonical Mintlify URL `ando.mintlify.app/developers/realtime`, and OpenMausBot via `github.com/.../blob/main/README.md`).
- **Snippet-only references:** `offloop.org/compare/offloop-vs-ando`, `SkipLabs/skiphooks/blob/main/CLAUDE.md`, Google Play/App Store listings for Sila Messenger, and `rywalker.com/research/ando` *(checked in search only, not cited as primary proof)*.

### 7.2 Marketing Claims Flagged as Unverified / Contradictory

1. **Ando SOC 2 status:** Current marketing navigation (`www.ando.so/*`) links *"Trust Center — SOC 2 Type II report"*, whereas the independent Sept 28, 2026 review (`greenlitbooks.com`) quoted Ando's security page as *"SOC 2 Type I certified and working toward Type II"*. Status may have progressed between Sept and Dec 2026; unverified without inspecting the Trust Center report directly.
2. **Ando data-training & subprocessor posture:** Sept 2026 review noted unnamed model providers/subprocessors and no explicit training opt-out; current privacy/terms pages were **not** re-browsed in this pass.
3. **Ando's Slack comparisons:** `blog/slack-api-for-ai-agents` and `blog/messaging-vs-orchestration` are authored by Ando's founder (explicit vendor point of view); all Slack facts in Theseus should defer to the primary Slack docs in [2026-12-19-comms-commercial-ux-patterns.md](2026-12-19-comms-commercial-ux-patterns.md).
4. **Sila → Soah naming & "AI builds custom apps" claims:** Product branding is visibly mid-transition between `Sila` and `Soah` across pages updated Nov–Dec 2026. Inline custom mini-apps (*Launch Board*, *Supplier Orders*, *Outreach Tracker*) and *"create an AI teammate by sending a message"* are shown in marketing illustrations without technical docs verifying persistence, permissions, or editing semantics.
5. **Slashwork GA readiness:** Homepage copy describes AI agents, AI-powered notification aggregation, conversational notification rules (*"no settings screens"*), and Slack interop as headline capabilities, while `/roadmap` (Oct 28, 2026) and `/features` FAQ explicitly mark **Personal AI Agents** as *not GA*, **MCP Server** as *Scoped, Not Started*, **Guaranteed Reach** as *Scoped, Not Started*, and **two-way Slack interop** as *currently building*.
6. **Orchestra "AI operational assistant" & API:** Homepage showcases an `@Orchestra` analytics bot and older blog copy mentions API integrations, but no public documentation confirms either surface's implementation or availability.

### 7.3 Undocumented Internals (Do Not Assume)

- **Ando:** Exact loop-limit integer thresholds, internal implementation of the `1–2s` *"participation judge"* (secondary competitor claims *"Conformal Gate"* — unverified in primary docs browsed here), `ando up` local sandbox isolation internals (OS-level vs. command-wrapper), dedicated **Hermes** guide contents, and internal storage/database engine.
- **Orchestra:** Wire/event protocol, API/webhook/MCP surface, Orchestra Next agent-permission model, and how local CLI sessions map onto Task chat history/reconnects.
- **Sila / Soah:** Event push/wake transport (WS/SSE/webhooks) for external MCP clients, `run contract` lifecycle/timeout details, inline mini-app runtime & storage, and whether external MCP agents can hold independent seats distinct from `authorizedByUserId`.
- **Slashwork:** Complete GraphQL SDL schema, real-time subscription transport (WS/SSE/GraphQL subscriptions), webhook payload/HMAC signing/retry semantics, and AI feed-ranking / notification-stacking internals.

### 7.4 Open Design Questions for Theseus

1. **Agent attachment UX parity:** Should Theseus explicitly adopt Ando's 3-way split (`seated_agent` vs `delegated_human_client` vs `local_runner`) with a `reply_verified` check and 4-tier latency badge in the backend principal registry?
2. **Container mode taxonomy:** Should Theseus's planned Comms Server room modes extend `flat | topic_first` (from the master synthesis) with **`log_channel`** (Slashwork machine-stream isolation) and **`broadcast`** (Orchestra publisher-only channel)?
3. **Ephemeral run-scoped MCP tools:** When Theseus exposes MCP/external-harness rooms, should interactive tools (`ask_user`, `request_permission`, `update_task_progress`) be granted only for the active run lease (Sila/Soah pattern) and should destructive room/schedule ops join `SHARING_UI_ONLY_ERROR` as an explicit human-only allowlist?
4. **Approval expiry & group-room locking:** Should `ToolApprovalStore` distinguish *interactive-turn* approvals (no timer) from *background/scheduled-run* approvals (e.g., 30-minute expiry per Grok Bot), and enforce requester-only approval + suppress `Always allow` inside shared multi-participant rooms?

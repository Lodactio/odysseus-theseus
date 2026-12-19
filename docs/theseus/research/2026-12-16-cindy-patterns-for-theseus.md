# Cindy patterns mapped to Odysseus-Theseus

- **Date:** 2026-12-16.
- **Sources:** Cindy (`github.com/makecindy/cindy`) commit `200f4e82a4f7fdd314ea34d33c274892aa24f9d7`, read-only; this repository at branch `claude/project-thread-7rtnrz` (base `d43c267`). Seven parallel researchers each covered one area; the companion documents carry the `path:line` citations. A sample of the most surprising Odysseus claims was re-checked by hand (see "Verified findings").
- **License:** Cindy is Apache-2.0 (Copyright 2026 XD Inc.; see its `NOTICE`). Apache-2.0 code may be ported into this AGPL-3.0 project one-way, provided the Apache license text and NOTICE are kept and changed files are marked; record any port in `THIRD_PARTY_PROVENANCE.json`. `packages/model-compat` also contains MIT-licensed code (OpenCodex), and `packages/opencli-vendor` is vendored Apache-2.0 OpenCLI; ports from those carry their own attribution. The companion documents describe designs in our own words and copy no code.
- **Status:** research only. Nothing here is a decision; proposals need an entry in [decisions/](../decisions/) before implementation.

## What Cindy is

Cindy is an Electron desktop agent (plus mobile, headless and remote-daemon apps) that drives **Claude Code, Codex and Pi as bundled child-process harnesses**, and any third-party engine speaking the **Agent Client Protocol (ACP)**. The host owns the transcript, so a task can switch harness between any two turns. Around that it adds Lead/Worker orchestration ("Orca"), long-running goals, automations that follow pull requests, per-turn git savepoints and change sets, shared memory over MCP, MCP Apps, plugins, and protocol bridges that let any harness use any configured model.

For Theseus this is the closest existing system to the stated goal: a platform where harnesses are interchangeable and share inference, memory, tools and scheduling. Where SillyTavern informed limits and settings, Cindy informs **phases 3 to 6 and 9**: the harness contract, shared services, registry and switching, external harnesses and evaluation.

## Companion documents

| Area | Document | Items |
| --- | --- | --- |
| H | [Harness switching and handoff](2026-12-16-cindy-harness-switching-and-handoff.md) (contract sketch in §8) | H1-H33 |
| P | [Providers, models and context](2026-12-16-cindy-providers-models-and-context.md) (relation to SillyTavern in §8) | P1-P36 |
| T | [Tools, plugins and extensions](2026-12-16-cindy-tools-plugins-and-extensions.md) | T1-T45 |
| L | [Timers, limits and defaults](2026-12-16-cindy-timers-limits-and-defaults.md) (default-value catalogue) | L1-L21 |
| O | [Orchestration and automation](2026-12-16-cindy-orchestration-and-automation.md) | O1-O46 |
| M | [Memory, prompts and sessions](2026-12-16-cindy-memory-prompts-and-sessions.md) | M1-M39 |
| E | [Engineering practices](2026-12-16-cindy-engineering-practices.md) | E1-E41 |

## The rule this research serves

Never hardcode model- or hardware-dependent limits; make them settings with sensible defaults or derive them from model capabilities. Security guards may stay constants.

Cindy is a good source of **designs and default values**, not of a settings design. The timers researcher counted about 2,700 named timer constants and found only three user settings (per-model compaction percentage, per-model context limit, Claude idle release). Odysseus is already ahead here after Magic Begone. Every Cindy value adopted below enters Odysseus as a setting with Cindy's value as the default.

## Where Odysseus is already ahead

The contract should plug these in rather than copy Cindy's versions.

| Odysseus strength | Source | Cindy counterpart |
| --- | --- | --- |
| Sealed, single-use exact-action approvals; approval gate that arms after untrusted content enters context | `src/tool_approvals.py`, `src/interactive_gate.py` | A 170-line if-chain on server and tool names (T14); "Full access" mode always offered to ACP engines (H12) |
| Durable effect log that marks interrupted actions | `src/agent_runtime/effect_log.py` | Retry classifier only |
| Deterministic completion evidence | `src/agent_evidence.py` | Goal loop trusts the model's "complete" verdict (O19) |
| Verified process termination | `src/process_lifecycle.py` | Orphan reaping by command-line pattern match (H19) |
| bubblewrap containment | `src/containment.py` | Node plugin workers run with full user privileges (T33) |
| Limits as settings; capability schema with source and confidence | `src/model_capabilities.py`, Magic Begone | Hardcoded; capability schema without provenance |
| Opt-in request snapshot | see M doc §3 | Cindy measures prompts but does not version or replay them |

## Ranked promotions

Ranking combines value to the multi-harness goal, how many areas independently converged on the item, and effort. IDs point to the companion documents.

### Tier 1: the harness contract (phase 3), decide before freezing it

| Rank | Promotion | IDs | Odysseus target | Phase | Value / effort |
| --- | --- | --- | --- | --- | --- |
| 1 | **Two-part contract.** A `Harness` adapter per kind (closed list, exhaustive dispatch, no silent fallback to native) and a `HarnessSession` handle with a small required core: send, steer, abort, graceful stop, close(reason), events, usage snapshot, interaction resolver. Everything else is capability-gated and raises `NotSupported` | H1, H2, H6 (avoid Cindy's ~60-member handle) | new `src/harness/`; `src/agent_loop.py`, `src/agent_runtime/` behind it | 3 | High / M |
| 2 | **One typed event envelope** carrying turn generation and an attempt token; Odysseus's ~40 SSE types map onto about 17 kinds, the rest travel as extension events so the UI is unchanged | H7, H8 | `src/event_bus.py`, SSE emitters | 3 | High / M |
| 3 | **Capability status per feature, with a reason**, both static and negotiated per session; the UI reads it | H21, P3, P21 | `src/execution_capabilities.py`, `src/model_capabilities.py` | 3, 5 | High / S |
| 4 | **Wire-compatibility rule** for the contract: add fields only, preserve unknown fields, use new behaviour only when the peer declares a capability flag | E37 | contract spec, decision record | 3 | High / S |
| 5 | **One interaction resolver** for approvals and questions, bridged to `ToolApprovalStore` so external harnesses get sealed approvals; approvals found in history are never new permission | H10, T12 | `src/tool_approvals.py` | 3, 4 | High / M |
| 6 | **Task id separate from native session id**, compare-and-set writes on the native id; one run-status vocabulary that survives restart (Odysseus has three status sets and in-memory `agent_runs`) | H3, O41, O46 | `src/agent_runs.py`, `core/session_manager.py` | 3, 10 | High / S-M |
| 7 | **Detachable runs and recovery:** sequence numbers, `attach(since_seq)`, bounded replay buffer with a lossy flag; on restart try native resume, then native load, then fresh session with a rebuild note; record the in-flight turn and resume with a fixed "check progress, do not repeat side effects" message | H16, H17, M31 | `src/agent_runs.py`, `src/agent_runtime/` | 3, 10 | High / M |
| 8 | **Turn stall watchdog driven by last activity**, sleep-aware (re-arms after laptop sleep), paused during approvals and background tasks; auto-resume of interrupted turns with a classifier, caps and jittered backoff. All limits are settings | L1, H14, H15 | `src/agent_loop.py` | 3 | High / M |
| 9 | **Usage snapshot per session**, per-model, with cache read/write tokens and the model actually served; cumulative counters converted to deltas with reset detection | H20, P25 | `src/llm_core.py:133`, `src/model_pricing.py` | 3, 9 | High / M |
| 10 | **Recovery stays inside the fault:** one harness failing never restarts shared services | E32 | supervisor design | 3, 10 | High / S |

### Tier 2: switching and sharing between harnesses (phases 4 to 6)

| Rank | Promotion | IDs | Odysseus target | Phase | Value / effort |
| --- | --- | --- | --- | --- | --- |
| 11 | **Deterministic handoff builder** (no LLM): framing that says the workspace outranks the record, a work ledger (changed files, commands, failures) built from Odysseus's journal and effect log, a chronological replay fitted to the target model's window, and a host tool to fetch verbatim history. The same builder serves rewind, context overflow, smaller-window model switch and failed resume. Cindy's best idea | H24, M26 | new `src/harness/handoff.py` | 3, 5 | High / M |
| 12 | **Switch takes effect on the next send**; the pending handoff is consumed only when that send commits. **Parked sessions:** switching back to a harness used earlier resumes its native session and replays only the delta since a watermark | H27, H26 | registry | 5, 6 | High / M |
| 13 | **Inbound model gateway** serving `/v1/messages`, `/v1/responses`, `/v1/chat/completions` over Odysseus endpoints, loopback-only with a token per harness session, carrying reasoning state across protocols, so external harnesses can use any configured model | P8, P9, P12 | `src/llm_core.py` (today outbound only), new route | 4, 6 | High / L |
| 14 | **Capability resolver with a fixed layer order:** user value, curated force-override, live discovery, catalog, family default; working window kept separate from ceiling. Replaces `max(api, table)` at `src/model_context.py:500-510`. The contract passes the resolved window, max output and compaction percentage to each adapter, which writes them into the harness's own config and reports the value in effect | P1, P2, P21 | `src/model_context.py`, `src/model_capability_readers/` | 1, 4 | High / M |
| 15 | **Shared memory service exposed over MCP**, with each harness's own memory switched off while it is on; optional index-mode memory (dated one-line index frozen at session start so the prefix stays cacheable, entries fetched by tool) | M1, M2 | `src/memory_provider.py`, `mcp_servers/memory_server.py` | 4, 7 | High / M |
| 16 | **One transcript interchange format** (user, assistant, tool_use, tool_result, thinking) for imports and handoffs; Cindy imports from about 20 tools this way | M32 | new | 3, 6 | High / M |
| 17 | **ACP as the first external-harness protocol candidate.** Cindy's ACP adapter is its cleanest: exact protocol version in the handshake, MCP servers dropped if the agent did not advertise the transport, vendor extensions accepted under `_meta` only once echoed back | H section 1, T36 | phase 6 evaluation | 6, 8 | High / M |
| 18 | **One skills scanner** for Claude Code, Codex and Pi skill directories with one activation list for all harnesses | T38 | `services/skills` | 4, 5 | High / M |
| 19 | **Provider failover decision table:** auth, usage-limit, overload and unreachable switch provider; context overflow, invalid request and content filter do not; retry a turn only if no output was delivered | P15, L3 | `src/endpoint_resolver.py`, `src/llm_core.py` | 3 | High / S |

### Tier 3: execution environment features (phases 4 and 9)

| Rank | Promotion | IDs | Odysseus target | Phase | Value / effort |
| --- | --- | --- | --- | --- | --- |
| 20 | **Git savepoint every turn** on a private ref, via a temporary index with hooks, LFS and external drivers off; rewind for harnesses without native checkpoints. Keep one canonical store, not Cindy's three overlapping mechanisms | O11, O12, O15, O18 | new workspace service | 3, 4 | High / M |
| 21 | **Change set per turn** with undo/reapply and explicit partial reasons; the verifier reads the real diff instead of the 8000-character action summary (`src/agent_loop.py:17111`) | O13, O40 | `src/agent_evidence.py` | 4, 9 | High / M |
| 22 | **Goal runner** with max turns, token budget and no-progress limit as settings, a pure next-state function (complete, continue, blocked, waiting), and "complete" checked by `src/agent_evidence.py` | O19-O21 | `src/bg_jobs.py`, tasks | 3, 4 | High / M |
| 23 | **Paired harness benchmark:** results classed PASSED, FAILED_AGENT, ERRORED_INFRA, INVALID_TASK; retry infra errors only; stop on cost limit or unknown cost; Wilson 95% intervals; profiles record parent and diff; run digests freeze identity. 369 lines, portable with attribution | O34-O36 | phase 9 harness, `routes/compare_routes.py` | 5, 9 | High / S-M |
| 24 | **Automations:** pre-run check script (exit 0 runs, 2 skips); a webhook queue that deduplicates, debounces, batches and caps runs instead of answering 409 and dropping the payload; tasks that follow a PR and expire on merge; harness choice per task | O25-O28 | `routes/task/task_routes.py:1187-1212`, scheduler | 4-6 | High / S-M |
| 25 | **Tool output paging:** return head, tail and a structured summary plus an id, keep the full result, give the model a paging read tool (today the tail is discarded) | T19, T20 | `src/tool_utils.py:51-65` | 4, 7 | High / M |
| 26 | **MCP fidelity, then MCP Apps:** keep `structuredContent`, resource links and `_meta`; then an MCP Apps host (sandboxed cross-origin iframes, CSP from declared domains, page-only tools). Cindy routes all charts and forms through MCP Apps | T23, T24, T43 | `src/mcp_manager.py:712-740`, frontend | 4, 5 | High / S then L |
| 27 | **Lead/Worker orchestration** with typed dispatch receipts, a server-side queue per Worker and host-set caller identity; worktree isolation where externally triggered runs start read-only and never fall back to the shared directory. Do after the items above | O1-O4, O16, O17 | new | 3, 4, 10 | High / L |
| 28 | **Plugin manifest and isolation:** declared hosts, host-injected secrets, install records with package hashes, re-approval only for new permissions; run stdio MCP servers inside existing containment; plugins may supply whole harnesses over ACP | T29-T32, T36 | `src/mcp_manager.py`, `src/containment.py` | 4, 8, 10 | High / L |

### Tier 4: prompt and context engineering (phase 7)

| Rank | Promotion | IDs | Odysseus target | Phase | Value / effort |
| --- | --- | --- | --- | --- | --- |
| 29 | **Compaction never rewrites the stored conversation;** summaries are separate records | M25 | `src/context_compactor.py:865-900` | 3, 7 | High / M |
| 30 | **Prompts from named slots in one fixed order**, prompt text in resource files with a content hash recorded per request; log the byte size of each part on every request, never the text. Place per-turn volatile content (memory, RAG) after the stable prefix to keep prompt caching | M13, M20, M22, open question on cache placement | `routes/chat_helpers.py:1379`, `src/agent_loop.py` | 7, 9 | High / S-M |
| 31 | **Replay an overflowed turn automatically only if no tools ran** after the user message | M27 | `src/agent_loop.py` | 3, 10 | Medium / S |

### Tier 5: engineering practice (phases 1, 2, 10)

| Rank | Promotion | IDs | Odysseus target | Phase | Value / effort |
| --- | --- | --- | --- | --- | --- |
| 32 | **Rule checker with strict and ratchet rules;** the ratchet baseline is read from the PR's base commit so a PR cannot raise its own allowance. First rules: test hygiene (real sleeps, `sys.modules` patching, tests reading source) and a route walker that fails when a route has no declared privilege | E1, E7, E8, E19 | `scripts/`, CI | 1, 2, 10 | High / M |
| 33 | **Versioned migration ledger:** `schema_version` plus history rows with content hashes; refuse to write when the database is newer than the code; mandatory online backup; one `BEGIN IMMEDIATE` batch. Plus an upgrade test over snapshots of earlier releases. Today 69 unversioned `_migrate_*` functions log and carry on | E12-E14, E36 | `core/database.py:1051`, `:3020-3124` | 2, 10 | High / M |
| 34 | **Closed error codes for clients**, a log summariser that follows the cause chain, one boundary logs each failure (about 45 routes return `str(e)`) | E23-E25 | `core/exceptions.py`, routes | 1, 2, 10 | High / S-M |
| 35 | **Rules for a path:** each rule doc declares the paths it governs, an index is generated, CI fails when the index is stale or a glob matches nothing | E2 | `AGENTS.md`, `docs/` | 1, 2 | High / S |

## Quick wins (high value, small effort)

These can be done independently of the phase 3 design and are mostly security or correctness fixes found while comparing.

| # | Fix | IDs | Where |
| --- | --- | --- | --- |
| Q1 | Do not re-run a failed MCP call after reconnecting a built-in server; a write could run twice. Return the error and let the agent decide | T16 | `src/mcp_manager.py:686-700` |
| Q2 | Start Mermaid with `securityLevel: 'strict'` (today `'loose'`), unless rendered SVG is already sanitised downstream; check before changing | T42 | `static/js/markdown.js:94` |
| Q3 | Add cloud and package-manager credentials to the sensitive-path deny list: `.aws`, `.kube`, `.docker/config.json`, gcloud, gh `hosts.yml`, `.npmrc`, `.pypirc`, `.git-credentials`, `*.pem`, `*.key`, `*.p12`, `*.kdbx`; broaden log redaction (JWTs, private-key blocks, JSON field names, home-path user names) | T17, E21, E27 | `src/agent_runtime/path_policy.py`, `core/log_safety.py` |
| Q4 | Replace the fixed 0.5 s, 3-try retry with jittered exponential backoff as settings (Cindy: 2 s base, 30 s cap, ±25% jitter, 4 tries for overload; rate limits from 15 s, 2 tries; never retry quota exhaustion; honour `Retry-After` but fail fast past the stall budget). Make it the only retry layer, as Cindy does by setting SDK `maxRetries: 0` | L2, L3, L4 | `src/llm_core.py:271-272` |
| Q5 | Per-call MCP timeout for every server as a setting (Cindy 600 s; Odysseus has one only for browser MCP, env-only) | L6 | `src/mcp_manager.py` |
| Q6 | Compaction timeout from 30 s to a setting defaulting to 300 s | L9 | `src/context_compactor.py:31` |
| Q7 | A "confirm every call" approval tier: destructive and admin tools cannot receive task-wide grants | T12 | `src/tool_approvals.py` |
| Q8 | Visible health tracking for the utility model chain (Cindy: deterministic failures isolate at once, else 3 of last 10 warn, 5 isolate, retry after 60 s; make these settings) so titles and side jobs do not fail silently | P30, M34 | `src/endpoint_resolver.py` |
| Q9 | Unknown max output default of 16,000 tokens instead of `_ANTHROPIC_FALLBACK_MAX_TOKENS = 4096`, as a setting | L doc | `src/llm_core.py:97` |

## Verified findings

These Odysseus claims were re-read by hand at `d43c267` before publishing:

- `static/js/markdown.js:94` initialises Mermaid with `securityLevel: 'loose'`.
- `src/mcp_manager.py:686-700` repeats `_do_call` with the same arguments after reconnecting a built-in server.
- `src/context_compactor.py:880-900` builds a new history (system prefix, summary, recent messages) and passes it to `manager.replace_messages`, so the stored pre-split messages are replaced, not kept.
- `routes/task/task_routes.py:1187-1212` answers 409 when a webhook arrives while the task runs; the payload is not queued.
- `src/llm_core.py:271-272` sets `MAX_RETRIES = 3` and `RETRY_DELAY = 0.5`, used as a fixed sleep at `:3033` and `:3086-3136`.

## Avoid

| Cindy pattern | IDs | Why |
| --- | --- | --- |
| Session handle with about 60 optional, vendor-specific members | H6 | Keep the required core small; extras behind capabilities |
| "Full access" mode always offered to plugin engines | H12 | Approvals must not be bypassable by harness choice |
| Orphan kill by command-line pattern | H19 | Use Odysseus's verified termination |
| Thousands of hardcoded timers, a few undocumented env overrides | L20, L21, H33, E40 | Conflicts with the project rule |
| Unknown models inherit capabilities of the previous family generation; unknown Codex assumed 272k | P doc §8 | Prefer an explicit "unknown" state, per SillyTavern A5 |
| Characters ÷ 4 as the only token count | P doc §5 | Keep the tiered counter plan (SillyTavern E1) and calibration (E3) |
| Three overlapping undo mechanisms (~6,500 lines) | O18 | One canonical store |
| Lead reliability resting on a 75-line prompt pinned by tests | O10 | Enforce dispatch in code |
| Plugin workers with full user OS privileges | T33 | Use containment |
| Hardcoded `Asia/Shanghai` timezone in templates | O33 | Use the IANA zone stored per task (EXECUTION_PLAN H2) |

## Implementation status

| Items | Status |
| --- | --- |
| Quick wins Q1-Q9, rank 29 (compaction keeps the transcript) | Implemented (PR 8) |
| Ranks 1-5, 9, 10 (harness contract, events, capabilities, interaction bridge, usage) | Contract modules in `src/harness/` and [decision 0001](../decisions/0001-harness-contract.md); the chat path is not yet routed through it |
| Ranks 6, 7 (run status vocabulary, resumable run cursor, interrupted-turn recovery) | Implemented; auto-resume and the native-resume ladder remain |
| Rank 19 (failover table), 24 (webhook queue only), 25 (tool output paging), 30 (prompt part sizes, cache-friendly placement option), 31 (overflow replay), 32 and 35 (rule checker, rules index) | Implemented |
| Ranks 11, 16 (handoff builder, transcript format; [decision 0002](../decisions/0002-transcript-and-handoff.md)) | Implemented as library code; not yet called by a harness switch |
| Rank 14 (capability resolver layer order, per-model overrides, unlock) | Implemented; `src/agent_runtime/context_resolution.py` is still a separate resolver |
| Ranks 20, 21 (per-turn git savepoints, change sets, undo/reapply) | Implemented, off by default |
| Rank 24 (webhook body as untrusted task input, pre-run check) | Implemented; PR following is design only (no GitHub client) |
| Rank 26 first part (MCP structured content, resources, `_meta`, `mcp_ui` on tool events) | Implemented; MCP Apps rendering open |
| Rank 33 (versioned migration ledger, backups, downgrade refusal) | Implemented |
| Ranks 8, 12, 13, 15, 17, 18, 22, 23, 27, 28, 34; MCP Apps UI (26) | Open |

## Suggested next steps

1. Write a phase 3 decision record for the harness contract from ranks 1 to 10, using the H doc's contract sketch (§8) as the draft.
2. Decide whether to port Cindy's handoff assembly text and auto-resume classifier nearly verbatim (Apache-2.0 attribution) or rewrite them from the description (H doc open questions).
3. Take quick wins Q1 to Q3 as a small security PR, and fold Q4 to Q9 into the Magic Begone settings work.
4. Fix compaction (rank 29). The owner confirmed on 2026-12-16 that replacing the stored conversation with its summary is probably not intended: the summary should be what is presented to the model, while the full stored conversation stays available for recall.
5. Run the phase 6 survey with ACP support as one of the selection criteria.

# Cindy timers, limits and defaults: a reference catalogue for Magic Begone (area L)

- **Date:** 2026-12-16.
- **Sources:** Cindy, read-only clone at `/home/user/ref/cindy`, commit `200f4e82a4f7fdd314ea34d33c274892aa24f9d7`. Odysseus-Theseus at `d43c267` (branch `claude/project-thread-7rtnrz`).
- **License note:** Cindy is Apache-2.0 (Copyright 2026 XD Inc., NOTICE file). Apache-2.0 code is compatible with AGPL-3.0 one way, with attribution. This document records values and describes designs in our own words.
- **Status:** research only. Proposals need an entry in `docs/theseus/decisions/` before implementation.


## Summary

Cindy has more than 2,700 named timer, retry, TTL and interval constants across `packages/*`, `apps/desktop/src/main` and `apps/host/src` (grep count of `const` names containing TIMEOUT, _MS, INTERVAL, RETR, BACKOFF, DELAY, TTL, HEARTBEAT, STALL, IDLE or DEBOUNCE, tests excluded). Nearly all are hardcoded. Only a handful are user settings: the per-model compaction percentage (default 90 %, range 50-95), the per-model working context limit, and the Claude harness idle release (30 min). A few more are environment variables.

So Cindy is not a model for *how* to expose limits. It is a good source of **default values** and, more importantly, of **timer shapes** that Odysseus lacks: an activity-based turn stall watchdog that survives laptop sleep, jittered exponential backoff with different bases for overload and rate limits, no retry once output has been produced, failing fast when `Retry-After` is too long, retries in one layer only, idle-plus-ceiling timeouts, model-family-scoped cooldowns, and polling that slows down as an API quota runs out.

Odysseus's biggest timer gaps relative to Cindy are: no MCP per-call timeout except for the browser server; a fixed 0.5 s retry delay with no jitter and no quota-versus-rate-limit split; no stall watchdog separate from the httpx read timeout; a 30 s compaction timeout where Cindy allows 10 minutes; and no sleep detection in the scheduler.

Units: Cindy uses milliseconds; Odysseus uses seconds. Values below keep Cindy's unit and the promotions table converts.

## 1. Model request timeouts and stream stall detection

Cindy does not call model HTTP APIs itself for chat. It drives harness processes (Claude Code, Codex app-server, Pi, ACP agents) and watches their event streams. So its "model timeouts" are mostly watchdogs on harness turns, not httpx read timeouts. The few direct HTTP paths (the Anthropic-compatible proxy, auxiliary one-shot calls, catalogue fetches) have their own fixed timeouts.

| Key | Default | Range | Where set | Source | Note |
|---|---|---|---|---|---|
| `DEFAULT_TURN_STALL_MS` | 45 min | 0 disables | env `XDT_SESSION_TURN_STALL_MS` or constructor option; else hardcoded | `packages/maker-core/src/session.ts:99,134-139,566-570` | Turn-level stall watchdog. Measured from the last activity, not from turn start. **good default** for a total "no progress" limit on an agent turn. |
| `PERSISTENT_TURN_STALL_MS` | 24 h | - | derived | `session.ts:100,3260-3263` | Used when the effort level is `persistent` and the user did not set an explicit stall value. The limit is derived from a run mode, not a fixed number. |
| `TURN_STALL_SLICE_MS` | 60 s | - | hardcoded | `session.ts:130,3294-3322` | The watchdog sleeps in 60 s slices and recomputes the remaining budget from the last-activity timestamp each slice. |
| `TURN_STALL_SUSPEND_GAP_MS` | 30 s | - | hardcoded | `session.ts:132,3302-3309` | If a slice fires more than 30 s late, the machine was asleep. The watchdog re-arms instead of declaring a stall. **good default**; see section 9. |
| Stall suspension conditions | - | - | hardcoded logic | `session.ts:3241-3254,3328-3333` | The watchdog is disarmed while a permission prompt is pending, while background tasks run, and when no turn is active. It is extended to cover a pending project-import deadline (`:3264-3267`). |
| `STALL_ABORT_RECOVERY_GRACE_MS` | 10 s | - | hardcoded | `session.ts:102` | Grace after a stall abort before forced recovery. |
| `CODEX_UPSTREAM_IDLE_TIMEOUT_DEFAULT_MS` | 30 min | 0 disables | env (parsed by `parseCodexIdleTimeoutMs`) else hardcoded | `packages/maker-core/src/agents/codex/index.ts:991,1011-1025` | Upstream idle limit for a Codex turn; 24 h when effort is `persistent` (`:992,1022`). Same sliced, sleep-aware design (`:994-996,8998-9003`). |
| `CC_UPSTREAM_IDLE_SLICE_MS` / suspend gap | 60 s / 30 s | - | hardcoded | `agents/claude-code/index.ts:742,744` | Same pattern for Claude Code. |
| `ACP_IN_TURN_TEXT_IDLE_MS` | 15 s | - | hardcoded | `agents/acp/session.ts:159,2130-2144` | Not a kill. After 15 s of text silence it flushes buffered text and shows a "waiting for open tools" status. A UI idle timer, separate from the failure watchdog. |
| `ACP_OPEN_TOOL_QUIET_CAP_MS` | 30 min | option | constructor option else hardcoded | `acp/session.ts:157,1112` | Upper bound on quiet time while a tool call is open. |
| `ACP_COMPACT_TIMEOUT_MS` / `PI_COMPACT_TIMEOUT_MS` | 10 min | - | hardcoded | `acp/session.ts:160`; `agents/pi/index.ts:379` | Compaction is given 10 minutes. Odysseus gives 30 s (`src/context_compactor.py:31`). |
| `PI_RESUME_TIMEOUT_MS` | 60 s | - | hardcoded | `agents/pi/index.ts:380` | |
| `DEFAULT_REQUEST_TIMEOUT_MS` (Pi RPC) / (ACP) | 30 s / 60 s | - | hardcoded | `agents/pi/rpc-client.ts:48`; `agents/acp/connection.ts:6` | Control-plane RPC to the harness, not model generation. |
| `CRITICAL_THREAD_RPC_TIMEOUT_MS`; `HOSTED_THREAD_RPC_IDLE_MS` / `_MAX_MS` | 60 s; 60 s idle / 5 min max | - | hardcoded | `agents/codex/index.ts:985,987-988` | An idle-plus-ceiling pair: an RPC may run 5 min if it shows activity at least every 60 s. Good shape for any long call. |
| `UPSTREAM_SOCKET_TIMEOUT_MS` (Anthropic-compatible proxy) | 10 min | - | hardcoded | `packages/anthropic-compat-proxy/src/server.ts:61` | Socket idle timeout for proxied model requests. |
| `UPSTREAM_CONNECT_ATTEMPT_TIMEOUT_MS` | 2.5 s per attempt | - | hardcoded | `anthropic-compat-proxy/src/server.ts:69`; proxy connect total 15 s at `outbound-proxy.ts:251-253` | Per-address connect attempt, inside a 15 s overall connect budget. |
| `SUPPORTED_MODELS_PROBE_TIMEOUT_MS` | 30 s | - | hardcoded | `agents/claude-code/index.ts:788` | Model list probe. Codex: 20 s (`codex/index.ts:561-562`). Remote catalogue budget 15 s (`packages/model-providers/src/source.ts:14`). |
| Generation heartbeat | 5 s tick, 30 s suspend gap | - | hardcoded | `agents/claude-code/generation-timing.ts:9-10,50-68`; Codex/Pi/ACP copies at `codex/translator.ts:153-154`, `pi/translator.ts:374-375`, `acp/generation-timing.ts:17-18` | A 5 s interval during generation. A gap over 35 s marks the timing sample unreliable (machine slept) and discards the token-speed reading. |

**Odysseus today.** `LLMConfig` holds `DEFAULT_TIMEOUT = 30`, `STREAM_TIMEOUT = 300`, `CONNECT_TIMEOUT = 10` (env `LLM_CONNECT_TIMEOUT`) (`src/llm_core.py:266-281`), with fixed write and pool timeouts (`:31-33`). The first-token watchdog applies only to managed local endpoints, scales with the stream timeout, and is env-only (`src/llm_core.py:38,300-321`). The stream read timeout is a per-chunk httpx read timeout, which is an idle-between-tokens limit, not a total limit. Odysseus has no sleep-aware watchdog and no activity-based turn stall timer separate from the read timeout; the agent round deadline is `agent_stream_timeout_seconds × 4`, at least 1,200 s (`src/agent_loop.py:255-256`).


## 2. Retry and backoff

| Key | Default | Range | Where set | Source | Note |
|---|---|---|---|---|---|
| `OVERLOAD_RETRY_MAX_ATTEMPTS` | 4 | - | hardcoded | `packages/maker-core/src/agents/shared/overload-error.ts:31` | Auto-retry of a whole turn on provider overload. |
| Overload backoff | base 2 s, doubling, cap 30 s, jitter ±25 % | - | hardcoded | `overload-error.ts:33-45` | Full formula: `min(2000 × 2^(attempt-1), 30000) × (1 ± 0.25 × rand)`, clamped to 30 s. Sequence at zero jitter: 2, 4, 8, 16 s (unit test `overload-error.test.ts:99-107`). **good default** for 529 / "overloaded". |
| Overload detection | HTTP 529, Codex `serverOverloaded`, text "at capacity" / "currently overloaded" / `overloaded_error` | - | hardcoded | `overload-error.ts:9-21` | Status first, then message text. |
| `TERMINAL_RATE_LIMIT_RETRY_MAX_ATTEMPTS` | 2 | - | hardcoded | `agents/codex/terminal-rate-limit-retry.ts:8` | Turn replay after a 429 that the CLI already gave up on. |
| Rate-limit backoff | base 15 s, cap 30 s, jitter ±25 % | - | hardcoded | `terminal-rate-limit-retry.ts:11-13` | Slower start than overload, because a 429 needs a window to pass. |
| Quota exhaustion is never retried | - | - | hardcoded logic | `terminal-rate-limit-retry.ts:56-60` | `usageLimitExceeded`, `sessionBudgetExceeded` and deterministic "usage exhausted" text are excluded from the 429 retry. **good default**: a quota error is not transient. |
| No replay after partial output | - | - | hardcoded logic | `agents/codex/index.ts:11932-11940` | A turn that already produced output is not auto-retried (it would duplicate side effects and text). A user steer during backoff cancels the retry (`:11900-11902`). |
| Retry progress in the message | `(auto-retry N/M)` suffix | - | hardcoded | `overload-error.ts:47-74` | The UI parses the suffix to show progress. Odysseus could use a structured field instead. |
| `RETRY_ESCALATION_MAX_COUNT` / `_MAX_ELAPSED_MS` | 30 retries or 120 s | - | hardcoded | `agents/codex/retry-escalation.ts:1-2,65-91` | Per-turn reconnect tracker: after 30 reconnect events or 120 s of reconnecting, it escalates to an error with a diagnosis of the outbound proxy path (`:19-60`). |
| Retry-After longer than the stall budget | fail after 1.5 s | - | hardcoded | `agents/codex/index.ts:1000-1001,9166-9170` | If the server asks to wait longer than 120 s, Cindy fails fast and lets the user switch model instead of sitting in a long backoff. Otherwise capacity stalls fail after 30 s. |
| Pi harness retry config | `maxRetries: 6`, `baseDelayMs: 2000`, `provider.maxRetries: 0` | - | hardcoded, written into the harness settings file | `agents/pi/index.ts:1588-1593` | Retries live in one layer only: the provider SDK's own retries are turned off so the two layers do not multiply. |
| Provider-group failure cooldown | 2 min | - | hardcoded | `apps/desktop/src/main/provider-group/cooling.ts:3,24-29` | Cooldown is scoped per model family (`claude:<family>`) or per model, not only per provider (`cooling.ts:8-12`). One model at capacity does not cool the other models on the same key. |
| Provider-group retry vs continue | retry only if the request was not delivered | - | hardcoded logic | `provider-group/failurePolicy.ts:300-313` | On 401, 402, 429, billing or overload, an undelivered turn is retried on another member; a delivered one is not. |
| Device responsiveness circuit breaker | open after 3 failures; probe backoff 10 s to 120 s | - | hardcoded (constructor options) | `packages/maker-shared/src/deviceResponsiveness.ts:1-38` | Classic closed / open / half-open breaker with `allow`, `probe`, `reject` decisions. |
| Embedding client retries | 1 s, 5 s, 15 s | - | hardcoded | `packages/embedding-client/src/client.ts:27` | Fixed schedule. |
| Credentials sync retries | 2 s, 8 s | - | hardcoded | `apps/desktop/src/main/model-access/credentialsSync.ts:89` | |
| Pi runtime capability probe retries | 4 s, 10 s, 20 s | - | hardcoded | `agents/pi/runtime-capabilities.ts:342` | |

**Odysseus today.** `LLMConfig.MAX_RETRIES = 3` and `RETRY_DELAY = 0.5` s, fixed, no jitter, no exponential growth (`src/llm_core.py:271-272`). `llm_call_async` retries on 429, 502, 503 and 504 (`src/llm_core.py:3032-3034`); it does not read `Retry-After` and does not tell quota exhaustion from a short rate limit. The streaming path does not retry the connect (`src/llm_core.py:277-279`). A per-host dead-host cooldown exists: 2 consecutive connect failures cool the host for 20 s (`src/llm_core.py:385-397`). That is a simple circuit breaker scoped per host, with no half-open probe.

## 3. Harness process watchdogs and heartbeats

| Key | Default | Range | Where set | Source | Note |
|---|---|---|---|---|---|
| Claude harness idle release | 30 min | 0-1440 min | **user setting** (`claude-idle-release.json`) | `apps/desktop/src/main/maker-host/claudeIdleReleaseSettingsCore.ts:5-21` | Frees an idle Claude Code process. One of the few timers exposed to the user. |
| Codex idle host TTL | 5 min | - | hardcoded | `agents/codex/index.ts:563` | |
| Ghost (plugin) idle reaper | 5 min idle, 60 s sweep | - | hardcoded | `apps/desktop/src/main/cindy-brain/ghostIdleReaper.ts:5-6` | |
| Node runtime broker | idle 2 min, request 30 s (max 120 s), start 10 s, start retries 250 / 750 ms | - | hardcoded | `cindy-brain/nodeRuntimeBroker.ts:52-63` | A worker pool with idle shutdown. |
| Pi subagent heartbeat | runner writes every 2 s; stale after 15 s | - | hardcoded | `agents/pi/cindy-subagent-runner-source.ts:36`; `agents/pi/pi-subagent-runs.ts:36` | File-based heartbeat between processes. |
| Parent watchdog in subagent | 2 s | - | hardcoded | `agents/pi/cindy-subagent-source.ts:20,24` | The child checks that its parent still lives and exits if not. Prevents orphans. |
| Subagent poll cadence | 500 ms active, 2 s idle | - | hardcoded | `pi-subagent-runs.ts:618-619` | Two-speed polling. |
| Subagent timeout | default 30 min, min 10 s, max 24 h; task fallback 10 min | 10 s to 24 h | tool argument (model-chosen) within bounds | `cindy-subagent-source.ts:76-78,89` | |
| Stop and kill grace | stop 5 s; SIGTERM to SIGKILL 2 s; stdio close 1.5 s then force kill 1 s; kill budget 8 s | - | hardcoded | `cindy-subagent-source.ts:93,95`; `agents/codex/app-server/stdioTransport.ts:22-25`; `pi-subagent-runs.ts:2502` | Comments say every path that writes "stop" must carry a deadline (`cindy-subagent-source.ts:90-92`). |
| ACP cancel grace / close | 15 s / 5 s | - | hardcoded | `agents/acp/session.ts:147,154` | |
| Scheduler run heartbeat | every 15 s; stale after 60 s | - | hardcoded | `packages/maker-scheduler/src/engine/scheduler.ts:423-425` | A run whose heartbeat is older than 60 s is treated as dead (`:694,715`). |
| Generation heartbeat | 5 s | - | hardcoded | see section 1 | Detects sleep for timing statistics. |

**Odysseus today.** Odysseus runs the agent loop in process, so it has no harness process to watch. It has an SSE keep-alive every 10 s (`src/agent_runs.py:26,246-254`) and a launch runtime cap of 3,600 s (`src/agent_runtime/resources.py:20`). For Theseus, where harnesses become interchangeable processes (EXECUTION_PLAN phases 3-5), Cindy's heartbeat file, parent watchdog and stop deadlines are directly relevant.

## 4. Tool execution timeouts and output truncation

| Key | Default | Range | Where set | Source | Note |
|---|---|---|---|---|---|
| Pi bash timeout | 300 s default, 1,800 s max | 1-1,800 s | tool argument (model-chosen) within a hardcoded ceiling | `agents/pi/cindy-bridge-source.ts:72-73,5406-5440` | Out-of-range values are rejected with an error that names the limit, so the model learns it. 0 or negative means default. **make a setting** for both numbers. |
| SSH exec | 60 s default, 600 s max; output 512 KiB; returned text 32,000 chars | - | tool argument within hardcoded ceiling | `packages/lizi-mcps/src/ssh/exec.ts:14-16`; `ssh/_shared.ts:120` | |
| Subagent result budget | 16,000 chars per task, 32,000 chars per call; 8 tasks, 4 concurrent | - | hardcoded | `cindy-subagent-source.ts:74-87` | A per-call total budget as well as a per-item cap, so 8 results cannot flood the parent context (comment at `:81-82`, translated). Good idea; the numbers should scale with the parent context. |
| ACP tool output cap | 200,000 chars | - | hardcoded | `agents/acp/translator.ts:35` | |
| Browser render | default 30 s, max 60 s, wait cap 10 s, fonts 5 s | - | tool argument within hardcoded ceiling | `packages/lizi-mcps/src/browser/render.ts:37-40` | |
| Page content wait | 5 s, polled every 250 ms | - | hardcoded | `lizi-mcps/src/browser/tools.ts:292-299` | |
| PDF / XLSX tools | 15 s inspect, 30 s render, 15 s sheet read | - | hardcoded | `lizi-mcps/src/cindy-docs/inspect_pdf.ts:17`; `render_pdf.ts:23`; `read_sheet.ts:28` | |
| Computer-use MCP | call 45 s; lightweight 10 s; install idle 180 s with 30 min hard cap | - | hardcoded | `apps/desktop/src/main/mcp-integrations/computer.ts:250-257` | Install uses an idle timer (activity polled every 15 s) plus a hard ceiling. |
| Tool-loop review | 20 s | - | hardcoded | `agents/shared/tool-loop-review.ts:25` | |
| Loop guard pacing | calls 30 s or more apart do not count as a loop; hard stop at 30 repeats or after 60 min of a 4-repeat streak | - | constructor options, hardcoded defaults | `agents/shared/loop-guard.ts:4-16,283-286,470-476` | Time-aware loop detection: slow polling is not mistaken for a loop. |
| Host tool poll guard | 6 calls to the same tool and arguments within 10 s turn on pacing: min 2.5 s between calls, delay up to 30 s | - | constructor options, hardcoded defaults | `apps/desktop/src/main/cindy-brain/hostToolPollGuard.ts:15-19,66-80` | Throttles a model that polls a read-only tool in a tight loop, instead of failing it. |

**Odysseus today.** Shell 60 s and Python 30 s in agent tools (`src/agent_tools/__init__.py:88-89`); bash 120 s and Python 3,600 s in subprocess tools (`src/agent_tools/subprocess_tools.py:28-29`); host shell 30 s default, 120 s max (`:43-44`). Tool output uses `tool_output_chars()` with the `tool_output_max_chars` setting (`src/tool_output_limit.py:19,75-80`), but the preview path bypasses it (`src/clean_agent_preview.py:181-182`, per the limits audit). Non-browser MCP tool calls have no timeout at all; only the browser MCP call has one (90 s, env `ODYSSEUS_BROWSER_MCP_CALL_TIMEOUT_S`) (`src/mcp_manager.py:28-34,668-686`).

## 5. Context compaction thresholds and token budgets

| Key | Default | Range | Where set | Source | Note |
|---|---|---|---|---|---|
| `DEFAULT_MODEL_COMPACTION_PCT` | 90 % | 50-95 % | **user setting per model** (key `agent:provider:model`) | `apps/desktop/src/shared/modelContextLimit.ts:5-7`; store at `apps/desktop/src/main/maker-host/model-context-limit-store.ts:18-35` | Per-model compaction trigger. |
| Per-model context limit override | none (model value) | 1,000 to 100,000,000 tokens; up to 4,096 entries | **user setting per model** | `model-context-limit-store.ts:18-42` | The user can set a "working" context window below the model's real window. Input accepts `128k`, `1m` and the Chinese unit 万 (`modelContextLimit.ts:9-18`). |
| Pi compaction reserve | derived: `window − budget × pct/100`, where budget is `min(working window, model window)` | - | derived | `agents/pi/index.ts:1575-1585,1594-1596` | The compaction reserve is computed from the window and the user's percentage, never a fixed token count. |
| `PI_DEFAULT_KEEP_RECENT_TOKENS` | 20,000 | - | hardcoded, per-model override map | `agents/pi/index.ts:1601-1602` | Tokens kept verbatim after compaction. |
| Unknown context window | 128,000 | - | hardcoded fallback | `agents/pi/index.ts:1580,1940,2197`; `maker-host/piNativeProvidersCore.ts:136-139` | Same fallback as Odysseus `DEFAULT_CONTEXT`. |
| Unknown max output | 16,000 | - | hardcoded fallback | `piNativeProvidersCore.ts:140-141` | A fallback for custom providers. |
| Qwen 3.8 local profile | window from model else 32,768; max output `min(16,000, window − 1)` | - | derived | `apps/desktop/src/main/local-model-runtime/qwenProfile.ts:22-24` | Output cap derived from window. |
| llama.cpp default context | 32,768 | - | hardcoded, per-model override from the context-limit store | `apps/desktop/src/shared/llamaCpp.ts:7`; `local-model-runtime/llamaCppService.ts:469-478` | The user's per-model limit feeds the llama.cpp preset. |
| Memory review one-shot | 800 tokens, 60 s | - | hardcoded | `packages/maker-core/src/memory/manager.ts:30` | Utility calls still use small fixed caps. |
| Provider probe | `max_tokens` 1 or 16 | - | hardcoded | `maker-host/providerDiagnosticsCore.ts:164,187,203` | Connectivity probe only; fine as a constant. |

**Odysseus today.** `auto_compact_threshold_percent` is a global setting, default 85, clamped 50-95 (`src/settings.py:147`; `src/context_compactor.py:193-203`). Compaction has a 30 s timeout and a 1,024-token summary cap (`src/context_compactor.py:31,194`). The output reserve when trimming is 512 tokens (`src/context_compactor.py:26`). Per-model context override exists only for Ollama `num_ctx` (limits audit, `DEFAULT_CONTEXT` row).

## 6. Scheduler, polling and PR cadence

| Key | Default | Range | Where set | Source | Note |
|---|---|---|---|---|---|
| Scheduler tick | 1 s | - | hardcoded | `packages/maker-scheduler/src/engine/scheduler.ts:360` | |
| Max concurrent runs / prechecks | 8 / 24 | - | hardcoded | `scheduler.ts:362,364` | |
| Run stall | 60 min, abort grace 60 s | - | hardcoded | `scheduler.ts:419-421` | |
| Startup misfire grace | 5 min | - | hardcoded | `scheduler.ts:427,4628-4639` | A cron fire missed less than 5 min ago (app closed or asleep) still runs once on startup; older misses are skipped. |
| Suspend gap | 30 s | - | hardcoded (option) | `scheduler.ts:429,662,856-858` | After a sleep, the stale-run sweep is held off for 60 s so live runs can refresh their heartbeat before being declared dead. |
| Interval choices | 1, 2, 3, 4, 5, 6, 10, 12, 15, 20, 30 min | - | UI choice list | `packages/maker-shared/src/scheduleForm.ts:27` | Divisors of 60 only. |
| Persistent precheck failure backoff | after 3 failures: 15, 30, 60 min | - | hardcoded | `packages/maker-scheduler/src/precheck-transient.ts:178-184` | |
| Queued dispatch | poll 60 s, wait up to 30 min, retry 90 s | - | hardcoded | `apps/desktop/src/main/scheduler-host/runner.ts:196-201` | |
| PR status refresh (UI) | 90 s | - | hardcoded | `packages/maker-shared/src/sessionPrRefs.ts:199` | |
| PR status cache TTL | open 60 s; merged 24 h; closed 30 min; stale-while-error 10 min; 403 backoff 30 s; batch 10 | - | hardcoded (constructor options) | `apps/desktop/src/main/git-context/prStatusService.ts:163-170` | TTL depends on PR state: settled PRs are re-checked rarely. |
| Adaptive TTL from GitHub quota | 5 min when quota is low; 15 min when critical or exhausted | - | derived | `git-context/ipc.ts:151-152,426-430` | Poll cadence slows as the remaining API quota falls. |
| PR follow re-trigger | min 60 s; doubling to 15 min; reconcile fallback 30 min | - | hardcoded | `git-context/prFollowWatch.ts:13-23` | |
| Shared GitHub rate-limit state | read cache 5 s, write throttle 30 s, max 2 h | - | hardcoded | `git-context/sharedGithubRateLimit.ts:52-56` | Rate-limit state is stored in a file shared by all Cindy processes, so several windows do not each burn the quota. |
| OAuth device flow poll | 5 s default, 1 s minimum, 15 min max | - | hardcoded, server value honoured | `cindy-brain/ghostOauthFlow.ts:155-161` | |

**Odysseus today.** The task scheduler sleeps until the next due task, capped at 60 s (`src/task_scheduler.py:816-842`), with fixed start delays of 10, 30 and 90 s (`:35-38`). LLM task timeouts are 120 s and agent task LLM calls 30 s (`:44,46`). There is no misfire grace policy, no sleep detection and no run heartbeat. Odysseus has no PR polling (no GitHub client was found in `src/`, `services/` or `routes/`).

## 7. MCP and local model timeouts

| Key | Default | Range | Where set | Source | Note |
|---|---|---|---|---|---|
| Codex MCP tool timeout | 600 s | - | hardcoded, written into Codex config | `apps/desktop/src/main/mcp-integrations/codexEnvironment.ts:46` | |
| Pi remote MCP | startup 10 s, request 600 s | - | hardcoded | `mcp-integrations/piEnvironment.ts:73-74` | |
| Device-hosted MCP | 120 s, set as `MCP_TIMEOUT` only if the user has not set it | - | env override, hardcoded default | `agents/shared/device-hosted.ts:101`; `agents/claude-code/index.ts:1488` | Respects a user env value. |
| MCP app tool | 30 min | - | hardcoded | `apps/desktop/src/main/mcp-apps/host.ts:52` | Interactive app tools wait for a human. |
| Remote MCP keep-alive | 15 s | - | hardcoded | `remote-agent/host/tunnel.ts:20` | |
| Ollama runtime start | 15 s, polled every 400 ms | - | hardcoded (dependency option) | `local-model-runtime/ollamaRuntime.ts:20-21,291-294` | |
| Ollama session preflight start | 120 s | - | hardcoded | `local-model-runtime/preflight.ts:13,63` | A longer budget when a chat waits for the runtime. |
| llama.cpp start | 120 health checks, each ≤ 500 ms plus 250 ms sleep (about 30-90 s); start lock wait 35 s | - | hardcoded | `local-model-runtime/llamaCppService.ts:533,614-667` | **make a setting**: large GGUF loads on slow disks can exceed this. |
| Local endpoint detect / Ollama probe | 400 ms / 1.5 s | - | hardcoded | `local-model-runtime/localConnectDetect.ts:13`; `ollamaClient.ts:5` | Fine as constants (loopback probes). |
| Archive extract | 60 s macOS, 15 min Windows and Linux | - | hardcoded | `local-model-runtime/ollamaInstall.ts:32-34` | Platform-specific. |

**Odysseus today.** MCP startup connect 20 s and HTTP connect wait 8 s (`src/mcp_manager.py:23-25`); no per-call timeout except browser (section 4). Local model warm-up request 5 s and keep-alive every 60 s (`app.py:31-32`). Research tool start 30 s (`src/tools/research.py:25`), cookbook launch 30 s (`src/tools/cookbook.py:43`).

## 8. Rate limits and cache TTLs

| Key | Default | Where set | Source | Note |
|---|---|---|---|---|
| Model catalogue cache | 15 s, failures 5 s | hardcoded | `apps/desktop/src/main/provider-group/directory.ts:89-90` | Short negative cache. |
| Model list refresh | 5 min foreground; BYOK picker 60 s | hardcoded | `apps/desktop/src/main/model-access/index.ts:156,401-402` | |
| Media model guide refresh backoff | 30 s doubling to 5 min | hardcoded | `model-access/mediaModels.ts:127-128` | |
| `gh` CLI token cache | 5 min, negative 30 s; `gh` call 3 s | hardcoded | `git-context/ghCliTokenSource.ts:18-21` | Positive and negative TTLs differ. |
| Memory scope git probe cache | 60 s; probe 3 s | hardcoded | `packages/maker-core/src/memory/scope-resolver.ts:19-21` | |
| Manual quota refresh cooldown | 15 s | hardcoded | `apps/desktop/src/main/usage/adaptiveQuotaRefresh.ts:58` | |
| Codex reset auto-use backoff | 60 s doubling to 15 min | hardcoded | `usage/codexResetAutoUse.ts:112-114` | |
| Route quality half-life | 5 min | hardcoded | `apps/desktop/src/main/model-groups/routeQuality.ts:17` | Exponentially decayed route health; older failures count less. |
| Provider-group usage max age | 10 min; read 1.5 s | hardcoded | `provider-group/usage.ts:20-21` | |
| Diagnostic upload `Retry-After` cap | 60 min | hardcoded | `packages/maker-shared/src/diagnosticEventSchema.ts:48` | Honours server `Retry-After` but bounds it. |

**Odysseus today.** Context probe cache 600 s, failure 60 s (`src/agent_runtime/context_resolution.py:47-48`); local model capability TTL 60 s (`src/agent_runtime/local_model_control.py:24`); ChatGPT usage cache 45 s (`src/chatgpt_subscription.py:37`); approval TTL 10 min (`src/tool_approvals.py:38`). These are mostly fine as constants.

The headless host (`apps/host/src`) adds nothing new in this area: Chromium proxy start 15 s with backoff 1 s to 60 s (`apps/host/src/chromium-proxy.ts:13-18`), startup resume summary wait 25 s (`apps/host/src/agent/startupResumeCore.ts:37`), browser login 5 min (`apps/host/src/auth/login-flow.ts:37`).

## 9. Clever timer designs worth copying

1. **Sliced, sleep-aware watchdog** (`packages/maker-core/src/session.ts:3241-3322`). Instead of one long `setTimeout`, the watchdog arms 60 s slices. Each slice checks whether it fired more than 30 s late. A late slice means the laptop slept, so the watchdog re-arms instead of killing the turn. Each slice also recomputes the remaining budget from the last activity time, so any event resets the stall clock without re-creating timers on every token. The same design appears for Codex and Claude upstream idle (`codex/index.ts:8998-9003`), the scheduler (`scheduler.ts:856-858`) and generation timing (`generation-timing.ts:50-60`). In Python this maps to an asyncio task that sleeps in slices and compares `time.monotonic()` against the wall clock, or simply compares elapsed time with the expected slice.
2. **Watchdog suspension conditions** (`session.ts:3241-3254`). A stall watchdog that pauses while a human is being asked, while background tasks run, and when no turn is active. Odysseus's round deadline does not distinguish these.
3. **Mode-derived limits** (`session.ts:3260-3263`; `codex/index.ts:1018-1025`). A "persistent" effort raises the stall and idle limits to 24 h unless the user set an explicit value. Headless mode derives the stall limit as 80 % of the job timeout, leaving 10 s for cleanup (`apps/cindy-headless/src/host.ts:28-34`).
4. **Jittered exponential backoff with class-specific bases** (`overload-error.ts:33-45`; `terminal-rate-limit-retry.ts:11-13`). Overload starts at 2 s; rate limit starts at 15 s; quota exhaustion is never retried.
5. **Retry only before output** (`codex/index.ts:11932-11940`; `provider-group/failurePolicy.ts:300-313`). Idempotency-aware retry.
6. **Fail fast on long Retry-After** (`codex/index.ts:9166-9170`). Waiting longer than the user's patience budget is worse than surfacing the error.
7. **One retry layer** (`agents/pi/index.ts:1588-1593`). Harness retries 6 times; the provider SDK retries 0 times.
8. **Idle-plus-ceiling pairs** (`codex/index.ts:987-988`; `mcp-integrations/computer.ts:255-257`). A call may run long while it shows activity, up to a hard ceiling.
9. **State- and quota-adaptive polling** (`prStatusService.ts:163-168`; `git-context/ipc.ts:426-430`). TTL depends on what is being polled and how much quota remains.
10. **Poll guard instead of error** (`hostToolPollGuard.ts`). A model that polls too fast is slowed down, not failed.
11. **Scoped cooldowns** (`provider-group/cooling.ts:8-29`). Cooldown keyed by model family, not just provider or host.

### Settings versus hardcoded, and capability derivation

Almost every Cindy timer is a hardcoded constant. The exceptions are: the Claude idle release (user setting, `claudeIdleReleaseSettingsCore.ts`), the per-model context limit and compaction percentage (user settings, `model-context-limit-store.ts`), a few environment variables (`XDT_SESSION_TURN_STALL_MS`, `XDT_CC_SSE_IDLE_TIMEOUT_MS`, `XDT_CODEX_IDLE_TIMEOUT_MS`, `MCP_TIMEOUT`), and tool arguments the model may choose within a fixed ceiling (bash, SSH, subagent, browser render). Derivation from model capabilities is limited to context: the compaction reserve and the Qwen output cap are computed from the window. No timeout is derived from measured model speed. Cindy measures token speed carefully (`calibrated-token-speed.ts`) but, as far as I read, uses it only for display, not to size timeouts (guess based on the importers of that module listed in section 1; not exhaustively verified). Cindy is therefore a source of good **default values and timer shapes**, not of a settings design. Odysseus's direction (settings with defaults, derived where possible) is already ahead of Cindy here.

## 10. Promotions

| # | Cindy pattern | Cindy source | Odysseus today | Odysseus target | Phase | Class | Value | Effort |
|---|---|---|---|---|---|---|---|---|
| L1 | Activity-based turn stall watchdog, sliced and sleep-aware, suspended during approvals and background tasks | `packages/maker-core/src/session.ts:99-139,3241-3333` | Round deadline `agent_stream_timeout_seconds × 4`, min 1,200 s (`src/agent_loop.py:255-256`); httpx read timeout only | New `turn_stall_timeout_seconds` setting (default 2,700 = 45 min; 0 disables) enforced by a shared watchdog in the harness contract; `src/agent_loop.py` round deadline becomes a ceiling | 3 | Missing | High | M |
| L2 | Jittered exponential backoff with class-specific bases: overload 2 s doubling to 30 s, 4 attempts; rate limit 15 s to 30 s, 2 attempts; quota exhaustion never retried | `agents/shared/overload-error.ts:31-45`; `agents/codex/terminal-rate-limit-retry.ts:8-13,56-60` | `MAX_RETRIES = 3`, `RETRY_DELAY = 0.5` fixed on 429/502/503/504 (`src/llm_core.py:271-272,3032-3034`) | Settings `llm_retry_max_attempts` (3), `llm_retry_base_delay_seconds` (2), `llm_retry_max_delay_seconds` (30), `llm_retry_jitter` (0.25); separate rate-limit base (15 s); classify quota errors as non-retryable in `src/llm_core.py` | 1 | Better execution | High | S |
| L3 | Do not auto-retry a turn after partial output; user input cancels a pending backoff | `agents/codex/index.ts:11900-11940`; `provider-group/failurePolicy.ts:300-313` | Streaming path does not retry; non-streaming retries whole call (`src/llm_core.py:3017-3034`) | Retry policy object in `src/llm_core.py` with an "output delivered" guard; fallback chain advance only if nothing was delivered | 3 | Better execution | Medium | S |
| L4 | Honour `Retry-After`, but fail fast when it exceeds the stall budget | `agents/codex/index.ts:1000-1001,9166-9170`; `maker-shared/src/diagnosticEventSchema.ts:48` | `Retry-After` not read (`src/llm_core.py`) | Parse `Retry-After` in `src/llm_core.py`; wait if ≤ `llm_retry_max_delay_seconds`, else surface the error with the reset time | 1 | Missing | Medium | S |
| L5 | Retry in exactly one layer (harness retries, SDK `maxRetries: 0`) | `agents/pi/index.ts:1588-1593` | Odysseus retries in `llm_call_async`; fallback chains add another layer (`src/llm_core.py:2701-2831`) | Document and enforce one retry owner per call path in the Phase 3 harness contract | 3 | Innovative | Medium | S |
| L6 | MCP per-call timeout for every server (600 s for agent MCP, 120 s device-hosted, honour user env) and startup 10 s | `mcp-integrations/codexEnvironment.ts:46`; `piEnvironment.ts:73-74`; `agents/shared/device-hosted.ts:101` | Only browser MCP has a call timeout, 90 s env-only (`src/mcp_manager.py:28-34,668-686`); startup 20 s (`:25`) | Setting `mcp_call_timeout_seconds` (default 600) with per-server override in `src/mcp_manager.py`; keep browser at 90 s as its own default | 4 | Missing | High | S |
| L7 | Idle-plus-ceiling timeouts (run long while active, hard cap) | `agents/codex/index.ts:987-988`; `mcp-integrations/computer.ts:255-257` | Single read timeouts; `_NATIVE_READ_TIMEOUT_SECONDS = 600`, `_INTERACTIVE_READ_TIMEOUT_SECONDS = 90` (`src/clean_agent_preview.py:223-224`) | Every long LLM or tool call gets `idle` (= `agent_stream_timeout_seconds`) plus `total` ceiling; replace the two preview literals | 1 | Better execution | High | M |
| L8 | Per-model compaction percentage and working context limit (keyed by harness, provider and model) feeding a derived reserve | `apps/desktop/src/shared/modelContextLimit.ts:5-18`; `maker-host/model-context-limit-store.ts:18-42`; `agents/pi/index.ts:1575-1596` | Global `auto_compact_threshold_percent` 85, 50-95 (`src/context_compactor.py:193-203`); reserve 512 fixed (`:26`) | Per-model override map in model settings; reserve derived as `window − working_window × pct` in `src/context_compactor.py` | 1 | Better execution | High | M |
| L9 | Compaction allowed 10 minutes | `agents/acp/session.ts:160`; `agents/pi/index.ts:379` | `_COMPACT_TIMEOUT_SECONDS = 30` (`src/context_compactor.py:31`) | Setting `compaction_timeout_seconds`, default 300 (Cindy's 600 is the ceiling for slow local models) | 1 | Better execution | High | S |
| L10 | Sleep detection plus misfire grace in the scheduler (missed fire under 5 min still runs; stale sweep held 60 s after resume) | `maker-scheduler/src/engine/scheduler.ts:427-429,856-858,4628-4639` | Sleep-until-next capped at 60 s; no misfire policy (`src/task_scheduler.py:816-842`) | `scheduler_misfire_grace_seconds` (300) in `src/task_scheduler.py`; detect wall-clock jumps | 4 | Missing | Medium | S |
| L11 | Run heartbeat (15 s) with stale detection (60 s) and run stall (60 min) | `scheduler.ts:419-425` | None for scheduled runs; SSE keep-alive 10 s (`src/agent_runs.py:26`) | Heartbeat column for background agent runs; stale-run sweep on start | 4 | Missing | Medium | M |
| L12 | Harness process lifecycle timers: parent watchdog 2 s, heartbeat file 2 s / stale 15 s, stop grace 5 s, SIGTERM→SIGKILL 2 s, every stop path has a deadline | `agents/pi/cindy-subagent-source.ts:20-24,89-95`; `pi-subagent-runs.ts:36`; `codex/app-server/stdioTransport.ts:22-25` | Absent (in-process native harness) | Harness process supervisor for external harnesses | 6 | Missing | High | M |
| L13 | Model-family-scoped cooldown (2 min) and closed/open/half-open breaker (3 failures, probe 10 s to 120 s) | `provider-group/cooling.ts:3-29`; `maker-shared/src/deviceResponsiveness.ts:14-16` | Per-host dead-host cooldown 20 s after 2 failures, no probe (`src/llm_core.py:385-397`) | Key cooldown by (host, model) for 429/529; keep host key for connect failures; add half-open probe; settings `host_cooldown_seconds` (20) and `model_cooldown_seconds` (120) | 4 | Better execution | Medium | M |
| L14 | Bounded model-chosen tool timeouts with an error naming the ceiling | `agents/pi/cindy-bridge-source.ts:5406-5440`; `lizi-mcps/src/ssh/exec.ts:14-15` | Host shell 30 s default / 120 s max (`src/agent_tools/subprocess_tools.py:43-44`); shell 60 s, Python 30 s (`src/agent_tools/__init__.py:88-89`) | Settings `agent_command_timeout_seconds` (default 300) and `agent_command_max_timeout_seconds` (1,800); reject out-of-range values with a message | 1 | Better execution | Medium | S |
| L15 | Subagent result budget: per item and per call total | `agents/pi/cindy-subagent-source.ts:80-87` | Per-tool cap only (`src/tool_output_limit.py:75-80`) | Add a per-round total tool-output budget derived from context share alongside `tool_output_chars()` | 7 | Innovative | Medium | S |
| L16 | Poll guard: throttle a model that polls a read-only tool (6 calls in 10 s → min 2.5 s spacing, up to 30 s) | `cindy-brain/hostToolPollGuard.ts:15-19` | Loop guards by count only (`_BROWSER_SNAPSHOT_REPEAT_LIMIT` etc., `src/agent_loop.py:209-210`) | Shared throttle in the tool dispatcher for status and list tools | 4 | Innovative | Low | S |
| L17 | Time-aware loop guard: calls 30 s or more apart are not a loop | `agents/shared/loop-guard.ts:14-16,283-286` | Count-only (`src/agent_loop.py:264-265`) | Add a pacing exemption to `_DEFAULT_FAILED_TOOL_ROUND_LIMIT` logic | 3 | Innovative | Low | S |
| L18 | State-dependent and quota-adaptive poll TTLs (open PR 60 s, closed 30 min, merged 24 h; 5 to 15 min when quota is low) | `git-context/prStatusService.ts:163-170`; `git-context/ipc.ts:151-152,426-430` | No PR polling | If PR or CI watching is added (Phase 4 scheduling), copy the state-dependent TTL table | 4 | Missing | Low | M |
| L19 | Local runtime start budgets: Ollama 15 s, 120 s when a chat waits; llama.cpp about 30-90 s | `local-model-runtime/ollamaRuntime.ts:20-21`; `preflight.ts:13`; `llamaCppService.ts:614-667` | Warm-up 5 s (`app.py:31`); research start 30 s (`src/tools/research.py:25`) | Setting `local_model_start_timeout_seconds` (120) | 4 | Better execution | Medium | S |
| L20 | **Avoid:** 2,700 hardcoded timer constants, many duplicated per harness (heartbeat 5 s and suspend gap 30 s copied four times; rename retry constants copied three times) | `generation-timing.ts:9-10`; `codex/translator.ts:153-154`; `pi/translator.ts:374-375`; `acp/generation-timing.ts:17-18`; `pi-subagent-runs.ts:39-44`; `cindy-subagent-source.ts:98-100`; `cindy-subagent-runner-source.ts:49-54` | Odysseus has the same problem (919 constants in the limits audit) | One timer registry per subsystem; harness adapters read shared defaults | 1 | Avoid | Medium | - |
| L21 | **Avoid:** limits tunable only by undocumented env vars (`XDT_SESSION_TURN_STALL_MS`, `XDT_CC_SSE_IDLE_TIMEOUT_MS`) | `session.ts:566-570`; `agents/claude-code/index.ts:734-740,3012` | `ODYSSEUS_FIRST_TOKEN_TIMEOUT`, `LLM_CONNECT_TIMEOUT`, `REQUEST_HARD_TIMEOUT` are env-only (`src/llm_core.py:281,310`; `app.py:235`) | Settings with env override, as the limits audit proposes | 1 | Avoid | Medium | - |

### Suggested defaults for Odysseus literals (Magic Begone mapping)

Each row maps a Cindy value to an Odysseus literal. "Suggested default" is what the new setting could start at. Where Cindy's value is clearly tuned for its own product, the note says so.

| Odysseus literal | Today | Cindy counterpart | Suggested default | Suitability |
|---|---|---|---|---|
| `LLMConfig.RETRY_DELAY` (`src/llm_core.py:272`) | 0.5 s fixed | overload base 2 s, doubling, cap 30 s, ±25 % jitter (`overload-error.ts:33-45`) | base 2 s, cap 30 s, jitter 0.25 | good default |
| `LLMConfig.MAX_RETRIES` (`src/llm_core.py:271`) | 3 | 4 overload; 2 rate limit (`overload-error.ts:31`; `terminal-rate-limit-retry.ts:8`) | 3 transient, 2 for 429 | good default |
| (none) 429 base delay | - | 15 s (`terminal-rate-limit-retry.ts:11`) | 15 s, overridden by `Retry-After` | provider-specific; make a setting |
| `DEAD_HOST_COOLDOWN` (`src/llm_core.py:395`) | 20 s after 2 failures | provider-group cooldown 2 min (`cooling.ts:3`); breaker 3 failures, 10-120 s probe (`deviceResponsiveness.ts:14-16`) | keep 20 s for connect failures; add 120 s model cooldown for 529 / capacity | make a setting |
| `LLMConfig.CONNECT_TIMEOUT` (`src/llm_core.py:281`) | 10 s (env) | 2.5 s per address within 15 s total (`anthropic-compat-proxy/src/server.ts:69`; `outbound-proxy.ts:251-253`) | keep 10 s; consider per-address 2.5 s for happy-eyeballs | good default; make a setting |
| `_MANAGED_STREAM_FIRST_TOKEN_TIMEOUT_SECONDS` (`src/llm_core.py:38`) | 60 s, local only, env-only | no direct first-token timer; ACP text idle 15 s is UI-only (`acp/session.ts:159`) | keep 60 s; expose as `first_token_timeout_seconds` | make a setting |
| `LLMConfig.STREAM_TIMEOUT` / `agent_stream_timeout_seconds` (`src/llm_core.py:273`; `src/settings.py:146`) | 300 s idle read | upstream idle 30 min (`claude-code/index.ts:735`; `codex/index.ts:991`) | keep 300 s for idle between chunks; add separate L1 stall limit of 45 min | good default |
| `_ROUND_DEADLINE_MIN_SECONDS` / `_ROUND_DEADLINE_TIMEOUT_MULTIPLIER` (`src/agent_loop.py:255-256`) | 1,200 s, ×4 | turn stall 45 min from last activity (`session.ts:99`) | `turn_stall_timeout_seconds` 2,700, activity-based | good default |
| `_INTERACTIVE_READ_TIMEOUT_SECONDS` (`src/clean_agent_preview.py:224`) | 90 s | idle-plus-ceiling 60 s idle / 5 min max for RPC (`codex/index.ts:987-988`) | use `agent_stream_timeout_seconds` (300) | make a setting (already exists) |
| `_NATIVE_READ_TIMEOUT_SECONDS` (`src/clean_agent_preview.py:223`) | 600 s | as above | use `agent_stream_timeout_seconds` plus a ceiling | make a setting |
| `_COMPACT_TIMEOUT_SECONDS` (`src/context_compactor.py:31`) | 30 s | 10 min (`acp/session.ts:160`; `pi/index.ts:379`) | 300 s | good default; local models need it |
| `COMPACT_THRESHOLD` / `auto_compact_threshold_percent` (`src/context_compactor.py:193`; `src/settings.py:147`) | 85 %, 50-95 | 90 %, 50-95, per model (`modelContextLimit.ts:5-7`) | keep 85 global; add per-model override | good default |
| `_DEFAULT_RESERVE_TOKENS` (`src/context_compactor.py:26`) | 512 | derived `window − working × pct` (`pi/index.ts:1580-1585`) | derive; keep 512 as floor | derive |
| `SUMMARY_MAX_TOKENS` (`src/context_compactor.py:194`) | 1,024 | Pi keeps 20,000 recent tokens (`pi/index.ts:1601`) | not comparable; follow limits audit (4,096) | - |
| `DEFAULT_CONTEXT` (`src/model_context.py:108`) | 128,000 | 128,000 (`pi/index.ts:1580`); local 32,768 (`shared/llamaCpp.ts:7`; `qwenProfile.ts:23`) | 128,000 cloud, 32,768 local | good default (both projects agree) |
| `_ANTHROPIC_FALLBACK_MAX_TOKENS` (`src/llm_core.py:97`) | 4,096 | unknown max output 16,000 (`piNativeProvidersCore.ts:140-141`); Qwen `min(16,000, window − 1)` (`qwenProfile.ts:24`) | 16,000 as `default_max_output_tokens`, capped by `window − input` | good default |
| `_QWEN_NATIVE_MAX_TOKENS` / `_MINIMAX_MLX_FALLBACK_MAX_TOKENS` (`src/llm_core.py:82,91`) | 1,024 / 2,048 | `min(16,000, window − 1)` (`qwenProfile.ts:24`) | same derivation | derive |
| `_STARTUP_CONNECT_TIMEOUT_SECONDS` (`src/mcp_manager.py:25`) | 20 s | 10 s (`piEnvironment.ts:73`; `computer.ts:353`); prewarm 120 s (`remote-agent/mcpStartupPrewarm.ts:3`) | keep 20 s; `npx` cold starts are slow | good default |
| `browser_mcp_call_timeout()` (`src/mcp_manager.py:28-34`) | 90 s, env-only | computer-use call 45 s (`computer.ts:250`) | keep 90 s, as a setting | make a setting |
| (none) MCP call timeout for other servers | none | 600 s (`codexEnvironment.ts:46`; `piEnvironment.ts:74`) | 600 s | good default |
| `SHELL_TIMEOUT` / `DEFAULT_BASH_TIMEOUT` (`src/agent_tools/__init__.py:88`; `subprocess_tools.py:28`) | 60 s / 120 s | 300 s default, 1,800 s max (`cindy-bridge-source.ts:72-73`) | 300 s default, 1,800 s max | good default |
| `_HOST_SHELL_MAX_TIMEOUT_SECONDS` (`subprocess_tools.py:44`) | 120 s | 1,800 s max (`cindy-bridge-source.ts:73`) | 1,800 s | make a setting |
| `_TEST_RUNNER_TIMEOUT_SECONDS` (`src/agent_loop.py:137`) | 120 s | bash default 300 s | 300 s | make a setting |
| `_LLM_TASK_TIMEOUT_SECONDS` (`src/task_scheduler.py:44`) | 120 s | scheduled run stall 60 min (`scheduler.ts:419`) | 120 s per call, plus a 60 min run stall | make a setting |
| (none) scheduler misfire grace | none | 5 min (`scheduler.ts:427`) | 300 s | good default |
| `_WARMUP_REQUEST_TIMEOUT_SECONDS` (`app.py:31`) | 5 s | Ollama start 15 s, 120 s when a chat waits (`ollamaRuntime.ts:20`; `preflight.ts:13`) | 120 s for "chat waits for model load" | make a setting; hardware-dependent |
| `_MODEL_KEEPALIVE_INTERVAL_SECONDS` (`app.py:32`) | 60 s | Claude idle release 30 min user setting (`claudeIdleReleaseSettingsCore.ts:5`) | not comparable (different purpose) | - |
| `_HEARTBEAT_SECONDS` (`src/agent_runs.py:26`) | 10 s | run heartbeat 15 s, stale 60 s (`scheduler.ts:423-425`) | keep 10 s | good default |

## Top promotions

1. **L2** Jittered exponential backoff with separate overload and rate-limit bases, and no retry on quota exhaustion. High value, S, phase 1.
2. **L6** MCP per-call timeout for all servers (default 600 s, per-server override). High, S, phase 4.
3. **L9** Compaction timeout from 30 s to a 300 s setting. High, S, phase 1.
4. **L1** Activity-based, sleep-aware turn stall watchdog with suspension during approvals. High, M, phase 3.
5. **L7** Idle-plus-ceiling timeouts replacing the 90 s and 600 s preview literals. High, M, phase 1.
6. **L8** Per-model compaction percentage and working context limit, with a derived reserve. High, M, phase 1.
7. **L12** Harness process supervisor timers (parent watchdog, heartbeat file, stop deadlines). High, M, phase 6.
8. **L3 / L4** Retry only before output; honour or fail fast on `Retry-After`. Medium, S, phases 1-3.
9. **L10** Scheduler misfire grace and sleep detection. Medium, S, phase 4.
10. **L14** Bash default 300 s and max 1,800 s as settings, with range errors the model can read. Medium, S, phase 1.

No Cindy code needs to be ported for any of these. They are small designs best rewritten in Python. If the sliced watchdog (`session.ts:3241-3322`) or the backoff function (`overload-error.ts:37-45`) were ported literally, Apache-2.0 attribution would be required.

## Open questions

1. Should the turn stall watchdog (L1) replace the round deadline in `src/agent_loop.py`, or sit beside it as a second limit? Cindy has only the stall watchdog plus per-call timeouts.
2. Which errors count as "quota exhausted" for each provider Odysseus supports? Cindy's list is Codex- and Claude-specific (`terminal-rate-limit-retry.ts:56-60`; `provider-group/failurePolicy.ts:305-309`).
3. Is 600 s the right MCP call default for an enthusiast desktop app, or should long-running MCP tools declare their own timeout through the tool schema?
4. Does the owner want per-model compaction overrides (L8) now, or after the capability readers in limits audit step 7?
5. I did not find any Cindy timeout derived from measured token speed. A speed-scaled first-token timeout for local models (prefill time grows with prompt length) would be new to both projects; it needs a decision record.
6. Cindy's 45 min stall and 30 min upstream idle are tuned for long coding turns. A chat-first default for Odysseus may want something shorter; this is a product call.

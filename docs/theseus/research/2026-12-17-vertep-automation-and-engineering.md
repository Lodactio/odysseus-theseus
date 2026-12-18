# Molfar Vertep — bounded tasks, plugin continuations and reversible edits

2026-12-17 · [Research map](2026-12-17-vertep-patterns-for-theseus.md) · [Host cb177d6](https://github.com/MolfarWav/Molfar.Vertep/tree/cb177d65df5a4760213d84b676a162b982be6a6d/src) · Static review. Paths relative to the host's `src/` unless stated otherwise.

## E1–E3. Select execution independently of permission

[Run policy](https://github.com/MolfarWav/Molfar.Vertep/blob/cb177d65df5a4760213d84b676a162b982be6a6d/src/agent/run-mode.ts#L9-L47)
separates execution mode from normal, accept or plan permission. Missing mode selects agent, invalid mode returns 400. The server actually branches at `server/app.ts:2774–2778,2801–2821,2852–2886`.

| ID | Mode | Model context | Generation policy | Writes |
| --- | --- | --- | --- | --- |
| E1 | Quick | No history or tools | At most two calls to pick guide pages and answer | None |
| E2 | Assistant | No history or tools | Registered task, at most seven generations in policy | Host applies reviewed changes outside plan mode |
| E3 | Agent | Session history and granted tools | No generation limit in this policy | Permission and tool gates apply |

The assistant's two proposal paths preview in plan mode, ask for review and reject stale target content before writing (`agent/assistant.ts:278–316,498–534`).
The host owns persistence and checkpoint reporting (`agent/assistant.ts:325–354`).
This suggests a Theseus adapter test using the same model for a read-only explanation and a proposed document patch. Compare context, usage and approvals. A proposal can be useful with zero model-executable tools.

## E4–E6. A plugin returns work to the host

1. **E4.** The host constructs a pass with a store snapshot, capability flags and prior results. The sandbox request describes filesystem-independent state and permissions (`plugins/sandbox.ts:54–65`, `plugins/runtime.ts:942–1017`).
2. **E5.** The route can return a pending marker and object-valued `stash`. The host services requests, then supplies the next pass with continuation data. At the cap, the route needs a usable response shape or may yield null. Cleanup runs in a finally block (`plugins/runtime.ts:1024–1059`).
3. **E6.** Store writes can apply before the pending decision. Snapshots and writes are scoped by plugin ID and storage grants (`plugins/runtime.ts:1024,1035–1051,1060–1072`). A later failed pass does not imply all earlier effects were rolled back.

The [Roleplay example](2026-12-17-vertep-roleplay.md) uses this handoff to save rumour choices across a retry.
The route's local variable alone offers no crash recovery. A durable Theseus continuation would need an operation ID, pass number, source revision, outstanding requests and already applied effects.
Recheck authorization on resume. A replayed request must not duplicate a model charge or external action silently.

### Resource controls are independent

| Control | Observed behavior | Source |
| --- | --- | --- |
| Worker pool | Automatic two to four workers. Positive environment override capped at eight. Idle retirement after five minutes. | `plugins/sandbox.ts:28–52` |
| Manifest limits | Three passes by default, up to twelve. Configured parallelism one to four. Execution allowance 10–30 seconds per pass. | `plugins/llm-pace.ts:22–54` |
| Model jobs | The route request runner uses one worker when manifest concurrency is absent. | `plugins/runtime.ts:863,923` |
| Start pacing | Default 250 ms gap. Pacer keyed by owner. A retryable rate limit can wait 2, 4, then 8 seconds plus up to 249 ms jitter per pause. A callback can veto retry. | `plugins/llm-pace.ts:22,68–112` |

A pass can issue several requests. A request can retry. A worker deadline cannot substitute for a total wall-clock or billing ceiling.
An owner-keyed pacer may delay unrelated providers used by one owner and fail to coordinate a shared credential used by two owners.

## E7–E8. Distinguish repetition from progress

`agent/loop-guard.ts:24–32,109–170` tracks repeated calls and result digests including error status.
Three identical results trigger a warning. With four recorded, the next identical call is blocked before execution. Ten refusals trigger a stop. Further attempts beyond three after stop can terminate the run.
An unseen successful change clears repeat history. The guard separately counts calls rejected before normal hooks.
The 150-call checkpoint requires an interactive callback, passed here only when cost checks are enabled (`agent/agent.ts:704–708,745–749,778–783`).

Two caveats for a Theseus experiment:

- **E7.** An unchanged asynchronous job can be healthy. After four identical polls the next call may have shown completion. Use a scheduled wait and job state when available.
- **E8.** A distinct argument or changing timestamp can conceal a loop. Measure repeated outcomes alongside elapsed time, billable attempts and verified artifacts. Keep completion evaluation separate (`src/agent_evidence.py:54–118` in Theseus).

## E9–E11. Recovery boundaries

**E9. Before a change.** Selected writes trigger a checkpoint once per affected existing app in a run. A batch can touch multiple apps. The catch logs a failure and permits continuation (`agent/agent.ts:725–742`). An undo promise therefore requires positive evidence that a checkpoint exists.

**E10. Restore.** The checkpoint index retains 30 per app. Code selection excludes data, project files, memory, skills, dependencies and distribution output (`agent/checkpoints.ts:34–39,74–90`).
Restore first takes another checkpoint. It reconstructs tracked code, removes files absent at the target and processes data only when selected. A supplied expected hash can preserve changed data (`agent/checkpoints.ts:157–207`).
An app restore cannot undo an external API call. Theseus already has an effect history and interrupted-effect recovery (`src/agent_runtime/effect_log.py:345–358,498–508`).

**E11. Upgrade.** [Tree merging](https://github.com/MolfarWav/Molfar.Vertep/blob/cb177d65df5a4760213d84b676a162b982be6a6d/src/apps/update.ts#L246-L308)
uses baseline, local and incoming versions. Unchanged sides permit straightforward selection. Incoming lockfiles win the divergent-file path. Text conflicts can retain markers for agent resolution. Binary conflicts and deletions get explicit reasons.
Without a baseline, one-sided files receive special handling. The separate replace operation has stronger deletion semantics.
The update exclusion list (`apps/git.ts:272`, `apps/update.ts:40–55`) differs from checkpoint exclusions. Do not assume every updatable file is restorable by the same mechanism.

## Evaluation cases

| Fixture | Assertion for Theseus |
| --- | --- |
| Edit while approval waits | Stale proposal cannot alter the newer revision |
| Stop after a stored write, before pass two | Recovery observes the first effect exactly once |
| Progress event followed by rate limit | No duplicate visible output on retry |
| Changed data after code rollback was requested | Restore reports skipped paths and preserves newer data |
| Missing upstream baseline and divergent binary | Conflict is explicit, local material remains recoverable |

Upstream test leads include `test/run-mode.test.ts`, `test/assistant.test.ts`, `test/agent-loop-guard.test.ts`, `test/llm-pace.test.ts`, `test/checkpoints.test.ts` and `test/app-update.test.ts`.
No tests or untrusted plugins were executed. Sandbox isolation and concurrent restore behavior need independent evaluation before relying on them.

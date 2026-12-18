# Marinara Engine • Agent phases, tools and resource scheduling

2026-12-17 • [Marinara 2.5.3 source](https://github.com/Pasta-Devs/Marinara-Engine/tree/743be3a04298f1286cf2120dda72fd12ec5badc5/packages/server/src) • [Theseus mapping](2026-12-17-marinara-patterns-for-theseus.md). Static review. Paths start in `packages/server/src/` unless specified.

## A1. Which agents can share a request?

The route constructs a pipeline, applies pre-generation filters, schedules parallel work according to sequential mode and later hands the completed response to post-processing (`routes/generate.routes.ts:7991-8003,8139-8144,12597,13540,14055-14065`). The pipeline retains phase results so selected later agents can consume them (`services/agents/agent-pipeline.ts:466-535`). Phase names describe what information is available. A parallel job may run later on constrained hardware without acquiring the narrator's answer as input.

Grouping requires provider object identity, model and context key. Post-processing also partitions by whether prior injections and parallel results are visible, lore read-behind and rewrite status. Two agents sharing a model can have incompatible views of a turn. Editors are separated from trackers (`services/agents/agent-pipeline.ts:87-103,125-172`).

There are three distinct limits in the same file (70-77,290-305). A phase permits eight groups, the group tool-call constant is four and per-connection job settings normalize to 1–16 with invalid inputs falling back to one. An initial compatible group takes the **largest** member setting. The provider limiter then takes the **smallest** group limit for that provider. Sequential mode sets both phase and provider concurrency to one. A provider object key cannot on its own enforce a physical machine's capacity across independently constructed clients.

**Theseus fit.** Make the harness declare dependencies and required visibility. Let the host authorize the view, supply the resource identity and enforce a shared ceiling. Include tenant, permission scope and tool grants in any batching key. Keep transcript rewrites separate from observations based on a specific revision. Recompute or mark an observation stale if an editor changes its source.

## A2. Give tool planning its own budget

`services/generation/game-tool-planning.ts:12-75` prepares a separate planning call. It uses connection options, a 2,048 fallback for stored output settings before thinking allowances and fitting, plus required or automatic tool choice. The game route permits one planned round. An ordinary game gets at most four rounds under the general setting. The general default is 100 via `MAX_TOOL_ROUNDS`. Agent and lore backfill constants are 16 and 64 (`config/runtime-config.ts:19-26,743-745`, `routes/generate.routes.ts:10048-10056`). A round can carry several actions. A round ceiling alone cannot bound cost or side effects.

`routes/generate/tool-rounds.ts:264-293` checks allowed names and the roleplay roll switch, produces errors for denied calls, dispatches permitted calls and restores original order by call ID. On the last round it converts the exchange to text, fits again without tools and requests a final answer (386-405). A Theseus implementation would need to preserve the untrusted origin of every result through that conversion. Test missing and duplicate IDs before treating a map lookup as complete evidence.

## A3. Review proposed changes against their source

`routes/generate/agent-write-approval.ts:91-110,249-295` checks an explicit chat flag and builds proposals with target information and optional source agent and message references. Lorebook proposals can acquire final source references after the reply is saved. This suggests a useful workflow for persistent workspace memory. Show the proposed edit and the exact turn behind it. If the user edits the proposal, seal the revised action again. Verify the target revision at apply time.

Retain the host's opaque approvals (`src/tool_approvals.py:1-7`) and durable claim before invocation (`src/agent_runtime/effect_log.py:1-19`). A proposal records intent. Only a settled effect establishes what happened. Replaying a saved plan after interruption must never automatically repeat a write.

## A4. Three queues answer three different questions

| Question | Mechanism | Evidence |
| --- | --- | --- |
| Can automatic work start now? | Reject background admission while occupied, quarantined or recently used by foreground work. No implicit preemption of an already running background job. | `services/generation/connection-admission.ts:87-137` |
| Which calls count as one attempt? | Book once, admit each physical connection separately and finalize the chain. | `services/generation/connection-admission.ts:196-240` |
| Can text and media share this machine? | Opt in by normalized host via `MARINARA_SHARED_GPU_HOSTS`. Drain a running class when the other class waits, then prefer the waiting class. | `services/generation/shared-gpu-turns.ts:35-65` |

For example, text A is running when image B arrives. Later text C waits until B has had its turn. The scheduler can admit several jobs of one kind together. A nested operation already holding the host bypasses acquisition to avoid waiting on itself. Media has a configured wait deadline and text relies on cancellation while waiting. A finally block releases the turn (`services/generation/shared-gpu-turns.ts:118-155`).

For a local Theseus deployment the valuable part is fair alternation across workloads. Configure a physical resource pool explicitly. Two hostnames may resolve to one card and a single hostname may front several GPUs. Keep an independent same-class capacity limit. The in-process map cannot coordinate multiple server processes by itself.

## A5. Engineering checks worth reproducing

The route spans more than 14,000 lines at this revision. Its helper boundaries make individual policies inspectable, but tracing one turn still requires following call sites across thousands of lines. A Theseus adapter should emit typed phase and admission events into the existing trace (`src/agent_trace.py:19-84`) so a test can reconstruct sequencing without parsing logs.

| Proposed fixture | Assertion |
| --- | --- |
| Same model, different context grants | Separate requests, no cross-view data, provider ceiling observed |
| Delayed image behind streaming text, then another text call | Image gets the next turn. Cancelled waiters release the queue. An unrelated pool continues. |
| Mixed allowed and denied tools | One result per unique call, original order, zero denied invocations |
| Final planning round | Tool-free completion still fits, no second side effect, source labels retained |
| Edited or interrupted memory proposal | Old authorization cannot commit revised content or claim prior success |

Upstream examples to inspect include `scripts/regressions/agents/agent-pipeline.regression.ts:60-134` and `scripts/regressions/shared-gpu-queued-selfie.regression.ts` at the source root. This review did not run the application, load a model or benchmark concurrency.

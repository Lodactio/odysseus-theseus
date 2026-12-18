# What Odysseus can borrow from The Lazy Inn, Marinara Engine and Molfar.Vertep

17 December 2026 · Comparative engineering audit · [Odysseus-Theseus baseline ed0bce8](https://github.com/Lodactio/odysseus-theseus/tree/ed0bce8e3540c901faa444c36a05004cc5de9580)

**Start with a request inspector, recovery actions that say exactly what they repeat, and a reference adapter that uses the public interface.** These three experiments answer questions any Odysseus user or maintainer can ask. What actually reached the model? Can I save or resume this work without paying for it again? Could a second execution engine do the same job without importing native internals?

The [SillyTavern study](2026-12-16-sillytavern-patterns-for-theseus.md) established how model settings and context can be exposed. The [Cindy study](2026-12-16-cindy-patterns-for-theseus.md) considered switching execution engines. These three projects show where those interfaces need more precision even when a user stays on **one model and one harness**.

This is a shortlist of design candidates for the [execution plan](../EXECUTION_PLAN.md). No feature, frontend change, implementation decision or code port is included. The project reports link the pinned revisions, source locations and license notes. The comparison is based on code inspection, with isolated probes identified in the linked case studies. The priorities reflect transferability, existing Odysseus support and the cost of getting a contract wrong. They are not benchmark results.

## Where each project is strongest

| Reference | First feature worth studying | Engineering technique worth keeping | Detailed reports |
| --- | --- | --- | --- |
| [The Lazy Inn](2026-12-17-thelazyinn-patterns-for-theseus.md) | Separate saving a generated reply from asking for a new one | Give bundled extensions the same public surface as external authors and check import direction in CI | [Interfaces](2026-12-17-thelazyinn-interfaces.md) · [Execution and SDK](2026-12-17-thelazyinn-orchestration-and-engineering.md) · [Context](2026-12-17-thelazyinn-context-and-memory.md) · [Providers](2026-12-17-thelazyinn-providers-and-defaults.md) |
| [Marinara Engine](2026-12-17-marinara-patterns-for-theseus.md) | Let local text and image jobs take turns on a shared GPU | Revalidate retrieved material before reuse and learn provider restrictions from successful corrections | [Interfaces](2026-12-17-marinara-interfaces.md) · [Scheduling and approval](2026-12-17-marinara-orchestration-and-engineering.md) · [Retrieval](2026-12-17-marinara-context-and-memory.md) · [Providers](2026-12-17-marinara-providers-and-defaults.md) |
| [Molfar.Vertep](2026-12-17-vertep-patterns-for-theseus.md) | Inspect model requests by caller, including background work | Separate the job being performed from the permissions to perform it. Give tools and plugins bounded execution paths | [Interfaces](2026-12-17-vertep-interfaces.md) · [Automation and recovery](2026-12-17-vertep-automation-and-engineering.md) · [Memory review](2026-12-17-vertep-context-and-memory.md) · [Providers](2026-12-17-vertep-providers-and-defaults.md) |

For repository structure, build checks, persistence and test strategy see [Engineering practices across the three projects](2026-12-17-engineering-practices.md).

## Same problem, different solutions

Read each row horizontally. The projects sometimes solve different parts of the same problem. Parenthetical IDs refer to the reports in the source map above.

| Rank and problem | The Lazy Inn | Marinara Engine | Molfar.Vertep | What to borrow for Odysseus |
| --- | --- | --- | --- | --- |
| **1. Why did the model miss something?** | Keeps sent parts, addon edits and removals for the latest send. Preview can skip provider conversion (M4–M9). | Separates matched lore that was skipped for budget from activated entries. Measures again after formatting (M1–M4). | Maps source text to final request ranges, tracks omissions and unattributed overhead (`src/prompt-sources.ts:1–40`). | Combine the three views. Select a particular attempt and see what was considered, what survived and what the adapter can prove was sent. |
| **2. What does Retry repeat?** | Can retry a failed save from retained statements. Separate controls stop generation or skip trailing work (O1, O4). | Distinguishes a corrected request from transient retry and switching provider. Output already delivered affects retry eligibility (P2–P3). | Carries prior results between plugin passes. A write may already have happened before a pass returns pending (E4–E6). | Offer the smallest valid action for the failure. Do not invoke the model to repair a local save. Reconcile prior effects before resuming. |
| **3. How can another execution engine participate?** | A public SDK, manifest grants, ownership of tools, import checks and behavioral fixtures (A1–A6, E1–E3). | Groups compatible jobs by provider, model and context visibility. Separates rewrites from ordinary work (A1). | A plugin can request work from the host, suspend with state and consume results in another pass (E4–E6). | Test a bundled adapter with only public calls. Let it declare context needs and return suspended work. The host decides grants, scheduling and durable effects. |
| **4. Which settings actually apply?** | Distinguishes discovery, explicit values, catalog data and guesses (P6–P8). | Probes local runtime limits and keeps evidence from accepted parameter changes (P1–P2). | Resolves settings by caller and model. A summary and chat can take different settings from the same model (P6–P8). | Explain requested, resolved and transmitted values with a source and reason for each change. Scope learned behavior to the route and operation. |
| **5. Who gets the next inference slot?** | Meters calls and estimated tokens by addon, with per-turn and rolling limits (A3–A4). | Separates background admission, provider capacity and shared hardware. A waiting media job can go ahead of later text arrivals (A4). | Separates worker pool, pass limit, owner pacing and retry delays (E4–E6). | Check caller allowance, provider quota and hardware availability independently. Enforce the overall deadline across retries. |
| **6. Can this memory be used again?** | Selects state along the active branch. An explicit clear can prevent old state from reappearing (M1–M3). | Validates audience, source revisions and the prepared selection before fitting it again (M3–M4). | Allows proposed changes to be edited, deferred or declined. A previous refusal can suppress repeats (C9–C12). | Keep retrieval eligibility separate from permission to change stored knowledge. Tie both to the source revision. |
| **7. What can the model change?** | Approval checks requested hosts, permissions, tool descriptions and dependencies against prior grants (A1). | Proposed writes can identify the source agent, reply and destination (A3). | A bounded assistant can propose a patch without model-executable tools. The host rejects a stale target (E1–E3). | Offer an inspectable proposal on a known revision. Bind approval to that exact operation and apply it through existing Odysseus controls. |
| **8. What gets evicted when context fills?** | Can move the history boundary in larger steps, then rebuild. A cached injection may survive its original trigger (M7–M9). | Recounts the prepared request and drops optional recall before refitting (M3). | Clips old tool results before deeper cuts, preserving boundaries between calls. The built-in agent and the Roleplay app use different policies (C5–C8, R5). | Let each adapter choose what to retain. Require an explicit fit result, a reason for each omission and a fresh check after a branch or model change. |

## User interfaces worth borrowing independently

These interactions can be evaluated in existing Odysseus screens. Each combines a visible control with information the backend must supply.

| Moment | Candidate interaction | Authority and edge case | Source |
| --- | --- | --- | --- |
| Connecting a local server | Report address reachability and credential acceptance separately. Reopen the specific failing setting from setup help | Bind each check to the current endpoint revision. A late result cannot bless an edited address. Keep secrets out of browser cache keys | Marinara I3 and Vertep VUI5 |
| Editing a preset | Show the inherited value next to the override. Keep a draft distinct from the saved value and the factory default | Use the generation resolver for previews. Explicit zero, inherited and suppressed must remain distinguishable. Extend the pattern in `static/js/sessionTemperature.js:3–29` | Inn I3–I4, Marinara I2 and Vertep VUI6 |
| Switching model during a run | Say when the change takes effect and retain a fallback explanation on the affected reply | Keep requested and actual routes distinct through reload. Use `static/js/chatModelProvenance.js:1–42` for the display inputs | Vertep VUI7 and Marinara I4 |
| Moving between conversations | Prioritize a waiting question over routine progress. Reopen its exact run and maintain the reader's scroll position | Check that the question is still pending. A rejected send must preserve a newer draft and its attachments | Vertep VUI8 and Inn I4 |
| Comparing replies | Navigate alternatives without executing them. Load compact fork labels before fetching a full transcript | Make the action that commits a choice explicit and ensure the next request honors it. Browsing an old answer should never repeat its tools | Inn I4, Marinara I5 and the continuity study |

## What already exists in Odysseus

The following are proposed additions to existing components. The tests are intended to distinguish useful behavior from a surface resemblance.

### 1. Inspect a request from the existing context meter

**Existing behavior.** `src/prompt_footprint.py:181–225` classifies submitted messages, estimates tokens, counts text bytes and images, and accounts for tool schemas. It cannot reconstruct an item rejected before it received the messages. Vertep's inspector retains a bounded in-memory history with text caps (`src/inspector.ts:1–50`). The Lazy Inn's upsert replaces the last saved prompt for a chat (`packages/core/src/engine/turns.ts:1530–1547`).

**Candidate.** Keep the meter inexpensive. On inspection, group by run, purpose and attempt. Start at the interactive reply and let the reader select the other requests it triggered. Show ranked contributors, the first retained message, omissions and transformations. Keep the next-send estimate separate from the previous send. A provider usage total and a client estimate answer different questions.

Record source IDs and counts by default. Detailed capture can include private documents, previous tool outputs and secrets pasted into ordinary messages. Make it opt-in, scoped to the owner, redacted and bounded by both lifetime and size. For adapters that only expose estimated inputs, label the final payload unavailable. Avoid claiming that a substring match uniquely identifies the author of repeated text.

**Acceptance.** Arrange two identical snippets from different documents, remove one for budget, then append a background summary call. Selecting the reply must still show both source decisions, the correct surviving ID and separate costs for the summary. Inspector labels must never be sent to the provider.

### 2. Make recovery actions match durable state

**Existing behavior.** `src/agent_runs.py:323–341,435–462,595` already supports stream resumption, rejects cancellation of a different run, distinguishes stopping from finishing editor work, and handles interruption. `src/agent_runtime/effect_log.py:1–19` persists a claim before execution and records uncertain effects after interruption. Preserve those semantics.

| Condition | Action worth exposing if supported | Required evidence |
| --- | --- | --- |
| Browser lost its stream | Reconnect | The active run identity and last received event sequence |
| Reply exists, local persistence failed | Save again | Intact reply plus a deduplicated write keyed to the same operation. The Lazy Inn's in-memory retry alone cannot survive a restart |
| Reply committed, optional extraction still running | Skip extraction | The specific pending phase can be cancelled independently. The reply remains committed |
| Provider rejected a request before output | Retry with the identified change | A bounded retry policy and a visible record of which setting changed |
| Tool started, outcome uncertain | Inspect or reconcile | A prior claim with possible impact. An interrupted operation must never be presented as safe to repeat by default |

**Acceptance.** Break the network after a successful tool call, then fail persistence. Reconnect and retry the save. Count provider calls, tool invocations and committed replies separately. Each original action should occur once. A second browser tab pointing to an older run cannot stop its replacement.

### 3. Prove the extension interface with a real bundled adapter

**Existing behavior.** The session protocol already covers sending, steering, stopping, events, usage and interaction resolution (`src/harness/contract.py:166–201`). The registry has a closed kind set and a lazy native adapter factory (`src/harness/registry.py:44–78`). Preserve that composition point when checking imports in `scripts/check_rules.py`. Approvals in `src/tool_approvals.py:1–7` bind an opaque action on the server. `src/agent_runs.py:91–141` contains the native run state. The [Cindy handoff report](2026-12-16-cindy-harness-switching-and-handoff.md) provides a starting point for host-owned history.

**Candidate.** Exercise a test double through the existing protocol before adding another production kind. Give the test adapter one useful job, such as explaining a document and optionally proposing an edit. It receives scoped inputs, requests inference, emits a proposal and pauses. The host can decline, approve, cancel or resume it. The adapter should never need the browser's internal state, a private database session or a direct import of the native execution loop. Preserve adapter-specific continuation state as opaque, versioned data. Store host-side operation identity and committed effects separately.

**Acceptance.** Fail CI on a private import. Revoke a grant between passes, deliver the same completion twice, and resume after one committed write. A correct adapter cannot expand permissions, create a duplicate effect or silently repeat a paid request. An import check enforces dependency direction. Isolation of untrusted code needs separate evidence.

### 4. Explain the effective connection and generation settings

**Existing behavior.** Odysseus has route identity handling in `src/foreground_model_routing.py:179–205`, assertions and probes in `src/model_capabilities.py:547–567,661–677`, active llama.cpp slot and props detection in `src/model_context.py:542–564`, and status classification in `src/llm_retry.py:111–125`. `src/utility_model_health.py:128–147` already considers exhausted credit separately from a temporary failure.

**Candidate.** Start with a local KoboldCpp fixture for Marinara's `/api/extra/true_max_context_length` response. Keep existing slot detection and explicit overrides. Show whether a displayed limit came from the running server, a catalog or a fallback. Model settings should offer the same explanation per job. A user should be able to see why a summary and a foreground response differ.

**Acceptance.** Point two accounts at a model with the same ID. On one account, reject the combination of temperature and top-p, then accept the corrected request. The other account and a request with top-p alone must remain unaffected. Failed corrections create no learned rule. A manual reset or server change invalidates outdated evidence. Every paid attempt contributes to usage.

### 5. Let users share a local GPU without starving another workload

**Existing behavior.** `src/background_tool_jobs.py:1–53` addresses result delivery to an idle chat. An idle destination chat says little about whether an image generator and local model are already competing for the same card.

**Candidate.** Evaluate Marinara's class-based turn taking only for workloads explicitly assigned to a common resource. Two hosts can point to the same card. A single gateway can also serve distinct machines. Keep the endpoint's concurrency limit, the user's spending limit and physical capacity separate. Vertep's per-owner pacing supplies a fairness control but cannot coordinate every account sharing one credential.

**Acceptance.** Start text A, queue image B, then queue text C. B gets a turn before C on a shared card. A request on a second card proceeds independently. Cancel B and confirm C no longer waits for it. Repeat with two worker processes before trusting an in-memory scheduler. Measure queue delay, cancellation latency and peak memory before selecting defaults.

### 6–8. Reuse context and review changes safely

**Existing behavior.** `src/memory_provider.py:16–43` exposes record identity, owner, session, provider and score. The selected history can differ from the raw stored message when a user switches answers. See the [continuity investigation](2026-12-17-continuity.md) for the source trace and the proposed fork test.

**Candidate.** A retrieval result can include a lightweight record of the authorized audience, source revisions and selected IDs. Check these again on retry and after a switch, then measure against the new window. A proposal to change a memory or document should identify its author, evidence, target version and exact operation. A user can review a proposed edit without giving the model direct write tools. Use the existing approval and effect systems for application.

**Acceptance.** Edit the document while approval waits. The stale edit cannot overwrite the newer revision. Revoke a source while a prepared answer is cached. Neither its text nor a summary derived solely from it can enter the new request without renewed authorization. Replace a history item without changing message count and verify cached trim positions are reconsidered.

## Additional features worth a focused trial

| Feature | Why it could earn a place | Constraint or counterexample |
| --- | --- | --- |
| Vertep's cache probe (P12–P14) | A short synthetic repeat can distinguish an observed cache read, a miss and absent accounting. Useful when comparing inference endpoints | Requires actual calls. Do not infer retention guarantees or automatically replay private prompts to keep them warm |
| Vertep's repeated-result guard (E7–E8) | Compare the result as well as the requested action. Surface a warning when an agent spends multiple calls without visible progress | Legitimate job polling often returns identical data. Prefer scheduled waiting for a known asynchronous job. Keep completion checks in `src/agent_evidence.py:54–118` separate |
| Marinara's compatible agent grouping (A1) | Independent analysis tasks can sometimes share setup and inference work | Include audience, authorization and tool access in the grouping key. Measure latency and context expansion against independent requests before enabling it |
| The Lazy Inn's extension failure handling (A5–A6) | An optional extension can be suspended after repeated failures while the core reply remains available | Show dependent features that became unavailable and a recovery route. Include a reset mechanism and avoid copying fixed thresholds |
| Vertep's restore checkpoints and three-way app updates (E9–E11) | Particularly useful for user-customized harness packages that must take upstream updates | Show exactly which code and data are covered. Preserve changed local data, report binary conflicts and never imply an external action can be rolled back |

## Engineering checks worth adopting alongside the features

The [engineering audit](2026-12-17-engineering-practices.md) compares implementation and test evidence for these checks. They can be trialed independently of new features.

- **Upgrade parity (E3–E4).** Compare a fresh installation with a migrated one after applying the same user edits. Combine The Lazy Inn's staged upgrade, Marinara's selective handling of old defaults and Vertep's distinction between restoring code and restoring incompatible data. Verify that a user-edited setting survives. An idempotent upgrade can still produce the wrong result twice.
- **Release checks (E5).** Follow Marinara's separation of mandatory checks from memory-constrained builds. Run one smoke test against the actual packaged frontend that ships. Keep the faster contract suite useful even when a browser job fails to start.
- **Atomic writes (E6).** Pair the existing writer-side tests in `tests/test_atomic_io.py:89–163` with Vertep's independent reader process. Check that each observed version is complete and that a failed replacement preserves the previous file.

## Suggested evaluation order

1. **Phases 2–3.** Capture one existing successful turn and one interrupted turn as regression fixtures. Use them to define what an adapter must report and what recovery decisions the host can safely offer.
2. **Phases 3–5.** Run the same fixtures through a small public-only adapter. Verify permission changes, cancellations, duplicate events and different settings for foreground and background calls.
3. **Phases 6–9.** Compare the native harness and an external candidate with equal inputs. Measure retries, billed attempts, unexplained context loss, time to first output, queue delays and user actions needed to recover. Separate missing telemetry from an observed zero.

For adversarial examples of these design questions, see [preset and card portability](2026-12-17-portability.md), [conversation continuity](2026-12-17-continuity.md), [the context and branch case study](2026-12-17-roleplay-comparison.md) and [Vertep Roleplay's model of who knows what](2026-12-17-vertep-roleplay.md). Their specialized story mechanics can remain inside a harness. The reusable Odysseus features are attribution, accurate controls, scoped context, predictable resource use and recoverable work.

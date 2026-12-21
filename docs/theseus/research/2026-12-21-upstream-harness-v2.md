# Upstream Harness V2 compared with Theseus

- **Date:** 2026-12-21.
- **Status:** research only. Nothing here is a decision, a Theseus assignment, or shipped product behavior. Recommendations need an entry in [decisions/](../decisions/) before implementation.
- **Study method:** read-only comparison of upstream Odysseus Harness V2 with this fork. Application code was not modified.

Read-only study, 2026-12-21. Application code was not modified. No branch, pull request, or push was created.

Theseus (`Lodactio/odysseus-theseus`) and upstream Odysseus (`odysseus-dev/odysseus`) now use the word **harness** for different things. Upstream Harness V2 is a native Odysseus agent-runtime rewrite: one canonical execution engine, a dispatch gate, and per-chat autonomy policies. Theseus `src/harness/` is a multi-engine workspace contract. Chat on Theseus still enters the native loop through `stream_agent_loop`. At study time, Theseus had no `docs/harness-v2/` tree and no Harness V2 research branch.

Adopting upstream Harness V2 as-is would replace Theseus native execution, retire behaviors Theseus still ships, and collide with Theseus-owned modules. The useful path is selective: keep the Theseus harness contract as the workspace boundary, and later consider native-engine mechanisms that preserve existing behavior unless a task explicitly changes it.

## Sources and standing

| Item | Revision |
| --- | --- |
| Theseus local checkout | `4d563966` (Stage 4 docs). Live `origin/dev` is `81d50350` (Stage 5 docs-only). Source comparison used the local tree; Stage 5 did not change `src/`. |
| Theseus fork base | [`0c0309a`](https://github.com/odysseus-dev/odysseus/commit/0c0309a147b96bdae32bd158464147be22be5c75), the Harness V2 PR base. |
| Upstream PR | Merged [#7472](https://github.com/odysseus-dev/odysseus/pull/7472) `feat(agent): introduce Harness V2`. Head `feat/harness-v2-integration` at `d0a9118a`. Merge commit [`58f24cdc`](https://github.com/odysseus-dev/odysseus/commit/58f24cdcb2f694969243a2234fa3dc39bca7e7d3). Closed 2026-12-17. 73 commits, 756 files. |
| Upstream `dev` at study time | [`dd598be2`](https://github.com/odysseus-dev/odysseus/commit/dd598be210ae1a919c84af3dfefbc12ddb60dd40) (2026-12-18). Later commits are post-merge product work, not a second Harness V2 introduction. |
| Prior Theseus notes | Read-only Theseus branch search on 2026-12-21 found no Harness V2 research branch on `Lodactio/odysseus-theseus`. |
| License | Both trees are AGPL-3.0. |

Upstream source was read from a sparse clone of `odysseus-dev/odysseus` `dev`. Theseus source was read from this repository. Where docs and source disagreed, source and tests won.

## Naming: two different “harness” designs

| | Upstream Harness V2 | Theseus |
| --- | --- | --- |
| Meaning of harness | The native Odysseus agent runtime after consolidation onto one engine | An interchangeable execution engine behind a workspace contract |
| Package | `src/agent_runtime/` plus `backend/agent/` | `src/harness/` (contract) and pre-V2 `src/agent_runtime/` (native contracts) |
| Chat entry | Canonical adapter; `src/agent_loop.py` is a 275-line facade | `routes/chat_routes.py` still calls `stream_agent_loop` in the 38,211-line native loop |
| External engines | Not the V2 goal. Inherited policy still treats Original as the only orchestrator (`website/original-harness-capability-policy.md` on Theseus) | Closed kind registry, adapters, transcript, and handoff. Native adapter is declared, not wired. External harnesses are unwired. |
| Docs | `docs/harness-v2/` | `docs/theseus/`, especially [ADR 0001](../decisions/0001-harness-contract.md) |

Theseus `AGENTS.md` requires presentation, application orchestration, harness execution, and shared infrastructure to stay distinct, and forbids the core depending on one harness. Upstream Harness V2 makes the native engine the single semantic owner of foreground turns. That is compatible only if V2 remains the native adapter’s implementation, not the workspace core.

## 1. What Harness V2 independently accomplishes

Harness V2 gives foreground native agent turns one server-owned execution path. It does not add a second product harness, and it does not implement Theseus-style multi-engine switching.

Shipped native-runtime outcomes, from current upstream source and [docs/harness-v2/RELEASE.md](https://github.com/odysseus-dev/odysseus/blob/dev/docs/harness-v2/RELEASE.md):

- One execution engine owns provider rounds, tool dispatch, recovery, and terminal evidence for main and compact profiles.
- Tool proposals are validated before dispatch. Gate08 (`src/tool_execution.py:execute_tool_block`) is the dispatch authority.
- Exact approvals bind one reviewed operation. A paused batch can resume remaining calls without treating the card as a grant for later work.
- Completion reporting uses server receipts for confirmed local commits. Unsupported claims stay unsupported.
- Per-chat policies Plan, Ask, Auto, and YOLO replace the global approval-gate Off switch.
- Ask remains the default. Auto and YOLO are explicit, scoped, expiring grants chosen by the authenticated chat owner.
- The global Off setting and `ODYSSEUS_TOOL_APPROVAL_GATE` no longer bypass approvals. Stored values survive for rollback and grant no autonomy.
- Compact preview is a profile of the same engine. `src/clean_agent_preview.py` is retired.
- Native Linux `bash`/`python` require bubblewrap. The default Docker image omits it, so those commands fail closed in that image.
- Experimental held-native HTTP, B2 durable execution store, capability registry, and the protected workspace broker exist and stay off or limited by default.

What Harness V2 does **not** independently accomplish:

- Multi-harness workspace selection, transcript interchange, or harness handoff.
- Production activation of the startup-owned persistence domain (`ODYSSEUS_HV2_ACTIVATE`). Docs mark that profile as development-only.
- Restart continuation or automatic replay of uncertain effects. B2 durable attachment is still rejected by `canonical_engine.check_supported` (`B2 durable attachment (interface not integrated)`).
- Theseus behaviors added after the fork: model-aware limits, `src/llm_failover.py`, `src/agent_runs.py` replay, tool-output paging, git savepoints, prompt registry, and the harness contract.

## 2. How Harness V2 accomplishes it

### Architecture

Documented pipeline in [docs/harness-v2/README.md](https://github.com/odysseus-dev/odysseus/blob/dev/docs/harness-v2/README.md), confirmed against source:

```text
Provider response
  -> provider validation (src/llm_core.py, src/agent_runtime/provider_round.py, provider_stream.py)
  -> canonical execution (canonical_engine.py, canonical_provider.py, canonical_profiles.py)
  -> tool proposal and routing (backend/agent/*)
  -> authorization and policy fence (src/tool_execution.py, authority.py, tool_policy_authority.py)
  -> resource arbitration and lifecycle (invocation_holder.py, native_lifecycle.py, native_serving.py)
  -> tool execution (document_creation.py, src/agent_tools/*)
  -> durable settlement and evidence (durability/*, journal.py, effect_log.py)
  -> recovery or completion (completion.py, durability/inspection.py)
```

Public entry:

- `src/agent_loop.py` keeps `stream_agent_loop(...)` and forwards to `canonical_adapter.stream_application_turn`.
- `routes/chat_routes.py` `_stream_agent_with_execution_bridge` enrolls the producer task and pulls the canonical stream on one owner task.
- Profiles `MAIN_PROFILE` and `WRAPPED_COMPACT_PROFILE` in `canonical_profiles.py` shape prompts and menus. They do not own authority or completion.

Theseus still runs two native coordinators: the main loop and `src/clean_agent_preview.py` (9,228 lines), selected by `src/agent_runtime/runtime_selection.py`. Upstream retired the preview coordinator and maps removed fixtures in `docs/legacy-retirement-register.csv`.

Size contrast on the studied trees:

| Module | Theseus | Upstream `dev` |
| --- | --- | --- |
| `src/agent_loop.py` | 38,211 lines | 275 lines |
| Compact / canonical coordinator | `src/clean_agent_preview.py` 9,228 lines | `canonical_engine.py` 1,768 lines |
| `src/agent_runtime/*.py` | 19 files | 67 files |
| `backend/agent/` | absent | 30 Python files |
| `src/harness/` | 11 files | absent |

### Contracts

- **Request authority.** Both trees have `RequestAuthority` and `ExactOperation`. Upstream `authority.py` is 1,116 lines; Theseus is 768. Authority remains server-owned and independent of model tool availability.
- **Invocation.** Upstream added `src/agent_runtime/invocation.py` (`INVOCATION_CONTRACT_VERSION` `1.0`) and nominal IDs in `identity.py` (`LogicalExecutionId`, `ExecutionAttemptId`, `JournalInvocationId`, `ActionDispatchId`, `DetachedUIRunId`, `ScheduledOccurrenceId`). Theseus `identity.py` still owns digest/artifact helpers and does not define those nominal types. [INVOCATION_CONTRACT.md](https://github.com/odysseus-dev/odysseus/blob/dev/docs/harness-v2/implementation/INVOCATION_CONTRACT.md) still says both coordinators remain present; current source has retired `src.clean_agent_preview`. Prefer source.
- **Journal and effects.** Both trees have `journal.py`, `effects.py`, `effect_log.py`, and `effect_adapters.py`. Upstream journal is 657 lines versus Theseus 282. Claims persist before execution on both; upstream tightened settlement, receipts, and replay identity.
- **Completion.** Both have a presentation gate that holds answer deltas until the generator unwinds. Upstream `completion.py` (649 lines) also binds `ExecutionInvocation` and reports confirmed resource receipts via `resource_confirmation`. Theseus `completion.py` (428 lines) has no `resource_confirmation`.
- **Approvals.** Both keep `ToolApprovalStore` exact sealing. Upstream cards can be `exact_only` (“Allow once”). Theseus `ExactToolApproval.allow_remaining_actions` still defaults to `True` for resumed chat cards, and `tool_approval_mode=off` still bypasses the gate (`src/agent_loop.py` `_tool_approval_gate_bypassed`).
- **Execution policy.** Upstream `src/agent_runtime/execution_policy.py` and `routes/execution_policy_routes.py` own Plan/Ask/Auto/YOLO. Policy is never taken from request text, model output, or history. Grants bind owner, chat, workspace, and project. Theseus has no `execution_policy.py` and no `static/js/executionPolicy.js`.
- **Harness capability records.** Theseus `src/harness/capabilities.py` describes engine features (steer, abort, plan mode) and states that capabilities are not authority. Upstream `capability_registry.py` is a dormant tool/plugin catalog and also states it cannot authorize execution. The names collide; the contracts do not.

### Execution

- Canonical turns enroll one producer task (`canonical_selection.py`). Copied contexts cannot enroll another task. Enrollment selects a path and grants no tool permission.
- Dispatch still goes through `execute_tool_block`. Upstream added Gate08 fencing, including `refuse_unqualified_dispatch` when held execution lacks a qualified path.
- Provider streams gained `StreamCompletion` (`TEXT_COMPATIBILITY`, `LEGACY_AGENT`, `STRICT`) and `_SSEStreamReader` in `src/llm_core.py`. Strict owners require a complete `[DONE]` or confirmed finish before releasing tool calls. Theseus `llm_core.py` has neither type.
- Fallback on upstream keeps the answering route and each candidate’s context budget (`RELEASE.md`). Theseus separately added cause-based failover in `src/llm_failover.py`, which upstream `dev` does not contain.
- Chat-route policy can force Plan or attach an Auto/YOLO binding before the turn (`routes/chat_routes.py` around the `session_policy` call).

### Adapters and isolation

- The Python facade in `src/agent_loop.py` is a compatibility adapter for existing callers, including tests and skill runners that still import `stream_agent_loop`.
- `backend/agent/` holds compact prompt, history, editor, and capability presentation. Canonical runtime tests forbid `src.agent_runtime` and `backend.agent` from importing obsolete coordinators or `routes` (`tests/test_hv2_architecture_gate.py`).
- Containment (`src/containment.py`) exists on both trees and already states that authority decides whether a process may run and containment decides how. Upstream Auto, and YOLO without `network`, additionally require a private network namespace for native commands ([THREAT_MODEL.md](https://github.com/odysseus-dev/odysseus/blob/dev/THREAT_MODEL.md)).
- Protected workspace broker (`src/workspace_broker/`, `docs/workspace-broker.md`) is a trusted-launcher Linux trial: the application process has no direct file access; writes go through broker-verified `apply_patch`.
- Held activation acquires a POSIX `flock` on `effects/.executor.lock`, requires `--workers 1`, and is SQLite-domain exclusive. Default startup leaves durability, native lifecycle, and capability modules unloaded.
- Session deletion gained `SessionManager._session_deleted`. Theseus `src/incognito_cleanup.py` already calls that hook when present; Theseus `core/session_manager.py` does not define it.

### Tests

Upstream has 126 `tests/test_hv2_*.py` files plus canonical and execution-policy suites (`test_execution_policy.py`, `test_canonical_execution_candidate.py`, `test_completion_boundary.py`). Theseus has `tests/test_completion_boundary.py`, `tests/test_plan_mode.py`, approval and containment tests, and `tests/test_harness_*.py` for the Theseus contract. Theseus has no `test_hv2_*` files.

PR #7472 reported large local qualification on head `39465a58`, including remaining red Extended Notes browser cases and no personal runtime attestation. Those numbers are PR evidence, not a Theseus re-run. This study did not execute either suite.

## 3. Theseus current implementation

Verified against Theseus source, tests, and Theseus docs. Plans were not treated as shipped behavior.

- Chat enters native execution through `stream_agent_loop` (`routes/chat_routes.py`, `src/agent_loop.py`). Compact preview remains a native runtime, not a harness kind (`src/harness/adapters/native.py`).
- `src/harness/` implements the contract, registry, events, interactions, usage, transcript, and handoff. `HarnessRegistry` is not imported by `routes/` or `app.py`. `NativeHarness.start_session` fails at `prepare` until the chat path is rewired ([ADR 0001](../decisions/0001-harness-contract.md)).
- Native permission modes declared today are `ask` and `plan`. The adapter comment still records `tool_approval_mode=off` as an admin bypass that is not a per-session mode.
- Pre-V2 native contracts already on the fork include authority, journal, effects, completion, resource binding, path policy, and containment. Theseus added `savepoints.py` and `budgets.py`.
- Tool approval: `ODYSSEUS_TOOL_APPROVAL_GATE` defaults on and can still be turned off. `tool_approval_mode` remains a live setting (`src/settings.py`). Theseus then tightened some post-untrusted-content approvals ([PR #8](https://github.com/Lodactio/odysseus-theseus/pull/8), [CONFIGURATION.md](../CONFIGURATION.md)).
- Theseus-owned runtime additions include `src/agent_runs.py` (657 lines versus upstream 448), `src/llm_failover.py`, `src/tool_output_store.py`, and prompt modules under `src/prompts/`.
- `src/agent_loop.py` changed substantially after the fork (Theseus `git diff --stat 0c0309a HEAD -- src/agent_loop.py`: 1,714 lines touched). A straight upstream overlay would drop those edits.
- Docs: Theseus `THREAT_MODEL.md` still describes the pre-V2 Off/YOLO bypass. `specs/chat.md` still says browser `plan_mode` is forced off; Theseus `static/js/chat.js` still sends `plan_mode`, and `routes/chat_routes.py` still honors it. Prefer source.
- `ROADMAP.md` on Theseus is inherited upstream text from before the V2 merge and still describes Harness V2 as in development.

## 4. Classification

### Already solved on Theseus

These exist on the fork base or were strengthened by Theseus, and Harness V2 does not uniquely provide them:

- Server-owned `RequestAuthority`, exact operations, and resource revalidation.
- Exact sealed tool approvals and `ToolApprovalStore`.
- Action journal, effect log, and completion gate that refuse successful completion on cancellation.
- Linux containment boundary with fail-closed acquire (`src/containment.py`).
- Untrusted-context wrapping and the post-external-context approval gate, default on.
- Plan mode as a mutating-tool denylist (`tests/test_plan_mode.py`).
- Detached SSE runs (`src/agent_runs.py`); Theseus extended replay and restart markers.
- Theseus harness contract, event envelope, interaction resolver, usage snapshot, transcript, and handoff. Upstream V2 does not replace these.
- Theseus approval and credential hardening from Cindy batch 1, which is Theseus behavior rather than V2 behavior.

### Complementary improvements

These solve different layers and can coexist if the boundary stays clean:

- Upstream canonical native engine versus Theseus multi-engine contract. V2 can become the native adapter’s engine later; it is not a substitute for `src/harness/`.
- Upstream receipt-backed completion versus Theseus completion gate. Theseus already withholds unsupported claims; V2 adds server receipt confirmation for owned commits.
- Upstream strict SSE settlement versus Theseus `llm_core` streaming. Complementary provider-transport hardening.
- Upstream per-chat Auto/YOLO grants versus Theseus task/chat approval scopes. Both are autonomy mechanisms; V2 scopes grants to owner, chat, workspace, project, and expiry, and retires the global Off switch.
- Upstream observation provenance (`src/observation_provenance.py`) versus Theseus untrusted-context gate. Signatures classify workspace origin; they do not make tool text trusted.
- Upstream architecture import gate versus Theseus path-scoped rules. Different enforcement style for the same dependency direction.
- Upstream session-deletion observer versus Theseus incognito cleanup, which already looks for the hook.
- Theseus savepoints, failover policy, prompt registry, and model-aware limits versus V2 native-loop consolidation. A native-engine port must carry Theseus behavior forward.

### Regressions if Theseus adopted upstream as-is

A merge or wholesale copy of current upstream `dev` onto Theseus `dev` would:

- Replace the Theseus native loop and compact preview with the canonical engine, dropping Theseus prompt, budget, approval, and routing edits in `src/agent_loop.py`.
- Remove `src/clean_agent_preview.py` and hundreds of tests mapped in `docs/legacy-retirement-register.csv`.
- Change approval behavior: retire `tool_approval_mode=off` and `ODYSSEUS_TOOL_APPROVAL_GATE=0`, add Auto/YOLO, and change card scopes. That is a user-visible security and autonomy change, not a refactor.
- Add composer policy UI (`static/js/executionPolicy.js`) and related markup. Theseus forbids frontend redesign without explicit authorization.
- Introduce `backend/agent/` and a large `src/agent_runtime/` expansion that Theseus documentation and tests do not currently own.
- Leave Theseus `src/harness/` either deleted or stranded, because upstream has no such package.
- Risk dropping Theseus-only modules (`src/llm_failover.py`, savepoints, prompt registry, agent-run replay, tool-output store) unless they are re-ported.
- Make default Docker `bash`/`python` fail closed unless bubblewrap is added, changing current Theseus container execution.
- Tempt the workspace to call the native canonical engine directly, violating the rule that the core must not depend on one harness.
- Import experimental held-native, B2, and broker machinery that upstream itself keeps off or limited. B2 attachment is still unimplemented on the canonical path.
- Create a documentation collision: inherited `ROADMAP.md` / `THREAT_MODEL.md` versus Theseus multi-harness objective, and “Harness” meaning two designs.

### Worthwhile adoption candidates

Adopt ideas and, later, bounded native-engine slices. Do not take the 756-file PR as a unit. Each item that changes observable behavior needs an explicit Theseus task.

1. **Keep `src/harness/` as the workspace contract.** Future native V2 work should sit behind `src/harness/adapters/native.py`, not replace the registry. Core chat orchestration should select a harness kind; it should not import `canonical_engine`.
2. **Treat Harness V2 as a native-engine study, not a Theseus phase rename.** Record the naming split in Theseus docs before any port, so V2 is never described as the multi-harness milestone.
3. **Receipt-backed completion claims.** Port the receipt confirmation idea onto the existing Theseus completion gate if it can preserve current prose behavior except for stronger confirmation of owned commits. This is a native-engine improvement, not a frontend change.
4. **Strict provider-stream settlement.** Evaluate `StreamCompletion` / `_SSEStreamReader` as a `llm_core` hardening slice, with Theseus failover policy retained. Requires characterization tests; do not copy the whole V2 provider stack blindly.
5. **Single native dispatch owner.** Theseus already dispatches through `execute_tool_block`. The V2 lesson is to keep that the only effect gate when the native loop is later extracted behind the harness adapter.
6. **Per-chat autonomy instead of global Off.** The security argument is strong: unscoped Off is weaker than Ask plus explicit grants. Changing Theseus defaults is a product decision. If accepted, implement it as native-harness permission modes (`ask`, `plan`, and later `auto`/`yolo`) on the Theseus contract, keep Plan/Ask as the default path, and add UI only with authorization. Do not silently retire Theseus Off until that decision exists.
7. **Observation provenance for workspace-origin tool results.** Useful if Auto-like continuation is ever added. Until then it is optional.
8. **Architecture import tests.** A Theseus test that `src/harness` and future native runtime packages do not import `routes` or presentation modules would support the existing layering rule. Upstream’s obsolete-coordinator list cannot be copied, because Theseus still uses those coordinators.
9. **Session-deletion observer.** Small compatibility hook already expected by Theseus incognito cleanup. Low coupling, if it preserves current deletion behavior.
10. **Defer held-native HTTP, B2 activation, capability-plugin enrollment, and the protected broker.** Upstream marks these dormant, limited, or experimental. They add process, filesystem, and deployment constraints that Theseus has not qualified.
11. **Preserve Theseus-only work during any native port:** `src/harness/`, savepoints, `llm_failover.py`, agent-run replay, tool-output paging, prompt modules, and model-aware limits.
12. **Licensing.** Both sides are AGPL-3.0. A later port should keep upstream attribution and not mix incompatible third-party terms. This study did not re-audit every V2 file header.

Recommended sequence if Theseus later chooses to use V2: document the naming split; keep the harness contract unwired or wire it without changing native behavior; characterize Theseus native turns; then consider native-engine slices behind the native adapter. Do not merge upstream `dev` into Theseus `dev` as the adoption method.

## Documentation conflicts recorded

- [INVOCATION_CONTRACT.md](https://github.com/odysseus-dev/odysseus/blob/dev/docs/harness-v2/implementation/INVOCATION_CONTRACT.md) says both coordinators remain present. Upstream source retired `src/clean_agent_preview.py`.
- `canonical_engine.py` module docstring still calls the loop an opt-in migration candidate. [DEPLOYMENT_AND_UPGRADE.md](https://github.com/odysseus-dev/odysseus/blob/dev/docs/harness-v2/implementation/DEPLOYMENT_AND_UPGRADE.md) and `stream_agent_loop` show the regular entry using the canonical engine by default. Held activation remains opt-in.
- Theseus `specs/chat.md` says chat routes force `plan_mode` off. Theseus source and `static/js/chat.js` still carry plan mode.
- Theseus `THREAT_MODEL.md` still describes global Off/YOLO. Upstream `THREAT_MODEL.md` describes Plan/Ask/Auto/YOLO.
- Theseus `ROADMAP.md` still describes Harness V2 as under development.
- `docs/harness-v2/README.md` remains an architecture and consolidation record; `RELEASE.md` is the current behavior page. Some README flag tables still read as candidate-era notes.

## Study limits

- No runtime, browser, or test execution.
- Upstream `app.py` and some website files were outside the sparse checkout; activation claims were taken from docs, tests, and the modules that were checked out.
- PR #7472 benchmark charts and “How to Test” results were not re-measured.
- Theseus live `origin/dev` was one docs commit ahead of the local checkout; application source matched for this comparison.

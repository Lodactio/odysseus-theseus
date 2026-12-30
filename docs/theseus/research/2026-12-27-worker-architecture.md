# Before adding another compute operation

**Proposed, 2026-12-27.** Static review of `dev-exec` at `29c3672a` for [#219](https://github.com/Lodactio/odysseus-theseus/issues/219), part of [#284](https://github.com/Lodactio/odysseus-theseus/issues/284). The macOS evidence below comes from a separate CI run. No new limits, workers, settings or permission rules are approved here.

Keep the existing supervisor. Fix ownership during failure first, then test resource isolation with sharpening before sharing the pool with more image tools. A durable group turn can use the same execution contract without moving inference into an image process.

## Where recovery belongs

Follow [ADR 0004](../decisions/0004-execution-contract.md), especially decisions 4–11 and 16.

| Lifetime | Owner and inputs | On loss |
| --- | --- | --- |
| Subscription | An authenticated route reads owner-filtered events and summaries. The browser renders them and reconnects. | Discard the subscription. Recheck current access on reconnect and during delivery. A stale client cannot renew a claim, approve by replay, or decide that a turn failed. |
| Logical job | The app uses `src/job_store.py` for the job, attempt, events and artifacts. Bind each operation to its current claim and narrowed grant. | Explicit cancellation fences the attempt atomically. Recover only released or expired claims. A new claim fences every old writer. On `ClaimLost`, stop dispatch and signal physical cancellation. Ignore late results for publication. |
| Physical execution | The supervisor owns the slot, process, private pipes, temporary files and resource reservations. A model connection also has a physical lifetime. | End or reap the lost process, settle the work and reclaim capacity. Replacement capacity says nothing about whether the action happened. |

**Dependency on [#261](https://github.com/Lodactio/odysseus-theseus/issues/261).** Before connecting any durable operation, prove with two processes that only the current claim can publish a result and that a consumed delegated ticket cannot be spent again. Restart the app during inference and after completion. Replay completed group results from SQLite. Report interrupted inference as interrupted or failed once recoverable. Never infer continued execution from a job row. A thread or process restart cannot restore a model connection.

Record external intent before dispatch and the outcome afterward. For an uncertain once-only effect, preserve `outcome_unknown`, stop and require user resolution. Only a declared repeatable operation may reuse its original key under current authority and its recovery policy. Test the crash between effect and receipt with a counted local sink. A lost reply must leave the once-only count at one across restart. A successful late reply is evidence for reconciliation only.

**Dependency on [#278](https://github.com/Lodactio/odysseus-theseus/issues/284#issuecomment-8121221409).** The app checks the current owner, session, revocation, expiry, exact action and required approval before dispatch and on recovery. Keep approvals bound to owner, session, approval ID and exact action. Fail closed on missing state. Test revocation while queued, changed action, replay and expired authority. No restart grants approval. Permission semantics, operator sign-in and policy stay with #278. Give the supervisor only a server-derived accounting identity and operation data. Keep authorization decisions, credentials and database access out of compute workers. Recheck the grant before opening artifacts or publishing output.

## Proposed work and acceptance

### 1. Make each slot responsible for what it has taken

In `src/worker_supervisor.py`, the assignments in `_slot` happen after the called methods return. Test the following changes in `tests/test_worker_supervisor.py` using barriers, controlled failures and real child identities. Avoid timing-dependent sleeps.

| Failure window | Proposed change | Observable check |
| --- | --- | --- |
| A fresh process starts in `_do`, then `_finish` raises before `_slot` receives the handle. | Give the slot custody at launch, before assignment or readiness. In cleanup, end any process still owned. Separate completion of the future from fallible diagnostics. | Inject before and after setting `ended`. The future settles once, files close, the original PID exits and the next request has exactly one worker. |
| `_next` removes work before `_add_slots` raises. | Keep work queued until slot expansion succeeds or register the selected work under the lock before any fallible step. Protect cleanup even if replacement also fails. | Force expansion failure. Every accepted item completes or receives a typed error. No place, file, byte or busy slot remains stranded. |
| A slot fails with work already waiting. | Preserve the replacement path in `_slot` and explicitly fail queued work if no slot can serve it. | Hold A, enqueue B, break A's slot, then release it. B completes once without a third submission. Repeat with replacement disabled and assert prompt refusal. |
| Two cold slots enter `_launch` together. | Preserve one long-lived starter thread for Linux parent-death handling. Keep registration and shutdown coordinated. | Synchronize before submission, outside the lock. Verify distinct children with one starter, correct request mapping, then shutdown during startup and verify no orphan. |

Existing tests cover later submissions after slot failure and failure when no replacement can start. They do not establish successful replacement under backlog. Re-run cancellation, late answers, process cleanup and the `changes=True` unknown-outcome cases with each change.

### 2. Share admission and disk fairly

Today `routes/gallery/gallery_routes.py` checks the image privilege, then `src/worker_request.py:answer` reserves before reading the body. Sharpening is a request-scoped call with `changes=False`. Its disconnect cleanup is appropriate for that call. Do not transfer its disconnect policy to group jobs.

`Supervisor.reserve` counts open places and bytes globally. Unknown lengths reserve the maximum input. Results can exceed the total by one result per running process under `_room_for_results`. The stall timer resets with progress, so a trickle can retain a place throughout upload or delivery. Rotating only the ready queue misses both cases.

- Extend reservation with a trusted stable account key. Multiple sessions share it. Under the same lock check both global and account places and bytes before reading. Preserve immediate overload refusal. Charge until cleanup after delivery, including disconnects. Reserve output headroom before execution and prevent input admission from consuming the last headroom needed for progress.
- Start with configurable account ceilings under the global bounds and round-robin among eligible accounts within a scheduling class. Age waiting work per ADR 0004. Keep admission separate from dispatch. Reserve capacity for a second account where feasible. With one place, bound hold time and guarantee a turn only for accepted waiting work. Document that rejected clients must retry.
- Add an operator-controlled total transfer budget alongside the stall guard, measured on a monotonic clock separately for upload and delivery. Agree on single-account utilization versus reserved capacity and slow-link behavior before choosing defaults. Keep controls with existing worker settings. Multiple app servers would need shared admission accounting first.
- Exercise two authenticated accounts through real sockets in `tests/test_image_worker_live.py`. Have A use multiple sessions, unknown lengths, trickle uploads and slow readers. Demonstrate B makes progress with available capacity. Verify refusal before body consumption, bounded result bytes, cancellation and return to zero after timeout. Repeat with one place and with lowered settings while work is outstanding.

### 3. Bound memory before decoding

An upload limit cannot predict decoded memory. In `src/compute_worker.py:sharpen_image`, request decoding, RGB conversion, the filter and encoding can retain several buffers. Measure peak resident memory by dimensions, format and concurrency in disposable environments. Include interpreter overhead, app headroom and simultaneous result transfers. Existing `_oom_kills` counters can reflect other processes. A counter increase alone cannot attribute a kill to this worker.

Propose an operation-specific dimension and allocation check inside the worker before conversion, plus aggregate admission based on measured host or container capacity and operator overrides. Acquire all required execution resources together. Defer expansion where a required bound cannot be enforced. Compare the following mechanisms before choosing one.

| Platform | Candidate and prerequisite | Failure to exercise |
| --- | --- | --- |
| Linux | A delegated [cgroup v2 memory controller](https://docs.kernel.org/admin-guide/cgroup-v2.html#memory) for the child tree, with a verified limit before work starts. Keep the app outside it. | Read-only delegation, a tighter enclosing container, and a worker-local OOM. Check local events and app responsiveness. |
| Windows | Extend the existing `_WindowsJob` using [job memory limits](https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-jobobject_extended_limit_information). Verify assignment before dispatch, including portable launches. | Nested job restrictions and allocation failure. Check child cleanup and successful subsequent sharpening. |
| macOS | Measure on a real Mac. Treat input checks and sampling as mitigations until an enforceable mechanism is demonstrated. | Rapid allocation between samples and unsupported limits. Report the missing capability explicitly. |

Run bounded stress fixtures with large decoded dimensions, concurrent workers, malformed input and an unrelated memory event. Confirm the app survives, the affected worker is retired, other accounts keep service, and uncertain effects stay unknown. Compare observed peaks against the configured envelope. Platform enforcement and safe defaults remain unmeasured here.

### 4. Keep platform and shutdown evidence separate

On 2026-12-27, [the macOS job on PR #280](https://github.com/Lodactio/odysseus-theseus/actions/runs/52116315871/job/161150629309) passed on `macos-15` (run head `d16f5ab8`). GitHub reports success for dependency installation and the worker and sharpening test step. The macOS workflow block and supervisor match the reviewed baseline, while the live test differs in sign-in handling. This answers the historical question about a passing run. When updating ADR 0004, append this dated evidence to the original merge history. The campaign candidate still needs its own verification.

For future worker changes, check the exact head in [Worker processes](../../../.github/workflows/worker-processes.yml). A docs-only change may skip the path filter. Use workflow dispatch on the intended branch if needed. Capture the run URL, SHA, runner, Python version, results for supervisor, bad-input and live image tests, and the skip comparison. If runner capacity fails, record that separately and repeat the workflow commands on a real Mac. Verify PID-based counting excludes the inspection process. Preserve Linux, Windows portable and Docker coverage.

Track plain Uvicorn shutdown independently of worker expansion. Compare an unread ordinary response and an unread sharpening response under plain Uvicorn, the `app.py` entrypoint with its graceful shutdown timeout, and `launcher.py`. Send SIGTERM on POSIX, measure exit and check for surviving children and files. Repeat with an explicit Uvicorn graceful timeout as a control. Establish the supported launch policy before changing defaults. A server-wide shutdown delay alone cannot identify a supervisor failure.

**Decision gate.** Obtain separate implementation approval before step 1. Steps 2 and 3 depend on reliable cleanup. Complete both and repeat platform verification before widening image work. The shutdown investigation can run independently. No change to the single-app deployment lock, authorization policy or worker placement follows from this research.

## Reconciliation update — 2026-12-29

The original `2026-12-27` static review above is preserved intact (passed static review on [#219 comment `8135135825`](https://github.com/Lodactio/odysseus-theseus/issues/219#issuecomment-8135135825)) and records the baseline at `dev-exec` `29c3672a`. Since then:

- **`dev-exec` synced with `dev` `b2f40741` (merge commit `b134bccd`).** This incorporates [PR #296](https://github.com/Lodactio/odysseus-theseus/pull/296) (head `67e34820`, Slice 3 recovery correction on top of Slices 1–2, which adds the cross-process per-owner guard in `core/account_lifecycle.py`, fences group, generic job, and research recovery reads against account deletion, and removes the stale strict `xfail` on `test_snapshot_admitted_before_delete_finishes_acquisition_before_delete` in `tests/test_group_restart.py`) and [PR #292](https://github.com/Lodactio/odysseus-theseus/pull/292) (tip `c6900866`, merge `dcf48220`, worktree-local CodeGraph setup in `docs/theseus/agent-setup.md` and KASE campaign/rubric updates).
- **Platform CI status.** PR `#296` (`67e34820`) is reported as passing `macOS` in GitHub Actions (not re-queried directly from this offline reconciliation session). The combined `dev-exec` candidate containing Slices 4 and 5 still requires its own exact-head CI and `macOS` verification.
- **`#256` Slice 4 scope clarification.** Per [#256 comment `8135156288`](https://github.com/Lodactio/odysseus-theseus/issues/256#issuecomment-8135156288), generic owner-scoped `JobStore` work plus live approval counts proceeds in Slice 4; the legacy Cookbook fleet remains a separate residual.
- **`#278` boundary and tracked residual.** Authorization semantics and operator sign-in remain bounded to [#278](https://github.com/Lodactio/odysseus-theseus/issues/284#issuecomment-8121221409). `tests/ci-skips.json` tracks the residual `tests.test_research_job_access::test_recreated_account_cannot_read_unstamped_research_job` under `"Research jobs do not yet bind the originating account generation (tracked in #278/#290)"`.
- **Standing unchanged.** `#219` remains research and planning only. No new worker implementation, settings, or resource limits are authorized or included here.
- **Subsequent `dev-exec` sync.** `dev-exec` subsequently synced `dev` `46dd6a37` ([PR #302](https://github.com/Lodactio/odysseus-theseus/pull/302), `#301` fix; merge commit `fdf45bc7`) and `dev` `529db979` ([PR #303](https://github.com/Lodactio/odysseus-theseus/pull/303), reconciling `#278` and `#291`; merge commit `1f896b77`). Slices 4 (`#256`, including `AUTH_ENABLED=false` local-operator `owner_created: null` parity) and 5 (`#219`) are tracked on `dev-exec` in draft [PR #299](https://github.com/Lodactio/odysseus-theseus/pull/299) and are not merged on `dev`; `#219` remains research/planning only.

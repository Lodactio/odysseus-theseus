# 0004: Execution contract: tasks, jobs, attempts and workers

- **Status:** Accepted for implementation, 2026-12-24, for steps 1 to 3 of the order of work below. Steps 4 to 8 follow this design but each needs its own go-ahead. Steps 1 and 3 are built: deep research runs on the job store. The first part of step 4 is built: the supervisor, with image sharpening as its first user (approved 2026-12-25).
- **Decided by:** the owner approved the proposal with clarifications: tasks separate from harness sessions, logical boundaries before process boundaries, scheduling of all shared resources, and claim numbers, scoped permissions and defined repeats as conditions for recovery.
- **Sources:** an investigation of `dev` at `375b798e` on 2026-12-24, which ran two copies of the app, killed and restarted it, and measured threads, processes and SQLite. Related research: [#65](https://github.com/Lodactio/odysseus-theseus/issues/65) and [#66](https://github.com/Lodactio/odysseus-theseus/issues/66).
- **Builds on:** [0001](0001-harness-contract.md) (harness sessions and close reasons), [0002](0002-transcript-and-handoff.md) (transcript and handoff).
- **Code:** `src/execution/caller.py`, `src/execution/errors.py`, `src/execution/job.py`, `src/job_store.py`, `src/llm_usage.py`, `src/research_jobs.py`, `src/execution/wire.py`, `src/execution/worker.py`, `src/worker_supervisor.py`, `src/worker_request.py`, `src/compute_worker.py`, and the `Execution*` tables in `core/database.py`; tests `tests/test_execution_contract.py`, `tests/test_job_store.py`, `tests/test_research_recovery.py`, `tests/test_research_restart_live.py`, `tests/test_worker_supervisor.py`, `tests/test_image_worker_live.py`.

## Context

Theseus has eleven kinds of background work: chat turns, deep research, research started from a chat, scheduled tasks, agent background commands, Cookbook downloads and servers, skill tests, image edits, outgoing webhooks, reminders and scheduled mail. Each has its own record, stop and recovery. Killing the app during deep research loses the research. Browser requests cancel running scheduled tasks. Nothing limits the total work sent to one model server.

`app.py` allows one app process for each data folder. The database is not the reason: eight processes wrote to one SQLite file without errors. The obstacles are live state in memory, and startup cleanup, which treated another running copy's work as left over from a crash.

Theseus is meant to be an environment in which tasks, information, harnesses and inference are managed independently. Context must be replaceable without losing the work.

## Decision

1. **Five responsibilities.** Task orchestration decides what needs to happen. Context assembly decides what information is needed. Harness execution carries it out (0001). Inference is the model that reasons. Artifact and state management keeps what persists. This record covers the first and the last.
2. **A task outlives its harness.** A *task* holds the objective, requirements, progress and artifacts. It has one or more *jobs*. Each try at a job is an *attempt*, with one runner. An attempt uses one or more *harness sessions*, each of which can be thrown away. A conversation is none of these: one chat can use many sessions, harnesses and models. The existing `ScheduledTask` is a schedule that starts tasks.
3. **Nothing may exist only in a harness session.** The transcript and artifacts are saved as the attempt goes. A handoff is saved before a planned release. After a crash, the next attempt rebuilds it from the saved transcript and the task record. Each attempt records the harness, provider and model it used.
4. **Calls and jobs.** A *call* is short and someone waits for it; it leaves no record. A *job* outlives its request, or can be watched, stopped or found after a restart; it always has a record. Live model text is not written to the job table.
5. **Logical boundaries come before process boundaries.** Harnesses, embedding, application services, inference, retrieval and compute tools each have one interface, whether they run in-process, in a subprocess, in a container or remotely. Requests and results are plain data, files travel as references, and no live object or database session crosses an interface. A placement must pass the same tests before it is offered. A kind may rule out a placement, because a thread cannot be killed and a remote worker can lose contact while it keeps working.
6. **One app process is a deployment choice.** The lock stays for now. No part of this contract may rely on it. Several app servers would also need shared approvals, sign-ins and live streams.
7. **Claims carry a rising number.** Each claim on a job gets a higher number than the last, and an expiry that its runner renews. Every write of progress, checkpoint, artifact, result or end state compares the number in the same statement, and a refused write tells the runner to stop. A file becomes an artifact only through such a write. Recovery touches only jobs whose claim has run out.
   - The number protects the job, not the clock. A claim that ran out but was not taken over, for example on a laptop that slept, can still be renewed.
   - Stop raises the number and ends the job in one statement. The runner's next write is refused, wherever it runs.
   - A finished file is put in place inside the transaction that ends the job, after the number was checked. A crash between the two repeats the finish.
   - A normal shutdown releases its claims, so the next start resumes at once. After a crash that takes at most the length of a claim.
   - Taking over a job counts as a recovery, and a checkpoint sets the count back to zero. At the limit the job ends with what it had, marked as incomplete.
8. **Permissions are scoped to an attempt.** A worker gets a `Grant`: the claim, the caller narrowed to what the job needs, and the artifacts it may read. The app checks each request against it. The grant is a ceiling and a snapshot, not the only check: each read compares the claim and the current owners again, and a resumed job checks its owner's access and looks its credentials up again. A job stores none. Workers do not open the main database, and receive no secrets beyond those the job needs. A service worker may own tables that nothing else writes.
9. **Repeats are defined.**
   - Starting: the same caller, kind and repeat key returns the existing job. The same key with different input is `invalid_request`.
   - Running: a job may run more than once, and one result is accepted.
   - Effects outside Theseus: the intent is saved before the action and the outcome after it. When the outcome is missing, a `repeatable` action is sent again with the same key. A `once_only` action ends as `outcome_unknown` and is not repeated without the user.
   - `recovery_action` in `src/execution/job.py` holds these rules. A kind that declares nothing is treated as once only and is reported, never repeated.
10. **Scheduling covers every shared resource.** That means GPU memory, RAM, CPU cores, heavy use of a disk, and concurrent requests to each model server or provider. Capacity is measured where the system reports it, and every figure can be changed in settings.
    - The classes are interactive, requested, background and bulk.
    - A job takes everything it needs at once. Bulk work gives way between small batches. Waiting work slowly moves up.
    - Only competition for a resource delays work, so ordinary requests never cancel jobs. This replaces the foreground rule in `src/interactive_gate.py`.
11. **One supervisor** starts, watches, restarts and stops every worker process, over private pipes. A compute worker takes one job at a time. A service worker, such as mail, stays up and handles many calls. Stopping is a request, then a grace period from settings, then a kill.
    - Messages are length-prefixed JSON with a size limit, checked on both sides. Both sides must have the same version. Files travel as names with a size and SHA-256, never in a message.
    - Work states whether it can change anything. When its worker is lost, work that cannot is `unavailable` and may be asked for again. Work that can is `outcome_unknown`, and nobody repeats it without the user.
    - `outcome_unknown` is not "did not happen". The effect may still take place after the caller was told, so the kind that made it must be able to find out later. An answer that arrives too late is not used, but its record says that it came.
    - The queue is limited by number and by size, and refuses at once when full. A place and its disk space are reserved before any input is read, and kept until the result was delivered.
    - Large data does not pass through the memory of the app. Input goes to a file piece by piece and is opened only by the worker, and the result is sent from a file. A single input and a single result have a size limit, and a transfer that stalls loses its place. `src/worker_request.py` does this for HTTP requests, and a new kind of work uses it instead of reading the body itself. Required by the owner on 2026-12-26.
    - The supervisor and its workers contain no approval code. Callers check permission at the operation first (decision 16).
12. **Shared error names** are the ten in `src/execution/errors.py`. An area puts its own names in `detail`. An error name a reader does not know is read as `outcome_unknown`.
13. **Boundary with context assembly.**
    - An attempt sends its task, job, caller, purpose, artifact references and target harness and model. Context assembly works out the token budget. A new target needs a new request.
    - It returns the context, a manifest of what was used and left out, and a flag for untrusted text. The attempt keeps a reference to the manifest, and the flag arms the existing tool gate. Context assembly never widens permission.
    - Context assembly reports how full and how stale a context is. This contract decides when to replace it: at the end of a phase, when too little room is left for the answer, when tool output is stale, on a change of model or harness, or when a provider's allowance runs out. Context assembly decides what the handoff contains.
    - Embedding and indexing are jobs. Assembly is a call, and any model call it makes counts under the attempt that asked.
    - For an external harness, context assembly supplies the starting brief and answers later lookups. It cannot see what that harness does with its own context.
14. **What the records hold.**
    - The task holds the lasting objective, requirements and progress. The job holds its own objective, extra requirements, input references, expected output, named prerequisites, and the options of its kind. A follow-up is a second job of the same task.
    - An input reference is a plain `{kind, id, version}`. The version may be empty; for an artifact it is the SHA-256 of its bytes. Repeat keys compare references as given. The attempt records the versions it really read.
    - The attempt records its runner, harness, provider and model, and the tokens the provider reported: input, output, cache reads and cache writes, plus the number of calls that reported none. It has room for one context manifest reference.
    - A result names the sources that could not be reached or read. A reader must not report partial coverage as "nothing found".
    - Progress events are numbered through all attempts, so that a reader can catch up.
15. **`src/execution/` imports no feature code, routes or database.** `Caller` does not replace `RequestAuthority`, which still decides what an agent request may do.
16. **Authority follows the operation, not the route taken to reach it.** Added by the owner on 2026-12-25. Chat, scheduled tasks, research, ephemeral workers and future harnesses meet the same check for the same operation.
    - The check is at the operation, for example in the mail interface. A scheduler, worker or harness adds no check of its own and cannot skip that one.
    - Scheduling or delegating work grants nothing. Approval is explicit.
    - A standing permission is a narrow capability of the task that a person can revoke. It is independent of the model, provider and harness. A material change to what was authorized ends it. An attempt's `Grant` is narrowed from it, never the other way round.
    - Creating or widening a permission takes verified, explicit authorization from an authorized person. Added by the owner on 2026-12-26. It does not depend on the frontend, transport, model, provider or harness: every interface uses the same permission service in the backend and the same enforcement.
    - Agents, workers, scheduled tasks and ordinary execution credentials cannot grant, widen, transfer or preserve their own authority, also not through a setting that decides where something goes.
    - A tool's description of itself is not an enforcement boundary.
    - Built for mail ([PR #175](https://github.com/Lodactio/odysseus-theseus/pull/175)) and for external tools and the settings that open a way out ([#177](https://github.com/Lodactio/odysseus-theseus/issues/177)). For external tools, `src/tool_permissions.py` holds what a person allows, denied by default, and `McpManager.call_tool` checks it again just before a call is sent ([#215](https://github.com/Lodactio/odysseus-theseus/issues/215)). A person decides on the server's page in Settings > Integrations (`routes/tool_permission_routes.py`). An administrator can also decide at a terminal, over the same routes, after signing in there (`scripts/odysseus-tool-permissions`). Task permissions are [#174](https://github.com/Lodactio/odysseus-theseus/issues/174) and need their own go-ahead.
    - Commands that a model writes never hold a person's authority. They run in the sandbox of `src/containment.py`, which hides the app's data and refuses its HTTP port. What still runs outside it is in [#181](https://github.com/Lodactio/odysseus-theseus/issues/181).
    - Privileged execution is anything an agent runs outside that sandbox. Added by the owner on 2026-12-25; it belongs to this shared authority and not to the shell tool. Sandboxed commands need no further approval. A privileged request shows the exact operation, arguments, purpose, working directory and requested permissions. An approval covers that one operation, and a material change needs a new one. When a required protection is not available, the command does not run.
    - Standing permissions for trusted recurring workflows and Cookbook presets come later, as the same record as the task permission of [#174](https://github.com/Lodactio/odysseus-theseus/issues/174).
    - The worker supervisor (number 11) holds no approval and no standing permission. The operation is checked before the supervisor is asked to run it.
    - Built: the approval for each command outside the sandbox, and refusing to run a sandboxed command or the agent's browser when a required protection is missing. With login off, blocking Theseus' own port is one of these, and a request counts as the person's only when it proves it (`src/local_operator.py`), not because it comes from this machine. Not built: standing permissions.

## What a worker process does and does not give

| Boundary | Given by | Status |
| --- | --- | --- |
| Whether this caller may do this | The check at the operation, in the app | Every caller, also for work done by a worker |
| A crash, a hang or a leak stays in one process | The worker process | Built for sharpening |
| Large input and output do not fill the memory of the app | `src/worker_request.py` | Built for sharpening. Eight uploads of 101 MB at once raised it by 6 MB, and by 874 MB before |
| A limit on disk space | Reserved uploads, and a limit for each result | Built. Results can go over the total by the largest result for each process, and no work starts until they were delivered |
| A fair share of the queue for each account | Nothing | **Not provided.** One account can fill the queue, also by sending or reading very slowly |
| Limits on memory, processor and graphics card | Nothing | **Not provided.** A worker can use up the computer's memory. Step 6 schedules work, and a hard limit needs a container or an operating system limit |
| Protection from code that is not trusted | Nothing | **Not provided.** A worker has the file and network access of the Theseus account. Its environment holds none of the app's secrets, but it could read them from disk |

Taking a grant back stops the next read. It cannot take back what a worker has already received.

What each thing outlives, as the owner put it on 2026-12-25. This is the aim of the design; only the job and worker rows are built:

| Thing | Survives |
| --- | --- |
| Conversation | A change of agent or harness |
| Task | The failure of one of its jobs |
| Job | The failure of one of its attempts |
| Attempt | Separate inference requests, where the harness supports it |
| Worker | The end of one operation |
| Information | All of the above |

## Order of work

Step 4 is built in parts, in this order: the supervisor with sharpening; service workers and grants; the mail process (step 5); then the remaining local image tools. The owner chose this order on 2026-12-25. Each part needs its own go-ahead.

| Step | What it does | Done when |
| --- | --- | --- |
| 1 | This record and the shared types | The types have tests, and no behavior changes |
| 2 | Permanent responsiveness tests | They fail when a known freeze is put back |
| 2a | Priority instead of foreground cancellation | Opening the calendar leaves a scheduled task running, and a chat reply still goes ahead of it at the model |
| 3 | Task, job and attempt store, with deep research as first user | Killed research resumes from its last finished round, and a late write from an old claim is refused |
| 4 | Worker supervisor, grants and local image tools | Killing the worker gives a clear error, and chat keeps answering |
| 5 | Mail server process | The mail plan's own checks pass |
| 6 | Resource scheduling | A chat reply waits for one batch at most during a large embedding backfill |
| 7 | Remaining kinds, one at a time | The old record for each is gone |
| 8 | Harness runs as jobs, external first, then native | One harness starts a task and another finishes it from its artifacts alone |

Finished jobs, their events and repeat keys are kept for `job_history_retention_days`. A job shown in a chat stays as long as the chat. Deleting a report deletes its jobs, and deleting an incognito chat deletes the jobs it started.

## Alternatives considered

- **Move every feature into worker processes now.** Rejected: most freezes came from waiting, which async calls and threads fix. A process is worth its cost for crashes, memory, a real stop, and code that never releases Python.
- **Use an external queue such as Celery with Redis.** Rejected for now: it adds a service to a single-machine install and still needs the rules above. The interface does not prevent it later.
- **Treat a job as a harness session.** Rejected: the work would be lost with its context.
- **Rely on claim expiry alone.** Rejected: a paused worker can wake after its claim expired and overwrite its replacement.
- **Keep cancelling background work when the user is active.** Rejected: it stops work that competes for nothing.

## Consequences

- Mail step 3 imports `Caller` and the shared error names instead of defining its own.
- Every new kind of background work declares a `JobKind` rather than adding another mechanism.
- Claim numbers protect only what Theseus saves. They cannot recall a request a late worker already sent; decision 9 covers that.
- A grant is checked by the app. It does not confine a subprocess that shares the app's system account, so untrusted code needs a container or a separate account.
- Theseus can hold back its own work, not other programs that use the same KoboldCpp or ComfyUI server.

## Not verified

There is no prototype of worker grants or the scheduler. The store was tested on SQLite with threads of one process and by killing and restarting the app, not with two app processes at once and not on PostgreSQL. GPU memory contention, local speech, crashes in native libraries and slow or network disks were not tested.

The supervisor is tested on Linux and Windows. When it was merged, macOS had no complete passing run: in one run on 26 December, 87 tests passed and 6 failed because of a counting mistake in a test, which was then fixed, and GitHub had no free Mac to repeat it (issue #219). `.github/workflows/worker-processes.yml` also builds the Docker image and the portable Windows app and sharpens pictures on both. A real lack of memory was tried once in a container with 400 MB. On macOS a worker ends when its pipe closes, and one that is stuck ends at the next start of Theseus. A program that the work starts in a session of its own survives if the worker crashes; no current operation starts one.

## Deferred

- The shape of a job's resource declaration, and how capacity is measured (step 6).
- Remote workers: transport, credentials and clock differences.
- Several app servers for one data folder.
- Scheduled research still runs inside the task scheduler and is lost with it (step 7).
- Usage numbers are recorded but not shown anywhere yet.

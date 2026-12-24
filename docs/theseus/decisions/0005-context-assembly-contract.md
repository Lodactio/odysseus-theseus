# 0005: Context assembly contract: requests, manifests and levels of detail

- **Status:** Accepted for implementation, 2026-12-24, for step 1 of the order of work below. Steps 2 to 8 follow this design but each needs its own go-ahead. Step 1 records what Theseus sends today and changes no answer.
- **Decided by:** the owner adopted the contract, chose to stop with an explanation when essential information does not fit, and asked for a short information and state contract before step 3.
- **Sources:** an investigation of `dev` at `3687bbaf` on 2026-12-24, the owner's design notes, and research issues [#64](https://github.com/Lodactio/odysseus-theseus/issues/64), [#65](https://github.com/Lodactio/odysseus-theseus/issues/65) and [#66](https://github.com/Lodactio/odysseus-theseus/issues/66).
- **Builds on:** [0004](0004-execution-contract.md), decision 13 (the boundary with execution), and [0003](0003-prompt-architecture.md) (ordering and rendering the final text).
- **Code:** `src/context/` (types, reading a sent request, working out a manifest, the recorder), `src/context_records.py` (storage and settings), `routes/context_record_routes.py`; tests `tests/test_context_records*.py`.

## Context

At least six paths build what a model sees: chat, the native agent, the compact agent, deep research, scheduled tasks and mail replies. Each has its own sources and limits, and trimming is called from eight places. Nothing recorded what was finally sent, and that hid real faults:

- The shared trimmer cuts the instructions and recalled information before old messages ([#133](https://github.com/Lodactio/odysseus-theseus/issues/133)).
- The "memories used" list is made before trimming, so it can name memories the model never saw ([#137](https://github.com/Lodactio/odysseus-theseus/issues/137)).
- The compact agent drops attached documents, notes and pages ([#132](https://github.com/Lodactio/odysseus-theseus/issues/132)).
- Unrelated documents can pass as relevant, and memory search filters by user too late ([#134](https://github.com/Lodactio/odysseus-theseus/issues/134), [#135](https://github.com/Lodactio/odysseus-theseus/issues/135)).

Software owns continuity. Inference does temporary work. A context is a working desk, not a warehouse.

## Decision

1. **One part decides what a model sees.** Every feature asks it the same way. It returns the context, a *manifest* of what was used and left out, and a flag for untrusted text. `src/prompts/` still orders and renders the text.
2. **A request names a purpose, a step, a caller and a target.** The purpose selects a policy. The step is a job from 0004; in a live chat it is the current message. A different model or harness needs a new request.
3. **Eligible before ranked.** Software decides from identity, permission, project and time whether an item may be used. That is never a score and never the model's choice. The filter is part of the search. Anything of unknown eligibility is left out.
4. **Every item has one reason and one level.**
   - Reasons: *required*, *dependency* (linked to a required item), *relevant* (found by search) and *background*. When space is short, background is reduced first and dependencies last. Required items are never dropped.
   - Levels: *pointer*, *summary*, *excerpt* and *full*. An item can move down and back up, because its original stays in its store.
5. **Three separate results.** *Fit*: complete, reduced or does not fit. *Coverage*: whether the intended sources were searched. *Sufficiency*: whether the prerequisites the step stated are there, and unknown when it stated none.
6. **When required items do not fit, the run stops** and names what is too large. A setting can choose shortening instead. (Step 2.)
7. **"Found nothing" and "could not look" are different answers.** A source reports searched, degraded, unavailable or unknown.
8. **The manifest describes the request that was sent.** It is made from the bytes handed to the network, after every cut and retry. An item counts as included only if its text is found in them.
9. **The manifest holds references, sizes and hashes, never private text.** An item reference is the `ItemRef` of [0006](0006-information-contract.md): a kind, an ID, a version and a part. The version is a SHA-256 of the content used and is compared only for equality. Where the code does not say why something was left out, the reason is *unknown*.
10. **An assembly trace says how it was decided:** steps, sources, methods, counts, timing and small model calls. It has its own, shorter retention.
11. **Full text is a separate choice,** off by default. It includes search queries, and secrets and image data are removed.
12. **Records belong to a user.** Every read names an owner. Deleting a chat or an account deletes its records, also when a request is still running.
13. **Recording never breaks or delays a reply.** The request path copies references to a queue. One background thread hashes, compares and saves. If it falls behind, records are dropped and the next one is marked incomplete.
14. **Provider counts keep their meaning.** Anthropic's `input_tokens` leaves cached tokens out, and OpenAI's `prompt_tokens` includes them, so each record says which it is. A server that reports nothing is recorded as not reported, never as zero.
15. **No limit that depends on a model is fixed in code.** (From step 2.)
16. **`src/context/` imports no feature code, routes or database.** Each feature supplies an adapter for its own data.

## What step 1 records

Three paths: plain chat, each round of the native agent, and each round of the compact agent. Scheduled tasks and follow-ups to background commands are recorded because they run the native agent.

| Recorded | Taken from |
| --- | --- |
| Size and hash of the body, and of each message and tool in it | The HTTP client, just before the request leaves |
| Messages that were cut or summarized, and by which step | The message list before and after each step |
| Memories and library passages, by ID, and other added context by its kind | Chat preparation, then checked against the sent text |
| Whether each source could be searched | The same place. Library and memory searches return nothing both when they find nothing and when they fail, so an empty result there is *unknown* |
| Status and token counts | The provider's answer, unchanged |

Records are in `data/context_records.db`, apart from the main database so that a busy agent run does not hold it up. `GET /api/context-records?session_id=…` and `GET /api/context-records/{id}` return the caller's own.

## Order of work

| Step | What it does | Done when |
| --- | --- | --- |
| 1 | Record what is sent | The manifest matches the request that was sent, and no answer changes |
| 2 | One budget and one trimmer for every path | Required items survive, and #132, #133 and #137 are tests that pass |
| 3 | Short information contract, then memory and documents as sources | #134 and #135 are tests that pass, and a fixed set of questions finds the right items at least as often |
| 4 | Notes, chats and mail as sources, and a summary tree for chats | A summary opens to its exact messages |
| 5 | Paging instead of compaction, for the native agent | An agent fixes eight separate bugs in one task without compacting |
| 6 | Handoffs and fresh contexts, deep research first | Research continues in a new context without repeating finished searches |
| 7 | Repository graph | It beats text search on past Theseus fixes, counting indexing cost |
| 8 | External harnesses | One finishes a task begun by the native one |

The inspector screen can follow step 1. The owner approves its design first.

## Alternatives considered

- **Record the messages each path builds.** Rejected: `llm_core` can trim and retry after the caller is done, so the record would be wrong when it matters most.
- **Have each trimmer report what it removed.** Rejected: eight call sites would each need to be right. Comparing the lists before and after covers them all, and the search in the sent bytes catches a cut that nobody reported.
- **Save the full text always.** Rejected: it would be a second copy of every private conversation.
- **Keep records in the main database.** Rejected: each request would add a write to the file that chat and mail also write to.

## Consequences

- Later steps can compare policies on real requests, and #132 to #137 are visible in the records before they are fixed.
- A new place that cuts messages on these paths should report a stage. Without one, the cut still appears, with reason *unknown*.
- Other users of the same records, such as the inspector, read them through the owner-scoped store, not the file.

## Not covered by step 1

- Small helper calls: chat titles, the summarizer's own call, writing a search query, message rewrites and the agent's repair calls. The trace counts the summarizer's and the search query's.
- Deep research, mail replies and external harnesses.
- Temporary chats. They are never recorded.
- Deleting one message leaves the records that mention it, without its text, until they expire. With full text saved, its text stays until then too.
- A library passage is identified by its file's path, so the file name is in the record. That ends when library files get IDs (0006, step 4).
- A hash of a very short message can be guessed by trying likely texts.
- Turns covered by an earlier summary are listed as left out only by the turn that summarized them. After that the chat offers the summary in their place.

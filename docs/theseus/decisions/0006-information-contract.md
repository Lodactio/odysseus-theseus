# 0006: Information contract: identity, versions, representations, eligibility, history and links

- **Status:** Accepted for implementation, 2026-12-24, for steps 1 to 3 of the order of work below. Later steps follow this design but each needs its own go-ahead. The shared types and permanent account IDs exist. Library upload folders are named by account ID. Memories are in the main database and are the first store to use the types.
- **Decided by:** the owner adopted the proposal, chose to move memories from `memory.json` into the main database, and then approved it in principle with refinements, which this record includes. The owner also chose permanent account IDs before the memory move.
- **Sources:** a reading of every store on `dev` on 2026-12-24, with probes of the file library, memory editing and search against Chroma 1.5.9 and the default embedding model. Related research: [#65](https://github.com/Lodactio/odysseus-theseus/issues/65) and [#66](https://github.com/Lodactio/odysseus-theseus/issues/66).
- **Builds on:** [0004](0004-execution-contract.md) (artifact references, claims, jobs, and the boundary with context assembly).
- **Code:** `src/information/ref.py`, `representation.py`, `access.py` and `change.py`; tests `tests/test_information_contract.py`. Account IDs: `core/auth.py` (`account_for_username`, `account_for_id`) and `request_account_id` in `src/auth_helpers.py`; tests `tests/test_account_ids.py`. Library folders: `src/library_folders.py`; tests `tests/test_library_folders.py`. Memories: `src/memory.py`, `src/memory_vector.py`, `src/index_state.py`, `core/memory_move.py`; tests `tests/test_memory_store.py`, `test_memory_index.py`, `test_memory_move.py`.

## Context

Memories, library files, notes, documents, chats, mail and research each have their own store. Most have an ID. Few can say whether an item changed since it was last read, and search indexes learn about edits only when the code making the edit remembers to tell them. Four problems follow:

- After a library file is edited, its old text can still be found ([#141](https://github.com/Lodactio/odysseus-theseus/issues/141)).
- When two library files share a passage, deleting one removes the passage for both ([#142](https://github.com/Lodactio/odysseus-theseus/issues/142)).
- Folders indexed by an agent get no owner, so a signed-in search does not find them ([#143](https://github.com/Lodactio/odysseus-theseus/issues/143)).
- A memory edited by the agent keeps its old text in the search index ([#144](https://github.com/Lodactio/odysseus-theseus/issues/144)).

Tidying memories also replaces them with nothing to bring back ([#135](https://github.com/Lodactio/odysseus-theseus/issues/135)). Context assembly and recovered jobs need to name what they used and ask later whether it still holds.

## Decision

1. **Each store owns its information.** This contract sets the terms in which stores answer. It does not merge them into one table. An index is made from a store, can be thrown away, and never changes it.

2. **Five things that are kept apart.**

    | | Says | Held in |
    | --- | --- | --- |
    | Information identity | Which item | `ItemRef.kind` and `ItemRef.id` |
    | Content identity | Which content | `ItemRef.version`, a SHA-256 of what a reader would see |
    | Revision identity | Which moment in its history | `ItemRef.revision`, where the store keeps history |
    | Location | Where it is now | The store only. Never in a reference |
    | Representation identity | Which embedding, caption or OCR text | `Representation.id` |

    - Equal content does not make two items one. Deleting, editing or unsharing one never touches the other, even when a computed vector is reused.
    - Content that goes from A to B and back to A has one version and three revisions. A check compares content. A reader that cares what happened in between compares the revision too.
    - An ID is never a path, position or title. A moved file keeps its ID when the store can tell it is the same one. When two files could be the match, they are treated as new.
    - A part, such as a passage, belongs to one version. Pins, use counts and read flags are not content.
    - An artifact keeps its `ArtifactRef`. As an item it has the kind `artifact`, the same ID, and its SHA-256 as version.

3. **The mail interface gives mail its identity.** Each message gets an ID of its own. The interface matches messages to it from the account, Message-ID, provider ID, folder position and content. A Message-ID can be missing, malformed or repeated, so it is evidence and never the ID. No other feature does this matching.

4. **A check has four answers.** `same`, `changed`, `gone` and `unavailable`.
    - `gone` covers deleted, in the trash and not allowed. The store does not say which, because that would reveal that the item exists.
    - `unavailable` means the store or index could not be reached. It is never reported as "found nothing".
    - `same` and `changed` always name the version found, and many references can be checked in one call.

5. **Representations.** An item can have many: text and image embeddings, OCR text, captions, transcripts, structured fields. Each names its source and version, the part it covers, a fingerprint of the exact input, and a fingerprint of how it was made (form, modality, producer, settings, layout).
    - It goes out of date for its source or for its configuration, and these are told apart. A new embedding model makes entries out of date though no document changed.
    - Only what changed is made again. A new portrait on a character card leaves the embedding of its description alone.
    - Vectors from different configurations are never compared and never share a collection. Two configurations can exist together while one replaces the other.
    - Contracts for other media exist from the start. Each is built when something needs it.

6. **Embedding is a shared capability.** A store says what to embed. It does not own an embedding pipeline.
    - A provider states its modalities, vector size, input limit and batch size. It does not need a chat model or an agent.
    - Sending text to an embedding service outside the machine needs a permission for that kind of information.
    - Computed vectors may be reused for equal input. Each entry keeps its own source, owner and deletion.
    - Indexing runs as jobs under 0004.

7. **One change log for the main database.** A row holds a rising number, the kind, the ID, the owner, and one of `content`, `access`, `location` or `deleted`. It holds no text. Triggers write it, so an edit made from any path is recorded.
    - An index catches up from the last number it handled, or compares everything when it cannot. That number only moves forward, and only under a valid claim (0004, decision 7).
    - Stores outside the main database are compared periodically.
    - A change of configuration is not a change to an item, so it is not in this log. An index compares its own configuration with the one wanted now.

8. **A late job cannot win.** 0004 compares the claim in the statement that writes. A vector database cannot do that: Chroma lets a late write replace a newer entry and bring back a deleted one. So:
    - The key of an entry includes its source, input and configuration. A late job writes a separate entry beside the newer one.
    - Every result is checked against its store before it is used, so an entry for old, deleted or unshared content is never shown.
    - A periodic comparison removes such entries.

9. **Eligibility comes before ranking.** An index stores the owner, project, origin and whether the text is untrusted, and filters on them inside the search.
    - Shares are not copied into an index. The search asks for "mine, or in the list shared with me now", so unsharing works at once.
    - With sign-in on, an item without an owner is hidden until it is assigned. With sign-in off, the one local user sees everything. A store may be stricter than this.
    - Messages from an incognito chat are never eligible outside that chat.
    - The project is empty, because Theseus has no projects yet.

10. **Owners are permanent account IDs.** Each account gets a UUID that a rename keeps and that is never used again. New stores record the ID and never the username. Existing stores keep usernames until their own step, and translate where they meet this contract.
    - A new account with an old name gets another ID, so it reaches nothing that belonged to the first.
    - `created` in the account record already marks which account of a name is meant. It is a time and not an ID, and accounts repaired together can share one.
    - Sign-in, passwords and sessions keep working by username. This is not a rewrite of sign-in.
    - If the account file is lost, new accounts do not match old IDs. An administrator needs a way to assign what is left.

11. **Four ways a statement gets a newer form.**

    | Kind | Meaning | The old text |
    | --- | --- | --- |
    | Revision | The text was edited | Kept in history |
    | Transition | The world changed | True until then |
    | Correction | It was recorded wrongly | Never true |
    | Observation | Someone learned it | Unaffected. Says who and when, not when it began |

    - A plain edit is a revision, which claims nothing about the world. Theseus does not guess which of the others it was.
    - A memory records when it was learned, when it was true from and until, and what replaced it. An unknown date stays unknown.
    - What a person or character knows or believes is recorded as theirs. It is not the state of the world, and neither is something a model said.
    - A model cannot overrule what a person said. It can record that something contradicts it. The software may let a newer extraction replace an older extracted memory.
    - Tidying replaces and never erases, so it can be undone. Deleting removes the text, its history and its representations. The log keeps only the ID.
    - Replaced memories and history are kept until deleted. Settings can limit their number and age.

12. **Five links between items,** any number for each item: `derived_from` (an input), `supports` and `contradicts` (evidence), `about` (only associated), and `replaces`. Each names the versions it was made with.
    - Each link says what a change to its source does: make it again, mark it for review, or nothing. An automatic summary is made again. A research report is marked for review and never destroyed.
    - A link written by a model is a claim and is marked as one. A model can only suggest `replaces`. A link is visible only to someone who may see both ends.
    - A graph index is a representation. This contract says what links mean and who may see them. Context assembly decides which to follow.

13. **Copied content follows its source.** What was made from an item is one of three things:

    | | Source edited | Source unshared from a reader | Source deleted |
    | --- | --- | --- | --- |
    | Representation or automatic summary | Made again | Not found or shown | Deleted |
    | Text a model wrote from it | Marked for review | Hidden from that reader everywhere, not only from contexts | Hidden from everyone but the source's owner, for whom it is marked historical |
    | Written or saved on purpose by a person | Kept | Kept | Kept |

    - Deleting an account deletes everything it owned, and applies the last column to what others made from it.
    - A chat keeps what was already quoted in it, as a received letter does. It is a record of what was said, and only its owner sees it.

14. **Boundary with execution (0004).**
    - An attempt records the version it was given when its input named none. Repeat keys compare references as they were given.
    - `changed` is an answer to a check and not an error name. A job that cannot go on because of it fails as `invalid_request` with `changed` in the detail.
    - A `Grant` will name items by kind and ID in execution step 4, always as whole items.
    - `Caller.user` and the owner of a job are usernames today. They need the account ID when their stores move to it.

15. **Boundary with context assembly.** Context assembly chooses, ranks and follows links. Stores decide what is eligible and current. A context manifest never holds an empty version.

16. **`src/information/` uses only the standard library.** It opens nothing on import. Whoever first imports it from `src/execution/` updates that package's import test and decision 14 of 0004.

## Order of work

| Step | What it does | Done when |
| --- | --- | --- |
| 1 | This record and the shared types | The types have tests, and no behavior changes |
| 2 | Permanent account IDs | A renamed account keeps its ID, a recreated one gets another, and nothing else changes |
| 2b | Library upload folders named by account ID, before step 3 by the owner's choice | No two accounts share a folder, and a rename moves no file |
| 3 | Memories in the main database with history; the change log starts; index entries follow decisions 5 and 8 | #135 is a passing test, an edit from any path reaches the index even after a crash, a late job cannot bring back old or deleted text, and a tidied memory can be brought back |
| 4 | A record with a real ID for each library file; passages belong to a file | After an edit only the new text is found, and deleting one file leaves the others whole |
| 5 | The shared embedding capability, when a second store needs it | Changing the model rebuilds beside the old index while search keeps working |
| 6 | Notes, chats and mail answer in these terms | Unsharing an item removes it from the next search |
| 7 | Links and history of state, as something needs them | A context can say what a saved finding came from |

The account deletion repair is separate work and waits for none of these.

Tests across the steps cover: equal content in two items and under two owners; renaming, deleting and recreating an account; moved files and messages; A to B to A; several representations of one item; a change to one part; a change of model or settings; interrupted and competing jobs; deletion and unsharing while an index is behind; several sources for one item; past and current kept apart; corrections kept apart from transitions; and an unreachable store or index kept apart from an empty result.

## Alternatives considered

- **Leave memories in `memory.json`.** Rejected by the owner's choice. The file is rewritten whole on each save, so history would make every save slower, and a trigger cannot watch it.
- **Move memories first and add account IDs later.** Rejected by the owner's choice: owners in the same tables and index entries would be rewritten twice, and rename and delete code written twice.
- **Give every store account IDs at once.** Rejected: about 200 files mention an owner. Each store changes in its own step.
- **Move everything into one items table.** Rejected: it would rewrite every feature before any of them improved.
- **Number versions instead of hashing.** Rejected: every writer would have to remember to raise the number, which is how the indexes went stale. A revision covers history.
- **Tell indexes about edits from the code that makes them.** Rejected: that is today's design, and #144 is a path that forgot.
- **Copy shares into the index.** Rejected: unsharing would wait for an index update.
- **Key an entry by its item alone.** Rejected: a late job could then overwrite newer work in the vector database.
- **Add a graph database.** Rejected for now: one table of links covers the uses known today.

## Consequences

- Step 3 keeps the old `memory.json` as a backup and changes every reader and writer of it, including the separate memory server process.
- Search indexes are rebuilt once in steps 3 and 4, because their entries gain fields and new keys.
- `src/embedding_lanes.py` names a collection after its lane and empties it when the model changes. Two configurations of one lane cannot exist together until step 5 names collections by configuration.
- The saved embedding endpoint receives the text of memories and library files, with no permission for each kind. Step 5 adds one.
- Mail summaries, tags and threads are keyed by Message-ID today, and messages without one get a made-up ID from their folder and number. The mail interface owns moving them to its own ID.
- Context assembly and execution can share one reference type. The context recorder defined it separately and should import this one.

## Measured

On 2026-12-24, with a real Chroma 1.5.9 server, the default all-MiniLM-L6-v2 model and four CPU cores, on 4,000 made-up texts of about 130 characters:

| | Result |
| --- | --- |
| Embedding | 597 texts a second |
| Writing entries in batches of 200 | 1,398 a second |
| Updating one entry, without embedding | 14.7 ms |
| Disk | About 3.4 KiB an entry |
| Search, no filter, median | 3.9 ms |
| Search limited to one owner of 20, median | 7.8 ms |
| Search limited to one owner or 50 shared items, median | 9.3 ms |

All three searches found the same ten results as an exact comparison. #141, #142 and #144 happen on the real server too, and limiting the search to the owner finds the memory that #135 misses. These are starting points for later comparison, not limits.

The memory store of step 3, measured the same way on the same day, with 4,000 memories of about 130 characters among 20 accounts:

| | Result |
| --- | --- |
| Embedding | 603 texts a second |
| Building the index, besides embedding | 1,529 entries a second, in batches of 100 |
| An edit reaching the index, with embedding, median | 29 ms, plus 1.4 ms for the edit itself |
| Search limited to one account with 200 memories, ten results, median | 28.6 ms, of which 5.3 ms embed the query |
| Search among all 4,000, ten results, median | 13.0 ms, embedding included |
| Exact comparison of 200 or 4,000 entries, when the index left something out | 24 ms or 383 ms |
| Change log | About 7 µs for each row written (59 ms instead of 32 ms for 4,000 rows) |
| Full comparison when nothing changed | 0.31 seconds |

All of 40 searches found the same ten results as an exact comparison. Chroma's own search is approximate, though. Among many nearly equal short texts of other accounts, it sometimes returned none of an account's own entries, filter or not, and reported no error. A search therefore asks for all entries of an account with up to 200 memories, checks each result against the store, and compares exactly when something is missing. That makes the filtered search slower than the 7.8 ms above. Step 4 needs the same for library passages.

## Not verified

- Other vector databases, image embeddings, and libraries much larger than 4,000 entries.
- The cost of triggers and of a full comparison on PostgreSQL.
- How often real mail has missing or repeated Message-IDs.

## Deferred

- The table layouts, which the steps decide.
- Default limits for history, which will be settings.
- Full reconstruction of past state, and what each character witnessed, was told or believes. Decisions 11 and 12 leave room for them.

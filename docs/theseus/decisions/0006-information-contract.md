# 0006: Information contract: references, versions, eligibility, current and past, links

- **Status:** Accepted for implementation, 2026-12-24, for steps 1 and 2 of the order of work below. Steps 3 to 5 follow this design but each needs its own go-ahead. Only the shared types exist; nothing uses them yet.
- **Decided by:** the owner adopted the proposal and chose to move memories from `memory.json` into the main database.
- **Sources:** a reading of every store on `dev` on 2026-12-24, with probes of the file library and of memory editing. Related research: [#65](https://github.com/Lodactio/odysseus-theseus/issues/65) and [#66](https://github.com/Lodactio/odysseus-theseus/issues/66).
- **Builds on:** [0004](0004-execution-contract.md) (artifact references, claims, jobs, and the boundary with context assembly).
- **Code:** `src/information/ref.py`, `src/information/access.py`; tests `tests/test_information_contract.py`.

## Context

Memories, library files, notes, documents, chats, mail and research each have their own store. Most have an ID. Few can say whether an item changed since it was last read, and search indexes learn about edits only when the code making the edit remembers to tell them. Four problems follow:

- After a library file is edited, its old text can still be found ([#141](https://github.com/Lodactio/odysseus-theseus/issues/141)).
- When two library files share a passage, deleting one removes the passage for both ([#142](https://github.com/Lodactio/odysseus-theseus/issues/142)).
- Folders indexed by an agent get no owner, so a signed-in search does not find them ([#143](https://github.com/Lodactio/odysseus-theseus/issues/143)).
- A memory edited by the agent keeps its old text in the search index ([#144](https://github.com/Lodactio/odysseus-theseus/issues/144)).

Tidying memories also replaces them with nothing to bring back ([#135](https://github.com/Lodactio/odysseus-theseus/issues/135)). Context assembly and recovered jobs need to name what they used and ask later whether it still holds.

## Decision

1. **Each store keeps its own data.** This contract sets the terms in which stores answer. It does not merge them into one table.
2. **One reference.** `ItemRef` holds a kind, an ID, a version and a part. It holds no text, title or owner, so it can be logged and passed to a worker. The ID is the store's own, never a path that can move, a position or a title.
    - Mail is an account and a Message-ID. A repository file is a repository and a path.
    - An artifact keeps its `ArtifactRef`. As an item it has the kind `artifact`, the same ID, and its SHA-256 as version.
3. **A version is a hash of what a reader would see.** `content_version` gives it. Versions are compared only for equality. Pins, use counts and read flags do not count as content. An empty version means "whatever is current". A part, such as a passage, belongs to one version.
4. **A check has four answers.** `same`, `changed`, `gone` and `unavailable`.
    - `gone` covers deleted, in the trash and not allowed. The store does not say which, because that would reveal that the item exists.
    - `unavailable` means the store could not be reached. It is never reported as "found nothing".
    - `same` and `changed` always name the version found, and many references can be checked in one call.
5. **One change log for the main database.** A row holds a rising number, the kind, the ID, the owner, and whether content, access or existence changed. It holds no text. Triggers write it, so an edit made from any path is recorded.
    - An index stores the log number and version beside each entry, because hashes have no order. It catches up from the last number it handled, or compares everything when it cannot.
    - The last handled number only moves forward, and only under a valid claim (0004, decision 7).
    - Stores outside the main database are compared periodically.
6. **Copies follow their source.** An index entry or automatic summary changes or disappears with it. Text a model saved from a source, such as a handoff note, stays stored, but does not enter a new context by itself once the source is deleted or no longer shared. Something a person saved stays.
7. **Eligibility comes before ranking.** An index stores the owner, project, origin and whether the text is untrusted, and filters on them.
    - Shares are not copied into an index. The search asks for "mine, or in the list shared with me now", so unsharing works at once.
    - With sign-in on, an item without an owner is hidden until it is assigned. With sign-in off, the one local user sees everything. A store may be stricter than this.
    - Messages from an incognito chat are never eligible outside that chat.
    - The project is empty, because Theseus has no projects yet.
    - A username is the only identity today, so each new table with an owner joins the rename and delete code.
8. **Memories have a past.** A memory records when it was learned, when it was true from and until, and what replaced it. An unknown date stays unknown and is never guessed.
    - A correction updates the memory and puts the old text in its history. A change in the world replaces the memory.
    - A model cannot overrule what a person said. It can record that something contradicts it. The software may let a newer extraction replace an older extracted memory.
    - Tidying replaces and never erases, so it can be undone.
    - Deleting removes the text, its history and its index entries. The log keeps only the ID.
    - Replaced memories and history are kept until deleted. Settings can limit their number and age.
9. **Five links between items:** `derived_from`, `replaces`, `about`, `supports` and `contradicts`. A link written by a model is a claim and is marked as one. A model can only suggest `replaces`. A link is visible only to someone who may see both ends. Links that are columns today stay columns.
10. **Boundary with execution (0004).**
    - An attempt records the version it was given when its input named none. Repeat keys compare references as they were given.
    - `changed` is an answer to a check and not an error name. A job that cannot go on because of it fails as `invalid_request` with `changed` in the detail.
    - A `Grant` will name items by kind and ID in execution step 4, always as whole items.
11. **Boundary with context assembly.** Context assembly chooses and ranks. Stores decide what is eligible and current. A context manifest never holds an empty version.
12. **`src/information/` uses only the standard library.** It opens nothing on import. Whoever first imports it from `src/execution/` updates that package's import test and decision 14 of 0004.

## Order of work

| Step | What it does | Done when |
| --- | --- | --- |
| 1 | This record and the shared types | The types have tests, and no behavior changes |
| 2 | Memories in the main database with history; the change log starts; index entries gain owner and version | #135 is a passing test, an edit from any path reaches the index even after a crash, and a tidied memory can be brought back |
| 3 | A record with a real ID for each library file | After an edit only the new text is found, and deleting one file leaves the others whole |
| 4 | Notes, chats and mail answer in these terms | Unsharing an item removes it from the next search |
| 5 | A links table | A context can say what a saved finding came from |

Later work that this design allows for: a full history of project state, search that follows links, a research library, what a character knows, and a permanent account ID.

## Alternatives considered

- **Leave memories in `memory.json`.** Rejected by the owner's choice. The file is rewritten whole on each save, so history would make every save slower, and a trigger cannot watch it.
- **Move everything into one items table.** Rejected: it would rewrite every feature before any of them improved.
- **Number versions instead of hashing.** Rejected: every writer would have to remember to raise the number, which is how the indexes went stale.
- **Tell indexes about edits from the code that makes them.** Rejected: that is today's design, and #144 is a path that forgot.
- **Copy shares into the index.** Rejected: unsharing would wait for an index update.
- **Add a graph database.** Rejected for now: one table of links covers the uses known today.

## Consequences

- Step 2 keeps the old `memory.json` as a backup and changes every reader and writer of it, including the separate memory server process.
- Search indexes are rebuilt once in steps 2 and 3, because their entries gain fields.
- Context assembly and execution can share one reference type. The context recorder defined the same fields separately and should import this one.

## Not verified

- The probes used the repository's stand-in for the vector database, not a real server.
- The cost of triggers and of a full comparison on a large library was not measured.

## Deferred

- The table layouts, which steps 2, 3 and 5 decide.
- Default limits for history, which will be settings.
- Whether a character witnessed something, which can later be another link.

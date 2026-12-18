# Conversation continuity across edits, retries and forks

**2026-12-17 · Comparative research only.** Static source review. The checks below are proposals, not executed tests. A change to shared semantics belongs in [decisions](../decisions/) first. Each external root has an AGPL v3 license text in `LICENSE`. This report describes behavior without importing code.

| Source at review | Path convention below |
| --- | --- |
| [Theseus](https://github.com/Lodactio/odysseus-theseus/tree/ed0bce8e3540c901faa444c36a05004cc5de9580) | Repository root |
| [The Lazy Inn](https://github.com/thelazyinn/thelazyinn/tree/1714a906e8de536ae82fb5e5c42f2c7ccb3197f7/packages/core/src) | Relative to `packages/core/src/` |
| [Marinara Engine](https://github.com/Pasta-Devs/Marinara-Engine/tree/743be3a04298f1286cf2120dda72fd12ec5badc5/packages/server/src) | Relative to `packages/server/src/` |
| [Molfar.Vertep](https://github.com/MolfarWav/Molfar.Vertep/tree/cb177d65df5a4760213d84b676a162b982be6a6d) | Host. Its store points to a separate app at `src/apps/store.ts:106` |
| [Molfar.Vertep-Roleplay](https://github.com/MolfarWav/Molfar.Vertep-Roleplay/tree/f58e0e447337df8771f30b2c71f3b4e5b25c73e2) | App root. Independent checkout, no claim that every host installs this revision |

## What happens to the next turn?

Suppose the assistant says the bridge collapsed. The user regenerates and gets “the bridge held”, then picks the first reply and forks. The fork should have an unambiguous answer to “Can we cross?” even if a different harness opens it. A **swipe** selects an alternative for one message. A **branch** also determines which subsequent messages and derived facts belong to that choice.

| System | What selecting an alternative changes | What happens to derived state |
| --- | --- | --- |
| Theseus native chat | Live navigation changes displayed text and saves an index against the latest assistant message. The fork copies stored content. | Selection alone gives the fork no guarantee of matching text. |
| The Lazy Inn | A sibling node opens its own remembered continuation. | Add-ons can resolve state from the selected ancestry. An in-place edit can still leave old snapshots attached. |
| Marinara | The active choice supplies the message's content and extra data. A separate branch can copy a prefix into a new chat. | Local memory chunks expire from a cutoff. Advanced memory and game snapshots have separate handling. |
| Vertep Roleplay | The engine swaps text and per-choice metadata within a message. A fork copies a prefix. | The World plugin can unwind recent updates, with explicit limits on what counts as a change. |

## C1. Theseus already has two different meanings for selected text

1. **Regenerate.** The live client saves the original answer as a variant, requests truncation before the user message by database ID when available, removes the rendered suffix and stages the variants for the replacement. Once the answer arrives it posts variants and index to the latest assistant message (`static/js/chat.js:7640-7676,7702-7723`). This is a destructive suffix replacement with a separate presentation history. The original tool transcript is outside the saved original's raw text, HTML and label.
2. **Select.** Live navigation changes the DOM and posts only the index (`static/js/chat.js:7802-7823`). The receiver merges metadata into the most recent assistant in memory and the database, with no target message ID or content replacement (`routes/history/history_routes.py:680-724`). The restored renderer's own switch handler updates the display locally (`static/js/chatRenderer.js:3888-3903`). A late write can therefore address a newer reply. Neither path establishes that the displayed choice is authoritative.
3. **Edit and fork.** Direct edit does write content by message ID and sets the edited flag (`routes/history/history_routes.py:582-614`). Fork hydrates history, creates a new session with RAG disabled and copies each selected row's content plus a shallow metadata copy (`routes/history/history_routes.py:825-883`). The existing test protects original IDs (`tests/test_fork_session_metadata.py:59` onward). A copied variant index and copied content can describe different answers. This is a source-level inconsistency risk. Whether a particular renderer or provider masks it needs a round trip.
4. **Truncate failure.** The manager deletes the suffix, commits and slices memory, returning false on exception (`core/session_manager.py:362-402`). The route then calls training-trace cleanup and returns the boolean inside a normal response (`routes/history/history_routes.py:452-458`). The regeneration check at `static/js/chat.js:7650-7657` tests HTTP success only. Exercise a failed database commit before assuming that successful transport proves a cut. The inspected mutation path does not demonstrate a general invalidation protocol for summaries or other services.

Native advertises fork and rewind separately in `src/harness/adapters/native.py:52-53`. Neither capability by itself promises selection of a durable alternative or reversal of external actions.

## C2. The Lazy Inn makes continuation a property of a path

- **Regeneration and continuation diverge before assembly.** The former loads through the replaced node's parent. The latter loads through the target itself (`engine/turns.ts:905-919`). Regeneration calls `addVersion` (`engine/turns.ts:1049-1053`). The new node shares the old parent, adjusting a context boundary that pointed to the replaced node (`stories/tree.ts:279-310`).
- **Switching restores descendants.** The tree walks parent links, omits deleted rows from visible history and exposes alternatives across deleted ancestors. Selection descends via the last visited child, falling back to the latest child, then persists the open path (`stories/tree.ts:67-130,317-327`). Two incompatible sequels can coexist in one chat.
- **A clear has meaning.** Add-on state is keyed by message and add-on with a separate chat-start entry (`db/schema.ts:207-219`). A backward walk returns the nearest match. An explicit null stops the walk, preventing a previously cleared value from reappearing. The default walk uses visible history, while an explicit target uses the ancestry including deleted nodes (`stories/tree.ts:826-855`). Deletion removes the node's stored state (`stories/tree.ts:600`).
- **An edit has broader reach.** The edit operation rejects streaming messages, optionally retains an original and updates text, search and file associations in place (`stories/tree.ts:424-464`). All paths through that ID see the edit. This operation does not rebuild downstream add-on state. An add-on computing facts from prose therefore needs a revision check beyond node identity.

## C3. Marinara follows the same choice through several stores

- **Prompt boundary.** The generator removes the target from normal and lorebook histories. In roleplay mode it restricts both to the timeline before the regenerated message, including the target for a continuation. Game state gets its own anchor and fallback IDs (`routes/generate.routes.ts:2242-2281`). Regenerated output is saved as another swipe (`routes/generate/save-generated-reply.ts:52-69`).
- **Durable selection.** An inactive insertion can be silent. Switching saves the outgoing content and extra data, installs the target's index, content and extra data, invalidates chunks and reconciles effects (`services/storage/chats.storage.ts:3590-3648`). Editing updates the message and active swipe inside a transaction (`services/storage/chats.storage.ts:2852-2898`). This prevents an edit disappearing when the user switches away and back.
- **Scope of expiration.** Two deletes cover chunk end times greater than and equal to the affected creation time. Both require the same chat and a null source chat (`services/storage/chats.storage.ts:773-792`). A timestamp tie can invalidate more than one chunk. Imported or cross-chat material requires separate reasoning. The rule does not establish that every kind of memory was cleared.
- **Branch reconstruction.** Advanced memory receives the copied source content, ID map and optional scene reopening point. Tracker and engine snapshots are copied against new message IDs and swipe positions. The route invokes cleanup on failure and later sends a long-term-memory branch notification (`routes/chats.routes.ts:5985-6001,6106-6141,6162-6174`). Treat this as several coordinated steps. Cleanup alone does not prove atomicity across all services.

## C4. Vertep Roleplay distinguishes a rewritten reply from player-authored state

- **Selection and editing.** Generated replies append a choice and its generation facts, including model and usage. Editing updates the active text slot. Selection installs the requested text and moves corresponding metadata (`plugins/engine/plugin.js:8963-8970,9260-9262,9309-9322`). Deleting a choice splices parallel arrays and clamps the index (`plugins/engine/plugin.js:9325-9341`). An ordinal can consequently refer to different text after a deletion.
- **Rollback is bounded.** World uses message ID plus swipe ordinal (`plugins/world/plugin.js:2342`). It saves core state before a run, deduplicates repeated anchors and keeps up to eight snapshots, trimming for size while retaining at least two when available (`plugins/world/plugin.js:2353-2396`). The restore policy protects player changes under the conditions described at `plugins/world/plugin.js:2353-2357,2458-2485`. The client waits for outstanding World rollback before starting an in-place generation and handles cancellation during that wait (`src/lib/store.ts:2967-2984`).
- **The detection boundary matters.** The detector handles explicit drops, ignores an empty read, skips changed heads, and treats a changed swipe key as automatic evidence only for the newest reply (`plugins/world/plugin.js:2406-2428`). An older edit retaining its ID and ordinal cannot be detected by this key alone. Other plugins may implement separate policies.
- **A fork can copy the future.** The engine records parentage, filters preset notes to the retained prefix and calls `forkWorld` (`plugins/engine/plugin.js:8682-8704`). That helper copies the current owned lorebook and spreads current DM state, adjusting the last-read key when its message was omitted (`plugins/engine/plugin.js:2454-2473`). Repositioning a cursor does not reconstruct historical records. Test whether later processing corrects future facts before the first fork prompt. This is a risk inferred from the copy, not an observed leak.

## C5. Candidate Theseus contract and acceptance checks

Start with an explicit distinction between preview and committed selection. A preview can remain local. A committed selection should address a session, message, stable alternative ID and expected revision. Return the authoritative revision and text. Resolve that same version for display, prompt assembly, export and fork. Reject a stale writer before it can update another answer. A full message tree is useful only if retaining divergent continuations is a product requirement.

The workspace can expose a selected transcript prefix and revision to a harness without understanding a world simulator. Each consumer can record which prefix produced a summary, embedding, tool result or checkpoint. If the source changes, exclude incompatible material until rebuilt or explicitly preserved. Keep manual notes distinct from inferred facts. Preserve external action receipts even if their narrative disappears. Forking a transcript cannot reverse a sent message or safely repeat a purchase. This extends the [Cindy handoff study](2026-12-16-cindy-harness-switching-and-handoff.md) and the [SillyTavern context study](2026-12-16-sillytavern-tokens-and-context-assembly.md).

| Proposed check | Setup and observable pass condition |
| --- | --- |
| C5.1 · Display versus authority | Generate both bridge outcomes, select the first, reload, fork and capture a second harness's input. A committed selection yields the first text everywhere. A preview leaves all authoritative readers on the second. |
| C5.2 · Late writer | Delay the selection request until a newer assistant answer exists. The newer answer's metadata is unchanged. A stale revision gets an explicit conflict. |
| C5.3 · Failed cut | Inject a failed truncation commit. Preserve the old transcript and corresponding training traces. Do not send a replacement prompt. |
| C5.4 · Divergent pasts | Create different sequels to each bridge outcome, then switch twice. A path-preserving implementation returns each sequel with its own state. A linear implementation explicitly resolves the conflicting suffix before commitment. |
| C5.5 · Stale memory | Edit an ancestor without changing its ID, including a chunk ending exactly at the edit. Exclude stale inferred facts, retain unrelated manual notes and verify a cleared add-on value stays cleared. |
| C5.6 · Deep rewind | Fork before a world change older than the snapshot window. The first prompt contains no later fact. Rebuild, omit or report unavailable state when history is insufficient. |
| C5.7 · Pending work | Cancel while rollback is pending, then deliver an obsolete background summary. No generation starts from the cancelled request and the obsolete summary cannot attach to the new revision. |

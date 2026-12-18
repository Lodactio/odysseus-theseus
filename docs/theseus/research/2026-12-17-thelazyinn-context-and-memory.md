# The Lazy Inn — branch state, prompt assembly and recall

2026-12-17 · [Source at 1714a906](https://github.com/thelazyinn/thelazyinn/tree/1714a906e8de536ae82fb5e5c42f2c7ccb3197f7) · [Theseus mapping and licensing](2026-12-17-thelazyinn-patterns-for-theseus.md)

Static source review. Short paths below start in `packages/core/src/`. Paths beginning with `packages/` start at the repository root. The examples are deductions from the implementation.

## M1–M3. What survives a branch switch?

| ID | State | How the reader reconstructs it |
| --- | --- | --- |
| M1 | Navigation | Opening a path updates the chat's current leaf, last root and changed parent-to-child selections. Descent follows the remembered child or the final child, with cycle protection. A deleted endpoint resolves to a visible ancestor. See `stories/tree.ts:117-175`. |
| M2 | Model-visible history | The selected leaf owns a context start. The start has to belong to that path. A deleted start advances to the next visible row. The loader filters deleted rows, slices at the resolved start, reads message bodies in groups of 500 and restores path order. See `stories/tree.ts:141-150` and `engine/prompt.ts:93-121`. |
| M3 | Addon state | The reader loads rows for the chat and addon, walks the requested path backwards and returns the nearest snapshot and data version. It falls back to the pre-story row only when no snapshot was found. A null payload explicitly clears state and stops inheritance. See `stories/tree.ts:826-880`. |

Suppose the parent records 12 HP. One reply records 8 HP and its sibling has no snapshot. Selecting the sibling gives 12 HP. Explicitly clearing the sibling gives no HP value, even if the parent or initial state has one. Moving the prompt start past the parent does not by itself erase inherited state. M2 and M3 read different projections of the tree.

For Theseus, branchable annotations and working memory could use this rule. The reader currently fetches all snapshots for that chat and addon. Benchmark long histories with many siblings before choosing a similar query. Never restore permissions, undo real-world actions or reissue tools because the selected leaf changed.

## M4–M6. Trace a prompt from source to dispatch

1. **M4 — Assemble separately.** The builder layers the preset, requests injections, keeps adjacent system blocks separate for inspection and represents notes as post-history contributions. Note priorities start at 1,000 and decrease by list index. See `engine/prompt.ts:357-400`.
2. **M5 — Attribute before flattening.** It classifies parts as story, notes, addons, persona, characters or preset. Repeated source IDs receive occurrence suffixes. Parts may carry a source message ID, image hashes, owner, contributor and editors. A final hook can remove or change parts. Preview returns parts and estimates without constructing transport messages. See `engine/prompt.ts:402-515`. Occurrence suffixes distinguish duplicates within a build. They do not guarantee durable identity across reordered builds.
3. **M6 — Explain the last send.** The save batch upserts one prompt per chat with model, connection name, generation options, stored parts, optional removals and notices, tool names and descriptions, and file hashes. This is a diagnostic record with a chat-level replacement key. It cannot reconstruct every provider round or every earlier sibling. See `engine/turns.ts:1529-1557`.

Theseus already counts bytes, tokens, images and tool schemas in `src/prompt_footprint.py:181-225`. Add source IDs, editing actors and exclusion reasons before flattening. Keep text capture opt-in. A tool schema is supplied separately to The Lazy Inn's request at `engine/turns.ts:1261-1269`. The part estimator at `engine/prompt.ts:440-468` counts historical tool calls when enabled but does not explicitly charge that separate schema list. Retain Theseus's schema accounting.

## M7–M9. What happens on overflow?

**M7.** The story's SQL default for automatic movement is off (`db/schema.ts:129`, setter in `engine/chats.ts:313`). After reserving output, the fitter accepts a prompt that fits. If fixed content alone exceeds available room, the error identifies the largest fixed source. If only history overflows and movement is disabled, generation stops with a different error. See `engine/turns.ts:850-870`.

**M8.** When enabled, the fitter subtracts old message estimates until the remaining estimate reaches the larger of fixed size and 60% of input room, retaining at least the final two messages if present. It rebuilds once and checks the actual rebuilt estimate against the full room. The reply records the new start on save (`engine/turns.ts:871-889,1552-1557`). For 10,000 input tokens and 4,000 fixed tokens, an overflow aims for 6,000 total, leaving approximately 2,000 for history. Message boundaries and the final pair can change that result. This trades a larger initial eviction for fewer moving boundaries. Cache savings were not measured.

**M9.** The normal reply path memoizes the injection promise before fitting. The rebuild gets a shorter story, while the injection callback returns the earlier promise (`engine/turns.ts:943-953,974-994`, `engine/prompt.ts:367-370`). Thus a lore entry activated by a message removed during this fit can still reach the current request. Neither a fresh scan nor a persistent future hit follows automatically. For Theseus, record which branch and history range each retrieval saw. Test a trigger just outside the new cutoff, then check both the rebuilt request and the next turn. Decide whether each retrieval is bound to the full turn or to the final visible range.

## M10–M13. Memory as an extension

**M10.** The configured memory slot selects one registered addon. Regular injection and its optional recall both run against read-only story views. The selected memory addon may also learn during post-turn processing (`addons/host.ts:2102-2105,2296-2334,2815-2829`). The bundled lorebook uses ordinary injection (`packages/addons/lorebooks/src/index.ts:46-55`). A keyword index and a learned memory service can therefore coexist.

The following paths are in `packages/addons/lorebooks/src/scan.ts`.

| ID | Stage | Behavior and consequence |
| --- | --- | --- |
| M11 | Matching, lines 21–42, 68–135, 145–157 | Four recent messages by default, user setting clamped to 0–50, book override, final 20,000 UTF-16 code units of recent text. Whole-word mode defaults on with exceptions for several scripts. Constants bypass key matching. Selective rules can require a secondary key. Invalid or oversized regex sources over the 200-unit cap are skipped. |
| M12 | Expansion and admission, lines 159–200 | Up to three additional passes over newly activated entries in the same book. A reason map prevents revisits. Descending priority and original order determine admission. The first overflow excludes that entry and every later one. A nonpositive book budget disables this local limit. |
| M13 | Placement, lines 208–236 | Only retained hits become system-role injections. Explicit depth places entries inside history. Position 4 defaults to depth 4. Otherwise entries go before history, with a 10,000 priority deduction for after-character placement. Book ID and array index identify the injection. Reordering the book can change identity. |

Expansion precedes admission. An excluded entry can trigger a retained, higher-priority one. With a 100-token budget and priority-ordered sizes of 80, 30 and 5, only the first survives. The unused 20 tokens do not admit the third item. Host limits apply again after book selection (`addons/host.ts:2325-2345`). Preserve the distinction between a match, a book admission and a final inclusion. Treat external lore as data with provenance even when a source renders it as a system message.

## Verification cases to adapt

- Switch siblings, undo, clear state, then advance the cutoff. Compare `packages/core/tests/stories.test.ts:345,535` and `packages/core/tests/addons.test.ts:202`.
- Exercise fixed overflow separately from history overflow, then inspect the last prompt and its omitted parts. Compare `packages/core/tests/engine.test.ts:395,426` and `packages/core/tests/addons.test.ts:2893`.
- Combine a recursion cycle, per-book overflow and explicit depth. The individual behaviors have fixtures in `packages/addons/lorebooks/tests/scan.test.ts:158-246`. The combined case and M9 are proposed Theseus tests.

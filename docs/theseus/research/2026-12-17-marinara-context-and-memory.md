# Marinara Engine • Context assembly, lore and memory

2026-12-17 • [Marinara 2.5.3 source](https://github.com/Pasta-Devs/Marinara-Engine/tree/743be3a04298f1286cf2120dda72fd12ec5badc5/packages/server/src) • Static review. Paths below start in `packages/server/src/`. [Theseus mapping](2026-12-17-marinara-patterns-for-theseus.md)

## M1. Follow one preset turn

The preset path calls the assembler at `routes/generate.routes.ts:4308`. The result includes more than formatted messages. It can identify lore that matched and lost a budget contest (`services/prompt/assembler.ts:262-291,1064-1091`). That answers a question a final prompt inspector cannot settle alone. Did the rule miss, or did it fire and then lose its space?

At regeneration the route first recovers selected turn inputs (`routes/generate.routes.ts:1608-1609`). The replay structure can carry a guide, director mode and impersonation choices. The merge checks current user input and explicit guidance (`routes/generate/generation-replay.ts:51-80,102-130`). This is selective reconstruction. It gives no guarantee of identical sampling or a byte-identical provider request.

## M2. Lore selection is a dependency problem

| Stage | Observed behavior | Evidence |
| --- | --- | --- |
| Scope | Resolve included text before scanning so nested references affect cost and matching. | `services/lorebook/index.ts:1387-1421` |
| Discovery | Keyword, constant and semantic paths record activation sources. Depth and recursion flags constrain candidates. | `services/lorebook/keyword-scanner.ts:574-625,674-690,778-781` |
| Choice | Seeded groups sort candidates by ID. A generation can share probability rolls across recursive passes. | `services/lorebook/keyword-scanner.ts:389-428,477-495` |
| Recursion | Only newly activated eligible content drives the next scan. Already selected IDs cannot be rediscovered. Enabled recursive books contribute the maximum depth with a missing-depth fallback of 3. | `services/lorebook/keyword-scanner.ts:798-836`, `services/lorebook/index.ts:1482-1494` |
| Accounting | Selection returns accepted entries and budget skips. Decision-based discovery has its own preliminary work before final selection. | `services/lorebook/index.ts:1495-1506,1553-1580,1644-1673,1741-1748` |

A useful regression in `scripts/regressions/lorebook/lorebook-budget-skips.regression.ts:44-78` (repository root) distinguishes an empty expansion from a budget exclusion. A macro that emits no text may still change the next entry. Re-running expansion merely to preview token savings could therefore change what would be sent.

## M3. Two different recall budgets

The lightweight packer (`services/generation/memory-recall-pack.ts:3-57`) takes 15% of context rounded down, bounded to 384–1,536 tokens, or 1,024 when context is absent. Each item can consume up to 384. With fewer than 96 left it stops. Thus an 8,192 window yields 1,228 estimated tokens and a 32,768 window yields 1,536. The 384 floor can exceed 15% on a small model. Treat this as a candidate allowance only.

Advanced Memory instead computes remaining room in the actual request. Its route passes cached selections on regeneration and sends a receipt event (`routes/generate.routes.ts:9752-9797`). Trace the following in `services/generation/advanced-memory-context.ts`.

1. **Measure fixed costs** (57-100). Remove source history by ID from the prepared prompt, leave fixed material, convert to provider messages and measure with tools. Reserve 4,096 reply tokens if unknown. Use the smaller of the reconstructed window for the configured input allowance and the supplied runtime cap. Fail if fixed costs exhaust it.
2. **Validate a candidate** (102-127). Parse the snapshot, compare audience mode and sorted character IDs, validate the receipt and skip previously rejected receipts. Cancellation still propagates.
3. **Measure after formatting** (128-179). Select history, expand placements, convert again and measure. On overflow first drop optional recalled scenes and messages. Clear the omitted IDs, revisions and selection diagnostics too.
4. **Return or refit** (180-206). Record before and after estimates and the input allowance. If a cached selection is too large, try today's whole allowance first. For a fresh selection shrink by measured excess plus 64. At most six passes share one Decision deadline. Failure is explicit.

The shared estimator deducts the greater of 500 tokens and 2% rounded up, plus tools, any supplied response schema and requested output (`services/llm/base-provider.ts:304-305,347-360,403-414`). For an effective 16,384 window, a 2,048 reply and 600 in tool definitions, 13,236 remain before fixed messages. The preserve-context branch rejects overflow at provider fitting (507-522). Ordinary fitting can adjust reply size (537-559). These are estimates, and the advanced helper passes tools but no response schema in its own measurement.

## M4. Retrieval evidence and invalidation

The ranking helpers extract lexical terms, weight names by 8 and normalize matches. For earlier queries they subtract 1.5 times any excess mean score over the latest query before taking each item's best score. This dampens long, unfocused cues. Reciprocal rank fusion uses a constant of 3 with averaged ranks for ties (`services/advanced-memory-ranking.ts:11-74,83-131`). The Decision shortlist can also include following scenes. A matching question and its answer can sit on opposite sides of a scene break (`services/advanced-memory.ts:5625-5640,5685-5698`). The Decision caps are 25 seconds per pass and 40 seconds total (`services/advanced-memory-decisions.ts:22-28`). These numbers are application policy. Retrieval quality on code sessions remains unmeasured.

Receipts carry the selected boundary, IDs, record revisions and archive revision (`services/advanced-memory.ts:5945-5966`). Validation checks both the caller's history and the stored prefix, policy revision with a tracked automatic-policy exception, cutoff, dependencies and archive revision for swipes (6555-6608). A changed candidate pool can matter even if the previously selected rows still exist.

## M5. Theseus experiment

Keep selection in the memory provider and final measurement in the request builder. Join them with an opaque selection ID, revision set, audience scope and cost breakdown. Validate access again on reuse. Store only the minimum metadata needed in normal traces. Keep prompt text behind existing opt-in capture controls.

Use the same thread for four trials. An unchanged retry should avoid another search. A narrower window should refit without repeating agent actions. A newly visible document should invalidate the candidate pool. Revoking access must exclude the document even if cached content still fits. Assert selected IDs and omitted reasons as well as token counts. Marinara's own `scripts/regressions/advanced-memory/advanced-memory-context.regression.ts:108-122` illustrates the distinction between a reply allowance and an input cap, plus reuse of a valid snapshot. No regressions were executed in this review.

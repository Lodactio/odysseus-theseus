# Marinara Engine patterns mapped to Odysseus-Theseus

**Research only • 2026-12-17.** Reviewed [Pasta-Devs/Marinara-Engine 2.5.3](https://github.com/Pasta-Devs/Marinara-Engine/tree/743be3a04298f1286cf2120dda72fd12ec5badc5) at `743be3a04298f1286cf2120dda72fd12ec5badc5` against [Theseus dev](https://github.com/Lodactio/odysseus-theseus/tree/ed0bce8e3540c901faa444c36a05004cc5de9580) at `ed0bce8e3540c901faa444c36a05004cc5de9580`. Static source and regression review only. No models, applications, provider calls or upstream test suites were run. Proposals below need a [decision](../decisions/) before implementation.

**Provenance.** The project identifies its source as AGPLv3. Its README distinguishes provider icons and trademark policy ([README lines 287–296](https://github.com/Pasta-Devs/Marinara-Engine/blob/743be3a04298f1286cf2120dda72fd12ec5badc5/README.md#L287-L296), [branding policy](https://github.com/Pasta-Devs/Marinara-Engine/blob/743be3a04298f1286cf2120dda72fd12ec5badc5/TRADEMARKS.md)). This review copies no implementation or assets. Check file-level notices and record provenance separately before any future port.

## Why study this application?

Marinara coordinates a narrator, retrieval, background agents, tools and media around a shared conversation. Its most useful question for Theseus is **what can be reused when a user asks for another answer?** A memory selection may be reusable after validation. A provider setting may have failed only in combination with another field. A tool action already performed must survive retries as a recorded effect. Each needs a different identity and lifetime.

| Read next | Evidence covered |
| --- | --- |
| [Context assembly, lore and memory](2026-12-17-marinara-context-and-memory.md) | M1–M5. Turn replay, recursive selection, two memory budgets, ranking, invalidation and tests |
| [Providers, recovery and defaults](2026-12-17-marinara-providers-and-defaults.md) | P1–P5. Local probes, refusal learning, retry versus fallback, timed limits and fixtures |
| [Agent phases, tools and scheduling](2026-12-17-marinara-orchestration-and-engineering.md) | A1–A5. Batching, planning, write proposals, GPU fairness and trace checks |

## Proposed order of investigation

| Priority | Existing Theseus starting point | What to test before adopting |
| --- | --- | --- |
| 1. Explain the final prompt (M1–M4) | `src/prompt_footprint.py:181-207` counts material by source. `src/context_budget.py:28-69` distinguishes explicit and automatic budgets. | Attach selected and omitted identifiers, reasons and estimated costs to an opt-in trace. Prove the explanation matches the outgoing request after final fitting. |
| 2. Reuse validated recall (M3–M5) | `src/memory_provider.py:16-38` has record identity, ownership, session, provider and score. | Retry with an edited source, revised permissions, or a smaller destination window. Revalidate before reuse and refit against destination tools. |
| 3. Learn conditional provider limits (P1–P3) | `src/model_capabilities.py:476-496,547-567,661-677` models capabilities, assertions and probe results. `src/model_output_limit.py:97-145` already handles reported output limits. | Keep an expiring service-scoped observation of a successful correction. Preserve explicit user choices. Verify a local server's runtime cap separately from its model catalogue. |
| 4. Schedule scarce hardware (A1, A4) | Trace lifecycle events through `src/agent_trace.py:19-84`. | Simulate local text and media jobs sharing a card. Compare wait times, cancellation and peak concurrency with independent endpoints. Add scheduling only where contention is measured. |
| 5. Separate planning from effects (A2–A3) | `src/tool_approvals.py:1-7`, `src/agent_runtime/effect_log.py:1-19` | Treat a plan as a proposal. Approve and record each effect in the host. Test an interruption between action and narration. |

## Relation to the other studies

[SillyTavern](2026-12-16-sillytavern-patterns-for-theseus.md) supplies a vocabulary for prompt settings and provider connections. Marinara adds evidence for why a matched entry disappeared and when a previously accepted request shape needs renegotiation. [Cindy](2026-12-16-cindy-patterns-for-theseus.md) supplies the cross-harness handoff case. Together they suggest a concrete evaluation. Switch harness after retrieval and a completed tool call, reduce the window, and revoke access to one recalled source. The second harness should receive only permitted evidence that fits. The host should explain each omission and prevent a repeated action.

Keep roleplay-specific phases, lore triggers, game round counts and character visibility rules inside the relevant harness. Share only the mechanisms for budgeting, access checks, scheduling and evidence. The reviewed route alone spans 16,919 lines (`packages/server/src/routes/generate.routes.ts`). Bringing its entire control flow into the workspace would tie unrelated execution modes to those application choices.

## Open questions

Can each external memory backend supply a revision for its candidate pool? If it cannot, retry retrieval. Does a provider expose accurate loaded capacity through a trusted endpoint? If unknown, retain the conservative Theseus path. Can two different endpoint aliases be mapped to one physical resource without exposing credentials? Benchmark a local deployment before choosing defaults. These are proposed handling rules and unanswered deployment questions.

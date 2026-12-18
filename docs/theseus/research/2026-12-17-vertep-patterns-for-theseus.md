# Molfar Vertep patterns mapped to Odysseus-Theseus

**2026-12-17 · Research only.** Static review against Theseus [dev at ed0bce8](https://github.com/Lodactio/odysseus-theseus/tree/ed0bce8e3540c901faa444c36a05004cc5de9580).
These are candidate designs under the [execution plan](../EXECUTION_PLAN.md). Adoption would need a [decision](../decisions/). No application changes, provider calls or upstream test runs.

## Two sources, two execution paths

| Source | Scope | Provenance |
| --- | --- | --- |
| [Molfar.Vertep 1.25.0](https://github.com/MolfarWav/Molfar.Vertep/tree/cb177d65df5a4760213d84b676a162b982be6a6d) | Requested host. Builder agent, scoped tasks, model service, plugins and app updates. | `package.json:1–9`, `README.md:126,319`. Fork of Chrysalis Engine. |
| [Molfar.Vertep-Roleplay 4.197.2](https://github.com/MolfarWav/Molfar.Vertep-Roleplay/tree/f58e0e447337df8771f30b2c71f3b4e5b25c73e2) | Supplemental source. The host's `src/apps/store.ts:24–30,106` directs Roleplay installs here. | App `manifest.json:1–10`, `README.md:149`. Separate snapshot, compatibility untested. |

Both projects identify AGPL-3.0-only and provide their own `LICENSE`. This review describes behavior in original prose. No software, prompts or artwork were imported.
Review provenance and record any later source reuse separately, including third-party dependencies and assets.

A model can help edit an installed app and later serve requests originating from that app. These are distinct execution paths.
The host's builder uses its own session, tool discovery, context fitting and proposed memory writes.
Roleplay plugins own narrative state, choose what a speaker knows and can ask the host for additional inference.
The strongest design lesson for Theseus is to give each request an explicit **purpose, audience and source revision** before deciding how to build it.

## Companion reports

| Area | Findings | Start here for |
| --- | --- | --- |
| [Roleplay](2026-12-17-vertep-roleplay.md) | R1–R18 | Secret lore, presence, false beliefs, linked chats, off-stage events and rollback |
| [Builder context and memory](2026-12-17-vertep-context-and-memory.md) | C1–C12 | Window arithmetic, tool visibility, stale results, deferred memory decisions |
| [Providers and defaults](2026-12-17-vertep-providers-and-defaults.md) | P1–P14 | Endpoint-bound discovery, caller settings, retries, cache probes and timers |
| [Automation and engineering](2026-12-17-vertep-automation-and-engineering.md) | E1–E11 | Scoped execution, plugin continuations, repeat detection, checkpoints and merges |

## Priority for Theseus

| Priority | Experiment | Existing Theseus owner or boundary | Plan phase |
| --- | --- | --- | --- |
| First | Compare request settings and omissions for the same model doing different jobs (P6–P8, R1–R6). | `src/model_capabilities.py:391–413` already normalizes source and confidence. Add per-request selection evidence at the inference boundary. | 4, 7 |
| First | Evaluate a proposed edit without model tools, with stale-target rejection before apply (E2). | Keep `src/tool_approvals.py:116–168,284` responsible for exact approvals. The model supplies a proposal. | 3, 9 |
| Next | Compare hidden tool groups and folded old reads against a full-context baseline (C1–C7). | Preserve `src/tool_policy.py:233`, `src/context_budget.py:28–82` and scoped output retention in `src/tool_output_store.py:175–217`. | 4, 7, 9 |
| Next | Run a synthetic narrative harness with corrections known to different actors (R7–R18). | Store domain beliefs separately from shared facts. `src/memory_provider.py:16–38` exposes record identity and ownership. | 6, 9 |
| Later | Resume a plugin pass after interruption and prove which effects already happened (E4–E6). | Reuse `src/agent_runtime/effect_log.py:345–358,498–508`. Keep plugin-specific continuation state inside the adapter. | 8, 10 |

### A discriminating test

Give a builder, a narrative speaker and a memory extractor the same model and the same story branch.
The builder can inspect a selected file. The speaker knows a rumour but missed the correction. The extractor can propose a correction for review.
Run again after the correction becomes visible, then fork from before it happened.

1. Compare the actual requests, selected settings and visible tools. No role should inherit tools via a previous caller's history.
2. Check every fact source, including raw recent messages. A filtered lorebook can still leak through summary or retrieval.
3. Preserve the earlier belief at the earlier revision. Superseding a fact must not falsify what an actor knew at the time.
4. Record model attempts, cache usage, discarded results, applicable approval and effect IDs. Count background work separately from the visible reply.

This extends the [SillyTavern study](2026-12-16-sillytavern-patterns-for-theseus.md) on prompt composition and the [Cindy study](2026-12-16-cindy-patterns-for-theseus.md) on handoff.
A host-owned transcript can be complete while each harness receives a deliberately different view.

## What to leave out of shared infrastructure

- Character belief rules, rumour probabilities and scene clocks belong in the narrative harness. Narrative annotations that expose secrets to a multi-voice model cannot protect private workspace material.
- A plugin's pass counter cannot stand in for an overall execution budget. A call can retry, schedule another job or initiate an additional summary.
- Keep automatic paid prompt replay out of the initial proposal. Cache evidence can be measured separately from permission to retain and resend user content.
- A successful checkpoint protects a bounded set of files. It provides no recovery guarantee for previous external effects.

## Open questions

Can an external adapter expose the final request after plugin transformations with redaction intact? How much does projected history save once schema changes and cache misses are included?
Can an interrupted continuation be resumed against a newer app or branch revision without replaying an effect?
The source review identifies the relevant boundaries. Only a paired runtime evaluation can answer those questions.

# Odysseus public forks — independent engineering research

**Research snapshot: December 19, 2026.** Research only. No application code, runtime configuration, or fork application execution. Coordinated six research lanes. The purpose is to identify independently engineered solutions in the upstream network that Theseus can selectively adopt, not to merge entire forks.

## Executive conclusion

The community has moved well beyond applying generic bug fixes. Several fork authors have independently built alternate harnesses, evidence-governed memory, deterministic code/IDE tooling, resilient replay, local inference management, desktop shells, and richer conversation interaction. The most useful innovations are not necessarily the largest forks. Some older implementations would undo recent Theseus authority, privacy, note-deletion, UI and retry safeguards.

Start with the **existing Theseus contracts**, preserve the now-documented UI design language, and take bounded seams, algorithms, tests, and regression scenarios rather than competitor application stacks. Treat a current-upstream change as an upstream integration candidate, not a fork innovation.

## Coverage and auditability

| Stage | Result |
|---|---:|
| Direct repositories enumerated with paginated GitHub REST | 2,162 |
| Additional nested descendants enumerated | 18 |
| Observed public repository records (includes Theseus) | 2,180 |
| Other direct forks with post-creation pushes | 682 |
| Candidate repos with successful Git branch scan | 676 |
| Candidate repos inaccessible during scan | 6 |
| Advertised direct-active branch refs | 6,876 |
| Exact distinct branch-tip SHAs | 2,370 |
| Unknown tip SHA representatives fully fetched for second-stage screen | 1,357 |
| Representative repositories fetched in that stage | 374 |
| Actual Git-base deltas | 1,248 |
| Rewritten/no-common-ancestor tips before tree matching | 109 |
| Exact duplicate content trees | 37 groups / 74 tips |
| Tip trees already byte-identical to an upstream historical tree | 27 |
| Tip histories containing another candidate tip | 699 |
| Unresolved disconnected histories after exact tree matching | 108 |

The metadata screen leaves 1,479 direct records without a post-fork push observed; these are **not** proven unmodified. A deterministic stratified sample plus supplemental nested-parent sample found no unmatched novel SHA. All 18 nested descendants were branch-scanned separately. Exact upstream PR references (829 unique otherwise-unreachable SHAs) are preserved as a distinct upstream review queue, **not** deemed merged or useless. All 1,357 other unique unknown candidates received actual Git ancestry/tree inspection; only selected substantive engineering areas received detailed source/test inspection. Exact content and ancestry deduplication does not establish equivalence of every rewritten patch or behavioral overlap. No tests or installs were run.

See [inventory and initial triage](inventory/INVENTORY.md), [coverage audit](inventory/coverage-audit.md), [independent ancestry and tree screen](inventory/ANCESTRY-SCREEN.md), [repository work index](inventory/repository-work-index.tsv), and [branch screen](inventory/unknown-branch-screen.tsv). These supply a restartable queue rather than repeating a 2,000-fork crawl. Archived evidence and reproducibility scripts are referenced in [evidence manifest](inventory/EVIDENCE.md).

## Highest-value opportunities

The following ranking is a recommendation for **future engineering evaluation**, not a commitment to implement in order. All source pins, detailed mechanisms, test anchors, overlap, and caveats are in the linked reports.

| Priority | Opportunity and source | Benefit for Theseus | Integration constraint |
|---|---|---|---|
| A | **Faustus** — AST/lexical code graph, impact and test mapping, bounded context packs, baseline failure attribution and verification reservation. [IDE and memory lane](memory-forks.md), [workflow lane](advanced-workflow-forks.md) | Strong deterministic IDE substrate; a model can delegate navigation, impact analysis and validation to code rather than guess. | Adopt standalone graph/index/test contracts; distinguish uncertain lexical edges from resolved AST edges. Faustus is a massive re-rooted fork, not a safe merge. |
| A | **alteixeira20** — canonical typed AgentRunner and durable Runtime V3; **XopMC** — durable event replay and crash-safe child-result ACK; **MOBS** — reviewed effect promotion. [Workflow](advanced-workflow-forks.md), [continuity](harness-continuity-forks.md) | Exactly-one authoritative orchestration layer, semantic outcome receipts, durable replay across restart, checkpointed parent/child completion. | Reuse Theseus authority, effect log, harness contract and transcript. Do not make four runtimes. Unknown external effects must not replay automatically. |
| A | **Barvis + Mabel + Atlas** — evidence-backed factual beliefs, exact-source episodic recall, durable promotion/invalidation, and provenance-aware tool retrieval. [Memory](memory-forks.md), [agent tools](agent-tool-forks.md) | Distinguish remembered event from believed fact; user review, deletion, expiry, independent-source reconciliation. | One provenance/event model, distinct record types. Owner scope, fiction separation, vector reconciliation, no automatic trust in LLM-generated evidence. |
| A | **LlamaVoyage** — lazy MCP process activation, singleflight startup, cached catalog, idle reaping and process incarnation. [Platform](platform-provider-forks.md) | Lower startup/runtime overhead, especially for optional built-ins on homelab hosts. | Preserve existing call timeouts and structured results; fork's direct retry of failed writes is unsafe. Regression tests for exactly-once write semantics. |
| A | **Outis** — explicit Cookbook capability contract; remote artifact inventory, profile authoring and runtime controller per provider node. [Platform](platform-provider-forks.md) | Hardware and models can be deployed independently of the workspace; capability-aware UI and remote host serving. | Extend existing Cookbook/endpoint registration and admin authority; opaque node identity, secret scope, no hidden fallback. |
| A | **jdmanring + LlamaVoyage + XopMC** — bounded rendered messages, side threads/project contexts, unified workspace search, durable history hydration. [Interaction](interaction-runtime-forks.md), [platform](platform-provider-forks.md), [continuity](harness-continuity-forks.md) | Chat becomes scalable and navigable across long multi-agent interactions; lazy hydration preserves performance. | Build atop the current [communications architecture research](../2026-12-19-comms-synthesis.md) and modern UI guide. Do not create a competing chat database or copy obsolete visual layout. |
| A | **sh0rtcu7** — human takeover of the same chat-owned browser, expiring exclusive lease and stale-frame rejection. [Agent tools](agent-tool-forks.md) | Human and agent can safely cooperate with one browser instance. | Reuse existing resource identity/authority; verify ownership, revocation and pending calls; no delegation of privileged human actions. |
| A/B | **CadenCopper ModelBench + RaresKeY** — measured VRAM and performance observations, endpoint/credential-scoped capability evidence and fit control. [Agent tools](agent-tool-forks.md), [interaction](interaction-runtime-forks.md) | Improve local model selection and real-world context sizing, complement the existing capability and KoboldCpp research. | No conflicting settings source or weakening of existing grants; distinguish observations from declared caps. |
| B | **CraftaleAgency** — Microsoft device-code OAuth, optional object-storage adapter, workspace-as-MCP provider, voice prewarming. [Interaction](interaction-runtime-forks.md) | Close specific missing integrations, share artifacts efficiently, offer external access to workspace resources. | Provider terms/application registration and secret isolation; owner-scoped storage, explicit remote authority, bounded caching. |
| B | **DueSoon** — evidence reconciliation for deadlines and deterministic workload prioritization. [Workflow](advanced-workflow-forks.md) | Generalize source-aware task/deadline planning across notes, calendar and email. | Integrate shared reminders already shipped in #27; keep school-specific workflows optional. |
| B | **JGW3** — generated-vs-human image caption provenance, OCR and vision/gallery improvements. [Interaction](interaction-runtime-forks.md) | Better searchable visual artifacts and model-visible evidence. | Preserve manually edited descriptions, existing ownership and metadata. |
| B | **Tilla, Classiee, REVA, AdrianColaianni** — subprocess adapter tests, project instruction admission, typed evidence/terminal projections, policy-table experiments. [Agent tools](agent-tool-forks.md) | Strengthen narrow seams in actual native/Codex/Claude execution. | Prototypes and policy bypass risks require validation; never add alternate sources of authority. |
| B/C | **bitboody/CocoLng, whoxllm, side MLX forks** — Tauri and native desktop supervision, installer caching, oMLX serving. [Desktop](tauri-desktop.md), [nested findings](nested-mlx-and-docker.md), [platform](platform-provider-forks.md) | Optional platform integration and performance, shared readiness/process lifecycle. | Reject insecure default auth/CSP, destructive updater, unbounded restart and process bugs. Existing portable and macOS packaging is a stronger starting point. |

### Cross-fork deduplication decisions

- Barvis belief status, Mabel episode evidence and Atlas retrieval are useful as different stages of *one* memory system. Avoid shipping three memory stores. Keep truth, remembered words and retrieved snippets independently labeled.
- Faustus completion and code verification, Alteixeira runtime authority, XopMC replay/child receipts, MOBS effect promotion and Tilla adapter tests complement one another only at shared contracts. Do not reintroduce multiple agent loops as competing orchestration authorities.
- jdmanring history virtualization and XopMC persisted replay solve separate layers (bounded rendering vs durable transport); LlamaVoyage's UI side threads inform the future communications data model without replacing the UI.
- Outis provider capability declarations, Rares capability evidence and CadenCopper measurements differ by domain (runtime lifecycle vs available inference controls vs observed hardware performance). Link them under a model/provider/hardware identity, not competing truth tables.
- Coco Tauri side branches mostly incorporated into bitboody parent; MLX descendant changes overlap parent serving work. Prefer current parent implementation evidence and isolate uniquely unmerged fixes. Stale upstream PR branches, bot updates, cosmetic changes and exact trees are retained in the inventory but not counted as innovations.

### Already solved or partially solved, and explicit regressions

See [Theseus baseline](baseline.md) and [late head reconciliation](current-head-reconciliation.md). Examples: prior native context budget and retry/failover policy, durable run status and event API, typed harness/authority contracts and effect log, existing provider capability discovery, notes/tag/search/trash, document version protections, email sanitization/private-address rules, calendar alarms and recurrence, contacts autocomplete and shared reminders. Use fork test cases to check the residual gaps; absence of an identical filename does not prove absence of a feature.

Reject direct transplantation where the fork deletes notes permanently, bypasses migration ledger or credential scopes, retries ambiguous write effects, resets desktop restart counters, disables authentication/CSP, exposes delegated human browser commands, silently strips content or hardcodes limits. Theseus's Magic Begone, canonical UI, authority gates, privacy controls, named settings and migration ownership remain governing constraints.

## Research documents

| Document | Focus |
|---|---|
| [Baseline](baseline.md) and [head reconciliation](current-head-reconciliation.md) | Pinned source, already solved vs planned, PRs 26–31 |
| [Memory and IDE](memory-forks.md) | Barvis, Mabel, Faustus |
| [Advanced workflow](advanced-workflow-forks.md) | Faustus, DueSoon, MOBS, alteixeira20 |
| [Agent/tool/runtime forks](agent-tool-forks.md) | Atlas, human browser, ModelBench, Tilla, REVA, SSH, policy/testing and coding workspace |
| [Harness continuity](harness-continuity-forks.md) | Austindixson and XopMC |
| [Interaction/runtime](interaction-runtime-forks.md) | jdmanring, Craftale, RaresKeY, JGW3 |
| [Provider/platform](platform-provider-forks.md) | Outis, whoxllm, LlamaVoyage |
| [Tauri desktop](tauri-desktop.md) and [nested MLX/Docker](nested-mlx-and-docker.md) | Parent-descendant dedup and specific implementation risks |

## Next research decision

Do not commission exhaustive rereading of all 2,180 repositories. Start from the anchored work index (ranked heuristic leads are not verified innovations), inspect unreviewed high-value branches with small, theme-specific assignments, and check any exact PR ref's actual merge status before claiming novelty. Particular follow-ups: Faustus's code-graph/IDE engine and full current upstream integration risks, agent continuity state-machine comparison, and the intersection of fork chat improvements with the new communications design. Rebase the findings on the implementation-time Theseus head before any code work.

Review licenses and third-party dependencies for each chosen source; upstream and Theseus declare AGPL-3.0, not blanket proof that every fork asset or called external service is redistributable. All references are immutable where available. No source file from a fork was incorporated into application code. Runtime correctness, performance claims and licensing of embedded assets have not been verified by execution or legal review.

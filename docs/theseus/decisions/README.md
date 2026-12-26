# Architectural decisions

Retain Theseus-specific architecture decisions, rationale, alternatives, implications and supersession history here. Proposed decisions are distinct from accepted decisions.

| # | Decision | Status | Date |
| --- | --- | --- | --- |
| [0001](0001-harness-contract.md) | Harness contract (phase 3): adapter and session protocols, closed kind registry, event envelope, capability records, interaction resolver, usage snapshot, wire-compatibility rule | Accepted for implementation | 2026-12-16 |
| [0002](0002-transcript-and-handoff.md) | Harness-neutral transcript interchange format with converters from stored session messages; deterministic, budgeted handoff builder with a reason enum (summary presented, stored record kept) | Accepted for implementation | 2026-12-18 |
| [0003](0003-prompt-architecture.md) | Prompt architecture (phase 7): Markdown prompt library (`###` + nested `*` + `***`), YAML contract frontmatter, closed `kind` taxonomy, body-only overrides, six-tier cache-hashed `AssembledPayload` IR, independent trust enforcement, Prompt CI and two-axis rubric | Accepted for implementation | 2026-12-20 |
| [0004](0004-execution-contract.md) | Execution contract: tasks that outlive harness sessions, one job record, numbered claims, scoped worker permissions, defined repeats, resource scheduling, and interfaces that do not depend on where a part runs | Accepted for implementation (steps 1 to 3, and the first part of 4) | 2026-12-24 |
| [0005](0005-context-assembly-contract.md) | Context assembly contract: one part decides what a model sees, items carry a reason and a level of detail, and every request gets a manifest of what was sent and left out | Accepted for implementation (step 1) | 2026-12-24 |
| [0006](0006-information-contract.md) | Information contract: item, content, revision and representation identity, checks for changes, a change log for indexes, permanent account IDs, who may see an item, memories with a past, and links between items | Accepted for implementation (steps 1 to 3) | 2026-12-24 |

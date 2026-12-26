# Theseus engineering knowledge base

This directory contains fork-specific engineering knowledge. Inherited Odysseus documentation remains in its existing locations except for the Stage 3 archive of upstream plans at [docs/archive/upstream/plans/](../archive/upstream/plans/README.md). Stage 4 reconciled remaining topics in place and recorded standing in the [documentation inventory](documentation-inventory/README.md). Stage 5 added `python scripts/check_docs.py` to catch new documentation drift.

| Location | Content |
| --- | --- |
| [EXECUTION_PLAN.md](EXECUTION_PLAN.md) | Project objectives and migration milestones |
| [ARCHITECTURE.md](ARCHITECTURE.md) | Source-verified architecture and contracts |
| [CONFIGURATION.md](CONFIGURATION.md) | Settings Theseus adds or changes, with defaults |
| [PROGRESS.md](PROGRESS.md) | Milestones, outstanding work and evidence |
| [decisions/](decisions/) | Architectural decisions and their rationale |
| [ui/](ui/) | UI design language, templates, components, and implementation playbook |
| [rules/](rules/INDEX.md) | Path-scoped engineering and UI guardrails |
| [research/](research/) | Integration and technical research |
| [validation/](validation/) | Baselines, regression evidence and validation reports |
| [kase/](kase/) | Original KASE v1.0 companion documents; runtime skills in [../../.agents/skills/](../../.agents/skills/) |
| [documentation-inventory/](documentation-inventory/) | Tracked documentation inventory, updated through Stage 5 drift checks |
| [../archive/upstream/plans/](../archive/upstream/plans/README.md) | Archived inherited upstream plans, with provenance and the tools-hardening reconciliation |
| [DOCUMENTATION_REFACTOR_PLAN.md](DOCUMENTATION_REFACTOR_PLAN.md) | Proposed documentation discovery, indexing, reconciliation, and migration plan |

Work in progress is in [GitHub issues](https://github.com/Lodactio/odysseus-theseus/issues), not in this directory: see [durable work and artifact publication](rules/durable-work.md). What is accepted moves here.

KASE provides the task-specific engineering procedures. This directory retains project knowledge, not generic engineering instructions.

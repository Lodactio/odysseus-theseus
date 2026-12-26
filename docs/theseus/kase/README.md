# KASE — Knowledge-Accumulating Software Engineering

Version 1.1. A model-agnostic skill collection derived from the Gameflix maintenance and development workflow. The workflow is orchestration guidance, not an automatically invoked skill. Load only the task-specific skill(s) needed.

## Installation
Each named directory contains its own `SKILL.md`. Copy the individual directories to the target agent's supported skills location. The root README, audit and evaluation fixtures are companion documents, not runtime skills. No external tools or plugins are required by the text; actual repository access, test execution and external research depend on the host. Installation and runtime discovery have not been tested.

## Workflow

| Stage | Skill | Handoff |
|---|---|---|
| Scope and design | `feature-planning` | Bounded plan, ownership, acceptance criteria |
| Research as needed | `external-integration-research` | Dated provider reference, limits and unresolved questions |
| Build a slice | `feature-slice-implementation` | Patch, tests, updated knowledge |
| Prompt authoring and audits | `prompt-engineering` | Rendered fixtures, parser checks and separate operational and structural grades |
| Independent verification | `engineering-validation` | Evidence-based pass/fail and remaining risks |
| Periodic reconciliation | `documentation-reconciliation` | Corrected claims and authoritative references |
| Periodic magic-literal and contract consolidation | `magic-begone` | Inventory, evaluated findings, authorized repairs |
| Periodic structural review | `architectural-conformance` | Conformance report and scoped remediation |
| Before public exposure | `publication-readiness` | Redacted blockers, coverage and release recommendation |

Planning and research can alternate. Narrow changes need not run all stages; implementation includes local validation, while independent validation is useful for meaningful changes and reported fixes. Reconciliation and consolidation are independent maintenance passes, not mandatory work on every request. Preserve useful knowledge, decisions, evidence, and meaningful history at each relevant stage. Do not treat a skill's handoff as authorization to run another skill or take external action.

## Not part of KASE
`.agents/skills/` also holds two organization skills. KASE governs the engineering; they govern how it is organized. Use them alongside any stage above.

- `project-coordination`: how work is published, handed over and tracked on GitHub ([policy](../rules/durable-work.md)). Each stage's handoff is published to the task's issue.
- `campaign-management`: how one approved objective is built as several slices on its own branch and promoted once ([policy](../rules/campaigns.md)). The stages above apply to each slice, and independent verification applies again to the combined result.

What an agent may merge is decided there, not by a KASE skill. The classes of evidence and the results for a criterion, which validation uses, are in [Evidence and acceptance](../rules/acceptance.md).

## Operating principles
The repository is a persistent engineering knowledge base. Consult current documentation before rediscovering knowledge; check the implementation when evidence conflicts. Preserve provenance and dates, distinguish requirements from implementation, and retain superseded decisions separately. Use named values and authoritative owners; enforce shared contracts with types, generation or tests without unnecessary runtime coupling. Prioritize demonstrable risk rather than metric targets. Maintain scope and user authorization; report incomplete evidence and never claim unexecuted checks. Public release is separate from readiness review.

## Selection examples
“Document and magic begone” can invoke the two maintenance skills in separate passes; avoid mixing findings with fixes unless authorized. “Read the latest merge” normally selects engineering-validation for a requested verification, or architectural-conformance for structural review; a casual summary need not load either. “Make it public” requires separate explicit publication authorization and appropriate tools; the readiness skill never changes visibility.

See `EVALUATION.md` for static assessments and `ACCEPTANCE-TESTS.md` for independent test cases.

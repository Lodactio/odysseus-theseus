# KASE — Knowledge-Accumulating Software Engineering

Version 1.1. A model-agnostic skill collection derived from the Gameflix maintenance and development workflow. The workflow is orchestration guidance, not an automatically invoked skill. Load only the task-specific skill(s) needed.

## Installation
In Theseus, open `.agents/skills/<name>/SKILL.md` from the repository root. No installation is required. For example, `cat .agents/skills/feature-slice-implementation/SKILL.md` loads the build procedure. Use the same path pattern for the organization skills below. Revisit selection as the task changes. If a required file is inaccessible, report the gap and continue unaffected work.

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

Planning and research can alternate. Narrow changes need not run all stages. Establish the intended change, preserved behavior and unacceptable outcomes before building. Investigate root causes and validate locally, including relevant failure paths.

Meaningful changes to shared infrastructure, security, persistence, execution, context assembly or cross-component contracts require independent engineering validation before integration. Have someone other than the builder check overlapping changes together at the intended integration revision. If unavailable, report validation pending. Follow [acceptance](../rules/acceptance.md) and any additional campaign gates.

Resolve routine details within scope. If evidence invalidates the design, requirements conflict or a breaking change lacks approval, pause the affected work. Record evidence, alternatives, consequences and a recommendation for the decision owner. Continue independent work and mark the unresolved portion blocked.

Reconciliation and consolidation are independent maintenance passes, not mandatory work on every request. Preserve useful knowledge, decisions, evidence, and meaningful history at each relevant stage. Do not treat a skill's handoff as authorization to run another skill or take external action.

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

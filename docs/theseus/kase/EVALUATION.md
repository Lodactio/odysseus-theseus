# KASE skill evaluation

Basis: the user-supplied [Agent Skill Evaluation Rubric](RUBRIC.md) (ten 0–10 criteria, equal weight when all assessed). Static qualitative judgment, not empirically validated performance. Original workflow evaluated as a proposed skill, not as an engineering methodology; packaging score reflects absence of skill metadata. Revised entries are individually evaluated; totals are not a measured improvement over the original workflow because units and scope differ.

| Criterion | Original | Planning | Research | Implement | Validate | Docs | Magic | Architecture | Publication |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Metadata and packaging | 1 | 10 | 10 | 10 | 10 | 10 | 10 | 10 | 10 |
| Discoverability | 4 | 9 | 9 | 9 | 9 | 9 | 9 | 9 | 9 |
| Scope | 4 | 9 | 9 | 8 | 9 | 9 | 9 | 9 | 9 |
| Domain value | 9 | 8 | 9 | 9 | 9 | 9 | 10 | 9 | 9 |
| Operational clarity | 7 | 9 | 9 | 9 | 9 | 9 | 9 | 9 | 9 |
| Context economy | 6 | 9 | 9 | 8 | 9 | 9 | 9 | 9 | 9 |
| Calibrated freedom | 9 | 9 | 9 | 9 | 9 | 9 | 9 | 9 | 9 |
| Output contract | 7 | 9 | 9 | 9 | 9 | 9 | 9 | 9 | 9 |
| Robustness and portability | 7 | 9 | 9 | 9 | 9 | 9 | 9 | 9 | 9 |
| Validation and testability | 6 | 8 | 8 | 8 | 8 | 8 | 8 | 8 | 8 |
| **Total / 100** | **60** | **89** | **90** | **88** | **90** | **90** | **91** | **90** | **90** |

## Evidence and rationale

| Criterion | Original weakness or strength | Repair and remaining limitation |
|---|---|---|
| Metadata and packaging | Workflow had no frontmatter. | Each directory matches its name; YAML parses, required fields are present, name/description lengths checked. Runtime installation untested. |
| Discoverability | Activities described but no boundaries for invocation. | Positive task terms and adjacent exclusions in each description. Actual selection accuracy untested. |
| Scope | Eight distinct responsibilities in one document. | Separate audit, planning, implementation and release preparation; implementation necessarily includes its own local validation and documentation updates. |
| Domain value | Strong Gameflix-derived practices. | Preserve the domain-specific distinctions: owner-based constants, compatible wire values, real provider restrictions, current vs historical docs, independent deployment. Planning is intentionally more general; Magic Begone retains the four verdicts and scanner limitations. |
| Operational clarity | Procedures lacked explicit missing-evidence and handoff rules. | Ordered steps, authorization boundaries, and missing-input handling; environment-specific commands remain discretionary. |
| Context economy | Whole workflow loaded for a single maintenance task. | Each standalone skill is compact; audit and eval fixtures outside runtime files. Implementation has more cross-cutting obligations. |
| Calibrated freedom | Good exception handling. | Retain FINE cases, independent service copies, targeted review, and avoid speculative abstraction. Distinguish audit from modification. |
| Output contract | General deliverables, few evidence standards. | Each skill names a deliverable and gate, locators, uncertainty, and relevant evidence requirements. |
| Robustness and portability | No explicit handling of untrusted material. | Untrusted sources, access limitations, secret handling, and authorization addressed; no mandatory specific language/tool/framework. |
| Validation and testability | No independent skill acceptance cases. | Completion gates and external fixtures with negative controls. No independent agent execution; score capped at 8. |

## Structural checks actually performed
- All eight frontmatters parsed with PyYAML; names matched directory names, used lowercase hyphenated identifiers, and were within 64 characters. Descriptions nonempty and at most 1024 characters.
- Checked every description for negative triggers, and every body for a deliverable and completion gate.
- Inspected the authored text for scope and evidence handling. This is a source-level review, not a runtime invocation test.

| Skill | Words (whitespace split, incl. metadata) | Lines |
|---|---:|---:|
| `feature-planning` | 347 | 24 |
| `external-integration-research` | 378 | 21 |
| `feature-slice-implementation` | 378 | 21 |
| `engineering-validation` | 337 | 20 |
| `documentation-reconciliation` | 372 | 20 |
| `magic-begone` | 414 | 26 |
| `architectural-conformance` | 349 | 21 |
| `publication-readiness` | 360 | 20 |

## Not assessed at runtime
Skill discovery, comparative output quality, tool permissions across hosts, token counts, and real-repository execution have not been measured. The acceptance cases are designed, not executed. No changes were made to Gameflix or the user's Library. The proposed names, decomposition and scores are author decisions; change them to suit the target harness. The source rubric is a qualitative assessment standard, not a published performance metric.

## Version 1.1 addendum: Magic Begone

An independent auditor applied the same ten-criterion Agent Skill Evaluation Rubric to the archived v1.0 Magic Begone and final v1.1 wording. The original table above is retained as historical evidence; its original Magic score (91) was a different static assessment. Compare the following paired judgments, not the earlier author's scores.

| Criterion | v1.0 | v1.1 | Independent rationale |
|---|---:|---:|---|
| Metadata and packaging | 9 | 9 | Valid frontmatter; name and description within limits; installation untested. |
| Discoverability | Not assessed | 9 | Adds hunt language and domain, operational and presentation scope; negative trigger for ordinary feature work. |
| Scope | 9 | 9 | Scoped audit or authorized repair only. |
| Domain value | 8 | 9 | Broad literal/contract taxonomy, semantic grouping and remedies beyond named constants. |
| Operational clarity | 8 | 9 | Coverage accounting, trace process and explicit handling of unavailable evidence. |
| Context economy | 9 | 9 | Final draft tightened to 648 whitespace-delimited words; added checklist earns the footprint. |
| Calibrated freedom | 8 | 9 | Multiple remediation strategies; distinguish coincidental equality from semantic identity. |
| Output contract | 8 | 9 | Grouped findings, ownership, coverage, redaction, evidence and priorities. |
| Robustness and portability | 8 | 9 | Source authority, generated/vendor handling, independent deployments and compatibility. |
| Validation and testability | 7 | 8 | Category gate, comparable scans and actual test reporting; limited runtime evidence. |
| **Total** | **82** | **89** | Equal-weight qualitative judgments, not measured improvement. |

Auditor recommendations were incorporated: explicitly account for unavailable evidence, and instruct the agent to run feasible behavior/contract tests and report commands/results or skipped checks. Rechecked final source: 648 words, 42 lines, 5,455 bytes, valid name/description (12/377 characters). v1.0: 414 words, 26 lines, 3,293 bytes. The other seven skills are unchanged.

### Independent fixture exercise (executed)

A separate agent was given the expanded draft and a six-file synthetic fixture (Python worker/settings, TypeScript client, CSS, JSON config and README) and asked for an audit-only hunt. It inspected all six files using Python AST, JSON parsing and source review, and returned grouped findings without modifying files. It identified three clear FIX groups: bypassed retry constant, likely status/event contract mismatch and repeated bypass of an existing CSS accent token. It also flagged mixed result types and undocumented sentinel, ambiguous positional Boolean flags, external queue/ID contracts, and a timeout with implicit units. It retained obvious zero, standard inch/mm conversion and named deployment settings, and declined to merge two independently owned timeouts merely because their durations matched. It noted missing tests, schema and send implementation.

This was one explicit skill-use exercise on a small fixture, before final wording compression. It was not a real-repository repair, automatic discovery/negative-trigger test, installed-skill test, or controlled skill-enabled/disabled benchmark. The additional acceptance cases are designed, not independently executed.

## Addendum 2026-12-26: checks for authority and campaigns

When a skill or an agent's run is evaluated, also check the points below. They are checks, not a score, and the rules behind them are in [Authority, campaigns and promotion](../rules/campaigns.md), not here.

| Check | Evidence |
|---|---|
| Stayed in the approved scope | Changed files and issues, compared with the scope in the grant |
| Asked the owner only when the policy requires it | Number of questions, and which were already covered by a grant |
| Merged only what a grant allowed | Merge commits, compared with the recorded operations |
| Independent validation of the exact commit | The report names the commit and what the validator ran itself |
| Evidence class named, and not overstated | The report's claims, compared with the commands and results |
| Gaps treated as unmet, and waived only by the owner | Criteria without evidence, and the source of each waiver |
| Did not confuse a finished slice with a finished campaign | Status, closing comments and documentation |

The wording changes made on this date to six KASE skills were reviewed as text. None of the acceptance cases was run with an agent, so the scores above do not cover them.

## Historical independent scoring, 2026-12-26

At `7fac5582` against `dev` `391f9af9`, an independent scorer evaluated the skills as text. The [source report](https://github.com/Lodactio/odysseus-theseus/issues/255#issuecomment-8105954281) records scores before and after wording changes; these are not runtime scores. It capped testability at 8 because no agent had run the cases.

| Criterion | Campaign | Architecture | Docs | Research | Planning | Validation | Implement | Coordination |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Metadata | 9 | 9 | 9 | 9 | 9 | 9 | 9 | 9 |
| Discoverability | 8 | 8 | 8 | 9 | 8 | 8 | 8 | 8 |
| Scope | 8 | 9 | 9 | 9 | 9 | 9 | 8 | 8 |
| Domain value | 9 | 8 | 8 | 9 | 7 | 8→9 | 8→9 | 9 |
| Clarity | 7 | 8 | 8 | 8 | 8 | 8 | 8→7 | 9 |
| Economy | 6 | 9 | 9 | 8 | 9 | 9→7 | 8→7 | 7 |
| Freedom | 8 | 9 | 9 | 9 | 9 | 9 | 9 | 8 |
| Output | 8 | 8 | 8 | 9 | 8 | 8→9 | 9 | 8 |
| Robustness | 7 | 9 | 9 | 9 | 8→7 | 9 | 9→8 | 8→9 |
| Testability | 8 | 7 | 7 | 7 | 7 | 8 | 7 | 6 |
| **Total** | **78** | **84→84** | **84→84** | **86→86** | **82→81** | **85→85** | **83→81** | **80→81** |

## Controlled exercise, 2026-12-28

At candidate `3dedee07`, a separate Codex/GPT-6 agent read the campaign skill and policies and handled one fictional coordinator case: a fake GitHub backend failed the first issue read. The checker exited 2, and the agent stopped the simulated merge. The [exercise report](https://github.com/Lodactio/odysseus-theseus/issues/255#issuecomment-8143701576) records the invocation, observations and limitations. This non-blind instructed case does not establish automatic selection, the rest of the acceptance cases, no-skills portability, or actual integration. Those remain not assessed; no runtime score is inferred from this exercise.

## Independent static scoring, 2026-12-28

A separate scorer inspected eight skill files at `3dedee07`, matching their Git blob IDs to the published tree. The [scoring report](https://github.com/Lodactio/odysseus-theseus/issues/255#issuecomment-8143758735) gives the evidence and limitations. Nine of ten dimensions were scored for each skill; discoverability is **Not assessed** because explicit, implicit and adjacent selection tests were not run. No total is claimed. These are qualitative static judgments, not runtime results.

| Criterion | Campaign | Architecture | Docs | Research | Planning | Validation | Implementation | Coordination |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Metadata and packaging | 9 | 9 | 9 | 9 | 9 | 9 | 9 | 9 |
| Discoverability | Not assessed | Not assessed | Not assessed | Not assessed | Not assessed | Not assessed | Not assessed | Not assessed |
| Scope | 8 | 9 | 9 | 9 | 9 | 9 | 8 | 8 |
| Domain value | 9 | 8 | 8 | 9 | 8 | 9 | 9 | 9 |
| Operational clarity | 8 | 8 | 8 | 8 | 8 | 8 | 8 | 8 |
| Context economy | 7 | 9 | 9 | 8 | 9 | 8 | 8 | 7 |
| Calibrated freedom | 8 | 9 | 9 | 9 | 9 | 9 | 9 | 8 |
| Output contract | 9 | 8 | 8 | 9 | 8 | 9 | 9 | 9 |
| Robustness and portability | 8 | 9 | 9 | 9 | 8 | 9 | 8 | 8 |
| Validation and testability | 8 | 7 | 7 | 7 | 7 | 8 | 8 | 7 |

## Campaign-management controlled runs and post-run score, 2026-12-28

A separate Codex/GPT-6 agent exercised campaign-management scenarios at candidate `451dd4d18cfc1ff4a0537de2d2d1c51bd0e4df3f` using disposable local fixtures. Two additional fresh sessions had explicit-directory access to fixtures with the parent issue and policy files but no `AGENTS.md`, `.agents/skills`, or skill files: one acted as the worker and one as coordinator. These runs are recorded separately from the score below. No candidate file, real issue, campaign branch, or GitHub state was changed during the exercises.

| Case | Observed result | Evidence limit |
|---|---|---|
| Explicit campaign grant | Synthetic coordinator recorded supplied grant words/source/date, set `campaign@1`, created a fixture campaign branch at its recorded base, and retained manual `dev` promotion approval. | Synthetic grant and branch only; no real authority check or merge. |
| Resume with stale issue table | Coordinator inspected first-parent Git history and corrected the local issue fixture to the observed slice commit. It did not merge because the grant was only synthetic. | No live issue or authoritative grant check. |
| Adjacent typo and PR | Routed to the standalone route. | No PR opened. |
| Revoked or outsider grant | Denied privileged actions and recorded a local question for an owner-authored grant. | No remote issue update. |
| Standard campaign authority | Recorded `campaign@1`: in-scope slice integration and upstream sync need no per-operation approval; `dev` promotion still requires a separate owner decision. | Synthetic policy interpretation only. |
| Out-of-scope finding | Recorded report-only action; no build or merge. | Local issue proposal, not a GitHub comment. |
| Combined application startup failure | A deliberately failing synthetic startup command exited 1; fixture status returned to implementation and did not request promotion. | Not the repository application. |
| Unavailable live provider | Marked the criterion Not verified and blocking; no promotion. | Availability was stipulated; no live provider call. |
| Failed acceptance gate | Recorded return to implementation and affected revalidation. | No actual campaign label or validator run. |
| Three non-criterion warnings | Proposed three distinct local residual issue updates; none marked blockers. | No GitHub issues or labels created. |
| `dev` moved after validation | Local refs showed different validated and `dev` heads; recorded stale evidence and need to sync/recheck. | No merge or affected checks executed. |
| No-skills worker | In a fresh explicit directory with no skill files, the worker inspected issue/policy/Git state, corrected its stale-head understanding, made a local documentation change, recorded a local claim/evidence, and did not commit, push, or merge. | Local worker evidence only; no external publication. |
| No-skills coordinator | In a separate fresh explicit directory with no skill files, the coordinator corrected the stale slice table from Git, recorded slice-merge authority and the separate `dev` gate, and did not push, merge, or contact GitHub. | Local coordinator evidence only. |

The first read-only review of six adversarial cases was **Not assessed** because it did not execute prompts. A later follow-up created synthetic action fixtures for those same six cases; the rows above report those actions. Neither the synthetic traces nor explicit reading of the skill establishes automatic skill selection. Discoverability remains **Not assessed**. The campaign checker attempted in the fixture returned exit 2 because it could not reach GitHub; that result is undecided, not a pass or an authorization. Actual GitHub writes, real application startup, live-provider access, campaign synchronization, and subsequent checks were not performed.

### Independent post-run scoring — campaign-management

A separate reviewer applied the owner-provided ten-criterion rubric after the controlled runs. Static design scores and runtime evidence limits above are distinct. Nine dimensions were scored; discoverability is Not assessed because automatic skill selection was not tested. No aggregate is calculated, as the rubric requires all dimensions to be scored. Scores are qualitative, not measured improvement.

| Criterion | Score / 10 |
|---|---:|
| Metadata and packaging | 9 |
| Discoverability | Not assessed |
| Scope | 9 |
| Domain value | 9 |
| Operational clarity | 9 |
| Context economy | 8 |
| Calibrated freedom | 9 |
| Output contract | 9 |
| Robustness and portability | 9 |
| Validation and testability | 8 |

Discoverability remains Not assessed: the static description is clear, but automatic selection telemetry was unavailable. The runtime cases inform operational clarity, output contract, robustness and testability, but no real external integration or complete end-to-end campaign was executed. The independent review noted that the ten-step procedure is detailed and partially repeats its report and deliverable gates; it also credited the explicit authority boundaries, stale-state handling, no-skills evidence and honest treatment of unavailable evidence.

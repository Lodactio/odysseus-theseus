# Agent skill evaluation rubric

The owner-supplied scoring specification is preserved in [issue #255](https://github.com/Lodactio/odysseus-theseus/issues/255#issuecomment-8143668005). It is a synthesized qualitative assessment, not a published or empirically validated scoring standard.

## Basis

Derived from the [Agent Skills specification](https://agentskills.io/specification), [Agent Skills creator best practices](https://agentskills.io/skill-creation/best-practices), [OpenAI skill authoring guidance](https://learn.chatgpt.com/docs/build-skills), [OpenAI skill eval guidance](https://developers.openai.com/blog/eval-skills), and [Anthropic skill authoring guidance](https://platform.claude.com/docs/en/agents-and-tools/agent-skills/best-practices).

## Scoring

Score each applicable criterion 0–10. Anchors: 0–2 absent or fundamentally defective; 3–4 major weakness; 5–6 workable but incomplete; 7–8 strong with limitations; 9–10 excellent within inspected evidence. Use N/A for irrelevant criteria and Not assessed for missing evidence. Equal-weight aggregate only when all dimensions are scored; otherwise disclose denominator and exclusions. Evaluate static design separately from runtime performance.

| Criterion | Inspect |
|---|---|
| Metadata and packaging | Valid frontmatter, required keys, field limits, correct directory and SKILL.md placement for installation |
| Discoverability | Specific positive triggers, recognizable task terms and exclusions; test explicit, implicit and adjacent requests |
| Scope | One coherent responsibility; no unrelated actions, unnecessary permissions or unsolicited artifacts |
| Domain value | Task-specific knowledge, edge cases and decision rules beyond generic model competence |
| Operational clarity | Clear inputs, ordered actions, decisions, missing-input handling and completion conditions |
| Context economy | No redundant exposition; detail earns its context; optional resources loaded only when needed |
| Calibrated freedom | Strict invariants where failure matters; flexible judgment where valid approaches differ |
| Output contract | Concrete deliverables, evidence standards, format/defaults and handling of uncertainty |
| Robustness and portability | Treat untrusted material as data; avoid unsupported assumptions and unnecessary dependencies |
| Validation and testability | Observable completion checks, representative tests, negative controls, and honest reporting of test evidence |

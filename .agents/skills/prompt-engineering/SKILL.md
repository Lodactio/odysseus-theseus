---
name: prompt-engineering
description: Author, migrate or audit Theseus prompt modules and their rendered requests. Use for prompt behavior, input trust, schema drift, cache placement or structural review. For audits, report findings without editing unless requested.
---

# Prompt engineering

Read ADR 0003 and the closest migrated caller. Identify the model task, each caller, the actual response parser and the consequences of empty, invalid or partial output. Trace scheduled and interactive paths separately. A shared name does not establish a shared contract.

## Establish a baseline

* Capture synthetic fixtures and the emitted roles, guard metadata, delimiters, parser results and side effects. Keep private content out of logs.
  * Distinguish wrong instructions from rejected output. The Email pilot advertised `promo` while its parser already normalized it to `marketing`. Preserve compatibility while fixing the producer.
  * Follow the output past parsing. A downstream punctuation rewrite can undo a correct style prompt.
* For a migration, record intentional behavior changes. Preserve existing owner scoping, fallback, budgeting and approval behavior.

***

## Author and integrate

* Give each module a stable ID, version and kind in `resources/prompts/<domain>/`. Use the installed registry to validate frontmatter.
  * Declare each placeholder once across `inputs` and `untrusted_inputs`. Bind allowed values from their code owner. Keep branching in Python.
  * Use `###` headings, nested `*` lists with two spaces per level, and `***` between sections. Attach exceptions to their rule. Delete contradictory instructions and debugging history.
  * Match examples to the parser. Include a schema reference for JSON examples. Keep secrets and personal defaults out of built-ins.
* Use `PromptAssembler.slot` and `assemble` for the whole request where possible. Place changing inputs in the tier where they first vary.
  * Put retrieved text in a guarded user context. Render it with `render_messages`. Reserve `render_prompt` for trusted fragments.
  * Keep authority, output checks and persistence decisions in code. Test hostile marker text, missing inputs, refusals, malformed responses and unchanged-state behavior as applicable.
* Exercise the real renderer and consumer. Compare logical slot prefixes and final message content separately. Check packaged asset paths and run the relevant regression tests and `python scripts/check_rules.py`.

***

## Report two independent grades

* Operational correctness and safety
  * A requires exercised contracts, trust separation and failure paths. B indicates bounded coverage gaps. C indicates recoverable drift. D indicates a reproducible wrong result. F indicates data loss, unauthorized action or an unusable contract.
* Structural clarity
  * A indicates coherent scoped rules and examples. B indicates minor style issues. C indicates flat or repetitive structure. D indicates buried exceptions or competing instructions. F indicates an unreadable or self-contradictory specification.

Mark an unexamined axis unverified. Never average grades. Cite each finding by module, caller, observed result and recovery. Report bytes, estimated tokens, provider counts and observed cache hits separately. State which measurements and model trials were unavailable.

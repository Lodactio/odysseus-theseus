# Email prompt pilot

[ADR 0003](decisions/0003-prompt-architecture.md) defines the architecture. This page records the Email pilot, including interactive and background paths, the MCP draft helper and email-specific agent guidance. Later merges moved additional domains into `resources/prompts/` ([PROGRESS.md](PROGRESS.md) PRs #35–#44). At `dev` `3d3e6680` the library has modules under `agent/`, `calendar/`, `documents/`, `editor/`, `email/`, `memory/`, `notes/`, `organizer/`, `runtime/`, `skills/`, `tasks/`, `teacher/`, `web/`, and `workspace/`. Photo Editor server prompts are among those later migrations. Some callers still assemble prompts in Python; `src/agent_loop.py` loads registry slots without using `PromptAssembler` end-to-end.

## Trace a request

Start with `build_combined_triage_messages` in `routes/email/email_triage.py`. The same classification and calendar slots support individual calls. Python selects the slots, supplies the tag vocabulary and parses partial responses. Missing results keep their existing fallback path. The inactive automatic urgency option stays inactive.

```python
from src.prompts import PromptAssembler, render_messages
from src.prompt_footprint import prompt_footprint

assembler = PromptAssembler()
payload = assembler.assemble([
    assembler.slot("email.summary"),
    assembler.slot("email.source", email_message="Please confirm Friday."),
])
messages = render_messages(payload, merge_system=True)
parts = prompt_footprint(payload)
```

* Each registry loads UTF-8 modules once. Restart after changing bundled assets. The default registry is process-local. Callers can pass a body override when resolving a slot. User text takes precedence over adapter text. Neither can change the contract. No settings editor ships in this slice.
* Use `render_prompt` for individual trusted fragments. For untrusted content, render the entire payload so the policy and source metadata reach the consumer. Keep tool permissions and result validation in the application.
* A profile orders session modules. Dependencies must precede consumers. Duplicates and explicit exclusions fail assembly. The single-turn renderer combines static system slots and collects remaining input in one user turn. External adapters select slot IDs explicitly.
* Footprints aggregate logical slots by prompt ID without logging text. The six cumulative digests cover ordered slot identity, tier, role, trust and content. Use `first_diverging_slot` to locate a change. Rendering can add policy text, merge messages or omit slots. Measure the rendered messages separately. Backend cache reuse depends on provider serialization and execution.
* The Email schemas validate examples in CI. Runtime consumers retain their own parsers. A schema reference alone does not validate a model response.

## Reproduce the offline comparison

Run `python scripts/benchmark_prompts.py` in the pilot checkout. For the baseline, run the same script by absolute path with the working directory set to a separate checkout of `c8317da`. Both runs use a synthetic meeting request. Classification measures only the system message. Other rows measure all message bodies, including policy text, before provider serialization.

| Path | Baseline bytes | Pilot bytes | Baseline estimated tokens | Pilot estimated tokens |
| --- | ---: | ---: | ---: | ---: |
| Classification | 1,885 | 1,700 | 565 | 510 |
| Combined triage | 5,114 | 4,195 | 1,533 | 1,257 |
| Reply | 3,619 | 3,325 | 1,084 | 995 |
| Summary | 2,025 | 1,670 | 606 | 499 |

The baseline passed two of four deterministic checks. The pilot passed all four. It advertises the canonical tags, retains legacy `promo` normalization, removes the forced dash instruction and preserves reply delimiters. The reply fixture gained a separate guarded mailbox message. These measurements do not establish model accuracy, billed tokens or cache hits.

## Extend the pilot

Follow the [prompt engineering procedure](../../.agents/skills/prompt-engineering/SKILL.md). Run `python scripts/check_rules.py` and `python -m pytest tests/test_prompts_*.py` plus the domain's own tests. Use the [engineering guards](rules/engineering-guards.md) for ratchet policy. Remaining inline prompt strings, if any, should be inventoried against `resources/prompts/` before another migration slice.

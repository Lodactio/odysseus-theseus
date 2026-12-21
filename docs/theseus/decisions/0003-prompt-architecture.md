# 0003: Prompt architecture — registry, assembler and context contract (phase 7)

- **Status:** Accepted for implementation, 2026-12-20. [Email pilot and measurements](../PROMPT_PILOT.md). The original sentence that other domains remain scheduled is historical: later PRs #35–#44 migrated additional domains into `resources/prompts/`. See [PROMPT_PILOT.md](../PROMPT_PILOT.md) for the current library standing.
- **Decided by:** owner direction following the repository-wide built-in prompt audit and architecture review (adopting the ADR -> Email pilot -> KASE skill sequence, `###` headings with nested `*` lists and `***` dividers, and removal of hardcoded personal email style defaults).
- **Sources:** 2026-12-20 built-in prompt audit (~145 prompts/templates + 93 native tool schemas across ~50 files), [execution plan](../EXECUTION_PLAN.md) (Phase 7: Prompt and context engineering; Phase 9: Harness evaluation; H5 server-owned editor guidance), and existing infrastructure (`resources/skills/`, `src/prompt_footprint.py`, `src/prompt_security.py`, `src/harness/`).
- **Builds on:** [0001](0001-harness-contract.md) (harness contract and adapters), [0002](0002-transcript-and-handoff.md) (harness-neutral transcript and deterministic handoff builder).
- **Pilot code:** `resources/prompts/**/*.md`, `src/prompts/` (`registry.py`, `assembler.py`, `renderer.py`, `validator.py`, `models.py`), `src/prompt_footprint.py` integration, `scripts/check_rules.py` prompt checks, tests `tests/test_prompts_*.py`.

## Context

Phase 7 of the [execution plan](../EXECUTION_PLAN.md) requires prompt composition, variables, history, retrieval, tool schemas, budgets, and final requests to be inspectable, reproducible, editable, and versioned across harnesses. Today Odysseus has no prompt layer: roughly 145 built-in prompts and templates plus 93 native tool-schema descriptions live scattered as inline Python and JavaScript string literals across ~50 files.

The 2026-12-20 built-in prompt audit surfaced structural and operational failures that directly stem from unowned inline strings:

- **No hierarchical structure:** only one prompt in the repository (Rule 1 of `AUDIT_SYSTEM_PROMPT` in `services/memory/memory_extractor.py`) nests sub-details beneath a parent rule. Major operational prompts are single-line, zero-newline walls reaching 7.3–12.6 KB (`src/editor_style_guide.py`, `routes/editor_agent_routes.py`, `static/js/editor/nl-edit.js`, `src/email_task_intent.py`), where Python string concatenation or JS `.join(' ')` collapses intended lists and prose into flat monoliths.
- **Direct internal contradictions:** conflicting instructions sit inside the same prompt or call site across photo editor planner prompts (`routes/editor_agent_routes.py`), `TOOL_SECTIONS["bash"]` (heredoc prohibition vs. heredoc recommendation seven lines later in `src/agent_loop.py`), `_call_teacher()` (prose mentor system prompt vs. JSON-only distillation prompt in `src/teacher_escalation.py`), and `evaluate_run()` (retry addendum banning `<think>` appended onto a prompt that still requests `<think>` in `services/skills/evaluation.py`).
- **Dead and shadowed code:** ~25 KB of agent prompts in `src/agent_loop.py` are immediately overwritten by later reassignments, and `_TEACHER_ESCALATION_PROMPT` (~3.2 KB in `src/teacher_escalation.py`) has zero callers.
- **Schema drift and data-loss wording:** `routes/email/email_triage.py` prompts for `"promo"` while `CLASSIFY_ALLOWED_TAGS` only accepts `"marketing"`; `routes/memory/memory_routes.py` teaches invalid single-quoted JSON; persona-memory prompts in `services/memory/memory_extractor.py` permit returning an empty string, which wipes existing saved notes.
- **Duplication, security drift, and hardcoded personal style:** background actions in `src/builtin_actions.py` duplicate email/memory prompts without `UNTRUSTED_CONTEXT_POLICY` or `untrusted_context_message`; both `src/chat_processor.py` and `src/agent_loop.py` inject the skills catalog in different formats; and personal email quirks (`Hiya`, `--` instead of em-dash, straight apostrophes) are hardcoded in three places (`src/agent_loop.py` and `routes/email/email_helpers.py`).
- **Reverse-engineered telemetry:** `src/prompt_footprint.py` currently infers which component produced each message by matching literal text prefixes (such as `"available skills index"` vs. `"skills"`) because assembly does not preserve slot identity.

At the same time, `resources/skills/**/*.md` demonstrates that standalone Markdown files with YAML frontmatter already work cleanly in Theseus and represent the most consistent prompt corpus in the repository. Treating prompts as typed, versioned assets completes the separation between workspace, inference, harness execution ([0001](0001-harness-contract.md)), and instruction/context construction.

## Decision

1. **Markdown prompt library (`resources/prompts/`) and canonical authoring format.**
   - Built-in prompts live as plain UTF-8 `.md` files under `resources/prompts/<domain>/<name>.md` (for example `email/`, `agent/`, `domains/`, `editor/`, `research/`, `memory/`, `skills/`, `tasks/`, `personas/`, `context/`).
   - Canonical Markdown convention for built-in prompt bodies:
     - `### Heading` (three hashtags) for section headers.
     - 2-space nested `*` bullet lists (`* Rule` -> `  * Detail` -> `    * Sub-detail`) to express priority, scope, and exceptions structurally.
     - `***` horizontal rules separating top-level sections.
     - Zero shouting/emphasis crutches (`**IMPORTANT**`, `CRITICAL`, `ABSOLUTE RULE`, `IMPORTANT FORMAT OVERRIDE`, and post-hoc bug notes such as `"saw the agent do this"`).
   - Tiny 1–2 sentence runtime steering nudges (such as mid-loop recovery messages or liveness probes) live in grouped structured catalog files rather than creating dozens of two-line files.
   - Packaging: when `resources/prompts/` is introduced, it must be bundled alongside `resources/skills/` in `Odysseus.spec`, `Dockerfile`, and `build-macos-app.sh`.

2. **Typed prompt contract (YAML frontmatter) and closed `kind` taxonomy.**
   - Every prompt file is a `PromptModule` whose YAML frontmatter is the machine-readable contract and whose Markdown body is the instruction payload.
   - `PromptKind` is a closed enum:
     - `operational` — app-owned task prompts tightly bound to a code-enforced output schema or contract (for example `email.triage.classify`, `memory.extract`).
     - `behavioral` — user-selectable, stackable persona and simulation modules (for example identity/soul, pacing, cognitive modeling, narrative presentation, social navigation) composed into a session `PromptProfile` with explicit version, ordering, and compatibility metadata.
     - `domain_rule` — harness- or tool-conditional operating guidance (`domain.email`, `domain.cookbook`, `domain.workspace_coding`), moving multi-rule workflow essays out of `src/tool_schemas.py` so tool descriptions stay concise API contracts.
     - `context_wrapper` — standardized framing blocks for runtime state (`context.active_doc`, `context.datetime`, `context.untrusted_email`).
   - Standard frontmatter fields: `id`, `version`, `kind`, `role` (`system` | `user_context` | `template`), `cache_tier`, `trust_boundary` (`trusted` | `untrusted_wrapper`), `inputs` (declared `{{var}}` names), `untrusted_inputs` (declared untrusted payload slots), `output_contract` (`kind`: `json_schema` | `delimited` | `enum` | `prose`; optional `schema_ref` and `markers`), and optional `dependencies` / `compatibility` for composable `behavioral` modules.

3. **Simple `{{var}}` substitution and single source of truth.**
   - Prompt files permit only strict `{{var}}` placeholder substitution — no Jinja2 loops, conditionals, or executable expressions. Conditional inclusion belongs in Python assembler code.
   - Code-owned enums, tag lists, and schema constants (such as `CLASSIFY_ALLOWED_TAGS`) are injected via `{{var}}` from their canonical Python definitions so prompt prose and runtime validators cannot drift apart.

4. **Prompt registry (`src/prompts/registry.py`) and body-only override resolution.**
   - Resolution follows a fixed precedence order: `user override -> harness/model adapter override -> built-in resources/prompts/<id>.md`.
   - **Override immutability invariant:** user or adapter overrides may replace only the Markdown body (and strictly whitelisted behavioral metadata for `behavioral` modules). Overrides must **never** alter security or contract frontmatter (`trust_boundary`, `untrusted_inputs`, `output_contract`, `schema_ref`, or `cache_tier` promotion) on `operational`, `domain_rule`, or `context_wrapper` prompts.
   - Frontend-visible prompts (such as built-in personas and photo editor guidance) are served from the backend registry rather than maintained as drifting client-side copies.

5. **Prompt assembler, six monotonic cache tiers, and `AssembledPayload` IR (`src/prompts/assembler.py`).**
   - Assembly produces a typed `AssembledPayload` containing an ordered sequence of provenance-tagged `PromptSlot`s: `slot_id`, `prompt_id`, `version`, `source_path`, `override_source`, `kind`, `cache_tier`, `trust_boundary`, `content`, and `estimated_tokens`.
   - Six strictly monotonic cache tiers ordered from most stable to most volatile:
     1. `static` — core operating instructions.
     2. `configuration` — enabled tools, selected skills, active harness configuration.
     3. `project` — workspace/project instructions and references (for example `AGENTS.md`).
     4. `session` — persona/behavioral profile and session-specific rules.
     5. `turn` — current user request, datetime, recalled memory, RAG, per-turn retrieved context.
     6. `execution` — tool results and intermediate loop state.
   - The assembler computes cumulative SHA-256 prefix hashes and token totals at each tier boundary. Comparing Turn N against Turn N-1 identifies exact prefix retention and the first diverging slot. Actual KV-cache hits remain dependent on the inference backend; this also makes hidden cache-breakers explicit (for example, per-turn RAG tool selection in `src/agent_loop.py` causes dynamic tool sets and domain rules to behave as `turn`-tier rather than `configuration`-tier).
   - `src/prompt_footprint.py` transitions from literal string-prefix sniffing to reading `AssembledPayload` slot metadata directly.

6. **Harness and model renderers (`src/prompts/renderer.py`).**
   - Thin renderers project `AssembledPayload` into provider- or harness-specific wire formats without mutating slot provenance:
     - Standard multi-message provider format (OpenAI/Anthropic chat message arrays).
     - Single static system prompt + single dynamic user turn layout (for local models or single-turn assembly strategies).
     - External harness adapters (`src/harness/`) selecting only the slots they own (for example `behavioral`, `project`, `context_wrapper`) while excluding native tool-loop slots.

7. **Independent trust-boundary enforcement (defense in depth, not authority).**
   - Declaring `untrusted_inputs` causes the assembler to require wrapping via `src/prompt_security.py` (`untrusted_context_message` and `UNTRUSTED_CONTEXT_POLICY`), failing fast if a caller tries to inline untrusted content unguarded.
   - **Hard authority boundary:** fencing and prompt wording are defense-in-depth only; they never guarantee model compliance. Tool permissions (`src/tool_policy.py`), taint gating (`tool_gate_untrusted`), action authority (`src/agent_runtime/authority.py`), approval consumption (`src/tool_approvals.py`), and output schema validation remain independently enforced in Python code.

8. **Prompt CI and two-axis evaluation rubric.**
   - Fast deterministic static checks (integrated into `tests/` and `scripts/check_rules.py`, zero LLM calls):
     - Markdown structure checks: `###` headings, 2-space nested `*` lists, `***` dividers, maximum un-nested bullet/paragraph length, and no `//` comments inside `json` code fences.
     - Shouting-crutch checks rejecting `**IMPORTANT**`, `CRITICAL`, `ABSOLUTE RULE`, and similar emphasis crutches in migrated prompts.
     - Contract checks: every `{{var}}` is declared in `inputs:` (and no declared input is unused), every `json` example parses cleanly and validates against `output_contract.schema_ref`, prompt IDs are unique, no unreferenced dead prompt files exist, and near-duplicate similarity warnings flag copy-paste drift.
     - Inline-prompt ratchet on `.py` and `.js` files preventing new inline prompt walls while legacy prompts migrate incrementally.
   - **Two-axis evaluation rubric:** evaluate prompts independently on **Operational Correctness & Safety** (schema compliance, injection hygiene, absence of contradictions or data-loss wording) and **Structural Clarity** (Markdown hygiene, nesting, freedom from shouting). Any token-count or cache-retention claims require measured benchmarks from `AssembledPayload` / footprint telemetry rather than estimates.

9. **Removal of hardcoded personal writing preferences from built-in defaults.**
   - Built-in prompts must stay neutral defaults and must not hardcode personal stylistic quirks. Specifically, the hardcoded `Hiya` greeting, `--` em-dash replacement, and straight-apostrophe rules currently duplicated in `src/agent_loop.py` and `routes/email/email_helpers.py` are removed from built-in prompts. Personal writing conventions come solely from user-configured writing style settings.

10. **Phased rollout sequence.**
    - **Step 1 (this ADR):** Review and ratify ADR 0003.
    - **Step 2 (Email pilot + core `src/prompts/`):** Build the minimal `src/prompts/` package (`models.py`, `registry.py`, `assembler.py`, `renderer.py`, `validator.py`) with static tests, and migrate the Email vertical (`routes/email/email_triage.py`, `routes/email/email_pollers.py`, `routes/email/email_helpers.py`, `routes/email/email_routes.py`, `src/email_task_intent.py`, and email actions in `src/builtin_actions.py`). This pilot fixes the `promo`/`marketing` tag mismatch, restores untrusted fencing on background actions, removes hardcoded `Hiya`/`--` defaults, and records measured before/after token and contract benchmarks.
    - **Step 3 (KASE skill):** Distill a reusable KASE prompt-engineering and audit skill from the pilot's real lessons, codifying the two-axis rubric and canonical `###` / nested `*` / `***` standard.
    - **Step 4 (Incremental domain migrations):** Migrate Photo Editor (aligning with H5 in `EXECUTION_PLAN.md`), Agent Loop + Tool Schemas, Deep Research, Memory/Skills/Teacher, and Personas/Behavioral modules under the inline-prompt ratchet.

## Alternatives considered

- **Keep prompts inline in Python and JavaScript strings.** Rejected: implicit concatenation and `.join(' ')` produce single-line monoliths, brace-escaping obscures JSON examples, and nothing enforces contracts, uniqueness, or liveness.
- **Allow Jinja2 control flow inside `.md` prompt files.** Rejected: embedding `if`/`for` logic in text files moves testable application orchestration back into templates. Plain `{{var}}` keeps branching in Python.
- **Use three cache tiers (`static`, `session`, `turn`) instead of six.** Rejected: collapsing `configuration`, `project`, and `execution` hides exact prefix invalidation points (especially between tool-set changes, project `AGENTS.md` files, and loop-step tool outputs).
- **Allow user overrides to replace full prompt frontmatter.** Rejected: lets an override downgrade `trust_boundary`, drop `untrusted_inputs`, swap `schema_ref`, or promote volatile text into `static`.
- **Treat untrusted fencing as the security boundary.** Rejected: LLMs can still follow injected text; authorization, taint gating, approvals, and schema validation must remain enforced independently in code.
- **Keep a single combined A–F grade rubric.** Rejected: conflates presentation quality with operational correctness and safety. A neatly nested prompt that causes data loss must fail operationally regardless of formatting.
- **Big-bang rewrite of all ~145 prompts in one PR.** Rejected: too risky to review or benchmark cleanly. The Email pilot validates the architecture on a bounded vertical with real bugs first, protected by the inline-prompt ratchet.
- **Create one `.md` file per 1-sentence mid-loop recovery nudge.** Rejected: excessive file sprawl for trivial steering strings; group them in structured catalog files instead.

## Consequences

- Presentation, orchestration, harness execution, inference, and prompt/context construction each gain explicit ownership and contracts.
- Steps 1–3 make no frontend layout or redesign changes.
- `Odysseus.spec`, `Dockerfile`, and `build-macos-app.sh` will be updated to bundle `resources/prompts/` when the directory is created in Step 2.
- Behavioral changes in the Email pilot are intentionally bounded to explicit bug fixes (`promo`/`marketing`, missing untrusted wrappers in `src/builtin_actions.py`) and the owner-approved removal of hardcoded personal style defaults (`Hiya`, `--`, straight apostrophes).
- Migrating `src/prompt_footprint.py` onto `AssembledPayload` removes brittle prefix matching for every migrated path and provides real measured prefix/token diffs.

## Deferred

- **Prompt Workbench UI** (Phase 7/9 frontend milestone): browse every prompt and its callers, preview assembled payloads, diff two prompt versions, replay recorded tasks across models, benchmark token consumption and prefix retention, run behavioral regression tests, and restore previous versions.
- **User-facing behavioral module stack editor** (`PromptProfile` UI for composing interchangeable identity, pacing, cognitive-modeling, and narrative modules).
- **Exact provider-tokenizer accounting** where available (initial counts reuse existing token estimation helpers).
- **Non-Email domain migrations** (Photo Editor, Agent Loop + Tool Schemas, Deep Research, Memory/Skills/Teacher, and Personas/Behavioral modules), scheduled incrementally under Step 4 after the Email pilot and KASE skill are complete.

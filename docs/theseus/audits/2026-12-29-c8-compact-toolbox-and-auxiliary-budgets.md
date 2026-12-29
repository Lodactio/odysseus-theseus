# C8 Evaluation: Compact Toolbox, On-Demand Skills, and Auxiliary Budgets

Status: deterministic offline evaluation + **P0 `_compact_openai_tool_schema` fix** for #291 C8 (no other production code modified).
Base revision: `b063572ec1294e51ea96c841d51862825e2b422c` (audit commit `7f9670aac36aa749de568e1015b2b207720139a3`).

Scope: this document records exact offline schema measurements, structural diffs, permission checks, and auxiliary title/memory/skill-extraction context and budget traces. No live model endpoint was run in this slice; historical live observations cite [`2026-12-28-c1-local-comparison.md`](2026-12-28-c1-local-comparison.md).

## 1. Native Tool Schema Projections

Measurements use `FUNCTION_TOOL_SCHEMAS` (93 unique tools) from `src/tool_schemas.py`, `_compact_openai_tool_schema` from `src/agent_loop.py:4324`, `compact_schemas` from `src/clean_agent_preview.py:2848`, `estimate_tool_schema_tokens` from `src/generation_budget.py:85`, and `prompt_footprint` from `src/prompt_footprint.py:185`.

- **Full 93-tool inventory**

| Projection | Tools | JSON bytes (spaced) | JSON bytes (compact) | `estimate_tool_schema_tokens` | `prompt_footprint` tokens |
| --- | ---: | ---: | ---: | ---: | ---: |
| `full` (`FUNCTION_TOOL_SCHEMAS`) | 93 | 99,172 | 95,130 | 29,271 | 28,541 |
| `_compact_openai_tool_schema` (pre-fix `7f9670aa`) | 93 | 32,569 | 29,591 | 9,621 | 8,877 |
| `_compact_openai_tool_schema` (fixed) | 93 | 32,790 | 29,791 | 9,681 | 8,937 |
| `compact_schemas` (no model) | 93 | 97,597 | 93,593 | 28,811 | 28,079 |
| `compact_schemas` (`model="Ajax"`) | 92 | 95,902 | 91,943 | 28,308 | 27,584 |

- **3-tool subset (`create_document`, `manage_skills`, `web_search`)**

| Projection | Tools | JSON bytes (spaced) | JSON bytes (compact) | `estimate_tool_schema_tokens` | `prompt_footprint` tokens |
| --- | ---: | ---: | ---: | ---: | ---: |
| `full` | 3 | 4,655 | 4,415 | 1,346 | 1,324 |
| `_compact_openai_tool_schema` (pre-fix `7f9670aa`) | 3 | 1,815 | 1,641 | 516 | 492 |
| `_compact_openai_tool_schema` (fixed) | 3 | 1,879 | 1,699 | 533 | 509 |
| `compact_schemas` (no model) | 3 | 4,538 | 4,298 | 1,312 | 1,289 |

Key observations:

1. **Delta vs. earlier C8 probe**: [`2026-12-28-c1-local-comparison.md`](2026-12-28-c1-local-comparison.md) (recorded at `65f6c40d271386e2f68ecbe1472a940adfa8b21b`) measured 99,017 / 32,534 spaced bytes and 29,226 / 9,611 estimated tokens. The small increase at `b063572e` reflects C7 adding `names_only` to `manage_skills` (`src/tool_schemas.py:1176`).
2. **`compact_schemas` fallback**: `contract_builder()` (`src/clean_agent_preview.py:2826`) looks for `scripts/eval_alltools_unseen_compare.py`, which is absent in this checkout, so it returns `canonical_tools_for_mode` (a `copy.deepcopy(tools)` identity function). As a result, `compact_schemas` currently shrinks the 93-tool inventory by only **1.6%** (95,130 → 93,593 compact JSON bytes) via 21 per-tool overrides, and drops `ask_user` when `model` matches `^ajax(?:$|[-_])`.
3. **Final artifact-boundary filter**: `_compact_native_artifact_schemas` (`src/agent_loop.py:7846`) filters by tool name, preserves `preserved_names`, and specializes `inspect_media` arguments; it does not strip property keys.

## 2. Structural Loss Under `_compact_openai_tool_schema` (Root Cause of `create_document` Failure) — Fixed

Before this fix (`b063572e` / `7f9670aa`), `_compact_openai_tool_schema` (`src/agent_loop.py:4324`) recursively deleted every dictionary key literally named `"description"` or `"title"` without checking whether it is inside a JSON Schema `"properties"` mapping:

- **Pre-fix top-level key removals (stopping at removed keys): 522**
  - **515** metadata `description` keys (0 metadata `title` keys).
  - **7 real tool parameter definitions** (**4** named `title`, **3** named `description`), containing **7** nested `description` keys inside those deleted dicts.
- Non-(`description`|`title`) diffs across all 93 tools: **0**.

All 7 previously deleted parameters (now preserved):

| Tool | Schema path | Dropped parameter | `required`? | Effect |
| --- | --- | --- | --- | --- |
| `create_document` | `function.parameters.properties.title` | `title` | **yes** | **Dangling required field**: `required` remains `["title", "content"]`, while `properties` contains only `["language", "content"]`. |
| `manage_skills` | `function.parameters.properties.description` | `description` | no | Loses summary field for `add` and metadata `edit`. |
| `manage_notes` | `function.parameters.properties.title` | `title` | no | Loses note title field for `add`/`update`/delete. |
| `manage_calendar` | `function.parameters.properties.description` | `description` | no | Loses event description/notes field. |
| `draft_email` | `function.parameters.properties.title` | `title` | no | Loses optional document title field. |
| `draft_email_reply` | `function.parameters.properties.title` | `title` | no | Loses optional document title field. |
| `ask_user` | `function.parameters.properties.options.items.properties.description` | `description` | no | Loses per-option explanation field. |

This directly explains the concrete negative observation in [`2026-12-28-c1-local-comparison.md`](2026-12-28-c1-local-comparison.md): under the compact 93-tool surface, `create_document` produced arguments that failed schema validation and did not match expected fields (`Draft7Validator` still rejects a call missing `title`, even though `title` is absent from `properties`).

**Fix applied on `codex/291-c8-fix-schema`**: `_compact_openai_tool_schema` now tracks `_SCHEMA_NAME_MAP_KEYS` (`properties`, `patternProperties`, `$defs`, `definitions`, `dependentSchemas`, `dependencies`) so keys directly inside JSON Schema name maps are preserved verbatim while metadata `"description"`/`"title"` keys on schema objects remain stripped. Across all 93 built-in tools: **522** metadata `description` keys stripped (515 + the 7 nested descriptions inside the restored parameters), **0** metadata `title` keys, **0** dropped parameters, **0** dangling `required` fields, and **+221** spaced bytes / **+200** compact bytes / **+60** estimated tokens (`32,790` spaced, `29,791` compact, `9,681` est. tokens, `8,937` footprint tokens). Live Gemma re-probe remains pending.

Guards checked:

- `normalized_native_function_argument_error` (`src/tool_schemas.py:254`) handles compact-schema loss only for `pdf_extract` (source URL/path) and `inspect_media.exports` (nested `timestamp`/`output_path`). It has no recovery hint for `create_document.title` or the other 6 dropped parameters.
- `compact_schemas` (`src/clean_agent_preview.py:2848`) preserves all 7 parameters and introduces **0** dangling `required` fields across all 93 tools.

Per-tool compact-byte changes for the 21 tools modified by `compact_schemas`:

| Tool | Full (compact B) | `compact_schemas` (compact B) | Delta | Dropped props |
| --- | ---: | ---: | ---: | --- |
| `ui_control` | 5,324 | 3,752 | -1,572 | `body`, `folder`, `mode`, `uid`, `value` |
| `inspect_media` | 5,710 | 4,924 | -786 | — |
| `transcribe_media` | 2,232 | 1,613 | -619 | — |
| `manage_skills` | 2,881 | 2,589 | -292 | — |
| `extract_text` | 875 | 712 | -163 | — |
| `pdf_extract` | 841 | 684 | -157 | — |
| `generate_image` | 626 | 562 | -64 | `model` |
| `edit_image` | 1,054 | 1,016 | -38 | — |
| `write_file` | 697 | 673 | -24 | — |
| `python` | 432 | 435 | +3 | — |
| `read_file` | 529 | 562 | +33 | — |
| `manage_calendar` | 4,198 | 4,259 | +61 | `dtend`, `dtstart` |
| `web_fetch` | 970 | 1,047 | +77 | — |
| `download_attachment` | 858 | 984 | +126 | — |
| `private_browser` | 1,172 | 1,341 | +169 | — |
| `create_document` | 841 | 1,016 | +175 | — |
| `read_email` | 470 | 662 | +192 | — |
| `manage_tasks` | 3,737 | 3,936 | +199 | `scheduled_day` |
| `manage_notes` | 4,415 | 4,615 | +200 | — |
| `edit_document` | 1,041 | 1,461 | +420 | `command` |
| `suggest_document` | 885 | 1,408 | +523 | — |

## 3. C7 On-Demand Skills and Permission Preservation

- `compact_schemas` keeps `manage_skills.function.description`, `action.enum`, `names_only` (including its description), and `required: ["action"]` unchanged. It modifies descriptions on `action`, `name`, `path`, `procedure`, and `old_string`; notably `action.description` is replaced with `"view = SKILL.md; view_ref = supporting file (name + path)."` (`src/clean_agent_preview.py:2981`), omitting prose descriptions of `list`, `add`, `edit`, `patch`, `publish`, `delete`, and `search`.
- `permitted_schema` (`src/clean_agent_preview.py:6036`) filters `compact_schemas(...)` through `hard_disabled`, `tool_policy.block_all_tool_calls`, and `delegated_tool_is_blocked`; no permission gate is bypassed.
- `SAFE_ACTIONS["manage_skills"]` (`src/clean_agent_preview.py:387`) allows `list`, `index`, `view`, `view_ref`, `search`, `add`, `edit`, `patch`, and `delete`, keeping `publish` outside the preview safe-action subset.
- `do_manage_skills` (`src/tools/system.py:75`) enforces `owner=owner` on both `list`/`index` with `names_only=True` (`SkillsManager.index_for`) and `view` (`SkillsManager.read_skill_md`). Only eligible skills appear in `names_only`, with teacher-escalation drafts marked ` (draft)` (`b063572e`).
- No loss of enabled capability or owner isolation was found under `compact_schemas`. Under the fixed `_compact_openai_tool_schema`, all 7 formerly dropped parameters (including `manage_skills.description` and required `create_document.title`) and literal-value schema keywords (`default`, `examples`, `const`, `enum`) are preserved (finding #1).

## 4. Auxiliary Title, Memory, Persona, Audit, and Skill Extraction Budgets

All five paths ultimately call `llm_call_async` (`src/llm_core.py:3226`), which runs `_sanitize_llm_messages` (converting `server_task`/`server_context` and rejecting reserved `<Server Injected` / `<Server Task Input>` delimiters in `user`/`assistant`/`tool` messages) and clamps positive `max_tokens` downward via `fit_output_token_budget` and `_bound_to_model_output`.

| Path (file:line) | Prompt source | Input source & framing | Context / input cap | `max_tokens` | Timeout | Capability-derived? |
| --- | --- | --- | --- | --- | --- | --- |
| Title, spec/Ajax (`routes/chat_helpers.py:662`) | Inline system string (209 chars) | Raw `sess.history`, first `role="user"` text; plain `role="user"` | `[:500]` chars; output `< 80` chars (`fallback_session_title` `[:60]`, 6 words) | `32` (hardcoded) | `quick_llm_timeout(20, url)` (default setting 30s; 60s local) | Timeout via setting/local multiplier; `max_tokens`/char caps hardcoded; no `reasoning_effort` |
| Title, non-spec (`routes/chat_helpers.py:753`) | Inline system string (209 chars) | Raw `sess.history`, first `role="user"` text; plain `role="user"` | `[:500]` chars; output `< 80` chars | `64` (hardcoded) | `quick_llm_timeout(15, url)` (default setting 30s; 60s local) | Same as above; respects `effort_for_call` |
| Fact extraction (`services/memory/memory_extractor.py:451`) | Library `memory.extractor` + `memory.extractor_transcript` | `session.get_context_messages()`, flattened inside `untrusted_wrapper` → `<Server Task Input>` + `<Server Injected source="transcript">` | `CONTEXT_WINDOW = 6` msgs; **no char/token cap** | `4096` (hardcoded) | **Omitted** → `LLMConfig.STREAM_TIMEOUT = 300` (no `background_llm_timeout`, no local multiplier) | Only clamped down by `fit_output_token_budget`; respects `effort_for_call` |
| Persona memory (`services/memory/memory_extractor.py:678`) | Library `memory.persona_general`/`health` + `memory.persona_source` | `session.get_context_messages()`, flattened inside `untrusted_wrapper` | `CONTEXT_WINDOW = 6` msgs; **no char/token cap**; output `<= 6000` chars | `1200` (hardcoded) | **Omitted** → `LLMConfig.STREAM_TIMEOUT = 300` | Only clamped down by `fit_output_token_budget`; respects `effort_for_call` |
| Memory audit (`services/memory/memory_extractor.py:794`, `llm_call_async` at `:852`) | Library `memory.extractor_audit` + `memory.extractor_records` | All non-`keep` memories as JSON inside `untrusted_wrapper` | **No count/char/token cap** | `16384` (hardcoded) | `background_llm_timeout(120, url)` (default setting 180s; 360s local) | Timeout via setting/local multiplier; `max_tokens` clamped down; respects `effort_for_call` |
| Skill extraction (`services/memory/skill_extractor.py:137`) | Inline `SKILL_EXTRACT_PROMPT` (1,750 chars; `inline_prompt` baseline = 1) | `session.get_context_messages()`, flattened as **plain `role="user"`** (no untrusted wrapper) | `CONTEXT_WINDOW = 12` msgs; `[:500]` chars/msg | **Omitted** → `DEFAULT_MAX_TOKENS = 32768` | `quick_llm_timeout(30, url)` (default setting 30s; 60s local) | Only clamped down by `fit_output_token_budget`; timeout uses `quick` instead of `background` |

Research Discuss primer (`role="system"`, `metadata.research_spinoff_from`) handling:

- `Session.get_context_messages()` (`core/models.py:229`) projects stored Research Discuss primers to `role="server_context"` with `trusted=False`, `provenance_origin="external"`, and `tool_gate_untrusted=True`.
- `extract_and_store` and `update_persona_memory` consume `get_context_messages()`, so primers appear as `server_context: ...` inside an `untrusted_wrapper` slot (never as `role="system"`). `extract_and_store` additionally requires `_has_user_fact_evidence` (`services/memory/memory_extractor.py:240`) and `_fallback_memory_candidates` (`:183`) to match strictly on `role == "user"`.
- `auto_name_session` reads `sess.history` directly (`routes/chat_helpers.py:606`), so `role="system"` primers are skipped by `if msg.role == "user"`. However, it does not exclude `metadata.source == "slash"` user messages.
- `skill_extractor.maybe_extract_skill` discards per-message trust metadata when flattening and wraps the result in a plain `role="user"` message. Extracted skills are saved as `status="draft"` (`services/memory/skill_extractor.py:290`), preventing auto-injection under C7 defaults.

## 5. Ranked Findings

1. **P0 (FIXED offline on `codex/291-c8-fix-schema`; live re-probe pending) — `_compact_openai_tool_schema` deleted 7 real tool parameters, breaking `create_document` (`src/agent_loop.py:4324`).**
   Fixed by preserving keys directly inside JSON Schema name maps (`properties`, `patternProperties`, `$defs`, `definitions`, `dependentSchemas`, `dependencies`) while still stripping metadata `"description"`/`"title"` keys on schema objects. All 93 tools now keep 0 dropped parameters and 0 dangling `required` fields. Do not claim live `tool_surface="compact"` parity until the Gemma re-probe is run.
2. **P1 — `skill_extractor.maybe_extract_skill` lacks untrusted framing, fails on reserved delimiters, and mismatches budgets (`services/memory/skill_extractor.py:194-225`).**
   Move `SKILL_EXTRACT_PROMPT` into the prompt library, render the transcript via `trust_boundary: untrusted_wrapper` (fixing `ProviderSerializationError` on `<Server Injected`/`<Server Task Input>`), pass `background_llm_timeout` instead of `quick_llm_timeout`, set an explicit or capability-derived output cap instead of inheriting `32768`, and reconcile `_MIN_ROUNDS_OR_TOOLS = 2` with `routes/chat_helpers.py:57-59` (`tools >= 4` or `rounds >= 5 and tools >= 3`).
3. **P2 — Unbounded transcript sizes and unscaled 300s default timeouts in `memory_extractor.py`.**
   `extract_and_store` and `update_persona_memory` do not cap transcript chars/tokens, omit `timeout=` (bypassing `background_llm_timeout` and `local_llm_timeout_multiplier`), and `audit_memories` sends all non-`keep` records uncapped. `update_persona_memory` also lacks a user-only evidence gate equivalent to `_has_user_fact_evidence`.
4. **P3 — `auto_name_session` bypasses `get_context_messages()` and uses hardcoded inline prompt/caps (`routes/chat_helpers.py:606-787`).**
   Read `model_history()`/`get_context_messages()` (filtering `metadata.source == "slash"`), consider moving the 209-char prompt to the library, and note `_SPEC_TITLE_MAX_TOKENS=32`, `_TITLE_MAX_TOKENS=64`, `first_msg[:500]`, `_MAX_TITLE_CHARS=80`, and `fallback_session_title` `[:60]`. Note the spec path omits `reasoning_effort`.
5. **P3 — `compact_schemas` silently falls back to identity copy (`src/clean_agent_preview.py:2826`).**
   `scripts/eval_alltools_unseen_compare.py` is absent, so `compact_schemas` saves only 1.6% of compact JSON bytes. Its `manage_skills` override shortens `action.description` to `view`/`view_ref` only (though `action.enum` and `names_only` remain intact).
6. **P3 — Compact-schema recovery guard coverage gap (`src/tool_schemas.py:254`).**
   `normalized_native_function_argument_error` covers only `pdf_extract` and `inspect_media.exports`, not any of the 7 parameters dropped by `_compact_openai_tool_schema`.

## 6. Verification Gaps

- Offline verification only: no live inference request (including the Gemma re-probe for `tool_surface="compact"`) was executed in this slice.
- Finding #1 is fixed offline on `codex/291-c8-fix-schema` and regression-tested in `tests/test_c8_compact_toolbox_and_budgets.py`.
- Findings #2–#6 (P1–P3 auxiliary items) and live re-evaluation remain open work under #291.

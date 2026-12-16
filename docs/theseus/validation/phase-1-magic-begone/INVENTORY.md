# Phase 1 Magic Begone: baseline inventory

Mode: **audit only**. No application source was changed to produce this inventory.

| Item | Value |
| --- | --- |
| Revision | `a4b92894dbdb516a2c84cb97a64c2e4883a10204` (branch `claude/project-thread-1kn4cy`, same as `dev` at the time) |
| Date | 2026-12-16 |
| Method | Syntax-aware scan with [scan.py](scan.py) (Python `ast`, standard library only), then manual inspection of the highest-risk findings |
| Skill | [magic-begone](../../../../.agents/skills/magic-begone/SKILL.md), verdicts FIX / NAME / CONTRACT / FINE |
| Tests run | None. Per the requester, tests run after Magic Begone is complete. Phase 0 parity qualification (backlog B0) is still open, see [ARCHITECTURE.md](../../ARCHITECTURE.md). |

Reproduce with:

```
python docs/theseus/validation/phase-1-magic-begone/scan.py --json /tmp/magic-begone.json
```

## Coverage

**Scanned (407 Python files, 0 parse failures):** `app.py`, `launcher.py`, `core/`, `routes/`, `services/`, `src/`, `companion/`, `integrations/`, `mcp_servers/`. This is roughly 255k lines of backend Python.

**Not scanned:**

| Area | Reason |
| --- | --- |
| `tests/` | Test fixtures and expected values are intentionally literal. |
| `static/`, `frontend/` (about 348k lines of JS, CSS, HTML) | Covered by the no-frontend-redesign constraint in [AGENTS.md](../../../../AGENTS.md). `static/lib/` is vendored. A frontend inventory needs its own authorization. |
| `scripts/` (about 37k lines) | Build, data-preparation and SFT tooling, not runtime behavior. |
| `swift/`, `website/`, `docker/`, shell and PowerShell scripts | Outside the backend runtime; small. |
| Draft [PR #1](https://github.com/Lodactio/odysseus-theseus/pull/1) files | Scanned as they are on `dev`, but the agent round and output budget findings belong to PR #1 and are not repeated here. |

## Scanner limitations

- Categories are heuristics. "FINE: HTTP status (heuristic)" counts any integer 100–599 passed to a call, return, comparison or tuple, so it includes some non-status values.
- Literals already assigned to an `UPPER_CASE` or `_UPPER_CASE` name are excluded, as are 0, 1, -1, booleans, `None`, subscripts, slices, f-string fragments and docstrings.
- String scanning only covers short strings without spaces that appear in comparisons. Strings used as dict keys, emitted event names, SQL and JSON payload keys are not inventoried by the scanner.
- A literal count is not a defect count. The verdicts below come from reading the code at each cited location, not from the counts.
- Dynamic consumers (strings built at runtime, values read from settings or env) are not traced.

## Baseline counts

Numeric literals by heuristic category:

| Category | Count | Default verdict |
| --- | ---: | --- |
| REVIEW: other (arguments, assignments, returns) | 2,244 | Needs reading |
| FINE: HTTP status (heuristic) | 1,602 | FINE |
| REVIEW: comparison threshold | 890 | Needs reading |
| NAME: tuning keyword argument (`timeout=`, `limit=`, `max_*=` …) | 558 | Mostly NAME |
| NAME: parameter default | 278 | NAME, FIX where restated |
| FINE: unit conversion (60, 1000, 1024, 3600 …) | 255 | FINE |
| NAME: clamp bound (`min(…)`, `max(…)`) | 199 | Mostly NAME |
| FINE: HTTP status (`status_code=`) | 150 | FINE |
| FINE: arithmetic 2 | 120 | FINE |
| NAME: sleep or poll delay | 37 | NAME |

Non-FINE numeric candidates by area (top 15): `src/agent_tools` 485, `src/agent_loop.py` 484, `services/hwfit` 215, `routes/email` 182, `src/clean_agent_preview.py` 167, `src/builtin_actions.py` 112, `src/llm_core.py` 112, `src/tools` 107, `routes/gallery` 103, `routes/cookbook_routes.py` 100, `services/search` 85, `services/memory` 78, `src/deep_research.py` 72, `mcp_servers/email_server.py` 71, `routes/model_routes.py` 66. Full list in the scanner output.

Existing owners already in use: `src/constants.py` (paths, output caps, note limits, auth lengths; `core/constants.py` is a re-export shim), `src/llm_core.py` `LLMConfig` (provider timeouts, retries, default sampling), `src/settings.py` (user preference defaults), `core/platform_compat.py` (`IS_WINDOWS`, `IS_POSIX`), `src/tool_capabilities.py` and `src/tool_security.py` (tool sets), `src/agent_evidence.py` `CompletionStatus`. The codebase has 18 `Enum`/`Literal` vocabularies in scope.

## Findings

Ordered by the skill's priority: silent failure and drift first, then contracts, then readability.

### FIX: duplicated or bypassed decisions that can drift

| # | Location | Value | Evidence | Impact | Proposed owner |
| --- | --- | --- | --- | --- | --- |
| F1 | `src/config.py` `LLMConfig` vs `src/llm_core.py:181` `LLMConfig` | Two classes with the same name and conflicting defaults: stream timeout 30 vs 300, max tokens 4096 vs 32768, temperature 0.3 vs 1.0, request timeout 20 vs 30 | Runtime callers import `LLMConfig` from `src.llm_core` (`src/model_customization.py:381`, `llm_core` signatures). Within `src/config.py`, only `config.llm.default_host` and `config.llm.openai_api_key` are read (lines 195, 200); no reader of its timeout, token or temperature fields was found in scope. | A reader or future caller can pick the wrong class and silently get different timeouts and sampling. | `src/llm_core.py` `LLMConfig` stays the owner. Mark or remove the unused `src/config.py` LLM fields after confirming no dynamic or env consumer (`LLM_*` env prefix). |
| F2 | `src/constants.py:226-227` `DEFAULT_TEMPERATURE = 1.0`, `DEFAULT_MAX_TOKENS = 32768` vs `src/llm_core.py` `LLMConfig.DEFAULT_TEMPERATURE`, `LLMConfig.DEFAULT_MAX_TOKENS` | Same facts, two owners | `src/chat_handler.py:12` imports from `src.constants`; `llm_core` uses its own class | Editing one leaves the other behind | One owner (likely `LLMConfig`), with the other re-exported |
| F3 | Boolean flag parsing: 39 inline membership tests in 23 files plus `src/model_trust.py` `_TRUTHY` (an AST search done during MB4 found more than the first grep's 16) | Six different word sets: `{"1","true","yes","on"}` (17 sites), `{"0","false","no","off"}` (11), `{"1","true","yes"}` (8), `{"0","false","no"}` (2), `{"1","true","yes","on","enable","enabled"}` (2), `{"1","true","yes","y"}` (1) | e.g. `ODYSSEUS_DISABLE_MCP=on` is not honored (`src/builtin_mcp.py:89`) while `ODYSSEUS_MODEL_KEEPALIVE=on` is (`app.py:1383`) | Inconsistent operator behavior; drift on every new flag | `src/flag_values.py` with one name per set in use. **Unifying the sets is a behavior change**, so the repair keeps each site's current set; unifying needs separate approval. |
| F4 | `routes/session_routes.py:385-386` | `config.get("REQUEST_TIMEOUT", 20)` and `REQUEST_TIMEOUT or 20` restate `src/constants.py:136 REQUEST_TIMEOUT = 20` | `app.py:814` passes the constant in, so the fallback only matters if config is missing | Fallback can drift from the real constant | Import `src.constants.REQUEST_TIMEOUT` as the fallback |
| F5 | Parameter default restated as `param or N` (23 sites): `src/deep_research.py:379-382` (90, 90, 120, 3), `routes/codex_routes.py:341,682`, `routes/model_routes.py:1034`, `routes/task/task_routes.py:611`, `src/session_search.py:266,401`, `src/tools/cookbook.py:589`, `src/agent_tools/web_tools.py:2288`, `src/agent_tools/web_tools_prewave3.py:2292`, `mcp_servers/email_server.py` (10 sites, `limit` and `max_results`) | Default and fallback encoded separately | Scanner "default/fallback duplicates", each site read | Changing the default without the fallback changes behavior only for falsy inputs: a silent split | One named constant per decision, used for both the default and the fallback |
| F6 | Native output ceiling outside PR #1: `routes/history/history_routes.py:1135` `max(256, min(32768, …))` | Restates `MIN_NATIVE_OUTPUT_TOKENS` / `MAX_NATIVE_OUTPUT_TOKENS` that PR #1 introduces in `src/agent_runtime/budgets.py` | Same 256 and 32768 pair as `routes/chat_routes.py:766,1266`, which PR #1 changes | After PR #1 merges, this site is a bypassed constant | `src/agent_runtime/budgets.py` once PR #1 lands |
| F7 (FINE after review, see PLAN MB5) | `os.name == "nt"` in 16 files | Restates `core/platform_compat.py:26 IS_WINDOWS` (used in 13 files) | grep at the inspected revision | Low drift risk, but a bypassed owner | `core/platform_compat.IS_WINDOWS` |
| F10 | `APP_PORT` fallback: `app.py:1601`, `launcher.py:145`, `src/constants.py` `internal_api_base()` use `"7011"`; `companion/pairing.py` `default_port()` and `src/mcp_oauth.py` `_resolve_redirect_base()` use `"7000"` | Two different defaults for the same env var | Found during MB6. The container listens on 7000 (`Dockerfile`), the native bind default is 7011. `src/mcp_oauth.py`'s docstring says it reads APP_PORT "the same way by app.py and launcher.py", but its fallback differs. | On a native install without APP_PORT, pairing and OAuth redirect URLs point at 7000 while the server listens on 7011 | One owner in `src/constants.py`. **Changing either fallback is a behavior change** (OAuth redirect URIs are registered with providers), so this needs the requester's decision. |
| F11 | `get_setting("key", <literal>)` fallbacks across the backend (37 calls with a literal key and literal fallback) | 30 restate the value in `src/settings.py` `DEFAULT_SETTINGS`; 4 disagree with it (`research_max_tokens` 8192 vs 16384 in `services/research/research_handler.py:271` and `src/task_scheduler.py:399`; `image_gen_enabled` True vs False in `routes/chat_routes.py:4319` and `mcp_servers/image_gen_server.py:68`); 3 use keys missing from `DEFAULT_SETTINGS`. Several `except` branches restate the same value again (e.g. `skill_autosave_min_confidence` 0.85 in `services/memory/skills.py:71`, `services/skills/publication.py:22,27`). | Found during MB7. `load_settings()` merges `DEFAULT_SETTINGS`, so a fallback only applies when the key is absent from defaults, or when a caller passes its own `get_setting_fn` | Restated defaults drift silently; the disagreeing ones would surface if a key were ever removed from defaults | `DEFAULT_SETTINGS` is the owner. Repair needs `src/settings.py` (a PR #1 file) and a decision on the four disagreeing values, so it is deferred. |
| F8 | `src/agent_tools/web_tools_prewave3.py` (3,864 lines) alongside `web_tools.py` (2,712 lines) | Older copy, still imported for `PrivateBrowserTool` by `src/tool_execution.py:1566`; repeats literals such as `playlist_end = 5` | Whitespace-insensitive diff shows about 1,260 differing lines | Duplicate values can drift between the copies. Removing the copy is structural work for architectural-conformance, not Magic Begone. | Out of scope; record and hand off |
| F9 | `src/research_handler.py` and `services/research/research_handler.py` | Two diverged copies of the same handler; at line 269 one passes `max_rounds=8` and the other declares `max_rounds: int = 20` | `diff` shows divergence from line 13 | Same as F8 | Out of scope; record and hand off |

### NAME: tuning values whose rationale is not visible

These are local decisions used in one file. The repair is a named constant at the top of the owning file, with a short comment where the reason is known. The counts are the scanner's candidate counts, not confirmed defects.

| # | Kind | Representative locations | Notes |
| --- | --- | --- | --- |
| N1 | Network and provider timeouts not covered by `LLMConfig` | `src/llm_core.py:207,212` (`write=10.0`, `write=30.0`, `pool=5.0`), `src/llm_core.py:232` (first-token cap 60.0), `src/llm_core.py:1049,1080` (model discovery `timeout=8`, twice) | This is the "provider fallback and timeout precedence" owner the backlog names as the next B1 step after PR #1. The two `timeout=8` sites are one decision (FIX within the file). |
| N2 | `timeout` parameter defaults across 43 sites with 15 different values | e.g. 5, 8, 10, 15, 30, 60, 120, 180, 300 seconds | Different callers legitimately need different timeouts. Identical names with different meanings: name each per owner, do not merge. |
| N3 | `limit`, `max_items`, `max_results`, `max_chars` defaults (45 + 20 + 11 + 5 sites) | Page sizes, list caps, truncation lengths | Name per file. Values that are part of an API (query param defaults) are also CONTRACT; keep their values. |
| N4 | Deep research and agent tuning | `src/deep_research.py:350-361` (rounds 8, time 300, URLs 3, content 15000, report tokens 8192, timeouts 90/90/120, concurrency 3, window 10), clamps at 379-382 (15–3600 s, 1–12) | Combine with F5. |
| N5 | Sub-agent round caps at call sites | `max_rounds=8` in `services/skills/agent_runner.py:61,211`, `services/research/research_handler.py:269`, `src/spec_driver.py:102`, `src/clean_agent_preview.py:5672`, `src/task_scheduler.py:2392`, `src/deep_research.py:350`; `max_rounds=20` in `src/research_handler.py:269,973` | Distinct from PR #1's interactive `DEFAULT_AGENT_ROUNDS = 20`. Whether these eight are one decision needs a reading of each caller; until then, NAME per file. |
| N6 | Retry and poll delays | 37 `sleep` sites, e.g. `routes/session_routes.py:301` `(0.05, 0.15, 0.35)` | Name per file. |
| N7 | Context-shaping thresholds | e.g. `routes/session_routes.py:1269,1274` (`< 6`, `min(8, max(4, …))`) | Name per file. |
| N8 | Large-file hotspots | `src/agent_loop.py` (484), `src/agent_tools` (485), `src/clean_agent_preview.py` (167), `services/hwfit` (215) | `agent_loop.py` is 38k lines and on the native execution seam (backlog B3). Work it in small, reviewable slices. |

### CONTRACT: values shared across components, storage or protocols

Wire and persisted values must not change. Repairs add a single owner (constants or `Literal`/`Enum` types) and keep the exact strings.

| # | Vocabulary | Evidence | Notes |
| --- | --- | --- | --- |
| C1 | Tool names (`web_search`, `bash`, `private_browser`, `write_file`, `read_file`, `web_fetch`, `edit_file`, `manage_memory`, …) | `private_browser` compared 87 times in 11 files; `web_search` 66 times in 9 files; 49 comparisons in `src/agent_loop.py` alone | Tool names reach models, transcripts and stored history. `src/tool_capabilities.py` (`TOOL_CAPABILITIES`) is the natural owner. |
| C2 | Run and job status (`running`, `done`, `completed`, `failed`, `cancelled`, `pending`) | 28 equality checks in 14 files; `src/agent_runs.py` has 7 | Stored in the DB and sent to the frontend over SSE. Only `CompletionStatus` (`src/agent_evidence.py:62`) exists today. Different stores may have different status sets, so do not merge them blindly. |
| C3 | Message roles (`user`, `assistant`, `system`, `tool`) | `user` compared 111 times in 25 files; `assistant` 73 times in 13 files | External vocabulary (provider APIs). Low drift risk; FINE unless a typed owner already exists. |
| C4 | SSE event names and payload keys | Not inventoried by the scanner | The reconnaissance notes the browser is tightly coupled to SSE event names. Needs a dedicated pass with frontend agreement tests before any change. |

### FINE: retained literals

HTTP status codes (`400`, `404`, `500` …), unit conversions (`60`, `1024`, `3600`), arithmetic and format widths, `"__main__"`, URL schemes (`http`, `https`, `://`), `localhost` and `127.0.0.1` where used as loopback checks, file extensions in content sniffing, and user-facing or log text. Naming these adds no value. Identical numbers with different meanings were also left separate, for example `10000` as a prompt `max_length` (`src/request_models.py:86`) and as a hardware score adjustment (`services/hwfit/image_models.py:270`).

## Prioritized recommendations

1. **F1, F2, F4, F5**: low-risk, behavior-preserving consolidation of duplicated defaults.
2. **N1**: provider timeouts, the next B1 owner named in the backlog.
3. **F3**: name each site's accepted truthy set; unification only with explicit approval.
4. **F6**: after PR #1 merges.
5. **NAME sweep (N2–N8)**: per-file constants at the top of each file, area by area, `agent_loop.py` last and in slices.
6. **C1, C2**: typed vocabularies with exact wire values; agreement tests before any rename.
7. **F7**: mechanical.
8. **F8, F9, C4**: hand off to architectural-conformance or a dedicated, separately authorized pass.

The implementation plan that turns these into batches is a separate document.

# Phase 1 Magic Begone: implementation plan

Source: [INVENTORY.md](INVENTORY.md) (finding IDs F, N, C refer to it). Branch: `claude/project-thread-1kn4cy`. Nothing merges into `dev` or opens a PR without the requester's approval.

## Rules for every batch

1. **No behavior change.** Each extracted constant keeps the exact value and type (`90` stays `int`, `90.0` stays `float`). Wire, storage and env values are unchanged.
2. **Placement.** A value used only in one file becomes a constant at the top of that file, after the imports. A value that is the same decision in several files gets one owner, and the other files import it. Identical numbers with different meanings stay separate.
3. **Naming.** `UPPER_SNAKE_CASE`, with a unit suffix where one applies (`_SECONDS`, `_CHARS`, `_TOKENS`, `_BYTES`). A leading underscore for values that are private to the module. A one-line comment where the reason for the value is known from code or history; no invented rationale.
4. **Leave FINE literals alone.** HTTP status codes, unit conversions, arithmetic, format widths, user-facing and log text.
5. **Do not touch PR #1 files** (`routes/auth_routes.py`, `routes/chat_routes.py`, `src/settings.py`, `src/agent_tools/__init__.py`, `src/agent_runtime/budgets.py`) until PR #1 is merged or closed.
6. **One commit per batch**, so each can be reviewed or reverted alone. Large files get several commits.

## Verification for every batch

Tests are deferred until Magic Begone is complete, at the requester's direction. Each batch is still checked mechanically:

- `py_compile` on every changed file.
- `pyflakes` on every changed file, with no new undefined-name or unused-import warnings compared with the original.
- **AST equivalence**: a checker parses the original and changed file, substitutes each new module-level constant back with its literal value, and compares the two syntax trees. For a pure extraction the trees must match exactly. Any intended difference (an imported owner, F1/F3 work) is listed in the commit message.
- Rerun [scan.py](scan.py) and record before and after counts for the touched files.

After the last batch: the focused harness-boundary tests named in the reconnaissance, then the full suite, with results recorded here. Phase 0 parity qualification (backlog B0) is still the merge gate the execution plan sets for Phase 1 repairs.

## Batches

| Batch | Findings | Scope | Notes |
| --- | --- | --- | --- |
| MB1 | F2, F4, F5 | `src/constants.py`, `src/llm_core.py` `LLMConfig` defaults, `routes/session_routes.py`, `src/deep_research.py`, `routes/codex_routes.py`, `routes/model_routes.py`, `routes/task/task_routes.py`, `src/session_search.py`, `src/tools/cookbook.py`, `src/agent_tools/web_tools.py`, `mcp_servers/email_server.py` | One constant per default/fallback pair. `LLMConfig` reads its shared defaults from `src.constants` if that import is cycle-free; otherwise the reverse. |
| MB2 | F1 | `src/config.py` | Add a comment that its unused LLM timeout, token and temperature fields are not authoritative and point to `src/llm_core.LLMConfig`. Removing them changes the `LLM_*` env surface, so removal needs separate approval. |
| MB3 | N1 | `src/llm_core.py` timeouts outside `LLMConfig` | Write and pool timeouts, first-token cap, model-discovery timeout (two sites, one constant). The backlog's next B1 owner. |
| MB4 | F3 | Truthy flag parsing in 11 files | Name each accepted set once (`TRUTHY_FLAG_VALUES`, `TRUTHY_FLAG_VALUES_STRICT`, …) in one owner and import it. Each site keeps its current set. Proposing to unify them is a separate, behavior-changing decision for the requester. |
| MB5 | F7 | 16 files with `os.name == "nt"` | Import `core.platform_compat.IS_WINDOWS`, after checking for import cycles in each file. |
| MB6 | N2–N7 | `app.py`, `launcher.py`, `core/`, `companion/`, `integrations/` | Per-file NAME sweep. |
| MB7 | N2–N7 | `services/` | Per-file NAME sweep, one commit per subpackage if large. |
| MB8 | N2–N7 | `routes/` except PR #1 files | Per-file NAME sweep. |
| MB9 | N2–N7 | `src/` modules under 5k lines, excluding the large files below | Per-file NAME sweep. |
| MB10 | N2–N8 | `src/agent_tools/`, `src/tools/`, `src/agent_runtime/` | Per-file NAME sweep. |
| MB11 | N2–N8 | `mcp_servers/` | Per-file NAME sweep. |
| MB12 | N8 | `src/llm_core.py` (rest), `src/clean_agent_preview.py`, `src/builtin_actions.py` | Several commits. |
| MB13 | N8 | `src/agent_loop.py` | 38k lines on the native execution seam. Slices of a few thousand lines per commit. |
| MB14 | C1, C2 | Tool-name and status vocabularies | Typed owners (`Literal` or `str` `Enum`) with exact wire strings. Agreement tests must be written and run before this batch can merge, so it lands last. |

## Deferred or handed off

| Item | Reason |
| --- | --- |
| F6 | Depends on PR #1's `budgets.py`. Do it right after PR #1 merges. |
| F8, F9 | Duplicate module copies; removal is architectural-conformance work. |
| C3 | External provider vocabulary; FINE. |
| C4 | SSE event names couple to the frontend; needs its own authorized pass with agreement tests. |
| Frontend (`static/`, `frontend/`) | Needs explicit authorization under AGENTS.md. |
| `scripts/`, `tests/` | Out of scope for runtime behavior. |

## Progress

Recorded per batch below as work lands: commit, files, before and after scanner counts, verification results, and anything not run.

### MB1: duplicated defaults and fallbacks (F2, F4, F5)

- Files: `mcp_servers/email_server.py`, `routes/codex_routes.py`, `routes/model_routes.py`, `routes/session_routes.py`, `routes/task/task_routes.py`, `src/agent_tools/web_tools.py`, `src/deep_research.py`, `src/llm_core.py`, `src/session_search.py`, `src/tools/cookbook.py`.
- `LLMConfig.DEFAULT_TEMPERATURE` and `DEFAULT_MAX_TOKENS` now read from `src.constants` (single owner). `routes/session_routes.py` falls back to `src.constants.REQUEST_TIMEOUT`. In `mcp_servers/email_server.py` the tool-schema defaults and `arguments.get` fallbacks now share the function defaults' constants.
- Scanner, changed files only: non-FINE numeric candidates 564 → 485; default/fallback duplicates 22 → 0. The remaining one is in `src/agent_tools/web_tools_prewave3.py` (F8, handed off).
- Verification: AST equivalence SAME for all 10 files; `py_compile` passes; pyflakes messages unchanged; each module imports in a venv built from `requirements.txt`. Tests not run (deferred).

### MB2: non-authoritative LLM settings (F1)

- `src/config.py`: comment only, pointing the unused LLM timeout, token, temperature and context fields to their live owners. AST SAME.

### MB3: provider timeouts (N1)

- `src/llm_core.py`: httpx write and pool timeouts, the managed-endpoint first-token watchdog, and the Kimi Code User-Agent probe timeout (two sites, one constant) are named at the top of the file. AST SAME, pyflakes unchanged, module imports.

### MB4: boolean flag word sets (F3)

- New owner `src/flag_values.py` names the six word sets in use (`TRUTHY_VALUES`, `FALSY_VALUES`, `TRUTHY_VALUES_WITHOUT_ON`, `FALSY_VALUES_WITHOUT_OFF`, `TRUTHY_VALUES_WITH_Y`, `TRUTHY_VALUES_WITH_ENABLE`). 37 inline sets in 22 files now import them, and `src/model_trust.py` `_TRUTHY` is an alias of `TRUTHY_VALUES`. Each site keeps exactly the set it had.
- Not changed: the two sites in `routes/chat_routes.py` (PR #1 file).
- Tuple literals became frozensets. Every affected operand is a `str` (each site was read), so membership results are identical. The checker now compares `in` targets as sorted sets and recognizes a constant moved to an owner module.
- Verification: AST equivalence SAME for all 22 files; pyflakes unchanged apart from a shifted line number; every module imports, including `app`.
- **Open decision for the requester:** whether flags should all accept the same spellings (for example, `on` everywhere). Not done, because it changes behavior.

### MB5: `os.name == "nt"` (F7), not done

Replacing the runtime `os.name` check with `core.platform_compat.IS_WINDOWS` is not behavior-neutral under test: `IS_WINDOWS` is computed once at import and copied by `from … import`, while tests monkeypatch both `platform_compat.os.name` and `platform_compat.IS_WINDOWS` (`tests/test_platform_compat.py`). Importing `core` from modules that don't already do so also runs `core/__init__.py`, which imports `src.llm_core`. The expression is self-explanatory stdlib vocabulary, so F7 is reclassified FINE.

### MB6: app.py, launcher.py, core, companion, integrations

- 14 files. Named: log rotation, gzip, the 499 client-closed status, slow-request threshold, API token bounds, warmup/keepalive/sweep intervals, graceful shutdown, bcrypt's 72-byte limit (5 sites), TOTP backup codes, token sizes, SQLite busy timeout, default mail ports (Column default and fallback), migration batch sizes, cleanup windows, note reminder limits, CSP nonce size, Win32 error code, WSL PowerShell timeout, integration script defaults.
- Env-var string defaults that restated a number (`"0.75"`, `"900"`, `"7000"`) now use `str(CONSTANT)`. The checker confirms `str()` reproduces the original spelling.
- Left as FINE: launcher splash and tray-icon geometry, `/proc/net/route` parsing offsets, regex group numbers, argv indices, JSON indent, octal file modes, port range 1–65535.
- **One intended AST difference:** `core/database.py` `connect_args={"timeout": 30}` now uses `_SQLITE_BUSY_TIMEOUT_SECONDS = 30.0`, shared with two `sqlite3.connect(timeout=30.0)` calls. `sqlite3.connect` converts the timeout to a double either way. With that one site reverted to `30`, the checker reports SAME.
- New finding F10 (APP_PORT fallback 7000 vs 7011) recorded in the inventory. Values unchanged; needs the requester's decision.
- Verification: checker SAME for 13 files (plus the one recorded difference); pyflakes unchanged; every module imports.

### MB7: services

- 27 files. Cross-file owners: `services/hwfit/models.py` now owns `DEFAULT_QUANT_BPP`, `KV_GB_PER_ACTIVE_B_PARAM_TOKEN` and `MIN_HALVED_CONTEXT` (imported by `fit.py` and `profiles.py`); `services/memory/skill_format.py` owns `DEFAULT_SKILL_CONFIDENCE` (imported by `skills.py`). Within-file duplicates fixed include the 0.50/0.78 fit-ratio thresholds (used in two places in `fit.py`), the search result-count sentinel that equalled its default, the TTS cache cap, and the content cache TTL.
- Left as FINE: piecewise scoring curves and formula coefficients used once (hwfit quality/speed/memory curves, image-model size formulas, search ranking adjustments, publication sort weights), the Apple unified-memory fraction table, WAV encoding constants, separator widths, regex group numbers.
- Not changed: `get_setting(...)` literal fallbacks; recorded as new finding F11 and deferred.
- Scanner, changed files only: non-FINE numeric candidates 443 → 251.
- Verification: checker SAME for all files (it now resolves relative imports and accepts read-only dict constants); pyflakes unchanged; every module imports.

### MB8a: routes, part 1

- 33 route files plus `src/constants.py`: email routes, helpers and pollers, device flow, sessions, tasks, research, shell, documents, history, memory, notes, hwfit, codex and the smaller route modules get per-file constants.
- Cross-file owners: `src/constants.py` owns `DEFAULT_IMAP_PORT` and `DEFAULT_SMTP_PORT` (`core/database.py` and the email routes import them); `routes/device_flow.py` owns the poll interval, slow-down step and code lifetime (Copilot and ChatGPT subscription routes import them); research request bounds come from `src.deep_research`; skills and backup routes import `DEFAULT_SKILL_CONFIDENCE`.
- Not changed: `routes/chat_routes.py` and `routes/auth_routes.py` (PR #1 files).
- Scanner, changed files only: non-FINE numeric candidates 425 → 110.
- Verification: checker SAME for every file; pyflakes unchanged apart from a shifted line number; every module imports.

### MB8b: routes, part 2

- 7 files: `model_routes.py`, `cookbook_routes.py`, `cookbook_helpers.py`, `cookbook/endpoint_registration.py`, `chat_helpers.py`, `calendar_routes.py`, `editor_agent_routes.py`.
- Cross-file owners: `src/constants.py` now owns `OLLAMA_DEFAULT_PORT = 11434` (model routes, cookbook routes and helpers, endpoint registration; the string form `"11434"` in `cookbook_helpers.py` is `str(OLLAMA_DEFAULT_PORT)`). `cookbook_helpers.py` owns `TMUX_HISTORY_LIMIT`, which the tmux launch command in `cookbook_routes.py` now interpolates.
- Named: model-list refresh bounds and per-category defaults, list/probe/ping timeouts, empty-list backoff, Featherless paging; SSH/SCP/tmux launch timeouts (each pair of duplicated launch blocks shares one name), GPU busy thresholds, Hugging Face "latest that fit" sizing, output tail lengths, response cache lifetimes; session auto-title settings, stream-idle polling, memory extraction cadence, skill-extraction complexity thresholds; CalDAV and event-parse settings; image-editor sampler steps, aspect tolerance and bridge limits.
- Finding for the requester: the GPU "busy" free-memory threshold differs between the two Apple Silicon probe paths (0.2 in `_probe_apple_unified_memory`, 0.5 in the fallback path). Kept as two names with their current values.
- Left as FINE: argv/part counts, chr() codes in PowerShell quoting, unit conversions, regex group numbers, quantization byte-per-parameter factors, clock arithmetic in calendar parsing, aspect presets.
- Checker: now inlines a constant that existed before the change when its value is unchanged, follows constants renamed on the way to an owner, accepts `str(CONSTANT)` and named-constant references, folds constant f-string fields, and prints the AST difference with `--show`. Re-run from the baseline `a4b9289` over every file changed so far: SAME apart from the recorded `core/database.py` difference.
- Scanner, changed files only: non-FINE numeric candidates 282 → 131.
- Verification: checker SAME for all files; pyflakes unchanged apart from shifted line numbers; every module imports.

### MB9a: src modules, part 1

- 30 `src/` modules: deep research, research handler, AI interaction tools, task scheduler, chat processor, tool execution, containment, context compactor, editor agent model, ChatGPT subscription, spec router, tool-routing experiment, document actions, model discovery, capability readers, integrations, uploads, document processing, RAG vector store, web recovery budget, email/calendar settlement, background tool jobs, search passages, editor style guide, MCP manager, memory provider, session actions, cookbook serve lifecycle, Real-ESRGAN wheel builder.
- Cross-file owners: `src/constants.py` now also owns `LM_STUDIO_DEFAULT_PORT`, `VLLM_DEFAULT_PORT` and `SGLANG_DEFAULT_PORT` (capability readers, model discovery, model routes). `src/research_handler.py` imports the stage-timeout and concurrency bounds from `src/deep_research.py` inside the function that already imported it lazily, so import order is unchanged.
- Named: per-stage LLM temperatures, output budgets and timeouts; research evidence gates; scheduler loop delays and intervals, deferral and stall windows; memory retrieval relevance gates; bridge polling; containment release grace; compaction thresholds; discovery parallelism; truncation lengths.
- Left as FINE: argument-count checks, DNS label limits, clock arithmetic, retrieval score weights used once, HTTP 529 (router busy).
- Not changed: `get_setting(...)` literal fallbacks (F11).
- Scanner, changed files only: non-FINE numeric candidates 566 → 334 (the rest are FINE by the rules above).
- Verification: checker SAME for every file (it now also normalizes `str(<number>)` on the old side); pyflakes unchanged apart from a shifted line number; every module imports.

### MB9b: src modules, part 2

- 32 smaller `src/` modules: per-file timeouts, retrieval top-k defaults, truncation limits, polling intervals and thresholds.
- Cross-file owner: `src/constants.py` owns `MAX_CHAT_MESSAGE_CHARS = 50000` (chat request model and chat helpers). `routes/chat_routes.py` restates the same bound but is a PR #1 file, so it is left for later. `src/model_context.py` uses `OLLAMA_DEFAULT_PORT`.
- Left as FINE: `src/visual_report.py` SVG layout geometry, Pydantic `Field` bounds in `src/request_models.py` other than the shared chat bound, WebSocket opcodes and frame limits, sRGB conversion constants, model architecture parameters, file-format magic offsets, port range checks.
- Verification: checker SAME for every file; pyflakes unchanged; every module imports.

### MB10: agent tools and runtime

- 31 files in `src/agent_tools/` (14) and `src/tools/` plus `src/agent_runtime/` (17). Not touched: `src/agent_tools/__init__.py`, `src/agent_runtime/budgets.py` (PR #1), `src/agent_tools/web_tools_prewave3.py` (F8).
- Cross-file owners: `src/agent_tools/ocr_engine.py` owns `OCR_DEFAULT_MIN_CONFIDENCE` and `OCR_MAX_RESULTS` (media tools import them); `src/agent_runtime/resources.py` owns `MAX_LAUNCH_RUNTIME_SECONDS` (process resources import it, since launch validation compares the two); `src/tools/cookbook.py` uses `OLLAMA_DEFAULT_PORT`; `src/tools/system.py` uses `DEFAULT_SKILL_CONFIDENCE` through its existing lazy import.
- Named: web search/fetch/PDF/YouTube timeouts and caps, ffmpeg/ffprobe timeouts and frame-sampling values, OCR and PDF page caps, JPEG qualities, document repair-hint limits, bridge and host-shell timeouts, editor bridge waits, cookbook state/launch/tail/Hugging Face timeouts and limits, calendar and notes defaults, research and search caps.
- Candidate owners not done: reminder-dedup scan limit 25 (calendar and notes tools), API token size 32 (admin tools and API token routes), 10000-char chat response cap (session and model-interaction tools).
- Findings (values unchanged): agent-tool API tokens lack the `ody_` prefix and owner that route-created tokens have; web search reports a fixed `elapsed_s: 30`; percent-decoding passes are 4 in `owned_resources` and 3 in `system.do_app_api`; two cookbook command previews disagree on `>` vs `>=` 140 for the ellipsis; several error texts restate limits that are now constants.
- Verification: checker SAME, pyflakes unchanged, every module imports. Candidates for changed files: agent tools 345 → 175.

### MB11: MCP servers

- 4 files: `image_gen_server.py`, `memory_server.py`, `rag_server.py`, `email_server.py` (reusing the MB1 block).
- Cross-file owner: `email_server.py` now imports `DEFAULT_IMAP_PORT` and `DEFAULT_SMTP_PORT` from `src.constants`; the implicit-TLS IMAP port, STARTTLS port and legacy fallback port get their own names.
- Candidate owners not done: default image size `"1024x1024"` and size sets (AI interaction, gallery routes, image server); memory search threshold 0.05 and cap 20 (four files); AI reply temperature 0.7 / 1024 tokens (email server, pollers, routes).
- Findings (unchanged): in `email_server.py` the `SCHEDULED_EMAILS_DB` import fallback uses `DATA_DIR` before it is assigned (dormant); the image server's "timed out (300s)" text is not tied to its timeout constant.
- Verification: checker SAME, pyflakes unchanged, every module imports.

### MB12: llm_core, clean_agent_preview, builtin_actions

- `src/llm_core.py` (44 names: degenerate-stream guard, httpx pool limits, response cache, local router and MLX sampling, Anthropic settings, context-recovery attempts and trim fractions; `OLLAMA_DEFAULT_PORT`), `src/clean_agent_preview.py` (about 90: truncation lengths, editor batch size, browser loop guards, per-renderer list defaults, preview HTTP timeouts, token caps, wall-time bounds, history compaction caps, recovery limits), `src/builtin_actions.py` (63: task deferral, subprocess timeouts, memory consolidation, auto-translate, calendar classification, sender signatures, email urgency settings).
- Candidate owner not done: agent round ceiling 200 (`clean_agent_preview`, `routes/auth_routes.py` (PR #1), `src/settings.py` comment). The email urgency tier scale (0–3) is a stored vocabulary and moves to MB14.
- Findings (unchanged): some user-facing strings restate constants ("truncated at 8000 characters", "at most 12 high-impact suggestions", `ConnectTimeout=10`).
- Verification: checker SAME, pyflakes unchanged, every module imports. Candidates: llm_core 105 → 60, clean_agent_preview 167 → 54, builtin_actions 112 → 34.

### MB13: agent_loop

- `src/agent_loop.py`, whole file in one pass: 165 private constants in one grouped block after the imports, about 200 sites. Groups: explicit-request parser defaults, client runtime context limits, tool-output summary caps, recent-context lookbacks, skill injection, media/web/artifact recovery, per-call LLM settings, route trimming budgets, loop guards and nudge caps. `11434` uses `OLLAMA_DEFAULT_PORT`.
- Findings (unchanged): the artifact-completion nudge cap is 3 at four sites but 2 on the unchanged-tool-result path (kept as two names); synthesis fallback calls use differing temperatures and token caps for similar jobs.
- Left as FINE: one-off intent-classification heuristics and ranking weights, clip pairs derived arithmetically (317/320, 3197/3200), calendar arithmetic, regex groups, `// 4` token estimates. `get_setting` fallbacks left for F11.
- Verification: checker SAME, pyflakes unchanged, module imports. Candidates 484 → 287.

### Test run after MB13

- Full suite (`pytest -n 4`, 20,625 tests) on the branch and on the baseline `a4b9289` in this container: baseline 207 failed / 20,191 passed; branch 206 failed / 20,192 passed, with no test failing on the branch that passes on the baseline. The shared failures are environmental here (no `node_modules` for browser tests, outbound network blocked).
- Seven tests pinned literal source text that is now a named constant (for example `"usable_vram = vram_gb * 0.90" in source`). Each now asserts the new expression and the constant's value, so the pinned number is still checked.
- `scripts/generate_env_reference.py` now renders `str(NAMED_NUMBER)` env defaults as the string they evaluate to, so `website/configuration-reference.md` is unchanged.
- Findings from two read-only audits (squashed limits, split values) are in [FINDINGS.md](FINDINGS.md), grouped into the five categories the owner asked for.

### MB14: implicit contracts (statuses, urgency tiers, tool names)

- Status vocabularies shared across files now have one owner per store, as plain `str` constants plus a frozenset of the store's states (plain strings, not `Enum`, so set membership and hashing are unchanged): shell jobs in `src/bg_jobs.py`; research jobs in `src/research_handler.py`; cookbook tasks in new `src/cookbook_states.py`; skill lifecycle in `services/memory/skill_lifecycle.py`; scheduled tasks and runs in new `src/task_states.py` (import-free, used by `core/database.py` column defaults). Importers spell sets out from the imported constants.
- Email urgency tiers 0–3 are named in `src/builtin_actions.py`.
- Tool names: instead of replacing several hundred readable literals with constants, `tests/test_tool_name_vocabulary.py` checks that every string compared against a tool-name expression is a registered tool or a listed alias with its reason. It found no misspellings.
- One cookbook site kept its literal because a test pins the source text.
- Verification: checker SAME for every file; pyflakes unchanged apart from line numbers; every module imports; full suite identical to the baseline (same failing test ids, all environmental).
- Inconsistencies found are recorded under I2 in [FINDINGS.md](FINDINGS.md).

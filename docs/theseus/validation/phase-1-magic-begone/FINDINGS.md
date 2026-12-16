# Magic Begone: findings

Findings from the inventory, batches MB1–MB13 and two read-only audits run after them (squashed limits, and values that should agree). They are grouped by the five categories the project owner asked for. An item can appear in two categories when it fits both; the detailed entry is in the first.

Every item was confirmed by reading the code path.

**Status (2026-12-16):** the owner chose to fix the latent bugs and squashed limits now and leave the split-value choices for review. Fixed, one commit per item or group, each with a focused `tests/test_mb_fix_*.py` test: B1–B12, S1–S10 and the cookbook terminal-status skip set from I2. Two judgment calls in those fixes: direct (inline) research calls keep the 300 s default while background runs take their budget from the run timeout, and heavy research generations make one attempt rather than three. S11 is not fixed because the settings UI bounds live in `routes/auth_routes.py`, a PR #1 file. Still open for the owner: the split values V1–V12 (V1, V3 and V8 were resolved as part of B1, B10 and B9; the scheduler's `research_max_tokens` fallback in V6 was resolved by S8), the duplicated definitions D1–D9 and the remaining status inconsistencies in I2. Names are exact; line numbers are left out because the refactor moved them.

**Split values settled (2026-12-16):** the owner picked one value for each remaining split. Values that depend on the model or the hardware became settings, following the owner's guidance that this is enthusiast software and inference changes fast.

- V2: email reply temperature is the `email_reply_temperature` setting (default 0.7), read by every reply path through `src.email_reply_stream.email_reply_temperature()`. Retries keep their own value. It is in the new Email AI card.
- V4: email summary output budget is the `email_summary_max_tokens` setting (default 8192), read through `routes.email.email_helpers.email_summary_max_tokens()`. It is in the Email AI card.
- V5 was a naming mistake from MB, not a split. The document and note constants named `_TITLE_*` configure junk classification, field detection and reminder persona rewrites. They are renamed `_CLASSIFY_*`, `_JUNK_CLASSIFY_*` and `_REMINDER_*`, with their values unchanged.
- V6 and V7: the fallbacks read `DEFAULT_SETTINGS`, including the chat route's image-generation check.
- V9: memories recalled is the `memory_recall_count` setting (default `MEMORY_RECALL_COUNT` = 5). The Memory panel's new Recall Memories card sets it per user, and `src.chat_processor.memory_recall_count()` resolves it for chat and the debug route.
- V10: one artifact-completion nudge cap, the `agent_artifact_completion_nudges` setting (default 3), in the Agent card.
- V11: one `MAX_PATH_UNQUOTE_PASSES = 3` in `src/constants.py`. It stays a constant because it is a security guard, and 3 passes is the stricter of the two old values.
- V12: tool output sent back to the model scales with the model's context window: 2% of the window at 4 characters per token, never below the old 10,000-character cap. The `tool_output_max_chars` setting (0 = scale) fixes it instead. `src/tool_output_limit.py` owns this, and background jobs use the same cap.
- S11: the skills card now states its maximum of 12.

Next: an audit of the remaining token, timeout and character limits (about 76, 266 and 202 named values) that sorts each one into a setting, a value derived from the model, or a constant.

Reading guide: a **squashed limit** is a generous setting or default cut short by a smaller timeout or cap further down the same call path. A **split value** is one decision written as two different numbers. Following the owner's guidance, a split is treated as one drifted decision unless code or comments show the difference is deliberate.

## 1. Duplicated definitions

Different subsystems independently defining the same concept.

| # | Concept | Where | Proposed owner |
|---|---|---|---|
| D1 | `LLMConfig` | Two classes with the same name and conflicting defaults in `src/config.py` and `src/llm_core.py` (inventory F1). The `src/config.py` fields are now marked non-authoritative (MB2) | Remove or re-export the `src/config.py` copy |
| D2 | Default temperature and max tokens | `src/constants.py` and `LLMConfig` (F2). Done in MB1: `LLMConfig` now reads the `src/constants.py` values | Done |
| D3 | Research handler | Two diverged copies: `src/research_handler.py` and `services/research/research_handler.py` (F9) | Architectural pass |
| D4 | Web tools | `src/agent_tools/web_tools_prewave3.py` beside `web_tools.py`, still imported for `PrivateBrowserTool` (F8) | Architectural pass |
| D5 | Manual session compaction route | `POST /api/session/{id}/compact` defined in both `routes/session_routes.py` (wins) and `routes/history/history_routes.py` (shadowed, dead) | Delete the shadowed copy |
| D6 | Email urgency triage | Two implementations, in `routes/email/email_pollers.py` and `src/builtin_actions.py`, with different prompts, scales and budgets | One triage module in `builtin_actions` |
| D7 | API token minting | `routes/api_token_routes.py` and `companion/pairing.py` mint `ody_` + token with an owner; `src/agent_tools/admin_tools.py` mints without the prefix or owner | One `mint_api_token()` helper |
| D8 | Boolean flag words | Six different word sets in 39 places (F3). MB4 gave each set one name in `src/flag_values.py` without changing which words each site accepts | Decide whether every flag accepts the same words |
| D9 | Same value, copied | Memory search threshold 0.05 (4 files) and explicit-search cap 20 (3 files); agent round ceiling 200 (4 places, two in PR #1 files); reminder-dedup scan 25 (calendar and notes tools); API token size 32 (3 files); default image size `"1024x1024"` and size sets (3 files); email attachment text 6000 (3 files) | One owner each, imported elsewhere |

## 2. Implicit contracts

Raw strings connecting components without a shared definition.

| # | Vocabulary | Notes |
|---|---|---|
| I1 | Tool names (`web_search`, `private_browser`, `bash`, `write_file`, …) | Compared hundreds of times across files; they reach models, transcripts and stored history. MB14 added `tests/test_tool_name_vocabulary.py`: every string compared against a tool-name expression must be a registered tool (capability registry, schemas, bundled MCP servers) or a listed, explained alias. No typos found; the stale router aliases (`mark_email_state`, `list_files`, …) are now listed with reasons. The literals stay as plain strings, since they read clearly and the test catches misspellings |
| I2 | Run and job statuses | MB14 gave each store one owner: `src/bg_jobs.py` (shell jobs), `src/research_handler.py` (research jobs), `src/cookbook_states.py` (cookbook tasks), `services/memory/skill_lifecycle.py` (skills), `src/task_states.py` (scheduled tasks and runs). Inconsistencies found, values unchanged: cookbook downloads finish as "completed" on the server but the browser stores "done"; the cookbook lifecycle's skip set for scheduled stops ({stopped, ended, killed, crashed}) is narrower than the routes' terminal set, so a task already in error, failed or done still gets a stop attempt; the cookbook tool's ranking table accepts "canceled", "cancelled" and "finished", which the server never writes; shell jobs finish as "done" but the host-bridge job protocol uses "completed"; one-shot tasks end "completed" while runs end "success"; the `TaskRun.status` column comment lists only running, success and error |
| I3 | Email urgency tiers 0–3 | MB14 named the tiers in `src/builtin_actions.py` (`_URGENCY_TRIVIAL` … `_URGENCY_URGENT`, still ints) |
| I4 | SSE event names and payload keys | The browser depends on them. Needs agreement tests between backend and frontend before any change |
| I5 | User-facing text that restates a limit | "truncated at 8000 characters", "at most 12 high-impact suggestions", "at most 12 page numbers", "timed out (300s)", "up to 160 characters", `ConnectTimeout=10`. The numbers are now constants, but these strings will not follow a change |

## 3. Configuration masquerading as implementation

Timeouts, limits, thresholds and behavioral parameters buried in functions.

- **Done in MB1–MB13:** 184 files now carry their timeouts, limits, thresholds, retry counts, token budgets and cache lifetimes as named constants at the top of the file, or import them from one shared owner. Shared owners added include `src/constants.py` (model-server ports, mail ports, chat message cap), `src/flag_values.py`, `routes/device_flow.py`, `services/hwfit/models.py`, `src/agent_tools/ocr_engine.py` and `src/agent_runtime/resources.py`. See [PLAN.md](PLAN.md) for the per-batch log.
- **Still hidden from the user:** these limits decide behavior that users can tune elsewhere, but are themselves only constants or environment variables:
  - the 60 s first-token watchdog for local and private endpoints (`_MANAGED_STREAM_FIRST_TOKEN_TIMEOUT_SECONDS`, environment only); see S5;
  - the skill injection cap of 12 (`_SKILL_MAX_INJECTED_CAP`), not shown in the settings UI;
  - the 300 s default research time and the research timeouts used by scheduled jobs; see S1 and S8.
- **`get_setting` fallbacks (F11):** 37 calls restate a settings default as a literal. 30 agree with `DEFAULT_SETTINGS`, the rest disagree (see V6, V7). Proposed: all of them read the default from `DEFAULT_SETTINGS`.

## 4. Inconsistent values

Multiple implementations of the same rule disagreeing with one another.

### Split values

| # | Concept | Values | Proposed single value |
|---|---|---|---|
| V1 | App port fallback | 7011 in `app.py`, `launcher.py`, `internal_api_base()`; 7000 in `src/mcp_oauth.py` and `companion/pairing.py` | `DEFAULT_APP_PORT = 7011`; the container sets `APP_PORT=7000` (see B1) |
| V2 | Email AI-reply temperature | 0.3 when the manual reply streams; 0.7 for the non-streamed reply, background draft and MCP reply | 0.7 |
| V3 | Email body sent to the reply model | 6000 in three places; 12000 for background drafts, whose own comment says they should be "lightweight" | 6000 |
| V4 | Email summary output budget | 8192 tokens manually; 16384 for scheduled summaries, same prompt | 8192 |
| V5 | Session, document and note titles | Temperature 0.3 / 0.1 / 0.7, tokens 64 / 200 / 200, timeout 15 / 30 / 30, longest title 80 / 50 | 0.3, one owner in `routes/chat_helpers.py` |
| V6 | `research_max_tokens` fallback | 8192 in two places; 16384 in settings and the main handler | 16384 from settings |
| V7 | `image_gen_enabled` fallback | True in six places; False in settings | False from settings |
| V8 | Apple Silicon GPU "busy" | Below 20% free on one probe path, below 50% on the other; both measure available unified memory | 20% (50% marks idle Macs busy) |
| V9 | Memory recall count | 8 in `src/memory.py` and `src/memory_vector.py`; 5 in `src/memory_provider.py` and the chat processor. The debug route says it mirrors chat but uses 8 | Pick 5 or 8 once |
| V10 | Artifact completion nudges | Cap 3 at four sites, 2 on the unchanged-result path, same counter | 3 |
| V11 | Percent-decoding passes for the same path | 4 in `owned_resources`, 3 in `tools/system.py` | 3, shared |
| V12 | Output fed back to the model | 16000 in `src/bg_jobs.py`, 10000 (`MAX_OUTPUT_CHARS`) elsewhere | 10000 |

Deliberately different (left alone): GPU busy thresholds per vendor, SSH vs local tmux kill timeouts, email reply retry settings, fast vs full reply budgets, bounded preview round limits, per-call model-list probe timeouts, automatic (4) vs manual (6) compaction minimum.

### Squashed limits

| # | Generous value | Squashed by | Proposed fix |
|---|---|---|---|
| S1 | `research_run_timeout_seconds` 1800 (or more, or no cap) | Chat research starts with the 300 s default `max_time`; the research panel is capped at 1800 | Default `max_time` from the setting, minus a margin for the report (see B3) |
| S2 | Research panel "Auto" rounds ("let the AI decide") | `min_rounds = max_rounds - 2` = 18, so the stop check never runs before round 18 | Use the normal minimum of 2 for Auto (see B4) |
| S3 | `research_max_tokens` 16384 | 180 s fixed timeout for the report and synthesis calls, retried 3 times | Derive the timeout from the token budget or the time left; one retry |
| S4 | Any requested output budget | `_QWEN_NATIVE_MAX_TOKENS` 1024 applied with `min()` for local Qwen native models | Use 1024 only when no budget was given (see B2) |
| S5 | `agent_stream_timeout_seconds` 300 (raisable) | 60 s first-token watchdog on local and private endpoints | Scale it with the stream timeout, or make it a setting |
| S6 | `agent_stream_timeout_seconds` 300 | `_SYNTHESIS_TIMEOUT_SECONDS` 60 at four fallback-summary sites, while sibling calls use the stream timeout | Use the same `max(90, stream timeout)` at all sites |
| S7 | Web search fetches 5 pages of up to 3000 chars | Agent loop compacts the result to 3200 chars and drops page content for every model | Compact only for small models, or skip fetching pages that will be dropped |
| S8 | Research timeout settings | Scheduled research passes fixed rounds and time and none of the timeout settings | Pass the resolved settings as chat research does |
| S9 | `research_planning_timeout_seconds` 90 | Plan preview uses 30 s, chat research query uses 15 s | Read the settings there too |
| S10 | Run output budget; the code's own comment says full rewrites must not be capped at 2048 | Artifact-body recovery uses 2048 tokens | Use the run's budget |
| S11 | `skill_max_injected` setting | Silently capped at 12 | Show the bound in the settings UI |

Suspected, not confirmed: output reserve capped at 2048 when input is trimmed; 128-token direct-answer and stop-check budgets with reasoning models; Python timeout 3600 server-side vs 900 through the TUI bridge; scheduled agent tasks default to 4096 output tokens; research browser-fallback pages capped at 10000 below the 15000 content cap; `agent_max_rounds` ignored for coding turns.

## 5. Latent bugs

Defects found while reading values in context. Values are unchanged.

| # | Bug | Effect |
|---|---|---|
| B1 | In Docker, the app listens on 7000 but `internal_api_base()` falls back to 7011, because `APP_PORT` is not passed into the container (V1) | Agent tools that call the app over loopback fail inside the container unless `ODYSSEUS_INTERNAL_BASE` is set |
| B2 | Local Qwen native models are capped at 1024 output tokens whatever the caller asks for (S4). The router branch next to it was already fixed for the same bug | Replies, reports and file writes from those models stop early |
| B3 | Chat research ignores `research_run_timeout_seconds` (S1) | Raising the setting does nothing |
| B4 | Research "Auto" never lets the model stop early (S2) | Auto runs until the time limit |
| B5 | Duplicate compaction route (D5) | The history copy is dead code that looks live |
| B6 | Agent-tool API tokens have no `ody_` prefix and no owner (D7) | Tokens differ by creation path; stored prefixes differ in kind |
| B7 | `mcp_servers/email_server.py`: the `SCHEDULED_EMAILS_DB` import fallback uses `DATA_DIR` before it is assigned | NameError if that import ever fails (dormant) |
| B8 | `web_search` reports `elapsed_s: 30` on completion instead of the measured time | Misleading progress data |
| B9 | Apple Silicon fallback probe marks a GPU busy below 50% free (V8) | Idle Macs can show as busy |
| B10 | Background email drafts send twice the body the "lightweight" comment intends (V3) | Slower, costlier drafts |
| B11 | `routes/webhook/webhook_routes.py` `_DELIVERY_TIMEOUT_SECONDS` is used for a `/models` probe, not delivery | Misleading name; rename only |
| B12 | Two cookbook command previews disagree on `>` vs `>=` 140 for adding "…" | An exactly 140-character command gets an ellipsis with nothing cut (cosmetic) |

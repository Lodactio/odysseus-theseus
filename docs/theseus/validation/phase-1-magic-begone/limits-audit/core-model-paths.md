# Audit A: hardcoded limits (199 rows)

**Counts:** SETTING 16, DERIVE 36, CONSTANT 147. 20 of the SETTING/DERIVE rows are PRIORITY (they starve reasoning models or cap output), and they are listed first.

**Cross-cutting finding:** the code has no source for a model's max output tokens. Context window comes from `src/model_context.py`; output size does not. Most PRIORITY rows need a `get_max_output_tokens(endpoint, model)` helper: the endpoint report, then a known-model table, then a per-model user override, then the setting `default_max_output_tokens`. The main chat sends `max_tokens=0` ("unbounded") by default (routes/chat_routes.py:2461/4449). Every `X if not max_tokens` fallback below therefore fires on ordinary chat turns.

**Top 10**
1. `_ANTHROPIC_FALLBACK_MAX_TOKENS=4096` (llm_core:97): chat sends 0, so every Claude reply is capped at 4096. Derive it from the model's max output.
2. `_PREVIEW_DEFAULT_MAX_TOKENS=768` (clean_agent_preview:231): compact-preview chat turns ignore the user's budget and get 768. In addition, `_MAX_OUTPUT_TOKENS_CAP=8192` clamps every explicit budget there.
3. `_NATIVE_MIN_MAX_TOKENS=256` (clean_agent_preview:234): native path with max_tokens=0 computes max(256, min(0, 8192)) = 256 output tokens. Likely bug.
4. `_DIRECT_ANSWER_MAX_TOKENS=128` (agent_loop:224): `min(max_tokens or 128, 128)` always clamps. A short "hi" sent to a thinking model returns nothing.
5. Output reserve when trimming the prompt: `_DEFAULT_RESERVE_TOKENS=512` (context_compactor:26; chat_routes:1436 uses the default) and `_ROUTE_RESERVE_*` 1024/2048 (agent_loop:247-249). The prompt is filled to window minus ≤2048, leaving no room for thinking plus answer. Derive the reserve from the effective max_tokens.
6. `_DEFAULT_AGENT_MAX_TOKENS=4096` (agent_loop:222): bg_monitor, task_scheduler and teacher_escalation pass no budget. Scheduled and background agent runs are capped at 4096.
7. `_VERIFIER_MAX_TOKENS=600` / `_VERIFIER_TIMEOUT_SECONDS=60` (agent_loop:226-227): thinking uses up 600 tokens before the `VERIFICATION:` line. The 60s timeout ignores `agent_stream_timeout_seconds`.
8. `SUMMARY_MAX_TOKENS=1024` plus `_COMPACT_TIMEOUT_SECONDS=30` (context_compactor:194/31): compaction passes the utility reasoning_effort, so a reasoning or slow local utility model returns an empty or timed-out summary.
9. `_INTERACTIVE_READ_TIMEOUT_SECONDS=90` / `_NATIVE_READ_TIMEOUT_SECONDS=600` (clean_agent_preview:223-224): the preview path ignores the existing `agent_stream_timeout_seconds` (300). Silent thinking or slow prefill gets cut at 90s.
10. Local fallbacks when the caller sends no budget: `_QWEN_NATIVE_MAX_TOKENS=1024`, `_MINIMAX_MLX_FALLBACK_MAX_TOKENS=2048` (MiniMax M2 thinks between steps), `_CONTEXT_RECOVERY_MAX_TOKENS=1024`, `_EMPTY_RESPONSE_RETRY_MAX_TOKENS=1024`. One decision: derive from context_limit minus input, else `local_default_max_tokens`.

**Other notable items**
- Synthesis clamps `_EMAIL_SYNTHESIS_MAX_TOKENS=1200`, `_SALVAGE_SYNTHESIS_MAX_TOKENS=4096` and `_ARTIFACT_CONVERGENCE_MAX_TOKENS=2048` do not pass `thinking_mode="off"`. Their siblings (malformed, exhaustion) do.
- The email synthesis clamp ignores the `email_summary_max_tokens` setting.
- Fixed fallbacks:
  - `DEFAULT_CONTEXT=128000`: the only per-model override is Ollama num_ctx.
  - `KNOWN_CONTEXT_WINDOWS`: the table goes stale.
  - `DEFAULT_MAX_TOKENS=32768`: can exceed a provider's max output or a small local window.
  - `MAX_NATIVE_OUTPUT_TOKENS=32768`.
- Existing settings ignored:
  - `NATIVE_TOOL_CALL_LIMIT=32` ignores `agent_max_tool_calls`.
  - `NATIVE_ROUND_LIMIT=64` clamps `agent_max_rounds` (allowed up to 200).
  - Preview `_TOOL_RESULT_MAX_CHARS` and `_SEARCH_OBSERVATION_BUDGET_CHARS=8000` bypass `tool_output_max_chars`.
  - `_HISTORY_MAX_JSON_CHARS=22000` ignores the input budget.
- Env-only setting: first-token timeout (`ODYSSEUS_FIRST_TOKEN_TIMEOUT`).
- Dead code: `MAX_CONTEXT_MESSAGES` (trim_history_if_needed has no callers) and `SMALL_CONTEXT_LIMIT`. `_DEFAULT_AGENT_STREAM_TIMEOUT_SECONDS` restates a settings default.

| File:line | Name | Value | Verdict | Proposed setting / derivation / reason | Flags |
|---|---|---|---|---|---|
| src/agent_loop.py:222 | `_DEFAULT_AGENT_MAX_TOKENS` | `4096` | DERIVE | Default 0 (=model max) like the WebUI path; bg_monitor, task_scheduler, teacher pass nothing and get 4096. | PRIORITY; (b)(c) scheduled/background agent runs capped at 4096 |
| src/agent_loop.py:224 | `_DIRECT_ANSWER_MAX_TOKENS` | `128` | SETTING | direct_reply_max_tokens default 1024+, or thinking off; min(max_tokens or 128,128) always clamps. | PRIORITY; (a)(b) low-signal turn ("hi") on reasoning model returns empty |
| src/agent_loop.py:226 | `_VERIFIER_MAX_TOKENS` | `600` | SETTING | verifier_max_tokens default 4096 (or thinking_mode off); group with timeout. | PRIORITY; (b) thinking eats 600 before VERIFICATION line |
| src/agent_loop.py:227 | `_VERIFIER_TIMEOUT_SECONDS` | `60` | SETTING | Use agent_stream_timeout_seconds (or verifier_timeout_seconds); 60s too short for local reasoning. | PRIORITY; existing setting ignored |
| src/agent_loop.py:233 | `_SALVAGE_SYNTHESIS_MAX_TOKENS` | `4096` | DERIVE | Use run budget fitted to context; pass thinking_mode=off like sibling synthesis calls. | PRIORITY; (a)(b) no thinking-off here |
| src/agent_loop.py:243 | `_EMAIL_SYNTHESIS_MAX_TOKENS` | `1200` | DERIVE | Fit to context or reuse email_summary_max_tokens (8192) setting; add thinking_mode=off. | PRIORITY; (a)(b) user budget cut to 1200, thinking on; existing setting ignored |
| src/agent_loop.py:244 | `_ARTIFACT_CONVERGENCE_MAX_TOKENS` | `2048` | DERIVE | Fit to context/model max; or thinking off for this convergence turn. | PRIORITY; (a)(b) 2048 after verified artifact |
| src/agent_loop.py:245 | `_EMPTY_RESPONSE_RETRY_MAX_TOKENS` | `1024` | DERIVE | Retry with context_limit - input (server-reported) not 1024; comment admits reasoning eats it. | PRIORITY; (b) |
| src/agent_loop.py:247 | `_ROUTE_RESERVE_DEFAULT_TOKENS` | `1024` | DERIVE | Output reserve = effective max_tokens (or model max output) bounded by a context share. | PRIORITY; (a)(b) with max_tokens=0 reserve is 1024 |
| src/agent_loop.py:249 | `_ROUTE_RESERVE_MAX_TOKENS` | `2048` | DERIVE | Same group: cap should be a context fraction, not 2048. | PRIORITY; (a)(b) prompt trimmed leaving <=2048 for thinking+answer |
| src/clean_agent_preview.py:224 | `_INTERACTIVE_READ_TIMEOUT_SECONDS` | `90` | SETTING | Use agent_stream_timeout_seconds (300); 90s read gap kills silent-thinking/slow local models. | PRIORITY; (b) existing setting ignored |
| src/clean_agent_preview.py:231 | `_PREVIEW_DEFAULT_MAX_TOKENS` | `768` | DERIVE | Use session/preset max_tokens (0=model max output fitted to context); 768 used whenever chat sends 0. | PRIORITY; (a)(b) compact-preview chat replies capped at 768 |
| src/clean_agent_preview.py:233 | `_LARGE_OUTPUT_DEFAULT_MAX_TOKENS` | `4096` | DERIVE | Model max output fitted to context; also _MAX_OUTPUT_TOKENS_CAP=8192 clamps every explicit budget. | PRIORITY; (a)(b) code/editor writes 4096 |
| src/clean_agent_preview.py:234 | `_NATIVE_MIN_MAX_TOKENS` | `256` | DERIVE | With max_tokens=0, max(256,min(0,8192)) = 256: treat 0 as model max output. | PRIORITY; (b) likely bug: native turns at 256 tokens |
| src/context_compactor.py:26 | `_DEFAULT_RESERVE_TOKENS` | `512` | DERIVE | trim_for_context reserve = effective max_tokens/model max output; chat_routes:1436 uses default 512. | PRIORITY; (a)(b) prompt filled to window-512, no room to think |
| src/context_compactor.py:194 | `SUMMARY_MAX_TOKENS` | `1024` | SETTING | compaction_summary_max_tokens default 4096, or thinking off; utility reasoning_effort is passed. | PRIORITY; (b) reasoning utility model returns empty summary |
| src/generation_budget.py:49 | `_CONTEXT_RECOVERY_MAX_TOKENS` | `1024` | DERIVE | Retry output = context_limit - observed_input - margin, capped by model max output; not fixed 1024. | PRIORITY; (b) reasoning budget starved on overflow retry |
| src/llm_core.py:82 | `_QWEN_NATIVE_MAX_TOKENS` | `1024` | DERIVE | Same decision as router fallback: min(model max output, context-input); else setting local_default_max_tokens=8192. | PRIORITY; (b)(c) main chat sends 0 -> 1024; thinking Qwen ends mid-thought |
| src/llm_core.py:91 | `_MINIMAX_MLX_FALLBACK_MAX_TOKENS` | `2048` | DERIVE | Same group local_default_max_tokens; MiniMax M2 is interleaved-thinking, 2048 too small. | PRIORITY; (b)(c) applies when chat sends 0 |
| src/llm_core.py:97 | `_ANTHROPIC_FALLBACK_MAX_TOKENS` | `4096` | DERIVE | Use model max output (per-model table/override, e.g. 32k-64k+), else setting default_max_output_tokens. | PRIORITY; (b)(c) main chat sends max_tokens=0 -> every Claude reply capped at 4096 |
| src/agent_loop.py:137 | `_TEST_RUNNER_TIMEOUT_SECONDS` | `120` | SETTING | agent_test_runner_timeout_seconds default 120; hardware/project-size dependent. |  |
| src/agent_loop.py:8494 | `_TOOL_SELECTION_TIMEOUT_SECONDS` | `1.5` | SETTING | tool_index_init_timeout_seconds default 5; embedding init is hardware-dependent, else silently falls back. |  |
| src/clean_agent_preview.py:162 | `NATIVE_TOOL_CALL_LIMIT` | `32` | SETTING | Honor agent_max_tool_calls (0=unlimited); currently ignored on native path. | (a) existing setting ignored |
| src/clean_agent_preview.py:163 | `NATIVE_ROUND_LIMIT` | `64` | SETTING | Honor agent_max_rounds up to MAX_CONFIGURABLE_AGENT_ROUNDS=200. | (a) setting clamped to 64 |
| src/clean_agent_preview.py:223 | `_NATIVE_READ_TIMEOUT_SECONDS` | `600` | SETTING | Use agent_stream_timeout_seconds (or a native multiplier of it). | existing setting ignored |
| src/clean_agent_preview.py:251 | `_RESEARCH_SEARCH_LIMIT` | `2` | SETTING | agent_web_search_limit (group with interactive limit), default 3; stronger models benefit from more. |  |
| src/clean_agent_preview.py:255 | `_INTERACTIVE_WEB_SEARCH_LIMIT` | `3` | SETTING | Same setting agent_web_search_limit, default 3. |  |
| src/constants.py:189 | `MAX_CHAT_MESSAGE_CHARS` | `50000` | SETTING | max_chat_message_chars default 50000 (keep a hard security ceiling, e.g. 2M); long pastes into 1M-context models blocked. |  |
| src/context_compactor.py:31 | `_COMPACT_TIMEOUT_SECONDS` | `30` | SETTING | utility_call_timeout_seconds default 120; slow local utility model fails compaction at 30s. |  |
| src/llm_core.py:38 | `_MANAGED_STREAM_FIRST_TOKEN_TIMEOUT_SECONDS` | `60.0` | SETTING | first_token_timeout_seconds, default 60 (0=scale with stream timeout). Local prefill of big prompts can exceed 60s. | only env ODYSSEUS_FIRST_TOKEN_TIMEOUT; not in UI |
| src/model_context.py:108 | `DEFAULT_CONTEXT` | `128000` | SETTING | default_context_window (fallback when undiscoverable), default 32768 for local/128000 cloud; plus per-model override for all endpoints. | (c) per-model override only exists for Ollama num_ctx |
| src/agent_loop.py:124 | `_QWEN_ROUTER_DEFAULT_OUTPUT_TOKENS` | `1024` | DERIVE | Same group as llm_core Qwen fallback (local_default_max_tokens / model max output). | (c) duplicate of llm_core value |
| src/agent_loop.py:159 | `_EMAIL_READ_EVIDENCE_BODY_CHARS` | `6000` | DERIVE | Evidence budget: scale from tool_output_chars()/context share (one "evidence budget" decision), keep value as floor. |  |
| src/agent_loop.py:199 | `_ACTIONS_SNAPSHOT_MAX_CHARS` | `8000` | DERIVE | Evidence budget: scale from tool_output_chars()/context share (one "evidence budget" decision), keep value as floor. |  |
| src/agent_loop.py:212 | `_ARTIFACT_RECOVERY_EVIDENCE_CHARS` | `8000` | DERIVE | Evidence budget: scale from tool_output_chars()/context share (one "evidence budget" decision), keep value as floor. |  |
| src/agent_loop.py:214 | `_ARTIFACT_ACQUISITION_EVIDENCE_CHARS` | `5000` | DERIVE | Evidence budget: scale from tool_output_chars()/context share (one "evidence budget" decision), keep value as floor. |  |
| src/agent_loop.py:219 | `_EMAIL_EVIDENCE_MAX_CHARS` | `24000` | DERIVE | Evidence budget: scale from tool_output_chars()/context share (one "evidence budget" decision), keep value as floor. |  |
| src/agent_loop.py:231 | `_MALFORMED_SYNTHESIS_MAX_TOKENS` | `4096` | DERIVE | Use run budget fitted to route context (like _artifact_body_synthesis_max_tokens); thinking already off. | (a) clamps a larger user budget to 4096 |
| src/agent_loop.py:240 | `_EXHAUSTION_SYNTHESIS_MAX_TOKENS` | `2048` | DERIVE | Fit run budget to context instead of 2048 cap; thinking already off. | (a) clamp; also used when max_tokens=0 |
| src/agent_runtime/budgets.py:15 | `MAX_NATIVE_OUTPUT_TOKENS` | `32_768` | DERIVE | Cap client request at model max output, not 32768. | (c) |
| src/clean_agent_preview.py:177 | `NATIVE_ARTIFACT_RESEARCH_LIMIT` | `20` | DERIVE | Fraction of tool_call_limit (~60%) once native limit honors setting. |  |
| src/clean_agent_preview.py:181 | `_SEARCH_OBSERVATION_BUDGET_CHARS` | `8000` | DERIVE | Use tool_output_chars() (context-scaled/tool_output_max_chars). | (a) bypasses existing tool_output_max_chars setting |
| src/clean_agent_preview.py:182 | `_TOOL_RESULT_MAX_CHARS` | `8000` | DERIVE | Use tool_output_chars(); hardcoded 8000 ignores setting and context. | (a) existing setting ignored on preview path |
| src/clean_agent_preview.py:183 | `_EDITOR_SAVED_CONTENT_MAX_CHARS` | `4000` | DERIVE | Scale with tool_output_chars(); larger docs lose echo of saved source. |  |
| src/clean_agent_preview.py:246 | `_MODEL_IMAGE_LIMIT` | `3` | DERIVE | Per-model max images (capability/override); Qwen endpoint limit of 3 applied to every model. |  |
| src/clean_agent_preview.py:258 | `_WEB_TURN_COMPACT_MIN_CHARS` | `5000` | DERIVE | History budget group: scale with context window. |  |
| src/clean_agent_preview.py:259 | `_EARLIER_ANSWER_MAX_CHARS` | `3500` | DERIVE | History budget group: scale with context window. |  |
| src/clean_agent_preview.py:261 | `_HISTORY_MAX_JSON_CHARS` | `22000` | DERIVE | History budget = share of context (or agent_input_token_budget); 22k chars drops history on 1M models. | (a) ignores agent_input_token_budget |
| src/constants.py:123 | `MAX_READ_CHARS` | `20_000` | DERIVE | read_file cap should scale like tool_output_chars() (context share) or obey tool_output_max_chars. | clamp: 1M-context model still gets 20k-char reads |
| src/constants.py:248 | `DEFAULT_MAX_TOKENS` | `32768` | DERIVE | Default = model max output (bounded by context-input); 32768 can exceed provider max (400) or small local windows. | (c) fixed fallback used by llm_call defaults and presets |
| src/llm_core.py:80 | `_QWEN_TOOL_ROUTER_FALLBACK_MAX_TOKENS` | `1024` | DERIVE | Only when caller sent none: derive from model max output/context; group with Qwen/MiniMax fallbacks as local_default_max_tokens. | (c) fixed fallback; main chat sends 0 so this applies |
| src/model_context.py:114 | `KNOWN_CONTEXT_WINDOWS` | `{` | DERIVE | Fallback table only after endpoint report; needs user-editable per-model override; entries go stale. | (c) stale-prone table |
| src/agent_loop.py:125 | `_HWFIT_FIT_QUERY_LIMIT` | `10` | CONSTANT | UI: result list size. |  |
| src/agent_loop.py:131 | `_SPAM_SCAN_DEFAULT_LIMIT` | `10` | CONSTANT | internal: tool argument bounds (IMAP load). |  |
| src/agent_loop.py:132 | `_SPAM_SCAN_MAX_LIMIT` | `20` | CONSTANT | internal: tool argument bounds (IMAP load). |  |
| src/agent_loop.py:134 | `_UNSUBSCRIBE_SCAN_DEFAULT_LIMIT` | `25` | CONSTANT | internal: tool argument bounds (IMAP load). |  |
| src/agent_loop.py:135 | `_UNSUBSCRIBE_SCAN_MAX_LIMIT` | `500` | CONSTANT | internal: tool argument bounds (IMAP load). |  |
| src/agent_loop.py:139 | `_SAFE_RUNTIME_VALUE_DEFAULT_CHARS` | `240` | CONSTANT | security: client runtime-context sanitization. |  |
| src/agent_loop.py:140 | `_RUNTIME_INPUT_FILE_PATH_CHARS` | `400` | CONSTANT | security: client runtime-context sanitization. |  |
| src/agent_loop.py:142 | `_RUNTIME_ACTIVE_SKILL_NAME_CHARS` | `120` | CONSTANT | security: client runtime-context sanitization. |  |
| src/agent_loop.py:153 | `_SKILL_ROW_MAX_CHARS` | `96` | CONSTANT | UI: list row length. |  |
| src/agent_loop.py:157 | `_EMAIL_READ_SUMMARY_BODY_CHARS` | `1200` | CONSTANT | heuristic-not-model-dependent: prompt shaping / intent detection snippet. |  |
| src/agent_loop.py:158 | `_EMAIL_ATTACHMENT_CONTENT_CHARS` | `1600` | CONSTANT | heuristic-not-model-dependent: prompt shaping / intent detection snippet. |  |
| src/agent_loop.py:161 | `_WEB_FETCH_SUMMARY_BODY_CHARS` | `600` | CONSTANT | heuristic-not-model-dependent: prompt shaping / intent detection snippet. |  |
| src/agent_loop.py:165 | `_WEB_SEARCH_MODEL_TEXT_MAX_CHARS` | `3200` | CONSTANT | heuristic: already gated to router models and windows <= 8192. |  |
| src/agent_loop.py:168 | `_CLARIFICATION_TAIL_CHARS` | `1200` | CONSTANT | heuristic-not-model-dependent: prompt shaping / intent detection snippet. |  |
| src/agent_loop.py:169 | `_RECENT_CONTEXT_DEFAULT_MAX_USER` | `3` | CONSTANT | heuristic-not-model-dependent: prompt shaping / intent detection snippet. |  |
| src/agent_loop.py:170 | `_RECENT_CONTEXT_DEFAULT_MAX_CHARS` | `600` | CONSTANT | heuristic-not-model-dependent: prompt shaping / intent detection snippet. |  |
| src/agent_loop.py:171 | `_EXTENDED_RECENT_CONTEXT_MAX_USER` | `5` | CONSTANT | heuristic-not-model-dependent: prompt shaping / intent detection snippet. |  |
| src/agent_loop.py:172 | `_EXTENDED_RECENT_CONTEXT_MAX_CHARS` | `1200` | CONSTANT | heuristic-not-model-dependent: prompt shaping / intent detection snippet. |  |
| src/agent_loop.py:173 | `_CALENDAR_EVENT_CONTEXT_MAX_EVENTS` | `30` | CONSTANT | heuristic-not-model-dependent: prompt shaping / intent detection snippet. |  |
| src/agent_loop.py:174 | `_RECENT_NOTES_TOOL_CONTEXT_EVENTS` | `4` | CONSTANT | heuristic-not-model-dependent: prompt shaping / intent detection snippet. |  |
| src/agent_loop.py:175 | `_RECENT_NOTES_TOOL_COMMAND_CHARS` | `500` | CONSTANT | heuristic-not-model-dependent: prompt shaping / intent detection snippet. |  |
| src/agent_loop.py:176 | `_RECENT_NOTES_EMAIL_OUTPUT_CHARS` | `2200` | CONSTANT | heuristic-not-model-dependent: prompt shaping / intent detection snippet. |  |
| src/agent_loop.py:177 | `_RECENT_NOTES_TOOL_OUTPUT_CHARS` | `700` | CONSTANT | heuristic-not-model-dependent: prompt shaping / intent detection snippet. |  |
| src/agent_loop.py:178 | `_EMAIL_TOOL_CONTEXT_LOOKBACK_MESSAGES` | `8` | CONSTANT | heuristic-not-model-dependent: prompt shaping / intent detection snippet. |  |
| src/agent_loop.py:182 | `_EMAIL_DRAFT_OWN_CHARS` | `1200` | CONSTANT | heuristic-not-model-dependent: prompt shaping / intent detection snippet. |  |
| src/agent_loop.py:183 | `_EMAIL_DRAFT_HISTORY_CHARS` | `1200` | CONSTANT | heuristic-not-model-dependent: prompt shaping / intent detection snippet. |  |
| src/agent_loop.py:184 | `_EMAIL_DRAFT_UNSPLIT_CHARS` | `3500` | CONSTANT | heuristic-not-model-dependent: prompt shaping / intent detection snippet. |  |
| src/agent_loop.py:185 | `_WEB_TOOL_CONTEXT_LOOKBACK_MESSAGES` | `6` | CONSTANT | heuristic-not-model-dependent: prompt shaping / intent detection snippet. |  |
| src/agent_loop.py:186 | `_PRIVATE_BROWSER_CONTEXT_LOOKBACK_MESSAGES` | `6` | CONSTANT | heuristic-not-model-dependent: prompt shaping / intent detection snippet. |  |
| src/agent_loop.py:196 | `_OVERSIZED_SVG_MIN_CHARS` | `8000` | CONSTANT | heuristic: artifact detection. |  |
| src/agent_loop.py:200 | `_ACTIONS_SNAPSHOT_OUTPUT_HEAD_CHARS` | `1200` | CONSTANT | heuristic-not-model-dependent: prompt shaping / intent detection snippet. |  |
| src/agent_loop.py:204 | `_DICTIONARY_CHECK_SNIPPET_LIMIT` | `10` | CONSTANT | heuristic-not-model-dependent: prompt shaping / intent detection snippet. |  |
| src/agent_loop.py:205 | `_WEB_PREAMBLE_MAX_CHARS` | `600` | CONSTANT | heuristic-not-model-dependent: prompt shaping / intent detection snippet. |  |
| src/agent_loop.py:206 | `_WEB_SEARCH_SNIPPETS_DEFAULT_LIMIT` | `4` | CONSTANT | heuristic-not-model-dependent: prompt shaping / intent detection snippet. |  |
| src/agent_loop.py:207 | `_WEB_FETCHED_CHUNKS_DEFAULT_LIMIT` | `4` | CONSTANT | heuristic-not-model-dependent: prompt shaping / intent detection snippet. |  |
| src/agent_loop.py:208 | `_FETCHED_SYNTHESIS_CHUNK_LIMIT` | `24` | CONSTANT | heuristic-not-model-dependent: prompt shaping / intent detection snippet. |  |
| src/agent_loop.py:209 | `_BROWSER_SNAPSHOT_REPEAT_LIMIT` | `3` | CONSTANT | internal: loop guard. |  |
| src/agent_loop.py:210 | `_BROWSER_ACTION_REPEAT_LIMIT` | `2` | CONSTANT | internal: loop guard. |  |
| src/agent_loop.py:211 | `_ARTIFACT_WORKING_NOTE_CHARS` | `2400` | CONSTANT | heuristic-not-model-dependent: prompt shaping / intent detection snippet. |  |
| src/agent_loop.py:213 | `_ARTIFACT_WEB_FETCH_MIN_CHARS` | `800` | CONSTANT | heuristic-not-model-dependent: prompt shaping / intent detection snippet. |  |
| src/agent_loop.py:215 | `_LOCAL_MEDIA_INSPECTION_LIMIT` | `2` | CONSTANT | internal: inspection bound. |  |
| src/agent_loop.py:228 | `_SYNTHESIS_MIN_TIMEOUT_SECONDS` | `90` | CONSTANT | internal: floor; real value comes from agent_stream_timeout_seconds. |  |
| src/agent_loop.py:237 | `_ARTIFACT_BODY_SYNTHESIS_MIN_TOKENS` | `2048` | CONSTANT | internal: floor only; result still fitted to context. |  |
| src/agent_loop.py:239 | `_EXHAUSTION_SYNTHESIS_MIN_TOKENS` | `256` | CONSTANT | internal floor. |  |
| src/agent_loop.py:248 | `_ROUTE_RESERVE_MIN_TOKENS` | `512` | CONSTANT | internal floor (same group as reserve). |  |
| src/agent_loop.py:250 | `_SMALL_CONTEXT_WINDOW_TOKENS` | `8192` | CONSTANT | heuristic: already keyed off context window. |  |
| src/agent_loop.py:251 | `_SMALL_CONTEXT_MIN_BUDGET_TOKENS` | `1200` | CONSTANT | heuristic: already keyed off context window. |  |
| src/agent_loop.py:252 | `_SMALL_CONTEXT_BUDGET_FRACTION` | `0.40` | CONSTANT | heuristic: already keyed off context window. |  |
| src/agent_loop.py:253 | `_SMALL_CONTEXT_MIN_RESERVE_TOKENS` | `1024` | CONSTANT | heuristic: small-window reserve floor. |  |
| src/agent_loop.py:255 | `_ROUND_DEADLINE_TIMEOUT_MULTIPLIER` | `4` | CONSTANT | internal: derived from agent_stream_timeout_seconds. |  |
| src/agent_loop.py:256 | `_ROUND_DEADLINE_MIN_SECONDS` | `1200` | CONSTANT | internal: floor of derived deadline. |  |
| src/agent_loop.py:258 | `_ACTION_PROMISE_SHORT_CHARS` | `400` | CONSTANT | heuristic-not-model-dependent: prompt shaping / intent detection snippet. |  |
| src/agent_loop.py:259 | `_ACTION_PROMISE_TAIL_CHARS` | `600` | CONSTANT | heuristic-not-model-dependent: prompt shaping / intent detection snippet. |  |
| src/agent_loop.py:260 | `_ACTION_PROMISE_CJK_TAIL_CHARS` | `240` | CONSTANT | heuristic-not-model-dependent: prompt shaping / intent detection snippet. |  |
| src/agent_loop.py:261 | `_ACTION_PROMISE_END_SLACK_CHARS` | `40` | CONSTANT | heuristic-not-model-dependent: prompt shaping / intent detection snippet. |  |
| src/agent_loop.py:262 | `_INTENT_MATCH_TAIL_CHARS` | `600` | CONSTANT | heuristic-not-model-dependent: prompt shaping / intent detection snippet. |  |
| src/agent_loop.py:263 | `_INTENT_FALLBACK_PHRASE_CHARS` | `180` | CONSTANT | heuristic-not-model-dependent: prompt shaping / intent detection snippet. |  |
| src/agent_loop.py:264 | `_DEFAULT_FAILED_TOOL_ROUND_LIMIT` | `2` | CONSTANT | internal: loop/recovery guard. |  |
| src/agent_loop.py:265 | `_TERMINAL_FAILED_TOOL_ROUND_LIMIT` | `5` | CONSTANT | internal: loop/recovery guard. |  |
| src/agent_loop.py:279 | `_MEDIA_INSPECTION_BUDGET` | `8` | CONSTANT | internal: loop/recovery guard. |  |
| src/agent_loop.py:280 | `_MEDIA_INSPECTION_LAST_ROUND_BUDGET` | `6` | CONSTANT | internal: loop/recovery guard. |  |
| src/agent_loop.py:6288 | `_INVISIBLE_RESPONSE_CHARS` | `"\u2063\u200b\u200c\u200d\u...` | CONSTANT | protocol: char set. |  |
| src/agent_loop.py:8495 | `_NATIVE_TOOL_REJECTION_TTL_SECONDS` | `15 * 60` | CONSTANT | internal: loop/recovery guard. |  |
| src/agent_loop.py:10435 | `_COOKBOOK_CONTEXT_RE` | `re.compile(` | CONSTANT | internal: regex / name set. |  |
| src/agent_loop.py:11795 | `_EMAIL_CONTEXT_TOOL_NAMES` | `{` | CONSTANT | internal: regex / name set. |  |
| src/agent_loop.py:17700 | `_WEB_SEARCH_CONTEXT_FOLLOWUP_RE` | `re.compile(` | CONSTANT | internal: regex / name set. |  |
| src/agent_loop.py:17708 | `_WEATHER_CONTEXT_RE` | `re.compile(` | CONSTANT | internal: regex / name set. |  |
| src/agent_loop.py:20402 | `_ARTIFACT_UNOFFERED_RECOVERY_LIMIT` | `3` | CONSTANT | internal: loop/recovery guard. |  |
| src/agent_runtime/budgets.py:14 | `MIN_NATIVE_OUTPUT_TOKENS` | `256` | CONSTANT | validation floor for client-requested budget; consider raising for reasoning models. | (b) minor |
| src/clean_agent_preview.py:168 | `INTERACTIVE_TOOL_CALL_LIMIT` | `18` | CONSTANT | internal: fallback only for malformed setting. |  |
| src/clean_agent_preview.py:169 | `INTERACTIVE_BROWSER_TOOL_CALL_LIMIT` | `30` | CONSTANT | internal: fallback only for malformed setting. |  |
| src/clean_agent_preview.py:172 | `UNLIMITED_TOOL_CALL_LIMIT` | `1_000_000` | CONSTANT | internal sentinel. |  |
| src/clean_agent_preview.py:173 | `INTERACTIVE_ROUND_LIMIT` | `8` | CONSTANT | internal: fallback for adaptive/malformed. |  |
| src/clean_agent_preview.py:178 | `SAME_TARGET_WRITE_LIMIT` | `3` | CONSTANT | internal loop guard. |  |
| src/clean_agent_preview.py:184 | `_SHELL_FAILURE_LINE_MAX_CHARS` | `300` | CONSTANT | UI: display/error snippet length. |  |
| src/clean_agent_preview.py:185 | `_PRIOR_FAILURE_MAX_CHARS` | `500` | CONSTANT | UI: display/error snippet length. |  |
| src/clean_agent_preview.py:186 | `_PREVIOUS_REQUEST_MAX_CHARS` | `500` | CONSTANT | UI: display/error snippet length. |  |
| src/clean_agent_preview.py:187 | `_UI_FAILURE_DETAIL_MAX_CHARS` | `500` | CONSTANT | UI: display/error snippet length. |  |
| src/clean_agent_preview.py:188 | `_IMAGE_ALT_MAX_CHARS` | `200` | CONSTANT | UI: display/error snippet length. |  |
| src/clean_agent_preview.py:190 | `_HTML_SNIFF_CHARS` | `2048` | CONSTANT | protocol: content sniffing. |  |
| src/clean_agent_preview.py:191 | `_EMAIL_HEADER_SNIFF_CHARS` | `400` | CONSTANT | protocol: content sniffing. |  |
| src/clean_agent_preview.py:195 | `_EDITOR_PROGRESS_INTERVAL_SECONDS` | `4` | CONSTANT | UI: progress cadence. |  |
| src/clean_agent_preview.py:198 | `_BROWSER_SNAPSHOT_REPEAT_LIMIT` | `3` | CONSTANT | internal: loop guard. |  |
| src/clean_agent_preview.py:199 | `_BROWSER_NAVIGATION_FAILURE_LIMIT` | `2` | CONSTANT | internal loop guard. |  |
| src/clean_agent_preview.py:210 | `_SHELL_OUTPUT_MAX_CHARS` | `4000` | CONSTANT | UI: display/error snippet length. |  |
| src/clean_agent_preview.py:225 | `_PREVIEW_CONNECT_TIMEOUT_SECONDS` | `10` | CONSTANT | network; reuse LLMConfig.CONNECT_TIMEOUT (LLM_CONNECT_TIMEOUT) for consistency. |  |
| src/clean_agent_preview.py:226 | `_TRANSPORT_RETRY_DELAY_SECONDS` | `0.1` | CONSTANT | protocol: retry backoff. |  |
| src/clean_agent_preview.py:236 | `_MIN_AGENT_WALL_SECONDS` | `60` | CONSTANT | security/validation: runner-declared timing bounds. |  |
| src/clean_agent_preview.py:237 | `_MAX_AGENT_WALL_SECONDS` | `86400` | CONSTANT | security/validation bound. |  |
| src/clean_agent_preview.py:238 | `_MIN_ARTIFACT_COMPLETION_RESERVE_SECONDS` | `30` | CONSTANT | validation bound. |  |
| src/clean_agent_preview.py:247 | `_REHYDRATE_MAX_IMAGE_BYTES` | `12 * 1024 * 1024` | CONSTANT | protocol/storage: per-image byte cap. |  |
| src/clean_agent_preview.py:264 | `_COLLAPSED_SUGGESTION_MIN_SOURCE_CHARS` | `80` | CONSTANT | heuristic. |  |
| src/clean_agent_preview.py:266 | `_ARTIFACT_PATH_CONTEXT_CHARS` | `240` | CONSTANT | heuristic: path scan window. |  |
| src/clean_agent_preview.py:274 | `_PROVIDER_CONTEXT_RECOVERY_ATTEMPTS` | `2` | CONSTANT | internal loop/recovery guard. |  |
| src/clean_agent_preview.py:284 | `_REPEATED_SEARCH_REJECTION_LIMIT` | `2` | CONSTANT | internal loop/recovery guard. |  |
| src/clean_agent_preview.py:285 | `_EMPTY_SEARCH_INTENT_LIMIT` | `2` | CONSTANT | internal loop/recovery guard. |  |
| src/clean_agent_preview.py:286 | `_REPEATED_FAILED_CALL_LIMIT` | `2` | CONSTANT | internal loop/recovery guard. |  |
| src/clean_agent_preview.py:287 | `_SEMANTIC_REPEAT_LIMIT` | `2` | CONSTANT | internal loop/recovery guard. |  |
| src/clean_agent_preview.py:288 | `_SUCCESSFUL_DUPLICATE_LIMIT` | `2` | CONSTANT | internal loop/recovery guard. |  |
| src/clean_agent_preview.py:289 | `_BLOCKED_CALL_LIMIT` | `2` | CONSTANT | internal loop/recovery guard. |  |
| src/constants.py:122 | `MAX_OUTPUT_CHARS` | `10_000` | CONSTANT | Floor/fallback for existing setting tool_output_max_chars (0=scale with context); fine. |  |
| src/constants.py:131 | `WEB_FETCH_SOFT_MAX_BYTES` | `2_000_000` | CONSTANT | security: download budget. |  |
| src/constants.py:132 | `WEB_FETCH_HARD_MAX_BYTES` | `20_000_000` | CONSTANT | security: hard ceiling. |  |
| src/constants.py:135 | `MAX_CONTEXT_MESSAGES` | `90` | CONSTANT | dead code: trim_history_if_needed is never called; delete (count-based trim is wrong anyway). |  |
| src/constants.py:136 | `REQUEST_TIMEOUT` | `20` | CONSTANT | network: search-provider HTTP timeout, not model. |  |
| src/constants.py:159 | `SCHOLARLY_LOOKUP_TIMEOUT` | `12.0` | CONSTANT | network: external API timeout. |  |
| src/constants.py:160 | `SCHOLARLY_LOOKUP_TOTAL_BUDGET` | `20.0` | CONSTANT | network: external API budget. |  |
| src/constants.py:216 | `NOTE_TITLE_MAX_CHARS` | `1_000` | CONSTANT | storage: notes data limits. |  |
| src/constants.py:217 | `NOTE_CONTENT_MAX_CHARS` | `1_000_000` | CONSTANT | storage: notes data limits. |  |
| src/constants.py:222 | `NOTE_LABEL_MAX_CHARS` | `1_000` | CONSTANT | storage: notes data limits. |  |
| src/constants.py:223 | `NOTE_FIELD_MAX_CHARS` | `512` | CONSTANT | storage: notes data limits. |  |
| src/constants.py:229 | `NOTE_VIEW_CACHE_MAX_CHARS` | `16_000_000` | CONSTANT | storage: notes data limits. |  |
| src/constants.py:236 | `NOTE_VERSIONS_MAX_CHARS` | `10_000_000` | CONSTANT | storage: notes data limits. |  |
| src/constants.py:240 | `NOTE_VERSION_USER_GAP_SECONDS` | `10 * 60` | CONSTANT | UI: note history display. |  |
| src/constants.py:242 | `NOTE_VERSION_PREVIEW_CHARS` | `160` | CONSTANT | UI: note history display. |  |
| src/constants.py:244 | `NOTE_VERSION_SUMMARY_ITEM_CHARS` | `48` | CONSTANT | UI: note history display. |  |
| src/context_budget.py:17 | `DEFAULT_BUDGET` | `6000` | CONSTANT | internal: "auto" sentinel for existing setting agent_input_token_budget; 6000 itself cannot be chosen. |  |
| src/context_compactor.py:25 | `_MIN_TRUNCATION_TOKEN_BUDGET` | `32` | CONSTANT | internal floor. |  |
| src/context_compactor.py:27 | `_MAX_TRUNCATED_SYSTEM_CHARS` | `2000` | CONSTANT | heuristic: emergency truncation only when over window. |  |
| src/context_compactor.py:195 | `SMALL_CONTEXT_LIMIT` | `8192` | CONSTANT | dead code: unused; delete. |  |
| src/generation_budget.py:26 | `_CONTEXT_LIMIT_PATTERNS` | `(` | CONSTANT | protocol: regexes parsing provider overflow errors. |  |
| src/llm_core.py:31 | `_CALL_WRITE_TIMEOUT_SECONDS` | `10.0` | CONSTANT | protocol/network: request upload timeout, not model speed. |  |
| src/llm_core.py:32 | `_STREAM_WRITE_TIMEOUT_SECONDS` | `30.0` | CONSTANT | protocol/network: upload timeout. |  |
| src/llm_core.py:33 | `_POOL_TIMEOUT_SECONDS` | `5.0` | CONSTANT | protocol: httpx pool acquire. |  |
| src/llm_core.py:40 | `_DEFAULT_AGENT_STREAM_TIMEOUT_SECONDS` | `300.0` | CONSTANT | internal: duplicate of agent_stream_timeout_seconds default; read DEFAULT_SETTINGS instead of restating. |  |
| src/llm_core.py:42 | `_KIMI_CODE_UA_PROBE_TIMEOUT_SECONDS` | `8` | CONSTANT | network probe of /models; not model speed. |  |
| src/llm_core.py:45 | `_BACKGROUND_GATE_POLL_SECONDS` | `0.25` | CONSTANT | internal polling interval. |  |
| src/llm_core.py:47 | `_DEGENERATE_FLUSH_CHARS` | `256` | CONSTANT | heuristic-not-model-dependent: degenerate-stream guard tuning. |  |
| src/llm_core.py:49 | `_DEGENERATE_RECENT_WINDOW_TOKENS` | `96` | CONSTANT | heuristic-not-model-dependent: degenerate-stream guard tuning. |  |
| src/llm_core.py:51 | `_DEGENERATE_PERIODIC_WINDOW_TOKENS` | `2048` | CONSTANT | heuristic-not-model-dependent: degenerate-stream guard tuning. |  |
| src/llm_core.py:54 | `_DEGENERATE_SAME_RUN_MIN_CHARS` | `100` | CONSTANT | heuristic-not-model-dependent: degenerate-stream guard tuning. |  |
| src/llm_core.py:67 | `_DEGENERATE_BLOCK_ANCHOR_TOKENS` | `10` | CONSTANT | heuristic-not-model-dependent: degenerate-stream guard tuning. |  |
| src/llm_core.py:68 | `_DEGENERATE_BLOCK_LOOKBACK_TOKENS` | `512` | CONSTANT | heuristic-not-model-dependent: degenerate-stream guard tuning. |  |
| src/llm_core.py:71 | `_DEGENERATE_NUMERIC_RUN_LIMIT` | `2048` | CONSTANT | heuristic: loop guard; watch for false positives on long numeric/CSV output. |  |
| src/llm_core.py:75 | `_HTTP_KEEPALIVE_EXPIRY_SECONDS` | `30.0` | CONSTANT | protocol: connection pool. |  |
| src/llm_core.py:88 | `_MINIMAX_MLX_PENALTY_CONTEXT_SIZE` | `256` | CONSTANT | model-specific sampler default via setdefault (overridable); not a size limit. |  |
| src/llm_core.py:93 | `_PROVIDER_ERROR_DETAIL_CHARS` | `240` | CONSTANT | UI: error text truncation. |  |
| src/llm_core.py:99 | `_ANTHROPIC_PROMPT_CACHE_MIN_SYSTEM_CHARS` | `4000` | CONSTANT | protocol heuristic: below provider minimum the breakpoint is just ignored; harmless. |  |
| src/llm_core.py:101 | `_UNEXPECTED_SCHEMA_PREVIEW_CHARS` | `400` | CONSTANT | UI: error preview. |  |
| src/llm_core.py:103 | `_PRIMARY_FAILURE_SUMMARY_CHARS` | `200` | CONSTANT | UI: error summary. |  |
| src/llm_core.py:105 | `_MAX_CONTEXT_RECOVERY_ATTEMPTS` | `2` | CONSTANT | internal: retry bound. |  |
| src/llm_core.py:106 | `_TRANSPORT_RECOVERY_CONTEXT_FRACTION` | `0.5` | CONSTANT | internal heuristic: already relative to context. |  |
| src/llm_core.py:108 | `_SECOND_OVERFLOW_CONTEXT_FRACTION` | `0.7` | CONSTANT | internal heuristic: already relative to context. |  |
| src/llm_core.py:526 | `_WORD_CHARS` | `r"A-Za-z0-9_\u0370-\u03ff\u...` | CONSTANT | internal: regex char class. |  |
| src/llm_core.py:2180 | `_REFERENCE_CONTEXT_BOUNDARY` | `"\u2063"` | CONSTANT | protocol: invisible marker char. |  |
| src/llm_core.py:4595 | `_SYMBOLIC_RATE_LIMIT_STATUSES` | `frozenset({` | CONSTANT | protocol: provider status strings. |  |
| src/model_context.py:109 | `REQUEST_TIMEOUT` | `5` | CONSTANT | network probe; note a timed-out probe silently yields the 128K fallback. |  |

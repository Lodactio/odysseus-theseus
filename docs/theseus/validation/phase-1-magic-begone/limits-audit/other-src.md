# Audit B: hardcoded limits (369 rows)

**Counts:** SETTING 38 · DERIVE 51 · CONSTANT 280. 20 rows are flagged PRIORITY: 19 small output budgets that reasoning models can use up, plus 1 classifier with a sibling `max_tokens 500`.

**Key mechanism facts**
- `llm_call_async` already clamps `max_tokens` *down* to the context window through `fit_output_token_budget`. Generous budgets are therefore safe, and only small budgets hurt.
- `thinking_mode="off"` takes effect only for local Qwen-family models (`chat_template_kwargs`), OpenRouter and Kimi. Hosted reasoning models (o-series and GPT-5, Claude extended thinking, Gemini, Grok 4.5) ignore it, so "off" plus a tiny budget still gives an empty answer.
- Proposed shared fix: one helper, `answer_budget(answer_tokens, url, model)`, returning `answer + reasoning_token_reserve` (new setting, default 8192) when the model supports thinking and it cannot be turned off. The existing clamp then cuts the result to the window or max output.

**Top 10**
1. `deep_research._LLM_DEFAULT_MAX_TOKENS=4096`: the default for every research `_llm` call. This is exactly the "thinking ate the budget, no response" case.
2. `deep_research` `_EXTRACT` 2048 / `_ACTION_PLAN` 1536 / `_PLAN` 1024 / `_STOP_CHECK` 128: no `thinking_mode` is passed, so reasoning models truncate or return nothing in the research hot loop.
3. `builtin_actions` `_URGENCY` 220 / `_SIG` 600 / `_MEMORY_TIDY` 4096 / `_TRANSLATE` 8192: background utility calls with no thinking-off, so they fail silently on reasoning utility models.
4. `chat_processor._SEARCH_QUERY_MAX_TOKENS=50` and `deep_research._CLASSIFY_MAX_TOKENS=20`: they rely on thinking-off, which hosted mandatory-reasoning models ignore, giving an empty search query or classification.
5. `research_handler` `_QUERY_SYNTH` 200 / `_PLAN` 1024 / `_PROBE` 5: a 5-token probe can be rejected or come back empty on reasoning APIs, which blocks research before it starts.
6. `editor_agent_model` `_CAPTION` 200 / `_SELF_CHECK` 140 / default 1024: `_post_chat` never turns thinking off, and these hit local thinking VL models.
7. Fixed LLM timeouts (about 25 rows, 15–180 s, e.g. `AI_CHAT_TIMEOUT` 120, `_AGENT_TASK_LLM_TIMEOUT` 30, `_URGENCY` 30, `_SEARCH_QUERY` 15): fold into `utility_llm_timeout_seconds` (180) and `quick_llm_timeout_seconds` (30), scaled for local endpoints. `email_reply_stream` ignores the existing `agent_stream_timeout_seconds`.
8. Inline document budgets (`MAX_INLINE_ATTACHMENT_CHARS` 24k, `_MAX_INLINE_TEXT_CHARS` 15k, `_MAX_RAG_CONTEXT_CHARS` 10k, email attachment 12k, deep-research content 15k): fixed sizes that assume a small model. Derive them as a share of the context window.
9. Clamp chains under the already-derived `tool_output_chars()`: `_PASSAGE_CAP_MAX_CHARS` 8000, `_BATCH_ITEM_MAX_CHARS` 6000, `_MAX_EXTRA_JSON_CHARS`, the chat, teacher and session response caps, and `_APP_API_PREVIEW_CHARS` 4000. The `clean_agent_preview` path also calls the browser and search compactors with a fixed 8000.
10. Research and command clamp chains: `_CHAT_RESEARCH_MAX_TIME` 120 s and `_SCHEDULED_RESEARCH_MAX` 600 s cap `research_run_timeout_seconds`, an "unlimited" run is still capped at 3600 s, and `_HOST_SHELL_MAX_TIMEOUT` 120 s caps requested timeouts. Bash and python timeouts should become `agent_command_timeout_seconds`.

**Smaller notes**
- `deep_research.DEFAULT_QUERY_TIMEOUT_SECONDS` is 120 but the settings default is 90. The other research fallbacks repeat the setting defaults; they should read them from `DEFAULT_SETTINGS`.
- Dead code: `spec_driver` 768, and `agent_tools/__init__` `SHELL_TIMEOUT` / `PYTHON_TIMEOUT`.
- Env-only, which is acceptable: upload byte limits, `CHROMADB_CONNECT_TIMEOUT`, `ODYSSEUS_JEFF_TIMEOUT`.
- `utility_reasoning_effort` already exists and could pair with the reasoning reserve.

| File:line | Name | Value | Verdict | Proposed setting / derivation / reason | Flags |
|---|---|---|---|---|---|
| src/email_reply_stream.py:8 | _DEFAULT_MAX_TOKENS | `1536` | SETTING | email_reply_max_tokens (default 4096), sibling of email_summary_max_tokens; caller passes _FAST_REPLY_MAX_TOKENS. | PRIORITY; reasoning (off ignored by hosted) |
| src/background_tool_jobs.py:17 | _SUMMARY_MAX_TOKENS | `700` | DERIVE | 700 answer + reasoning_token_reserve; thinking_mode=off is ignored by hosted reasoning (o-series/Claude/Gemini). | PRIORITY; reasoning |
| src/builtin_actions.py:47 | _MEMORY_TIDY_MAX_TOKENS | `4096` | DERIVE | est. JSON answer from input size + reasoning_token_reserve; clamp to window/max output. | PRIORITY; reasoning, no thinking_mode=off |
| src/builtin_actions.py:64 | _TRANSLATE_MAX_TOKENS | `8192` | DERIVE | est_tokens(body)*1.5 + reasoning_token_reserve, clamp to max output; 16k-char body already ~4k tokens. | PRIORITY; reasoning, no thinking off |
| src/builtin_actions.py:86 | _SIG_MAX_TOKENS | `600` | DERIVE | 600 answer + reasoning_token_reserve; or thinking_mode="off" where supported. | PRIORITY; reasoning, no thinking off |
| src/builtin_actions.py:103 | _URGENCY_MAX_TOKENS | `220` | DERIVE | 220 answer tokens + reasoning_token_reserve when thinking cannot be disabled. | PRIORITY; reasoning, no thinking off |
| src/chat_processor.py:23 | _SEARCH_QUERY_MAX_TOKENS | `50` | DERIVE | 50 answer + reasoning_token_reserve; off only honoured on local Qwen/OpenRouter/Kimi. | PRIORITY; reasoning; empty query on mandatory-reasoning models |
| src/deep_research.py:52 | _LLM_DEFAULT_MAX_TOKENS | `4096` | DERIVE | Default for every research _llm call; use answer budget + reasoning_token_reserve, clamped by fit_output_token_budget. | PRIORITY; reasoning; the "4096" case |
| src/deep_research.py:55 | _PLAN_MAX_TOKENS | `1024` | DERIVE | 1024 answer + reasoning_token_reserve; no thinking off. | PRIORITY; reasoning |
| src/deep_research.py:56 | _CLASSIFY_MAX_TOKENS | `20` | DERIVE | 20 answer + reasoning_token_reserve; thinking off not honoured on hosted reasoning models. | PRIORITY; reasoning |
| src/deep_research.py:60 | _ACTION_PLAN_MAX_TOKENS | `1536` | DERIVE | 1536 answer + reasoning_token_reserve; no thinking off. | PRIORITY; reasoning |
| src/deep_research.py:62 | _EXTRACT_MAX_TOKENS | `2048` | DERIVE | 2048 answer + reasoning_token_reserve; extraction is the hot loop, truncation silently drops facts. | PRIORITY; reasoning |
| src/deep_research.py:65 | _STOP_CHECK_MAX_TOKENS | `128` | DERIVE | 128 answer + reasoning_token_reserve; no thinking_mode passed at all. | PRIORITY; reasoning |
| src/editor_agent_model.py:44 | _DEFAULT_MAX_TOKENS | `1024` | DERIVE | 1024 answer + reasoning_token_reserve; no thinking off. | PRIORITY; reasoning |
| src/editor_agent_model.py:45 | _CAPTION_MAX_TOKENS | `200` | DERIVE | 200 answer + reasoning_token_reserve; _post_chat never disables thinking (Qwen-VL thinking variants). | PRIORITY; reasoning |
| src/editor_agent_model.py:46 | _SELF_CHECK_MAX_TOKENS | `140` | DERIVE | 140 answer + reasoning_token_reserve; no thinking off. | PRIORITY; reasoning |
| src/email_task_intent.py:154 | CLASSIFIER_CONTEXT_BYTES | `24000` | DERIVE | From classifier model window; also its hardcoded max_tokens 500 (line 244) needs reserve. | PRIORITY: sibling hardcoded max_tokens 500 (line 244), off-list |
| src/research_handler.py:55 | _QUERY_SYNTH_MAX_TOKENS | `200` | DERIVE | 200 answer + reasoning_token_reserve; strip_thinking leaves empty query if budget exhausted. | PRIORITY; reasoning |
| src/research_handler.py:59 | _PLAN_MAX_TOKENS | `1024` | DERIVE | 1024 answer + reasoning_token_reserve; plan preview, no thinking off. | PRIORITY; reasoning |
| src/research_handler.py:62 | _PROBE_MAX_TOKENS | `5` | DERIVE | Probe via /models or max_tokens>=16 with thinking off; 5 is rejected/empty on some reasoning APIs, blocking research. | PRIORITY; reasoning |
| src/agent_tools/editor_tools.py:55 | _EDITOR_TIMEOUT | `300.0` | SETTING | image_generation_timeout_seconds (default 300); comment already notes cold-start timeouts. | hardware speed |
| src/agent_tools/editor_tools.py:73 | _PLACE_LAYER_WAIT_SECONDS | `60` | SETTING | image_generation_timeout_seconds group. | hardware speed |
| src/agent_tools/editor_tools.py:74 | _PLACE_LAYER_TIMEOUT_SECONDS | `90` | SETTING | image_generation_timeout_seconds group. | hardware speed |
| src/agent_tools/editor_tools.py:78 | _RUN_COMMAND_DEFAULT_WAIT_SECONDS | `60` | SETTING | image_generation_timeout_seconds group. | hardware speed |
| src/agent_tools/editor_tools.py:84 | _GROUNDING_TIMEOUT_SECONDS | `90` | SETTING | image_generation_timeout_seconds group (mask/grounding model). | hardware speed |
| src/agent_tools/subprocess_tools.py:28 | DEFAULT_BASH_TIMEOUT | `120` | SETTING | agent_command_timeout_seconds (default 120) / agent_python_timeout_seconds (3600); hardware-dependent builds/tests. | hardware speed |
| src/agent_tools/subprocess_tools.py:29 | DEFAULT_PYTHON_TIMEOUT | `60 * 60` | SETTING | agent_command_timeout_seconds (default 120) / agent_python_timeout_seconds (3600); hardware-dependent builds/tests. | hardware speed |
| src/agent_tools/subprocess_tools.py:43 | _HOST_SHELL_DEFAULT_TIMEOUT_SECONDS | `30` | SETTING | agent_command_timeout_seconds group. | hardware speed |
| src/agent_tools/subprocess_tools.py:44 | _HOST_SHELL_MAX_TIMEOUT_SECONDS | `120` | SETTING | Tie to agent_command_timeout_seconds. | clamp chain: model-requested timeout capped at 120 |
| src/ai_interaction.py:31 | AI_CHAT_TIMEOUT | `120  # seconds for a single LLM call` | SETTING | utility_llm_timeout_seconds; used for agent chat_with_model/send_to_session; 120s too short for local reasoning. | model speed |
| src/background_tool_jobs.py:16 | _SUMMARY_TIMEOUT_SECONDS | `75` | SETTING | utility_llm_timeout_seconds; outer wait must exceed inner LLM timeout (75 vs 60). | model speed; clamp chain with _SUMMARY_LLM_TIMEOUT |
| src/background_tool_jobs.py:18 | _SUMMARY_LLM_TIMEOUT_SECONDS | `60` | SETTING | utility_llm_timeout_seconds. | model speed |
| src/builtin_actions.py:34 | _SUBPROCESS_TIMEOUT_SECONDS | `120` | SETTING | scheduled_command_timeout_seconds (default 120), with _SCRIPT_TIMEOUT. | hardware speed |
| src/builtin_actions.py:35 | _SCRIPT_TIMEOUT_SECONDS | `300` | SETTING | scheduled_command_timeout_seconds group (default 300). | hardware speed |
| src/builtin_actions.py:48 | _MEMORY_TIDY_TIMEOUT_SECONDS | `120` | SETTING | utility_llm_timeout_seconds (default 180; x2 for local endpoints). Same decision as other background LLM calls. | model speed |
| src/builtin_actions.py:65 | _TRANSLATE_TIMEOUT_SECONDS | `180` | SETTING | utility_llm_timeout_seconds (default 180; x2 for local endpoints). Same decision as other background LLM calls. | model speed |
| src/builtin_actions.py:72 | _CALENDAR_CLASSIFY_TIMEOUT_SECONDS | `180` | SETTING | utility_llm_timeout_seconds (default 180; x2 for local endpoints). Same decision as other background LLM calls. | model speed |
| src/builtin_actions.py:87 | _SIG_TIMEOUT_SECONDS | `60` | SETTING | quick_llm_timeout_seconds (default 30; x3 for local/reasoning). Short classifier calls. | model speed |
| src/builtin_actions.py:104 | _URGENCY_TIMEOUT_SECONDS | `30` | SETTING | quick_llm_timeout_seconds (default 30; x3 for local/reasoning). Short classifier calls. | model speed |
| src/chat_processor.py:24 | _SEARCH_QUERY_TIMEOUT_SECONDS | `15` | SETTING | quick_llm_timeout_seconds (default 30; x3 for local/reasoning). Short classifier calls. | model speed |
| src/deep_research.py:53 | _LLM_DEFAULT_TIMEOUT_SECONDS | `60` | SETTING | utility_llm_timeout_seconds (default 180; x2 for local endpoints). Same decision as other background LLM calls. | model speed |
| src/deep_research.py:57 | _CLASSIFY_TIMEOUT_SECONDS | `15` | SETTING | quick_llm_timeout_seconds (default 30; x3 for local/reasoning). Short classifier calls. | model speed |
| src/document_processor.py:26 | _VISION_TIMEOUT_SECONDS | `120` | SETTING | utility_llm_timeout_seconds (or vision_timeout_seconds); per-page scanned-PDF vision call. | model speed |
| src/editor_agent_model.py:48 | _GENERATION_TIMEOUT_SECONDS | `90.0` | SETTING | utility_llm_timeout_seconds; caption/generation on local VL model. | model speed |
| src/editor_agent_model.py:49 | _SELF_CHECK_TIMEOUT_SECONDS | `30.0` | SETTING | quick_llm_timeout_seconds (default 30; x3 for local/reasoning). Short classifier calls. | model speed |
| src/email_reply_stream.py:15 | _REPLY_TIMEOUT_SECONDS | `120` | SETTING | Use agent_stream_timeout_seconds (exists, 300) instead of fixed 120. | model speed; existing setting ignored |
| src/email_task_intent.py:10 | _CLASSIFY_TIMEOUT_SECONDS | `20` | SETTING | quick_llm_timeout_seconds (default 30; x3 for local/reasoning). Short classifier calls. | model speed |
| src/research_handler.py:63 | _PROBE_TIMEOUT_SECONDS | `15` | SETTING | quick_llm_timeout_seconds (default 30; x3 for local/reasoning). Short classifier calls. | model speed |
| src/research_handler.py:79 | _UNCAPPED_RUN_MAX_TIME_SECONDS | `3600` | SETTING | Expose as research round budget when run timeout=0 (currently silently 1h). | clamp chain: "unlimited" still capped at 3600 |
| src/session_actions.py:22 | _MERGE_TIMEOUT_SECONDS | `120` | SETTING | utility_llm_timeout_seconds (default 180; x2 for local endpoints). Same decision as other background LLM calls. | model speed |
| src/task_scheduler.py:44 | _LLM_TASK_TIMEOUT_SECONDS | `120` | SETTING | utility_llm_timeout_seconds (default 180; x2 for local endpoints). Same decision as other background LLM calls. | model speed |
| src/task_scheduler.py:46 | _AGENT_TASK_LLM_TIMEOUT_SECONDS | `30` | SETTING | utility_llm_timeout_seconds; 30s grace-summary call fails on slow local reasoning models. | model speed |
| src/task_scheduler.py:50 | _SCHEDULED_RESEARCH_MAX_SECONDS | `600  # 10 min` | SETTING | scheduled_research_max_seconds or just research_run_timeout_seconds. | clamp chain: min(600, setting) |
| src/teacher_escalation.py:42 | _TEACHER_TIMEOUT_SECONDS | `120` | SETTING | utility_llm_timeout_seconds (default 180; x2 for local endpoints). Same decision as other background LLM calls. | model speed |
| src/teacher_escalation.py:44 | _EVALUATE_TIMEOUT_SECONDS | `20` | SETTING | quick_llm_timeout_seconds (default 30; x3 for local/reasoning). Short classifier calls. | model speed |
| src/tool_execution.py:339 | _BRIDGE_TOOL_TIMEOUT_S | `900.0` | SETTING | agent_command_timeout_seconds group (bridge wall clock). | hardware speed |
| src/tools/research.py:24 | _CHAT_RESEARCH_MAX_TIME_SECONDS | `120` | SETTING | Derive from research_run_timeout_seconds like research_handler.default_max_time. | clamp chain: caps research settings at 120s |
| src/agent_tools/editor_tools.py:79 | _COMMAND_SUMMARY_MAX_CHARS | `4000` | DERIVE | Use tool_output_chars(). | clamp chain |
| src/agent_tools/media_tools.py:39 | _MAX_INLINE_TRANSCRIPT_CHARS | `4000` | DERIVE | Use tool_output_chars(). | clamp chain |
| src/agent_tools/media_tools.py:42 | _MEDIA_COMMAND_TIMEOUT_SECONDS | `60` | DERIVE | Scale with media duration. | hardware speed |
| src/agent_tools/media_tools.py:47 | _MEDIA_SCAN_TIMEOUT_SECONDS | `120` | DERIVE | Scale with media duration (e.g. 2x realtime, floor 120). | hardware speed |
| src/agent_tools/media_tools.py:48 | _CLIP_TIMEOUT_SECONDS | `120` | DERIVE | Scale with clip duration. | hardware speed |
| src/agent_tools/media_tools.py:74 | _PDF_TEXT_MAX_CHARS | `12000` | DERIVE | Use tool_output_chars(). | clamp chain |
| src/agent_tools/model_interaction_tools.py:20 | _CHAT_RESPONSE_MAX_CHARS | `10000` | DERIVE | Use tool_output_chars(). | clamp chain |
| src/agent_tools/model_interaction_tools.py:21 | _TEACHER_RESPONSE_MAX_CHARS | `8000` | DERIVE | Use tool_output_chars(). | clamp chain |
| src/agent_tools/session_tools.py:24 | _SEND_RESPONSE_MAX_CHARS | `10000` | DERIVE | Use tool_output_chars(). | clamp chain |
| src/agent_tools/web_tools.py:52 | _PASSAGE_CAP_MAX_CHARS | `8000` | DERIVE | Drop upper cap or scale it: max_chars//3 already derives. | clamp chain: caps scaled tool output at 8000 |
| src/agent_tools/web_tools.py:56 | _BATCH_ITEM_MAX_CHARS | `6000` | DERIVE | Drop/scale upper cap; per-item share already derives from tool_output_chars(). | clamp chain: 6000 cap on large windows |
| src/ai_interaction.py:36 | _PIPELINE_STEP_OUTPUT_CHARS | `5000` | DERIVE | Use tool_output_chars(). | clamp chain vs scaled tool output |
| src/background_tool_jobs.py:14 | _MAX_REPORT_EXCERPT_CHARS | `18000` | DERIVE | Scale with context window (budget_context_for_model / tool_output_chars()), floor at current value. |  |
| src/browser_observation.py:6 | _DEFAULT_BUDGET_CHARS | `8000` | DERIVE | Default to tool_output_chars(); clean_agent_preview calls without budget. | fixed fallback 8000 |
| src/builtin_actions.py:62 | _TRANSLATE_BODY_MAX_CHARS | `16000` | DERIVE | min(window share, max output * 3 chars) so translation fits the output budget. |  |
| src/builtin_actions.py:67 | _MEMORY_CONTEXT_MAX_LINES | `40` | DERIVE | Low priority; could scale with window. |  |
| src/builtin_actions.py:68 | _MEMORY_CONTEXT_QUERY_LIMIT | `60` | DERIVE | Low priority; could scale with window. |  |
| src/builtin_actions.py:71 | _CALENDAR_CLASSIFY_MAX_TOKENS | `16384` | DERIVE | Use shared answer+reserve helper; generous value already clamped by fit_output_token_budget. |  |
| src/builtin_actions.py:98 | _TRIAGE_MESSAGE_MAX_CHARS | `8000` | DERIVE | Scale with context window (budget_context_for_model / tool_output_chars()), floor at current value. |  |
| src/chat_processor.py:31 | _MAX_RAG_CONTEXT_CHARS | `10000` | DERIVE | Scale with context window (budget_context_for_model / tool_output_chars()), floor at current value. Or rag_context_max_chars (0=auto). | fixed fallback assumes ~8k model |
| src/deep_research.py:32 | DEFAULT_MAX_CONTENT_CHARS | `15000` | DERIVE | Per-source content from research model window (e.g. 10% of window), floor 15000. | fixed fallback |
| src/document_processor.py:18 | MAX_INLINE_ATTACHMENT_CHARS | `24000` | DERIVE | Share of context window (e.g. 25%); 24k chars is ~1% of a 1M model. Optional attachment_inline_max_chars (0=auto). | fixed fallback assumes small model |
| src/document_processor.py:24 | _MAX_INLINE_TEXT_CHARS | `15000` | DERIVE | Same as MAX_INLINE_ATTACHMENT_CHARS, per-file share. | clamp chain under shared inline cap |
| src/email_attachment_text.py:6 | _DEFAULT_MAX_CHARS | `12000` | DERIVE | Scale with context window (budget_context_for_model / tool_output_chars()), floor at current value. | fixed fallback |
| src/integrations.py:167 | _MAX_RESPONSE_CHARS | `12000` | DERIVE | Use tool_output_chars(). | clamp chain |
| src/model_trust.py:148 | _CHECKPOINT_DOWNLOAD_TIMEOUT_SECONDS | `120` | DERIVE | Use read/idle timeout, not total; multi-GB checkpoint on slow link fails. | hardware/network |
| src/research_handler.py:77 | _MIN_REPORT_MARGIN_SECONDS | `120` | DERIVE | Scale with research_max_tokens / generation rate (same formula as _heavy_generation_timeout). | model speed |
| src/search_passages.py:8 | _DEFAULT_OBSERVATION_BUDGET_CHARS | `8000` | DERIVE | Default to tool_output_chars(); clean_agent_preview calls without budget. | fixed fallback 8000 |
| src/session_actions.py:21 | _MERGE_MAX_TOKENS | `16384` | DERIVE | Already raised 4096->16384 for reasoning; move to shared helper (input size + reserve). |  |
| src/tool_execution.py:348 | _MAX_EXTRA_JSON_CHARS | `8000` | DERIVE | Use fraction of tool_output_chars(). | clamp chain vs scaled tool output |
| src/tools/research.py:20 | _READ_MAX_OUTPUT_CHARS | `16000` | DERIVE | Use tool_output_chars() (16000 exceeds it on small models, under it on big). | clamp chain |
| src/tools/system.py:30 | _APP_API_PREVIEW_CHARS | `4000` | DERIVE | Use tool_output_chars(). | clamp chain (4000 << scaled limit) |
| src/agent_runs.py:26 | _HEARTBEAT_SECONDS | `10.0` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_runtime/context_resolution.py:43 | PROBE_DEADLINE_SECONDS | `3.0` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_runtime/context_resolution.py:47 | PROBE_CACHE_TTL_SECONDS | `600.0` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_runtime/context_resolution.py:48 | PROBE_FAILURE_TTL_SECONDS | `60.0` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_runtime/context_resolution.py:51 | _MIN_PROBE_TIMEOUT_SECONDS | `0.1` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_runtime/context_resolution.py:165 | UNRESOLVED_CONTEXT | `ContextResolution(0, ContextEvidence.UNKNOWN, "none")` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/agent_runtime/effect_adapters.py:33 | _PRE_STATE_LIMIT | `10 * 1024 * 1024` | CONSTANT | security |  |
| src/agent_runtime/effect_log.py:53 | _LAUNCH_LINK_MAX_BYTES | `4096` | CONSTANT | security |  |
| src/agent_runtime/effects.py:50 | _MAX_LABEL_CHARS | `64` | CONSTANT | security |  |
| src/agent_runtime/identity.py:26 | _MAX_ARTIFACT_HASH_BYTES | `64 * 1024 * 1024` | CONSTANT | security |  |
| src/agent_runtime/local_model_control.py:24 | _CAPABILITY_TTL_SECONDS | `60` | CONSTANT | security |  |
| src/agent_runtime/local_model_control.py:25 | _CAPABILITY_TOKEN_BYTES | `32` | CONSTANT | security |  |
| src/agent_runtime/owned_resources.py:37 | _SELECTOR_CONTROL_CHARS | `re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")` | CONSTANT | security |  |
| src/agent_runtime/resources.py:20 | MAX_LAUNCH_RUNTIME_SECONDS | `3600` | CONSTANT | security/resource cap on launch scope; could later share agent_command_timeout. |  |
| src/agent_tools/__init__.py:88 | SHELL_TIMEOUT | `60` | CONSTANT | internal: unused re-export; remove. | dead code |
| src/agent_tools/__init__.py:89 | PYTHON_TIMEOUT | `30` | CONSTANT | internal: unused re-export; remove. | dead code |
| src/agent_tools/admin_tools.py:23 | _MCP_TOOL_DESCRIPTION_PREVIEW_CHARS | `100` | CONSTANT | UI/display or list bound |  |
| src/agent_tools/bg_job_tools.py:24 | _COMMAND_PREVIEW_CHARS | `80` | CONSTANT | UI/display or list bound |  |
| src/agent_tools/coding_tools.py:12 | _SESSION_ID_MAX_CHARS | `120` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/agent_tools/document_tools.py:22 | _LANGUAGE_SNIFF_CHARS | `600` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/agent_tools/document_tools.py:24 | _FIND_CONTEXT_MAX_ANCHORS | `3` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/agent_tools/document_tools.py:25 | _FIND_CONTEXT_MAX_CHARS | `1200` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/agent_tools/document_tools.py:26 | _FIND_HINT_MAX_CHARS | `900` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/agent_tools/document_tools.py:29 | _HINT_TAG_MAX_CHARS | `1000` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/agent_tools/document_tools.py:30 | _HINT_PASSAGE_MAX_CHARS | `500` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/agent_tools/document_tools.py:39 | _FIND_PREVIEW_CHARS | `100` | CONSTANT | UI/display or list bound |  |
| src/agent_tools/document_tools.py:40 | _DOCUMENT_LIST_DEFAULT_LIMIT | `50` | CONSTANT | UI/display or list bound |  |
| src/agent_tools/document_tools.py:41 | _DOCUMENT_LIST_MAX_LIMIT | `200` | CONSTANT | UI/display or list bound |  |
| src/agent_tools/editor_tools.py:76 | _BRIDGE_COMMAND_WAIT_SECONDS | `30` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_tools/editor_tools.py:77 | _BRIDGE_COMMAND_HTTP_TIMEOUT_SECONDS | `45` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_tools/editor_tools.py:85 | _IMAGE_FETCH_TIMEOUT_SECONDS | `60` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_tools/filesystem_tools.py:22 | _GREP_TIMEOUT_SECONDS | `20` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_tools/filesystem_tools.py:26 | _SVG_SNIFF_CHARS | `2000` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/agent_tools/filesystem_tools.py:34 | _GREP_QUEUE_POLL_SECONDS | `0.05` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_tools/filesystem_tools.py:35 | _GREP_REAP_TIMEOUT_SECONDS | `1` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_tools/interaction_tools.py:6 | _PLAN_MAX_CHARS | `8192` | CONSTANT | UI/storage. |  |
| src/agent_tools/media_tools.py:44 | _VIDEO_PROBE_TIMEOUT_SECONDS | `30` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_tools/media_tools.py:45 | _VIDEO_PROBE_RETRY_TIMEOUT_SECONDS | `60` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_tools/media_tools.py:50 | _STDERR_TAIL_CHARS | `2000` | CONSTANT | UI/display or list bound |  |
| src/agent_tools/media_tools.py:53 | _SCAN_END_GUARD_SECONDS | `0.001` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/agent_tools/media_tools.py:54 | _CUT_FRAME_OFFSET_SECONDS | `0.05` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/agent_tools/media_tools.py:55 | _FRAME_DEDUP_SECONDS | `0.08` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/agent_tools/media_tools.py:59 | _DENSE_FILL_MIN_GAP_SECONDS | `0.001` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/agent_tools/media_tools.py:60 | _MOTION_MIN_SPACING_SECONDS | `0.5` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/agent_tools/media_tools.py:62 | _FINAL_FRAME_GUARD_SECONDS | `0.05` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/agent_tools/media_tools.py:64 | _ENDPOINT_RETRY_OFFSETS_SECONDS | `(0.5, 1.0, 2.0)` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_tools/media_tools.py:66 | _FRAME_DECODE_BACKOFFS_SECONDS | `(0.0, 0.25, 1.0, 3.0)` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/agent_tools/model_interaction_tools.py:23 | _HWFIT_SUGGESTION_LIMIT | `5` | CONSTANT | UI/display or list bound |  |
| src/agent_tools/model_interaction_tools.py:24 | _MODEL_LIST_TIMEOUT_SECONDS | `5` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_tools/subprocess_tools.py:35 | _FONT_MATCH_TIMEOUT_SECONDS | `2` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_tools/subprocess_tools.py:37 | _BRIDGE_CANCEL_TIMEOUT_SECONDS | `5.0` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_tools/subprocess_tools.py:38 | _BRIDGE_CANCEL_PHASE_TIMEOUT_SECONDS | `2.0` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_tools/subprocess_tools.py:40 | _HOST_SHELL_DETACH_SLEEP_SECONDS | `20` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/agent_tools/subprocess_tools.py:45 | _HOST_SHELL_TRANSPORT_GRACE_SECONDS | `5` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_tools/subprocess_tools.py:46 | _HOST_SHELL_REQUEST_ID_BYTES | `18` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/agent_tools/subprocess_tools.py:47 | _HOST_SHELL_POLL_SECONDS | `0.25` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_tools/weather_tools.py:10 | _OPEN_METEO_TIMEOUT_SECONDS | `8` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_tools/weather_tools.py:12 | _MAX_QUERY_PLACE_CHARS | `100` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/agent_tools/weather_tools.py:13 | _MAX_LOCATION_CHARS | `160` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/agent_tools/web_tools.py:27 | PDF_EXTRACT_MAX_BYTES | `80_000_000` | CONSTANT | security |  |
| src/agent_tools/web_tools.py:41 | _WEB_SEARCH_TIMEOUT_SECONDS | `30` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_tools/web_tools.py:42 | _WEB_SEARCH_METADATA_FALLBACK_TIMEOUT_SECONDS | `12` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_tools/web_tools.py:43 | _WEB_SEARCH_WEATHER_RETRY_TIMEOUT_SECONDS | `20` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_tools/web_tools.py:51 | _PASSAGE_CAP_MIN_CHARS | `2000` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/agent_tools/web_tools.py:55 | _BATCH_ITEM_MIN_CHARS | `800` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/agent_tools/web_tools.py:57 | _BATCH_OUTPUT_RESERVE_CHARS | `1000` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/agent_tools/web_tools.py:59 | _WEB_FETCH_REQUEST_TIMEOUT_SECONDS | `10` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_tools/web_tools.py:60 | _WEB_FETCH_TIMEOUT_SECONDS | `30` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_tools/web_tools.py:61 | _FETCH_TITLE_MAX_CHARS | `300` | CONSTANT | UI/display or list bound |  |
| src/agent_tools/web_tools.py:63 | _OUTPUT_NOTICE_RESERVE_CHARS | `500` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/agent_tools/web_tools.py:64 | _PDF_DOWNLOAD_TIMEOUT_SECONDS | `30` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_tools/web_tools.py:66 | _PDF_EVIDENCE_TIMEOUT_SECONDS | `30` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_tools/web_tools.py:70 | _YOUTUBE_COMMENTS_TIMEOUT_SECONDS | `45` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_tools/web_tools.py:72 | _YOUTUBE_API_REQUEST_TIMEOUT_SECONDS | `15` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_tools/web_tools.py:73 | _YOUTUBE_API_TIMEOUT_SECONDS | `20` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_tools/web_tools.py:74 | _YTDLP_METADATA_TIMEOUT_SECONDS | `30` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_tools/web_tools.py:75 | _YTDLP_CHANNEL_TIMEOUT_SECONDS | `45` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_tools/web_tools.py:76 | _YTDLP_CHANNEL_SEARCH_TIMEOUT_SECONDS | `30` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_tools/web_tools.py:79 | _SESSION_INFO_TIMEOUT_SECONDS | `20` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_tools/web_tools.py:81 | _BROWSER_KILL_WAIT_SECONDS | `1.0` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_tools/web_tools.py:82 | _BROWSER_KILL_POLL_SECONDS | `0.02` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/agent_tools/web_tools_prewave3.py:28 | PDF_EXTRACT_MAX_BYTES | `80_000_000` | CONSTANT | security |  |
| src/ai_interaction.py:35 | _MODEL_LIST_TIMEOUT_SECONDS | `5` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/ai_interaction.py:40 | _MEMORY_KEYWORD_MIN_CHARS | `4` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/ai_interaction.py:41 | _RAG_FILE_LIST_LIMIT | `50` | CONSTANT | UI/display or list bound |  |
| src/ai_interaction.py:43 | _IMAGE_MODEL_PROBE_TIMEOUT_SECONDS | `3` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/ai_interaction.py:44 | _IMAGE_DOWNLOAD_TIMEOUT_SECONDS | `60` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/ai_interaction.py:45 | _IMAGE_PROGRESS_TIMEOUT_SECONDS | `5.0` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/api_tokens.py:20 | API_TOKEN_BYTES | `32` | CONSTANT | security |  |
| src/api_tokens.py:22 | API_TOKEN_DISPLAY_PREFIX_CHARS | `8` | CONSTANT | security |  |
| src/api_tokens.py:24 | API_TOKEN_ID_CHARS | `8` | CONSTANT | security |  |
| src/background_tool_jobs.py:19 | _IDLE_POLL_SECONDS | `2` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/bg_jobs.py:64 | _KILL_WAIT_SECONDS | `5` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/builtin_actions.py:32 | _TASK_DEFER_SECONDS | `20 * 60` | CONSTANT | internal scheduling heuristic. |  |
| src/builtin_actions.py:36 | _MODEL_SERVE_REQUEST_TIMEOUT_SECONDS | `30` | CONSTANT | internal API call. |  |
| src/builtin_actions.py:37 | _TIDY_SESSIONS_TIMEOUT_SECONDS | `60` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/builtin_actions.py:39 | _URGENCY_STATE_LOCK_TIMEOUT_SECONDS | `120` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/builtin_actions.py:40 | _URGENCY_LOCK_ATTEMPT_MAX_SECONDS | `0.25` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/builtin_actions.py:41 | _URGENCY_LOCK_ATTEMPT_MIN_SECONDS | `0.01` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/builtin_actions.py:42 | _URGENCY_LOCK_RETRY_MAX_SECONDS | `0.05` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/builtin_actions.py:44 | _MEMORY_TIDY_TEXT_LIMIT_CHARS | `2000` | CONSTANT | heuristic per-memory cut, not model-dependent. |  |
| src/builtin_actions.py:45 | _MEMORY_DUP_MIN_SUBSTRING_CHARS | `24` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/builtin_actions.py:50 | _REMOVED_EXAMPLE_PREVIEW_CHARS | `60` | CONSTANT | UI/display or list bound |  |
| src/builtin_actions.py:61 | _TRANSLATE_MIN_BODY_CHARS | `80` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/builtin_actions.py:84 | _SIG_BODY_MAX_CHARS | `4000` | CONSTANT | heuristic: signature lives at end of email. |  |
| src/builtin_actions.py:88 | _SIG_MIN_CHARS | `15` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/builtin_actions.py:89 | _SIG_MAX_CHARS | `3000` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/builtin_actions.py:93 | _AUDIT_MODEL_QUIET_SECONDS | `20 * 60` | CONSTANT | internal heuristic (wait for idle local model). |  |
| src/builtin_actions.py:96 | _VERDICT_SUBJECT_MAX_CHARS | `200` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/builtin_actions.py:97 | _VERDICT_FROM_MAX_CHARS | `120` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/builtin_actions.py:101 | _URGENCY_BODY_SNIPPET_CHARS | `1600` | CONSTANT | heuristic snippet for per-email classifier. |  |
| src/builtin_mcp.py:23 | _NODE_SERVERS_START_DELAY_SECONDS | `3` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/builtin_mcp.py:24 | _NPX_CACHE_PROBE_TIMEOUT_SECONDS | `5` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/chat_helpers.py:31 | _PROBE_TIMEOUT_SECONDS | `8.0` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/chat_processor.py:18 | _SEARCH_QUERY_HISTORY_TURN_CHARS | `500` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/chat_processor.py:20 | _SEARCH_QUERY_MAX_CHARS | `200` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/chat_processor.py:21 | _GENERATED_SEARCH_QUERY_MAX_CHARS | `150` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/chat_processor.py:33 | _URL_FETCH_MAX_MESSAGE_CHARS | `2000` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/chatgpt_subscription.py:36 | CHATGPT_USAGE_TIMEOUT_SECONDS | `8.0` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/chatgpt_subscription.py:37 | CHATGPT_USAGE_CACHE_TTL_SECONDS | `45.0` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/chatgpt_subscription.py:40 | CHATGPT_MODELS_TIMEOUT_SECONDS | `10.0` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/chatgpt_subscription.py:41 | CHATGPT_OAUTH_TIMEOUT_SECONDS | `15.0` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/chatgpt_subscription.py:42 | CHATGPT_TOKEN_REFRESH_TIMEOUT_SECONDS | `20.0` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/chatgpt_subscription.py:49 | CHATGPT_ACCESS_TOKEN_REFRESH_SKEW_SECONDS | `120` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/chroma_client.py:19 | _CONNECT_TIMEOUT | `float(os.getenv("CHROMADB_CONNECT_TIMEOUT", "2.0"))` | CONSTANT | internal startup guard; env-only (CHROMADB_CONNECT_TIMEOUT). | env-only |
| src/containment.py:143 | _BWRAP_PROBE_TIMEOUT_SECONDS | `3` | CONSTANT | security |  |
| src/containment.py:144 | _PROGRESS_INTERVAL_SECONDS | `2.0` | CONSTANT | security |  |
| src/containment.py:145 | _NAMESPACE_IDENTITY_MAX_BYTES | `4096` | CONSTANT | security |  |
| src/containment.py:147 | _RELEASE_GRACE_SECONDS | `2.0` | CONSTANT | security |  |
| src/containment.py:347 | _ADDRESS_SPACE_LIMIT_SUPPORTED | `sys.platform.startswith("linux")` | CONSTANT | security |  |
| src/cookbook_serve_lifecycle.py:29 | _ENDPOINT_DELETE_TIMEOUT_SECONDS | `8` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/cookbook_serve_lifecycle.py:30 | _SESSION_STOP_TIMEOUT_SECONDS | `15` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/cookbook_serve_lifecycle.py:32 | _STARTUP_DELAY_SECONDS | `20` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/cookbook_serve_lifecycle.py:33 | _TICK_INTERVAL_SECONDS | `60` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/copilot.py:65 | _DEVICE_FLOW_TIMEOUT_SECONDS | `10.0` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/copilot.py:66 | _MODELS_TIMEOUT_SECONDS | `15.0` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/deep_research.py:30 | DEFAULT_MAX_TIME_SECONDS | `300` | CONSTANT | fallback; real value derived from research_run_timeout_seconds. |  |
| src/deep_research.py:34 | DEFAULT_MAX_REPORT_TOKENS | `DEFAULT_SETTINGS["research_max_tokens"]` | CONSTANT | already reads research_max_tokens default. |  |
| src/deep_research.py:35 | DEFAULT_EXTRACTION_TIMEOUT_SECONDS | `90` | CONSTANT | fallback mirror of research_extraction_timeout_seconds; read from DEFAULT_SETTINGS. | duplicated default |
| src/deep_research.py:36 | DEFAULT_PLANNING_TIMEOUT_SECONDS | `90` | CONSTANT | fallback mirror of research_planning_timeout_seconds; read from DEFAULT_SETTINGS. | duplicated default |
| src/deep_research.py:37 | DEFAULT_QUERY_TIMEOUT_SECONDS | `120` | CONSTANT | fallback mirror of research_query_timeout_seconds; but 120 != settings default 90, align to DEFAULT_SETTINGS. | inconsistent fallback |
| src/deep_research.py:43 | MIN_STAGE_TIMEOUT_SECONDS | `15` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/deep_research.py:44 | MAX_STAGE_TIMEOUT_SECONDS | `3600` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/deep_research.py:74 | _HEAVY_GENERATION_TIMEOUT_SECONDS | `180` | CONSTANT | heuristic floor; real timeout already scales with report tokens and run deadline. |  |
| src/deep_research.py:79 | _FETCH_TIMEOUT_SECONDS | `10` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/deep_research.py:80 | _NAV_TRACE_DEFAULT_LIMIT | `8` | CONSTANT | UI/display or list bound |  |
| src/deep_research.py:81 | _NAV_TRACE_REPORT_LIMIT | `12` | CONSTANT | UI/display or list bound |  |
| src/document_actions.py:25 | _FRESH_DOCUMENT_SECONDS | `900` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/document_actions.py:26 | _FRESH_EMPTY_DOCUMENT_SECONDS | `1800` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/document_actions.py:28 | _QUOTE_CHAIN_MAX_ORIGINAL_CHARS | `50` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/document_processor.py:23 | _SCANNED_PAGE_MAX_TEXT_CHARS | `50` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/document_processor.py:25 | _LEGACY_WORD_TIMEOUT_SECONDS | `20` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/document_writing_style.py:5 | MAX_PERSONAL_STYLE_CHARS | `8000` | CONSTANT | storage limit on user-authored text. |  |
| src/editor_agent_model.py:47 | _PROBE_TIMEOUT_SECONDS | `3.0` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/email_calendar_import.py:15 | _YIELD_SECONDS | `0.025` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/email_calendar_settlement.py:31 | LEASE_SECONDS | `600` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/email_calendar_settlement.py:32 | RETRY_SECONDS | `60` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/email_calendar_settlement.py:40 | _SQLITE_TIMEOUT_SECONDS | `10` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/email_calendar_settlement.py:41 | _PENDING_MESSAGES_LIMIT | `3` | CONSTANT | UI/display or list bound |  |
| src/email_task_intent.py:9 | _MAX_SUMMARY_CHARS | `1200` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/email_thread_parser.py:121 | _MAX_HTML_CHARS | `200_000` | CONSTANT | security |  |
| src/endpoint_resolver.py:32 | _SUBPROCESS_TIMEOUT_SECONDS | `5` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/incognito_cleanup.py:53 | DEFAULT_CLEANUP_BATCH_LIMIT | `50` | CONSTANT | UI/display or list bound |  |
| src/integrations.py:165 | _REQUEST_TIMEOUT_SECONDS | `30.0` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/jeff_decision.py:32 | _DEFAULT_TIMEOUT_SECONDS | `4.0` | CONSTANT | internal: already env-configurable (ODYSSEUS_JEFF_TIMEOUT); fail-open. | env-only |
| src/jeff_decision.py:33 | _AVAILABILITY_TIMEOUT_SECONDS | `1.5` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/mcp_manager.py:24 | _HTTP_CONNECT_WAIT_SECONDS | `8.0` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/mcp_manager.py:25 | _STARTUP_CONNECT_TIMEOUT_SECONDS | `20` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/mcp_oauth.py:50 | AUTH_WAIT_SECONDS | `300` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/memory_provider.py:12 | _DEFAULT_LIST_LIMIT | `100` | CONSTANT | UI/display or list bound |  |
| src/model_capabilities.py:188 | REASONING_CONTROL_BUDGET | `reasoning_budget  # Token budget control, e.g. thinkingBudget: 0/-1/N.` | CONSTANT | protocol: capability key name. |  |
| src/model_discovery.py:21 | _TAILSCALE_STATUS_TIMEOUT_SECONDS | `5` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/model_discovery.py:22 | _PORT_PROBE_TIMEOUT_SECONDS | `1.5` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/model_discovery.py:23 | _MODELS_PROBE_TIMEOUT_SECONDS | `3` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/model_discovery.py:25 | _WARMUP_PING_LIMIT | `5` | CONSTANT | UI/display or list bound |  |
| src/model_trust.py:94 | _STALE_TMP_AGE_SECONDS | `3600` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/pdf_forms.py:34 | _LEFT_LABEL_GAP_LIMIT | `200.0` | CONSTANT | UI/display or list bound |  |
| src/pdf_forms.py:35 | _ABOVE_LABEL_GAP_LIMIT | `40.0` | CONSTANT | UI/display or list bound |  |
| src/process_ownership.py:92 | _PS_TIMEOUT_S | `5` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/process_reaper.py:43 | _PS_TIMEOUT_SECONDS | `5` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/prompt_security.py:8 | UNTRUSTED_CONTEXT_POLICY | `(` | CONSTANT | security |  |
| src/prompt_security.py:19 | UNTRUSTED_CONTEXT_HEADER | `(` | CONSTANT | security |  |
| src/realesrgan_wheel_builder.py:188 | _FETCH_TIMEOUT_SECONDS | `30` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/realesrgan_wheel_builder.py:189 | _PROBE_TIMEOUT_SECONDS | `15` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/research_handler.py:57 | _QUERY_SYNTH_TIMEOUT_SECONDS | `15` | CONSTANT | internal floor; setting raises it. |  |
| src/research_handler.py:61 | _PLAN_TIMEOUT_SECONDS | `30` | CONSTANT | internal floor; setting raises it. |  |
| src/research_handler.py:64 | _MIN_QUERY_CHARS | `5` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/research_handler.py:68 | _DEFAULT_MAX_TIME_SECONDS | `300` | CONSTANT | fallback; derived from research_run_timeout_seconds. |  |
| src/research_handler.py:71 | _DEFAULT_RUN_TIMEOUT_SECONDS | `1800` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/research_handler.py:72 | _MIN_RUN_TIMEOUT_SECONDS | `60` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/research_handler.py:73 | MAX_RUN_TIMEOUT_SECONDS | `86400` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/research_handler.py:81 | _DEFAULT_MAX_REPORT_TOKENS | `DEFAULT_SETTINGS["research_max_tokens"]` | CONSTANT | already reads research_max_tokens default. |  |
| src/research_handler.py:82 | _DEFAULT_EXTRACTION_TIMEOUT_SECONDS | `90` | CONSTANT | fallback mirror of setting; read from DEFAULT_SETTINGS. | duplicated default |
| src/research_navigator.py:23 | _DEFAULT_FETCH_TIMEOUT_SECONDS | `10` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/research_navigator.py:24 | _BROWSER_READ_TIMEOUT_SECONDS | `45` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/secret_storage.py:360 | _FERNET_MIN_BYTES | `_FERNET_OVERHEAD + 16` | CONSTANT | security |  |
| src/service_health.py:62 | _PROBE_TIMEOUT | `4` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/service_health.py:64 | _FANOUT_BUDGET | `8` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/session_search.py:23 | DEFAULT_SEARCH_LIMIT | `20` | CONSTANT | UI/display or list bound |  |
| src/session_search.py:24 | MAX_SEARCH_LIMIT | `100` | CONSTANT | UI/display or list bound |  |
| src/session_search.py:27 | _SNIPPET_RADIUS_CHARS | `60` | CONSTANT | UI/display or list bound |  |
| src/skill_index.py:20 | _CACHE_LIMIT | `16` | CONSTANT | UI/display or list bound |  |
| src/spec_driver.py:26 | _DEFAULT_MAX_TOKENS | `768` | CONSTANT | internal: spec driver is disabled (yields refusal); dead default. | dead code |
| src/spec_router.py:46 | _CONVERSATION_TURN_LIMIT | `4` | CONSTANT | UI/display or list bound |  |
| src/spec_router.py:49 | _BUSY_RETRY_SECONDS | `0.1` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/spec_router.py:50 | _BUSY_RETRY_MARGIN_SECONDS | `0.15` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/task_scheduler.py:35 | _SCHEDULER_START_DELAY_SECONDS | `10` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/task_scheduler.py:36 | _NOTE_PINGS_START_DELAY_SECONDS | `30` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/task_scheduler.py:37 | _NOTE_PINGS_INTERVAL_SECONDS | `60  # 1 min` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/task_scheduler.py:38 | _EVENT_PINGS_START_DELAY_SECONDS | `90` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/task_scheduler.py:39 | _EVENT_PINGS_INTERVAL_SECONDS | `600  # 10 min` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/task_scheduler.py:41 | _FOREGROUND_GATE_GRACE_SECONDS | `0.1` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/task_scheduler.py:42 | _FOREGROUND_POLL_SECONDS | `0.25` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/task_scheduler.py:43 | _MINIFLUX_TIMEOUT_SECONDS | `10` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/task_scheduler.py:45 | _TASK_EMAIL_TIMEOUT_SECONDS | `30` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/teacher_escalation.py:43 | _REPLY_SNIPPET_CHARS | `800` | CONSTANT | UI/display or list bound |  |
| src/tls_overrides.py:83 | _SHARED_SSL_CONTEXT | `_build_ssl_context()` | CONSTANT | security |  |
| src/tool_approval_scopes.py:22 | CHAT_SESSION_APPROVAL_CONTEXT_MARKER | `_tool_approval_chat_session_granted` | CONSTANT | security |  |
| src/tool_approvals.py:38 | DEFAULT_APPROVAL_TTL_SECONDS | `10 * 60` | CONSTANT | security |  |
| src/tool_approvals.py:53 | _MAX_APPROVAL_TOOL_NAME_CHARS | `512` | CONSTANT | security |  |
| src/tool_approvals.py:54 | _MAX_APPROVAL_CONTINUATION_QUERY_CHARS | `4000` | CONSTANT | security |  |
| src/tool_capabilities.py:870 | _CONTROL_PLANE_CONTEXT_SOURCES | `frozenset(` | CONSTANT | security |  |
| src/tool_execution.py:70 | _MISSING_TOOL_SECURITY_CONTEXT | `_MissingToolSecurityContext()` | CONSTANT | security |  |
| src/tool_execution.py:71 | NO_TOOL_SECURITY_CONTEXT | `_NoToolSecurityContext()` | CONSTANT | security |  |
| src/tool_execution.py:342 | _BRIDGE_JOB_POLL_DEADLINE_SECONDS | `120.0` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/tool_execution.py:343 | _BRIDGE_JOB_POLL_SECONDS | `0.25` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/tool_execution.py:344 | _BRIDGE_POLL_TIMEOUT_S | `30.0` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/tool_execution.py:345 | _BRIDGE_FILE_OP_TIMEOUT_S | `60.0` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/tool_output_limit.py:23 | TOOL_OUTPUT_CONTEXT_SHARE | `0.02` | CONSTANT | internal: already derives; tool_output_max_chars setting overrides. |  |
| src/tool_output_limit.py:27 | MIN_SCALED_TOOL_OUTPUT_CHARS | `MAX_OUTPUT_CHARS` | CONSTANT | floor for derived limit (old 10k cap); fine. |  |
| src/tool_output_limit.py:29 | MIN_EXPLICIT_TOOL_OUTPUT_CHARS | `1000` | CONSTANT | security/UX guard for explicit setting. |  |
| src/tool_utils.py:15 | TOOL_OUTPUT_LIMIT | `ContextVar("tool_output_chars", default=None)` | CONSTANT | internal ContextVar plumbing for derived limit. |  |
| src/tools/calendar.py:25 | _REMINDER_DEDUP_SCAN_LIMIT | `25` | CONSTANT | UI/display or list bound |  |
| src/tools/contacts.py:14 | _INTERNAL_REQUEST_TIMEOUT_SECONDS | `30` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/tools/contacts.py:16 | _CONTACT_LIST_LIMIT | `20` | CONSTANT | UI/display or list bound |  |
| src/tools/cookbook.py:40 | _COOKBOOK_STATE_TIMEOUT_SECONDS | `10` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/tools/cookbook.py:41 | _ENDPOINT_REGISTER_TIMEOUT_SECONDS | `30` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/tools/cookbook.py:43 | _LAUNCH_REQUEST_TIMEOUT_SECONDS | `30` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/tools/cookbook.py:44 | _TASK_STATUS_TIMEOUT_SECONDS | `15` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/tools/cookbook.py:45 | _KILL_EXEC_TIMEOUT_SECONDS | `15` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/tools/cookbook.py:46 | _TAIL_EXEC_TIMEOUT_SECONDS | `20` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/tools/cookbook.py:47 | _ADOPT_PROBE_TIMEOUT_SECONDS | `10` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/tools/cookbook.py:48 | _CACHED_MODELS_SCAN_TIMEOUT_SECONDS | `60` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/tools/cookbook.py:50 | _TMUX_KILL_TIMEOUT_SECONDS | `5` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/tools/cookbook.py:52 | _HF_MODEL_INFO_TIMEOUT_SECONDS | `20` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/tools/cookbook.py:53 | _HF_SEARCH_TIMEOUT_SECONDS | `30` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/tools/cookbook.py:54 | _DEFAULT_HF_SEARCH_LIMIT | `10` | CONSTANT | UI/display or list bound |  |
| src/tools/cookbook.py:55 | _MAX_HF_SEARCH_LIMIT | `25` | CONSTANT | UI/display or list bound |  |
| src/tools/cookbook.py:68 | _LOG_LINE_CHARS | `220` | CONSTANT | UI/display or list bound |  |
| src/tools/cookbook.py:70 | _REGISTER_CMD_PREVIEW_CHARS | `200` | CONSTANT | UI/display or list bound |  |
| src/tools/cookbook.py:71 | _CMD_PREVIEW_CHARS | `140` | CONSTANT | UI/display or list bound |  |
| src/tools/cookbook.py:72 | _MAX_ERROR_CHARS | `200` | CONSTANT | UI/display or list bound |  |
| src/tools/cookbook.py:73 | _HF_ERROR_CHARS | `300` | CONSTANT | UI/display or list bound |  |
| src/tools/cookbook.py:74 | _SCAN_ERROR_REASON_CHARS | `500` | CONSTANT | UI/display or list bound |  |
| src/tools/cookbook.py:1090 | _TMUX_QUERY_TIMEOUT_S | `5` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/tools/notes.py:61 | _DUPLICATE_NOTE_SCAN_LIMIT | `50` | CONSTANT | UI/display or list bound |  |
| src/tools/notes.py:63 | _REMINDER_DEDUP_SCAN_LIMIT | `25` | CONSTANT | UI/display or list bound |  |
| src/tools/research.py:25 | _START_TIMEOUT_SECONDS | `30` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/tools/research.py:26 | _MAX_ERROR_CHARS | `200` | CONSTANT | UI/display or list bound |  |
| src/tools/search.py:13 | _DEFAULT_SEARCH_LIMIT | `20` | CONSTANT | UI/display or list bound |  |
| src/tools/search.py:16 | _CONTEXT_SNIPPET_CHARS | `180` | CONSTANT | UI/display or list bound |  |
| src/tools/system.py:23 | _TASK_NAME_FROM_PROMPT_CHARS | `50` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/tools/system.py:24 | _OPENAPI_FETCH_TIMEOUT_SECONDS | `15` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/tools/system.py:25 | _ENDPOINT_SUMMARY_CHARS | `140` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/tools/system.py:28 | _APP_API_CALL_TIMEOUT_SECONDS | `60` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |
| src/tools/vault.py:15 | _MAX_ERROR_CHARS | `300` | CONSTANT | UI/display or list bound |  |
| src/upload_handler.py:28 | _RECENT_UPLOAD_WINDOW_SECONDS | `10.0` | CONSTANT | internal/heuristic-not-model-dependent |  |
| src/upload_limits.py:7 | DEFAULT_CHAT_UPLOAD_MAX_BYTES | `10 * 1024 * 1024` | CONSTANT | storage/security guard. |  |
| src/upload_limits.py:41 | GALLERY_UPLOAD_MAX_BYTES | `read_byte_limit_env(` | CONSTANT | storage/security guard; env-only, acceptable. | env-only |
| src/upload_limits.py:44 | GALLERY_TRANSFORM_UPLOAD_MAX_BYTES | `read_byte_limit_env(` | CONSTANT | storage/security guard; env-only, acceptable. | env-only |
| src/upload_limits.py:47 | EDITOR_DRAFT_MAX_BYTES | `read_byte_limit_env(` | CONSTANT | storage/security guard; env-only, acceptable. | env-only |
| src/upload_limits.py:50 | MEMORY_IMPORT_MAX_BYTES | `read_byte_limit_env(` | CONSTANT | storage/security guard; env-only, acceptable. | env-only |
| src/upload_limits.py:53 | PERSONAL_UPLOAD_MAX_BYTES | `read_byte_limit_env(` | CONSTANT | storage/security guard; env-only, acceptable. | env-only |
| src/upload_limits.py:56 | EMAIL_COMPOSE_UPLOAD_MAX_BYTES | `read_byte_limit_env(` | CONSTANT | storage/security guard; env-only, acceptable. | env-only |
| src/upload_limits.py:59 | STT_MAX_AUDIO_BYTES | `read_byte_limit_env(` | CONSTANT | storage/security guard; env-only, acceptable. | env-only |
| src/upload_limits.py:62 | ICS_MAX_BYTES | `read_byte_limit_env(` | CONSTANT | storage/security guard; env-only, acceptable. | env-only |
| src/url_security.py:39 | _MAX_URL_CHARS | `2048` | CONSTANT | security |  |
| src/webhook_manager.py:43 | _MAX_URL_CHARS | `2048` | CONSTANT | security |  |
| src/webhook_manager.py:44 | _MAX_ERROR_CHARS | `200` | CONSTANT | UI/display or list bound |  |
| src/webhook_manager.py:45 | _DELIVERY_TIMEOUT_SECONDS | `10` | CONSTANT | protocol/network or internal timing (not model-speed dependent) |  |

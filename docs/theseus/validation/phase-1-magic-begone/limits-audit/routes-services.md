# Audit C: hardcoded limits (351 rows)

**Counts:** PRIORITY 22, SETTING 59, DERIVE 28, CONSTANT 242.

**Two shared fixes cover most rows:**
1. A `reasoning_headroom_tokens` setting (default 8192). Add it to `max_tokens` on utility calls whenever the model thinks (`_supports_thinking` or reasoning-mandatory), and cap the total at the model's reported max output and remaining context. `thinking_mode="off"` alone does not help: o-series, GPT-5 and OpenRouter reasoning-required models ignore it, and many call sites pass `reasoning_effort` instead.
2. A `background_llm_timeout_seconds` setting (default 180) with a `local_llm_timeout_multiplier` (default 2). This replaces about 28 per-call LLM timeouts between 15 and 240 s.

**Top 10:**
1. app.py:235 REQUEST_HARD_TIMEOUT=45 (env-only) cuts every non-exempt route at 45 s. That includes compact (60), merge (120), email summarize/translate (180), extract-style, memory import and task draft, so their longer timeouts never apply.
2. routes/chat_helpers.py:43 _TITLE_MAX_TOKENS=64 is sent together with `reasoning_effort=title_effort`, so thinking is on with a 64-token cap. The result is an empty title.
3. routes/session_routes.py:46 _COMPACT_MAX_TOKENS=1024 runs with reasoning on. Thinking eats the budget for the compaction summary, and 1024 is too small for long chats anyway.
4. routes/memory/memory_routes.py:24 (500) and services/memory/memory_extractor.py:40/41 (4096/1200) run with `effort_for_call` reasoning on. The code comment itself says 4096 is "enough once thinking has room".
5. Email replies: email_routes.py:167/172 (1536/2048), email_pollers.py:76 (1024), mcp email_server.py:95 (1024). These are small budgets, and the full-reply retry (4096) is smaller than the first attempt (6144). They need one `email_reply_max_tokens` setting plus headroom.
6. Classifier and short-output calls with no thinking control: task classify 20, urgency 200, spam 512, junk 200, reminder 200, task draft 400, preset generate 500, calendar parse 512. Several strip `<think>` afterwards, so the code expects thinking but leaves no budget for it.
7. routes/model_routes.py:101 _PROBE_MAX_TOKENS=5. Reasoning models return empty output and some APIs reject budgets under 16, so the probe can report a working model as failed. Also, the 8 s probe and 5 s warmup are too short for a cold-loading local model (proposed setting `model_probe_timeout_seconds`).
8. Big fixed budgets above many models' max output: evaluation judge 32768, merge/calendar/audit/revision 16384. Derive these as min(value, reported max output). `fit_output_token_budget` only clamps to the context window.
9. Context-blind character caps on model input: attachments/body 6000, search excerpt 3000, YouTube 8000/12000, judge clip 24000, memory import 15000. Derive them from the context window (fraction x chars per token, current value as the floor).
10. Research run length ignores the existing `research_run_timeout_seconds` (1800) setting. The route's pydantic default is a fixed 300 (src/deep_research.py DEFAULT_MAX_TIME_SECONDS), so `default_max_time(hard_timeout)` never runs. services/research/* repeats the 300. hwfit has a related problem: a model with no reported context is assumed to have 4096 (fit.py:100), and the default target is 4096.

Also: shell, setup and editor/image/TTS/STT timeouts depend on hardware and should be settings (grouped as marked). The TTS 5000-character cap is higher than OpenAI's 4096 limit. Existing settings that are env-only: REQUEST_HARD_TIMEOUT, ODYSSEUS_IMAP_TIMEOUT_SECONDS, EMAIL_SOCKET_TIMEOUT. Existing settings that are ignored: research_run_timeout_seconds (via the route default).

| File:line | Name | Value | Verdict | Proposed setting / derivation / reason | Flags |
|---|---|---|---|---|---|
| app.py:235 | REQUEST_HARD_TIMEOUT | `float(os.getenv("REQUEST_HARD_TIMEOUT", "45"))` | PRIORITY | Env-only. Make request_hard_timeout_seconds setting (default 45) or exempt LLM routes. | a: clamps compact(60)/merge(120)/email summarize(180)/style/translate/memory import/task draft |
| mcp_servers/email_server.py:95 | _AI_REPLY_MAX_TOKENS | `1024` | PRIORITY | No thinking control. Same setting as email_reply_max_tokens. | b |
| routes/calendar_routes.py:30 | _EVENT_PARSE_MAX_TOKENS | `512` | PRIORITY | No thinking_mode off. JSON event parse; add reasoning headroom. | b |
| routes/chat_helpers.py:41 | _SPEC_TITLE_MAX_TOKENS | `32` | PRIORITY | thinking_mode=off, but reasoning-mandatory models (o-series, GPT-5, OpenRouter required) ignore it. Use reasoning headroom. | b: 32 tok, empty title |
| routes/chat_helpers.py:43 | _TITLE_MAX_TOKENS | `64` | PRIORITY | Passes reasoning_effort=title_effort, so thinking is ON for some users with a 64-token cap. Add reasoning headroom. | b: thinking eats all 64 |
| routes/document/document_routes.py:32 | _JUNK_CLASSIFY_MAX_TOKENS | `200` | PRIORITY | No thinking control. Add headroom. | b |
| routes/email/email_pollers.py:76 | _REPLY_MAX_TOKENS | `1024` | PRIORITY | Auto-reply 1024 with reasoning_effort="" (provider default may think). Group email_reply_max_tokens. | b |
| routes/email/email_pollers.py:81 | _URGENCY_MAX_TOKENS | `200` | PRIORITY | No thinking off; strip_think after. Add headroom. | b |
| routes/email/email_pollers.py:85 | _SPAM_MAX_TOKENS | `512` | PRIORITY | No thinking off; strip_think after. Add headroom. | b |
| routes/email/email_routes.py:167 | _FAST_REPLY_MAX_TOKENS | `1536` | PRIORITY | Group email_reply_max_tokens; thinking off not honored by mandatory reasoners. Add headroom. | b |
| routes/email/email_routes.py:172 | _FAST_RETRY_MAX_TOKENS | `2048` | PRIORITY | Retry budget: same group as 167 (email_reply_max_tokens x retry factor). | b |
| routes/memory/memory_routes.py:24 | _SUMMARY_MAX_TOKENS | `500` | PRIORITY | Uses reasoning_effort=effort_for_call: thinking ON with a 500-token cap. Add headroom. | b |
| routes/model_routes.py:101 | _PROBE_MAX_TOKENS | `5` | PRIORITY | 5 tokens: reasoning models answer empty, and some APIs reject a small budget (min 16). Use 16+ or headroom. | b: false "failed" probe |
| routes/note/note_routes.py:96 | _REMINDER_SYNTHESIS_MAX_TOKENS | `200` | PRIORITY | No thinking control; strip_think after means thinking was expected. Add headroom. | b |
| routes/preset_routes.py:19 | _GENERATE_MAX_TOKENS | `500` | PRIORITY | No thinking control. Setting preset_generate_max_tokens or headroom derive. | b |
| routes/session_routes.py:46 | _COMPACT_MAX_TOKENS | `1024` | PRIORITY | Compaction with reasoning_effort ON and 1024 cap: thinking truncates the summary. Setting compact_max_tokens (default 4096), plus headroom. | b; also too small for long chats |
| routes/task/task_routes.py:42 | _CLASSIFY_MAX_TOKENS | `20` | PRIORITY | 20 tokens; thinking_mode=off, not honored by reasoning-mandatory models. Add headroom. | b |
| routes/task/task_routes.py:54 | _DRAFT_MAX_TOKENS | `400` | PRIORITY | No thinking control; _strip_think after. Add headroom. | b |
| services/memory/memory_extractor.py:40 | _FACT_EXTRACTION_MAX_TOKENS | `4096` | PRIORITY | Comment admits "enough once thinking has room"; high-effort thinking can exceed 4096. Headroom derive. | b |
| services/memory/memory_extractor.py:41 | _CONTINUITY_MAX_TOKENS | `1200` | PRIORITY | reasoning_effort ON with a 1200 cap. Add headroom. | b |
| services/skills/agent_runner.py:17 | _SKILL_TEST_MAX_TOKENS | `4096` | PRIORITY | Agent run capped at 4096 per step. Thinking plus tool calls exhaust it. Derive from model max output. | b |
| services/skills/evaluation.py:32 | _QUICK_CHECK_MAX_TOKENS | `4096` | PRIORITY | Judge quick check 4096; reasoning judge can exhaust. Headroom. | b |
| app.py:31 | _WARMUP_REQUEST_TIMEOUT_SECONDS | `5.0` | SETTING | Warmup GET 5s; a big local model loading exceeds it. Group model_probe_timeout_seconds. |  |
| app.py:32 | _MODEL_KEEPALIVE_INTERVAL_SECONDS | `60` | SETTING | model_keepalive_interval_seconds (default 60; 0 disables) since it keeps VRAM busy. |  |
| mcp_servers/email_server.py:96 | _AI_REPLY_TIMEOUT_SECONDS | `60` | SETTING | Group: background_llm_timeout_seconds (default 180); x local_llm_timeout_multiplier (default 2) for local endpoints. |  |
| mcp_servers/image_gen_server.py:31 | _IMAGE_READ_TIMEOUT_SECONDS | `300.0` | SETTING | image_generation_timeout_seconds (default 300); depends on GPU/model. |  |
| routes/calendar_routes.py:31 | _EVENT_PARSE_TIMEOUT_SECONDS | `20` | SETTING | Group: background_llm_timeout_seconds (default 180); x local_llm_timeout_multiplier (default 2) for local endpoints. | local reasoning models exceed 15-20s |
| routes/chat_helpers.py:42 | _SPEC_TITLE_TIMEOUT_SECONDS | `20` | SETTING | Group: background_llm_timeout_seconds (default 180); x local_llm_timeout_multiplier (default 2) for local endpoints. | local reasoning models exceed 15-20s |
| routes/chat_helpers.py:44 | _TITLE_TIMEOUT_SECONDS | `15` | SETTING | Group: background_llm_timeout_seconds (default 180); x local_llm_timeout_multiplier (default 2) for local endpoints. | local reasoning models exceed 15-20s |
| routes/chat_helpers.py:50 | _EXTRACTION_MAX_WAIT_SECONDS | `120.0` | SETTING | Group: background_llm_timeout_seconds (default 180); x local_llm_timeout_multiplier (default 2) for local endpoints. |  |
| routes/cookbook/endpoint_registration.py:16 | _PROBE_TIMEOUT_SECONDS | `5` | SETTING | Group model_probe_timeout_seconds. |  |
| routes/cookbook_routes.py:96 | _REMOTE_SETUP_TIMEOUT_SECONDS | `120` | SETTING | Group setup_command_timeout_seconds. |  |
| routes/document/document_routes.py:33 | _JUNK_CLASSIFY_TIMEOUT_SECONDS | `30` | SETTING | Group: background_llm_timeout_seconds (default 180); x local_llm_timeout_multiplier (default 2) for local endpoints. |  |
| routes/document/document_routes.py:34 | _FIELD_DETECTION_MAX_TOKENS | `2000` | SETTING | Group utility_max_tokens_large; add headroom for reasoning. | b mild |
| routes/editor_agent_routes.py:112 | _BRIDGE_DEFAULT_TIMEOUT | `330.0` | SETTING | editor_step_timeout_seconds (default 330); local diffusion speed is hardware-dependent. | a: clamped by _MAX_BRIDGE_TIMEOUT 900 |
| routes/editor_agent_routes.py:149 | _MAX_BRIDGE_TIMEOUT_SECONDS | `900` | SETTING | Max of editor_step_timeout_seconds; allow raising (slow GPUs). | a |
| routes/email/email_helpers.py:57 | DEFAULT_EMAIL_SUMMARY_MAX_TOKENS | `DEFAULT_SETTINGS[EMAIL_SUMMARY_MAX_TOKENS_SETTING]` | SETTING | Existing setting email_summary_max_tokens (8192). Keep; good. |  |
| routes/email/email_helpers.py:62 | _LLM_TIMEOUT_SECONDS | `180` | SETTING | Group: background_llm_timeout_seconds (default 180); x local_llm_timeout_multiplier (default 2) for local endpoints. |  |
| routes/email/email_helpers.py:75 | _CONTEXT_EMAIL_LIMIT | `3` | SETTING | Group email_reply_context_count (default 3) with email_routes 163/164. |  |
| routes/email/email_pollers.py:73 | _SUMMARY_TIMEOUT_SECONDS | `240` | SETTING | Group: background_llm_timeout_seconds (default 180); x local_llm_timeout_multiplier (default 2) for local endpoints. |  |
| routes/email/email_pollers.py:77 | _REPLY_TIMEOUT_SECONDS | `90` | SETTING | Group: background_llm_timeout_seconds (default 180); x local_llm_timeout_multiplier (default 2) for local endpoints. |  |
| routes/email/email_pollers.py:80 | _CALENDAR_TIMEOUT_SECONDS | `75` | SETTING | Group: background_llm_timeout_seconds (default 180); x local_llm_timeout_multiplier (default 2) for local endpoints. |  |
| routes/email/email_pollers.py:82 | _URGENCY_TIMEOUT_SECONDS | `60` | SETTING | Group: background_llm_timeout_seconds (default 180); x local_llm_timeout_multiplier (default 2) for local endpoints. |  |
| routes/email/email_pollers.py:86 | _SPAM_TIMEOUT_SECONDS | `120` | SETTING | Group: background_llm_timeout_seconds (default 180); x local_llm_timeout_multiplier (default 2) for local endpoints. |  |
| routes/email/email_routes.py:155 | _STYLE_MAX_TOKENS | `2048` | SETTING | Group utility_max_tokens_large (default 4096) + headroom. | b mild |
| routes/email/email_routes.py:158 | _SUMMARY_TIMEOUT_SECONDS | `180` | SETTING | Group: background_llm_timeout_seconds (default 180); x local_llm_timeout_multiplier (default 2) for local endpoints. | a: REQUEST_HARD_TIMEOUT 45s cuts it |
| routes/email/email_routes.py:164 | _REPLY_CONTEXT_LIMIT | `3` | SETTING | email_reply_context_count (default 3). |  |
| routes/email/email_routes.py:168 | _FULL_REPLY_MAX_TOKENS | `6144` | SETTING | email_reply_max_tokens_full (default 6144); cap at model max output. |  |
| routes/email/email_routes.py:169 | _FAST_REPLY_TIMEOUT_SECONDS | `120` | SETTING | Group: background_llm_timeout_seconds (default 180); x local_llm_timeout_multiplier (default 2) for local endpoints. |  |
| routes/email/email_routes.py:170 | _FULL_REPLY_TIMEOUT_SECONDS | `180` | SETTING | Group: background_llm_timeout_seconds (default 180); x local_llm_timeout_multiplier (default 2) for local endpoints. |  |
| routes/email/email_routes.py:173 | _FULL_RETRY_MAX_TOKENS | `4096` | SETTING | Full retry LOWER (4096) than first try (6144): retry shrinks budget. Tie to email_reply setting. | a; b |
| routes/email/email_routes.py:174 | _FAST_RETRY_TIMEOUT_SECONDS | `90` | SETTING | Group: background_llm_timeout_seconds (default 180); x local_llm_timeout_multiplier (default 2) for local endpoints. |  |
| routes/email/email_routes.py:175 | _FULL_RETRY_TIMEOUT_SECONDS | `120` | SETTING | Group: background_llm_timeout_seconds (default 180); x local_llm_timeout_multiplier (default 2) for local endpoints. |  |
| routes/embedding_routes.py:33 | _PROBE_TIMEOUT_SECONDS | `10` | SETTING | Group model_probe_timeout_seconds. |  |
| routes/memory/memory_routes.py:25 | _IMPORT_MAX_TOKENS | `2000` | SETTING | Group utility_max_tokens_large; add headroom. | b mild |
| routes/model_routes.py:95 | _LOCAL_LIST_TIMEOUT_SECONDS | `15.0` | SETTING | local_model_list_timeout_seconds (default 15); busy local servers answer slowly. Group 96,97. |  |
| routes/model_routes.py:96 | _OLLAMA_LIST_TIMEOUT_SECONDS | `3.0` | SETTING | Group local_model_list_timeout_seconds; 3s too short for loaded Ollama. |  |
| routes/model_routes.py:97 | _DEFAULT_LIST_TIMEOUT_SECONDS | `2.0` | SETTING | Group local_model_list_timeout_seconds. |  |
| routes/model_routes.py:100 | _PROBE_TIMEOUT_SECONDS | `10` | SETTING | Group model_probe_timeout_seconds (same decision as 102). |  |
| routes/model_routes.py:102 | _MODEL_PROBE_TIMEOUT_SECONDS | `8` | SETTING | model_probe_timeout_seconds (default 8); a cold-loading local model takes longer. Group with 100 and endpoint_registration. | local cold start |
| routes/note/note_routes.py:97 | _REMINDER_SYNTHESIS_TIMEOUT_SECONDS | `30` | SETTING | Group: background_llm_timeout_seconds (default 180); x local_llm_timeout_multiplier (default 2) for local endpoints. |  |
| routes/session_routes.py:47 | _COMPACT_TIMEOUT_SECONDS | `60` | SETTING | Group: background_llm_timeout_seconds (default 180); x local_llm_timeout_multiplier (default 2) for local endpoints. | a: REQUEST_HARD_TIMEOUT 45s cuts it |
| routes/session_routes.py:52 | _MERGE_TIMEOUT_SECONDS | `120` | SETTING | Group: background_llm_timeout_seconds (default 180); x local_llm_timeout_multiplier (default 2) for local endpoints. | a: REQUEST_HARD_TIMEOUT 45s cuts it |
| routes/shell_routes.py:72 | _SYSTEM_DEPS_TIMEOUT_SECONDS | `180` | SETTING | setup_command_timeout_seconds (default 180); hardware/network-dependent. Group 75, cookbook 96. |  |
| routes/shell_routes.py:75 | _REBUILD_TIMEOUT_SECONDS | `30` | SETTING | Group setup_command_timeout_seconds; 30s rebuild short on slow machines. |  |
| routes/shell_routes.py:581 | EXEC_TIMEOUT | `30` | SETTING | shell_exec_timeout_seconds (default 30); group with services/shell 30. |  |
| routes/shell_routes.py:582 | STREAM_TIMEOUT | `120` | SETTING | shell_stream_timeout_seconds (default 120); group services/shell 120. |  |
| routes/task/task_routes.py:43 | _CLASSIFY_TIMEOUT_SECONDS | `15` | SETTING | Group: background_llm_timeout_seconds (default 180); x local_llm_timeout_multiplier (default 2) for local endpoints. | local reasoning models exceed 15-20s |
| routes/task/task_routes.py:55 | _DRAFT_TIMEOUT_SECONDS | `45` | SETTING | Group: background_llm_timeout_seconds (default 180); x local_llm_timeout_multiplier (default 2) for local endpoints. | a: REQUEST_HARD_TIMEOUT 45s cuts it |
| routes/webhook/webhook_routes.py:32 | _RUN_TIMEOUT_SECONDS | `120` | SETTING | Group: background_llm_timeout_seconds (default 180); x local_llm_timeout_multiplier (default 2) for local endpoints. |  |
| services/hwfit/fit.py:91 | _DEFAULT_CONTEXT_TARGET | `4096` | SETTING | hwfit default context target (default 8192+); 4096 is unrealistic for current use. | c |
| services/hwfit/image_models.py:48 | _VRAM_BUDGET_USABLE_FRACTION | `0.90` | SETTING | hwfit_vram_headroom_fraction (default 0.90); hardware/driver dependent. |  |
| services/memory/memory_extractor.py:44 | _AUDIT_TIMEOUT_SECONDS | `120` | SETTING | Group: background_llm_timeout_seconds (default 180); x local_llm_timeout_multiplier (default 2) for local endpoints. |  |
| services/memory/skill_extractor.py:57 | _EXTRACTION_TIMEOUT_SECONDS | `30` | SETTING | Group: background_llm_timeout_seconds (default 180); x local_llm_timeout_multiplier (default 2) for local endpoints. |  |
| services/shell/service.py:10 | _DEFAULT_TIMEOUT_SECONDS | `30` | SETTING | Group shell_exec_timeout_seconds. |  |
| services/shell/service.py:12 | _STREAM_TIMEOUT_SECONDS | `120` | SETTING | Group shell_stream_timeout_seconds. |  |
| services/skills/evaluation.py:29 | _JUDGE_TIMEOUT_SECONDS | `180` | SETTING | Group: background_llm_timeout_seconds (default 180); x local_llm_timeout_multiplier (default 2) for local endpoints. |  |
| services/skills/evaluation.py:31 | _RUBRIC_TIMEOUT_SECONDS | `120` | SETTING | Group: background_llm_timeout_seconds (default 180); x local_llm_timeout_multiplier (default 2) for local endpoints. |  |
| services/skills/evaluation.py:33 | _QUICK_CHECK_TIMEOUT_SECONDS | `90` | SETTING | Group: background_llm_timeout_seconds (default 180); x local_llm_timeout_multiplier (default 2) for local endpoints. |  |
| services/stt/stt_service.py:14 | _TRANSCRIBE_TIMEOUT_SECONDS | `60` | SETTING | stt_timeout_seconds (default 60, or scale with audio length); local Whisper on CPU slow. |  |
| services/tts/tts_service.py:22 | _SYNTHESIS_TIMEOUT_SECONDS | `60` | SETTING | tts_timeout_seconds (default 60); local TTS on CPU is slow. |  |
| mcp_servers/email_server.py:92 | _READ_BODY_MAX_CHARS | `8000` | DERIVE | DERIVE: chars = fraction of context window (model_context.get_context_length) x ~3.5 chars/token; keep current as floor. | c: assumes small context |
| mcp_servers/email_server.py:94 | _AI_REPLY_ORIGINAL_MAX_CHARS | `6000` | DERIVE | DERIVE: chars = fraction of context window (model_context.get_context_length) x ~3.5 chars/token; keep current as floor. | c: assumes small context |
| mcp_servers/email_server.py:100 | _ATTACHMENT_CONTENT_MAX_CHARS | `12000` | DERIVE | DERIVE: chars = fraction of context window (model_context.get_context_length) x ~3.5 chars/token; keep current as floor. | c: assumes small context |
| routes/cookbook_routes.py:106 | _READY_WATCHDOG_WAITS_SECONDS | `[25, 35, 60, 180]` | DERIVE | Model-load watchdog; scale with model size (GB) and disk/GPU speed, or setting serve_ready_timeout_seconds. | c |
| routes/email/email_helpers.py:53 | _DEFAULT_BODY_LIMIT | `6000` | DERIVE | DERIVE: chars = fraction of context window (model_context.get_context_length) x ~3.5 chars/token; keep current as floor. | c: assumes small context |
| routes/email/email_helpers.py:61 | _LLM_MAX_TOKENS | `8192` | DERIVE | Default for email LLM helpers; derive from model max output, min(setting, reported). |  |
| routes/email/email_helpers.py:71 | _ATTACHMENT_TEXT_MAX_CHARS | `6000` | DERIVE | DERIVE: chars = fraction of context window (model_context.get_context_length) x ~3.5 chars/token; keep current as floor. | c: assumes small context |
| routes/email/email_helpers.py:77 | _CONTEXT_MAX_ATTACHMENT_CHARS | `4000` | DERIVE | DERIVE: chars = fraction of context window (model_context.get_context_length) x ~3.5 chars/token; keep current as floor. | c: assumes small context |
| routes/email/email_pollers.py:71 | _ATTACHMENT_TEXT_MAX_CHARS | `6000` | DERIVE | DERIVE: chars = fraction of context window (model_context.get_context_length) x ~3.5 chars/token; keep current as floor. | c: assumes small context |
| routes/email/email_pollers.py:79 | _CALENDAR_MAX_TOKENS | `16384` | DERIVE | 16384 exceeds many local models max output; derive min(16384, reported max output). | c |
| routes/email/email_routes.py:156 | _ATTACHMENT_TEXT_MAX_CHARS | `6000` | DERIVE | DERIVE: chars = fraction of context window (model_context.get_context_length) x ~3.5 chars/token; keep current as floor. | c: assumes small context |
| routes/email/email_routes.py:165 | _REPLY_BODY_LIMIT | `6000` | DERIVE | DERIVE: chars = fraction of context window (model_context.get_context_length) x ~3.5 chars/token; keep current as floor. | c: assumes small context |
| routes/memory/memory_routes.py:26 | _IMPORT_MAX_CHARS | `15000` | DERIVE | DERIVE: chars = fraction of context window (model_context.get_context_length) x ~3.5 chars/token; keep current as floor. | c: assumes small context |
| routes/session_routes.py:51 | _MERGE_MAX_TOKENS | `16384` | DERIVE | Merge 16384; derive min(value, reported max output, context remaining). | c |
| services/hwfit/fit.py:100 | _DEFAULT_MODEL_CONTEXT | `4096` | DERIVE | Use model_context known table / DEFAULT_CONTEXT instead of 4096 when not reported. | c: assumes 4k model |
| services/memory/memory_extractor.py:42 | _CONTINUITY_MAX_CHARS | `6000` | DERIVE | DERIVE: chars = fraction of context window (model_context.get_context_length) x ~3.5 chars/token; keep current as floor. | c: assumes small context |
| services/memory/memory_extractor.py:43 | _AUDIT_MAX_TOKENS | `16384` | DERIVE | 16384; derive from reported max output. | c |
| services/research/research_handler.py:32 | _DEFAULT_MAX_TIME_SECONDS | `300` | DERIVE | Same as above; duplicate of src/deep_research.py default. | duplicate |
| services/research/service.py:16 | _DEFAULT_MAX_TIME_SECONDS | `300` | DERIVE | Use research_handler.default_max_time(research_run_timeout_seconds) instead of fixed 300. | duplicate |
| services/search/core.py:76 | _EXCERPT_MAX_CHARS | `3000` | DERIVE | DERIVE: chars = fraction of context window (model_context.get_context_length) x ~3.5 chars/token; keep current as floor. | c |
| services/skills/evaluation.py:24 | _TRANSCRIPT_CLIP_CHARS | `24000` | DERIVE | DERIVE: chars = fraction of context window (model_context.get_context_length) x ~3.5 chars/token; keep current as floor. | c |
| services/skills/evaluation.py:28 | _JUDGE_MAX_TOKENS | `32768` | DERIVE | 32768 exceeds most models max output; derive min(32768, reported max output). | c |
| services/skills/evaluation.py:30 | _RUBRIC_MAX_TOKENS | `8192` | DERIVE | Derive from model max output; floor 8192. | c |
| services/skills/evaluation.py:35 | _REVISION_MAX_TOKENS | `16384` | DERIVE | Derive from model max output. | c |
| services/tts/tts_service.py:23 | _MAX_TEXT_CHARS | `5000` | DERIVE | Provider limit (OpenAI TTS is 4096 chars, below 5000); derive per provider, chunk longer. |  |
| services/youtube/youtube_handler.py:40 | _TRANSCRIPT_MAX_CHARS | `8000` | DERIVE | DERIVE: chars = fraction of context window (model_context.get_context_length) x ~3.5 chars/token; keep current as floor. | c |
| services/youtube/youtube_handler.py:42 | _TIMESTAMPED_CONTEXT_MAX_CHARS | `12000` | DERIVE | DERIVE: chars = fraction of context window (model_context.get_context_length) x ~3.5 chars/token; keep current as floor. | c |
| services/youtube/youtube_handler.py:45 | _COMMENTS_CONTEXT_MAX_CHARS | `4000` | DERIVE | DERIVE: chars = fraction of context window (model_context.get_context_length) x ~3.5 chars/token; keep current as floor. | c: assumes small context |
| app.py:16 | _LOG_FILE_MAX_BYTES | `5 * 1024 * 1024` | CONSTANT | Storage/security size cap. |  |
| app.py:19 | _GZIP_MINIMUM_SIZE_BYTES | `1024` | CONSTANT | Storage/security size cap. |  |
| app.py:24 | _DEFAULT_SLOW_REQUEST_LOG_SECONDS | `0.75` | CONSTANT | Internal timing. |  |
| app.py:26 | _API_TOKEN_MIN_CHARS | `12` | CONSTANT | Security. |  |
| app.py:27 | _API_TOKEN_MAX_CHARS | `100` | CONSTANT | Security. |  |
| app.py:29 | _STARTUP_INCOGNITO_PURGE_LIMIT | `500` | CONSTANT | UI/internal list size. |  |
| app.py:34 | _NULL_OWNER_SWEEP_INTERVAL_SECONDS | `3600` | CONSTANT | Internal timing. |  |
| app.py:36 | _DEFAULT_GRACEFUL_SHUTDOWN_SECONDS | `900` | CONSTANT | Internal. |  |
| core/account_operations.py:25 | DELETION_DRAIN_SECONDS | `30.0` | CONSTANT | Internal timing. |  |
| core/atomic_io.py:33 | WINDOWS_LOCK_POLL_SECONDS | `0.05` | CONSTANT | Internal timing. |  |
| core/atomic_io.py:38 | _TMP_SUFFIX_BYTES | `8` | CONSTANT | Security. |  |
| core/auth.py:21 | _BCRYPT_MAX_PASSWORD_BYTES | `72` | CONSTANT | Security. |  |
| core/auth.py:24 | _TOTP_BACKUP_CODE_BYTES | `4` | CONSTANT | Security. |  |
| core/auth.py:26 | _SESSION_TOKEN_BYTES | `32` | CONSTANT | Security. |  |
| core/database.py:27 | _SQLITE_BUSY_TIMEOUT_SECONDS | `30.0` | CONSTANT | Storage lock timeout. |  |
| core/database.py:34 | _UPCOMING_EVENTS_LIMIT | `40` | CONSTANT | UI/internal list size. |  |
| core/middleware.py:25 | _CSP_NONCE_BYTES | `16` | CONSTANT | Security. |  |
| core/note_agent_scope.py:86 | NOTE_FOCUS_TASK_MAX_CHARS | `2000` | CONSTANT | Heuristic/validation bound. |  |
| core/notes_markdown.py:44 | _TASK_SUMMARY_LIMIT | `8` | CONSTANT | UI/internal list size. |  |
| core/notes_markdown.py:45 | _REMINDER_TEXT_LIMIT | `400` | CONSTANT | UI display cap. |  |
| core/platform_compat.py:50 | _WSL_POWERSHELL_TIMEOUT_SECONDS | `5` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| core/session_header_migration.py:49 | _TMP_SUFFIX_BYTES | `8` | CONSTANT | Security. |  |
| launcher.py:19 | _BROWSER_OPEN_DELAY_SECONDS | `3.5` | CONSTANT | Internal timing. |  |
| mcp_servers/email_server.py:40 | EMAIL_SOCKET_TIMEOUT | `float(os.environ.get("EMAIL_SOCKET_TIMEOUT", "20"))` | CONSTANT | Network socket timeout; env-configurable already. |  |
| mcp_servers/email_server.py:54 | _UNSUBSCRIBE_DEFAULT_LIMIT | `25` | CONSTANT | UI/internal list size. |  |
| mcp_servers/email_server.py:55 | _UNSUBSCRIBE_MAX_LIMIT | `500` | CONSTANT | UI/internal list size. |  |
| mcp_servers/email_server.py:60 | _SPAM_DEFAULT_LIMIT | `10` | CONSTANT | UI/internal list size. |  |
| mcp_servers/email_server.py:71 | _MAILTO_SUBJECT_MAX_CHARS | `200` | CONSTANT | UI display cap. |  |
| mcp_servers/email_server.py:72 | _MAILTO_BODY_MAX_CHARS | `1000` | CONSTANT | UI display cap. |  |
| mcp_servers/email_server.py:84 | _SEARCH_TERM_MIN_CHARS | `2` | CONSTANT | Heuristic/validation bound. |  |
| mcp_servers/email_server.py:87 | _FIXTURE_SUMMARY_MAX_CHARS | `240` | CONSTANT | UI display cap. |  |
| mcp_servers/email_server.py:132 | _EMAIL_LIST_CACHE_TTL_SECONDS | `float(os.environ.get("EMAIL_LIST_CACHE_TTL_SECONDS", "20"))` | CONSTANT | Internal timing. |  |
| mcp_servers/image_gen_server.py:30 | _IMAGE_CONNECT_TIMEOUT_SECONDS | `30.0` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| mcp_servers/image_gen_server.py:32 | _ERROR_TEXT_MAX_CHARS | `500` | CONSTANT | UI display cap. |  |
| mcp_servers/image_gen_server.py:33 | _PROMPT_ECHO_MAX_CHARS | `100` | CONSTANT | UI display cap. |  |
| mcp_servers/memory_server.py:43 | _LIST_TEXT_PREVIEW_CHARS | `150` | CONSTANT | UI display cap. |  |
| routes/calendar_routes.py:29 | _CALDAV_TIMEOUT_SECONDS | `8.0` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/calendar_routes.py:849 | _RRULE_EXPANSION_LIMIT | `1000` | CONSTANT | UI/internal list size. |  |
| routes/chat_helpers.py:30 | _INVISIBLE_RESPONSE_CHARS | `\u2063\u200b\u200c\u200d\ufeff` | CONSTANT | Internal. |  |
| routes/chat_helpers.py:45 | _MAX_TITLE_CHARS | `80` | CONSTANT | UI display cap. |  |
| routes/chat_helpers.py:47 | _TITLE_STREAM_WAIT_SECONDS | `30.0` | CONSTANT | UI display cap. |  |
| routes/chat_helpers.py:48 | _STREAM_POLL_SECONDS | `0.25` | CONSTANT | Internal timing. |  |
| routes/chat_helpers.py:49 | _STREAM_SETTLE_SECONDS | `0.5` | CONSTANT | Internal timing. |  |
| routes/chat_helpers.py:139 | _PERSONAL_TOOL_CONTEXT_RE | `re.compile(` | CONSTANT | Protocol/parsing. |  |
| routes/chat_helpers.py:176 | _INCOGNITO_CONTEXTS | `{}` | CONSTANT | Internal. |  |
| routes/chat_helpers.py:177 | _INCOGNITO_CONTEXT_TTL_SECONDS | `6 * 60 * 60` | CONSTANT | Internal timing. |  |
| routes/chat_helpers.py:178 | _INCOGNITO_CONTEXT_MAX_MESSAGES | `80` | CONSTANT | Heuristic/validation bound. |  |
| routes/chat_routes.py:131 | _INVISIBLE_RESPONSE_CHARS | `\u2063\u200b\u200c\u200d\ufeff` | CONSTANT | Internal. |  |
| routes/chat_routes.py:1539 | _RECENT_WEB_CONTEXT_RE | `re.compile(` | CONSTANT | Protocol/parsing. |  |
| routes/chat_routes.py:1544 | _RECENT_BROWSER_CONTEXT_RE | `re.compile(` | CONSTANT | Protocol/parsing. |  |
| routes/codex_routes.py:48 | _EMAIL_LIST_DEFAULT_LIMIT | `10` | CONSTANT | UI/internal list size. |  |
| routes/codex_routes.py:49 | _EMAIL_LIST_MAX_LIMIT | `50` | CONSTANT | UI/internal list size. |  |
| routes/codex_routes.py:57 | _DEFAULT_PAGE_LIMIT | `50` | CONSTANT | UI/internal list size. |  |
| routes/codex_routes.py:58 | _LARGE_PAGE_LIMIT | `100` | CONSTANT | UI/internal list size. |  |
| routes/codex_routes.py:60 | _SSH_COMMAND_TIMEOUT_SECONDS | `15.0` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/codex_routes.py:61 | _TMUX_KILL_TIMEOUT_SECONDS | `10.0` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/codex_routes.py:62 | _TMUX_CHECK_TIMEOUT_SECONDS | `8.0` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/compare/compare_routes.py:22 | _RECENT_COMPARISONS_LIMIT | `50` | CONSTANT | UI/internal list size. |  |
| routes/contacts/contacts_routes.py:40 | _CARDDAV_TIMEOUT_SECONDS | `10` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/contacts/contacts_routes.py:41 | _CARDDAV_DISCOVERY_TIMEOUT_SECONDS | `15` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/contacts/contacts_routes.py:291 | _CONTACT_CACHE_TTL_SECONDS | `60` | CONSTANT | Internal timing. |  |
| routes/contacts/contacts_routes.py:292 | _CONTACT_FAILURE_BACKOFF_SECONDS | `120` | CONSTANT | Internal timing. |  |
| routes/contacts/contacts_routes.py:293 | _CARDDAV_TIMEOUT | `httpx.Timeout(5.0, connect=2.0)` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/cookbook_helpers.py:62 | _SUBSHELL_SENTINEL_HEX_BYTES | `8` | CONSTANT | Security. |  |
| routes/cookbook_helpers.py:64 | _DIAGNOSE_OUTPUT_TAIL_CHARS | `6000` | CONSTANT | Regex diagnosis scan window, not sent to a model. |  |
| routes/cookbook_helpers.py:66 | _SCP_DEFAULT_TIMEOUT_SECONDS | `60.0` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/cookbook_helpers.py:67 | _TMUX_LAUNCH_DEFAULT_TIMEOUT_SECONDS | `30.0` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/cookbook_helpers.py:68 | _TMUX_OPTION_TIMEOUT_SECONDS | `5.0` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/cookbook_helpers.py:70 | TMUX_HISTORY_LIMIT | `100000` | CONSTANT | UI/internal list size. |  |
| routes/cookbook_helpers.py:606 | _PS_SINGLE_QUOTE_CHARS | `'\u2018\u2019\u201a\u201b` | CONSTANT | Protocol/parsing. |  |
| routes/cookbook_helpers.py:770 | _UNQUOTED_SHELL_SYNTAX_CHARS | `frozenset(";\|&<>()`\n\r{}")` | CONSTANT | Protocol/parsing. |  |
| routes/cookbook_routes.py:92 | _SSH_ERROR_DETAIL_CHARS | `500` | CONSTANT | UI display cap. |  |
| routes/cookbook_routes.py:93 | _SSH_TEST_TIMEOUT_SECONDS | `8` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/cookbook_routes.py:94 | _SSH_CONNECT_TIMEOUT_SECONDS | `5` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/cookbook_routes.py:95 | _REMOTE_OS_PROBE_TIMEOUT_SECONDS | `10` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/cookbook_routes.py:101 | _SCP_LAUNCH_TIMEOUT_SECONDS | `60` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/cookbook_routes.py:102 | _SSH_LAUNCH_TIMEOUT_SECONDS | `60` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/cookbook_routes.py:103 | _TMUX_LAUNCH_TIMEOUT_SECONDS | `30` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/cookbook_routes.py:112 | _GPU_QUERY_TIMEOUT_SECONDS | `8` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/cookbook_routes.py:117 | _STATE_GET_CACHE_SECONDS | `1.5` | CONSTANT | Internal timing. |  |
| routes/cookbook_routes.py:118 | _TASKS_STATUS_CACHE_SECONDS | `2.0` | CONSTANT | Internal timing. |  |
| routes/cookbook_routes.py:120 | _HF_LATEST_DEFAULT_LIMIT | `10` | CONSTANT | UI/internal list size. |  |
| routes/cookbook_routes.py:123 | _HF_API_TIMEOUT_SECONDS | `15` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/cookbook_routes.py:128 | _ORPHAN_SCAN_TIMEOUT_SECONDS | `6` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/cookbook_routes.py:129 | _ADOPTED_OUTPUT_TAIL_CHARS | `5000` | CONSTANT | UI display cap. |  |
| routes/cookbook_routes.py:130 | _HF_CACHE_PROBE_TIMEOUT_SECONDS | `12` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/cookbook_routes.py:131 | _TMUX_POLL_TIMEOUT_SECONDS | `4` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/cookbook_routes.py:132 | _TASK_OUTPUT_SNAPSHOT_CHARS | `12000` | CONSTANT | UI display cap. |  |
| routes/cookbook_routes.py:252 | _UNSAFE_DOCKER_EXEC_CHARS | `frozenset(";&\|<>$`\r\n")` | CONSTANT | Protocol/parsing. |  |
| routes/device_flow.py:19 | DEFAULT_POLL_INTERVAL_SECONDS | `5` | CONSTANT | Internal timing. |  |
| routes/device_flow.py:20 | SLOW_DOWN_STEP_SECONDS | `5` | CONSTANT | Internal timing. |  |
| routes/device_flow.py:21 | DEFAULT_EXPIRES_IN_SECONDS | `900` | CONSTANT | Internal timing. |  |
| routes/diagnostics_routes.py:16 | _DEFAULT_LOG_LIMIT | `200` | CONSTANT | UI/internal list size. |  |
| routes/diagnostics_routes.py:17 | _MAX_LOG_LIMIT | `1000` | CONSTANT | UI/internal list size. |  |
| routes/document/document_helpers.py:25 | _MAX_TITLE_CHARS | `50` | CONSTANT | UI display cap. |  |
| routes/document/document_helpers.py:26 | _MAX_TITLE_LINE_CHARS | `60` | CONSTANT | UI display cap. |  |
| routes/document/document_routes.py:25 | _RECENT_DOCUMENTS_LIMIT | `25` | CONSTANT | UI/internal list size. |  |
| routes/document/document_routes.py:26 | _CONVERSION_TIMEOUT_SECONDS | `120` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/document/document_routes.py:28 | _RECENT_EDIT_WINDOW_SECONDS | `900` | CONSTANT | UI/internal list size. |  |
| routes/document/document_routes.py:29 | _RECENT_EDIT_WIDE_WINDOW_SECONDS | `1800` | CONSTANT | UI/internal list size. |  |
| routes/editor_agent_routes.py:148 | _MAX_PROMPT_CHARS | `4096` | CONSTANT | Input validation on instruction text (chars, not tokens). |  |
| routes/editor_agent_routes.py:151 | _SSE_KEEPALIVE_SECONDS | `15` | CONSTANT | Internal timing. |  |
| routes/editor_agent_routes.py:152 | _DOCUMENT_INFO_TIMEOUT_SECONDS | `60` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/editor_agent_routes.py:471 | _EDIT_CONTEXT_RE | `re.compile(` | CONSTANT | Protocol/parsing. |  |
| routes/email/email_helpers.py:49 | _CSP_NONCE_BYTES | `16` | CONSTANT | Security. |  |
| routes/email/email_helpers.py:50 | _OAUTH_TIMEOUT_SECONDS | `10` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/email/email_helpers.py:51 | _DEFAULT_TOKEN_LIFETIME_SECONDS | `3600` | CONSTANT | Internal timing. |  |
| routes/email/email_helpers.py:52 | _SMTP_TIMEOUT_SECONDS | `30` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/email/email_helpers.py:58 | _MIN_EMAIL_SUMMARY_MAX_TOKENS | `256` | CONSTANT | Floor guard on setting; fine (bump to ~1024 for reasoning). | b mild |
| routes/email/email_helpers.py:63 | _SQLITE_TIMEOUT_SECONDS | `10.0` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/email/email_helpers.py:66 | _DEFAULT_IMAP_TIMEOUT_SECONDS | `30` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/email/email_helpers.py:67 | _MIN_IMAP_TIMEOUT_SECONDS | `5` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/email/email_helpers.py:68 | _MAX_IMAP_TIMEOUT_SECONDS | `300` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/email/email_helpers.py:70 | _IMAP_MAX_LINE_BYTES | `50_000_000` | CONSTANT | Storage/security size cap. |  |
| routes/email/email_helpers.py:72 | _MAX_ATTACHMENT_PAYLOAD_BYTES | `2_000_000` | CONSTANT | Storage/security size cap. |  |
| routes/email/email_helpers.py:73 | _INLINE_IMAGE_MAX_BYTES | `30 * 1024` | CONSTANT | Storage/security size cap. |  |
| routes/email/email_helpers.py:78 | _MIN_CONTEXT_TERM_CHARS | `5` | CONSTANT | Heuristic/validation bound. |  |
| routes/email/email_helpers.py:1646 | _IMAP_TIMEOUT_SECONDS | `_coerce_imap_timeout_seconds(os.environ.get("ODYSSEUS_IMAP_T` | CONSTANT | IMAP timeout; env-only (ODYSSEUS_IMAP_TIMEOUT_SECONDS). Not model-dependent. |  |
| routes/email/email_pollers.py:83 | _NOTIFY_BODY_PREVIEW_CHARS | `800` | CONSTANT | UI display cap. |  |
| routes/email/email_pollers.py:88 | _AUTO_REPLY_POLL_SECONDS | `60` | CONSTANT | Internal timing. |  |
| routes/email/email_pollers.py:89 | _POLL_SECONDS | `1800` | CONSTANT | Internal timing. |  |
| routes/email/email_pollers.py:90 | _SCHEDULED_SEND_POLL_SECONDS | `30` | CONSTANT | Internal timing. |  |
| routes/email/email_routes.py:108 | _DEFAULT_PAGE_LIMIT | `50` | CONSTANT | UI/internal list size. |  |
| routes/email/email_routes.py:109 | _MAX_PAGE_LIMIT | `200` | CONSTANT | UI/internal list size. |  |
| routes/email/email_routes.py:123 | _RELATED_ATTACHMENTS_LIMIT | `12` | CONSTANT | UI/internal list size. |  |
| routes/email/email_routes.py:129 | _UNSUBSCRIBE_DEFAULT_LIMIT | `25` | CONSTANT | UI/internal list size. |  |
| routes/email/email_routes.py:130 | _UNSUBSCRIBE_MAX_LIMIT | `500` | CONSTANT | UI/internal list size. |  |
| routes/email/email_routes.py:135 | _MIN_SEARCH_CHARS | `2` | CONSTANT | Heuristic/validation bound. |  |
| routes/email/email_routes.py:136 | _PREVIEW_BYTES | `384 * 1024` | CONSTANT | Storage/security size cap. |  |
| routes/email/email_routes.py:137 | _SLOW_READ_LOG_SECONDS | `2.0` | CONSTANT | Internal timing. |  |
| routes/email/email_routes.py:138 | _WARM_FIRST_DELAY_SECONDS | `0.25` | CONSTANT | Internal timing. |  |
| routes/email/email_routes.py:139 | _WARM_NEXT_DELAY_SECONDS | `0.35` | CONSTANT | Internal timing. |  |
| routes/email/email_routes.py:142 | _BULK_MAX_TOTAL_BYTES | `512 * 1024 * 1024` | CONSTANT | Storage/security size cap. |  |
| routes/email/email_routes.py:143 | _BULK_MAX_MESSAGE_BYTES | `64 * 1024 * 1024` | CONSTANT | Storage/security size cap. |  |
| routes/email/email_routes.py:144 | _BULK_SPOOL_THRESHOLD_BYTES | `32 * 1024 * 1024` | CONSTANT | Storage/security size cap. |  |
| routes/email/email_routes.py:145 | _BULK_MAX_BATCH_BYTES | `10 * 1024 * 1024` | CONSTANT | Storage/security size cap. |  |
| routes/email/email_routes.py:146 | _SPOOL_CHUNK_BYTES | `64 * 1024` | CONSTANT | Storage/security size cap. |  |
| routes/email/email_routes.py:147 | _CONVERT_TIMEOUT_SECONDS | `60` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/email/email_routes.py:148 | _CONVERT_ERROR_TAIL_CHARS | `500` | CONSTANT | UI display cap. |  |
| routes/email/email_routes.py:149 | _LIST_FOLDERS_TIMEOUT_SECONDS | `8.0` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/email/email_routes.py:153 | _STYLE_MIN_BODY_CHARS | `20` | CONSTANT | Heuristic/validation bound. |  |
| routes/email/email_routes.py:163 | _REPLY_CONTEXT_ATTEMPTS | `3` | CONSTANT | Retry count; internal. |  |
| routes/email/email_routes.py:176 | _MAIL_TEST_TIMEOUT_SECONDS | `10` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/email/email_routes.py:177 | _OAUTH_TIMEOUT_SECONDS | `10` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/email/email_routes.py:178 | _DEFAULT_TOKEN_LIFETIME_SECONDS | `3600` | CONSTANT | Internal timing. |  |
| routes/emoji_routes.py:32 | _MAX_SVG_BYTES | `256 * 1024` | CONSTANT | Storage/security size cap. |  |
| routes/emoji_routes.py:58 | _FETCH_TIMEOUT_SECONDS | `8.0` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/hwfit_routes.py:34 | _REMOTE_COMMAND_TIMEOUT_SECONDS | `15` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/hwfit_routes.py:35 | _REMOTE_CONNECT_TIMEOUT_SECONDS | `5` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/hwfit_routes.py:36 | _DEFAULT_MODELS_LIMIT | `50` | CONSTANT | UI/internal list size. |  |
| routes/hwfit_routes.py:37 | _MIN_TARGET_CONTEXT | `1024` | CONSTANT | Validation floor. |  |
| routes/hwfit_routes.py:38 | _MAX_TARGET_CONTEXT | `1000000` | CONSTANT | Validation bound; raise to >=10M (2M/10M-context models exist). | c mild |
| routes/memory/memory_routes.py:27 | _MIN_IMPORT_LINE_CHARS | `5` | CONSTANT | Heuristic/validation bound. |  |
| routes/model_routes.py:81 | _GOOGLE_MODELS_PROBE_TIMEOUT_SECONDS | `5` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/model_routes.py:86 | _MIN_REFRESH_INTERVAL_SECONDS | `30` | CONSTANT | Internal timing. |  |
| routes/model_routes.py:87 | _MAX_REFRESH_INTERVAL_SECONDS | `86400` | CONSTANT | Internal timing. |  |
| routes/model_routes.py:88 | _LOCAL_REFRESH_INTERVAL_SECONDS | `60.0` | CONSTANT | Internal timing. |  |
| routes/model_routes.py:89 | _REMOTE_REFRESH_INTERVAL_SECONDS | `3600.0` | CONSTANT | Internal timing. |  |
| routes/model_routes.py:90 | _MAX_REFRESH_TIMEOUT_SECONDS | `60` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/model_routes.py:91 | _BACKGROUND_REFRESH_TIMEOUT_SECONDS | `2.0` | CONSTANT | Background refresh; non-blocking internal. |  |
| routes/model_routes.py:92 | _MIN_MANUAL_REFRESH_TIMEOUT_SECONDS | `30` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/model_routes.py:94 | _API_LIST_TIMEOUT_SECONDS | `30.0` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/model_routes.py:98 | _LOOPBACK_PROBE_TIMEOUT_SECONDS | `0.2` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/model_routes.py:104 | _ENDPOINT_PROBE_TIMEOUT_SECONDS | `5` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/model_routes.py:105 | _PING_TIMEOUT_SECONDS | `1.5` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/model_routes.py:106 | _SETUP_PING_TIMEOUT_SECONDS | `3.5` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/model_routes.py:107 | _MAX_SETUP_PING_TIMEOUT_SECONDS | `10.0` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/model_routes.py:109 | _EMPTY_LOCAL_RETRY_BASE_SECONDS | `5.0` | CONSTANT | Internal timing. |  |
| routes/model_routes.py:110 | _EMPTY_LOCAL_RETRY_MAX_SECONDS | `30.0` | CONSTANT | Internal timing. |  |
| routes/model_routes.py:111 | _PROBE_GROUP_TIMEOUT_SECONDS | `2` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/model_routes.py:113 | _API_MODELS_WAIT_SECONDS | `15` | CONSTANT | Internal timing. |  |
| routes/model_routes.py:117 | _FEATHERLESS_CACHE_SECONDS | `45.0` | CONSTANT | Internal timing. |  |
| routes/model_routes.py:118 | _FEATHERLESS_TIMEOUT_SECONDS | `10.0` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/note/note_routes.py:98 | _REQUEST_TIMEOUT_SECONDS | `10.0` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/research/research_routes.py:38 | _DEFAULT_LIST_LIMIT | `50` | CONSTANT | UI pagination. |  |
| routes/research/research_routes.py:43 | _MIN_MAX_TIME_SECONDS | `60` | CONSTANT | Validation floor. |  |
| routes/research/research_routes.py:45 | _MAX_MAX_TIME_SECONDS | `MAX_RUN_TIMEOUT_SECONDS` | CONSTANT | Already tied to setting bound. |  |
| routes/research/research_routes.py:46 | _POLL_DELAY_SECONDS | `1.5` | CONSTANT | Internal timing. |  |
| routes/research/research_routes.py:47 | _MAX_TITLE_QUERY_CHARS | `60` | CONSTANT | UI display cap. |  |
| routes/session_routes.py:32 | _SESSION_MODEL_VALIDATION_MAX_TIMEOUT_SECONDS | `3.0` | CONSTANT | Max cap on validation request; internal UX bound. | a mild: may undercut local list timeout |
| routes/session_routes.py:36 | _CONTEXT_INFO_INVENTORY_LIMIT | `80` | CONSTANT | UI/internal list size. |  |
| routes/session_routes.py:37 | _CONTEXT_INFO_AGENTS_MD_LIMIT | `8` | CONSTANT | UI/internal list size. |  |
| routes/session_routes.py:38 | _SAVE_RETRY_DELAYS_SECONDS | `(0.05, 0.15, 0.35)` | CONSTANT | Internal timing. |  |
| routes/session_routes.py:48 | _SESSION_SCAN_LIMIT | `2000` | CONSTANT | UI/internal list size. |  |
| routes/shell_routes.py:61 | _PTY_READ_TIMEOUT_SECONDS | `2.0` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/shell_routes.py:62 | _PTY_READ_BYTES | `4096` | CONSTANT | Storage/security size cap. |  |
| routes/shell_routes.py:63 | _STREAM_POLL_SECONDS | `2.0` | CONSTANT | Internal timing. |  |
| routes/shell_routes.py:64 | _FINAL_READ_DELAY_SECONDS | `0.5` | CONSTANT | Internal timing. |  |
| routes/shell_routes.py:65 | _EXIT_DRAIN_DELAY_SECONDS | `0.3` | CONSTANT | Internal timing. |  |
| routes/shell_routes.py:67 | _REMOTE_PACKAGE_PROBE_TIMEOUT_SECONDS | `12` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/shell_routes.py:68 | _REMOTE_QUICK_PROBE_TIMEOUT_SECONDS | `8` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/shell_routes.py:70 | _PIP_OUTPUT_TAIL_CHARS | `200` | CONSTANT | UI display cap. |  |
| routes/shell_routes.py:71 | _PIP_ERROR_TAIL_CHARS | `300` | CONSTANT | UI display cap. |  |
| routes/shell_routes.py:73 | _SYSTEM_DEPS_LOG_TAIL_CHARS | `500` | CONSTANT | UI display cap. |  |
| routes/shell_routes.py:74 | _SYSTEM_DEPS_OUTPUT_TAIL_CHARS | `1000` | CONSTANT | UI display cap. |  |
| routes/shell_routes.py:76 | _REBUILD_OUTPUT_TAIL_CHARS | `400` | CONSTANT | UI display cap. |  |
| routes/signature_routes.py:27 | _MAX_SIGNATURE_BYTES | `2 * 1024 * 1024` | CONSTANT | Storage/security size cap. |  |
| routes/skills_routes.py:43 | _RELEVANT_SKILLS_LIMIT | `10` | CONSTANT | UI/internal list size. |  |
| routes/task/task_routes.py:34 | _NOTIFICATION_LOGS_DEFAULT_LIMIT | `200` | CONSTANT | UI/internal list size. |  |
| routes/task/task_routes.py:35 | _NOTIFICATION_LOGS_MAX_LIMIT | `1000` | CONSTANT | UI/internal list size. |  |
| routes/task/task_routes.py:38 | _HTTP_TIMEOUT_SECONDS | `10` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| routes/task/task_routes.py:44 | _WEBHOOK_TOKEN_BYTES | `32` | CONSTANT | Security. |  |
| routes/task/task_routes.py:46 | _RECENT_RUNS_LIMIT | `50` | CONSTANT | UI/internal list size. |  |
| routes/task/task_routes.py:47 | _RECENT_RUNS_RESULT_CHARS | `6000` | CONSTANT | UI/internal list size. |  |
| routes/task/task_routes.py:48 | _MIN_RESULT_CHARS | `500` | CONSTANT | Heuristic/validation bound. |  |
| routes/task/task_routes.py:49 | _MAX_RESULT_CHARS | `20000` | CONSTANT | Heuristic/validation bound. |  |
| routes/upload_routes.py:54 | _CLEANUP_INTERVAL_SECONDS | `3600` | CONSTANT | Internal timing. |  |
| routes/webhook/webhook_routes.py:31 | _MODELS_PROBE_TIMEOUT_SECONDS | `5` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| services/hwfit/fit.py:104 | _DEFAULT_RANK_LIMIT | `50` | CONSTANT | UI/internal list size. |  |
| services/hwfit/hardware.py:28 | _REMOTE_COMMAND_TIMEOUT_SECONDS | `15` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| services/hwfit/hardware.py:29 | _REMOTE_CONNECT_TIMEOUT_SECONDS | `5` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| services/hwfit/hardware.py:30 | _LOCAL_COMMAND_TIMEOUT_SECONDS | `10` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| services/hwfit/hf_discovery.py:17 | HF_COLLECTION_TTL_SECONDS | `24 * 3600` | CONSTANT | Internal timing. |  |
| services/hwfit/hf_discovery.py:95 | _COLLECTION_FETCH_TIMEOUT_SECONDS | `20` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| services/hwfit/image_models.py:44 | _HF_REQUEST_TIMEOUT_SECONDS | `2.5` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| services/hwfit/image_models.py:45 | _HF_SEARCH_DEFAULT_LIMIT | `10` | CONSTANT | UI/internal list size. |  |
| services/hwfit/image_models.py:46 | _HF_SEARCH_VARIANT_LIMIT | `12` | CONSTANT | UI/internal list size. |  |
| services/hwfit/models.py:95 | MIN_HALVED_CONTEXT | `1024` | CONSTANT | Heuristic floor for fit search; fine. |  |
| services/memory/memory_extractor.py:27 | _MEMORY_VALUE_MAX_CHARS | `80` | CONSTANT | Heuristic/validation bound. |  |
| services/memory/memory_extractor.py:28 | _MEMORY_NAME_MAX_CHARS | `50` | CONSTANT | Heuristic/validation bound. |  |
| services/memory/memory_extractor.py:29 | _MEMORY_PREFERENCE_MAX_CHARS | `100` | CONSTANT | Heuristic/validation bound. |  |
| services/memory/memory_extractor.py:34 | _DUPLICATE_MIN_SHARED_TOKENS | `3` | CONSTANT | Heuristic/validation bound. |  |
| services/memory/memory_extractor.py:37 | _MIN_FACT_CHARS | `5` | CONSTANT | Heuristic/validation bound. |  |
| services/memory/memory_extractor.py:165 | AUTO_PINNED_IDENTITY_LIMIT | `5` | CONSTANT | UI/internal list size. |  |
| services/memory/service.py:15 | _DEFAULT_LIST_LIMIT | `100` | CONSTANT | UI/internal list size. |  |
| services/memory/skill_importer.py:20 | MAX_TOTAL_BYTES | `2_000_000` | CONSTANT | Storage/security size cap. |  |
| services/memory/skill_importer.py:21 | MAX_FILE_BYTES | `400_000` | CONSTANT | Storage/security size cap. |  |
| services/memory/skill_importer.py:35 | _FETCH_TIMEOUT_SECONDS | `30.0` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| services/memory/skill_importer.py:36 | _RAW_FILE_TIMEOUT_SECONDS | `20.0` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| services/memory/skill_lifecycle.py:7 | _AUDIT_CANDIDATE_LIMIT | `8` | CONSTANT | UI/internal list size. |  |
| services/memory/skill_lifecycle.py:8 | _FAILED_AUDIT_RETRY_SECONDS | `7 * 86400` | CONSTANT | Internal timing. |  |
| services/memory/skill_lifecycle.py:9 | _TRANSIENT_AUDIT_RETRY_SECONDS | `86400` | CONSTANT | Internal timing. |  |
| services/search/content.py:31 | _DEFAULT_FETCH_TIMEOUT_SECONDS | `5` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| services/search/content.py:35 | _CHALLENGE_PAGE_MAX_CHARS | `2000` | CONSTANT | UI/internal list size. |  |
| services/search/core.py:75 | _PAGE_FETCH_TIMEOUT_SECONDS | `8` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| services/search/providers.py:37 | _SEARCH_REQUEST_TIMEOUT_SECONDS | `15` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| services/search/providers.py:39 | _SEARXNG_TIMEOUT_SECONDS | `10` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| services/search/providers.py:40 | _MAX_PROVIDER_TIMEOUT_SECONDS | `5` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |
| services/shell/service.py:11 | _DEFAULT_MAX_OUTPUT_CHARS | `200_000` | CONSTANT | Heuristic/validation bound. |  |
| services/shell/service.py:13 | _STREAM_POLL_SECONDS | `2.0` | CONSTANT | Internal timing. |  |
| services/tts/tts_service.py:20 | _DEFAULT_CACHE_MAX_BYTES | `500 * 1024 * 1024` | CONSTANT | Storage/security size cap. |  |
| services/youtube/youtube_handler.py:44 | _COMMENTS_TIMEOUT_SECONDS | `30` | CONSTANT | Network/protocol timeout, not model-speed dependent. |  |

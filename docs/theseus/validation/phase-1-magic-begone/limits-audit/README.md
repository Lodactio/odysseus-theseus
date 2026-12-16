# Limits audit: which hardcoded limits depend on the model

**Date:** 2026-12-16. **Status:** steps 1 to 6 implemented (the owner chose all six; unknown context defaults to 32,768 with an Auto slider). Step 7 is open.

## Why

The owner's rule: this is enthusiast software and inference changes fast, so no token cap, context or output size, or model-speed timeout should be quietly hardcoded. Each one becomes a user setting with a sensible default, or is derived from what the model reports. Security guards, protocol values, storage limits and UI limits stay constants.

The [SillyTavern research](../../../research/2026-12-16-sillytavern-patterns-for-theseus.md) supplies the target design: a capability sets the ceiling, the user picks a value under it, and every value records where it came from.

## Scope and method

Every named limit whose name marks it as a token count, timeout, size, context or budget was listed: 919 constants in `src/`, `routes/`, `services/`, `mcp_servers/`, `core/`, `app.py` and `launcher.py`. Each was read in context and classified:

| Verdict | Meaning | Count |
| --- | --- | --- |
| SETTING or DERIVE | Depends on the model, the hardware or a preference. It becomes a setting, or is computed from the model's context window or max output | 250 |
| of which PRIORITY | Breaks reasoning models today: thinking can use the whole budget and leave no answer, or a smaller cap silently cuts a setting | 62 |
| CONSTANT | Security, protocol, storage, UI or internal bookkeeping; stays | 669 |

The full tables, one row per constant with its proposed setting or derivation, are split by area:

- [Core model paths](core-model-paths.md): `llm_core`, `agent_loop`, `clean_agent_preview`, `model_context`, context budgeting (199 rows)
- [Other `src/` modules](other-src.md): research, tools, actions, editor, scheduler (369 rows)
- [Routes and services](routes-services.md): chat, email, memory, model, research and shell routes, MCP servers, `app.py` (351 rows)

The headline findings below were re-checked by hand against the code.

## Headline findings

1. **Every Claude reply is capped at 4,096 tokens.** The chat route sends `max_tokens=0`, meaning "no limit" (`routes/chat_routes.py`, `_stream_chat`), and the Anthropic client turns 0 into `_ANTHROPIC_FALLBACK_MAX_TOKENS = 4096` (`src/llm_core.py`). Extended thinking counts against that budget, so a long think can leave no answer.
2. **Nothing looks up a model's maximum output.** `src/model_context.py` finds the context window, but output size comes from fixed numbers: `DEFAULT_MAX_TOKENS = 32768`, `MAX_NATIVE_OUTPUT_TOKENS = 32768`, an agent default of 4,096 for scheduled and background runs, a preview default of 768 and a preview cap of 8,192.
3. **The native preview path gives 256 output tokens when no budget is set.** `max(_NATIVE_MIN_MAX_TOKENS, min(0, 8192))` is 256 (`src/clean_agent_preview.py`). This is a bug.
4. **Short utility calls starve reasoning models.** About 60 calls cap output between 5 and 4,096 tokens: titles (64), the direct answer (`min(max_tokens or 128, 128)`, always 128 or less), the verifier (600), compaction (1,024), the model probe (5), every deep-research call (4,096 by default, 128 to 2,048 for planning and stop checks), and memory, urgency, spam and task classification. `thinking_mode="off"` reaches local Qwen-family models, OpenRouter and Kimi, but hosted reasoning models (o-series, GPT-5, Claude, Gemini) ignore it.
5. **The output reserve is too small when the prompt is trimmed.** Trimming keeps 512 to 2,048 tokens free (`_DEFAULT_RESERVE_TOKENS`, `_ROUTE_RESERVE_*`), whatever the turn's real output budget is.
6. **A 45-second request timeout cuts every longer one.** `REQUEST_HARD_TIMEOUT` (`app.py`, env-only) stops non-streaming routes at 45 s, so the 60 s compact, 120 s merge and 180 s email summary or translate timeouts never take effect.
7. **About 50 fixed LLM timeouts of 15 to 240 s ignore model speed.** Examples include the 30 s compaction, the 60 s verifier, and the 90 s interactive preview read, which ignores `agent_stream_timeout_seconds` (300). The first-token timeout can only be set through an environment variable.
8. **Some existing settings are ignored or cut down:**
   - `research_run_timeout_seconds`: chat research is capped at 120 s and scheduled research at 600 s, and the route's own default is 300 s.
   - `agent_max_rounds` is capped at 64 and `agent_max_tool_calls` at 32 on the native path.
   - `tool_output_max_chars` is bypassed by preview caps of 8,000 characters.
   - `email_summary_max_tokens` is ignored by the agent's email synthesis cap of 1,200.
9. **An unknown context window is assumed to be 128,000 tokens** (`DEFAULT_CONTEXT`). The name table can also override a smaller value that the API reports. `hwfit` assumes 4,096.
10. **Input-side character budgets ignore the context window:** attachments 6,000 to 24,000, retrieved context 10,000, research page content 15,000, YouTube transcripts 8,000 to 12,000.

## Proposed changes, in order

Each step is one PR with tests. Defaults keep today's values unless the step says otherwise, so behaviour changes only where a limit was clearly wrong.

1. **Model max output.** Add `get_max_output_tokens(endpoint, model)` beside `get_context_length`. It uses, in order: the model's reported value, the known-model table, a per-model user override, then a new `default_max_output_tokens` setting. Use it for the Anthropic "no limit" case (fixes finding 1), for "no budget given" in the preview, agent and local fallbacks (findings 2 and 3), and as the ceiling for every fixed large budget.
2. **Reasoning headroom.** Add a new `reasoning_token_reserve` setting (default 8,192). A shared helper adds it to a small utility cap when the model may think and thinking can't be turned off, and the existing fit-to-context clamp trims the total. This covers the roughly 60 utility calls in finding 4. The output reserve used when trimming becomes the turn's effective budget (finding 5).
3. **Timeouts as settings.** Add new settings, with env vars still overriding:
   - `background_llm_timeout_seconds` (180) and `quick_llm_timeout_seconds` (30), with a `local_llm_timeout_multiplier` (2) for local endpoints.
   - `first_token_timeout_seconds` (60).
   - `request_timeout_seconds` (45), with the long routes exempted.
   - `agent_command_timeout_seconds` for bash and python.
   The preview and email streams follow `agent_stream_timeout_seconds` (findings 6 and 7).
4. **Honour existing settings** (finding 8): research run timeout, native round and tool-call limits, the preview tool-output caps, and the email synthesis budget.
5. **Unknown context and table order** (finding 9). A reported window always beats the table. An unknown window uses an `unknown_context_window` setting and is marked "unknown" in the model settings. SillyTavern's conservative default is 8,192; keeping 128,000 preserves today's behaviour. This is the owner's call.
6. **Input budgets as a share of context** (finding 10), keeping today's values as floors, the same way tool output now scales.
7. **Capability readers in routing.** Route thinking, vision and tool decisions through `src/model_capabilities.py` and its vendor readers instead of model-name lists. This is the largest step and fits Theseus phase 4.

Steps 1 to 4 fix real failures and are recommended first. Steps 5 and 6 change defaults. Step 7 is architecture work.

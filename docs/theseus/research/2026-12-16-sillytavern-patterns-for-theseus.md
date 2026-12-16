# SillyTavern patterns mapped to Odysseus-Theseus

- **Date:** 2026-12-16.
- **Sources:** SillyTavern commit `82b64a45c34facbc98ff4b9f33c067d3ccab6a17` (read-only), and this repository at branch `claude/project-thread-mym6fd` (base `c87ce63`). Odysseus citations were read from source; a sample of them was re-checked by hand.
- **License:** SillyTavern is AGPL-3.0. This document and its companions describe designs in our own words. Do not port SillyTavern code into this repository.
- **Status:** research only. Nothing here is a decision; proposals need an entry in [decisions/](../decisions/) before implementation.

## Companion documents

| Document | Question it answers |
| --- | --- |
| [Chat Completion settings](2026-12-16-sillytavern-chat-completion-settings.md) | How ST models, persists and applies samplers, presets, context/output limits, reasoning budgets and the Prompt Manager |
| [API connections](2026-12-16-sillytavern-api-connections.md) | How ST's connection UI, secrets, backend dispatch, streaming, errors and capability discovery work across providers |
| [Tokens and context assembly](2026-12-16-sillytavern-tokens-and-context-assembly.md) | How ST counts tokens, brings in documents, lore and RAG, and assembles the final request; inspection tooling |
| [Default values](2026-12-16-sillytavern-default-values.md) | Catalogue of ST's timeouts, retries, sampler, context, RAG and UI defaults, with suitability notes for Magic Begone |

## The rule this research serves

The owner's standing rule: never hardcode model- or hardware-dependent limits (token caps, context or output sizes, timeouts). Make them user settings with sensible defaults, or derive them from the model's actual capabilities. Security guards may stay fixed constants. Many settings are acceptable.

SillyTavern half-follows the rule. It treats the **context size as a user setting bounded by a derived ceiling**, which is exactly the right shape, but it also keeps hardcoded model-name tables, regex capability sniffing, a fixed 128000 output cap, and generation requests with no timeout at all. Odysseus is in a similar position: it already derives the context window from the provider and has a proper capability schema, but the schema is unused and many output caps and timeouts are constants.

## Where Odysseus stands today

| Area | Odysseus today | Follows the rule? |
| --- | --- | --- |
| Context window | Admin `num_ctx` → llama.cpp `/slots`/`/props` → `/v1/models` fields → name table (`src/model_context.py:271`, `:342`, `:419-516`); `DEFAULT_CONTEXT = 128000` when unknown (`src/model_context.py:108`); about 90-entry `KNOWN_CONTEXT_WINDOWS` table, and for cloud endpoints the larger of API and table wins (`src/model_context.py:114-240`, `:500-510`) | Mostly. The derivation order is right; the unknown default and "table can override API" are not |
| Max output tokens | `DEFAULT_MAX_TOKENS = 32768` (`src/constants.py:241`); native Anthropic falls back to 4096 when 0 is passed (`src/llm_core.py:97`); agent default 4096 plus about ten synthesis caps (`src/agent_loop.py:222-245`); session override clamped 256-32768 (`routes/history/history_routes.py:1131`); preset schema 0-65536 (`routes/preset_routes.py:27`) | No |
| Input budget | Auto budget is 0.85 × window capped at 200000 (`src/context_budget.py:16-18`); small-context regime at 8192 (`src/agent_loop.py:247-253`, `src/context_compactor.py:26`); 90-message history cap (`src/constants.py:135`) | Partly |
| Timeouts | 30 s call, 300 s stream, connect via env, 60 s first token via env (`src/llm_core.py:31-40`, `:266-281`); `agent_stream_timeout_seconds` is a setting with no UI | Partly |
| Samplers | No global sampler settings; presets carry temperature and max_tokens (`src/preset_manager.py:9-60`); per-model customization carries temperature, top_p, top_k, min_p, presence and repeat penalty, num_ctx, thinking, but no max output, stop or frequency penalty (`src/model_customization.py:23-32`) | Partly |
| Capabilities | Schema in `src/model_capabilities.py` and vendor readers in `src/model_capability_readers/` (ollama, lmstudio, llamacpp, openrouter, openai, google, generic) designed not to sniff names, but chat and agent routing use keyword lists instead (`src/agent_loop.py:8637-8648`, `src/chat_helpers.py:56-110`, `src/llm_core.py:1942-1952`) | No, though the right machinery exists |
| Token counting | Heuristic only: 0.3 tokens per ASCII char, 1024 per image (`src/model_context.py:520`, `src/generation_budget.py:81-125`); provider usage is collected (`src/llm_core.py:133`) but not used to calibrate | No |
| Providers | One client, `src/llm_core.py`; provider detected by hostname (`_detect_provider`, `:1272`); model lists from `/v1/models`, trimmed to a hardcoded `_PROVIDER_CURATED` allow-list (`routes/model_routes.py:391-467`) | Partly |
| Secrets | Endpoint keys Fernet-encrypted at rest (`core/database.py:177-197`, `:650`); a legacy `APIKeyManager` still writes `data/api_keys.json` (`src/api_key_manager.py:10-30`) | Yes (better than ST, which stores keys in plain JSON) |

The full inventory, with the top 15 hardcoded limits, is summarised in the table above; the Magic Begone [INVENTORY.md](../validation/phase-1-magic-begone/INVENTORY.md) remains the authoritative list of literals.

## Pattern map

Each row names a SillyTavern pattern, where it lives in ST, where Odysseus would use it, and the Theseus phase it belongs to. "Adopt" means take the design; "Improve" means take the design and fix ST's weakness; "Avoid" means ST's approach is a cautionary example.

### A. Limits as settings bounded by capability ceilings

| # | ST pattern | ST source | Odysseus target | Phase | Verdict |
| --- | --- | --- | --- | --- | --- |
| A1 | Context size is a user value; on model change it is clamped down to the model's maximum, never silently raised; "Unlocked" lifts the ceiling | `public/scripts/openai.js:5704-5716`; see settings doc §3.2 | `src/model_context.py` returns a ceiling plus source; a per-model user setting `context_window` (already exists as `num_ctx` in `src/model_customization.py`) is clamped to it; add an "unlock" flag | 1, 4 | Adopt |
| A2 | Same treatment is **not** applied to max output; ST uses a fixed 128000 input cap and a 300-token default | settings doc §3.1 | Replace `DEFAULT_MAX_TOKENS`, `_ANTHROPIC_FALLBACK_MAX_TOKENS`, `_DEFAULT_AGENT_MAX_TOKENS` and the 32768/65536/8192 clamps with one `max_output_tokens` setting per scope (global → preset → model → session), bounded by the model's reported `max_output` where known | 1 | Improve |
| A3 | Record which source produced a value; toast when the server's `n_ctx` changes it | `public/scripts/textgen-settings.js:776-779` | Have `_query_context_length` return `(value, source, confidence)` and surface it in the model settings UI ("128k from OpenRouter", "8k default, not reported") | 4, 5 | Improve |
| A4 | Each derivation is a separate opt-in toggle (`context_size_derived`, `context_derived`, `instruct_derived`) | `public/scripts/power-user.js:260-261` | A per-endpoint "trust reported limits" toggle; enthusiasts can pin values | 5 | Adopt |
| A5 | Treating unknown as unlimited: custom endpoints get a 2M ceiling and vision on | `public/scripts/openai.js:5832-5836`, `:6322-6323` | Change `DEFAULT_CONTEXT = 128000` into an explicit "unknown" state with a conservative user-settable fallback (ST's shipped content default is 8192) and a "probe" action | 1 | Avoid |
| A6 | Thinking budget as a fraction of max output (low 10%, medium 25%, high 50%, max 95-100%), clamped to provider floors and caps | settings doc §2.5; defaults doc §2.2 | One `reasoning_effort` enum in presets and per-model customization; per-provider floors and caps stored as capability data, replacing the name gates at `src/llm_core.py:1847-1940` | 4 | Improve |
| A7 | World Info budget: percentage of the prompt budget, optional absolute cap, scan depth | `public/scripts/world-info.js:69-81` | Same shape for memory, RAG, skills index and tool output inside `routes/chat_helpers.py:1325` and `src/agent_loop.py:14647`, replacing absolute constants such as the 8192 small-context threshold | 7 | Adopt |
| A8 | Generation requests have no timeout; internal metadata calls use hidden 5 s timeouts | api-connections doc §5 | Keep Odysseus's timeouts but expose connect, first-token and idle-between-tokens as settings per endpoint (local hardware needs minutes); `LLMConfig` and the env-only `ODYSSEUS_FIRST_TOKEN_TIMEOUT` become settings with the env as override | 1 | Improve |

### B. Capability discovery

| # | ST pattern | ST source | Odysseus target | Phase | Verdict |
| --- | --- | --- | --- | --- | --- |
| B1 | Layered resolution: user toggle → provider model metadata → static list | settings doc §5.1 | Wire `src/model_capability_readers/*` into `src/agent_loop.py:8582-8660` (tools), `src/chat_helpers.py:56-110` (vision) and `src/llm_core.py:1942` (thinking). Order: user per-model override → reader result → editable overlay → conservative default | 4 | Adopt |
| B2 | Six different field paths for context length read in the browser, one per provider | api-connections doc §4.2 | Normalise each provider's model record once at fetch time into the `src/model_capabilities.py` schema (`context_window`, `max_output`, modalities, tools, reasoning, tokenizer, pricing, source) and cache it alongside `cached_models` | 4 | Avoid (ST), adopt the fix |
| B3 | Hardcoded model-name tables and regex sniffing (`includes('yi')`) | `public/scripts/openai.js:5088-5121`, `:6236-6295`; `src/endpoints/tokenizers.js:440-527` | Move `KNOWN_CONTEXT_WINDOWS`, `_PROVIDER_CURATED`, `_VISION_MODEL_KEYWORDS`, `_THINKING_MODEL_PATTERNS` and the tool keyword lists into one versioned, user-editable data overlay applied **under** reported values, never above them (reverses `src/model_context.py:500-510`) | 1, 4 | Avoid |
| B4 | Capability data the provider sends is ignored (Google `outputTokenLimit`, vLLM `max_model_len`) | api-connections doc §4.2 | Read `max_output` where reported; read HF `config.json` `max_position_embeddings` in `services/hwfit/hf_discovery.py:187-195` instead of guessing from the repo name | 4 | Avoid |
| B5 | llama.cpp/KoboldCpp `/props` gives context size and chat template | `public/scripts/textgen-settings.js`; tokens doc §3 | Odysseus already reads `/props` `n_ctx`; also read the chat template and expose it in prompt inspection | 7 | Adopt |
| B6 | Paid probes for discovery (Azure 5-token completion) | `src/endpoints/backends/chat-completions.js:1977-1982` | Odysseus's "Say OK" health probe (`routes/model_routes.py:99-101`) should stay user-triggered and labelled | 1 | Avoid |

### C. Settings model and presets

| # | ST pattern | ST source | Odysseus target | Phase | Verdict |
| --- | --- | --- | --- | --- | --- |
| C1 | One declarative table tags each setting as preset- or connection-bound and drives save, load, export stripping and "load preset without switching model" | `public/scripts/openai.js:305-409` | A settings registry (key, default, type, range, scope, applicable providers) generating `DEFAULT_SETTINGS` (`src/settings.py`), the save-time clamps (`routes/auth_routes.py:1437-1459`, today only three keys), and the settings UI | 1, 5 | Adopt |
| C2 | UI gating by `data-source` and request filtering in separate hand-kept lists, which drifted | settings doc §2.2-2.3 | Generate both the UI visibility and the payload filter (`src/model_customization.py:87-95`) from capability flags in the registry | 5 | Improve |
| C3 | Silent rewriting of user settings (dropping samplers per model, bumping max_tokens, swallowing YAML errors) | settings doc §7 Avoid | Odysseus silently coerces >8192 to "no limit" (`static/js/presets.js:487`, `:817`) and drops temperature for some models (`src/llm_core.py:1899-1930`); surface such changes in a request preview | 1, 7 | Avoid |
| C4 | Custom-endpoint escape hatch: extra body fields, excluded body keys, extra headers, applied last | `src/endpoints/backends/chat-completions.js:2409-2410`, `:2671-2673` | Per-endpoint `extra_body`, `exclude_body_keys`, `extra_headers` on `ModelEndpoint` (`core/database.py:643-680`), validated with errors shown, applied after the payload builders in `src/llm_core.py` | 4 | Adopt |
| C5 | Connection profiles: partial snapshots with field exclusion, usable for out-of-band calls without switching the active session | `public/scripts/extensions/shared.js:423` | Maps to "harness X uses model profile Y" and to Odysseus's role endpoints (`src/endpoint_resolver.py:455`) | 3, 5 | Adopt |
| C6 | Declarative settings migrations on load and import | settings doc §7 Adopt 10 | Preset and settings schema migrations in `src/preset_manager.py` and `src/settings.py` | 1 | Adopt |

### D. Provider and connection layer

| # | ST pattern | ST source | Odysseus target | Phase | Verdict |
| --- | --- | --- | --- | --- | --- |
| D1 | Per-provider if/else chains repeated in about ten places; around ten edits per new provider | api-connections doc §3, `src/constants.js:221` | Odysseus has the same shape in `src/llm_core.py`. Define one provider descriptor (URLs, auth style, model-list fetcher, metadata normaliser, request mapper, stream decoder, error mapper, abort hook) and look it up from `_detect_provider` | 4 | Avoid (ST), adopt the fix |
| D2 | Native SSE decoded per provider in the browser; non-streaming replies wrapped on the server | api-connections doc §3.6 | Odysseus already normalises on the server; keep one event stream (text, reasoning, tool call, usage, error, done) as the harness contract's event vocabulary | 3 | Avoid |
| D3 | Different error shapes per route | api-connections doc §3.7 | One error envelope (provider, status, retryable, class, upstream message), extending the regex recovery in `src/generation_budget.py:158-269` | 3 | Avoid |
| D4 | Several named keys per provider, selected by ID; masked reads; profiles carry key references only | `src/endpoints/secrets.js:181-195`, `:268-280` | Keep Fernet storage; add multiple named keys per endpoint and optional failover on 401/429; retire `src/api_key_manager.py` | 4, 10 | Improve |
| D5 | Cancellation reaches the GPU: on client disconnect, abort the fetch and call the backend's abort endpoint | `src/endpoints/backends/text-completions.js:282-289` | Harness cancellation contract; Odysseus local-model concurrency gate (`src/llm_core.py:180-264`) | 3 | Adopt |
| D6 | SSRF filter, global outbound proxy, env override for every config key | `src/private-request-filter.js`; `src/util.js:38`, `:88-109` | Generalise Odysseus's env-only overrides into "env overrides any setting" | 10 | Adopt |

### E. Tokens and context assembly (Phase 7)

| # | ST pattern | ST source | Odysseus target | Phase | Verdict |
| --- | --- | --- | --- | --- | --- |
| E1 | Prefer the serving backend's tokenizer (`/tokenize`), then bundled family tokenizers, then bytes/3.35 | tokens doc §1 | Replace the 0.3 tokens/char heuristic (`src/model_context.py:520`) with a tiered counter; record the tier used | 7 | Improve |
| E2 | Silent tokenizer substitution | tokens doc §5 Avoid 1 | Show the tier and fallback reason | 7 | Avoid |
| E3 | Provider usage is never used to calibrate | tokens doc §5 Adopt 5 | Keep a per-model ratio of estimate to reported `prompt_tokens` (already collected at `src/llm_core.py:133`) and size the safety margin from it (`src/generation_budget.py:46-78`) | 7 | Improve |
| E4 | Mandatory pieces reserved first, history filled newest-first with atomic tool-call groups; overflow of mandatory pieces only warns | settings doc §4.2; tokens doc §3.7 | Same order in `trim_for_context` (`src/context_compactor.py:470`); fail loudly on mandatory overflow | 7 | Improve |
| E5 | Keyed extension-prompt registry with position, depth and role | tokens doc §2.1 | One injection registry for persona, memory, RAG, skills and documents in `routes/chat_helpers.py:1325-1342` and `src/agent_loop.py:4461-4481`, with an explicit order field | 7 | Adopt |
| E6 | Itemized prompts and prompt diff | `public/scripts/itemized-prompts.js`; tokens doc §3.6 | A persisted per-turn context-assembly record (blocks, sources, token counts, inclusion reasons, final redacted payload, usage) plus diff against the previous turn. This is the Phase 7 completion criterion | 7 | Improve |
| E7 | RAG chunking in characters, one index per embedding model, content-hash sync | tokens doc §2.4 | Size chunks in embedding-model tokens; keep per-model indexes | 4, 7 | Improve |

## Suggested defaults for Magic Begone

Where an Odysseus literal must become a setting, these ST values are reasonable starting defaults. Units are seconds unless stated. Full sources and caveats are in the [default values](2026-12-16-sillytavern-default-values.md) document.

| Odysseus literal | Today | Suggested default | Basis |
| --- | --- | --- | --- |
| Unknown context window (`src/model_context.py:108`) | 128000 | 8192, marked "unknown", user-settable | ST first-run content default; conservative is safer than assuming large |
| Default output tokens (`src/constants.py:241`, `src/llm_core.py:97`) | 32768 / 4096 | "Provider default" where the API allows omission; otherwise model `max_output` if reported, else a user setting | ST's 300 is RP-specific and should not be copied |
| Token-estimate fallback (`src/model_context.py:520`) | 0.3 tokens/char | `ceil(utf8_bytes / 3.35)`, one definition, plus calibration | ST `tokenizers.js:12`, `:166-169` |
| Token padding / safety margin (`src/generation_budget.py:46-78`) | 2% of window, 256-2048 | Keep the percentage; make floor, ceiling and percentage settings; ST pads 64 tokens | `power-user.js:119` |
| Model-list and metadata timeout (`routes/model_routes.py:84-117`) | 2-30 s | 5 s, per-endpoint setting (already partly `model_refresh_timeout`) | `chat-completions.js:147` |
| Model-list cache | per endpoint | 60 s TTL | `horde.js:9` |
| Busy retry (503) | none uniform | 2.5 s fixed delay, bounded attempts; long jobs poll at 5 s + 1 s per attempt, 30 attempts | `kobold.js:93-94`; `openai.js:699`, `:705` |
| Stream and first-token timeouts (`src/llm_core.py:38`, `:266-281`) | 300 s / 60 s, env-only | Keep values, expose per endpoint; ST has none, which is why Odysseus needs its own | api-connections doc §5 |
| Agent tool rounds (`agent_max_rounds`) | 20, range 1-200 | Keep; ST's 5 (range 1-50) is for chat tool use | `openai.js:503` |
| Knowledge injection budget | absolute constants | 25% of prompt budget with optional absolute cap | `world-info.js:69-81` |
| RAG | — | chunk 2500 chars (prefer token-based), top-k 5, threshold 0.25, query from last 2 messages | `vectors/index.js:93-109` |
| Thinking budget | name-gated | low 10%, medium 25%, high 50% of max output, clamped to provider floor/cap | settings doc §2.5 |
| Settings autosave debounce | — | 1 s ("relaxed" in ST's named scale 0.1/0.2/0.3/1/5 s) | `constants.js:6-17` |

## Suggested next steps

1. Record a decision on the capability model: wire the existing `src/model_capability_readers` into routing and make name tables an editable overlay below reported values (B1-B3).
2. Fold A2, A5 and A8 into the Magic Begone plan ([PLAN.md](../validation/phase-1-magic-begone/PLAN.md)) as settings with the defaults above.
3. Draft the provider descriptor and normalised event/error envelope (D1-D3) as input to the Phase 3 harness contract.
4. Specify the per-turn context-assembly record (E6) as the Phase 7 inspection format.

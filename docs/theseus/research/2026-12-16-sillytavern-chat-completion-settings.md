# SillyTavern Chat Completion settings: how they are engineered

- **Source:** SillyTavern, read-only clone at `/home/claude/ref/SillyTavern`, commit `82b64a45c34facbc98ff4b9f33c067d3ccab6a17`.
- **Date:** 2026-12-16.
- **Method:** read-only source reading (grep and targeted reads). Nothing was run, and no SillyTavern file was changed. Every substantive claim cites `path:line` at that commit.
- **License note:** SillyTavern is AGPL-3.0. This document describes designs in our own words and copies no code. Identifiers (function names, setting keys) appear only as references. Do not port SillyTavern code into Odysseus-Theseus; reimplement the ideas.
- **Context:** this feeds Odysseus-Theseus's goal of making models and harnesses interchangeable (`docs/theseus/EXECUTION_PLAN.md`). The owner's rule is the lens throughout: *never hardcode model- or hardware-dependent limits (token caps, context or output sizes, timeouts); make them user settings with sensible defaults, or derive them from the model's actual capabilities. Lots of toggles are fine for enthusiasts.*

---

## Executive summary

1. **A single flat settings object plus a declarative key table.** All Chat Completion (CC) state lives in one object, `oai_settings`, cloned from `default_settings` (`public/scripts/openai.js:411-520`). One table, `settingsToUpdate` (`public/scripts/openai.js:305-409`), maps each preset key to its DOM selector, its settings key, whether it is a checkbox, and whether it is **connection-bound**. Saving, loading, exporting and stripping presets are all driven by that table.
2. **Presets vs connection.** Each key has an `is_connection` flag. A global toggle, `bind_preset_to_connection` (default true, `openai.js:516`), decides whether loading a preset also switches provider, model, URL and so on (`openai.js:5042-5073`). Export can strip all connection keys (`openai.js:4878-4885`). Import and export also warn about a separate `sensitiveFields` list of URLs, proxy passwords and custom headers (`openai.js:287-299`, `4785-4802`, `4857-4873`).
3. **Context size is a user setting whose maximum depends on the model.** `openai_max_context` is a slider. When the model changes, `onModelChange` sets the slider's maximum for that model and clamps the current value down to it (`openai.js:5694-6010`). Where a provider's `/models` response reports context length (OpenRouter, Mistral, Groq, Gemini, Chutes, NanoGPT, Fireworks, AI/ML API, Workers AI and others), ST uses that value. Otherwise it falls back to **hardcoded regex/model-name tables** (`getMaxContextOpenAI` `openai.js:5088-5122`, and per-provider tables at `5130-5470`). An **"Unlocked Context Size"** checkbox (`max_context_unlocked`) raises the maximum to 2M for every provider (`openai.js:139`, `5089-5091`, `index.html:620-631`).
4. **Max response length is never derived from the model.** `openai_max_tokens` is a plain number input with a static HTML maximum of 128000 (`index.html:652`). The model's real output limit is never looked up, and nothing clamps the value to it.
5. **Each sampler is gated twice, by provider.** In the UI, every control carries a `data-source="a,b,c"` attribute. One generic loop shows or hides controls when the source changes (`openai.js:6162-6167`). In request building, `createGenerationParameters` (`openai.js:2691-3127`) uses hand-maintained lists (`seedSupportedSources`, `logitBiasSources`, `multiswipeSources` and others) and per-model deletions (o1/o3/o4, gpt-5.x, Claude 5, grok, Kimi). The backend applies a third layer of per-provider mapping (`src/endpoints/backends/chat-completions.js`). The UI lists and the request lists are separate, and they **have drifted**: the logit-bias control shows for `aimlapi` (`index.html:2234`), but `logitBiasSources` leaves it out (`openai.js:763-770`).
6. **The "custom" source is the escape hatch.** Users can write YAML to include extra body parameters, exclude body keys and add headers. The backend merges these in after building the request, so they override ST's choices (`chat-completions.js:2409-2410`, `2672`, `src/util.js:844-895`). The context slider for custom is always unrestricted (`openai.js:5823-5828`).
7. **Reasoning effort is one abstract enum** (`auto/min/low/medium/high/max`, `openai.js:235-242`), translated per provider and per model. For the native Claude and Gemini paths, ST turns it into a token budget computed **as a fraction of `max_tokens`** (`src/prompt-converters.js:1124-1180`, `1182-1260`). That is a good derived design, although it has hardcoded floors and ceilings (1024 minimum; 21333 cap when not streaming; 24576 and 32768 caps for Gemini).
8. **Prompt assembly works against a token budget.** `ChatCompletion` starts with a budget of context minus response (`openai.js:3982-3988`). Before chat history is filled newest-first until the budget runs out, ST reserves room for the mandatory prompts, the control prompts, tool definitions and the nudges (`openai.js:885-1093`, `1185-1352`). If the mandatory prompts alone exceed the budget, the user gets an explicit error (`openai.js:1589-1592`).
9. **Token counting depends on the tokenizer ST guesses for the model.** CC mode ignores the user's tokenizer choice and picks a tokenizer by model-name heuristics (`public/scripts/tokenizers.js:451-458`, `569-790`). The server counts with tiktoken or bundled HF/SentencePiece tokenizers (`src/endpoints/tokenizers.js:440-525`, `916-1026`). Unknown models, including custom endpoints, fall back to the gpt-3.5-turbo tokenizer.
10. **Capability flags are resolved in layers:** the user's toggle, then known model exceptions, then compatibility with the post-processing mode, then **metadata from the provider's model list**, then a static per-source allowlist (`public/scripts/tool-calling.js:614-685`; image support in `openai.js:6226-6340`). This is the most reusable pattern for Odysseus.

---

## 1. The settings model

### 1.1 Where settings live

| Layer | Location | Notes |
|---|---|---|
| Code defaults | `default_settings` in `public/scripts/openai.js:411-518` | Includes default model per provider (e.g. `openai_model`, `claude_model`), `openai_max_context: max_4k` (4095), `openai_max_tokens: 300`, `stream_openai: false`, `seed: -1`, `n: 1`, `tool_call_recurse_limit: 5`, `bind_preset_to_connection: true`. |
| Live state | `oai_settings` = deep clone of defaults (`openai.js:520`) | Mutated directly by input handlers, e.g. `openai.js:6824-6839`. |
| User settings file | `settings.json` under key `oai_settings`, saved by `saveSettings` (`public/script.js:8090`); loaded via `loadOpenAISettings(data, settings.oai_settings ?? settings)` (`public/script.js:7961`) | Saved with a debounce after nearly every input. |
| Named presets | One JSON file per preset in the user's `OpenAI Settings` directory (`src/constants.js:33`; `src/endpoints/presets.js:25-26`) | Written atomically by `/api/presets/save` (`presets.js:42-58`). Listed at startup by `readPresetsFromDirectory` (`src/endpoints/settings.js:235-239`). |
| Shipped default preset | `default/content/presets/openai/Default.json`, registered in `default/content/index.json:287-289` as type `openai_preset` | `/api/presets/restore` returns it for "restore default" (`presets.js:83-104`). |
| Server-side knobs (not per-user UI) | `default/config.yaml`, keys `claude.*`, `gemini.*`, `openai.*` (`config.yaml:325-388`), read once at module load (`chat-completions.js:106-112`) | Examples: prompt-cache depth, cache TTL, adaptive thinking, randomised user ID. |

**Load path.** `loadOpenAISettings` (`openai.js:4320-4401`) first runs `migrateChatCompletionSettings` (`openai.js:4274-4314`), a declarative list of old key/value pairs and their replacements, matched by exact value or by regex. It then walks **every key in `default_settings`**, using the saved value when there is one and the default otherwise. Finally it writes each value into the matching DOM control by looking up `settingsToUpdate` (`openai.js:4341-4366`). A setting therefore always has a value, even when an old `settings.json` predates the key.

**Observation.** The migration list also renames retired model IDs (for example, `deepseek-chat` becomes `deepseek-v4-flash`, and a preview Gemini ID becomes its GA ID; `openai.js:4282-4294`). The retirement of model IDs is therefore encoded in client code. That is a maintenance cost that grows with every provider.

### 1.2 The `settingsToUpdate` table

`settingsToUpdate` (`openai.js:305-409`) has one row per preset key. Each row is a tuple of `[selector, settings_key, is_checkbox, is_connection]`, and it drives all of the following:

- **Preset serialisation:** `getChatCompletionPreset` copies exactly the table's keys out of the settings (`openai.js:4582-4588`).
- **Preset application:** `onSettingsPresetChange` iterates the table. It skips connection rows when binding is off, writes each present key into both the DOM and `oai_settings`, and fires `input` events tagged `{source: 'preset'}` so that handlers can tell a preset load apart from a user edit (`openai.js:5020-5080`; for example, the unlock handler checks `data?.source !== 'preset'` at `openai.js:6979-6985`).
- **Export stripping:** removes every row where `is_connection` is true (`openai.js:4878-4885`).

**Connection-bound keys** (`is_connection = true`): `chat_completion_source`, every `*_model`, `custom_url`, `custom_include_body`, `custom_exclude_body`, `custom_include_headers`, `custom_prompt_post_processing`, `reverse_proxy`, `proxy_password`, OpenRouter provider and quantization routing, provider endpoint selectors, Vertex and Azure deployment fields, `show_external_models` and `bypass_status_check` (`openai.js:306-408`).

**Preset-bound keys** (`is_connection = false`): samplers (`temperature`, `frequency_penalty`, `presence_penalty`, `top_p`, `top_k`, `top_a`, `min_p`, `repetition_penalty`), `openai_max_context`, `openai_max_tokens`, `max_context_unlocked`, `stream_openai`, `seed`, `n`, `names_behavior`, all utility prompt texts, `prompts` and `prompt_order`, `squash_system_messages`, `media_inlining`, `function_calling`, `tool_call_recurse_limit`, `reasoning_effort`, `verbosity`, `show_thoughts`, `enable_web_search`, the selected logit-bias preset, prefill strings and `extensions` (`openai.js:307-408`).

**Tradeoff.** `openai_max_context` is preset-bound, but its valid range depends on the connection (the model). Loading a "big context" preset onto a small model works only because `onModelChange` re-clamps afterwards (§3.2). When binding is off, the preset's context value sits next to whatever model happens to be selected, and the slider maximum decides the result.

**Sparse presets.** A preset only overrides the keys it actually contains (`if (preset[key] !== undefined)`, `openai.js:5057`). Missing keys keep their current values. The shipped `Default.json` has 62 keys and lacks newer ones such as `reasoning_effort`, `function_calling` and `enable_web_search`, so "restore default" does not reset those. Older presets keep working, but a preset is not a complete snapshot.

### 1.3 Save, import, export and binding

- **Save** posts the table-derived body to `/api/presets/save` and refreshes the dropdown in place (`openai.js:4598-4632`).
- **Import** reads a JSON file. If any `sensitiveFields` are filled in, ST asks whether to remove them, keep them or cancel, and confirms before overwriting an existing name. It emits `OAI_PRESET_IMPORT_READY` so extensions can transform the data, then saves (`openai.js:4766-4847`).
- **Export** shows the sensitive values and offers to strip them. A second dialog asks whether to include connection data at all (`openai.js:4849-4887`).
- **Events:** `OAI_PRESET_CHANGED_BEFORE` is emitted with the preset and the table, so subscribers can alter the preset before it is applied. `OAI_PRESET_CHANGED_AFTER` and `PRESET_CHANGED` follow (`openai.js:5033-5079`). Because applying a preset is asynchronous, `getPresetApplicationPromise` lets scripted callers wait for it to finish (`openai.js:5000-5017`; awaited by `preset-manager.js:415-424`).
- **Per-preset extension data:** each preset can carry an `extensions` object (`openai.js:407`, `5051-5054`). `PresetManager.readPresetExtensionField` and `writePresetExtensionField` read and write paths inside it (`public/scripts/preset-manager.js:849-909`).
- **Connection profiles** (an extension) record a sequence of slash commands for CC mode: API, preset, then API again, followed by URL, model, proxy, stop strings, start-reply-with, reasoning template, post-processing, secret ID and regex preset (`public/scripts/extensions/connection-manager/index.js:38-52`). The inline comment says the API is set twice because the preset might override it. That is a symptom of binding preset and connection in the same object. CC profiles have no `tokenizer` entry, although text-completion profiles do (`index.js:54-70`).

---

## 2. Samplers and parameters

### 2.1 Inventory

| Parameter | Settings key | Default | UI range (HTML) | Notes |
|---|---|---|---|---|
| Temperature | `temp_openai` | 1.0 | max changed per model at runtime | Max set to `oai_max_temp` (2.0), `claude_max_temp` (1.0), `mistral_max_temp` (1.5), the model-list `maxTemperature` for Gemini, or 5.0 for Workers AI (`openai.js:140-142`, `5169-5186`, `5884-5886`). |
| Frequency / presence penalty | `freq_pen_openai`, `pres_pen_openai` | 0 | range is −2..2, or 0..1 for Cohere | Clamped when the source changes (`openai.js:5958-5966`) and again at request time for Cohere (`openai.js:2934-2938`). |
| Top P | `top_p_openai` | 1.0 | | Forced away from 0 for DeepSeek (Number.EPSILON), Z.AI (0.01) and Workers AI (0.001); clamped to 0.01–0.99 for Cohere (`openai.js:2933`, `2957-2960`, `2998`, `3022`). |
| Top K | `top_k_openai` | 0 | 0..500 (`index.html:745`) | Sent only for Claude, OpenRouter, Gemini/Vertex, Cohere, Perplexity, ElectronHub, Chutes, NanoGPT and Workers AI. Workers AI caps it at 50 (`openai.js:3019`). |
| Min P / Top A / Repetition penalty | `min_p_openai`, `top_a_openai`, `repetition_penalty_openai` | 0 / 0 / 1 | | Sent only by OpenRouter, NanoGPT, Chutes and Workers AI (`openai.js:2888-2893`, `2988-2992`, `3027-3032`). |
| Seed | `seed` | −1 (random) | −1..2^31−1 (`index.html:1000`) | Sent only when `seed >= 0` and the source is in `seedSupportedSources` (`openai.js:719-735`, `3045-3047`). |
| n (multi-swipe) | `n` | 1 | min 1 | Sent only when `n > 1`, the generation type is not quiet, impersonate or continue, and the source is in `multiswipeSources`. Tool calling is turned off while multi-swipe is active (`openai.js:772-791`, `828-830`). |
| Stop strings | global `power_user.custom_stopping_strings` (not part of the CC preset) | | | Capped at `openai_max_stop_strings = 4` (`openai.js:145`, `805`). Unlimited for Claude, Mistral and Chutes. 5 for Gemini, keeping only strings of 1–16 characters (`openai.js:2903-2908`). 5 for Cohere, 1 for Z.AI. Removed for Perplexity and several OpenAI/xAI models. Parsed in `public/scripts/power-user.js:3078-3110`. |
| Logit bias | `bias_presets[bias_preset_selected]` | | | See §2.4. |
| Max response tokens | `openai_max_tokens` | 300 | 1..128000 (`index.html:652`) | Becomes `max_completion_tokens` for o-series, gpt-5 and gpt-6 models (`openai.js:3049-3100`). |
| Reasoning effort | `reasoning_effort` | `auto` | enum | See §2.5. |
| Verbosity | `verbosity` | `auto` | enum | `auto` is sent as undefined. Otherwise the value is passed through unchanged; a TODO notes that it is not yet adapted to model capability (`openai.js:2671-2680`). |

### 2.2 UI conditionality: the `data-source` pattern

- Each control block in the CC panel has a `data-source` attribute listing the source IDs that support it. An optional `data-source-mode="except"` inverts the list. There are 71 such attributes in `public/index.html`.
- One loop in `toggleChatCompletionForms` (`openai.js:6162-6167`) splits each list and toggles visibility whenever the source changes.
- Examples: Top K shows for `claude, aimlapi, openrouter, makersuite, vertexai, cohere, perplexity, electronhub, chutes, nanogpt, workers_ai` (`index.html:740`). Min P shows for `openrouter, nanogpt, chutes` (`index.html:779`). The reasoning effort selector shows for 17 sources (`index.html:2159`). Each provider also gets its own explanatory hint text, selected the same way (`index.html:2173-2185`).
- **Second, finer layer: feature flags.** `updateFeatureSupportFlags` (`openai.js:6741-6755`) writes `data-cc-toggle="true|false"` onto the indicator elements for function calling and for image, video and audio inlining. CSS then shows "supported by the current model" icons. The control stays visible, and the user can see whether the current model can use it.

**Strengths.** The approach is declarative, cheap and easy to grep. It also scales to many controls.
**Weaknesses.** The source lists are duplicated in HTML and in JS, and nothing checks that they agree. Verified drift: the logit-bias block shows for `aimlapi` (`index.html:2234`), but `logitBiasSources` in `createGenerationParameters` does not include it (`openai.js:763-770`), so the setting is silently ignored. Visibility also depends only on the source, never on the model. Per-model support (for example, a model that takes no temperature) is handled only by deleting the parameter at send time, so the user still sees a slider that has no effect.

### 2.3 Request shaping: three layers

1. **Client: `createGenerationParameters`** (`openai.js:2691-3127`).
   - Builds one common request object from the settings (`openai.js:800-825`).
   - Applies **per-source** additions and deletions: Claude adds `top_k`, the system-prompt flag and the assistant prefill; OpenRouter adds routing and extra samplers; Groq drops `logprobs`, `logit_bias` and `n`.
   - Applies **per-model** deletions, matched by regex on the model ID:
     - o1/o3/o4: rename the output-token parameter and drop samplers, stop strings and logit bias. o1 also has its system role turned into user (`openai.js:3049-3071`).
     - gpt-5.x: three variants (`openai.js:3073-3094`).
     - gpt-6-astra (`openai.js:3096-3103`).
     - Claude Fable and Claude 5: all samplers dropped (`openai.js:3105-3118`).
     - grok-3-mini, grok-4 and grok-code (`openai.js:2968-2985`).
     - kimi-k2.5 (`openai.js:3035-3043`).
     - Vision models drop logit bias and stop strings (`openai.js:860-865`).
   - Streaming is forced off for quiet generations, for o1, and for Workers AI JSON mode (`openai.js:781-784`).
2. **Server: `/generate` router** (`chat-completions.js:2242-2700`).
   - Native-API providers (Claude, Gemini/Vertex, Mistral, Cohere, DeepSeek, xAI and others) dispatch to dedicated `send*Request` functions (`chat-completions.js:2259-2273`).
   - OpenAI-compatible providers share one path that builds `apiUrl`, `headers` and `bodyParams` per source and then spreads `bodyParams` over a common body (`chat-completions.js:2629-2669`).
   - Reasoning effort for OpenAI and custom is sent only to models listed in a static `OPENAI_REASONING_EFFORT_MODELS` array (`src/constants.js:461-495`; used at `chat-completions.js:2604-2612`).
3. **Prompt-shape converters** (`src/prompt-converters.js`) handle message-format differences: Claude, Google, Cohere, Mistral, AI21 and xAI conversions (`prompt-converters.js:197`, `432`, `384`, `703`, `631`, `785`), and a generic `postProcessPrompt` with modes `merge`, `semi`, `strict`, `single` and their `_tools` variants (`prompt-converters.js:15-26`, `85-110`). Each mode sets how strictly role alternation and system messages are flattened. The user picks the mode for the custom source (`custom_prompt_post_processing`, connection-bound). Perplexity is forced to `strict` (`chat-completions.js:2438`).

**Anti-pattern to note.** Most per-model behaviour is encoded as `if model matches regex then delete X` across three files. This is necessary because providers reject unknown parameters with HTTP 400, as the code comments point out (`openai.js:3105-3107`). But each new model needs a code change in several places, and a wrong guess either drops a parameter silently or causes a 400.

### 2.4 Logit bias

- CC bias presets are lists of `{id, text, value}`, kept under `oai_settings.bias_presets` with a selected name (`openai.js:430-431`, `4634-4677`). They are stored in the user settings, while the *selected* preset name is part of the CC preset (`openai.js:368`).
- At send time, the client posts the list to `/api/backends/chat-completions/bias?model=<tokenizer model>` (`openai.js:3401-3418`). The server picks an encoder for that tokenizer (SentencePiece, a web tokenizer, or tiktoken) and turns each entry's text into token IDs, giving all of them that entry's value (`chat-completions.js:2158-2240`). An entry written as a JSON array of integers is used as raw token IDs (`chat-completions.js:2219-2233`).
- The result is cached in memory (`biasCache`) until the model or the bias list changes (`openai.js:793-798`, `5473`).
- `public/scripts/logit-bias.js` is the shared helper used by text-completion backends. It adds `{verbatim}` and `[ids]` syntaxes, and plain text gets a leading space (`logit-bias.js:104-141`).
- **Caveat:** bias is only correct if ST's tokenizer guess matches the model's real tokenizer (§3.4).

### 2.5 Reasoning effort and thinking budgets

- **One user-facing enum:** `auto, min, low, medium, high, max` (`openai.js:235-242`). There is also a separate `show_thoughts` toggle, sent as `include_reasoning` (`openai.js:818`).
- **Client translation, `getReasoningEffort`** (`openai.js:2545-2663`):
  - Thirteen sources take a string effort. Others receive the raw enum.
  - Per-provider tables: DeepSeek collapses levels to low/high/max, Fireworks maps `min` to low, and a KoboldCpp model on the custom source gets `minimal` … `xhigh`.
  - Per-model aliasing: on OpenAI gpt-5.4 to 5.6, `min` becomes `none`; on gpt-5.6, `max` becomes `xhigh`.
  - ElectronHub checks the model list's `supported_reasoning_efforts` and drops unsupported values (`openai.js:2649-2660`), which derives the setting from metadata.
- **Server translation for Claude** (`chat-completions.js:353-393`, `calculateClaudeBudgetTokens` at `prompt-converters.js:1124-1180`):
  - On adaptive-thinking models, the enum maps to an effort string in `output_config.effort`.
  - On older thinking models it becomes `budget_tokens`, computed as 10%, 25%, 50% or 95% of `max_tokens` for low through max, with `min` fixed at 1024. The budget is at least 1024, and is capped at 21333 when not streaming.
  - If `max_tokens` ≤ 1024, ST quietly raises it by 1024 and logs a console warning (`chat-completions.js:376-381`).
  - Samplers are removed whenever thinking is on.
- **Gemini** (`calculateGoogleBudgetTokens`, `prompt-converters.js:1182-1260`; applied at `chat-completions.js:603-621`): the same percentage scheme, with family-specific caps (24576 for Flash and Flash-Lite, 32768 for Pro) and floors. `auto` means −1, i.e. dynamic thinking. Gemini 3 models get a `thinkingLevel` string instead of a number.
- **Which Claude models think** is a regex list in the request handler (`chat-completions.js:255`). Adaptive thinking on 4.6-era models is gated by `claude.enableAdaptiveThinking`. The code falls back to `true` when the key is missing (`chat-completions.js:112`), but the shipped `default/config.yaml:376` sets it to `false`. The effective default therefore depends on whether the user's config contains the key.

**Assessment.** Deriving the budget from the user's response length is the right idea: the cap scales with what the user allowed. The hardcoded ceilings (21333, 24576, 32768) are provider limits written into code. They would be better as data in a capability table, so they can change without a release.

### 2.6 The custom source

- Fields: `custom_url`, `custom_model`, `custom_include_body`, `custom_exclude_body`, `custom_include_headers` and `custom_prompt_post_processing`, all connection-bound (`openai.js:344-349`). Edited in a pop-up (`openai.js:6201-6220`).
- The client runs macro substitution on the YAML strings before sending (`openai.js:2920-2925`).
- The server parses the include YAML (an object, or a list of objects) and merges it into `bodyParams`, which is spread **after** the standard fields, so user values win (`chat-completions.js:2409`, `2652-2669`; `src/util.js:844-865`).
- Exclusions (a list, an object's keys, or a single string) are removed from the final body **after** everything else, so users can strip any parameter ST would otherwise send (`chat-completions.js:2671-2673`; `util.js:872-895`).
- Headers merge the same way, and also apply to the `/status` model-list request (`chat-completions.js:1804`, `2410`).
- YAML parse errors are swallowed silently (`util.js:861-863`, `892-894`), and the user gets no feedback.

This is the general escape hatch that makes the hardcoded per-model deletion rules survivable: whatever ST gets wrong, a user can override.

---

## 3. Context and token limits

### 3.1 The two numbers

- `openai_max_context` is the total prompt plus response window, set with a slider and a number box (`index.html:634-645`). The slider's maximum is set at runtime, and the HTML ships with a placeholder of 4095. The default value is 4095 (`openai.js:422`).
- `openai_max_tokens` is the response reservation. It defaults to 300 (`openai.js:423`), and the input has a static maximum of 128000 (`index.html:652`).
- The prompt budget is `context − response` (`ChatCompletion.setTokenBudget`, `openai.js:3982-3988`; called at `openai.js:1566-1567`).

### 3.2 Deriving and clamping the maximum when the model changes

`onModelChange` (`openai.js:5472-6010`) runs on every model or source change. For the active source it does three things:

1. Computes the maximum context.
2. Sets it as the slider's `max` attribute.
3. **Clamps** the current value with `min(current, max)` and fires `input` so the setting and the UI agree.

It never raises the value automatically: moving to a bigger model keeps the user's smaller context. Temperature's maximum is clamped the same way.

Where the maximum comes from, for each source:

| Strategy | Sources (examples) | Evidence |
|---|---|---|
| **Provider model list metadata** (derived) | OpenRouter `context_length`; Gemini `inputTokenLimit`; Mistral `max_context_length`; Groq `context_window`; Moonshot, Fireworks, Chutes and NanoGPT `context_length`; ElectronHub `tokens`; AI/ML API `info.contextLength`; Workers AI property `context_window` | `openai.js:5708-5714`, `5137-5142`, `5195-5200`, `5217-5222`, `5357-5362`, `5397-5405`, `5422-5427`, `5442-5447`, `5462-5467`, `5935-5940`, `5873-5879` |
| **Metadata, else a hardcoded table** | Gemini, Groq, Moonshot | regex or substring tables after the metadata lookup (`openai.js:5144-5160`, `5224-5251`, `5364-5385`) |
| **Hardcoded table only** | OpenAI and Azure (`getMaxContextOpenAI`, 17 regex rows), Claude (regex for 1M vs 200k), Cohere (list of model names), Perplexity, xAI, Z.AI, SiliconFlow, AI21, MiniMax (`M2-her` 65536, else 204800) | `openai.js:5088-5122`, `5730-5739`, `5774-5790`, `5795-5810`, `5895-5911`, `5259-5290`, `5294-5348`, `5812-5821`, `5980-5987` |
| **Flat constant** | DeepSeek 1M; Pollinations 128k; CometAPI 128k | `openai.js:5882-5888`, `5869-5878`, `5913-5918` |
| **Unrestricted** | Custom: always `unlocked_max` (2M) | `openai.js:5823-5828` |

**Unlocked mode.** When `max_context_unlocked` is on, every branch returns `unlocked_max = 2,000,000` (`openai.js:139`, `5089-5091`). The label warns "Enable only if you know what you're doing" (`index.html:627-630`). Changing the toggle (but not a preset load) re-triggers the source change so that the maximum updates (`openai.js:6979-6985`).

**Fallback defaults when nothing matches** vary by provider: 128k for OpenAI, Gemini, Groq and Z.AI, 32k for Mistral, Moonshot, Fireworks and SiliconFlow, and 8k for Chutes and Workers AI (`openai.js:5121`, `5160`, `5250`, `5289`, `5205`, `5385`, `5408`, `5347`, `5428`, `5878`). These are guesses.

**Assessment against the owner's rule.**
- *Good:* context is a user setting; when metadata exists, the maximum comes from the provider's own data; clamping keeps value and maximum consistent; the unlock switch lets enthusiasts go past ST's knowledge.
- *Anti-pattern:* the OpenAI, Claude, Cohere, xAI, Perplexity and other tables are hand-maintained model-name to context maps in client code, with magic constants (`max_4k = 4095`, `max_128k = 128*1000`, Perplexity's `127000` and online-model `128*1024 − 4000`; `openai.js:126-139`, `5799-5805`). They go out of date as soon as a provider ships a model. The code already prefers metadata where it exists. Static tables should be the last fallback, and ideally data the user can edit.
- *Gap:* nothing derives or clamps the **output** limit (`openai_max_tokens`). A user can ask for 128000 tokens from a model that allows 8k, or stay on 300 for a model that allows 64k.
- *Gap:* custom endpoints get no derivation at all, even when their `/models` response reports a context length.

### 3.3 Hardcoded overheads inside the budget

- A flat 3 tokens are reserved for reply priming, based on the OpenAI chat format (`openai.js:1210`).
- Image tokens use OpenAI's tile formula (85 base plus 170 per 512px tile after scaling) **for every provider** (`openai.js:3512`, `3753-3784`). Unknown cases fall back to 85.
- Video costs 263 tokens per second, or a 40-second guess when the duration is unknown. Audio costs 32 tokens per second (`openai.js:3680-3683`, `3713`). These are Gemini-style rates.
- Thresholds in the Prompt Manager: the chat-history warning fires when usage is above 80% of the budget and history is ≤1500 tokens (warning) or ≤500 (danger) (`PromptManager.js:339-340`, `1676-1689`).

These are reasonable estimates, but they are provider facts written as constants.

### 3.4 Tokenizers

- **Client choice:** in CC mode, `getTokenCountAsync` skips the user's tokenizer setting and calls the CC counter, except for the "shadow" padding pass (`tokenizers.js:443-458`). `getTokenizerModel` (`tokenizers.js:569-790`) works as follows:
  - OpenAI: the model ID itself.
  - Azure: the deployment's model name.
  - DeepSeek: the DeepSeek tokenizer.
  - OpenRouter: the model list's `architecture.tokenizer`, otherwise substrings of the model ID.
  - ElectronHub, Chutes, NanoGPT, Groq and others: chains of `includes()` checks.
  - Custom: the custom model ID, which the server then matches by name.
  - Default: `gpt-3.5-turbo`.
- **Server counting** (`src/endpoints/tokenizers.js:916-1026`):
  - `getTokenizerModel` maps the name to a tokenizer family (`tokenizers.js:440-525`, default gpt-3.5-turbo). Claude, Llama 3, Qwen2, Command-R/A, Nemo and DeepSeek use bundled web tokenizers. Llama, Mistral, Yi, Gemma and Jamba use SentencePiece. Everything else uses tiktoken.
  - The tiktoken path adds per-message (3) and per-name (1) overheads plus padding (3), with a special case for gpt-3.5-turbo-0301 (`tokenizers.js:998-1021`).
  - When counting fails, the fallback is `guesstimate`: bytes divided by `BYTES_PER_TOKEN = 3.35` (`public/scripts/tokenizers.js:12`, `166-169`; server fallback at `src/endpoints/tokenizers.js:1020-1025`).
- **Caching:** counts are cached per chat, keyed by tokenizer model plus a hash of the message (`tokenizers.js:846-889`).
- Gemini models are counted with the **Gemma** tokenizer (`src/endpoints/tokenizers.js:501-503`), which is an approximation.

**Assessment.** Local tokenization gives fast, offline budgeting, and the per-family tokenizers are good. But the tokenizer is chosen by guessing from model names, users cannot override it in CC mode, and there is no reconciliation with the provider's reported `usage`. For interchangeable models, a "tokenizer: auto | <family> | estimate" setting plus correction from actual usage would be more robust.

---

## 4. Prompt Manager and message assembly

### 4.1 Data model

- **Prompts** (`PromptManager.js:80-195`) have the fields `identifier`, `role`, `content`, `name`, `system_prompt`, `marker`, `injection_position` (`RELATIVE = 0` or `ABSOLUTE = 1`, `PromptManager.js:37-40`), `injection_depth` (default 4), `injection_order` (default 100), `forbid_overrides`, `injection_trigger` (the generation types it fires on) and `extension`.
- **Default prompts** (`PromptManager.js:2001-2081`) are the editable `main`, `nsfw`, `jailbreak` and `enhanceDefinitions`, plus **markers**: placeholders whose content is filled in at generation time, such as `chatHistory`, `dialogueExamples`, `worldInfoBefore/After`, `charDescription`, `charPersonality`, `scenario` and `personaDescription`.
- **Prompt orders** are a list of `{character_id, order: [{identifier, enabled}]}` (`PromptManager.js:1207-1240`; default order at `2087-2144`). The manager supports a `global` strategy (one shared order under a dummy ID) and a `character` strategy (one order per character). CC configures **`global`** with dummy ID 100001 (`openai.js:696-699`), so per-character orders exist in the data model but are not used by CC by default.
- **Overrides:** a character card can override `main` and `jailbreak` unless the prompt has `forbid_overrides` set (`PromptManager.js:320-323`). Overridden prompts are tracked for display (`openai.js:1222`).
- **Triggers:** `getPromptCollection` includes an enabled prompt only if `shouldTrigger` matches the generation type. A disabled `main` is still included with empty content, so that relative extension inserts have an anchor (`PromptManager.js:1516-1541`).

### 4.2 Assembly algorithm (`prepareOpenAIMessages` → `populateChatCompletion`)

1. `ChatCompletion` gets budget = context − response (`openai.js:1563-1567`).
2. Reserve the 3 priming tokens (`openai.js:1210`).
3. Add the fixed blocks in order: world info before, main, world info after, character description, personality, scenario, persona. Each goes to its position in the prompt order. Disabled and absolute prompts are skipped here (`openai.js:1187-1218`).
4. Build the **control prompts** (the impersonate prompt for impersonation, the quiet prompt for background generations, possibly with an image) and **reserve** their budget so they will always fit (`openai.js:1220-1238`).
5. Add `nsfw`, `jailbreak` and all non-system relative user prompts, then `enhanceDefinitions` and `bias` (`openai.js:1240-1265`).
6. Relative extension prompts (summary, author's note, vectors and others) are inserted before or after `main`. If `main` is absolute, they inherit its injection parameters (`openai.js:1267-1306`).
7. **Tool definitions are counted and reserved** by serialising the tool list and counting its tokens (`openai.js:1308-1316`).
8. For continue with prefill, the message being continued moves into the control prompts. On Claude, the assistant prefill is prepended to it (`openai.js:1318-1331`).
9. **In-chat injections** (`populationInjectionPrompts`, `openai.js:810-877`): for each depth from 0 up to the maximum, prompts are grouped by `injection_order` (higher order is placed first), then by role in the order system, user, assistant. Each group is joined into a single message and spliced in at that depth from the end of the chat.
10. **Chat history** (`populateChatHistory`, `openai.js:885-1093`):
    - Reserve room for the "new chat" separator, the group nudge and the continue nudge.
    - Walk the chat **newest first**, inserting each message at the start of history while `canAfford` holds. Stop at the first message that does not fit, so history stays contiguous.
    - A tool-call message and all its results are inserted together or not at all (`canAffordAll`, `openai.js:1052-1061`).
    - Media is inlined only when the capability check passes (`openai.js:937-1004`).
    - Finally, release the reserved separator and nudges and insert them.
11. **Dialogue examples** fill whatever budget is left, one whole example at a time. With `pin_examples` they are filled *before* history (`openai.js:1101-1132`, `1336-1343`).
12. Release the control-prompt reservation and append the control prompts last (`openai.js:1345-1346`).
13. If a mandatory piece does not fit, `TokenBudgetExceededError` produces the message "Mandatory prompts exceed the context size" and a Prompt Manager error suggesting the user raise the limit (`openai.js:1588-1592`).
14. **Squash** (optional, `squash_system_messages`, default off): consecutive unnamed system messages are merged, except separators and nudges, and the merged message's tokens are recounted (`openai.js:1608-1610`, `3922-3954`).
15. `CHAT_COMPLETION_PROMPT_READY` is emitted with the final array, so extensions can edit it (`openai.js:1617-1618`).

**Per-prompt token display.** Every `Message` is counted when it is created (`openai.js:3558-3601`), and the counts are aggregated per identifier for the Prompt Manager's token column and total (`PromptManager.js:1612-1691`). Users can see exactly where their budget goes.

### 4.3 Names behavior

`names_behavior` (`openai.js:206-211`, `594-612`) has four modes:

| Mode | Value | Behavior |
|---|---|---|
| NONE | −1 | Names are never added. |
| DEFAULT | 0 | Names are prefixed into content only in groups or for forced-avatar messages. |
| COMPLETION | 1 | Names go in the message's `name` field, sanitised to `[a-zA-Z0-9_]{1,64}` (`openai.js:957-960`; `PromptManager.js:1343-1351`). |
| CONTENT | 2 | Every non-narrator message gets a `Name: ` prefix. |

### 4.4 Continue, impersonate and prefill

- `continue_prefill` (default off) sends the partial message as the last turn instead of adding a "continue" nudge. `continue_postfix` (none, space, newline or double newline; default space) is appended (`openai.js:213-218`, `505`; `public/script.js:4978-4979`).
- `assistant_prefill` and `assistant_impersonation` are Claude-only strings, sent as the start of the assistant turn. They are not used for quiet generations or continue-with-prefill (`openai.js:871-880`).
- The server flips a trailing assistant message to the user role on models that reject prefill or have thinking enabled (`chat-completions.js:259`, `387-389`). So the prefill setting is silently ignored on newer Claude models.
- The utility prompts (`impersonation_prompt`, `new_chat_prompt`, `new_group_chat_prompt`, `new_example_chat_prompt`, `continue_nudge_prompt`, `group_nudge_prompt`, `send_if_empty`, `wi_format`, `scenario_format`, `personality_format`) are all preset-bound text settings (`openai.js:363-377`).

---

## 5. Streaming, tools, media, web search and other capabilities

### 5.1 Capability resolution pattern

`ToolManager.isToolCallingSupported` (`public/scripts/tool-calling.js:614-685`) checks, in order:

1. Is the CC API active, and is the user toggle `function_calling` on?
2. Is there a hardcoded model exception (gpt-6-astra: Responses API only)?
3. Is the prompt post-processing mode one that preserves tool calls?
4. **Does the provider's model-list entry say so?** OpenRouter checks `supported_parameters` for `tools`; Mistral `capabilities.function_calling`; Fireworks `supports_tools`; Chutes `supported_features`; ElectronHub `metadata.function_call`; Workers AI a property; Pollinations `tools`; AI/ML API `features`.
5. Otherwise, is the source in the static allowlist?

`canPerformToolCalls` also excludes the impersonate, quiet and continue generation types (`tool-calling.js:694-700`). Tool recursion depth is a user setting (`tool_call_recurse_limit`, default 5), copied into `ToolManager.RECURSE_LIMIT` (`openai.js:4399`, `7060`; enforced in `public/script.js:4495`).

Image inlining (`isImageInliningSupported`, `openai.js:6226-6340`) follows the same pattern:

- The user toggle `media_inlining` comes first.
- Metadata is used where available: OpenRouter `input_modalities`, Mistral `capabilities.vision`, Chutes, Pollinations, Moonshot, NanoGPT, Fireworks, Workers AI and AI/ML API.
- Otherwise ST checks a **hardcoded substring list** of model names (OpenAI, Claude, Gemini, Cohere, xAI and others).
- **Custom and CometAPI always return true**: ST trusts the user.

Video and audio use the same pattern with shorter lists (`openai.js:6366-6430`).

Reasoning display uses the same approach: `isHiddenReasoningModel` is a hardcoded prefix list (`reasoning.js:221-246`). Reasoning extraction is a switch on the source that reads each provider's response field (`reasoning.js:112-170`).

### 5.2 Streaming

`stream_openai` is a preset-bound toggle that defaults to false in code. The shipped `Default.json` sets it to true. It is overridden off for quiet generations, o1 and Workers AI JSON mode (`openai.js:781-784`). The server pipes the upstream SSE straight through (`chat-completions.js:2683-2686`). The non-streaming thinking budget cap (§2.5) is tied to this flag.

### 5.3 Web search

`enable_web_search` is one boolean, mapped per provider on the server:

- OpenRouter adds the `web` plugin (`chat-completions.js:198-206`).
- Claude prepends a built-in web-search tool, only on a regex-listed set of models (`chat-completions.js:256`, `322-328`).
- Gemini adds a `google_search` tool, but not alongside function declarations, and not on image, Gemma or LearnLM models (`chat-completions.js:596-601`).
- NanoGPT appends `:online` to the model ID (`chat-completions.js:2488-2490`).

The UI shows the toggle for 8 sources (`index.html:1990`).

### 5.4 Prompt caching and other server-side knobs

Claude caching is controlled only by `config.yaml`: system-prompt cache, cache at depth N, and 1h vs 5m TTL (`chat-completions.js:106-112`). It applies to the native Claude path and to Claude via OpenRouter (`chat-completions.js:2364-2372`). These are server-admin settings, not per-preset ones, so users cannot change them per model from the UI.

### 5.5 Timeouts

- Generation requests have **no fixed timeout**. They are aborted when the client socket closes (`chat-completions.js:241-245`, `2584-2588`). Mistral and Cohere explicitly pass `timeout: 0` (`chat-completions.js:937`, `1036`).
- The only hardcoded timeout found is 5 s on the OpenRouter model-cacheability probe (`chat-completions.js:147`).

This is consistent with the owner's rule: no hardcoded generation timeout. ST also has no user-configurable one.

---

## 6. Where ST follows the rule, and where it does not

| Aspect | Follows the rule | Hardcodes |
|---|---|---|
| Context size | User slider; maximum taken from provider metadata where available; unlock switch | OpenAI, Claude, Cohere, xAI, Perplexity, Z.AI, SiliconFlow, MiniMax and DeepSeek tables; provider fallbacks of 8k–128k; default value 4095 |
| Output size | User setting | Static maximum of 128000; never derived from or clamped to the model's output limit; default 300 |
| Thinking budget | Derived as a fraction of the user's output tokens | Floor 1024; caps of 21333, 24576 and 32768; quiet +1024 bump to `max_tokens` |
| Sampler ranges | Temperature maximum from Gemini metadata | Temperature maximum constants (1.0, 1.5, 2.0, 5.0); Cohere penalty range |
| Supported params | Custom include/exclude escape hatch | Per-source allowlists in HTML and JS (drifted); regex model deletions in client and server |
| Capabilities | Model-list metadata first; user toggles; custom source trusted | Fallback substring lists for vision, thinking, web search and hidden reasoning |
| Tokenizer | Per-family real tokenizers; estimate fallback | Name-based family guess; no CC user override; OpenAI image formula for all providers |
| Stop strings | User list | Per-provider counts (4, 5, 1) and Gemini's 16-character limit |
| Timeouts | No generation timeout; abort on disconnect | 5 s probe |
| Tool recursion | User setting (default 5) | |
| Retired model IDs | | Migration map rewrites retired model IDs in code |

---

## 7. Lessons for Odysseus-Theseus

These lessons are general. A separate document will map them onto Odysseus code.

### Adopt

1. **One declarative settings registry.** For each setting, keep one row with its key, default, type and range, a scope tag (`preset` | `connection` | `secret`/`sensitive` | `server`), and the providers and models it applies to. Drive persistence, UI rendering, export stripping and request building from that same row. ST's `settingsToUpdate` shows the payoff: the tag alone makes "export without connection" and "load preset without switching model" a few lines each.
2. **Separate the preset (how to generate) from the connection (where and what model), and make binding optional.** Keep secrets out of both, or warn loudly on export and import, as ST does with `sensitiveFields`.
3. **Make limits user settings with derived maximums.** Context size is a user value, bounded by a model capability. Clamp down on model change, but never raise silently. Provide an explicit "unlock" for enthusiasts. Apply the **same** treatment to **max output tokens**, which ST does not.
4. **Resolve capabilities in layers.** Use, in order: user toggle → provider-reported model metadata (`/models` context length, modalities, supported parameters, tools, reasoning efforts) → a user-editable override table → a conservative built-in fallback. Show "supported by current model" indicators next to controls instead of hiding them outright.
5. **Use one abstract reasoning-effort enum with per-provider adapters**, and derive numeric thinking budgets from the user's output allowance rather than fixed numbers. Keep each provider's floor and cap as capability data, not code constants.
6. **Assemble the prompt against a budget.** Reserve mandatory pieces first (system, control prompts, tool schemas, continuation), then fill history newest first, all-or-nothing for tool-call groups, then optional examples. Fail with a clear error when the mandatory pieces alone overflow. Keep a token count per block for the UI.
7. **Provide an escape hatch for unknown and custom backends:** user-supplied extra body fields, a body-key exclusion list and extra headers, applied last. This makes any hardcoded parameter rule recoverable without a code change. Unlike ST, which swallows YAML errors (`util.js:861-863`), report parse errors to the user.
8. **Choose prompt-shape post-processing per connection** (merge, strict alternation, single user message, tool-preserving variants), so that strict backends work without forking the prompt builder.
9. **Fire events around preset application and final prompt assembly**, and keep an awaitable "preset applied" promise for scripted switches.
10. **Migrate settings declaratively** (old key/value → new key/value) on load and on preset import.

### Avoid

1. **Hardcoded model-name → context tables in code.** Prefer provider metadata. When a table is unavoidable, store it as editable data with a version and a "last verified" note, and let users override any entry.
2. **Keeping support lists in two places** (the UI's `data-source` and the request builder's allowlists). Generate both from the one registry; ST's logit-bias/`aimlapi` drift shows what happens otherwise.
3. **Silently dropping or rewriting user settings.** Examples: removing samplers for certain models, raising `max_tokens` by 1024, flipping a prefill to the user role, swallowing YAML errors. If a parameter is not sent, show that in the UI or in a request preview.
4. **Guessing the tokenizer from the model name with no override.** Offer `auto | family | estimate`, and when the provider returns real `usage`, use it to calibrate future estimates.
5. **Provider-specific cost formulas as universal constants** (OpenAI image tiles for every provider, 3 priming tokens, fixed video and audio rates). Make them per-provider capability data.
6. **Sparse presets that leave unspecified keys untouched**, if reproducibility matters. Either write complete presets or document clearly that missing keys keep their current values. ST's `Default.json` does not reset newer keys.
7. **Small static defaults that ignore the model** (4095 context, 300 output). A better default is "derived from the model, capped by a user ceiling".
8. **Server-only knobs that users need per model** (Claude caching depth and TTL, adaptive thinking), especially when the code default and the shipped config default disagree (`chat-completions.js:112` vs `config.yaml:376`).

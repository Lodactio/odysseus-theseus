# SillyTavern API Connections: providers, connection flow, secrets and capability discovery

- **Source:** `SillyTavern/SillyTavern` at commit `82b64a45c34facbc98ff4b9f33c067d3ccab6a17` (local clone at `/home/claude/ref/SillyTavern`).
- **Date:** 2026-12-16.
- **Method:** read-only source review. Nothing was run, installed or changed in the SillyTavern clone. Each substantive claim cites `path:line` at that commit. The cited lines were read directly.
- **Licence:** SillyTavern is AGPL-3.0. This document describes designs in our own words and does not reproduce code. Identifiers such as function names, config keys and enum values appear only as references. Do not paste SillyTavern code into Odysseus-Theseus.
- **Scope:** the API Connections panel, provider enumerations, the Connect/status flow, connection profiles, secrets, backend dispatch for Chat Completion, Text Completion and KoboldAI, request shaping, streaming, errors, proxies, custom endpoints, extra headers, SSRF filtering, capability discovery (models, context, vision, tools, reasoning, tokenizer) and timeouts.
- **Audience:** Odysseus-Theseus planning. The goal is interchangeable models and harnesses (see `docs/theseus/EXECUTION_PLAN.md`). A separate document maps these lessons to Odysseus code. This one stays general.

---

## Executive summary

SillyTavern (ST) connects one UI to about 40 LLM backends. They fall under five "main APIs". The largest is **Chat Completion**, with 26 sources. Next is **Text Completion**, with 15 backend types. Then come **NovelAI**, **AI Horde** and legacy **KoboldAI Classic**. A Node/Express server sits between the browser and every provider. API keys stay on the server, and every request goes through it.

What works well:

1. **Keys stay on the server, and each provider can hold several named keys.** A profile or request can pick a key by ID. The browser only sees masked values unless the operator opts in with `allowKeysExposure`.
2. **A capability sets a ceiling, and the user picks a value under it.** When a provider reports a context length, ST uses it as the slider maximum and clamps the user's value to it. An "Unlocked" toggle raises the ceiling to 2M tokens for people who know better.
3. **Opt-in derivation from local servers.** For llama.cpp and KoboldCpp, ST can read `n_ctx` and the chat template from `/props`. It then sets the context size and picks instruct/context templates automatically. Each derivation has its own toggle.
4. **Connection profiles save an existing UI state without a second schema.** A profile stores API, model, preset, proxy, secret ID and templates. Each field can be excluded. Extensions can send requests through a profile without changing the active UI connection.
5. **Operator-level network controls.** These are a global outbound proxy, an SSRF filter that blocks private IP ranges, and per-host header overrides. All of them live in `config.yaml` and can be overridden by environment variables.

Anti-patterns that matter for Odysseus's rule against hardcoded limits:

1. **Large hardcoded context tables and model-name regex.** OpenAI, Claude and Gemini context limits, vision lists, tokenizer choice, reasoning support and sampling restrictions all come from regex or substring matches on model IDs. Each provider uses a different fallback default (8k, 32k, 128k, 200k). These tables break every time a vendor ships a model.
2. **Each provider's metadata is read with its own code.** At least six different field names carry context length (`context_length`, `inputTokenLimit`, `max_context_length`, `context_window`, `tokens`, `info.contextLength`). There is no shared capability schema, so each one is read by a separate function.
3. **Provider dispatch is long if/else chains, repeated per endpoint.** The same chain over sources appears in the status handler, the generate handler, the multimodal-model routes, the frontend model setter, the context-limit setter, the stream parser and the model-name getter. Adding a provider touches about ten places in four files.
4. **Translation is split between tiers.** The backend forwards each provider's native SSE stream unchanged. The browser then parses it per source. Non-streaming replies, by contrast, are sometimes wrapped into OpenAI shape on the server.
5. **There are almost no configurable timeouts for generation.** LLM fetches have no timeout (`timeout: 0`), and cancellation happens only when the client socket closes. A few short internal timeouts are hardcoded: a 5 s metadata probe, and a Kobold retry loop of 50 × 2.5 s.

---

## 1. The API Connections panel

### 1.1 Main API selector and per-API blocks

- The top-level `<select id="main_api">` offers `textgenerationwebui` (Text Completion), `openai` (Chat Completion), `novel`, `koboldhorde` and `kobold` (`public/index.html:2290-2296`). The internal key `openai` covers every chat-completion provider, not just OpenAI. This is a historical naming leak.
- `changeMainAPI` (`public/script.js:7756`) holds a fixed map from each main API to six DOM blocks: streaming toggle, settings, connector, presets, sampler ranges and the context/response length blocks (`public/script.js:7759-7806`). It hides every other block, shows the selected one and resets online status to `no_connection` (`public/script.js:7811-7862`). Horde starts polling right away (`public/script.js:7864-7866`).
- In Chat Completion mode the common generation-settings block is hidden, because CC has its own sliders (`public/script.js:7851-7858`).

### 1.2 Chat Completion sources

- The frontend enum `chat_completion_sources` has 26 entries: openai, claude, openrouter, ai21, makersuite (Google AI Studio), vertexai, mistralai, custom, cohere, perplexity, groq, electronhub, chutes, nanogpt, deepseek, aimlapi, xai, pollinations, moonshot, fireworks, cometapi, azure_openai, zai, siliconflow, workers_ai and minimax (`public/scripts/openai.js:177-204`).
- The server has its own copy, `CHAT_COMPLETION_SOURCES` (`src/constants.js:187-214`). It is maintained by hand. The text-gen copy even has a TODO admitting the duplication (`src/constants.js:221`).
- `#chat_completion_source` is a grouped select (`public/index.html:2922`). When it changes, ST cancels any in-flight status check, clears the model list, toggles the forms, saves, reconnects, re-tokenises and fires `CHATCOMPLETION_SOURCE_CHANGED` (`public/scripts/openai.js:6967-6977`).
- **How the UI switches per source.** Elements carry `data-source="a,b,c"` and optionally `data-source-mode="except"`. `toggleChatCompletionForms` shows or hides them by matching the current source (`public/scripts/openai.js:6162-6167`). Before that it triggers `change` on the source's own model select through a long if/else chain (`public/scripts/openai.js:6100-6160`). The HTML has 71 `data-source=` attributes. The declarative attribute is a cheap and readable way to switch the UI. The imperative chain next to it is not.

### 1.3 Text Completion types

- `textgen_types` lists ooba, mancer, vllm, aphrodite, tabby, koboldcpp, togetherai, llamacpp, ollama, infermaticai, dreamgen, openrouter, featherless, huggingface and generic (`public/scripts/textgen-settings.js:31-47`). The server mirror is `src/constants.js:222-238`.
- The UI switches the same way, using `data-tg-type` and `data-tg-type-mode="except"` (`public/scripts/textgen-settings.js:1159-1177`). The HTML has 68 of these attributes.
- **A server URL is stored per type** in `server_urls[type]` (`public/scripts/textgen-settings.js:224`, `:560-568`). `getTextGenServer` returns fixed URLs for hosted types and the user's URL for self-hosted ones (`public/scripts/textgen-settings.js:351-369`). Switching from llama.cpp to Ollama therefore does not lose either URL. This is a good pattern.

### 1.4 How the selected model is stored per source

- Chat Completion keeps **one model field per source** in `oai_settings`: `openai_model`, `claude_model`, `openrouter_model`, `google_model`, `custom_model` and so on. Each is bound to its own select element (`public/scripts/openai.js:318-359`, `:407`). Defaults are hardcoded model IDs (`public/scripts/openai.js:440-473`).
- `getChatCompletionModel` maps the current source to its field through a 26-arm switch (`public/scripts/openai.js:1722-1775`).
- `onModelChange` has one `if` block per select, and many of them add small fixes. Claude IDs containing `-v` are rewritten. Empty or `claude-2` falls back to the default. Old AI21 `j2-` IDs are replaced (`public/scripts/openai.js:5479-5514`).
- Text Completion does the same with `<type>_model` fields (`public/scripts/textgen-settings.js:209-233`).
- Keeping a model per source is good UX, because switching providers and back restores your choice. Implementing it as N hand-written fields instead of a map keyed by source makes the switch statements unavoidable.

### 1.5 Connect and status-check flow

- Each main API has a Connect button (`#api_button`, `#api_button_textgenerationwebui`, `#api_button_openai`; `public/index.html:2376`, `:2908`, `:4069`).
- Status checks share one `AbortController`, `abortStatusCheck` (`public/script.js:461`). `cancelStatusCheck` replaces it (`public/script.js:806-809`). `startStatusLoading` and `resultCheckStatus` disable the buttons and update the indicator (`public/script.js:850-860`). `setOnlineStatus` emits `ONLINE_STATUS_CHANGED` (`public/script.js:7151-7157`).
- `online_status` holds a string. It is either `no_connection` or a human-readable value: the model name, "Valid" or "Status check bypassed" (`public/script.js:601`). The status doubles as the model name for text-gen backends (`public/script.js:7054-7063`). This overloading is fragile.
- **The Chat Completion status check** is `getStatusOpen` (`public/scripts/openai.js:4459`):
  - Six sources skip validation entirely: Claude, AI21, Vertex, Perplexity, ZAI and MiniMax. For them ST shows "Key saved; press Test Message to verify" (`public/scripts/openai.js:4460-4473`). These are sources with no cheap model-list endpoint, or none that ST uses.
  - Custom and Azure URLs are checked as URLs first (`public/scripts/openai.js:4475-4485`).
  - If a reverse proxy is set for a proxy-capable source, `validateReverseProxy` asks for confirmation. The answer is remembered per URL hash in account storage (`public/scripts/openai.js:4493-4506`, `:537-562`).
  - The check POSTs to `/api/backends/chat-completions/status` with source-specific extras: custom URL and headers, Azure deployment, SiliconFlow and MiniMax endpoint variants, the Workers AI account ID (`public/scripts/openai.js:4488-4532`).
  - `bypass_status_check` exists for OpenAI and always applies for Custom (`public/scripts/openai.js:4536-4539`).
  - The model list that comes back is stored with `saveModelList` (`public/scripts/openai.js:4555`, `:2025`). That function fills the select for each source differently.
- **"Test Message"** sends a real one-word chat request in quiet mode (`public/scripts/openai.js:6172-6186`). This is the only check available for sources that skip validation.
- **The Text Completion status check** is `getStatusTextgen` (`public/scripts/textgen-settings.js:659`). It POSTs `api_server` and `api_type` to the backend status route. The per-type branches each call their own model loader and choose which string becomes `online_status` (`public/scripts/textgen-settings.js:690-728`). A bypass toggle exists for Generic and Ooba (`public/scripts/textgen-settings.js:673-676`).
- **The Kobold Classic status check** is `getStatusKobold` (`public/scripts/kai-settings.js:406`). It sets feature flags from the KoboldAI United and KoboldCpp version strings (`public/scripts/kai-settings.js:439`). This is capability detection by version string.
- **Auto-connect** is a power-user toggle (`public/scripts/power-user.js:334`). `RA_autoconnect` clicks the right Connect button on load when the needed URL or key exists (`public/scripts/RossAscends-mods.js:353-370`).

### 1.6 Connection profiles (connection-manager extension)

- A profile is a **snapshot of slash-command values**, not a separate schema. Chat Completion profiles capture `api, preset, api-url, model, proxy, stop-strings, start-reply-with, reasoning-template, prompt-post-processing, secret-id, regex-preset` (`public/scripts/extensions/connection-manager/index.js:37-51`). Text Completion profiles add sysprompt, instruct, context and tokenizer (`:53-69`).
- **Create/read** runs each command's getter and stores the result (`readProfileFromCommands`, `:215-256`). **Apply** runs each command's setter in order. A spinner makes the run abortable, and the run stops if another profile is applied (`applyConnectionProfile`, `:392-425`). `api` appears twice in the list because applying a preset can override the API (`:40-42`).
- Users can **exclude** fields so a profile only overrides some of the state (`:265-290`, `:310-315`, `:856-862`). Lookup by name falls back to fuzzy matching with Fuse (`:189-207`).
- **Keys are referenced, never stored.** A profile holds `secret-id`, which points into the server-side key store (`:49`, and `getSecretLabelById` import at `:17`).
- **Out-of-band requests.** `ConnectionManagerRequestService.sendRequest` lets an extension generate through any profile without switching the user's active connection. It builds a Chat Completion or Text Completion request straight from the profile fields (`public/scripts/extensions/shared.js:423-489`). Only `openai` and `textgenerationwebui` are supported (`:402-407`). This is the closest thing in ST to an interchangeable model handle.
- **A wart:** the profile's single `api-url` field is reused as custom URL, Vertex region, ZAI endpoint, SiliconFlow endpoint, MiniMax endpoint and Pollinations endpoint (`public/scripts/extensions/shared.js:448-454`). One string field carries six meanings, depending on the source.

---

## 2. Secrets handling (design only)

### 2.1 Storage model (`src/endpoints/secrets.js`)

- Each user has a `secrets.json` in their data root (`src/endpoints/secrets.js:8`, `:119`). It is plaintext JSON written atomically (`:127-151`). There is no encryption at rest.
- `SECRET_KEYS` gives one well-known name per provider or service (`src/endpoints/secrets.js:9`). Each key maps to an **array** of entries with `id` (UUID), `value`, `label` and `active` (`:79-88`, `:204-221`).
- **Multiple keys per source:**
  - Writing a new value adds an entry, makes it active and deactivates the others (`:204-222`).
  - `readSecret(key, id)` returns the entry with that ID, or the active one when no ID is given (`:268-280`). This is how a profile's `secret-id` or a request's `secret_id` selects a key.
  - Deleting the active entry promotes the first remaining entry (`:230-256`, especially `:249-251`).
  - `rotateSecret` only switches the active flag to a given ID (`:289-312`). It is **manual selection, not automatic rotation**. Nothing in the generate path retries with another key after a 401 or 429.
  - Entries can be renamed (`:320-336`).
  - Old flat `{key: value}` files are migrated on startup (`:381-420`, `:498`).

### 2.2 Masked reads and exposure

- `getSecretState` returns, for every key, a list of `{id, value: masked, label, active}` (`src/endpoints/secrets.js:343-366`). Masking shows only the last 3 characters of values longer than 10. Shorter values become all asterisks (`:181-195`).
- `allowKeysExposure` is read from config once at module load (`src/endpoints/secrets.js:108`). It defaults to false (`default/config.yaml:275`). When it is false:
  - `/view` (full dump) returns 403 (`:540-545`).
  - `/find` (one raw value) returns 403, except for a small allow-list of non-secret URLs such as LibreTranslate and Lingva (`:101-106`, `:560-570`).
  - Masking is off when exposure is on (`:183-185`).
- `/settings` tells the client whether exposure is allowed, so the UI can hide its "view keys" button (`:642-643`; client `canViewSecrets`, `public/scripts/secrets.js:289`).

### 2.3 Frontend (`public/scripts/secrets.js`)

- `INPUT_MAP` binds each secret key to its password input (`public/scripts/secrets.js:149`). `updateSecretDisplay` writes "key saved (label)" into the placeholder instead of the value (`:258-266`).
- `resolveSecretKey` works out which secret applies to the current main API, source and type. Vertex has a special case for express vs service-account auth (`public/scripts/secrets.js:200-237`). It maps by matching enum *names* between `chat_completion_sources`/`textgen_types` and `SECRET_KEYS`, which is a naming convention used as a join.
- A key manager dialog lists, rotates, renames and deletes entries per key (`:659-750`). Typing an existing entry's ID into a key input switches to that entry (`:1147-1165`).
- **OpenRouter OAuth (PKCE):** the browser creates a verifier and redirects to OpenRouter. On return it exchanges the code for a key *directly from the browser* and then writes the key through `/api/secrets/write` (`public/scripts/secrets.js:523-600`).
- **Reverse-proxy passwords are not in the secret store.** Proxy presets (`name`, `url`, `password`) live in client settings and are saved with the rest of the settings (`public/scripts/openai.js:522-529`, `:6487-6495`; `public/script.js:8092`). They are sent with each request as `proxy_password` (`public/scripts/openai.js:4489`).

---

## 3. Backend dispatch

### 3.1 Routes

The routers are mounted at `/api/secrets`, `/api/backends/text-completions`, `/api/backends/kobold` and `/api/backends/chat-completions` (`src/server-startup.js:154`, `:176-180`). Each backend router exposes `/status` and `/generate`. Chat Completion adds `/bias`, `/process` and `/multimodal-models/*` (`src/endpoints/backends/chat-completions.js:1778`, `:2158`, `:2242`, `:2979`, `:2977`). Provider-specific side features live in `src/endpoints/openai.js`, `anthropic.js`, `google.js`, `openrouter.js` and others: captioning, TTS, image and video generation, transcription and embeddings model lists (see the route list in `src/endpoints/openai.js:16-880`, `src/endpoints/openrouter.js:10-138`).

### 3.2 Chat Completion `/generate`: one request, N providers

1. **Common pre-processing.** ST optionally post-processes the prompt (merge, semi-strict or strict role rules) and flattens any JSON schema for the target source (`src/endpoints/backends/chat-completions.js:2246-2257`).
2. **First dispatch: dedicated handlers.** A `switch` sends 13 sources to their own `send<Provider>Request` functions. These are Claude, AI21, MakerSuite, Vertex (same handler as MakerSuite), Mistral, Cohere, DeepSeek, AIMLAPI, xAI, Chutes, MiniMax, ElectronHub and Azure (`:2259-2273`; function list `:230-1687`). Each one converts the prompt (`convertClaudeMessages`, `convertGooglePrompt` and so on, imported at `:38-57`), builds headers, handles abort and forwards the response.
3. **Second dispatch: the OpenAI-compatible tail.** The remaining sources (OpenAI, OpenRouter, Custom, Perplexity, Groq, Fireworks, NanoGPT, Pollinations, Moonshot, CometAPI, ZAI, SiliconFlow and Workers AI) go through an if/else chain. Each branch sets `apiUrl`, `apiKey`, `headers` and `bodyParams` (`:2281-2597`). A shared tail then:
   - adds OpenAI `reasoning_effort` only for models on a hardcoded list (`:2600-2607`), and `verbosity` only for models matching a regex (`:2609-2613`);
   - rejects requests that have no key, unless there is a reverse proxy or the source is Custom (`:2615-2618`);
   - chooses `/completions` vs `/chat/completions` using a hardcoded `TEXT_COMPLETION_MODELS` list or a string prompt (`:2279`, `:2625-2628`);
   - merges the common OpenAI fields with the per-source `bodyParams` (`:2652-2669`);
   - for Custom, removes keys the user listed in "exclude body" YAML (`:2671-2673`);
   - sends a Bearer-auth POST (`:2676-2689`).
4. **Per-source request shaping** relies heavily on model-ID regex. Examples:
   - OpenRouter: `^anthropic/claude` enables cache control and `google/gemini` adds safety settings (`:2367-2393`).
   - NanoGPT: a Claude-name regex enables cache control (`:2505-2511`).
   - Claude: about ten regexes over model IDs decide thinking support, web search, sampling limits, verbosity, whether prefill is allowed and adaptive thinking (`:251-259`).
   - Google: similar regexes for thinking config, no-sampling models and image size (`:496`, `:526-529`).
   - The file has 19 such `.test(model)` checks in total.

### 3.3 Custom OpenAI-compatible endpoint

- The user supplies `custom_url`, an optional key (a secret, not required), a model ID, and three YAML text areas: **include body**, **exclude body** and **include headers** (`public/scripts/openai.js:6201-6218`; server use at `src/endpoints/backends/chat-completions.js:2394-2421`, `:2409-2410`, `:2671-2673`). Headers go through `substituteParams`, so macros work in them (`public/scripts/openai.js:4511`).
- The model list comes from `GET {custom_url}/models` with the same headers (`src/endpoints/backends/chat-completions.js:1800-1804`, `:2072-2085`).
- The context slider is always unlocked to 2M for Custom (`public/scripts/openai.js:5832-5836`). Vision is assumed supported (`public/scripts/openai.js:6322-6323`).
- The include/exclude YAML is a strong escape hatch for enthusiasts, because it reaches any OpenAI-compatible server without code changes. The cost is that ST knows nothing about the model's limits.

### 3.4 Reverse proxy URL and password

- For proxy-capable sources (OpenAI, Claude, Mistral, MakerSuite/Vertex, DeepSeek, xAI, ZAI and Moonshot), a `reverse_proxy` value replaces the base URL. `proxy_password` then replaces the stored key (`src/endpoints/backends/chat-completions.js:1788-1789`, `:2282-2283`, `:231-232`, `:2532-2533`, `:2553-2554`).
- OpenRouter and several others ignore the reverse proxy and always use a fixed URL (`:1791-1795`, `:2302`).

### 3.5 Text Completion `/generate`

- `localhost` is rewritten to `127.0.0.1` (`src/endpoints/backends/text-completions.js:276-278`; same in Kobold at `src/endpoints/backends/kobold.js:14-16`, `:146-148`).
- The URL path is picked per type (`src/endpoints/backends/text-completions.js:297-321`):
  - most types use `/v1/completions`;
  - llama.cpp uses its native `/completion`;
  - Ollama uses `/api/generate`;
  - text-mode OpenRouter uses `/v1/chat/completions`;
  - DreamGen and Mancer use vendor prefixes.
- **The body is forwarded mostly as-is.** The whole incoming request body is serialised (`:326-332`). For TogetherAI, InfermaticAI, Featherless, Generic, OpenRouter and vLLM, ST first filters it through per-type key allow-lists (`:336-383`; lists in `src/constants.js:240-410`). Ooba, Tabby, KoboldCpp, Aphrodite and llama.cpp receive every field the frontend sent, including ST-internal ones such as `api_server` and `api_type`. The design relies on those servers ignoring unknown keys.
- Generic is cut to OpenAI keys and at most 4 stop strings. The cap reflects OpenAI's own limit and is hardcoded (`:355-359`).
- Ollama gets a rebuilt body: `raw: true`, sampler `options` filtered by `OLLAMA_KEYS`, and `keep_alive`/`num_batch` taken from config (`:385-399`).
- **Abort:** when the client socket closes, ST aborts the fetch. For KoboldCpp it also POSTs `/api/extra/abort`, so the GPU stops working (`:282-289`, `:80-97`). The Kobold Classic route does the same, gated by `can_abort` (`src/endpoints/backends/kobold.js:19-37`).
- **Extra routes:** Ollama model pull, llama.cpp `/props` and `/slots` (save, restore and erase KV cache), and Tabby model download. The Tabby download first checks that the key has admin permission (`src/endpoints/backends/text-completions.js:443-646`).

### 3.6 Streaming

- **Mostly a byte-for-byte pipe.** `forwardFetchResponse` copies status, pipes the upstream body to the Express response, and destroys the upstream when the client closes (`src/util.js:732-779`). It changes upstream 401 to 400, so a provider's 401 does not reset the browser's Basic-auth session (`src/util.js:736-743`). On a non-OK upstream it writes the raw error text and ends (`src/util.js:748-760`). The function is used 14 times in `chat-completions.js`.
- **One re-wrap:** Ollama's newline-delimited JSON is converted to OpenAI-style SSE `data:` frames with a final `[DONE]` (`src/endpoints/backends/text-completions.js:29-71`).
- **The frontend decodes each provider's native format.** The browser reads SSE through `EventSourceStream` (`public/scripts/sse-stream.js:10`, `:381`). `getStreamingReply` then extracts text and reasoning per source: Claude deltas, Gemini parts, Cohere, DeepSeek, xAI, OpenRouter, a large OpenAI-compatible group, Mistral and others (`public/scripts/openai.js:3222-3300`). Tool calls are parsed from each chunk (`public/scripts/openai.js:3184`).
- The result is that the backend is *not* a protocol adapter for streams, while non-streaming Claude and Google replies *are* rewrapped into an OpenAI `choices[0].message.content` shape on the server (`src/endpoints/backends/chat-completions.js:437-439`, `:783`). The normalisation boundary differs by mode.

### 3.7 Error normalisation

There is no single error contract. The shapes seen are:

- **CC OpenAI-compatible tail:** `{ error: { message }, quota_error }`. The message is the upstream `statusText`. `quota_error` is set when the response is 429 with `insufficient_quota` (`src/endpoints/backends/chat-completions.js:2700-2714`). An exception becomes HTTP 502 `{ error: { message, ...error } }`, with special wording for `ECONNREFUSED` (`:2716-2726`).
- **Dedicated handlers:** often just HTTP 500 `{ error: true }`. The upstream detail appears only in the server log (Claude: `:425-430`, `:440-445`).
- **Text Completion:** HTTP 200 with `{ error: true, status, response: text }` (`src/endpoints/backends/text-completions.js:422-439`).
- **Kobold:** HTTP 400 `{ error: { message } }` with the upstream `detail.msg` extracted (`src/endpoints/backends/kobold.js:104-116`).
- **Status routes:** these vary from `sendStatus(400)` to a 200 response with `{ error: true, data: { data: [] } }` (`src/endpoints/backends/chat-completions.js:2134-2137`; `text-completions.js:156-159`).
- The frontend copes with `checkQuotaError`, `checkModerationError` and `getChatCompletionErrorMessage` (`public/scripts/openai.js:1656-1668`, `:3193-3201`), and with `tryParseStreamingError` on each stream chunk (`:3157`, `:3175`).

### 3.8 Additional headers, request overrides, outbound proxy, SSRF filter

- **`src/additional-headers.js`** has one small getter per text-gen type. Each reads that type's secret and returns the right auth header shape: Bearer, `X-API-KEY`, `x-api-key`, or both (`src/additional-headers.js:11-196`). `setAdditionalHeadersByType` maps type to getter (`:230-262`). The getters differ only in header names, so a declarative table would do the same job.
- **`requestOverrides`** in config is a list of `{hosts, headers}`. Headers are merged for any outbound request whose `host:port` matches (`src/additional-headers.js:202-211`, `:247-259`; documented in `default/config.yaml:283-294`). The config says this covers KoboldAI and Text Completion only. Chat Completion uses its own Custom-header YAML instead.
- **`src/request-proxy.js`**, when enabled, sets `all_proxy`/`no_proxy`. It then replaces Node's global HTTP and HTTPS agents with a `ProxyAgent` that supports http, https, socks and pac (`src/request-proxy.js:19-62`; config `default/config.yaml:97-106`). It warns that it conflicts with the private-request filter (`:28-31`).
- **`src/private-request-filter.js`** is an SSRF guard. A custom agent resolves DNS and refuses to connect to loopback, RFC1918, link-local or IPv6 ULA addresses unless they are allow-listed in CIDR form. Unresolvable hosts are refused unless the operator allows them (`src/private-request-filter.js:15-32`, `:109-205`). It is installed as the global agent when enabled (`:240-262`; wired at `src/server-main.js:340-351`). It is off by default, and ST warns if `listen` is on without it (`:244-248`; `default/config.yaml:157-172`).
- There is a separate always-strict agent for untrusted fetches such as web search page visits (`src/private-request-filter.js:218-228`; used at `src/endpoints/search.js:440`).
- Because the filter applies globally, it also blocks a user's *own* LAN llama.cpp server unless that range is whitelisted. This is the right default for a multi-user server and an annoyance on a single-user desktop.

---

## 4. Capability discovery

### 4.1 Model lists

- **Chat Completion `/status`** is one large if/else over sources. Each branch sets URL, key, headers and query parameters. A shared tail then GETs `{apiUrl}/models` with Bearer auth (`src/endpoints/backends/chat-completions.js:1778-2085`). Several sources use bespoke fetches instead:
  - **Google AI Studio:** paginated `models` with `pageSize=1000`, a loop guard against repeated page tokens, and a filter to `generateContent`-capable models (`src/endpoints/backends/google-models.js:3`, `:36-98`). This is the most careful fetcher in the codebase.
  - **Fireworks:** the account models API, filtered to serverless non-embedding models and mapped to `context_length`, `supports_tools` and `supports_image_input`. A hardcoded table adds "fast router" variants (`src/endpoints/backends/chat-completions.js:1852-1907`, `:1881-1895`).
  - **Azure:** a `/openai/models` sanity check, then a **5-token paid probe completion** to learn the deployed model's real ID (`:1934-2017`, `:1977-1982`).
  - **Workers AI:** the Cloudflare model search API, filtered to text generation (`:2019-2061`).
  - **NanoGPT:** `?detailed=true` (`:1817-1822`). **SiliconFlow:** a type filter (`:2012-2018`).
- Response shapes are reconciled in place. Pollinations and Cohere arrays become `{data:[{id}]}`, and Chutes pricing gets mapped (`:2093-2116`). The Cohere remap runs *after* `statusResponse.send(data)` (`:2110-2114`), so it reaches only the log. The OpenRouter "tokens per dollar / context_length" computation is log-only as well (`:2117-2127`). Both show that ad-hoc reshaping drifts out of sync with the code that uses it.
- **Text Completion `/status`** uses the paths `/v1/models`, `/v1/model/list` (Tabby), `/api/tags` (Ollama), `/api/models?&info` (Together), `/info` (HuggingFace TGI) and vendor-prefixed paths (`src/endpoints/backends/text-completions.js:121-151`). It then:
  - sniffs LM Studio from the `x-powered-by: Express` header so it can skip an Ooba-only call (`:154`, `:188`);
  - for Ooba, reads `/v1/internal/model/info` for the loaded model and advertises tokenisation support through a custom response header, `x-supports-tokenization` (`:188-202`). The frontend stores that header as a session flag (`public/scripts/textgen-settings.js:740-741`);
  - for Tabby, reads `/v1/model`. A 400 there means "no model loaded" (`src/endpoints/backends/text-completions.js:203-221`);
  - otherwise takes the first listed model ID as the "result" (`:183-185`).
- **Kobold Classic `/status`** fires three probes in parallel (`/v1/info/version`, `/extra/version`, `/v1/model`), each with a safe fallback value (`src/endpoints/backends/kobold.js:158-180`).
- **Horde:** worker and model lists come from `/api/horde/text-workers` and `/text-models` (`src/endpoints/horde.js:58`, `:96`).
- **NovelAI:** the status route returns the subscription. The frontend reads the tier from it (`src/endpoints/novelai.js:133-153`).

### 4.2 Context size

**How the ceiling and the user value interact.** ST keeps two numbers:

- the user's chosen context, `openai_max_context` or `max_context`;
- the slider's `max` attribute.

On every model change ST recomputes the ceiling and sets the user value to the smaller of the two (for example `public/scripts/openai.js:5696-5701`, `:5729-5742`). The "Unlocked" checkbox raises the ceiling to `unlocked_max`, which is 2,000,000 (`public/scripts/openai.js:139`, `:315`, `:488`; text-gen `public/index.html:294-299`). This matches the Odysseus rule: the limit is a user setting, bounded by what is known about the model, with an override for enthusiasts.

**Where the ceiling comes from, best to worst:**

1. **Provider metadata (derived).**
   - OpenRouter: `context_length` (`public/scripts/openai.js:5704-5716`).
   - Google: `inputTokenLimit` (`:5136-5140`). Google also supplies `maxTemperature` for the temperature ceiling (`:5168-5175`).
   - Mistral: `max_context_length` (`:5195-5199`).
   - Groq: `context_window` (`:5217-5222`).
   - Fireworks: `context_length` or `context_window` (`:5398-5407`).
   - Chutes: `context_length` (`:5421-5426`).
   - ElectronHub: `tokens` (`:5441-5446`).
   - NanoGPT: `context_length` (`:5461-5466`).
   - AIMLAPI: `info.contextLength` or `context_length` (`:5934-5940`).
   - Text-mode OpenRouter, Together, Infermatic and Featherless push `context_length` straight into the user's context setting when a model is selected (`public/scripts/textgen-models.js:995-1001`, `:1035-1049`, `:1083-1090`). Mancer uses `limits.context` (`:1026-1033`).
2. **Live server state (derived, opt-in).** For llama.cpp and KoboldCpp, when `context_size_derived` is on, ST calls `/props` and sets the user's context to `default_generation_settings.n_ctx`. It shows a toast with old ⇒ new (`public/scripts/textgen-settings.js:745-781`; server `src/endpoints/backends/text-completions.js:234-270`). The same call returns `chat_template`, which is hashed and used to derive instruct/context templates, or a user-saved mapping for that hash (`public/scripts/textgen-settings.js:766-791`; hashing `src/endpoints/backends/text-completions.js:256-261`). The toggles are `context_derived`, `context_size_derived` and `instruct_derived` (`public/scripts/power-user.js:260-261`).
3. **Pooled-worker minimum (derived, opt-in).** For Horde, with `auto_adjust_context_length` and `auto_adjust_response_length` on, ST takes the smallest `max_context_length` and `max_length` across eligible workers for the selected models (`public/scripts/horde.js:147-184`).
4. **Hardcoded regex tables (fallback or primary).**
   - OpenAI: a regex list from `^gpt-6-astra` down to `gpt-3`, with a 128k default (`public/scripts/openai.js:5088-5121`).
   - Gemini, when metadata is missing: a list for image models and Gemma variants, with a 128k default (`:5142-5161`).
   - Claude: there is no metadata path, only two regexes choosing between 1M and 200k (`:5730-5739`).
   - Groq has a fallback table (`:5224+`). Mistral defaults to 32k, Fireworks 32k, Chutes 8k, ElectronHub and NanoGPT 128k (`:5202`, `:5409`, `:5428`, `:5448`, `:5468`).
   - NovelAI caps by model-name substrings and subscription tier: Kayra tier 1 at 4096, tiers 2 and 3 at 8192, and response tokens 150/150/250 (`public/script.js:5929-5952`; `public/scripts/nai-settings.js:92-116`).
   - The size constants are listed at `public/scripts/openai.js:126-139`.
5. **No ceiling at all.** Custom is always unlocked (`public/scripts/openai.js:5832-5836`). vLLM's `/v1/models` reports `max_model_len`, but ST only displays it in some model cards (`public/scripts/openai.js:1903`) and does **not** apply it on vLLM model select (`public/scripts/textgen-models.js:1092-1096`). Ollama, Tabby and Generic likewise set no context from the server (`:1058-1081`).

**Defaults:**

- Chat Completion starts at a 4,095-token context and 300 response tokens (`public/scripts/openai.js:422-423`).
- Text-gen starts at a 2,048 context and 80 response tokens (`public/script.js:616-617`). Its slider HTML caps at 8,192 until unlocked (`public/index.html:290-292`).
- These are small, safe defaults. They are not derived.

**The output-token ceiling is never discovered.** Google's model records carry `outputTokenLimit`, and OpenRouter has similar fields, but ST never reads them. The response length is a free user setting (`public/scripts/openai.js:362`, `:423`). It only interacts with the context through the prompt budget, `setTokenBudget(max_context, max_tokens)` (`public/scripts/openai.js:1567`). Claude thinking has hardcoded fixes: a 1,024-token minimum, and the response length is raised when it is too small (`src/endpoints/backends/chat-completions.js:368-376`). The thinking budget is a *fraction* of max_tokens (10/25/50/95 %), with a 1,024 floor and a 21,333 non-streaming cap (`src/prompt-converters.js:1124-1170`).

### 4.3 Vision, video, audio, tools and reasoning

- **Vision (`isImageInliningSupported`, `public/scripts/openai.js:6226`):**
  - It starts from a user toggle, `media_inlining`.
  - For OpenAI, Claude, Google, Vertex, Cohere, xAI, ZAI, SiliconFlow and DeepSeek it does substring matching against a hardcoded `visionSupportedModels` list (`:6236-6295`). The OpenAI branch also has its own exclusion substrings (`:6303-6310`).
  - For OpenRouter (`architecture.input_modalities`), Mistral (`capabilities.vision`), AIMLAPI (`features`), Chutes, ElectronHub, Pollinations, Moonshot, NanoGPT, Workers AI (`properties[]`) and Fireworks (`supports_image_input`) it reads metadata, with a different field path for each (`:6320-6352`).
  - Custom and CometAPI return true unconditionally.
- **Video and audio** follow the same split: short hardcoded lists plus OpenRouter `input_modalities` (`public/scripts/openai.js:6366-6420`).
- **Server-side multimodal lists.** These routes refetch each provider's model list to find image-capable models (`src/endpoints/backends/chat-completions.js:2731-2977`). The xAI route queries `/language-models` because `/models` has no modality data. It then **force-adds `grok-4-0709`** because the metadata is wrong (`:2885-2909`). In other words, the derived data gets patched with a hardcoded exception.
- **Tool calling (`ToolManager.isToolCallingSupported`, `public/scripts/tool-calling.js:614`):**
  - It requires a user toggle, `function_calling`.
  - It is blocked for `^gpt-6-astra` by regex (`:622-626`) and for prompt post-processing modes that strip tool history (`:628-633`).
  - If the selected model is in the fetched list, it reads per-source fields: Pollinations `tools`, Fireworks `supports_tools`, OpenRouter `supported_parameters` includes `tools`, Mistral `capabilities.function_calling`, AIMLAPI `features`, Chutes `supported_features`, ElectronHub `metadata.function_call`, Workers AI `properties` (`:635-655`).
  - Otherwise it falls back to a whitelist of *sources* (`:657+`).
- **Reasoning:**
  - OpenAI `reasoning_effort` is sent only for model IDs on a hardcoded server list, with fixed per-model overrides (`src/endpoints/backends/chat-completions.js:2600-2603`; lists in `src/constants.js:459-505`).
  - Claude and Gemini thinking support is regex-gated (`:255`, `:526`).
  - Model cards for some providers show a reasoning or tools icon from `supported_features` (`public/scripts/openai.js:1903-1906`).
  - The `max_tokens` → `max_completion_tokens` switch is a model-prefix regex on o1/o3/o4 (`public/scripts/openai.js:3050-3054`).
- **Feature flags reach the UI as `data-cc-toggle` attributes.** `updateFeatureSupportFlags` writes `data-cc-toggle` on a few elements, so CSS and JS can show or hide controls (`public/scripts/openai.js:6741-6755`). This one-place mapping is a good idea, but it covers only four capabilities.

### 4.4 Tokenizer choice

- **Server (`getTokenizerModel`, `src/endpoints/tokenizers.js:440-527`):** a cascade of `includes()` checks on the model ID (gpt-5→o1, gpt-4o, claude, llama3, mistral, yi, deepseek, gemma/gemini, jamba, qwen2, command-r/a, nemo), ending in a `gpt-3.5-turbo` default. Checks such as `includes('yi')` and `includes('nemo')` are loose enough to misfire on unrelated model names.
- **Client (`getTokenizerBestMatch`, `public/scripts/tokenizers.js:285`):**
  1. First choice is the *backend's own tokeniser endpoint*, when one is connected and supported. That means Kobold's, or text-gen's for types in `TEXTGEN_TOKENIZERS`. Ooba only qualifies if the status route set the `x-supports-tokenization` flag (`:301-317`).
  2. For text-gen OpenRouter it uses the model's `architecture.tokenizer` metadata (`public/scripts/textgen-models.js:1347-1373`).
  3. For DreamGen it uses model-ID prefixes (`:1375-1385`).
  4. Otherwise it applies substring heuristics on the model name (`public/scripts/tokenizers.js:327-345+`).
- `enableDownloadableTokenizers` lets the server download extra tokenisers on demand (`default/config.yaml:319-321`).
- The overall order is good: ask the server, then provider metadata, then a name heuristic. The heuristic tier is too broad.

---

## 5. Timeouts and configuration

| Concern | Where | Value | Configurable? |
| --- | --- | --- | --- |
| Generation fetch timeout (text-gen) | `src/endpoints/backends/text-completions.js:331` | `timeout: 0` (none) | No |
| Generation fetch timeout (CC) | `src/endpoints/backends/chat-completions.js:2676-2689` | none set (node-fetch default: none) | No |
| Mistral/Cohere generate | `src/endpoints/backends/chat-completions.js:937`, `:1036` | `timeout: 0` | No |
| Cancellation | socket `close` → `AbortController.abort()` (`chat-completions.js:2630-2634`, `:241-245`; 13 occurrences) | client-driven | Implicit |
| OpenRouter cache-capability probe | `src/endpoints/backends/chat-completions.js:144-148` | 5 s | No (hardcoded) |
| Kobold busy retry | `src/endpoints/backends/kobold.js:91-92`, `:119-128` | 50 retries × 2.5 s | No (hardcoded) |
| Status checks | `public/script.js:461` | none; user can cancel | Abort only |
| Ollama keep-alive / batch | `default/config.yaml:342-351`; read at `text-completions.js:386-387` | -1 / -1 | Yes |
| Request compression timeout | `default/config.yaml:262-263`; read at `src/endpoints/settings.js:20` | yaml 4000 ms, code fallback 3000 ms | Yes |
| Session timeout | `default/config.yaml:174-178` | -1 | Yes |
| Keep-alive for outbound agents | `default/config.yaml:44-46` | false | Yes |

Notes:

- The Kobold retry loop retries only when the caught error has `status` 403 or 503 (`src/endpoints/backends/kobold.js:122-128`). `fetch` does not throw on HTTP status codes, so that branch is close to unreachable for HTTP errors. A hardcoded retry policy that never fires costs maintenance without adding resilience.
- **Defaults are duplicated between the code and `config.yaml`, and the copies disagree:**
  - `claude.enableAdaptiveThinking` defaults to true in code (`src/endpoints/backends/chat-completions.js:115`) and to false in `default/config.yaml:376`.
  - The request compression timeout fallback is 3000 in code and 4000 in the yaml (`src/endpoints/settings.js:20` vs `default/config.yaml:263`).

  A fresh install copies the yaml, so the code fallback only applies when a key is missing.
- **The config layering is good.** `getConfigValue(key, default, type)` checks an environment variable first. The name is derived mechanically as `SILLYTAVERN_` followed by the upper-cased key with dots turned into underscores (`src/util.js:38`, `:88-109`). It then falls back to the yaml and finally to the code default, with type conversion. Every setting can therefore be set by env without new code.
- Provider-specific knobs in config are `openai.randomizeUserId`, `mistral.enablePrefix`, `ollama.*`, `claude.*` (system-prompt cache, caching depth, 1-hour TTL, adaptive thinking) and `gemini.*` (API version, thought signatures, cache) (`default/config.yaml:325-392`). They are operator-level, not per-profile.

---

## 6. Provider table

Legend: **Derived** means ST reads it from the provider or server. **Table** means a hardcoded list or regex. **User** means a plain setting. "—" means not discovered.

| Main API / source | Model list | Context ceiling | Vision | Tools | Reasoning | Tokenizer |
| --- | --- | --- | --- | --- | --- | --- |
| CC OpenAI | `/models` (`chat-completions.js:1787-1790`) | Table, regex (`openai.js:5088-5121`) | Table | Source whitelist (regex block for gpt-6-astra) | Table (`constants.js:461-505`) | Name cascade → tiktoken |
| CC Claude | none; status skipped (`openai.js:4460-4473`) | Table, 2 regexes (`openai.js:5730-5739`) | Table | Source whitelist | Regex (`chat-completions.js:251-259`) | `claude` |
| CC Google AI Studio | Paginated `models` (`google-models.js:36-98`) | Derived `inputTokenLimit`, table fallback | Table | Source whitelist | Regex (`chat-completions.js:526`) | `gemma` |
| CC Vertex AI | none; status skipped | Same as Google (table only, no list) | Table | Source whitelist | Regex | `gemma` |
| CC OpenRouter | `/models` | Derived `context_length` | Derived `architecture.input_modalities` | Derived `supported_parameters` | User effort; regex-gated cache | Name cascade (CC); `architecture.tokenizer` (TC) |
| CC Mistral | `/models` | Derived `max_context_length`, 32k fallback | Derived `capabilities.vision` | Derived `capabilities.function_calling` | — | `mistral` |
| CC Groq | `/models` | Derived `context_window`, table fallback | — | Source whitelist | — | Name cascade |
| CC Fireworks | Account models API | Derived `context_length`, 32k fallback | Derived `supports_image_input` | Derived `supports_tools` | User effort | Name cascade |
| CC Chutes / ElectronHub / NanoGPT / AIMLAPI | `/models` (+ detailed) | Derived (`context_length` / `tokens` / `info.contextLength`), 8k–128k fallbacks | Derived (various fields) | Derived (various fields) | User effort | Name cascade |
| CC xAI / Moonshot / ZAI / SiliconFlow / DeepSeek | `/models` (ZAI: skipped) | Table or 1M default (`openai.js:5883`) | Mixed: Moonshot derived; others table; xAI patched | Source whitelist | Toggle (`thinking`) | Name cascade |
| CC Azure OpenAI | `/openai/models` + 5-token probe | Same table as OpenAI | Table | Source whitelist | Table | tiktoken |
| CC Workers AI | Cloudflare search API | Derived `properties.context_window` (`openai.js:5890-5900`) | Derived `properties.vision` | Derived `properties.function_calling` | — | Name cascade |
| CC Custom (OpenAI-compatible) | `{custom_url}/models` | **None, always unlocked** | Always true | Source whitelist | Only for `koboldcpp/` IDs (`chat-completions.js:2604-2606`) | Name cascade |
| TC llama.cpp | `/v1/models` | **Derived `n_ctx` from `/props`** (opt-in) | n/a | n/a | n/a | Server tokeniser |
| TC KoboldCpp | `/v1/models` | **Derived `n_ctx` from `/props`** (opt-in) | n/a | n/a | n/a | Server tokeniser |
| TC Ooba | `/v1/models` + `/v1/internal/model/info` | User | n/a | n/a | n/a | Server tokeniser if flagged |
| TC Tabby | `/v1/model/list` + `/v1/model` | User | n/a | n/a | n/a | Server tokeniser |
| TC vLLM / Aphrodite | `/v1/models` | User (`max_model_len` ignored) | n/a | n/a | n/a | Server tokeniser / heuristic |
| TC Ollama | `/api/tags` | User | n/a | n/a | n/a | Heuristic |
| TC OpenRouter / Together / Infermatic / Featherless / Mancer | vendor list | Derived per model on select | n/a | n/a | n/a | OR: metadata; others heuristic |
| TC Generic | `/v1/models` | User | n/a | n/a | n/a | Heuristic |
| KoboldAI Classic | `/v1/model` + version probes | User | n/a | n/a | n/a | Kobold API tokeniser |
| AI Horde | worker / model lists | Derived min over workers (opt-in) | n/a | n/a | n/a | Heuristic |
| NovelAI | subscription | Table by model name + tier | n/a | n/a | n/a | Fixed per model |

(TC = Text Completion. Rows with "Source whitelist" for tools fall back to `public/scripts/tool-calling.js:657+` when there is no metadata.)

---

## 7. Lessons for Odysseus-Theseus

These are general lessons. A separate document maps them to Odysseus code.

### Adopt

1. **Treat a known capability as a ceiling, not as the value.** Keep the user's chosen context, output and timeout values as settings. Compute a ceiling from the model's reported capabilities. Clamp the setting to the ceiling and show both. Offer an explicit "unlock" override for enthusiasts. ST's slider-max-plus-clamp is the pattern (`public/scripts/openai.js:5704-5716`), minus the DOM-as-state part.
2. **Rank capability sources explicitly:** the live server (`/props` n_ctx), then provider metadata, then the user's manual value, then a conservative default. Record which source produced each value, so the UI can say "128k (from OpenRouter)" or "8k (default, not reported)". ST shows a toast when `n_ctx` changes the value (`public/scripts/textgen-settings.js:776-779`). Generalise that.
3. **Make each derivation a separate opt-in toggle**, as ST does with `context_size_derived`, `context_derived` and `instruct_derived` (`public/scripts/power-user.js:260-261`). Enthusiasts want to pin values. Everyone else wants auto.
4. **Store several named keys per provider on the server, and select by ID.** Profiles carry key references, never key values. Reads are masked by default, and exposure is opt-in at operator level (`src/endpoints/secrets.js:181-195`, `:268-280`). Unlike ST, add encryption at rest, keep proxy passwords in the same store, and consider *automatic* failover between keys on 401 or 429.
5. **Profiles should be partial snapshots with field exclusion**, usable for out-of-band calls without changing the active session (`public/scripts/extensions/shared.js:423`). This maps directly to "harness X uses model profile Y".
6. **Keep the endpoint per backend type**, so switching types does not lose URLs (`public/scripts/textgen-settings.js:224`).
7. **Use declarative UI gating** (`data-source`, `data-tg-type`) driven by capability flags rather than by source names. ST's `data-cc-toggle` is a small start (`public/scripts/openai.js:6741-6755`).
8. **Provide an escape hatch for OpenAI-compatible servers:** include body, exclude body and include headers (`src/endpoints/backends/chat-completions.js:2409-2410`, `:2671-2673`). Pair it with an operator-level per-host header override (`src/additional-headers.js:202-211`).
9. **Treat security for outbound requests as configuration.** That means an SSRF guard with a CIDR allow-list, a global outbound proxy, and env overrides for every config key (`src/private-request-filter.js`; `src/util.js:38`, `:88-109`).
10. **Propagate cancellation to the GPU.** When the client goes away, abort the fetch *and* call the backend's abort endpoint where one exists (`src/endpoints/backends/text-completions.js:282-289`).
11. **Use a careful pagination fetcher** with a repeated-token guard and typed errors (`src/endpoints/backends/google-models.js:36-98`) as the model-list template.

### Avoid

1. **Hardcoded context tables and model-ID regex** for limits, vision, tools, reasoning, sampling rules and tokenisers (`public/scripts/openai.js:5088-5121`, `:6236-6295`; `src/endpoints/backends/chat-completions.js:251-259`; `src/endpoints/tokenizers.js:440-527`). If a table cannot be avoided, keep it as *data* (a versioned, user-editable capability overlay) applied *under* derived values, never above them. Never use bare substring matches like `includes('yi')`.
2. **Reading each provider's metadata in its own code.** Normalise every provider's model record once, at fetch time, into one capability schema: `context_window`, `max_output`, `modalities_in`, `modalities_out`, `tools`, `reasoning`, `tokenizer`, `pricing`, `source_of_truth`. ST reads the same idea from six field paths in the browser.
3. **Repeating if/else chains for each provider and endpoint.** Use one provider descriptor per backend: base URL(s), auth header style, model-list fetcher, metadata normaliser, request mapper, stream decoder, error mapper and abort hook. Have every route look it up. ST needs about ten edits in four files per provider. Its own `TEXTGEN_TYPES` copy carries a TODO about the duplication (`src/constants.js:221`).
4. **Splitting protocol translation across tiers.** Pick one boundary. Ideally the server emits a single normalised event stream (text, reasoning, tool-call, usage, error, done) for every provider, whether streaming or not. ST forwards native SSE and decodes it in the browser per source (`public/scripts/openai.js:3222+`), yet wraps non-streaming replies on the server (`src/endpoints/backends/chat-completions.js:437-439`).
5. **Using a different error shape per path.** Define one error envelope with provider, HTTP status, retryable flag, quota or moderation class and the upstream message, and use it everywhere. ST's HTTP 200 `{error:true}` vs 500 vs 502 vs 400, with detail sometimes only in the server log (§3.7), makes reliable handling impossible.
6. **Forwarding the raw request body upstream** with internal fields still in it (`src/endpoints/backends/text-completions.js:326-332`). Map explicitly from a canonical request to the provider's request.
7. **Generation fetches with no timeout and hidden hardcoded internal timeouts or retries** (`text-completions.js:331`; `chat-completions.js:147`; `kobold.js:91-92`). Every timeout should be a setting with a sensible default. Local hardware often needs minutes. Use at least separate connect, first-token and idle-between-tokens timeouts, and expose them per profile.
8. **Duplicated defaults that disagree** between code and the shipped config (`chat-completions.js:115` vs `config.yaml:376`; `settings.js:20` vs `config.yaml:263`). Keep each default in a single place.
9. **Treating "unknown" as "unlimited" or "supported."** Custom endpoints get a 2M ceiling and vision set to true by default (`public/scripts/openai.js:5832-5836`, `:6322-6323`). Prefer "unknown" plus a conservative default plus a visible "probe" or "set manually" action.
10. **Ignoring capability data the provider already sends**: Google `outputTokenLimit`, vLLM `max_model_len`. If a backend reports it, use it, or at least show it.
11. **Paid probes for discovery** (Azure's 5-token completion, `chat-completions.js:1977-1982`). Only probe when the user asks, and label it.
12. **Overloaded string state.** Do not use the status string as the model name (`public/script.js:7054-7063`), and do not use one profile field as URL, region and endpoint enum at once (`public/scripts/extensions/shared.js:448-454`). Use typed fields.

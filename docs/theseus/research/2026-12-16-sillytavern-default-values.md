# SillyTavern default values: a reference catalogue for Magic Begone

- **Source:** SillyTavern, read-only clone at `/home/claude/ref/SillyTavern`, commit `82b64a45c34facbc98ff4b9f33c067d3ccab6a17`.
- **Date:** 2026-12-16.
- **Method:** read-only source reading (grep plus targeted reads). Nothing was run and no SillyTavern file was changed. Every value below was read from the cited `path:line` at that commit.
- **License note:** SillyTavern is AGPL-3.0. This document records values, setting keys and short descriptions in our own words. It copies no code. Do not port SillyTavern code into Odysseus-Theseus.
- **Companion documents:** [SillyTavern Chat Completion settings](2026-12-16-sillytavern-chat-completion-settings.md) explains how ST's settings system works. [Magic Begone inventory](../validation/phase-1-magic-begone/INVENTORY.md) lists the Odysseus literals these values may replace.

## How to use these tables

- **Columns.** *Key* is ST's setting key or constant name. *Default* is the value at this commit. *Range* is the UI min/max/step, or "-" if there is none. *Where set* is one of:
  - **UI**: a user setting in the browser, saved in `settings.json` or a preset.
  - **config.yaml**: a server operator setting (`default/config.yaml`).
  - **hardcoded**: a literal or module constant with no setting.
- **Units.** ST mixes milliseconds and seconds. Each row names its unit. Odysseus's backend mostly uses seconds, so convert.
- **Two kinds of default.** ST has code defaults (the object literal in JS) and first-run content defaults (`default/content/settings.json`, `default/content/presets/**`). Where they differ, both are listed. The content default is what a new user actually gets.
- **Suitability notes** say whether a value transfers to Odysseus:
  - **good default**: a generic value you could adopt as is.
  - **RP-specific**: tuned for role-play chat.
  - **make a setting**: hardcoded in ST, but it should be a setting in Odysseus.
  - **provider-specific**: tied to one provider's API limits.
- **Caveat.** A battle-tested value is one that has survived many users. It has not necessarily been measured. Several ST values are hardcoded, undocumented compromises, and the notes flag them.

---

## 1. Network and server

### 1.1 Timeouts, keep-alive and request limits (server)

| Key | Default | Range | Where set | Source | Note |
|---|---|---|---|---|---|
| `enableKeepAlive` | `false` | bool | config.yaml | `default/config.yaml:46`; applied to global http/https agents at `src/server-main.js:100-101` and to the proxy agent at `src/request-proxy.js:52` | Off because keep-alive caused ECONNRESET on some setups (comment at `config.yaml:44-45`). Make it a setting, and default it to on with pooled clients. |
| Generation request timeout | `timeout: 0` (none) | - | hardcoded | `src/endpoints/backends/chat-completions.js:937,1036`; `src/endpoints/backends/text-completions.js:331,608` | **ST sets no timeout on generation requests.** It relies on client abort (`AbortController` tied to the browser request). For Odysseus, use a long or unlimited total timeout together with a first-token or idle timeout. |
| OpenRouter model-metadata fetch timeout | 5000 ms | - | hardcoded | `chat-completions.js:147` (`AbortSignal.timeout(5000)`) | A good default for short metadata or discovery calls (5 s). |
| JSON / urlencoded body limit | `500mb` | - | hardcoded | `src/server-main.js:110-111` | Very generous because ST posts whole chats and settings. Make it a setting; something like 50 MB suits Odysseus. |
| Multipart upload field-size limit | 500 MiB (`500*1024*1024`) | - | hardcoded | `src/server-main.js:269` | Same as above. |
| Frontend non-media attachment limit | 350 MiB | - | hardcoded | `public/scripts/chats.js:76`, checked at `:334` | Data Bank / chat file attachments. Make it a setting. |
| Request compression enabled | `false` | bool | config.yaml | `config.yaml:257` | Client gzips large payloads. |
| Request compression min payload | `256kb` | - | config.yaml | `config.yaml:259`; `src/endpoints/settings.js:18` | Good threshold for compressing uploads. |
| Request compression max payload | `8mb` | - | config.yaml | `config.yaml:261`; `settings.js:19` | |
| Request compression timeout | 4000 ms (config.yaml) / **3000 ms** (code fallback) | - | config.yaml | `config.yaml:263` vs `settings.js:20` | **Drift:** the shipped config and the code fallback disagree. This is the F11-style problem Magic Begone targets. |
| CORS preflight `maxAge` | `null` (browser default) | seconds | config.yaml | `config.yaml:95`; `server-main.js:121,136` | |
| Extension git operation block timeout | 5 min (300000 ms) | - | hardcoded | `src/endpoints/extensions.js:17` | A reasonable ceiling for clone or pull. |
| Ollama `keep_alive` | `-1` (keep loaded forever) | -1 / 0 / N s | config.yaml | `config.yaml:347`; `text-completions.js:386,395` | For Odysseus, keep this a setting. A default of -1 assumes a single-user desktop. |
| Ollama `num_batch` | `-1` (model default) | power of 2 | config.yaml | `config.yaml:351` | |

### 1.2 Retries, backoff and polling loops

| Key | Default | Range | Where set | Source | Note |
|---|---|---|---|---|---|
| KoboldAI busy retry: `MAX_RETRIES` × `delayAmount` | 50 × 2500 ms (about 125 s) | - | hardcoded | `src/endpoints/backends/kobold.js:93-94`, retried on HTTP 503 at `:126-128` | Fixed-interval retry on 503 only. A good pattern: retry only on "busy" statuses. Make count and delay settings. |
| Horde (server) interrogate and image poll | 200 attempts × 3000 ms (about 10 min) | - | hardcoded | `src/endpoints/horde.js:249-250`, `:314-315` | Long-job polling. |
| Horde (frontend) text-generation poll | `MAX_RETRIES` 480 × `CHECK_INTERVAL` 2500 ms (20 min) | - | hardcoded | `public/scripts/horde.js:32-33` | Queue-based provider. 2.5 s is a good poll interval for queued jobs. |
| Stable Diffusion job poll (one backend) | 10 × 2000 ms | - | hardcoded | `src/endpoints/stable-diffusion.js:273-274,287` | |
| Other image-backend polls | 100 × 2500 ms | - | hardcoded | `stable-diffusion.js:1551-1553`, `:1680-1682` | |
| Z.AI image-not-ready retry | 5 × 1000 ms | - | hardcoded | `stable-diffusion.js:1928,1934` | |
| Video job polls (Google, OpenAI, Z.AI) | 30 attempts, delay `5000 + attempt*1000` ms (linear backoff, about 585 s total) | - | hardcoded | `src/endpoints/google.js:551,557`; `src/endpoints/openai.js:699,705`; `stable-diffusion.js:2001,2007` | **Best backoff example in ST:** start at 5 s and add 1 s per attempt. Good default shape for long async jobs. |
| Settings-save retry loop | `MAX_RETRIES` 3 | - | hardcoded | `public/script.js:8058` | Re-queues a debounced save while a temporary override is active. |
| Page reload loop guard | `MAX_RELOADS` 5 | - | hardcoded | `public/script.js:7902` | |
| Extension hook timeout | `HOOK_TIMEOUT` 5000 ms | - | hardcoded | `public/scripts/extensions.js:447` | Good default for plugin or hook calls. |
| Backend online-status check | **no periodic polling** | - | - | `getStatusOpen` `public/scripts/openai.js:4459`; `getStatusTextgen` `public/scripts/textgen-settings.js:659` | ST checks status on connect or on settings change only. The frontend has no `setInterval` for status (all intervals are listed in §1.4). It skips the check if `bypass_status_check` is set (`openai.js:500`). |

### 1.3 Rate limits, sessions and auth

| Key | Default | Range | Where set | Source | Note |
|---|---|---|---|---|---|
| `rateLimiting.basicAuthMaxAttempts` | 5 per **60 s** window | 0 = off | config.yaml (count), hardcoded (window) | `config.yaml:196`; `src/middleware/basicAuth.js:19-20` | Good default for failed-auth limiting. Responses send a `Retry-After` header (`src/express-common.js:120-125`). |
| `rateLimiting.accountsLoginMaxAttempts` | 5 per 60 s | 0 = off | config.yaml / hardcoded window | `config.yaml:198`; `src/endpoints/users-public.js:20-21` | Same. |
| `rateLimiting.accountsRecoverMaxAttempts` | 5 per **300 s** | 0 = off | config.yaml / hardcoded window | `config.yaml:200`; `users-public.js:24-25` | Longer window for recovery. Good. |
| `rateLimiting.accountsResetMaxAttempts` | 5 per 300 s | 0 = off | config.yaml / hardcoded window | `config.yaml:202`; `src/endpoints/users-private.js:23-24` | |
| `sessionTimeout` | `-1` (no expiry) | >0 s idle, 0 = browser session, <0 = none | config.yaml | `config.yaml:178`; `src/users.js:619-631` | "No expiry" is implemented as a 400-day cookie (RFC 6265 maximum, `users.js:628-630`). Useful fact. |
| Session keep-alive ping (frontend) | `SESSION_EXTEND_INTERVAL` 10 min | - | hardcoded | `public/scripts/user.js:14,929-933` | |

### 1.4 Heartbeat, caches, backups and save debounce

| Key | Default | Range | Where set | Source | Note |
|---|---|---|---|---|---|
| `heartbeatInterval` | `0` (off) | seconds | config.yaml | `config.yaml:43`; `server-main.js:396-416` | Writes `heartbeat.json` for Docker health checks. |
| Health-check stale threshold | 2 × heartbeat interval | - | hardcoded | `src/healthcheck.js:15` | Good rule: unhealthy after two missed beats. |
| Horde worker/model list cache TTL | 60 s | - | hardcoded | `src/endpoints/horde.js:9` | Good default for provider model-list caching. |
| Prompt-cache TTL (Claude / OpenRouter-Claude) | `5m`, or `1h` if `claude.extendedTTL` | bool | config.yaml | `config.yaml:372`; `chat-completions.js:106` | Provider-specific. The config comment gives costs of ×1.25 for 5m and ×2 for 1h. |
| `claude.cachingAtDepth` | `-1` (off) | int ≥ 0 | config.yaml | `config.yaml:368` | Recommended value when enabled is 0 (`config.yaml:366-367`). |
| Character card memory cache | `100mb` | 0 = off | config.yaml | `config.yaml:251`; `src/endpoints/characters.js:30-31` | |
| Character disk-cache sync interval | 5 min | - | hardcoded | `characters.js:49` | |
| Stats flush interval | 5 min | - | hardcoded | `src/endpoints/stats.js:184` | Good default for periodic flushes of in-memory counters. |
| `backups.common.numberOfBackups` | 50 per file | - | config.yaml | `config.yaml:220`; `src/util.js:657` | Rotation count for chat and settings backups. Good default. |
| `backups.chat.maxTotalBackups` | `-1` (unlimited) | - | config.yaml | `config.yaml:227` | |
| `backups.chat.throttleInterval` | 10000 ms | - | config.yaml | `config.yaml:229`; `src/endpoints/chats.js:29,96` | Throttled with leading and trailing edges, keyed per user **and per chat** (`chats.js:87-96`). Good pattern. |
| Settings snapshot backup | 10 min (`AUTOSAVE_INTERVAL`) | - | hardcoded | `src/endpoints/settings.js:23,38` | Throttled server-side snapshot of `settings.json`. Make it a setting. |
| `debounce_timeout.quick` / `short` / `standard` / `relaxed` / `extended` | 100 / 200 / 300 / 1000 / 5000 ms | - | hardcoded | `public/scripts/constants.js:6-17` | **A named debounce scale.** Copy the idea (and probably the values) for Odysseus UI or autosave timings. |
| Settings and character save debounce | `DEFAULT_SAVE_EDIT_TIMEOUT` = `relaxed` (1000 ms) | - | hardcoded | `public/script.js:466,470-471` | |
| Chat save debounce | 1000 ms | - | hardcoded | `script.js:7361-7381` | |
| Character list re-render debounce | `quick` (100 ms) | - | hardcoded | `script.js:468,479` | |
| Group auto-mode delay | 5 s | 1-999 | UI (per group) | `public/scripts/group-chats.js:135,147`; `public/index.html:6311` | Agent-loop analogue: the delay between autonomous turns. |
| Expressions / TTS worker intervals | 2000 ms (10000 ms while streaming) / 1000 ms | - | hardcoded | `public/scripts/extensions/expressions/index.js:42-43`; `extensions/tts/index.js:43` | Note the slower interval while streaming. |
| Extensions menu check | 1000 ms | - | hardcoded | `public/scripts/extensions.js:242` | |
| Thumbnails | jpg, quality 95; bg 160×90, avatar 96×144, persona 96×144 | quality 0-100 | config.yaml | `config.yaml:239,241,243` | |
| Image inlining compression | compress if over 2 MiB, max side 2048 px (some providers only) | - | hardcoded | `public/scripts/openai.js:3734,3739` | Good default for vision inputs. Applied for OpenRouter, Gemini (MakerSuite), Mistral and Vertex (`:3728-3733`). Make it a setting. |

---

## 2. Generation

### 2.1 Chat Completion samplers (`oai_settings`)

The code default is `default_settings` in `public/scripts/openai.js:411-518`. The shipped preset is `default/content/presets/openai/Default.json`. The UI ranges come from `public/index.html`.

| Key | Code default | Default.json | Range (UI) | Source | Note |
|---|---|---|---|---|---|
| `temp_openai` | 1.0 | 1 (`:25`) | 0-2.0, step 0.01 (`index.html:706`) | `openai.js:413` | Good default: provider-neutral. Per-provider max: OpenAI 2.0, Claude 1.0, Mistral 1.5 (`openai.js:140-142`). Odysseus should take the max from provider capability, not a constant. |
| `freq_pen_openai` | 0 | 0 (`:26`) | -2 to 2, step 0.01 (`:719`) | `openai.js:414` | Good default (send only if non-zero). |
| `pres_pen_openai` | 0 | 0 (`:27`) | -2 to 2, step 0.01 (`:732`) | `openai.js:415` | Good default. |
| `top_p_openai` | 1.0 | 1 (`:28`) | 0-1, step 0.01 (`:758`) | `openai.js:416` | Good default. |
| `top_k_openai` | 0 (off) | 0 (`:29`) | 0-500, step 1 (`:745`) | `openai.js:417` | Good default (0 = disabled). |
| `min_p_openai` | 0 | 0 (`:31`) | 0-1, step 0.001 (`:784`) | `openai.js:418` | |
| `top_a_openai` | 0 | 0 (`:30`) | 0-1, step 0.001 (`:797`) | `openai.js:419` | OpenRouter-specific. |
| `repetition_penalty_openai` | 1 | 1 (`:32`) | 1-2, step 0.01 (`:771`) | `openai.js:420` | 1 = off. |
| `openai_max_context` | `max_4k` = 4095 | 4095 (`:33`) | 512 to per-model max (`index.html:640`; dynamic) | `openai.js:127,422` | **Not a good default.** 4095 is a legacy value. ST overrides the maximum per model (`openai.js:5088-5470`). Odysseus should derive it from the model. |
| `openai_max_tokens` (response length) | 300 | 300 (`:34`) | 1-128000 (`index.html:652`) | `openai.js:423` | RP-specific (short chat turns). Odysseus agent and coding use needs far more. ST never clamps this to the model's real output limit. |
| `stream_openai` | `false` | **`true`** (`:50`) | bool | `openai.js:421` | The content default wins for new users, so streaming is on. |
| `seed` | -1 (random) | -1 (`:243`) | -1 to 2147483647 (`index.html:1000`) | `openai.js:514` | Good default. Send only if ≥ 0. |
| `n` | 1 | 1 (`:244`) | min 1 (`index.html:660`) | `openai.js:515` | Good default. |
| `reasoning_effort` | `auto` | - | `auto`/`min`/`low`/`medium`/`high`/`max` (`openai.js:239-246`) | `openai.js:508` | Good abstract enum. `auto` means "don't send". |
| `verbosity` | `auto` | - | enum | `openai.js:509` | |
| `tool_call_recurse_limit` | 5 | - | 1-50, step 1 (`index.html:2024`) | `openai.js:503` | Max consecutive tool-call rounds per turn. Compare with Odysseus `DEFAULT_AGENT_ROUNDS = 20`; ST's 5 is chat-oriented. |
| `function_calling` | `false` | - | bool | `openai.js:502` | |
| `media_inlining` | `true` | - | bool | `openai.js:498` | |
| `inline_image_quality` | `auto` | - | enum | `openai.js:499` | |
| `max_context_unlocked` | `false` | - | bool | `openai.js:488` | When on, the context maximum is 2,000,000 (`openai.js:138-139`). |
| `openai_max_stop_strings` | 4 | - | hardcoded | `openai.js:144` | OpenAI API limit. Provider-specific. |
| Context-tier constants | 2047, 4095, 8191, 16383, 32767, 65535, 128000, 200000, 256000, 400000, 1000000, 1050000, 2000000 | - | hardcoded | `openai.js:126-138` | Power-of-two tiers are stored as 2^n − 1. The 128k+ tiers are decimal. Reference only. |

### 2.2 Reasoning / thinking budgets (derived from `max_tokens`)

All of these are in `src/prompt-converters.js`. Effort maps to a fraction of the response `max_tokens`.

| Provider path | min | low | medium | high | max | Floor / cap | Source | Note |
|---|---|---|---|---|---|---|---|---|
| Claude (legacy budget) | 1024 | 10% | 25% | 50% | 95% | floor 1024; cap **21333 when not streaming** | `calculateClaudeBudgetTokens` `:1124`, `:1149-1170` | **Good pattern:** budget = fraction × max_tokens. Floor 1024 is Anthropic's minimum. The 21333 non-streaming cap avoids the long-request limit for non-streamed calls. Both are provider-specific. |
| Claude adaptive (Opus 4.6+) | `low` | `low` | `medium` | `high` | `max` | effort string, no tokens; `auto` sends nothing | `:1125-1141`; toggle `claude.enableAdaptiveThinking` `config.yaml:376` | |
| Gemini Flash | 0 | 10% | 25% | 50% | 100% | cap 24576; `auto` = -1 (dynamic) | `calculateGoogleBudgetTokens` `:1182`, `:1186-1207` | Provider-specific. |
| Gemini Flash-Lite | 0 | 10% | 25% | 50% | 100% | clamp 512 to 24576 | `:1213-1234` | |
| Gemini Pro | 128 | 10% | 25% | 50% | 100% | clamp 128 to 32768 | `:1240-1262` | |

### 2.3 Text-completion samplers (`textgenerationwebui_settings`)

The code default is in `public/scripts/textgen-settings.js:144-237`. First-run users get `default/content/settings.json:24-45` / `presets/textgen/Default.json`, which differ. Ranges are from `public/index.html`.

| Key | Code default | Content default | Range (UI) | Source | Note |
|---|---|---|---|---|---|
| `temp` | 0.7 | 1 (`settings.json:25`, `Default.json:2`) | 0-5, step 0.01 (`index.html:1266`) | `textgen-settings.js:145` | |
| `temperature_last` | `true` | - | bool | `:146` | Apply temperature after truncation samplers. |
| `top_p` | 0.5 | 0.95 (`settings.json:26`) | 0-1 (`:1283`) | `:147` | Prefer the content default, 0.95. |
| `top_k` | 40 | 0 (`settings.json:27`) | -1 to 500 (`:1275`) | `:148` | |
| `min_p` | 0 | 0.01 (`settings.json:33`) | 0-1, step 0.001 (`:1299`) | `:154` | 0.01 to 0.05 is the common modern choice for local models. |
| `rep_pen` | 1.2 | 1.1 (`settings.json:34`) | 1-3 (`:1352`) | `:155` | 1.1 is the safer value. |
| `rep_pen_range` | 0 (whole context) | 0 | -1 to 8192 (`:1357`) | `:156` | |
| `typical_p` / `tfs` | 1 / 1 (off) | 1 / 1 | 0-1 (`:1291`, `:1315`) | `:153`, `:150` | |
| `freq_pen` / `presence_pen` | 0 / 0 | - | -2 to 2 (`:1377`, `:1382`) | `:165-166` | |
| `dynatemp` | `false` | - | bool | `:170` | |
| `min_temp` / `max_temp` | 0 / 2.0 | - | 0-5 (`:1516`, `:1521`) | `:171-172` | |
| `dynatemp_exponent` | 1.0 | - | 0.001-10 (`:1526`) | `:173` | |
| `smoothing_factor` / `smoothing_curve` | 0.0 / 1.0 | - | 0-10 / 1-10 (`:1435`, `:1440`) | `:174-175` | |
| `dry_multiplier` | 0.0 (off) | 0 (`Default.json:34`) | 0-5 (`:1477`) | `:177` | DRY off by default. When on, the common values are 0.8 multiplier, 1.75 base, 2 allowed length. |
| `dry_base` | 1.75 | - | 1-4 (`:1482`) | `:178` | |
| `dry_allowed_length` | 2 | - | 1-20 (`:1487`) | `:176` | |
| `dry_sequence_breakers` | `["\n", ":", "\"", "*"]` | - | JSON list | `:179` | RP-specific (`*` for actions). |
| `dry_penalty_last_n` | 0 (whole context) | - | - | `:180` | |
| `xtc_threshold` / `xtc_probability` | 0.1 / 0 (off) | - | 0-0.5 / 0-1 (`:1456`, `:1461`) | `:228-229` | |
| `mirostat_mode` / `mirostat_tau` / `mirostat_eta` | 0 (off) / 5 / 0.1 | 0 (`Default.json:41`) | tau 0-20, eta 0-1 (`:1544`, `:1549`) | `:191-193` | |
| `nsigma` (top-nσ) | 0.0 (off) | - | 0-5 (`:1331`) | `:230` | |
| `min_keep` | 0 | - | - | `:231` | |
| `adaptive_target` / `adaptive_decay` | -0.01 / 0.9 | - | - | `:235-236` | |
| `seed` | -1 | - | - | `:182` | |
| `n` | 1 | - | - | `:223` | |
| `streaming` | `false` | - | bool | `:190` | |
| `max_tokens_second` | 0 (unlimited) | - | - | `:181` | |
| `skip_special_tokens` / `add_bos_token` / `ban_eos_token` | true / true / false | - | bool | `:188`, `:184`, `:187` | Good defaults for local backends. |

### 2.4 KoboldAI and NovelAI defaults (brief)

| Key | Default | Source | Note |
|---|---|---|---|
| Kobold `temp` / `rep_pen` / `rep_pen_range` / `top_p` / `top_a` / `top_k` / `typical` / `tfs` / `rep_pen_slope` / `mirostat` (tau, eta) / `seed` | 1 / 1 / 0 / 1 / 1 / 0 / 1 / 1 / 0.9 / 0 (5.0, 0.1) / -1 | `public/scripts/kai-settings.js:29-46` | Backend-specific. |
| NovelAI `temperature` / `repetition_penalty` / `repetition_penalty_range` / `top_k` / `top_p` / `top_a` / `tail_free_sampling` / `min_length` | 1.5 / 2.25 / 2048 / 10 / 0.75 / 0.08 / 0.975 / 1 | `public/scripts/nai-settings.js:37-52` | Provider-specific. Do not reuse. |

---

## 3. Context and tokens

### 3.1 Context size and response length (text-completion slider)

| Key | Default | Range | Where set | Source | Note |
|---|---|---|---|---|---|
| `amount_gen` (max response) | 80 (code) / **350** (first-run content) | 16-2048, step 1; unlocked up to 65536 | UI | `public/script.js:616`; `default/content/settings.json:7`; `index.html:259`; `power-user.js:83,85` | 350 is RP-specific. |
| `max_context` | 2048 (code) / **8192** (first-run content) | 512-8192, step 64; unlocked up to 524288, step 512 | UI | `script.js:617`; `settings.json:8`; `index.html:290`; `power-user.js:82,84,86-88` | 8192 is a sane floor default when the model is unknown. |
| `MAX_CONTEXT_DEFAULT` / `MAX_CONTEXT_UNLOCKED` | 8192 / 512×1024 = 524288 | - | hardcoded | `public/scripts/power-user.js:82,84` | The "unlocked" toggle swaps slider maxima. A cheap guard against fat-finger values. |
| `MAX_RESPONSE_DEFAULT` / `MAX_RESPONSE_UNLOCKED` | 2048 / 64×1024 = 65536 | - | hardcoded | `power-user.js:83,85` | |
| `power_user.max_context_unlocked` | `false` | bool | UI | `power-user.js:198` | |
| CC prompt token budget | `context − max_tokens` | - | derived | `openai.js:3982-3986` | Good, simple rule. Reserve the response from the context and fill history newest-first. |
| `token_padding` | 64 tokens | -2048 to 2048 (`index.html:4552`) | UI | `power-user.js:119`; `settings.json:89` | Safety margin added to text-completion token counts (`script.js:4856,5105,5364`). **CC mode does not use it** (`openai.js` never reads it). Good default to absorb tokenizer mismatch. |
| `MAX_INJECTION_DEPTH` | 10000 | - | hardcoded | `script.js:500` | |

### 3.2 Tokenizer fallbacks

| Key | Default | Where set | Source | Note |
|---|---|---|---|---|
| `BYTES_PER_TOKEN` (also exported as `CHARACTERS_PER_TOKEN_RATIO`) | **3.35 UTF-8 bytes per token** | hardcoded (frontend and server separately) | `public/scripts/tokenizers.js:10,12`; `src/endpoints/tokenizers.js:59` | `guesstimate = ceil(utf8_bytes / 3.35)` (`tokenizers.js:166-169`; server `:68-71`). Used when the tokenizer is NONE or a remote count fails. **Good default fallback.** It counts bytes rather than characters, so CJK text is not undercounted. It is defined twice, which is a drift risk. Odysseus should have one owner. |
| `power_user.tokenizer` | `BEST_MATCH` | UI | `power-user.js:118` | CC mode picks by model name; unknown models fall back to the gpt-3.5 tokenizer (see the companion doc). |
| Token count cache | per chat, persisted to IndexedDB on chat save | hardcoded | `tokenizers.js:159,172-185`; save at `script.js:9431-9432` | Keyed by string hash. |
| `enableDownloadableTokenizers` | `true` | config.yaml | `config.yaml:321`; `src/endpoints/tokenizers.js:61` | |

### 3.3 World Info / lorebook

Code defaults are in `public/scripts/world-info.js:69-98`. First-run content is in `default/content/settings.json:10-23`. Ranges are from `index.html:4726-4769`.

| Key | Code default | Content default | Range | Source | Note |
|---|---|---|---|---|---|
| `world_info_depth` (scan depth, in messages) | 2 | 2 (`:14`) | 0-1000 (`:4726`); `MAX_SCAN_DEPTH` 1000 (`world-info.js:98`) | `world-info.js:69` | Good default for keyword-triggered memory: scan the last 2 messages. |
| `world_info_budget` (% of context) | 25 | 25 (`:15`) | 1-100 (`:4734`) | `world-info.js:73`; computed at `:4736` | **Good default:** cap injected knowledge at 25% of the context. |
| `world_info_budget_cap` (absolute tokens) | 0 (no cap) | 0 (`:22`) | 0-65536 (`:4743`) | `world-info.js:81`; applied at `:4738-4740` | A percentage plus an optional absolute cap is a good two-knob design. |
| `world_info_min_activations` | 0 | - | 0-100 (`:4752`) | `world-info.js:70` | |
| `world_info_min_activations_depth_max` | 0 | - | 0-100 (`:4761`) | `world-info.js:71` | |
| `world_info_max_recursion_steps` | 0 (unlimited) | - | 0-10 (`:4769`) | `world-info.js:82` | |
| `world_info_recursive` | `false` | **`true`** (`:17`) | bool | `world-info.js:75` | Code and content disagree. |
| `world_info_match_whole_words` | `false` | **`true`** (`:19`) | bool | `world-info.js:78` | Code and content disagree. |
| `world_info_case_sensitive` | `false` | `false` | bool | `world-info.js:77` | |
| Entry `DEFAULT_DEPTH` / `DEFAULT_WEIGHT` | 4 / 100 | - | - | `world-info.js:96-97` | Per-entry insertion depth and order. |

### 3.4 Vector storage and Data Bank (RAG)

Defaults are in `public/scripts/extensions/vectors/index.js:58-120`. Ranges are from `public/scripts/extensions/vectors/settings.html`. All values are set in the UI.

| Key | Default | Range | Source | Note |
|---|---|---|---|---|
| `source` | `transformers` (local) | enum | `index.js:60` | Local embedding model `Cohee/jina-embeddings-v2-base-en` (`config.yaml:308`). |
| Chat `depth` | 2 | 0-9999 (`settings.html:445`) | `index.js:89` | Insertion depth. |
| Chat `query` (messages used as the query) | 2 | 1-99 (`:224`) | `index.js:93`; used at `:911` | **Good default.** |
| Chat `insert` (results inserted) | 3 | 1-9999 (`:465`) | `index.js:92` | |
| Chat `protect` (recent messages never vectorised away) | 5 | 1-9999 (`:459`) | `index.js:91` | |
| Chat `message_chunk_size` | 400 chars | 0-9999 (`:453`) | `index.js:94` | |
| `score_threshold` | 0.25 | 0-1, step 0.05 (`:230`) | `index.js:95` | **Good default** for cosine similarity cut-off. |
| Files `size_threshold` | 10 (×1024 chars) | 1-99999 (`:320`) | `index.js:100`; `×1024` at `:599` | Files above this size are chunked and vectorised; smaller ones are inlined whole. |
| Files `chunk_size` | 5000 chars | 1-99999 (`:326`) | `index.js:101` | |
| Files `chunk_count` (retrieved) | 2 | 1-99999 (`:338`) | `index.js:102` | |
| Files `overlap_percent` | 0 | 0-99 (`:332`) | `index.js:103` | Many RAG stacks default to 10-20% overlap. ST's 0 is a choice, not a recommendation. |
| Data Bank `size_threshold_db` | 5 (×1024 chars) | 1-99999 (`:349`) | `index.js:107`; `:663` | |
| Data Bank `chunk_size_db` | 2500 chars | 1-99999 (`:355`) | `index.js:108` | **Good default** for document chunks. |
| Data Bank `chunk_count_db` | 5 | 1-99999 (`:367`) | `index.js:109` | **Good default** top-k. |
| Data Bank `overlap_percent_db` | 0 | 0-99 | `index.js:110` | |
| Data Bank `file_depth_db` | 4 | 0-9999 (`:389`) | `index.js:113` | |
| World Info `max_entries` | 5 | 1-9999 (`:281`) | `index.js:119` | |
| `summary_retries` / `summary_threshold` | 2 / 200 chars | 1-10 / ≥ 0 (`:500`, `:505`) | `index.js:81-82` | Optional summarising of chunks before embedding. |
| Embedding request batch size (server) | 10 texts per request | hardcoded | `src/endpoints/vectors.js:109` | Good conservative default. Make it a setting. |

### 3.5 Summarize (memory) extension

Defaults are in `public/scripts/extensions/memory/index.js:108-139`. ST stores the slider ranges in the defaults object itself.

| Key | Default | Range (min / max / step) | Note |
|---|---|---|---|
| `promptWords` (target summary length) | 200 words | 25 / 1000 / 25 (`:118-121`) | Good default. |
| `promptInterval` (summarise every N messages) | 10 | 0 / 250 / 1 (`:122-125`) | Good default. |
| `promptForceWords` (also trigger after N words) | 0 (off) | 0 / 10000 / 100 (`:126-129`) | |
| `overrideResponseLength` | 0 (use main) | 0 / 4096 / 16 (`:130-133`) | |
| `maxMessagesPerRequest` | 0 (unlimited) | 0 / 250 / 1 (`:134-137`) | |
| `depth` / `position` / `role` | 2 / in-prompt / system (`:114-117`) | - | |
| `template` | `[Summary: {{summary}}]` (`:106`) | - | |

### 3.6 Chat history loading and streaming display

| Key | Default | Range | Where set | Source | Note |
|---|---|---|---|---|---|
| `chat_truncation` (messages rendered; "load more" page size) | 100 | 0-1000, step 5 (`index.html:5343`); 0 = all | UI | `power-user.js:133`; used at `script.js:1433-1436,1479` | **Good default** page size for history display. |
| `streaming_fps` | 30 | 5-100, step 5 (`index.html:5353`) | UI | `power-user.js:134`; `script.js:3873` | Throttles DOM updates during streaming. Good default for SSE coalescing. |
| `smooth_streaming_speed` | 50 | 0-100, step 10 (`index.html:5248`) | UI | `power-user.js:137`; per-character delay formula `sse-stream.js:93-95` | Cosmetic. |
| `auto_continue.target_length` | 400 | 0-1024 (`index.html:5523`) | UI | `power-user.js:130` | |
| `reasoning.max_additions` | 1 | - | UI | `power-user.js:283` | Previous reasoning blocks re-sent to the model. |
| `persona_description_depth` | 2 | - | UI | `power-user.js:293` | |
| `auto_swipe_minimum_length` / `auto_swipe_blacklist_threshold` | 0 / 2 (HTML `value` 1) | min 0 (`index.html:5491,5496`) | UI | `power-user.js:181,183` | Small drift between the code default and the HTML placeholder value. |

---

## 4. UI and miscellaneous limits

| Key | Default | Where set | Source | Note |
|---|---|---|---|---|
| Attachment upload size (non-media) | 350 MiB | hardcoded | `public/scripts/chats.js:76` | |
| Server body / multipart limit | 500 MB / 500 MiB | hardcoded | `server-main.js:110-111,269` | |
| Thumbnail dimensions | bg 160×90; avatar and persona 96×144 | config.yaml | `config.yaml:243` | |
| Vision image downscale | over 2 MiB → max side 2048 px | hardcoded | `openai.js:3734,3739` | |
| Swipe count cap | none found | - | grep for a swipe maximum found nothing in `script.js` | Swipes are unbounded. |
| Message pagination | `chat_truncation` 100 | UI | see §3.6 | |
| `font_scale` / `chat_width` / `blur_strength` | 1 / 50 (%) / 10 | UI | `power-user.js:155,144,156` | Not relevant to the backend. |
| `promptPlaceholder` | `"[Start a new chat]"` | config.yaml | `config.yaml:324` | Placeholder user message for providers that require one, in strict post-processing mode. Useful for Odysseus provider adapters. |

---

## 5. Drift spotted while cataloguing

These are ST's own Magic Begone findings. They are worth avoiding in Odysseus.

1. Request compression timeout: `config.yaml:263` says 4000 ms, but the code fallback at `settings.js:20` is 3000 ms.
2. Text-completion samplers: the code defaults (temp 0.7, top_p 0.5, top_k 40, rep_pen 1.2) differ from the first-run content defaults (1, 0.95, 0, 1.1).
3. World Info `recursive` and `match_whole_words`: code `false`, content `true`.
4. `amount_gen` / `max_context`: code 80 / 2048, content 350 / 8192.
5. `BYTES_PER_TOKEN` 3.35 is declared twice (frontend and server).
6. `auto_swipe_blacklist_threshold`: code 2, HTML value 1.
7. `stream_openai`: code `false`, shipped preset `true`.

---

## Recommended starting defaults for Odysseus

These are the most transferable values. Units are converted to seconds where that matters.

1. **Debounce scale:** quick 0.1 s, short 0.2 s, standard 0.3 s, relaxed 1 s, extended 5 s (`constants.js:6-17`). Use relaxed (1 s) for settings and chat autosave.
2. **Generation requests:** no hard total timeout, cancel on client abort (`chat-completions.js:937`). Pair this with a configurable first-token or idle timeout, which ST does not have.
3. **Metadata and discovery calls:** 5 s timeout (`chat-completions.js:147`). Cache model lists for 60 s (`horde.js:9`).
4. **Retry on busy (503):** fixed 2.5 s delay, bounded attempts (`kobold.js:93-94`). Long async jobs: poll at 5 s + 1 s per attempt, 30 attempts (`openai.js:699,705`). Queue polling: 2.5 s (`public/scripts/horde.js:33`).
5. **Hook or plugin timeout:** 5 s (`extensions.js:447`). Git operations: 5 min (`extensions.js:17`).
6. **Auth rate limit:** 5 failures per 60 s for login, 5 per 300 s for recovery or reset, with a `Retry-After` header.
7. **Backups:** keep 50 per file. Throttle chat backups to 10 s per chat with leading and trailing edges. Snapshot settings every 10 min.
8. **Health:** heartbeat off by default. Unhealthy after 2 × interval.
9. **Sampling:** temperature 1.0, top_p 1.0, top_k 0, penalties 0, seed -1, n 1, reasoning effort `auto`, which means send nothing (`openai.js:413-420,508,514-515`). Take the temperature maximum from provider capability.
10. **Context:** derive the maximum from the model. When it is unknown, use 8192 (`settings.json:8`). Prompt budget = context − max_tokens. Pad token estimates by 64 tokens (`power-user.js:119`).
11. **Token estimate fallback:** `ceil(utf8_bytes / 3.35)` (`tokenizers.js:12,166-169`), defined in one place only.
12. **Thinking budget:** a fraction of max_tokens (low 10%, medium 25%, high 50%, max 95-100%), clamped to each provider's floor and cap (Claude ≥ 1024; Gemini Pro 128 to 32768).
13. **Tool rounds per turn:** ST uses 5, range 1-50 (`openai.js:503`). Keep Odysseus's own agent default, but expose a 1-50 range.
14. **Keyword or knowledge injection budget:** 25% of context, optional absolute cap, scan depth 2 (`world-info.js:69,73,81`).
15. **RAG:** chunk 2500 chars, top-k 5, score threshold 0.25, query from the last 2 messages, embed in batches of 10 (`vectors/index.js:93,95,108-109`; `src/endpoints/vectors.js:109`).
16. **Summaries:** about 200 words, every 10 messages (`memory/index.js:118,122`).
17. **History display:** page size 100 messages. Stream UI updates at 30 fps.
18. **Images for vision:** downscale above 2 MiB to a 2048 px maximum side.

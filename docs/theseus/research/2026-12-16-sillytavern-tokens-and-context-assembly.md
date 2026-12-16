# SillyTavern token counting, content ingestion and context assembly

- **Source:** SillyTavern, read-only clone at `/home/claude/ref/SillyTavern`, commit `82b64a45c34facbc98ff4b9f33c067d3ccab6a17`.
- **Date:** 2026-12-16.
- **Method:** read-only source reading (grep and targeted reads). Nothing was run, and no SillyTavern file was changed. Every substantive claim cites `path:line` at that commit. All paths are relative to the SillyTavern root.
- **License note:** SillyTavern is AGPL-3.0. This document describes designs in our own words and copies no code. Identifiers (function names, setting keys, event names) appear only as references. Do not port SillyTavern code into Odysseus-Theseus; reimplement the ideas.
- **Companion document:** [`2026-12-16-sillytavern-chat-completion-settings.md`](2026-12-16-sillytavern-chat-completion-settings.md) already covers the Chat Completion (CC) settings model, Prompt Manager data model, sampler gating, capability resolution and a first pass over the CC assembly algorithm. This document does not repeat that material. It goes deeper on token counting, on how outside content (files, web pages, lorebooks, summaries, retrieval) reaches the prompt, and on the end-to-end assembly for both CC and Text Completion (TC).
- **Context:** feeds Phase 7 of `docs/theseus/EXECUTION_PLAN.md` ("Prompt and context engineering: inspect prompt composition, variables, history, retrieval, tool schemas, budgets and final requests"). The owner's lens applies throughout: *never hardcode model- or hardware-dependent limits; expose them as settings or derive them from model capabilities.*

---

## Executive summary

1. **Two counting regimes, chosen by API, not by model.** In CC mode every count goes through one server endpoint that picks a tokenizer family from the model name; the user's tokenizer dropdown is hidden and ignored (`public/scripts/tokenizers.js:443-458`, `index.html:4517`). In TC mode the user picks a tokenizer, with "Best match" as the default, which prefers the **backend's own `/tokenize` endpoint** (llama.cpp, koboldcpp, TabbyAPI, vLLM, Aphrodite, ooba) when it is reachable and falls back to name-guessed local tokenizers (`tokenizers.js:285-365`, `src/endpoints/tokenizers.js:1072-1137`).
2. **The bottom fallback is a bytes heuristic everywhere:** UTF-8 byte length divided by 3.35, rounded up (`tokenizers.js:12`, `166-169`; `src/endpoints/tokenizers.js:59`, `68-71`). Any tokenizer load failure, server error or unknown type degrades silently to it.
3. **Counts are cached by content hash, per chat, persisted to IndexedDB** (`tokenizers.js:157-199`, `893-912`; saved on every chat save at `public/script.js:9432`). Cache keys include the tokenizer identity (and, for remote tokenizers, a hash of the model name), so switching models does not reuse stale counts.
4. **Safety margin is a single user setting, "Token Padding", default 64, range -2048..2048, applied only in TC** to whole-prompt counts (`power-user.js:119`, `index.html:4552`, `script.js:4856`, `5105`). CC has no padding: its budget is exactly context minus response, less a fixed 3-token reply primer (`openai.js:3982-3988`, `1210`).
5. **Content enters through seven doors, all funnelled into one keyed registry of "extension prompts"** with a position (before story string, after story string, in-chat at depth, or none), a depth, a role and a "scan for World Info" flag (`script.js:484-500`, `8926-8935`). Ordering between extensions is by **sorted key name**, which is why keys carry numeric prefixes such as `1_memory`, `2_floating_prompt`, `3_vectors`, `4_vectors_data_bank` (`script.js:3311-3313`, `authors-note.js:26`, `extensions/vectors/index.js:52-53`).
6. **Documents are text-only and reach the model only through retrieval or inline concatenation.** Uploaded files are converted to plain text in the browser (PDF via pdf.js, HTML via Readability, EPUB, Office via an optional server plugin) and stored as `.txt` (`chats.js:86-97`, `198-266`; `utils.js:2011-2120`). A file attached to a message is prepended in full to that message's text at generation time (`chats.js:508-528`, `script.js:4507`). Data Bank files (global, character, chat scopes) are **never** sent unless the Vector Storage extension is enabled, which chunks, embeds and retrieves them (`chats.js:1781-1788`; only consumer is `extensions/vectors/index.js:646`).
7. **World Info is the most elaborate subsystem:** keyword (or regex) activation over a configurable window of recent messages plus opt-in card fields, recursion with delay levels, probability, sticky/cooldown/delay timers, inclusion groups with scoring, eight insertion positions, and a **budget expressed as a percentage of the prompt budget with an optional absolute cap** (`world-info.js:4709-5272`, budget at `4736-4741`).
8. **When the budget overflows, the two modes drop different things.** TC: oldest chat messages first, after unpinned examples have already been reduced; depth injections are pre-allocated before history so they survive (`script.js:4878-4975`, `5093-5118`). CC: mandatory blocks are placed first; history is filled newest-first and stops at the first message that does not fit; depth injections are spliced *into* history before that fill, so a deep injection can be dropped with the old messages it sits among (`openai.js:810-877`, `1333-1343`, `1069-1075`). If CC mandatory blocks alone overflow, the user sees an error toast but the request is not aborted (`openai.js:1588-1606`, `script.js:5285-5307`).
9. **Inspection is built in but approximate.** Every generation stores an "itemized prompt" record (raw final prompt or message array, each component string, budget, padding, tokenizer name, preset name) per message in IndexedDB (`script.js:5340-5380`, `itemized-prompts.js:15-56`). The viewer recomputes token counts on open with the *current* tokenizer, shows a percentage breakdown, the raw prompt, and a **diff against the previous prompt** (`itemized-prompts.js:109-226`, `248-333`). Counts are never reconciled with the provider's reported usage; nothing in the client reads `prompt_tokens` (verified by grep).
10. **Best patterns for Odysseus:** derive context size and prompt template from the backend (`/props` `n_ctx` and chat-template hash, `textgen-settings.js:745-790`); prefer the serving backend's tokenizer; percent-of-context budgets with absolute caps; per-component token accounting; persisted per-request prompt snapshots with diff. **Worst patterns:** name-substring tokenizer guessing with silent fallbacks, character-based chunk sizes for embeddings, hardcoded 64/1024/0.75 constants inside the summarizer, and padding that only exists in one of the two modes.

---

## 1. Token counting

### 1.1 Tokenizer catalogue

The client enum lists 20 tokenizer IDs plus "best match" (`tokenizers.js:16-38`): none (estimate), GPT-2, OpenAI (tiktoken), Llama 1/2, NerdStash v1/v2 (NovelAI), "API current", Mistral v1, Yi, two remote API types (TC web UI, KoboldAI), Claude, Llama 3, Gemma, Jamba, Qwen2, Command-R, Nemo, DeepSeek, Command-A. The dropdown exposes these to TC users (`index.html:4524-4545`); the whole block carries `data-cc-null`, so it is hidden in CC mode (`index.html:4517`).

Server-side implementations (`src/endpoints/tokenizers.js`):

| Family | Library | Model file | Notes |
|---|---|---|---|
| OpenAI / GPT-2 | `tiktoken` | built-in encodings | Instances cached per model name (`:529-537`). |
| Llama 1/2, NerdStash v1/v2, Mistral v1, Yi, Gemma, Jamba | SentencePiece (`@agnai/sentencepiece-js`) | bundled under `src/tokenizers/*.model` (`:251-257`) | Load failure returns null and the count falls back to the byte estimate (`:366-383`). |
| Claude, Llama 3 | HF tokenizer JSON (`@agnai/web-tokenizers`) | bundled `claude.json`, `llama3.json` (`:258-259`) | |
| Command-R, Command-A, Qwen2, Nemo, DeepSeek | HF tokenizer JSON | **downloaded on first use** from a GitHub repo, gunzipped and cached under the data root's `_cache` (`:79-153`, `:260-264`) | Download can be disabled with `enableDownloadableTokenizers` in `config.yaml` (`:60`). **If the download fails, the Llama 3 tokenizer is used silently** (fallback argument at `:260-264`, logged only to the server console at `:146-148`). |

Every family exposes `/encode` and `/decode` routes, and the decode routes return per-token text chunks for visualisation (`:737-768`, chunk helpers at `:399-438`). The Token Counter extension uses these to show token boundaries for arbitrary text (`extensions/token-counter/index.js:13-29`).

### 1.2 Choosing the tokenizer

**TC mode ("Best match", `getTokenizerBestMatch`, `tokenizers.js:285-365`):**
1. NovelAI: by model substring (Clio → NerdStash, Kayra → NerdStash v2, Erato → Llama 3).
2. Kobold, TC web UI, Horde: if the backend is connected and no tokenizer error has been recorded this browser session, use the **backend's own tokenizer** (Kobold when its version check passed; for TC types in the remote list: ooba, Tabby, koboldcpp, llama.cpp, vLLM, Aphrodite (`:1213-1221`); ooba only when the status response advertised `x-supports-tokenization` (`textgen-settings.js:740-741`)). OpenRouter and DreamGen use the tokenizer named in the provider's model metadata.
3. Otherwise substring checks on the model ID (llama3, mistral, gemma, nemo, deepseek, yi, jamba, command-r/a, qwen2), defaulting to Llama 1/2.

**CC mode:** a separate name-based chain picks a tokenizer *model string* (`tokenizers.js:569-790`, summarised in the companion doc §3.4), and the server maps that string to a family by substrings (`src/endpoints/tokenizers.js:440-525`). Unknown names, including every custom endpoint whose model ID matches nothing, become `gpt-3.5-turbo`. Gemini is counted with Gemma's SentencePiece model (`:501-503`).

**Failure handling.** On a remote tokenization failure the client sets a session flag that removes the remote tokenizer from "best match", retries once with the new best match if the user is on "best match", and otherwise falls back to the byte estimate (`tokenizers.js:1019-1037`). Reconnecting to a backend that supports tokenization clears the flag (`:1222-1227`).

### 1.3 Remote tokenization adapters

`/api/tokenizers/remote/textgenerationwebui/encode` maps one request onto six backend dialects (`src/endpoints/tokenizers.js:1072-1137`): TabbyAPI `/v1/token/encode` (no BOS, no special tokens), koboldcpp `/api/extra/tokencount`, llama.cpp `/tokenize`, vLLM `/tokenize`, Aphrodite `/v1/tokenize`, ooba `/v1/internal/encode`. The response is normalised by trying several field names for the count and IDs (`:1128-1129`). KoboldAI Classic has its own route (`:1037-1070`). Each remote count is a network round trip per string, mitigated by the cache (§1.5).

### 1.4 How a CC message is counted

- Each `Message` is counted when created or modified: role plus content, plus `name` when set, plus serialised tool calls and any plaintext reasoning for tool-call messages (`openai.js:3558-3601`). Image, video and audio tokens are added by formula (companion doc §3.3).
- The client posts the message as a one-element array to `/api/tokenizers/openai/count?model=…` (`tokenizers.js:846-886`).
- **tiktoken families:** the server adds 3 tokens per message (4 for the legacy 0301 model), 1 per `name` field (−1 for 0301), and 3 tokens of reply priming per call, then counts every field value, including the role string (`src/endpoints/tokenizers.js:998-1021`).
- **All other families:** the server joins every field value of every message with blank lines and counts the result, with **no per-message overhead** (`:546-561`, `:392-397`).
- **Client correction:** unless the caller asks for a "full" count, the client subtracts 2 from the total (`tokenizers.js:884`). The Claude family is always "full" (`:861-863`). For tiktoken that turns the server's per-call priming into a rough per-message cost; for the non-tiktoken families it subtracts 2 from a count that never included overhead. This is an inconsistency, not a measured correction.
- **Plain strings** in CC (World Info, extension budgets) are counted as a single content-only message with `full = true` (`tokenizers.js:564-567`).
- **Tool schemas** are serialised and counted as one message, and that amount is reserved from the budget (`openai.js:1308-1316`).
- If anything throws on the server, it returns the byte estimate of the JSON body (`src/endpoints/tokenizers.js:1029-1034`).

### 1.5 Caching

- **Store:** one in-memory object keyed by chat ID, loaded from and saved to IndexedDB (`localforage` instance `SillyTavern_ChatCompletions`) (`tokenizers.js:157-199`, `893-912`). It is saved whenever the chat is saved (`script.js:9431-9433`). A debug function purges it (`tokenizers.js:190-199`, `1228`).
- **Key (TC):** tokenizer ID, 53-bit content hash, an optional hash of the remote model name, and the padding value (`tokenizers.js:476-486`; hash function `utils.js:522-539`).
- **Key (CC):** tokenizer model string plus the hash of the JSON-serialised message, so role and name changes produce new entries (`tokenizers.js:865-867`).
- **Observations:** the cache has no size bound or eviction; it grows with every distinct message and every model switch. Hash collisions are possible but unlikely at 53 bits. A synchronous, deprecated variant still issues blocking XHRs (`tokenizers.js:499-552`, `796-838`).

### 1.6 Padding and safety margins

| Mode | Margin | Where |
|---|---|---|
| TC | User setting `token_padding`, default 64, −2048..2048 (`power-user.js:119`, `index.html:4552`). Added to the count of the **whole assembled prompt** each time history or examples are tested against the budget (`script.js:4847-4857`, `5105`). | Can be negative, so users can reclaim space when their tokenizer over-counts. |
| CC | None configurable. Budget = context − max response (`openai.js:3982-3988`), minus 3 tokens of reply priming (`openai.js:1210`). | Inaccurate tokenizers translate directly into over-length requests. |
| CC "shadow" pass | When TC-style code runs during a CC generation with padding equal to the padding setting, the client switches to the byte estimate instead of the server counter (`tokenizers.js:451-454`). | The mode is inferred from the **numeric value** of the padding argument; an extension that happens to pass 64 gets the estimate. |
| NovelAI | Context clamped to 8192 per model, minus 10 tokens for Erato's special tokens, and clamped to the subscription tier (`script.js:5933-5953`). | Hardcoded vendor facts. |
| Summarizer | Hardcoded padding of 64 for its own prompt (`extensions/memory/index.js:791`); 960 tokens for the Extras source; 75% of WebLLM's context when no override is set (`:62-75`). | See §2.8. |

### 1.7 Where counts are shown

- **Per message:** optional `message_token_count_enabled` (default off, `power-user.js:199`) stores a count in the message's extras after generation or edit (`script.js:3697-3699`, `5888-5889`, `6686-6713`) and shows it with the generation timer (`script.js:2644-2645`).
- **Prompt Manager (CC):** per-block token counts and total, with warnings when history is starved (companion doc §4.2).
- **"Last in context" marker:** after each generation the oldest message that made it into the prompt gets a CSS class and its index is written to chat metadata (`script.js:6083-6101`), so users can see where history was cut.
- **Itemized prompt viewer:** see §3.6.
- **Token Counter extension:** ad-hoc counting and token-boundary display for pasted text (`extensions/token-counter/index.js:13-29`).
- **Macros:** `{{maxPrompt}}`, `{{maxContext}}` and `{{maxResponse}}` expose the live budget to prompt text (`macros.js:643-648`).

---

## 2. Bringing content in

### 2.1 The extension prompt registry (the common funnel)

Every non-chat content source writes into `extension_prompts`, a dictionary keyed by a module name (`script.js:8926-8935`). Each entry has:

- `value` (text), `position` (`NONE` −1, `IN_PROMPT` 0 = after the story string, `IN_CHAT` 1 = at depth, `BEFORE_PROMPT` 2 = before the story string; `script.js:484-489`),
- `depth` (0..`MAX_INJECTION_DEPTH` = 10000, `script.js:500`),
- `role` (system, user, assistant; `script.js:494-498`),
- `scan` (whether World Info should scan this text; consumed at `world-info.js:4719-4726`),
- an optional async `filter` that can suppress it per generation.

Retrieval joins every matching entry, **sorted by key**, with newlines, then applies macro substitution (`script.js:3301-3327`). That sort is the only inter-extension ordering mechanism, hence the numeric key prefixes. Fixed keys for core features live in `public/scripts/constants.js:48-56` (story string, quiet prompt, character depth prompt, per-depth/per-role World Info buckets, World Info outlets).

CC maps the known keys onto Prompt Manager identifiers (`summary`, `authorsNote`, `vectorsMemory`, `vectorsDataBank`, `smartContext`) and any unknown `BEFORE_PROMPT`/`IN_PROMPT` key onto an auto-generated identifier, so the user can reposition, re-role or move each into chat at a depth (`openai.js:1388-1488`). TC concatenates the before/after groups into the story string's `anchorBefore`/`anchorAfter` slots (`script.js:4700-4720`).

### 2.2 Message attachments and file conversion

- **Upload path** (`chats.js:198-266`): media (image, video, audio) are stored as files and recorded under the message's media list for inlining or captioning. Everything else is converted to text if a converter exists, base64-encoded and uploaded as `<timestamp>_<hash>.txt`; the message records URL, size and name.
- **Converters** are a MIME-type table with wildcard support and a public `registerFileConverter` hook for extensions (`chats.js:86-145`, `1889-1901`):
  - PDF: pdf.js in the browser, page text items joined with spaces (`utils.js:2029-2050`). No OCR, no layout.
  - HTML: sanitised with DOMPurify, then Mozilla Readability, falling back to raw text content (`utils.js:2011-2027`, `2052-2057`).
  - Markdown: post-processed to text (`utils.js:2064-2068`).
  - EPUB: epub.js, chapter by chapter (`utils.js:2070-2100`).
  - DOCX/XLSX/PPTX/ODF: only if the optional server plugin at `/api/plugins/office` answers its probe (`utils.js:2102-2120`).
- **Size limit:** 350 MB for non-media files, hardcoded (`chats.js:76`, `329-340`).
- **Prompt injection:** during generation every message's file texts are fetched and **prepended in full** to the message text, and their combined length is recorded so later stages can strip them (`chats.js:508-528`, called from `script.js:4507`). There is no per-file token check; a large file simply consumes history budget, and in TC the oldest-first trimming may then drop the message that carried it. With Vector Storage "files" enabled, files over a size threshold (KB) are instead chunked and only the top chunks are prepended (§2.4).

### 2.3 Data Bank and scrapers

- **Scopes:** global (extension settings), character (extension settings keyed by avatar) and chat (chat metadata) (`chats.js:77-81`, `1781-1815`). Each attachment can be disabled without deletion (`chats.js:1228-1252`).
- **Ingest sources** are pluggable "scrapers" registered in a `ScraperManager` (`scrapers.js:30-92`): Notepad (typed text), Web (server-side fetch through `/api/search/visit`, `scrapers.js:141-215`), File, MediaWiki, Fandom, YouTube transcripts (`scrapers.js:94-581`). Slash commands (`/db`, `/db-add`, `/db-get`, …) expose the Data Bank to scripts (`extensions/attachments/index.js:275-400`).
- **Only Vector Storage reads the Data Bank** (verified: `getDataBankAttachments` is imported only by `extensions/vectors/index.js` and the attachments UI). Without that extension enabled, Data Bank content never reaches the model.

### 2.4 Vector Storage (RAG)

Settings live in one object with defaults (`extensions/vectors/index.js:58-120`). The extension is a **generation interceptor** declared in its manifest (`manifest.json:8`), so it runs before World Info with the chat array and prompt budget (`extensions.js:2024-2049`, called at `script.js:4564`).

| Concern | Chat memory | Message files | Data Bank | World Info |
|---|---|---|---|---|
| Enable | `enabled_chats` | `enabled_files` | `enabled_files` | `enabled_world_info` (+ `enabled_for_all`) |
| Chunk size | `message_chunk_size` 400 chars (0 = whole message) | `chunk_size` 5000 chars | `chunk_size_db` 2500 chars | one entry = one vector |
| Chunk only if larger than | n/a | `size_threshold` 10 KB | `size_threshold_db` 5 KB | n/a |
| Overlap | n/a | `overlap_percent` 0 | `overlap_percent_db` 0 | n/a |
| Retrieve | top `insert` 3 | top `chunk_count` 2 per file | top `chunk_count_db` 5 across all | top `max_entries` 5 |
| Query text | last `query` 2 messages | same | same | same |
| Output | removes the hits from chat and injects them via `template` "Past events: {{text}}" at `position`/`depth` 2; the last `protect` 5 messages are never moved | chunks prepended to the carrying message | `file_template_db` at `file_position_db`/`file_depth_db` 4/role | forces activation through World Info |

Sources: settings `:58-120`; chunking `:283-319`, `:727-774`; sync `:440-554`; files and Data Bank `:576-706`; chat rearrangement `:776-863`; query text `:901-928`; World Info `:1623-1725`. Size units in the UI are labelled "chars" (`settings.html:323-326`, `450-453`).

**Chunking** is recursive over a delimiter list (an optional user delimiter, then blank line, newline, space, empty string) with optional "only split on my delimiter" mode; overlap is trimmed to sentence boundaries (`:283-291`, `:757-760`, `:879-891`). **Optional pre-summarisation** can replace each message with an LLM summary before embedding, with a length threshold and retry count (`:77-83`, `:496-507`).

**Embedding sources** (backend `SOURCES`, `src/endpoints/vectors.js:22-43`): local Transformers.js, OpenAI-compatible (OpenAI, Mistral, TogetherAI, ElectronHub, OpenRouter, Chutes, NanoGPT, SiliconFlow, Workers AI), Google AI Studio and Vertex, Cohere (query vs document mode), NomicAI, Ollama, llama.cpp, vLLM, Extras, and browser-computed WebLLM or koboldcpp embeddings passed in by the client (`:54-97`). Server batches are fixed at 10 texts (`:108-110`).

**Storage and query.** One `vectra` local index per source / collection / embedding model (`src/endpoints/vectors.js:288-318`), so switching the embedding model starts a fresh index rather than mixing vector spaces. Items are keyed by content hash; synchronisation inserts new hashes and deletes vanished ones (`extensions/vectors/index.js:463-534`). Query returns top-K then filters by `score_threshold` 0.25 (`src/endpoints/vectors.js:385-393`); multi-collection query merges, sorts by score, thresholds and truncates to K (`:407-423`).

**Relative to the owner's rule:** chunk sizes are in characters, not tokens of the embedding model, and nothing checks the embedding model's input limit. A 5000-character chunk can exceed small embedding models' windows. The retrieved text is also not budget-checked before injection; it competes with history afterwards.

### 2.5 World Info (lorebooks)

**Global settings** (`world-info.js:69-82`, defaults): scan depth 2 messages, budget 25% of the prompt budget, budget cap 0 (none), recursion off, max recursion steps 0 (unlimited), min activations 0, case-insensitive, substring matching, include speaker names in the scan text, insertion strategy "character first". The budget is reset to 25 if a stored value exceeds 100 (`:946-948`). Scan depth is bounded by `MAX_SCAN_DEPTH` 1000 (`:98`, `:290-293`).

**Entry schema** is declared once, with type and default per field, and the "new entry" template is derived from it (`world-info.js:4082-4129`). Notable fields: primary and secondary keys with four logic modes (AND ANY, NOT ALL, NOT ANY, AND ALL; `:33-38`); `constant`; `vectorized`; `order`; `position`; `depth` and `role` for in-chat placement; per-entry overrides of scan depth, case sensitivity, whole-word matching and group scoring; `probability`; `sticky`, `cooldown`, `delay` (timed effects measured in messages); `excludeRecursion`, `preventRecursion`, `delayUntilRecursion` (levels); inclusion `group`, `groupWeight`, `groupOverride`; opt-in scanning of persona, character description, personality, depth prompt, scenario and creator notes; character and tag filters; generation-type triggers; and an "outlet" name.

**Sources and ordering** (`getSortedEntries`, `world-info.js:4590-4640`): chat-bound lore first, then persona lore, then global and character lore interleaved by the chosen strategy (evenly, character first, global first), each sorted by descending `order` (`:4608-4625`).

**Scan text** (`WorldInfoBuffer.get`, `world-info.js:276-326`): the most recent N messages (entry override or global depth), joined with a marker character so regex keys can anchor on message starts; plus any opted-in card fields; plus extension prompts flagged `scan` (Author's Note, character depth prompt, summaries, retrieved vectors); plus the recursion buffer. Keys can be JavaScript regex literals, which override case and whole-word options (`:337-366`). Keys and contents are macro-substituted before use (`:4900-4903`, `:5061`).

**Activation loop** (`checkWorldInfo`, `world-info.js:4709-5222`):
1. Compute budget = round(percent × prompt budget / 100), then clamp to the cap if set (`:4736-4741`). The prompt budget passed in is context minus response (`script.js:4560`, `4635`).
2. Per pass, skip disabled entries, entries filtered by trigger, character or tag, entries suppressed by delay or cooldown, and recursion-gated entries; activate decorated (`@@activate`), externally forced (vectors), constant and sticky entries outright; otherwise evaluate primary then secondary keys (`:4777-4963`).
3. Order candidates sticky-first then by sorted position, apply inclusion-group filtering, roll probability (sticky entries do not re-roll), then add content while the **running token count of all activated text stays under budget**. Entries flagged `ignoreBudget` still get in after overflow (`:4967-5076`).
4. Decide whether to loop again: recursion (if enabled and budget not overflowed), min-activations widening of the scan window one message at a time up to a max depth, or the next delayed-recursion level (`:5096-5132`). A per-pass event lets extensions alter state, budget and next step (`:5146-5182`).
5. Bucket activated entries by position: before or after character definitions, top or bottom of the examples, top or bottom of Author's Note, at depth (grouped by depth and role), or named outlets for use through the `{{outlet::name}}` macro (`:5184-5254`; positions enum `:855-864`; macro `macros.js:668`). World Info at depth becomes one extension prompt per (depth, role) pair (`script.js:4664-4676`).

**Overflow:** the first entry that would cross the budget sets an "overflowed" flag; further non-exempt entries are skipped and recursion stops. An optional toast reports it (`world-info.js:5063-5074`). Because candidates are sorted by `order`, lower-order entries are what gets dropped.

### 2.6 Author's Note and character depth prompt

- **Author's Note** is per chat (stored in chat metadata: text, interval, depth, position, role; `authors-note.js:30-36`) with global defaults of depth 4 and position "in chat" (`:272-296`). It is inserted only every N user messages (`:345-362`). A per-character note can replace, precede or follow it (`:364-381`). Its key `2_floating_prompt` sorts after the summary on purpose (`:26`). World Info can push entries to its top or bottom (`world-info.js:5259-5263`), and the persona description can be placed there too (`script.js:3211-3220`).
- **Character depth prompt** is a card extension field injected at its own depth and role (`script.js:4472-4486`); in groups, one per member (`script.js:4476-4480`).

### 2.7 Character card, persona and chat overrides

- Card fields are resolved lazily per generation: persona, system prompt and post-history instructions (each only when "prefer character" toggles are on), depth prompt, creator notes, description, personality, scenario, example dialogue, greetings (`script.js:3402-3475`). Scenario, example dialogue and system prompt can be **overridden per chat** via chat metadata (`script.js:3415`, `3445`, `3451`), and group chats can override the first four (`:3431-3453`).
- Persona description positions: in the story string, top or bottom of Author's Note, at a depth with a role, or none (`personas.js:88-97`; applied at `script.js:3203-3225`).

### 2.8 Summarize extension (memory)

- Produces a rolling summary stored on chat messages and injected as `1_memory` with template "[Summary: {{summary}}]", position after the story string, depth 2 when in chat (`extensions/memory/index.js:101-139`, `964-965`).
- Sources: the main API, Extras or in-browser WebLLM. Three prompt builders: the normal generation pipeline (a quiet prompt), or a **raw** prompt built only from unsummarised messages plus the previous summary, in blocking or non-blocking variants (`:95-99`, `:761-825`).
- Raw mode fills messages oldest-to-newest after the last summary until the source's prompt budget (including a hardcoded 64 padding) is reached, with an optional max-messages-per-request cap (`:785-819`).
- **Good pattern:** "auto" buttons compute the summary interval and word target from **measured tokens-per-word on the current chat** and the actual prompt budget, rather than fixed constants (`:170-244`).
- **Hardcoded:** a 960-token budget for the Extras source, 75% of WebLLM's context when no override is given (`:62-75`). The Extras branch tests `extension_settings.source` rather than `extension_settings.memory.source` (`:70`), which appears to be a bug: that branch is likely never taken.

### 2.9 Images and other media

- **Inline:** images attached to messages are sent as multimodal content only when inlining is enabled and the model passes the capability check (companion doc §5.1; `openai.js:937-1004`), with per-provider cost formulas.
- **Captioning instead:** the Caption extension describes an image with a multimodal model and writes the caption into the message text using a template, default "[{{user}} sends {{char}} a picture that contains: {{caption}}]", with an optional review step (`extensions/caption/index.js:20`, `101-128`, `136-175`). Media titles can also be appended to message text at prompt time (`script.js:4509-4522`). This is the text-only fallback for models without vision.

### 2.10 Other prompt-time transforms

- **Regex scripts** can rewrite user input, AI output, reasoning and World Info only in the prompt (`isPrompt`), with depth awareness (`script.js:4503-4506`, `world-info.js:5195`).
- **Hidden messages** (`is_system`) are excluded from the prompt unless they carry tool invocations (`script.js:4496`); users hide ranges manually (`chats.js:147-176`).
- **Reasoning** from earlier turns can be re-added to history up to a limit (`script.js:4531-4557`).

---

## 3. Presentation to the AI

### 3.1 Pipeline overview

```mermaid
flowchart TD
    A[Generate called] --> B[Card fields, persona, chat overrides]
    B --> C[Depth prompts registered<br/>character / group]
    C --> D[Core chat: drop hidden, prompt-only regex,<br/>prepend attached file text, titles, reasoning]
    D --> E[Budget = context - response]
    E --> F[Generation interceptors<br/>Vector Storage: files, Data Bank, chat recall, vector WI]
    F --> G[Author's Note register]
    G --> H[World Info scan<br/>budget = % of E, capped]
    H --> I[WI at depth / outlets / AN top-bottom registered]
    I --> J[Persona description registered]
    J --> K{API}
    K -->|Text Completion| L[System prompt + Handlebars story string<br/>with anchors, WI, card fields, examples]
    L --> M[Instruct wrapping of story string and each message]
    M --> N[Depth injections spliced into chat<br/>post-history instruction appended]
    N --> O[Fill: injections first, then history newest-first,<br/>then examples; padding added]
    O --> P[Trim loop: drop examples, then oldest messages]
    P --> Q[Combine to one string; events may replace it]
    K -->|Chat Completion| R[Map extension prompts to Prompt Manager blocks]
    R --> S[Place mandatory blocks; reserve control prompts, tools]
    S --> T[Splice depth injections into message list]
    T --> U[History newest-first until budget; examples before or after]
    U --> V[Optional squash; PROMPT_READY event]
    Q --> W[Itemized prompt snapshot stored]
    V --> W
    W --> X[Backend request]
```

### 3.2 Common front half (both modes)

In order, inside `Generate` (`public/script.js:4290` onward):

1. Card fields are read (`:4460-4470`) and character or group depth prompts registered (`:4472-4486`).
2. The core chat is built: hidden messages removed, prompt-only regex applied, attached file text prepended, media titles appended, reasoning re-attached (`:4494-4557`).
3. The prompt budget is computed as context minus response (`:4560`; `getMaxPromptTokens` at `:5981-5986`).
4. Generation interceptors run with the chat and budget; Vector Storage edits the chat array in place and registers its injections (`:4562-4573`).
5. Horde and CFG adjust the budget (`:4575-4604`).
6. Author's Note is registered (`:4619`), the quiet prompt is temporarily exposed for World Info scanning, World Info runs (`:4622-4636`), example-message World Info is merged (`:4638-4654`), depth World Info and outlets are registered (`:4662-4679`), and the persona description is registered (`:4684`).

### 3.3 Text Completion back half

1. **System prompt** from the selected system-prompt preset, optionally replaced by the card's (`script.js:4686-4697`).
2. **Story string:** the context template is a Handlebars template rendered with description, personality, persona, scenario, system, names, World Info before/after, the two anchor groups and the formatted examples; leftover `{{macros}}` are then substituted (`script.js:4699-4722`; `power-user.js:2234-2269`). The default template orders anchor-before, system, WI-before, description, personality, scenario, WI-after, persona, anchor-after (`default/content/presets/context/Default.json`). A validator warns once per template hash when a provided field is not referenced (`power-user.js:2277-2300`).
3. **Instruct wrapping:** the story string gets the preset's story-string prefix and suffix (`instruct-mode.js:478-503`). Each chat message gets input/output/system sequences and suffixes, with special first and last sequences, optional names, and macros in sequences (`instruct-mode.js:387-459`). Presets ship as JSON files for common chat formats (`default/content/presets/instruct/`).
4. The story string can instead be injected **in chat** at a depth and role (`script.js:4725-4735`).
5. Depth injections are spliced into the chat, grouped per depth in the order system, user, assistant (`script.js:5628-5676`). The post-history instruction is appended as a final user turn (`script.js:4747-4765`).
6. **Fill** (`script.js:4870-4975`): start from the token count of story string plus fixed pieces, **with padding** (`:4847-4857`); add injected messages first ("if it doesn't fit, user shot himself in the foot", `:4878-4899`); then history newest-first until the next message would reach the budget (`:4901-4926`); then the user-alignment message; then as many unpinned examples as still fit (`:4957-4970`).
7. **Trim loop** (`script.js:5093-5124`): if the assembled prompt (with padding) is still over budget, remove one example, recount, repeat; once examples are exhausted remove the oldest message; repeat until it fits or nothing is left. The story string is never trimmed.
8. **Combine** into one string: extension prompts attached to each message, chat separator and preamble, then the story string, examples, messages and any continuation text, with optional newline collapsing (`script.js:5182-5204`). Subscribers to `GENERATE_BEFORE_COMBINE_PROMPTS` receive every component and may return a replacement prompt (`:5208-5237`); `GENERATE_AFTER_COMBINE_PROMPTS` can edit the final string (`:5240-5244`).

**Template derivation from the backend** (`textgen-settings.js:735-790`; `chat-templates.js:120-200`). For koboldcpp and llama.cpp, ST queries the server's `/props` (`src/endpoints/backends/text-completions.js:234-265`), which returns the model's Jinja chat template and default generation settings. Three independent opt-in toggles (all default off, `power-user.js:259-261`):
- **context size derived:** set the context slider to the server's `n_ctx`;
- **instruct derived / context derived:** pick presets by an exact SHA-256 of the chat template, then by substring heuristics (ChatML, Harmony, Moonshot), and remember user bindings per model name and per template hash (`model_templates_mappings`).
Instruct presets can also auto-select by a per-preset model-ID regex (`instruct-mode.js:236-296`).

### 3.4 Chat Completion back half

The companion doc §4.2 gives the full algorithm; the additional points are:

- Extension prompts with `BEFORE_PROMPT`/`IN_PROMPT` positions become Prompt Manager blocks placed relative to `main` (start or end) unless the user moved them; the Prompt Manager can override each block's position, depth, order and role (`openai.js:1139-1149`, `1388-1488`).
- In-chat injections combine Prompt Manager prompts set to "absolute" position with `IN_CHAT` extension prompts. Per depth, groups are processed by descending `injection_order`; extension prompts join the default order group 100; within a group, roles go system, user, assistant, each joined into one message (`openai.js:810-877`).
- World Info text is wrapped by a user-editable format string (`openai.js:789-801`), as are scenario and personality.
- The fixed 3-token primer, mandatory blocks, control prompts, tool schemas and continue message are reserved before history (`openai.js:1210-1331`).

### 3.5 Macros

- **Legacy engine** (default): a fixed pipeline of regex replacements: legacy angle-bracket names, dice, instruct-sequence macros, variables, newline/trim/noop/input; then every environment variable (user, char, group, card fields, model, plus extension-registered macros); then post-environment macros (budget numbers, last message and swipe IDs, time and date, comments, `reverse`, `outlet`, time difference, banned words, random and pick) (`macros.js:610-700`; environment built at `script.js:2831-2958`).
- **Experimental engine** behind a toggle: lexer, parser and CST walker with scoped and conditional macros, flags, variable shorthands, nesting and diagnostics (`public/scripts/macros/engine/*`; switch at `script.js:2995-2998`). The legacy path detects these syntaxes and offers onboarding (`script.js:2849-2862`).
- Macro substitution happens at many points (card fields, World Info keys and content, extension prompt retrieval, templates), not once at the end. The value of `{{original}}` is substituted only once per call to prevent duplication (`script.js:2866-2876`).

### 3.6 Inspection tooling

- **Snapshot per generation:** after assembly and before sending, ST records the raw prompt (string or message array), message ID, every extension prompt and the joined in-chat injections, the summary, Author's Note, vectors and Data Bank strings, World Info, story string, anchors, examples, history string, bias, final prompt, card fields, prompt budget, padding, API, instruction text, persona, tokenizer name, preset name, and message and example counts (`script.js:5340-5373`). For CC it also stores the per-category token counts from the Prompt Manager (`script.js:5988-6010`). Records are kept per chat in IndexedDB (`SillyTavern_Prompts`) and saved with the chat (`itemized-prompts.js:15-56`, `script.js:9433`); swaps and deletions keep them aligned with messages (`itemized-prompts.js:365-399`).
- **Viewer:** clicking a message's prompt icon renders a template with the breakdown and percentages (`itemized-prompts.js:109-226`, `248-268`, `335-350`). It can show the raw prompt, copy it, and **diff it against the previous generation's prompt** (`itemized-prompts.js:268-290`, `292-331`).
- **Limitations:** TC counts are recomputed when the viewer opens, using the tokenizer selected *now* (`itemized-prompts.js:204-214`), so they can differ from what was used at send time. Only the snapshot's text is stored, not the sampler parameters or the provider request body. CC raw prompts are flattened to content strings for display and diff, losing roles (`itemized-prompts.js:261`). Provider usage is never recorded.
- **Other:** `console_log_prompts` logs every final prompt and enables `ChatCompletion` logging (`script.js:5330-5332`, `openai.js:1564`); `CHAT_COMPLETION_PROMPT_READY` and the TC combine events let extensions observe or edit the final payload (`openai.js:1615-1618`).

### 3.7 What is dropped first when the budget overflows

| Order | Text Completion | Chat Completion |
|---|---|---|
| Never dropped | Story string (system, card fields, WI before/after, anchors); pinned examples; depth injections that fit at pre-allocation | Mandatory blocks (WI, main, card fields, persona, enabled Prompt Manager prompts, relative extension prompts), control prompts, tool schemas; pinned examples |
| Bounded separately | World Info by its own percentage budget and cap; vectors by top-K | Same |
| First dropped | Unpinned example dialogues, one at a time | Unpinned examples fill only leftover budget after history |
| Then | Oldest chat messages | Oldest chat messages, including any depth injections spliced among them; tool-call groups all or nothing |
| On total failure | Silent: prompt may still exceed budget with an empty history | Error toast and Prompt Manager message; request still sent with what was assembled |

---

## 4. Patterns and anti-patterns against the owner's rule

| Area | Follows the rule | Breaks or bends it |
|---|---|---|
| Context size (TC) | User setting; optional derivation from llama.cpp/koboldcpp `n_ctx` (`textgen-settings.js:770-781`); unlock to 512K (`power-user.js:82-86`) | Default 2048 (`script.js:617`); NovelAI per-model clamps in code (`script.js:5933-5953`) |
| Tokenizer | Backend tokenizer preferred; user can override in TC; downloadable tokenizers configurable | Name-substring guessing; silent fallback to Llama 3 or bytes/3.35; no user override in CC; no calibration from usage |
| Safety margin | TC padding is a user setting, may be negative | Absent in CC; summarizer pads 64 in code; value-based mode inference |
| World Info budget | Percent of the actual prompt budget, plus optional absolute cap, plus per-entry exemption | Default 25% is fixed rather than adaptive |
| Summaries | Auto-tune from measured tokens-per-word and real budget | 960-token Extras budget, 0.75 WebLLM factor, 64 padding in code |
| Retrieval | Top-K, thresholds, depths, templates all settings; per-model index separation | Chunk sizes in characters; embedding input limit never checked; fixed server batch of 10 |
| Templates | Derived from backend chat template hash, with user bindings | Hash table and substring heuristics maintained in code |
| Files | Converter registry extensible | 350 MB limit hardcoded; no per-file token guard; Office needs a plugin |
| Injection depth | Per-prompt depth, role and order | Fixed `MAX_INJECTION_DEPTH` 10000 iterated per generation with async lookups per depth and role (`script.js:5633-5671`, `openai.js:819-870`) |

---

## 5. Lessons for Odysseus-Theseus

These map to Phase 7 ("inspect prompt composition, variables, history, retrieval, tool schemas, budgets and final requests … requests can be inspected and reproduced; resources can be edited and versioned").

### Adopt

1. **One context-assembly record per request, persisted.** Store, per turn: the ordered list of blocks with source (system, persona, lore entry ID, retrieval chunk ID and score, summary version, tool schema, history range), position, role, token count, and why each optional block was included or dropped. Add the final provider payload (redacted), sampler parameters, model, tokenizer used, budget, margin, and the provider's reported usage. ST's itemized prompt shows the value of this; Odysseus should make it complete and exact rather than recomputed later.
2. **Diff against the previous request.** ST's prompt diff is cheap and very useful for debugging drift in templates, lore and retrieval. Diff the structured record (per block), not only the flattened text, so role changes are visible.
3. **A single keyed injection registry** with position, depth, role, order and a "visible to activation scanning" flag is a clean extension seam. Replace ST's sort-by-key-name with an explicit numeric order field.
4. **Prefer the serving backend's tokenizer and capabilities.** Ask the backend (llama.cpp `/tokenize` and `/props`, vLLM `/tokenize`, provider `count_tokens` APIs) for counts, context size and chat template; fall back to bundled family tokenizers; then to a byte estimate. Record which tier was used in the request record.
5. **Calibrate with real usage.** After each response, compare the estimate with the provider's `prompt_tokens` and keep a per-model correction ratio. Use it to size the safety margin automatically, with a user override. ST never does this.
6. **Budgets relative to the real window, with caps.** World Info's "percent of prompt budget, optional absolute cap, per-item exemption" is a good template for lore, retrieval, tool output and summaries in Odysseus.
7. **Reserve mandatory pieces first, then fill history newest-first, with atomic tool-call groups,** and fail loudly (abort, not just warn) when mandatory pieces alone overflow. Decide explicitly, as a setting, whether depth injections are protected like TC or droppable like CC.
8. **Derive tuning from measurements.** The summarizer's "auto" buttons (measured tokens per word, actual budget) are the right shape for any interval or size heuristic.
9. **Index per embedding model** and key items by content hash with incremental sync, as ST does.
10. **Pluggable converters and scrapers** behind small registries (MIME → converter, ID → scraper) keep document ingestion extensible.

### Avoid

1. **Silent tokenizer substitution.** Falling back from Qwen to Llama 3, from an unknown model to `gpt-3.5-turbo`, or to bytes/3.35 without telling the user makes every budget wrong in a way nobody can see. Surface the tier and the fallback reason.
2. **Mode-specific margins.** One margin policy should apply to every request path.
3. **Character-based chunking for embeddings.** Size chunks in the embedding model's tokens and validate against its declared input limit.
4. **Constants inside features** (64-token padding, 960-token budgets, 0.75 factors, 350 MB limits, fixed batch sizes). Make them settings or derive them from the model or backend.
5. **Recounting at view time.** Store the counts used for the decision alongside the request.
6. **Unbounded caches.** ST's token cache has no eviction; use an LRU or tie lifetime to the conversation.
7. **Inferring behaviour from argument values** (ST's padding-equals-setting check) instead of an explicit mode parameter.
8. **Feature data reachable only through one optional extension.** Data Bank documents do nothing unless Vector Storage is on, which is not obvious to users. Odysseus should show, per attached resource, whether and how it reaches the model.

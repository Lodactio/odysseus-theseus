# Deep Research Baseline Inventory (Campaign #290, Slice 1)

- **Date:** 2026-12-29
- **Pinned revision:** `b2f4074116c96528e0417e41b95335bf30b54ed7` (`dev`, base of `dev-deep-research`)
- **Standing:** Campaign #290 Slice 1 baseline inventory (criterion 1). Describes current implementation only; fixes belong in Slices 2–7.
- **Related artifacts:**
  - Parent issue: [#290](https://github.com/Lodactio/odysseus-theseus/issues/290)
  - Sanitized deterministic fixture: [`tests/fixtures/deep_research/baseline_observed_failures.json`](../../../tests/fixtures/deep_research/baseline_observed_failures.json)
  - Baseline regression tests: [`tests/test_deep_research_baseline_fixtures.py`](../../../tests/test_deep_research_baseline_fixtures.py)
  - Cross-campaign structural fixture (#291 C10, source `b063572e` / fixture `32b65fbe`): [`#290#issuecomment-8195376621`](https://github.com/Lodactio/odysseus-theseus/issues/290#issuecomment-8195376621), [`#290#issuecomment-8202782327`](https://github.com/Lodactio/odysseus-theseus/issues/290#issuecomment-8202782327)
  - Prior rendered capture before serialization: [`#290#issuecomment-8143666723`](https://github.com/Lodactio/odysseus-theseus/issues/290#issuecomment-8143666723)
  - Account-isolation maintenance (kept separate): draft PR `#297` (`research-account-isolation`)

No private logs, real user queries, or real user URLs are included. Fixtures use `.invalid` domains (`vendor.invalid`, `other-region.invalid`, `malformed.invalid`, `blocked.invalid`), fictional place names (`Northern Island` / `Southern Island`), one generic synthetic `.gov` URL (`https://agency.gov/report`) solely to exercise the `.gov` branch of `assess_source`, and one synthetic query phrase (`"San Francisco ferry schedule 2026"`).

## 1. Prompt Roles (7 Core Roles; 8 Table Rows; 9 Captured Stage Calls) & Parsers

The 7 core prompt roles are `plan`, `classify_category`, `action_plan` (with `query_gen` / `SMALL_MODEL_QUERY_GEN_PROMPT` as the fallback query-array path, giving 8 rows below), `extract`, `synthesize`, `stop_check`, and `final_report` (whose `< 400`-word expansion retry adds a 9th captured stage call, `final_report_expand`, in `tests/fixtures/deep_research/baseline_observed_failures.json`).

All stage calls invoke `DeepResearcher._llm` (`src/deep_research.py:794-820`), which delegates to `src.llm_core.llm_call_async` and runs `strip_thinking(response)`. When a stage passes `timeout=None`, `_llm` falls back to `background_llm_timeout(60, self.llm_endpoint)` where `DEFAULT_BACKGROUND_SECONDS = 180` (`src/llm_timeouts.py:34`) — resolving to `180s` remote / `360s` local under default settings.

| Stage | Prompt owner | Caller (`src/deep_research.py`) | Roles | `untrusted_context_message` | Hardcoded options | Parser & noted risk |
| --- | --- | --- | --- | --- | --- | --- |
| `plan` | `RESEARCH_PLAN_PROMPT` (`:108`) | `_create_plan` (`:846-871`) | `["user"]` | No | `temp=0.3`, `max_tokens=1024`, `timeout=planning_timeout(90)`, `thinking_mode=None` | `_parse_json_object` (`:2145-2161`); greedy `{[\s\S]*}` regex (`:2154`) |
| `classify_category` | Inline prompt (`:879`) | `_classify_category` (`:873-917`) | `["user"]` | No | `temp=0`, `max_tokens=20`, `timeout=quick_llm_timeout(15)` (`60.0s` local default: `30s * 2.0`), `thinking_mode="off"` | First-word check then substring scan of `CATEGORY_PROMPTS` (`:911-913`); `general` returns `None` (`:914,:917`) |
| `action_plan` | `RESEARCH_ACTION_PROMPT` (`:163`) | `_plan_research_actions` (`:1003-1057`) | `["user"]` | No | `temp=0.25`, `max_tokens=1536`, `timeout=query_timeout(120)`, `thinking_mode=None` | `parse_research_actions` (`src/research_navigator.py:60-101`) + `_normalize_research_actions` (`:1059-1132`) |
| `query_gen` | `QUERY_GEN_PROMPT` (`:131`) / `SMALL_MODEL_QUERY_GEN_PROMPT` (`:151`) | `_generate_queries` (`:922-1001`) | `["user"]` | No | `temp=0.5`, `max_tokens=4096` (512 small), `timeout=query_timeout(120)`, `thinking_mode=None` | `_parse_json_array` (`:2086-2143`); last-resort fallback harvests quoted strings from first `[` (`:2133-2140`) |
| `extract` | `EXTRACTOR_SYSTEM` (`src/goal_based_extractor.py:6`) | `_fetch_and_extract` (`:1475-1653`) | `["user", "user"]` | **Yes** (`"webpage"` at `:1550`) | `temp=0.2`, `max_tokens=2048`, `timeout=extraction_timeout(90)`, `thinking_mode=None` | `_parse_json_object` (`:1568`); on parse failure (`:1619-1653`), returns raw text as `evidence`/`summary` with `status="ok"` (`:1631`), `og_image` (`:1645`), and `"rational": "LLM extraction (raw)"` (`:1650`) |
| `synthesize` | `SYNTHESIZE_PROMPT` (`:210`) | `_synthesize` (`:1936-1969`) | `["user"]` | No (`{new_findings}` / `{report}` embedded directly) | `temp=0.3`, `max_tokens=max_report_tokens` (default `16384`), `timeout=_heavy_generation_timeout()` (`819.2s` at default), `max_retries=1`, `thinking_mode=None` | Raw text replaces `evolving_report`; window capped at last `synthesis_window=10` findings (`:1940-1942`); `_format_findings` prefers `summary` over `evidence` (`:2163-2174`, line `:2172`) |
| `stop_check` | `STOP_PROMPT` (`:240`) | `_should_stop` (`:1974-2003`) | `["user"]` | No | `temp=0.1`, `max_tokens=128`, `timeout` omitted (`_llm` falls back to `background_llm_timeout(60)` -> `180s` remote / `360s` local default), `thinking_mode=None` | Binary `answer.startswith("YES")` (`:1998`); returns `False` on error |
| `final_report` | `FINAL_REPORT_PROMPT` (`:271`) + `CATEGORY_PROMPTS` (`:365`) | `_final_report` (`:2008-2059`) | `["user"]` (`final_report_expand` adds `assistant` + `user`) | No | `temp=0.3` (expand `0.4`), `max_tokens=max_report_tokens`, `timeout=_heavy_generation_timeout()`, `max_retries=1`, `thinking_mode=None` | Mandates `"MINIMUM 1500 words"` (`:289`); `< 400` words triggers expansion pass (`:2031-2053`) targeting `"at least 1000 words"` (`:2044`) |

Cross-check with `#291`: matches the exact structural observation that **0** `system` messages are emitted and **only `extract`** wraps untrusted evidence via `untrusted_context_message("webpage", content)` (pre-serialization: `role="user"`, `metadata={"trusted": false, "source": "webpage", "tool_gate_untrusted": true}`, and `<<<UNTRUSTED_SOURCE_DATA>>>`).

Additional stage/loop observations:
- `DeepResearcher.research()` has no explicit terminal outcome enum (`complete` / `exhausted` / `budget_limited` / `blocked` / `cancelled`). Cancellation, time limits, empty rounds, and `rounds_complete` all exit the loop into the final-report branch.
- `_topic_relevant` (`src/deep_research.py:1213-1226`, called in `_fetch_and_extract` at `:1516,:1523`) runs **only** when `self.simple_research_mode` is `True` (models ≤10B or marker match); a 26B model bypasses the topic-relevance gate entirely.
- Only `_classify_category` passes `thinking_mode="off"`; all other stages pass `thinking_mode=None` and hardcode module-level temperatures rather than preserving per-model/provider sampling defaults.
- `_needs_more_evidence_before_stop` (`src/deep_research.py:1914-1931`) gates on aggregate counts (`useful < 2`, `analyzed < 2`, `primary == 0 and useful < 4`, `best < 55 and useful < 4`) rather than per-question coverage.

## 2. Search Query Rewriting & Shared Consumers

`src/search/query.py:1-11` is a pure `sys.modules` alias of `services/search/query.py`.

Production consumers:
- **`services/search/providers.py:17,412`**: imports `build_enhanced_query`, called **only** inside `_brave_search_impl`.
- **`services/search/core.py:36,972`**: imports `_cache_duration_for_query`, called in `searxng_search_results`.
- **`routes/` and `src/`** (outside shim): zero direct consumers.

Observed rewrite defects reproduced in [`baseline_observed_failures.json`](../../../tests/fixtures/deep_research/baseline_observed_failures.json):
- `_split_multi_part` (`services/search/query.py:61`) splits on `\s+and\s+|\s+or\s+|;`, and `enhance_query` (`:91-121`) rejoins every part with `" AND ".join(...)` — turning natural-language `"X or Y"` into `(X) AND (Y)`.
- `_extract_entities` (`:33`) extracts single capitalized tokens, and `_boost_entities_in_query` (`:81`) appends them as `"Token1" OR "Token2"` — splitting multi-word geographic proper names.
- `_detect_question_type` (`:19`) appends `OR (person|date|location|reason|method)` for leading question words.

## 3. Search, Fetch, Browser Fallback & Source Accounting

- **Search:** `ResearchNavigator.search` (`src/research_navigator.py:173-220`) calls `_call_provider` directly via `_build_provider_chain` (`services/search/core.py:150-170`, which inserts `"searxng_yep"` after `"searxng"`). It **bypasses** `searxng_search_results` (no search cache, query relaxation, relevance filter, or scholarly augmentation).
- **Fetch:** `ResearchNavigator.fetch` (`src/research_navigator.py:222-233`) calls `services/search/content.py:fetch_webpage_content` (`:298-570`), extracting `og_image` via `_extract_og_image` (`:139-158`).
- **Browser fallback (unconditionally denied):**
  - `ResearchNavigator.browser_read` (`src/research_navigator.py:235-261`) invokes `PrivateBrowserTool()` (`src/agent_tools/web_tools.py:2397`).
  - `PrivateBrowserTool._ACTIONS = {"session_info"}` (`:2399`) delegates to `src/browser_identity.py:execute_browser` (`:619-658`).
  - `src/browser_identity.py:624-625` rejects every action in `PAGE_ACTIONS` (including `"read"`, `"open"`, `"snapshot"`) with `page_unavailable()` (`:78-81`, returning `failure_kind="browser_page_authority_unavailable"`, `executed=False`, `retryable=False`).
- **Source accounting drift:** `self.analyzed_urls` is appended in `_execute_research_actions` (`src/deep_research.py:1337`, appends at `:1360` and `:1396`) *before* fetch/extraction succeeds, so failed, blocked, and low-quality URLs remain counted as analyzed. `_mark_analyzed_url` (`:1689`) skips falsy values (`if v`).
- **Source classification (`src/research_navigator.py:104-139`):** `assess_source` relies on hardcoded host/token substrings. A direct vendor pricing page without `docs.`/`developer.`/`support.`/`github.com`/`huggingface.co` or `"official"`/`"documentation"`/`"docs"`/`"release notes"`/`"press release"` is classified `secondary` (score `55`).
- **`og_image` survival path (no applicability/rejection filter):**
  - `src/deep_research.py:1572,1645` attaches `og_image` before `is_low_quality` (and unconditionally on JSON parse failure).
  - `src/research_handler.py:_extract_sources` (`:1260-1278`) copies `og_image -> image` gated only on `not is_low_quality(summary)`.
  - `src/research_handler.py:_extract_raw_findings` (`:1281-1300`) omits `og_image`.
  - `routes/research/research_routes.py:_research_thumbnail` (`:126-159`) checks `sources` then `raw_findings`/`findings` with no rejection/region check.
  - `src/visual_report.py:2788-2810` filters only by `hidden_images`, `https://`, duplicate URLs, extensions (`.svg`/`.ico`/`.gif`), blocklist, and icon/logo heuristic.

## 4. Artifact Lifecycle & Shared Consumers

- **`src/research_handler.py` (canonical writer/owner):** Uses `JobStore` (`RESEARCH_KIND`; `HARNESS = "deep_research"` in `src/research_jobs.py:29`), atomic writes to `data/deep_research/<id>.json`, `_EVENT_BATCH_SECONDS=0.5`, round checkpoints, `resolve_run_timeout` (default `1800s`), `default_max_time`, `recover()`, and `clear_result` (marks `consumed=True`). Also `generate_plan` (`:396-404`) imports and renders `RESEARCH_PLAN_PROMPT` + `current_date_context()` with its own JSON parsing path.
- **`routes/research/research_routes.py`:** Owner-gated browser/API routes (`active`, `status`, `cancel`, `result`, `report`, `hide-image`, `unhide-images`, `library`, `detail`, `archive`, `delete`, `start`, `chat-jobs`, `events`, `stream`, `result-peek`, `spinoff`).
  - Minor gaps noted: `library` has duplicate `"mode"` key (`:487-488`); disk fallback in `result-peek` (`:820-835`) omits `unavailable_sources` and `mode`; `spinoff` (`:970-980`) seeds only a system primer with `query` and `result` (no source/evidence retrieval).
- **`routes/auth_routes.py:375,1012`:** Reads/deletes `DEEP_RESEARCH_DIR` entries on account deletion/rename.
- **`src/builtin_actions.py:929-968` (`action_tidy_research`):** Reads/unlinks broken JSON files in `DEEP_RESEARCH_DIR`.
- **`src/task_scheduler.py:2996-3157`:** Bypasses `ResearchHandler.start_research` / `JobStore`; instantiates `DeepResearcher` directly under `bind_request_authority(authority)`; writes compatible report JSON reusing `_extract_sources`/`_extract_raw_findings` but omits `analyzed_urls`, `source_state`, `source_coverage`, `navigation_trace`, `action_trace`, `unavailable_sources`, and `active_seconds`.
- **`services/research/` (legacy duplicate):** `services/research/research_handler.py` (499 lines) and `services/research/service.py` (171 lines) have no `src/` or `routes/` callers (4 unit test files only); `clear_result` deletes the JSON file (`:211-219`).
- **`src/tools/research.py` (`do_manage_research` `:29-120`, `do_trigger_research` `:123-177`):** `do_manage_research` reads/deletes `DEEP_RESEARCH_DIR/<id>.json` without owner filtering (separate policy surface tracked with `#278`).
- **`scripts/odysseus-research` (`:1-189`):** Direct filesystem CLI; `cmd_delete` (`:147-153`) unlinks JSON without calling `forget_research`.
- **`scripts/odysseus-backup:38,105,250`:** Excludes `data/deep_research/` unless `--include-research` is passed.

## 5. Provider Context Probes (`/slots`, `/props`) & Auth Loads

- **`src/agent_runtime/context_resolution.py:338,346,444,452`:** `_probe` queries `GET {base}/slots` then `GET {base}/props` on local endpoints. `_probe_cache` skips caching whenever `is_local` is `True` (`if not is_local:`). `clear_probe_cache()` has zero callers in `src/`/`routes/`.
- **`src/model_context.py:715,729,317,329`:** `_query_context_info` queries `GET {base}/slots` then `GET {base}/props` on local endpoints with `REQUEST_TIMEOUT=5` (`:114`). `_context_cache` skips caching whenever `is_local` is `True` (`if not is_local:`), causing repeated `/slots` 501 probes on every `get_context_length()` call (including research LLM calls via `src/llm_core.py`).
- **`src/model_context.py:59-90` (`_configured_endpoint_kind`):** Opens a fresh `SessionLocal()` and queries all enabled `ModelEndpoint` rows on every `is_local_endpoint()` / `_get_context_length_cached()` call with no cache.
- **`src/model_discovery.py:181`:** Probes `/props` only during port discovery.
- **`core/auth.py:204-209,317-318,650`:** `get_auth_manager()` is a locked singleton; `_load_sessions()` runs in `__init__`. Runtime frequency of HTTP/chat auth-load log messages was **not** profiled in this static pass.

## 6. Verification Scope & Unverified in Slice 1

- `tests/test_deep_research_baseline_fixtures.py` exercises real `DeepResearcher` stage/parser methods, `services.search.query.enhance_query`, `assess_source`, and `src.browser_identity.page_unavailable` with stubbed I/O (`_llm`, `navigator.fetch`, `navigator.browser_read`) and isolated `get_setting` / `is_local_endpoint` patches. It is targeted regression evidence, not live inference or live web integration.
- `observed_baseline_failures.local_context_probe_contract` in the fixture JSON is a static reference record of the observed `/slots` 501 -> `/props` contract; automated probe-caching tests belong to Slice 7.
- Live LLM inference, real web search/fetch, and running-app browser checks (outside Slice 1 scope; covered in Slices 2–8).
- Full runtime profiling of auth/session load log lines during an active chat session (belongs to Slice 7).
- Whether any frontend JS module filters `rejected` or `out_of_region` image markers (not scanned in this pass).

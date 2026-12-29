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

No private logs, real user queries, or real URLs are included. All fixtures use `vendor.invalid` / `other-region.invalid` / `blocked.invalid` and fictional place names.

## 1. Eight Rendered Prompt Roles (7 Primary + Query Fallback) & Parsers

All stage calls invoke `DeepResearcher._llm` (`src/deep_research.py:796-824`) which delegates to `src.llm_core.llm_call_async` and runs `strip_thinking(response)`.

| Stage | Prompt owner | Caller (`src/deep_research.py`) | Roles | `untrusted_context_message` | Hardcoded options | Parser & noted risk |
| --- | --- | --- | --- | --- | --- | --- |
| `plan` | `RESEARCH_PLAN_PROMPT` (`:114`) | `_create_plan` (`:851`) | `["user"]` | No | `temp=0.3`, `max_tokens=1024`, `timeout=planning_timeout(90)`, `thinking_mode=None` | `_parse_json_object` (`:2158`); greedy `{[\s\S]*}` regex (`:2167`) |
| `classify_category` | Inline prompt (`:884`) | `_classify_category` (`:878`) | `["user"]` | No | `temp=0`, `max_tokens=20`, `timeout=quick_llm_timeout(15)` (`60.0s` local), `thinking_mode="off"` | First-word check then substring scan of `CATEGORY_PROMPTS` (`:907-917`); `general` returns `None` |
| `action_plan` | `RESEARCH_ACTION_PROMPT` (`:173`) | `_plan_research_actions` (`:1007`) | `["user"]` | No | `temp=0.25`, `max_tokens=1536`, `timeout=query_timeout(120)`, `thinking_mode=None` | `parse_research_actions` (`src/research_navigator.py:59`) + `_normalize_research_actions` (`:1060`) |
| `query_gen` | `QUERY_GEN_PROMPT` (`:137`) / `SMALL_MODEL_QUERY_GEN_PROMPT` (`:157`) | `_generate_queries` (`:932`) | `["user"]` | No | `temp=0.5`, `max_tokens=4096` (512 small), `timeout=query_timeout(120)`, `thinking_mode=None` | `_parse_json_array` (`:2112`); last-resort fallback harvests quoted strings from first `[` (`:2148-2153`) |
| `extract` | `EXTRACTOR_SYSTEM` (`src/goal_based_extractor.py:6`) | `_fetch_and_extract` (`:1558`) | `["user", "user"]` | **Yes** (`"webpage"` at `:1560`) | `temp=0.2`, `max_tokens=2048`, `timeout=extraction_timeout(90)`, `thinking_mode=None` | `_parse_json_object` (`:1569`); on parse failure (`:1625-1658`), returns raw text as `evidence`/`summary` with `status="ok"` and attaches `og_image` |
| `synthesize` | `SYNTHESIZE_PROMPT` (`:222`) | `_synthesize` (`:2010`) | `["user"]` | No (`{new_findings}` / `{report}` embedded directly) | `temp=0.3`, `max_tokens=max_report_tokens`, `timeout=_heavy_generation_timeout()`, `max_retries=1`, `thinking_mode=None` | Raw text replaces `evolving_report`; window capped at last `synthesis_window=10` findings (`:2016`); `_format_findings` prefers `summary` over `evidence` (`:2183`) |
| `stop_check` | `STOP_PROMPT` (`:254`) | `_should_stop` (`:2058`) | `["user"]` | No | `temp=0.1`, `max_tokens=128`, `timeout=background_llm_timeout(60)`, `thinking_mode=None` | Binary `answer.startswith("YES")` (`:2079`); returns `False` on error |
| `final_report` | `FINAL_REPORT_PROMPT` (`:284`) + `CATEGORY_PROMPTS` (`:357`) | `_final_report` (`:2092`) | `["user"]` (`final_report_expand` adds `assistant` + `user`) | No | `temp=0.3` (expand `0.4`), `max_tokens=max_report_tokens`, `timeout=_heavy_generation_timeout()`, `max_retries=1`, `thinking_mode=None` | Mandates `"MINIMUM 1500 words"` (`:298`); `< 400` words triggers expansion pass targeting `"at least 1000 words"` (`:2109-2124`) |

Cross-check with `#291`: matches the exact structural observation that **0** `system` messages are emitted and **only `extract`** wraps untrusted evidence via `untrusted_context_message("webpage", content)` (pre-serialization: `role="user"`, `metadata={"trusted": false, "source": "webpage", "tool_gate_untrusted": true}`, and `<<<UNTRUSTED_SOURCE_DATA>>>`).

Additional stage/loop observations:
- `DeepResearcher.research()` has no explicit terminal outcome enum (`complete` / `exhausted` / `budget_limited` / `blocked` / `cancelled`). Cancellation, time limits, empty rounds, and `rounds_complete` all exit the loop into the final-report branch.
- `_topic_relevant` (`:1544`) runs **only** when `self.simple_research_mode` is `True` (models ≤10B or marker match); a 26B model bypasses the topic-relevance gate entirely.
- Only `_classify_category` passes `thinking_mode="off"`; all other stages pass `thinking_mode=None` and hardcode module-level temperatures rather than preserving per-model/provider sampling defaults.
- `_needs_more_evidence_before_stop` (`:1978`) gates on aggregate counts (`useful < 2`, `analyzed < 2`, `primary == 0 and useful < 4`, `best < 55 and useful < 4`) rather than per-question coverage.

## 2. Search Query Rewriting & Shared Consumers

`src/search/query.py:1-11` is a pure `sys.modules` alias of `services/search/query.py`.

Production consumers:
- **`services/search/providers.py:17,412`**: imports `build_enhanced_query`, called **only** inside `_brave_search_impl`.
- **`services/search/core.py:36,972`**: imports `_cache_duration_for_query`, called in `searxng_search_results`.
- **`routes/` and `src/`** (outside shim): zero direct consumers.

Observed rewrite defects reproduced in [`baseline_observed_failures.json`](../../../tests/fixtures/deep_research/baseline_observed_failures.json):
- `_split_multi_part` (`services/search/query.py:61`) splits on `\s+and\s+|\s+or\s+|;`, and `enhance_query` (`:91-117`) rejoins every part with `" AND ".join(...)` — turning natural-language `"X or Y"` into `(X) AND (Y)`.
- `_extract_entities` (`:33`) extracts single capitalized tokens, and `_boost_entities_in_query` (`:81`) appends them as `"Token1" OR "Token2"` — splitting multi-word geographic proper names.
- `_detect_question_type` (`:19`) appends `OR (person|date|location|reason|method)` for leading question words.

## 3. Search, Fetch, Browser Fallback & Source Accounting

- **Search:** `ResearchNavigator.search` (`src/research_navigator.py:176-225`) calls `_call_provider` directly via `_build_provider_chain` (`services/search/core.py:150-170`, which inserts `"searxng_yep"` after `"searxng"`). It **bypasses** `searxng_search_results` (no search cache, query relaxation, relevance filter, or scholarly augmentation).
- **Fetch:** `ResearchNavigator.fetch` (`src/research_navigator.py:227-237`) calls `services/search/content.py:fetch_webpage_content` (`:298-330`), extracting `og_image` via `_extract_og_image` (`:139-158`).
- **Browser fallback (unconditionally denied):**
  - `ResearchNavigator.browser_read` (`:239-261`) invokes `PrivateBrowserTool()` (`src/agent_tools/web_tools.py:2397`).
  - `PrivateBrowserTool._ACTIONS = {"session_info"}` (`:2399`) delegates to `src/browser_identity.py:execute_browser` (`:620-658`).
  - `src/browser_identity.py:625-626` rejects every action in `PAGE_ACTIONS` (including `"read"`, `"open"`, `"snapshot"`) with `page_unavailable()` (`failure_kind="browser_page_authority_unavailable"`, `executed=False`, `retryable=False`).
- **Source accounting drift:** `self.analyzed_urls` is appended in `_execute_research_actions` (`src/deep_research.py:1360-1405` area) *before* fetch/extraction succeeds, so failed, blocked, and low-quality URLs remain counted as analyzed. `_mark_analyzed_url` (`:1693`) skips falsy values (`if v`).
- **Source classification (`src/research_navigator.py:102-134`):** `assess_source` relies on hardcoded host/token substrings. A direct vendor pricing page without `docs.`/`developer.`/`support.`/`github.com`/`huggingface.co` or `"official"`/`"documentation"`/`"docs"`/`"release notes"`/`"press release"` is classified `secondary` (score `55`).
- **`og_image` survival path (no applicability/rejection filter):**
  - `src/deep_research.py:1572,1645` attaches `og_image` before `is_low_quality` (and unconditionally on JSON parse failure).
  - `src/research_handler.py:_extract_sources` (`:1260-1279`) copies `og_image -> image` gated only on `not is_low_quality(summary)`.
  - `src/research_handler.py:_extract_raw_findings` (`:1281-1300`) omits `og_image`.
  - `routes/research/research_routes.py:_research_thumbnail` (`:125-156`) checks `sources` then `raw_findings`/`findings` with no rejection/region check.
  - `src/visual_report.py:2788-2810` filters only by `hidden_images`, `https://`, duplicate URLs, extensions (`.svg`/`.ico`/`.gif`), blocklist, and icon/logo heuristic.

## 4. Artifact Lifecycle & Shared Consumers

- **`src/research_handler.py` (canonical writer/owner):** Uses `JobStore` (`RESEARCH_KIND`), atomic writes to `data/deep_research/<id>.json`, `_EVENT_BATCH_SECONDS=0.5`, round checkpoints, `resolve_run_timeout` (default `1800s`), `default_max_time`, `recover()`, and `clear_result` (marks `consumed=True`).
- **`routes/research/research_routes.py`:** Owner-gated browser/API routes (`active`, `status`, `cancel`, `result`, `report`, `hide-image`, `unhide-images`, `library`, `detail`, `archive`, `delete`, `start`, `chat-jobs`, `events`, `stream`, `result-peek`, `spinoff`).
  - Minor gaps noted: `library` has duplicate `"mode"` key (`:482-483`); disk fallback in `result-peek` (`:817-833`) omits `unavailable_sources` and `mode`; `spinoff` (`:972-983`) seeds only a system primer with `query` and `result` (no source/evidence retrieval).
- **`src/task_scheduler.py:2996-3165`:** Bypasses `ResearchHandler.start_research` / `JobStore`; instantiates `DeepResearcher` directly under `bind_request_authority(authority)`; writes compatible report JSON reusing `_extract_sources`/`_extract_raw_findings` but omits `analyzed_urls`, `source_state`, `source_coverage`, `navigation_trace`, `action_trace`, `unavailable_sources`, and `active_seconds`.
- **`services/research/` (legacy duplicate):** `services/research/research_handler.py` (499 lines) and `services/research/service.py` (171 lines) have no `src/` or `routes/` callers (4 unit test files only); `clear_result` deletes the JSON file (`:204-211`).
- **`src/tools/research.py` (`do_manage_research` `:29-121`, `do_trigger_research` `:124-177`):** `do_manage_research` reads/deletes `DEEP_RESEARCH_DIR/<id>.json` without owner filtering (separate policy surface tracked with `#278`).
- **`scripts/odysseus-research` (`:1-189`):** Direct filesystem CLI; `cmd_delete` (`:145-151`) unlinks JSON without calling `forget_research`.

## 5. Provider Context Probes (`/slots`, `/props`) & Auth Loads

- **`src/agent_runtime/context_resolution.py:338,346,444,452`:** `_probe` queries `GET {base}/slots` then `GET {base}/props` on local endpoints. `_probe_cache` skips caching whenever `is_local` is `True` (`if not is_local:`). `clear_probe_cache()` has zero callers in `src/`/`routes/`.
- **`src/model_context.py:715,729,317,329`:** `_query_context_info` queries `GET {base}/slots` then `GET {base}/props` on local endpoints with `REQUEST_TIMEOUT=5`. `_context_cache` skips caching whenever `is_local` is `True` (`if not is_local:`), causing repeated `/slots` 501 probes on every `get_context_length()` call (including research LLM calls via `src/llm_core.py`).
- **`src/model_context.py:67-90` (`_configured_endpoint_kind`):** Opens a fresh `SessionLocal()` and queries all enabled `ModelEndpoint` rows on every `is_local_endpoint()` / `_get_context_length_cached()` call with no cache.
- **`src/model_discovery.py:181`:** Probes `/props` only during port discovery.
- **`core/auth.py:204-209,317-318,650`:** `get_auth_manager()` is a locked singleton; `_load_sessions()` runs in `__init__`. Runtime frequency of HTTP/chat auth-load log messages was **not** profiled in this static pass.

## 6. Unverified in Slice 1

- Live LLM inference, real web search/fetch, and running-app browser checks (outside Slice 1 scope; covered in Slices 2–8).
- Full runtime profiling of auth/session load log lines during an active chat session (belongs to Slice 7).
- Whether any frontend JS module filters `rejected` or `out_of_region` image markers (not scanned in this pass).

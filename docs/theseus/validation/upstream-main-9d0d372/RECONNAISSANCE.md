# Odysseus multi-harness reconnaissance

**Phase 0 · December 15, 2026 · upstream main**  
Source: [odysseus-dev/odysseus at 9d0d372](https://github.com/odysseus-dev/odysseus/tree/9d0d3720f4ca181d87bef94da826d730acc6d483)  
Full commit: `9d0d3720f4ca181d87bef94da826d730acc6d483`. Upstream lists `dev` as its default branch. The audit chose the curated `main` branch as the prospective fork baseline because the workspace had no checkout. If the fork starts from a different commit, rerun the inventory and baseline there before using the results as a parity gate.

## Architectural conclusions

1. **Start at the native execution call boundary.** Browser chat, scheduled agent work, skill agents, background continuation, and teacher escalation call `stream_agent_loop()`. Its signature carries HTTP/session concerns, inference configuration, tool policy, context, and transport details. Use one in-process native adapter with the existing behavior behind it. Prove the seam in chat and scheduler before declaring it general.
2. **Build on work already upstream.** `src/agent_runtime/` owns request authority, resource identity/binding, context resolution, action receipts, effect history, completion evidence, and route selection. A compact preview already runs behind native dispatch. Reuse these contracts where semantics align and keep the existing native route selection inside the adapter.
3. **Treat scoped external access as a useful integration seam.** Codex and Claude Code bundles call scoped Odysseus APIs. They expose workspace functionality to independently launched clients. Odysseus does not currently launch or manage those external agent runs through that interface.
4. **Keep wire compatibility at the edge.** Chat SSE, replay, history metadata, UI-control events, and browser behavior are established contracts. Preserve them during extraction. Harness events can be normalized internally once at least two implementations demonstrate the shared semantics.
5. **Keep three lifetimes explicit.** Conversations have durable transcript storage, detached chat runs have process-local replay, and background/effect state has its own persistence and recovery rules. A transcript reload, an SSE reconnect, and an execution restart each need their own acceptance test.

## Architecture and ownership

| Area | Existing owner and contract | Implication for the fork |
|---|---|---|
| Composition and deployment | `app.py` assembles FastAPI, HTTP middleware, routes, static assets and process lifecycle. `src/app_initializer.py` constructs shared managers. Native launch and Compose both exist. Compose defines Odysseus, ChromaDB, SearXNG and ntfy. Local or remote model servers are reached over provider endpoints. | Keep one composition root and the supported self-hosted topology. Optional dependency health and app readiness have different meanings. |
| Presentation | `static/index.html`, `static/app.js`, and `static/js/` implement a native ES-module SPA. An extracted subset lives under `frontend/src/`, with a source/deploy map and committed static outputs. `static/sw.js` precaches exact asset URLs. `static/js/chat.js`, `chatStream.js`, and `sessions.js` consume chat/replay contracts. | Preserve DOM, CSS, layout, UI behavior, published module URLs and service-worker assets during backend work. Run existing frontend architecture and browser checks as parity guards. |
| HTTP and orchestration | `routes/chat_routes.py` accepts ordinary and streaming chat, chooses session mode and model route, binds request authority, handles approvals, formats/relays SSE and saves turn metadata. Plain inference, research and agent execution have different paths. Document, compare and research routes also have distinct orchestration. | Split execution dispatch before rearranging routes. Keep feature-owned orchestration where replacement has no demonstrated value. |
| Native execution | `src/agent_loop.py:stream_agent_loop` is a decorated async generator. It branches to `src/clean_agent_preview.py:stream_preview` for the stamped compact route. `src/agent_runtime/runtime_selection.py` shares eligibility logic with route preparation. | Wrap both native paths through their existing entry point. Keep model eligibility and tool surface behavior compatible. |
| Inference | `src/endpoint_resolver.py`, `src/foreground_model_routing.py`, `src/model_capabilities.py` and readers own endpoint identity, fallback selection and capability data. `src/llm_core.py` translates provider requests (including OpenAI-compatible APIs, Anthropic and Ollama), normalizes streaming, handles usage and applies provider/path-specific policy. | Preserve exact owner/model/endpoint identity, selected-route vs answering-route attribution, and the existing fallback stop conditions. Track unavailable usage independently from measured or estimated values. |
| Prompts and context | `routes/chat_helpers.py:build_chat_context` coordinates presets, preprocessing and history. `src/chat_handler.py` resolves owned attachments, `src/chat_processor.py` builds source prefaces, and context budget/compactor/resolution modules shape the turn. Agent and compact paths add their own instructions and tool schemas. Provider serializers transform the final payload. | Future inspection needs ordered context inputs and provenance, the harness-prepared request and the redacted provider-bound payload. Preserve trust labels, budget rules, and which route owns any persisted compaction. |
| Tools and authority | `src/tool_policy.py`, `tool_security.py`, `tool_approvals.py`, `tool_execution.py`, and `agent_runtime/` cover capability selection, admission, exact approvals, resource bindings, execution and receipts. `src/mcp_manager.py`, built-ins and client/host bridges connect tool backends. | Host-managed execution retains owner and approval checks. An adapter's declared capabilities are descriptive. The host still determines grants and what receipts it trusts. |
| Persistence and state | `core/database.py` uses SQLAlchemy, SQLite by default, configured Postgres in some deployments, and import-time schema/bootstrap logic. `core/session_manager.py` owns durable transcript writes and cached hydration. Auxiliary email SQLite, JSON/settings and attachment/effect files, and optional Chroma data have separate owners. | Avoid migration in the first adapter. Preserve old sessions, archived history, attachment references, ownership rules and incognito lifecycle. |
| Runs and scheduled work | `src/agent_runs.py` holds active run handles and SSE replay. `src/task_scheduler.py`, `background_tool_jobs.py`, `bg_monitor.py`, `event_bus.py` and email pollers own different job lifetimes. Task scheduling and email polling can be independently disabled; foreground gating coordinates interactive work. | Keep delivery idempotence, owner routing, cancellation and restart semantics explicit. Do not infer durable execution resume from durable results or effect logs. |
| External integrations | `routes/codex_routes.py` and `integrations/{codex,claude}/` expose scoped HTTP APIs and client bundles. MCP, webhooks, the companion, provider endpoints and client bridges provide other extension points. | Reuse interfaces where their direction and trust model match. Record version and license/attribution review for any adapter dependency or bundled code. Upstream declares AGPL-3.0-or-later. |

Repository references: [runtime](https://github.com/odysseus-dev/odysseus/blob/9d0d3720f4ca181d87bef94da826d730acc6d483/specs/runtime.md), [chat](https://github.com/odysseus-dev/odysseus/blob/9d0d3720f4ca181d87bef94da826d730acc6d483/specs/chat.md), [agent tools](https://github.com/odysseus-dev/odysseus/blob/9d0d3720f4ca181d87bef94da826d730acc6d483/specs/agent-tools.md), [persistence](https://github.com/odysseus-dev/odysseus/blob/9d0d3720f4ca181d87bef94da826d730acc6d483/specs/persistence.md), [integrations](https://github.com/odysseus-dev/odysseus/blob/9d0d3720f4ca181d87bef94da826d730acc6d483/specs/integrations.md), [license](https://github.com/odysseus-dev/odysseus/blob/9d0d3720f4ca181d87bef94da826d730acc6d483/LICENSE).

## Module dependency graph

The companion CSV lists **1,499 distinct directed import pairs across 368 tracked Python modules**. The scan covers `app.py`, `core/`, `src/`, `services/`, `routes/`, `mcp_servers/` and `companion/`. It resolves static Python import statements and includes local and conditional imports. String-based dynamic imports, runtime object injection, HTTP, subprocess protocols, and browser dependencies fall outside these counts. Package-level reciprocal arrows show two-way dependencies across packages and do not by themselves establish import-time cycles. The legacy route shims are counted as source modules. The maintained browser-module graph is checked separately by `node scripts/check_frontend.mjs`.

```mermaid
flowchart TD
  App["app.py"] -->|44| Routes["routes"]
  App -->|24| Src["src"]
  App -->|6| Core["core"]
  Routes -->|313| Src
  Routes -->|87| Core
  Routes -->|26| Services["services"]
  Src -->|24| Routes
  Src -->|74| Core
  Core -->|16| Src
  Src -->|15| Services
  Services -->|59| Src
  Services -->|2| Routes
```

The reverse routes edges include `agent_loop → prefs_routes`, `foreground_model_routing → prefs_routes`, `task_scheduler → email_routes`, and `interactive_gate → chat_routes`. Trace them to the specific state or service they borrow. A shared prefs read service and a process-local run activity interface are small candidates for removing reverse dependencies. The scan found two direct reciprocal module pairs across package boundaries. `core/platform_compat.py` imports `src/process_lifecycle.py` inside a function that delegates termination, and lifecycle imports platform helpers at module scope. Calendar routes import CalDAV functions locally, and CalDAV imports a calendar route helper inside a function. The CSV retains source paths so reviewers can distinguish these pairs from eager initialization cycles.

## Native streaming lifecycle

```mermaid
flowchart TD
  Browser["Browser chat"] --> Route["Chat stream route"]
  Route --> Prep["Session, authority, policy and context"]
  Prep --> Mode{"Selected mode"}
  Mode --> Plain["Plain inference"]
  Mode --> Research["Research orchestration"]
  Mode --> Agent["Native agent dispatch"]
  Agent --> Runtime{"Native route selection"}
  Runtime --> Legacy["Legacy loop"]
  Runtime --> Compact["Compact preview"]
  Legacy --> Round["Inference and tool rounds"]
  Compact --> Round
  Round --> Admission{"Tool admission"}
  Admission -->|Allowed| Tool["Execution and effect receipt"]
  Admission -->|Approval required| Approval["Approval event and continuation"]
  Tool --> Round
  Round -->|Terminal| Output["SSE and transcript projection"]
  Plain --> Output
  Research --> Output
  Approval --> Output
  Output --> Client["Live or detached SSE"]
  Output --> Store["Durable transcript and metadata"]
```

The HTTP route can stream a foreground response directly or let `agent_runs` drain it after the client disconnects. A live subscriber can resume while the server process and replay buffer still exist. Stop and finish are distinct transitions. Exact approval continuation re-enters the route, consumes the applicable approval and reconstructs the execution context. Scheduled jobs and skills invoke the native generator through their own callers and give its events different delivery or completion semantics. Research has separate job and report ownership.

## Feature inventory and parity surfaces

| Surface | Primary source anchors | Keep stable through extraction |
|---|---|---|
| Chat, sessions and presets | `routes/chat_routes.py`, `session_routes.py`, `routes/history/`, `src/preset_manager.py` | Normal and agent replies, history, archive, export, attachments, incognito, cancellation, reconnect, model attribution and preset semantics |
| Native tools, shell, MCP, skills and memory | `src/agent_loop.py`, `tool_execution.py`, `mcp_manager.py`, `services/{skills,memory,shell}/` | Schema visibility, tool denials, approval bindings, action receipts, owner-scoped retrieval and no-memory/no-tools behavior |
| Providers and Cookbook | `src/llm_core.py`, `endpoint_resolver.py`, `model_discovery.py`, `routes/cookbook_routes.py`, `services/hwfit/` | Model discovery, provider auth, model downloads and serving, streaming, tool-call normalization, fallback and usage |
| Search and deep research | `routes/{search,research}/`, `src/research_handler.py`, `src/deep_research.py`, `services/search/` | Search opt-in, sources, long-running research status, report rendering, persistence and delivery |
| Compare | `routes/compare/`, `static/js/` compare modules | Blind pane behavior, generation controls, source handling, synthesis and provider/latency attribution |
| Documents, uploads, library and RAG | `routes/document/`, `upload_routes.py`, `personal_routes.py`, `src/document_processor.py`, `rag_singleton.py` | Editing, versions, formats, attachment/OCR references and owner-scoped indexing with degraded operation |
| Email and contacts | `routes/{email,contacts}/`, `src/email_reply_stream.py` | Inbox and attachment reads, triage, drafts, owner/account identity, and deliberate sending |
| Notes, tasks, reminders and calendar | `routes/{note,task}/`, `calendar_routes.py`, `src/task_scheduler.py`, CalDAV modules | Notes/state updates, scheduler claims, exact task session and delivery, timezone/recurrence, CalDAV sync |
| Media and accessibility | `routes/gallery/`, `services/{tts,stt,youtube}/`, `static/` | Gallery, editor, image generation, voice, YouTube, themes, mobile, keyboard interactions, offline assets |
| Settings, access and distribution | `core/auth.py`, `routes/{auth,prefs,backup,codex}_routes.py`, `routes/webhook/`, `companion/` | Login and 2FA, API token scopes, scoped external access, app settings, backup/restore and native/container setup |

## Technical debt inventory

| Priority | Evidence | Refactor risk and first check |
|---|---|---|
| P0 | Chat has 5,214 lines, the native loop 38,039, and compact preview 8,364. The native entry point is shared by distinct callers and uses native-shaped inputs plus SSE. | A chat-shaped harness API would duplicate policy in jobs and external adapters. Capture actual request and event fixtures from chat and scheduler before defining a public contract. |
| P0 | Chat's stream buffer is process-local. Durable task/job/effect stores have different identity and recovery guarantees. | Replays and restarts can be confused. Verify ordered terminal events, stale run IDs, owner/session linkage, and task-delivery idempotence before moving lifecycle ownership. |
| P0 | Authority, approval and effect evidence are already separated in `src/agent_runtime/` and adjacent tool modules. | Generic dispatch can weaken these boundaries if it equates a capability or a result claim with authorization. Preserve exact binding and denial behavior across both native paths. |
| P1 | `app.py` has 1,441 lines of composition, route registration, middleware and runtime work. Core DB initializes at import. Routes continue to host helpers that service code imports. | Keep refactors local. Extract only proven shared operations and preserve import-time initialization and compatibility shims as long as existing entry points need them. |
| P1 | Native loop defaults, route-derived limits, provider quirks and policy are split among route functions, the native loop, inference code, `src/settings.py`, `src/config.py` and both constants modules. | Start with one owner at a time. Distinguish constant, default, preference, prompt resource, provider capability and runtime policy. Preserve explicit false, unset and fallback precedence. |
| P1 | Prompt construction spans route helpers, source prefaces, context shaping, native/compact prompts, tool schemas and provider transforms. | One prompt-text dump would omit material differences. Capture stage identities, ordered inputs, budget decisions and redacted outbound transformations before adding editing. |
| P1 | Compatibility shims and multiple owner/persistence conventions are active. Schema migration is manual and includes owner backfills. | Require fixture-based upgrade/reload checks before introducing durable harness selection. Confirm the default native behavior for rows created before the change. |
| P2 | Browser execution is still tightly coupled to SSE event names, saved metadata and static module versions. Compare already has model testing and upstream has a frozen evaluation protocol. | Preserve the frontend during internal work. Reuse comparable measured/estimated usage and paired workload methodology when adding harness evaluation. |

## Validation coverage and gaps

Existing coverage includes provider streaming and fallback, request authority, tool approval scope, compact/native contracts, detached-run terminal order, scheduler cancellation and delivery, migration behaviors, fixture-backed HTTP/UI smoke, frontend architecture, Playwright and computed-style checks. Some tests inspect source and deployment module shapes. Keep the behavior changes detectable with boundary integration tests as modules move. See `tests/README.md`, `tests/KNOWN_FAILURES.md`, `specs/testing-devops.md`, and the pinned CI workflow.

Highest-value characterization gaps for the fork:

- A deterministic fixture across normal chat and scheduled execution that preserves the requested owner, session, endpoint, policy, terminal state and usage attribution.
- Side-by-side retained SSE and canonical history events for plain chat, the legacy agent loop, the compact route, approval/rejection, provider failure and reconnect. Assert visible turn history alongside event ordering.
- A restart matrix covering transcript reload, active stream loss, job reconciliation, delivery deduplication and rejection of stale approval or run identities.
- A legacy-to-current fixture that repeats startup migrations and checks owner attribution, old rows, attachments, incognito cleanup and durable state delivery.
- A redacted request fixture that shows how context origin, trimming, provider translation and usage attribution survive a route change. Exercise policy denials as well as allowed fixture operations.

## Baseline and reproduction

**Runner.** Debian 13, Linux x86_64, Python 3.12.16, Node 24.24.0, npm 11.21.3, six pytest workers, Bubblewrap and FFmpeg on PATH. CI pins Python 3.11 and Node 22.23.4 and uses four file shards on Ubuntu 24.04. Runtime requirements are partly floating. This run resolved FastAPI 0.168.1, Starlette 1.10.0, pytest 9.2.0 and pytest-xdist 3.9.0. Use the accompanying resolved Python package versions when comparing to this local run. The Node packages came from the committed lockfile.

| Check | Observation |
|---|---|
| Python compileall | Passed for app, core, routes, src, services, scripts and tests. About 3.47 s wall time on first successful run. |
| Frontend deployment files | Passed, zero changed modules. About 0.07 s wall time. |
| Frontend architecture | Passed, 43 maintained modules. The dedicated Node test file passed 10/10. |
| JavaScript syntax | Passed for authored static and frontend JS, plus the architecture checker. About 24.77 s wall time with pytest running alongside it. |
| Initial Python suite | 14,246 passed, 118 failed, 61 skipped, 56 passing subtests. 157.04 s pytest time. This run started before Chromium was available. |
| Python suite with Chromium | 14,302 passed, 62 failed, 61 skipped, 56 passing subtests in 202.78 s. Installed the pinned headless Chromium between runs. The workspace’s inherited SOCKS proxy was still visible to this run. |
| Failed-test recheck with SOCKS proxy removed | 23 passed and 29 failed across the 52 failed test cases selected by pytest’s last-failed cache. The preceding full-suite failure total includes subtests. This is a targeted recheck with different proxy settings. |
| Focused harness-boundary tests | 204 passed in 73.81 s with the inherited SOCKS proxy removed. The nine files cover run ordering, request authority, turn contracts, approval scope, context budget, provider streaming/fallback, scheduler cancellation, and session delivery. The initial focused run had six failures before proxy cleanup. |
| Release smoke via authenticated HTTP | 14 passed, 1 failed, 1 skipped. The three Chat cases and Compare passed against the upstream deterministic provider. Cookbook hardware detection reached the GPU probe, which returned `nvidia-smi not found`. RAG skipped because Chroma was unavailable. |
| Isolated plain-chat stream with the stub provider | 10 fresh sessions after one warmup. Median first visible text was 385.9 ms (338.3–470.2 ms). Median `[DONE]` was 386.5 ms (338.9–472.2 ms). All trials returned the expected reply and a saved-message event. |
| Native boot and readiness | Fresh scratch data reached HTTP 200 readiness in 3.499, 2.571 and 2.798 s. Loopback readiness request medians were 3.717, 4.334 and 4.200 ms, 25 requests per launch. |
| Native HTTP probes | `/api/health`, `/api/ready`, `/api/version`, `/static/app.js` and `/` returned 200 with auth disabled on loopback. `/login` redirected (302). The initial auth-enabled unauthenticated readiness request returned 401, consistent with the app's auth boundary. |

The native probe uses one Uvicorn process on an ephemeral loopback port, fresh data per trial, unreachable loopback Chroma, warmups disabled, in-process task and email pollers disabled, and offline model downloads. It polls readiness at 50 ms intervals. Reported startup includes application import and fresh SQLite initialization. Repeated runs use the same installed interpreter and packages, so file caches can be warm. The stream probe used the release smoke suite’s local OpenAI-compatible stub, authenticated HTTP, a new session for each request, and a common app process. It timed from POST to first text and terminal marker while the broader test suite was running, so the numbers describe a loaded runner. The probe excludes session creation and model inference time. Live inference, real-provider costs/TTFT, sidecar-backed service performance and Docker deployment remain unmeasured. Docker is absent and the workspace has no configured model endpoint or production data. Upstream's [frozen benchmark protocol](https://github.com/odysseus-dev/odysseus/blob/9d0d3720f4ca181d87bef94da826d730acc6d483/docs/runtime-decomposition/COMPARISON_PROTOCOL.md) is a starting point for a later paired run.

Run from the pinned checkout with an isolated virtualenv and no real data or provider credentials:

```bash
python -m venv ../odysseus-venv
uv pip install --python ../odysseus-venv/bin/python --require-hashes --only-binary=:all: --no-deps -r requirements-bootstrap.txt
uv pip install --python ../odysseus-venv/bin/python -r requirements-dev.txt
npm ci --ignore-scripts --no-audit --no-fund
npx playwright install chromium
python -m compileall -q app.py core routes src services scripts tests
python scripts/build_frontend.py --check
node scripts/check_frontend.mjs
node --test tests/frontendArchitecture.test.mjs
../odysseus-venv/bin/python -m pytest -q -n 6 -rfEs --tb=short --max-worker-restart=0
```

The Playwright CDN returned HTTP 403. The rerun used the same `151.0.7922.34` Chromium headless shell from Google's Chrome for Testing storage, installed under a scratch Playwright browser cache. For the authenticated smoke, the workspace’s SOCKS proxy was removed from the process environment and loopback was excluded from the remaining HTTP proxies. Run `scripts/odysseus-smoke --venv ../odysseus-venv` from a scratch checkout for the same fixture-driven checks. For CI-equivalent qualification, use the package and namespace setup in `.github/workflows/ci.yml` and keep any environment-specific failures visible.

The 29 remaining failures cover 11 containment/workspace cases, six local model and task-control cases, five CA-trust cases, five Unix-socket/worker-runtime cases, one Featherless endpoint-registration case and one browser CSP-control case. Observed blockers include the external venv interpreter being unavailable inside Bubblewrap, missing tmux, Unix socket permissions and external DNS resolution. The browser control yielded an empty DOM. Reproduce that case and the CA-trust, filesystem and runtime assertions on the CI target before classifying them. The source audit and local benchmark are complete. A green CI-equivalent parity baseline remains open.

## Prioritized implementation backlog

Each row is a bounded review unit. The first gate belongs to Phase 0. The remaining rows are future implementation work.

| Order | Phase | Change | Acceptance evidence |
|---|---|---|---|
| B0 | 0 | Reproduce the pinned validation on the actual fork base and on CI-equivalent Ubuntu. Reuse the upstream deterministic smoke provider for route-level parity and establish an isolated live performance profile. | Record exact SHA, effective config, dependencies, environment, pass/fail/skip lists, route/event snapshots and timings. Resolve failed prerequisites or keep the qualification blocked with evidence. |
| B1 | 1 | Tackle one volatile policy owner at a time. Start with agent round/output limits, then provider/foreground fallback and timeout precedence. Record owner, type, caller and compatibility rule for each extraction. | Existing route and native scenarios produce the same model, sampling, limits, explicit opt-ins and terminal behavior for identical inputs. No UI diff. |
| B2 | 1–2 | Consolidate a small reverse import such as shared preference reads. Preserve public route and compatibility import behavior. | Dependency graph loses the selected reverse edges. Owner scoping, explicit false/default values, and tests of route callers still pass. |
| B3 | 2–3 | Extract an internal native execution boundary. Initially preserve the generator and translate at its owning call sites. Move chat and scheduled calls first, then the remaining direct callers. | Both native paths work through the seam, with the same event order, approval and policy outcomes, history metadata and cancellation/delivery. Legacy sessions and existing routes pass without a schema or frontend change. |
| B4 | 3–4 | Make run identity, event lifecycle and service access explicit. Map existing authority, receipts and native completion onto the new run representation. | Tests cover zero/many outputs, terminal state, structured artifacts, exact approval scope, process-local reconnect, durable delivery and restart behavior. Retain legacy SSE via the existing browser adapter. |
| B5 | 4–6 | Register native and a minimal deterministic structured workflow with no model dependency. Once the registry and event model work across both shapes, evaluate an independently maintained adapter such as OpenCode separately. | Both implementations complete through registry and orchestration. The workflow can emit an artifact and stop without a transcript or model. External integration review covers version, license, credential boundary, capabilities, subprocess cleanup and adapter-owned state. Stabilize the contract once an independent harness also works. |
| B6 | 5 | Add session selection, capability metadata, and any required user interface through its own authorized change. | Old sessions still load native by default. Requested UI work has dedicated acceptance checks for presentation and keyboard/mobile behavior. |
| B7 | 7 | Add read-only prompt inspection first. Capture origin, ordering, budgets, transforms and redaction before editing or imports. | A test reconstructs each supported stage from sanitized evidence. Raw credentials, private attachment contents and hidden runtime control state stay out of inspection artifacts. |
| B8 | 8–10 | Document the proven developer contract, adapt Compare for paired evaluations, then qualify migrations, isolation, deployment, accessibility and recovery. | A developer registers a new harness without core edits. Matched trials identify the harness, model, context, policy, usage provenance and outcomes. Release gates cover old data, upgrade/recovery and supported self-hosted deployment. |

Record decisions in the architecture log at each checkpoint. The first decisions to revisit are the fork base, whether native execution needs more than one host service at the first boundary, and what the second harness proves about the event model. An independent reviewer should compare the first implementation milestone against the frozen parity evidence and confirm that the frontend paths are untouched.

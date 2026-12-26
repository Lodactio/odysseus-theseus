# Self-hosted AI interfaces and local-first architecture: what Theseus should take

- **Date:** 2026-12-26
- **Issue:** [#63](https://github.com/Lodactio/odysseus-theseus/issues/63)
- **Theseus baseline:** `dev` at `6f91965c4270db1f96db963ce73d75f56b1e752b` (AGPL-3.0)
- **Status:** research only. No code, dependency or decision changes.
- **Method:** a lightweight pass. Shallow checkouts, licence files and selected source read. Nothing was built or run, so statements about behaviour come from source. License notes are engineering triage, not legal advice.

## Pinned sources and licences

| Project | Revision (branch, commit date) | Licence | Reuse in Theseus |
| --- | --- | --- | --- |
| [Open WebUI](https://github.com/open-webui/open-webui) | `8f8ff29b4c6e869049ccc915b2d73ab5ff3f03d4` (`main`, 2026-12-18) | Open WebUI License (`LICENSE`): BSD-3 text plus a branding clause above 50 users. Older commits are MIT or BSD-3 (`LICENSE_NOTICE`). | Ideas only for current code, as in the [earlier audit](2026-12-19-comms-ai-native-chat.md). |
| [AnythingLLM](https://github.com/Mintplex-Labs/anything-llm) | `14df84ade8d8e830a5f1b15e99245c87d312e586` (`master`, 2026-12-23) | MIT | Code may be adapted with the notice. It is JavaScript, so this means porting. |
| [PrivateGPT](https://github.com/zylon-ai/private-gpt) | `a140cf5cc7f1dd70fcf3378c9033d00d2e2205e5` (`main`, 2026-12-14) | Apache-2.0 | Compatible with AGPL-3.0. Python. |
| [Jan](https://github.com/janhq/jan) | `49a84bdeaebdfc0f36c00f252eb638f516a48432` (`main`, 2026-11-18) | Apache-2.0 root `LICENSE` (asks for attribution). Subfolder licences not reviewed. | Compatible. Rust and TypeScript. |
| [GPT4All](https://github.com/nomic-ai/gpt4all) | `b666d16db5aeab8b91aaf7963adcee9c643734d7` (`main`, 2025-05-27) | MIT. Models carry their own terms. | Compatible. C++/Qt. No commit on `main` since May 2025. |

## Short answer

None of the five should replace a Theseus subsystem. Two things are worth acting on:

1. **Retrieval over your documents is the clearest gap.** Theseus fixes its retrieval numbers in code and finds exact words only among vector matches.
2. **Jan now ships an agent runtime with a published protocol.** It is a candidate for the external harness in [execution plan](../EXECUTION_PLAN.md) Phase 6.

## What Theseus already has

| Area | Theseus today (source) |
| --- | --- |
| Providers and routing | OpenAI-compatible, Anthropic and Ollama request shapes (`src/llm_core.py`), per-user fallback models (`src/foreground_model_routing.py`), endpoints with an optional owner (`ModelEndpoint.owner`, `core/database.py`) |
| Users and permissions | Accounts with a flat privilege map (`DEFAULT_PRIVILEGES`, `core/auth.py`). No groups or roles beyond admin were found. |
| Documents and retrieval | Text, PDF, Office and EPUB files (`src/personal_docs.py`), owner-filtered Chroma search (`src/rag_vector.py`), separate collections per embedding model (`src/embedding_lanes.py`) |
| Tools and extensions | MCP servers configured by an admin (`McpServer`), built-in tools |
| Agents and workflows | Native agent, scheduled tasks with webhooks, research |
| Local models | Hardware fit and serving (`services/hwfit/`, Cookbook) |
| Harnesses | Contract and native adapter (`src/harness/`). No external harness is wired in. |

## Findings by project

### Open WebUI

- **Access grants** (`backend/open_webui/models/access_grants.py`): one table of `resource_type`, `resource_id`, principal (user, group or anyone) and read or write, used for models, knowledge, prompts, tools, notes, channels and files. **Inspiration only.** If Theseus shares more than notes, one grant table is better than a sharing scheme per feature.
- **Retrieval:** BM25 beside vector search and an optional reranker (`retrieval/utils.py`). **Inspiration only.**
- **Python plugins** run through `exec` inside the server process (`utils/plugin.py`). **Skip.** Theseus should keep extensions behind MCP or a separate process.
- Its provider routing, permissions and UI cover more than Theseus does, but the licence and the Svelte frontend rule out lifting them.

### AnythingLLM

- **One permission registry** (`server/utils/permissions/index.js`): every permission is declared once, routes ask for a permission and never compare role names, and tests fail when a route and the registry disagree. **Adapt the pattern.** It answers the kind of gap listed as H1 in the execution plan, where the UI hides what a route allows.
- **Watched documents** (`document_sync_queues`, `jobs/sync-watched-documents.js`): re-reads a source after it goes stale, 7 days by default. **Adapt** if library documents should follow their files. The interval would be a setting.
- **Native reranker** (`server/utils/EmbeddingRerankers/native`). **Inspiration** for an optional reranking step.
- **Model router** (`server/utils/router/`): rules by condition or by a classifying model, with a sticky window. **Inspiration only.** Theseus routes by fallback order, not by content.
- **Workspaces** scope documents, chats and members together. **Skip** as a restructuring; it cuts across existing ownership.
- **Isolation warning:** scheduled jobs have no owner column and their routes are limited to single-user mode (`endpoints/scheduledJobs.js`). Theseus tasks are already per user, so nothing to take there.

### PrivateGPT

- It is now an API layer in the style of the Claude API, with ingestion, retrieval with citations, database and CSV queries, MCP and code execution. It does not run models.
- **Citations** (`private_gpt/components/engines/citations/`): a parser and format that tie spans of an answer to sources. **Adapt.** Theseus sends file names and snippets to the UI but does not ask the model to cite.
- **As an external service:** Theseus could register it as an Anthropic-style endpoint. **Not tested**, and it would run a second document index beside Theseus's. Evaluate only if Theseus ingestion proves too weak.
- **Multi-user:** no user accounts. Auth is one shared secret, off by default (`settings.yaml`). The caller separates data by `collection`, so Theseus would have to enforce ownership itself.

### Jan

- **Agent protocol** (`protocol/rpc-schema.json`, client in `adk/python/`): JSON-RPC over stdio with `session/start`, `resume`, `fork`, `archive`, `turn/start`, `steer`, `interrupt`, `permission/respond`, `tool/respond`, `session/tools/set` and `session/model/set`. Events include tool calls, `permission_request`, `compaction`, `turn_usage` and subagents. **Integrate: evaluate as an external harness.** These map closely onto `src/harness/contract.py`, and the Python client needs only the standard library. Jan calls the client a preview, and it installs from nightly builds. Still to check: what runs without a permission request, where it stores sessions, and whether one process can serve two Theseus users safely.
- **Engine abstraction** (`core/src/browser/extensions/engines/AIEngine.ts`): load, unload, list and chat behind one interface, with llama.cpp and MLX behind it. **Inspiration** for Cookbook, which already serves models.
- **Multi-user:** a desktop app for one person. Nothing to take.

### GPT4All

- **LocalDocs** (`gpt4all-chat/src/database.cpp`): SQLite FTS5 BM25 and embeddings searched separately, then merged by reciprocal rank fusion, with watched folders. **Adapt the fusion**, which is small and needs no new dependency.
- Everything else: **skip**. The project looks dormant and is single-user.

## Gaps found in Theseus

All from reading `dev`; none was measured.

1. `VectorRAG.search` scores keywords only on the candidates that vector search returned, so a chunk with the exact term but a weak vector score is never seen.
2. Chat asks for `k=5`, keeps results above `0.35` (`src/chat_processor.py`), chunks at 1000 characters with 200 overlap, and weighs vector against keyword 0.7 to 0.3 (`src/rag_vector.py`). None is a setting, which goes against the project's rule about model-dependent limits.
3. A vector search failure makes the 0.35 cut-off meaningless. This is already [#134](https://github.com/Lodactio/odysseus-theseus/issues/134).
4. Retrieved documents are not cited in answers.

## Recommended follow-ups, in order

1. Fix [#134](https://github.com/Lodactio/odysseus-theseus/issues/134) first, since any ranking change depends on comparable scores.
2. Make result count, cut-off, chunk size, overlap and weights settings with today's values as defaults. Changing chunk settings needs a re-index.
3. Search keywords over the whole library as well, and merge the two lists by rank. Check it on real documents before and after.
4. Add citations for retrieved documents. This changes what answers look like, so the owner should confirm it.
5. Run a time-boxed trial of the Jan runtime against the harness contract.
6. Only if sharing grows beyond notes: design groups and one grant table, and a single permission registry.

## Not covered

Voice, image generation, mobile apps, performance, and a security review of any of the five. LibreChat and LobeHub are covered in the [AI-native chat research](2026-12-19-comms-ai-native-chat.md).

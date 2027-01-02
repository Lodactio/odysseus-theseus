<p align="center">
  <img src="assets/branding/odysseus-wordmark.png" alt="Odysseus" width="238">
</p>

<h1 align="center">Odysseus-Theseus</h1>

<p align="center">
  A self-hosted AI workspace for chat, agents, research, documents, email, notes, calendar, and local model workflows.<br>
  A fork of <a href="https://github.com/odysseus-dev/odysseus">Odysseus</a> that asks each model what it can do instead of assuming.
</p>

<p align="center">
  <a href="#quick-start">Quick Start</a> ·
  <a href="#differences-from-upstream-odysseus">What's different</a> ·
  <a href="website/setup.md">Setup Guide</a> ·
  <a href="docs/README.md">Documentation</a> ·
  <a href="docs/theseus/CONFIGURATION.md">Theseus settings</a> ·
  <a href="#development-roadmap">Roadmap</a>
</p>

<p align="center">
  <img src="assets/branding/odysseus-browser.jpg" alt="Odysseus interface">
</p>

---

## What is Odysseus-Theseus?

Odysseus is a self-hosted workspace that puts chat, tool-using agents, deep research, a document editor, email, notes, tasks and a calendar on top of whichever models you run: local servers, cloud APIs, or both.

Theseus is a fork of Odysseus. It keeps every upstream feature and focuses on two things:

- **Today:** making Odysseus behave well across very different models and hardware. Limits that used to be hardcoded (output caps, context sizes, timeouts) now come from the model or from settings you control, and the agent is safer around retries, tools and credentials. See [Differences from upstream Odysseus](#differences-from-upstream-odysseus).
- **Next:** turning Odysseus into a multi-harness environment, where the native agent is one execution engine among several. Foundational harness contract, transcript, and handoff modules exist in `src/harness/`, while external harnesses are not yet wired into the workspace. See [Development roadmap](#development-roadmap).

For a task-oriented map of setup, operation, configuration, contribution, engineering, and history, start at [docs/README.md](docs/README.md). Delivered work stays in [Differences from upstream Odysseus](#differences-from-upstream-odysseus); planned work stays in [Development roadmap](#development-roadmap).

## Table of Contents

- [What is Odysseus-Theseus?](#what-is-odysseus-theseus)
- [Documentation](docs/README.md)
- [Quick Start](#quick-start)
- [Features](#features)
- [Supported models and providers](#supported-models-and-providers)
- [Hardware requirements](#hardware-requirements)
- [Installation and deployment](#installation-and-deployment)
- [Configuration](#configuration)
- [Architecture](#architecture)
- [Differences from upstream Odysseus](#differences-from-upstream-odysseus)
- [Troubleshooting](#troubleshooting)
- [Development roadmap](#development-roadmap)
- [Contributing](#contributing)
- [Security](#security)
- [Acknowledgments and licensing](#acknowledgments-and-licensing)

## Quick Start

> `dev` is the default branch and gets Theseus changes first.

```bash
git clone https://github.com/lodactio/odysseus-theseus.git
cd odysseus-theseus
cp .env.example .env
# Set ODYSSEUS_ADMIN_PASSWORD in .env before first boot.
# Build this fork locally instead of pulling the upstream image:
echo "ODYSSEUS_IMAGE=odysseus-theseus:local" >> .env
docker compose up -d --build
```

Open `http://localhost:7011` when the containers are healthy, log in as `admin`, then add your models under **Settings**.

> [!IMPORTANT]
> The compose files default to the upstream image `ghcr.io/odysseus-dev/odysseus`, which does not contain the Theseus changes. This repository contains a Docker publish workflow, but at the Stage 4 documentation review no public Theseus package was available. Setting `ODYSSEUS_IMAGE` to a local name, as above, makes Compose build from this checkout every time.

No Docker? See [native Linux / macOS](website/setup.md#native-linux--macos), [Apple Silicon](website/setup.md#apple-silicon) and [native Windows](website/setup.md#native-windows) in the setup guide. The [container startup guide](docs/container-startup.md) covers credential retrieval, upgrades and failure recovery.

## Features

- **Chat + Agents**: local and API models, tools, MCP, files, shell, skills and memory.
- **Cookbook**: hardware-aware model recommendations, downloads and serving.
- **Deep Research**: multi-step web research with source reading and report generation.
- **Compare**: blind side-by-side model testing and synthesis.
- **Documents**: writing-first editor with AI edits, suggestions, Markdown, HTML, CSV and syntax highlighting.
- **Email**: IMAP/SMTP inbox with triage, tags, summaries, reminders and reply drafts.
- **Notes, Tasks + Calendar**: reminders, todos, scheduled agent tasks and CalDAV sync.
- **Extras**: gallery and image editor, themes, uploads, web search, presets, sessions and 2FA.

A hover-to-play tour of the upstream interface lives on the [Odysseus landing page](https://odysseus-dev.github.io/odysseus/).

## Supported models and providers

Odysseus talks to any OpenAI-compatible endpoint, plus native integrations where a provider needs one. Add endpoints in **Settings**; models are discovered from each endpoint.

- **Local servers:** Ollama, llama.cpp, vLLM, SGLang, LM Studio and other OpenAI-compatible servers. Cookbook can download and serve models for you on local or SSH-reachable machines.
- **Cloud APIs:** Anthropic, OpenAI, Google, OpenRouter, xAI, Groq, Mistral, DeepSeek, Together, Fireworks, Cerebras, Featherless, NVIDIA, Ollama Cloud, OpenCode Zen and Go, Kimi Code, and others through a custom endpoint.
- **Subscriptions:** ChatGPT subscription and GitHub Copilot sign-in.
- **Web search:** SearXNG (bundled with Docker), DuckDuckGo, Brave, Google Programmable Search, Serper, You.com, Tavily, or a custom backend.

Theseus reads each model's maximum output and context window from the endpoint's model catalog where the provider reports them, so new models work at their real limits without a code change. See [Model limits](docs/theseus/CONFIGURATION.md#model-limits-output-reasoning-and-context).

## Hardware requirements

The app itself is light: it runs on a small server or a laptop when your models are remote or in the cloud. Running models locally is the heavy part, and depends on the model, the runtime and your GPU memory.

- **Software:** Docker with Compose, or Python 3.11.5+ for a native install. Cookbook also needs `tmux` for background downloads and serving.
- **NVIDIA and AMD GPUs:** supported in Docker through GPU overlays. `scripts/check-docker-gpu.sh` diagnoses passthrough. See the "Cookbook, GPU, Ollama, and troubleshooting notes" block under [Apple Silicon](website/setup.md#apple-silicon) in the setup guide.
- **Apple Silicon:** Docker cannot reach the Metal GPU, so run natively with `./start-macos.sh` for GPU serving through llama.cpp or Ollama. vLLM and SGLang need Linux or WSL2.
- **First local model on an 8 GB GPU:** start with a GGUF Q4 model on llama.cpp.

Cookbook's hardware fit check (hwfit) recommends models that fit the machine it is serving on.

## Installation and deployment

The [setup guide](website/setup.md) is the full reference. In short:

| Path | Where to read |
| --- | --- |
| Docker Compose (recommended) | [Docker](website/setup.md#docker-recommended), with ChromaDB, SearXNG and ntfy bundled |
| Native Linux / macOS | [Native Linux / macOS](website/setup.md#native-linux--macos) |
| Apple Silicon with GPU serving | [Apple Silicon](website/setup.md#apple-silicon) |
| Native Windows | [Native Windows](website/setup.md#native-windows) |
| HTTPS, LAN, Tailscale or a reverse proxy | [HTTPS + LAN/Tailscale](website/setup.md#https--lantailscale-exposure) and [private or proxied deployments](website/setup.md#private-or-proxied-deployments) |
| Backups | [Backup & Restore](website/backup-restore.md) |

Docker binds the web UI and bundled services to `127.0.0.1` by default. Set `APP_BIND=0.0.0.0` only when you mean to expose it, and keep authentication on.

## Configuration

Most configuration happens in the app under **Settings**. Use `.env` only for deployment-level values you need before first boot.

| What | Where |
| --- | --- |
| Theseus settings: output and context limits, reasoning reserve, timeouts, retries, MCP, tool approval, utility model health | [Theseus settings reference](docs/theseus/CONFIGURATION.md) |
| Key `.env` variables: ports, binding, auth, database, ChromaDB, upload caps | [Setup guide: Configuration](website/setup.md#configuration) |
| Every `ODYSSEUS_*` variable with its default | [Configuration reference](website/configuration-reference.md) |
| Built-in MCP servers | [Setup guide: Built-in MCP servers](website/setup.md#built-in-mcp-servers-optional-setup) |
| Optional packages (local speech, PDF viewer, Office extraction) | [Optional dependencies](website/setup.md#optional-dependencies) |

All user data lives in `data/` (gitignored).

## Architecture

```
app.py      FastAPI entry point
core/       auth, database, middleware, constants
src/        llm_core, agent_loop, agent_tools, agent_runtime, harness/, reminders/, search/
routes/     chat, session, document, memory, model … endpoints
services/   docs, memory, search, hwfit (Cookbook) …
static/     index.html, app.js and js/ modules (front end)
frontend/   source modules for shared/ and features/ (published into static/js/)
mcp_servers/, integrations/, companion/   built-in MCP servers and add-ons
```

Theseus-specific engineering notes, including the source-verified architecture and the target multi-harness design, are in [docs/theseus/](docs/theseus/README.md).

## Differences from upstream Odysseus

Everything below is merged on `dev`. Upstream features are unchanged unless listed here. Settings are documented in the [Theseus settings reference](docs/theseus/CONFIGURATION.md).

**Background activity** ([#256](https://github.com/Lodactio/odysseus-theseus/issues/256))

- The Cookbook icon shows your active server jobs across devices. An exclamation mark shows how many approvals need attention. Hover for both counts. The app checks for changes while visible, without opening Cookbook or loading its task history.
- The count covers owner-scoped `JobStore` jobs and live approvals on the single app server. A restart discards pending approval requests. Historical approval cards, legacy Cookbook fleet sessions, and admin-only tmux sessions are excluded.

**Pasted text** (#210)

- What you paste into the message box is recorded as pasted. Theseus reads your request from the words you typed, so code or a log you paste no longer asks for anything by itself, and a message that is only a paste is answered without permission to change anything. The model still receives all of it. A short one-line paste inside a sentence you typed, such as an address, still counts. Group chat and Compare do not record pastes yet.

**Workspace tools** ([prompt inventory](docs/theseus/research/2026-12-20-agent-prompts.md))

- Fenced tool prompts now include directory listing, file discovery and content search when offered. The workspace status example uses a parseable empty object. Full fallback prompts respect disabled tools and current description overrides.
- Selected runtime tools now show examples for TUI host commands, detached backend jobs and paged tool results. Background research summaries identify quick passes and cite supplied sources.

**Long messages** ([#203](https://github.com/lodactio/odysseus-theseus/pull/203))

- Sending or scheduling a long message no longer freezes the rest of the app while the request is classified.

**Memories in the database, with history** ([details](docs/memory-store.md))

- Memories moved from `memory.json` into the main database at the first start. The file stays as a backup.
- What tidying puts away or rewrites, and what an edit replaces, can be brought back from **Past** in the Memory window. Number and age of what is kept are settings.
- Memory search finds your own memories however many closer ones other accounts have, and follows every edit, also one made by the agent or just before a crash. If the index is out of reach, that is reported instead of "no memories".
- Renaming an account changes no memory. A new account with a deleted account's name gets none of its memories. An administrator can assign memories whose account is unknown.
- Sorting calendar events with a model now uses your saved memories.
- A slow embedding server no longer holds up other pages while memories are saved.

**Folder indexing**

- Indexing a folder again replaces the old text of your edited files and removes the text of your deleted files. If an embedding model cannot store the new text, it keeps the old until the folder is indexed again.

**Certificate checks** ([details](docs/tls-trust.md#strict-checks-and-older-certificates))

- Mail, CalDAV, CardDAV, model, integration and webhook servers are checked strictly on every supported Python version. An administrator can accept an older private certificate for one `host:port` under Settings > Integrations. The signature, trusted CA, expiry and host name are still checked.

**Memory, skills and teacher escalation** ([prompt inventory](docs/theseus/research/2026-12-20-agent-prompts.md))

- Empty or malformed persona updates leave saved notes intact. Memory edits use owner-scoped IDs, and cleanup checks for intervening edits before saving.
- Skill audits test proposed procedures before replacing the saved version. Teacher-generated skills require a validated draft and explicit approval.

**Notes, calendars and tasks** ([prompt inventory](docs/theseus/research/2026-12-20-agent-prompts.md))

- The agent distinguishes one-off reminders, event alarms, scheduled jobs and coding checklists. Follow-up task commands use a single returned task ID, even when a name such as `Digest (Backup)` contains parentheses.

**Editor documents** ([prompt inventory](docs/theseus/research/2026-12-20-agent-prompts.md))

- The agent distinguishes feedback from requests to apply changes. Plain PDF imports receive text guidance, while fillable PDFs also receive field instructions. The agent checks for partial results and identifies separate Markdown copies.

**Web search and research** ([prompt inventory](docs/theseus/research/2026-12-20-agent-prompts.md))

- The agent distinguishes quick lookups, known pages, new research and saved reports. When search is unavailable, browser session details and empty fetches no longer trigger an answer based on supposedly retrieved pages.

**Photo Editor** ([agent API](docs/EDITOR_AGENT_API.md))

- The planner distinguishes adding content to an existing photo from generating a new image. Quality checks compare both versions when available and can replace an unsuccessful edit. Instagram posts default to 4:5, with explicit dimensions taking priority.

**Email prompts** ([pilot and measurements](docs/theseus/PROMPT_PILOT.md))

- Drafts follow your saved writing preferences. Built-in prompts no longer prescribe a personal greeting or rewrite dashes and apostrophes.
- The classifier requests the canonical `marketing` tag and still recognizes older `promo` replies. Scheduled translation and interactive translation share the same handling of email content.

**Model-aware output and context** ([#6](https://github.com/lodactio/odysseus-theseus/pull/6))
- Maximum output comes from the model's catalog entry instead of fixed caps. Claude replies with no limit set used to stop at 4,096 tokens, native agent rounds at 256 tokens, and agent runs at 4,096 tokens; each now gets the model's real maximum.
- A reasoning reserve gives thinking models room to think before short answers, so titles, verifiers and summaries no longer come back empty.
- A context window reported by the server beats the name table. When nothing is reported, a configurable fallback (32,768 tokens) replaces the old 128,000 assumption, and the settings show where each window came from.
- Input budgets (attachments, retrieved documents, research pages, file reads and others) and tool output scale with the model's context window instead of staying at fixed sizes.

**Configurable limits and timeouts** ([#5](https://github.com/lodactio/odysseus-theseus/pull/5), [#6](https://github.com/lodactio/odysseus-theseus/pull/6))
- A Timeouts card for request, first-token, stream, quick and background model calls, agent commands and MCP calls, with a multiplier for slower local models.
- Settings that upstream ignored in some paths are now honoured everywhere: research run time, agent step and tool-call limits, tool output limit and email summary length.
- New settings for email reply temperature, email summary length, memories per message and artifact finish nudges.

**Non-destructive conversation compaction** ([#8](https://github.com/lodactio/odysseus-theseus/pull/8))
- Compaction inserts a summary instead of deleting older messages. The model sees the summary; you keep the full transcript in the UI, export, search and recall.

**Utility model health monitoring** ([#8](https://github.com/lodactio/odysseus-theseus/pull/8))
- Background utility models are tracked per model. Failing models are marked degraded or isolated, tried last until they recover, and reported once per episode. State is available at `GET /api/diagnostics/utility-models`.

**A record of what each model request contained** ([settings](docs/theseus/CONFIGURATION.md#runtime-behaviour), [decision 0005](docs/theseus/decisions/0005-context-assembly-contract.md))

- For chat and agent requests, Theseus records which messages, memories and documents were sent, which were cut or summarized, which sources could not be searched, and the provider's token counts including cached ones. It keeps references, sizes and hashes, not the text. There is no screen for it yet; `GET /api/context-records` returns your own records.
- Recording can be turned off. Saving the full text is a separate setting, off by default. Temporary chats are never recorded, and deleting a chat deletes its records.

**Token counts in Message stats**

- Counts the provider reports are no longer marked as estimates in plain chat. When a provider reports only one of the input and output counts, the other is estimated and the message is marked as estimated, in chat and agent mode.

**Safer retries and tool execution** ([#8](https://github.com/lodactio/odysseus-theseus/pull/8))
- A follow-up such as "do that again" or "yes" takes its tool permissions only from what you typed, not from attached documents, and for the browser not from model replies or tool output either. After a message with an attachment that was saved before Theseus recorded typed text, or was edited since, repeat the request in words.
- Model requests retry with error-aware, jittered backoff. Rate limits wait longer, quota and billing errors are not retried, and nothing is retried once output has started.
- Failed or timed-out MCP calls are never repeated automatically, because a write could run twice, and every MCP call has a timeout.
- After the agent reads untrusted content, destructive, admin and email-sending actions need approval on every call. The server enforces this, and you can add more tools to the list.
- Mermaid diagrams render in strict security mode.

**Credential protection** ([#8](https://github.com/lodactio/odysseus-theseus/pull/8))
- The agent's file tools cannot read or write cloud, container, package-registry and git credentials, or key and keystore files (`.pem`, `.key`, `.p12`, `.pfx`, `.kdbx`).
- Logs redact JWTs, private-key blocks, secret-named fields and Authorization, Cookie and API-key headers.

**Runtime reliability, savepoints and migrations** ([#10](https://github.com/lodactio/odysseus-theseus/pull/10), [#11](https://github.com/lodactio/odysseus-theseus/pull/11))
- Group chat saves turn events on the server. Reconnecting can replay completed turns. If the server stops during a turn, the turn shows as recovering until its claim expires, then as interrupted. Check whether external actions took effect before starting a new turn. Theseus never automatically retries them or restores a lost approval. Use a fresh turn ID for a new request, including after cancellation.
- Live chat turns buffer stream events for reconnecting-tab replay and Resume after restart (`agent_run_event_buffer_max`).
- Truncated tool output is stored on disk so the agent can page through the full result with `read_tool_output` (`tool_output_store_max_mb`, `tool_output_store_ttl_minutes`).
- Failover skips fallback models on plain HTTP 400/422, context-overflow and content-filter errors unless `failover_on_invalid_request` is enabled.
- Scheduled tasks accept queued webhook triggers (`202`, `task_webhook_queue_max`) with duplicate debouncing (`task_webhook_debounce_seconds`), optional untrusted webhook payloads (`task_webhook_payload_max_chars`) and admin pre-run checks (`task_precheck_timeout_seconds`).
- Model limits resolve in fixed layers with `model_limit_overrides` and clamp per-model `num_ctx` to reported ceilings unless `context_window_unlocked` is enabled.
- Opt-in per-turn git workspace savepoints (`workspace_savepoints_enabled`, off by default) record private refs under `refs/odysseus/savepoints/...` with guarded undo/reapply.
- MCP tool results preserve `structuredContent`, resource links, embedded resource metadata and `_meta`.
- Schema migrations record into `schema_migrations` (`core/migrations.py`) and keep pre-migration `.pre-migration-*.bak` backups (`db_migration_backups_keep`).

**Account deletion** ([recovery guide](docs/account-deletion-recovery.md))
- Deleting an account also removes its library uploads and indexed passages, skills, memories with their history and search entries, extracted mail attachments and per-account state files. Research and extraction still running for it can no longer save results.
- Creating or renaming an account to an unused name first removes any data still stored under that name.
- Every account has a permanent ID that a rename keeps and a new account with the same name does not get. It is stored in `data/auth.json`, so back that file up with the database.
- Each account's library uploads are in a folder named by that ID. Accounts with similar names ("josé" and "jose", or any two names without Latin letters) used to share one, so managing one account could remove files of the other. Existing files are moved once at startup ([details](docs/library-folders.md)).
- API tokens (`ody_...`) are accepted again. Every one was refused because of a missing import.

**Contacts autocomplete for every user** ([#26](https://github.com/lodactio/odysseus-theseus/pull/26))
- Compose autocomplete works for non-admin users and suggests the people each user has sent mail to, ranked by how well the name or address matches and then by how often and how recently they were mailed. One user's sent-to addresses are never shown to another. The shared address book is shown to admins, and to other users only when `contacts_shared_book_for_users` is on. Editing contacts and the CardDAV settings stay admin only.
- CardDAV timeouts, the contacts cache lifetime and retry backoff, and the number of suggestions are settings.

**Built-in app fixes, batch 1** ([#13](https://github.com/lodactio/odysseus-theseus/pull/13))
- The mail reader no longer loads remote content when a message opens. CSS backgrounds, `background=` attributes, video posters, image inputs and audio/video sources are blocked. Posters and image inputs become click-to-load images like other remote images; CSS background images are dropped.
- When a mail server renumbers a folder (its UIDVALIDITY changes), that folder's cached headers and previews are discarded instead of showing other messages' subjects.
- Document find/replace matches correctly next to characters whose lowercase form is longer, such as Turkish "İ". An autosave no longer overwrites a "Save version" checkpoint or a "Restored from vN" snapshot made seconds earlier.
- Note tag filters (the notes API, the agent's `manage_notes` list and `odysseus-notes list --label`) match a single tag, so a note tagged `work urgent` is found by `work`, and a calendar reminder note stays one after you add your own tags *(calendar reminders later moved off notes onto the shared reminder service in [#27](https://github.com/lodactio/odysseus-theseus/pull/27))*.
- Background note reminders no longer send ownerless legacy notes to every account once accounts are set up.
- Outgoing webhooks only receive events from their owner's own sessions. Existing hooks are assigned to the admin; with login off every hook still gets everything.
- Scheduled runs record the right model when several run at once, and event-triggered task counters no longer lose counts under concurrent events.

**Built-in app fixes, batch 2: time zones** ([#16](https://github.com/lodactio/odysseus-theseus/pull/16), [#26](https://github.com/lodactio/odysseus-theseus/pull/26))
- Calendar events created in the app, by the assistant or from email invitations remember their time zone, so recurring events stay at the same local time after a daylight-saving change, and calendar export writes them in that zone.
- Scheduled tasks remember the time zone they were created in, so a daily 09:00 task stays at 09:00 local time across daylight-saving changes and weekly tasks fire on the weekday you picked. Cron schedules created in the UI run in your time zone.
- Note reminders sent by email, ntfy or webhook fire at the right local time, repeating reminders keep repeating with no browser tab open, and a reminder missed while the server was down is still sent once, up to `reminder_catchup_minutes` (default 60) late.
- A repeating note reminder can repeat from completion (`repeat_from: completion` on the notes API and the agent's `manage_notes`; not in the web UI yet): it moves on when its last open task is ticked, counted from then, and in the same write the checklist is unticked for the next round and the finished round (the checklist as ticked, its due date and the next one) is kept in a completion history apart from the note (`GET /api/notes/{id}/completions`, `note_completion_history_max`). `GET /api/notes/export.ics` exports your own notes with a due date as read-only VTODO tasks (due time, alarm, status and, where exact, the repeat rule) for task apps.

**Built-in app fixes, batch 3: saves no longer overwrite each other** ([#17](https://github.com/lodactio/odysseus-theseus/pull/17))
- Document saves check which version they were based on. A late autosave can no longer silently overwrite a newer AI edit: your unsaved edits are saved as a new version on top of it with a notice, or the newer text loads if you had no unsaved edits. Each version number in a document's history is unique.
- Editing a synced calendar event or CardDAV contact changes only the edited fields on the server copy, keeping attendees, alarms, exceptions, photos, organisations and the event's time zone. Saves are conditional, so a change made on another device is merged instead of overwritten; if both sides changed the same field, the server's version is kept and the conflict is logged. Contact import never replaces an existing card.
- When a note was edited elsewhere while you were typing, changes to different lines (including different checklist items) merge automatically with a "Merged with changes made elsewhere" toast. The Reload / Keep mine choice appears only when both sides changed the same lines.
- After downtime, a scheduled task slot more than `task_misfire_grace_seconds` late (default one week) is shown as "missed" instead of firing, so a weeks-old one-off no longer runs out of context. `task_misfire_coalesce` chooses whether a backlog runs once or slot by slot. Two processes sharing a database can no longer run the same scheduled slot twice.

**Built-in app fixes, batch 4: mature libraries instead of hand-rolled formats** ([#18](https://github.com/lodactio/odysseus-theseus/pull/18))
- Mail sends recipients with non-ASCII names (such as "Jörg Müller") as readable addresses, no longer shows a forwarded message's text as the main body, and can search for non-ASCII words, falling back for servers that refuse UTF-8 and using Gmail's native search. The email agent numbers attachments the same way the mail reader does.
- Recurring events keep their exceptions: skipped dates and individually moved or cancelled occurrences from CalDAV or an imported .ics are shown, and import no longer duplicates them. One occurrence can be moved or resized on its own (and syncs to CalDAV), and editing a series from one occurrence no longer moves the series start. Calendar export includes exceptions, alarms and categories.
- Document diff review and version summaries use jsdiff: changed words are highlighted inside changed lines, and an inserted line counts as one change. Editing a CSV in the table view keeps its delimiter, line endings, blank lines and untouched quoting.
- Exporting a Markdown or imported Word document to Word keeps lists, checklists, tables, links, code blocks, quotes and images. Importing a Word file keeps its embedded pictures and maps Title, Subtitle and Quote styles. The LibreOffice conversion time limit is the `document_conversion_timeout_seconds` setting (default 120 s).

**Built-in app fixes, batch 5: limits and hidden mail content** ([#19](https://github.com/lodactio/odysseus-theseus/pull/19))
- Email AI (summaries, reply drafts, triage, translation and the agent's email tools) no longer reads hidden email content such as preheaders, invisible or white-on-white text and zero-width characters. How much email text it reads grows with the model's context window. Reply drafts get a configurable `email_reply_max_tokens` budget (default 6144), and a retry is no longer smaller than the first attempt.
- Scheduled tasks and note history are configurable: how far a paused task is pushed back (`task_defer_minutes`), how many rounds a scheduled research task runs (`scheduled_research_max_rounds`), and how many versions, characters and days of history a note keeps (`note_versions_max`, `note_versions_max_chars`, `note_version_max_age_days`).

**Built-in app fixes, batch 6a: search, trash, retries, triage and threads** ([#20](https://github.com/lodactio/odysseus-theseus/pull/20))
- Deleting a note moves it to a Trash for 30 days (`note_trash_retention_days`; 0 deletes at once) with its history and shares kept, and the agent or the API can restore it.
- Note search uses a full-text index with relevance ranking and match snippets, and the Notes list poll answers "not modified" without reading every note.
- Scheduled LLM and research tasks can retry runs that fail with a temporary error (timeout, server error, rate limit) with a doubling delay (`task_retry_max_attempts`, off by default). Deferred runs stay in the history, and run history older than 90 days is pruned (`task_run_retention_days`; 0 keeps everything).
- Background email scans get tags, spam and calendar events from one model call per message, falling back to separate calls if the answer is incomplete (`email_triage_combined`). Your own messages and saved contacts are never moved to Junk.
- Mail is grouped into conversations by Message-ID, References and In-Reply-To across folders, so replies in Sent join their thread. The mail list API reports `thread_id` and `thread_size`, `GET /api/email/thread` returns a whole conversation, and AI reply drafts read the conversation's earlier messages.

**Built-in app fixes, batch 6b: shared IMAP layer** ([#21](https://github.com/lodactio/odysseus-theseus/pull/21), [#25](https://github.com/lodactio/odysseus-theseus/pull/25))
- Mail connections go through one shared module built on the IMAPClient library. The agent's email tools now connect through the same address-checked, certificate-verified connection as the web app, and fall back to copy-and-delete on servers without MOVE.
- The agent's email tools follow the web app's private-address rule for reading and sending: in a multi-user install, only admins can point them at private or local mail servers unless `EMAIL_ALLOW_PRIVATE_IPS=true` is set.
- The agent's email tools work with Gmail accounts connected through Google sign-in, for reading and sending. An expired token is refreshed, and a revoked one asks you to reconnect the account.
- Agent email search covers sent and archived mail under the account's own folder names (Gmail's "Sent Mail" and "All Mail" included), lists each message once, and matches every word rather than the whole query as one phrase; put a phrase in quotes. The agent's mail tools no longer move mail to Trash when the requested folder is missing and its name merely contains a word like "bin".
- When the agent deletes, archives, moves or flags mail, its own lists and searches show the change at once instead of the old state until the web app next refreshed.
- Scheduled mail, approved agent drafts, the agent's direct sends and `odysseus-mail send` deliver to a name with a comma in it, such as `"Smith, John" <john@corp.example>`, as one recipient. A To, Cc or Bcc field with no readable address is an error that names it, and nothing is sent.

**Built-in app fixes, batch 6c: all mail code on the shared IMAP layer** ([#22](https://github.com/lodactio/odysseus-theseus/pull/22))
- Every mail command in the web app, background pollers and daily brief now goes through the shared IMAP layer and uses UIDs rather than sequence numbers. AI reply context no longer quotes back the email being answered, and signing a PDF that came from an email fills in the reply headers from the right message in multi-user setups.
- Saving a sent message or draft works with Sent/Drafts folders whose names contain spaces (such as Outlook's "Sent Items"), and bulk delete on servers without IMAP MOVE copies to Trash instead of failing.

**Built-in app fixes, batch 6d: incremental mail sync** ([#23](https://github.com/lodactio/odysseus-theseus/pull/23), [#26](https://github.com/lodactio/odysseus-theseus/pull/26))
- Mail list refreshes are incremental. Using the folder's UIDNEXT, message count and, when the server supports it, CONDSTORE modification sequences, an unchanged folder refreshes without downloading anything, and flag changes and deletions made in other mail clients are picked up.
- The reader fetches only the body parts it shows, and attachment downloads fetch only that attachment, so a body placed after a large attachment is no longer cut off.
- Unsubscribe-by-mail, away replies, urgency alerts, scheduled sends, note reminders, task-output mail and the agent's send tool now give each message a Message-ID on the sender's own domain (some providers silently dropped the old `odysseus.local` IDs; scheduled sends had none) and build it with the same header-safe builder as normal sends. The compose HTML cleaner now runs on the nh3 library with the same allowlist; malformed HTML comes out well-formed.

**Outgoing webhooks: signatures, retries and a delivery log** ([#26](https://github.com/lodactio/odysseus-theseus/pull/26))
- Outgoing webhooks are signed per the Standard Webhooks spec (`webhook-id`, `webhook-timestamp`, `webhook-signature`), so receivers can reject replays and duplicates. The old `X-Odysseus-Signature` header is still sent but is deprecated.
- Failed deliveries (server error, rate limit, timeout or lost connection) are retried in the background with a doubling, jittered delay (`webhook_retry_max_attempts`, default 3; 0 turns it off). The delivery timeout is `webhook_delivery_timeout_seconds`.
- Each hook keeps its last 20 delivery attempts (`webhook_delivery_log_max`), readable by its owner at `GET /api/webhooks/{id}/deliveries`. There is no view for it in the app yet.

**Agent note edits by anchor and section** ([#26](https://github.com/lodactio/odysseus-theseus/pull/26))
- The agent's `manage_notes` tool can change part of a note without resending it: `append` adds text at the end, `replace_text` swaps an exact string that must match once (or every match with `replace_all`), and `section_edit` replaces, appends to or clears the body under a Markdown heading. `view` lists the note's headings with their levels and line numbers. These edits go through the same permission, note-chat scope, conflict, history and search-index checks as a full update, and leave existing checklist items as they are.
- Reordering notes is one database update, capped at 5,000 ids per request.

**Calendar: two-way reminders and calendar limits as settings** ([#26](https://github.com/lodactio/odysseus-theseus/pull/26))
- Event reminders and iCalendar alarms map both ways. A CalDAV pull or ICS import turns the event's alarm into its reminder, and changing or clearing the reminder in Odysseus updates only that alarm on the server and in exports; the event's other alarms are kept.
- The CalDAV pull window (`caldav_sync_lookback_days`, `caldav_sync_lookahead_days`), the recurrence expansion cap (`calendar_rrule_expansion_limit`), the CalDAV connection-test timeout (`caldav_timeout_seconds`) and the quick-add parse call's timeout and answer budget (`calendar_event_parse_timeout_seconds`, `calendar_event_parse_max_tokens`) are settings; the defaults are the old fixed values.

**Shared reminders: calendar and email reminders without notes** ([#27](https://github.com/lodactio/odysseus-theseus/pull/27))
- Calendar, email and notes remind through one shared reminder service (`src/reminders/`), and each app keeps its own data. A calendar reminder is the event's own reminder setting: no note is written, and every occurrence of a recurring event reminds, with only the next one scheduled. Email "remind me to reply" is stored on the message, goes out once, and is skipped if you have already answered; "make a task" turns a message into a todo note when you want one. Each reminder is claimed in a delivery receipt before it is sent, so it goes out once across scans and processes, and a failed send is retried.
- `GET /api/reminders/upcoming` lists your calendar and email reminders for the next days. `GET`/`POST /api/email/reminders`, `DELETE /api/email/reminders/{id}` and `POST /api/email/task-from-message` manage reply reminders.
- New settings: `reminder_scan_interval_seconds`, `reminder_receipt_retention_days`, `reminder_claim_timeout_seconds`, and the formerly fixed `reminder_synthesis_max_tokens` and `reminder_request_timeout_seconds`.

**Frontend web standards, accessibility and UI modernization** ([#28](https://github.com/lodactio/odysseus-theseus/pull/28))
- IME-safe Enter handling (`isImeEvent`) across chat, documents, notes, image editor and email inputs stops CJK/IME composition commits from submitting prematurely in Safari, Chrome and Firefox.
- Dynamic `color-scheme` synchronization keeps native scrollbars and form controls aligned with the active dark or light theme; `login.html` switches `#password` autocomplete to `new-password` in setup/signup mode.
- Accessibility upgrades: a Skip-to-chat keyboard link, Windows High Contrast (`forced-colors`) system-color token overrides (preserving color-picker swatches), `prefers-reduced-motion` guards for `perlin-flow`/`ascii-fireflies` and compare/gallery/cookbook/calendar animations, `:user-invalid` styling and dynamic `contrast-color()` button legibility.
- Confirm and prompt modals (`styledConfirm`, `styledPrompt`) use native top-layer `<dialog>` (`showModal()`, `closedby="any"` with pointer-bounds fallback), and `#toast` progressively uses `popover="manual"` with `ariaNotify()` and focus-paused auto-dismiss.
- Progressive `field-sizing: content` auto-growing textareas, `content-visibility: auto` list rendering isolation, standard CSS `mask` support (fixes Firefox accent sweeps), `text-decoration` link underlines, `sibling-index()` domino staggers, `interpolate-size: allow-keywords` disclosures, scroll-driven `.doc-tab-scroll` fade masks, `@layer theseus-base/components/overrides`, and a shared Sanitizer API / Trusted Types bridge wired into the email reader.
- Expanded skill cards keep a usable raw-editor height on desktop. Accordion disclosures that animate `block-size` set `interpolate-size: allow-keywords` on their own selectors, and library cards keep their previous expand layout.

**Notes Trash view**
- The Notes panel has a Trash button next to Archive. It lists your deleted notes with when each was deleted and when it will be removed for good (from `note_trash_retention_days`), with Restore, Delete forever and Empty trash. Escape or the button goes back to your notes.

**Email: failures, moves and sending**
- A mail folder or search that the server fails to load shows an error instead of an empty mailbox, and the failure is not cached.
- Moving mail to a folder that does not exist is refused. Names that merely contain "bin", "trash", "spam" or "archive" (such as "Cabinet") no longer send it to Trash, Junk or Archive.
- Filtering by a sender works with accents and other non-ASCII characters, and also narrows tag filters.
- With sign-in on, admins can send from the compose window through a mail server on the local network, as the connection test already allowed.
- A message just sent, or a scheduled one just delivered, appears in Sent without a manual refresh.
- When a mail search fails, the library says so instead of leaving the loading placeholder up.
- A scheduled message or approved agent draft whose sending is interrupted stays in the Scheduled folder, marked "may have been sent". It is never sent again automatically; you can send it again or remove it, as you can one that failed. `odysseus-mail poll-scheduled` reports these under `unknown`.
- Scheduled mail is sent after a restart without opening a mail folder first, and the Scheduled folder shows send times in your time zone.
- Mail limits and timeouts have one value for the web app, the background jobs and the agent. The agent waits 30 seconds for the mail server, as the web app does, and `ODYSSEUS_IMAP_TIMEOUT_SECONDS` now applies to it too. The output budgets for writing style, tags and spam, calendar events, urgency and signatures are [settings](docs/theseus/CONFIGURATION.md#email-and-memory). Extracting a writing style is no longer cut off after 45 seconds.
- A mail server that is slow or not answering holds up only mail. Every request to it waits on separate threads (`mail_worker_threads`, default 16), so chat and other pages keep answering.
- One mail account that stops answering no longer holds up the others. Each account may have `email_connections_per_account` requests running at once (default 4), each with its own connection, and further ones wait without taking a mail thread.
- Accounts, Google sign-in and mail connections have one implementation for the web app and the agent. The Trash and Archive folders named in `TRASH_FOLDER` and `ARCHIVE_FOLDER`, or in the settings `trash_folder` and `archive_folder`, now apply in the web app as well.
- The agent asks the mail server every time it lists or searches mail, so it finds a message that arrived a moment ago or that Theseus has never listed. Without a named account it searches all of them.
- When a mail server cannot be reached, the web app, the agent and `odysseus-mail list` show the mail saved from the last time, and say so with its age. One setting, `email_list_cache_seconds` (default 45), says how long the web app may reuse a list.
- Blocking a sender through the agent moves only messages from that exact address to Junk, not others that mention it.
- Looking up a person by name finds them when the name holds a comma ("Smith, John"), and looks in the account's real Sent folder, also when it is not called "Sent", as in Gmail. The agent's lookup reads the email history too when sign-in is on, and says so when it could not.
- When the mail server cannot be reached, the agent and `odysseus-mail read` show a message that was opened before, and say how old the copy is.
- The agent's mail tools run inside the app instead of in a separate process. What the agent moves, deletes or marks shows in the Email window at the next refresh, and what you change there shows in the agent's next list.
- Deleting, archiving, moving and flagging mail work the same in the app, for the agent and for the spam filter. After a move or delete the source folder is checked, and a message that is still there is reported as not moved, even when the mail server said it was. When the connection breaks partway, the answer says that the outcome is not known, and nothing is repeated.
- Deleting creates a Trash folder when the account has none, also for the agent.
- When archiving, deleting or marking mail as done fails, the message stays in the Email window's list and the window says so. Messages chosen for bulk delete come back if the mail server did not move them.
- Actions on search results in the Email window, for one message or a selection, change the message that was found. Before, a result from another folder could change the message with the same number in the selected folder. A message open in its own tab also stays with its account when another one is selected, and deleting a selection says that messages moved to Trash only after the server confirms it.
- The mail reader always shows what the sender wrote: above a quote, below it and between quotes. Before, a formatted reply, such as one from Outlook in a longer conversation, could open with only the quoted message. Text after "Thanks!" or "Sent from my iPhone" is no longer folded away as a signature unless it reads like one.
- Only a person can change mail accounts, test a connection, or turn on and write away replies. The agent could do this through its general app tool, and so change where mail goes or send text without approval. It is now refused.
- Unsubscribing, blocked senders, the daily brief, urgency alerts and the mail health check use the same mail code as the app and the agent.
- The agent also reads visible text in newsletter-style layouts and in messages whose plain text part is blank, and is told when a long message is cut. Text that a reader can't see is still left out.
- Unsubscribing and reminder cleanup move mail to Trash and leave it in place when that fails. They no longer delete the original instead.
- Permanently deleting a message, in the app or through the agent, removes only that message, not others marked deleted in the same folder. The same holds for moves on servers without IMAP MOVE and for draft and reminder cleanup. A server that cannot delete by message (no UIDPLUS) reports an error instead.
- Every message is written down before it is sent, whoever sends it: you, the agent, an API token, a schedule, an away reply, a reminder, a task or the command line. Stopping Theseus at any moment loses no message and sends none twice. When the connection breaks partway, the answer says that the message may have been delivered, and it appears in the Scheduled folder, where you decide.
- Pressing Send again after a lost connection does not send the message twice.
- When approval is on for mail the agent sends (Settings > Email > Mail processing, on by default), a reply that waits is no longer called sent, and the original is marked as answered only once the reply went out. The agent cannot approve mail, reach the sending addresses in another way, or turn approval off.
- Mail that waits for your approval is in the Scheduled folder of the Email window. Open a message to see the sending account, all recipients including Cc and Bcc, the attachments and the whole text, then approve or discard it. The window says that it was approved or discarded only when the server confirms it.
- The agent's shell cannot go around that approval on the server. Its commands run in a sandbox without the app's files and passwords, and on Linux 6.7 and later they and the agent's browser cannot connect to Theseus itself. Before, with login turned off, a command could send mail or leave the sandbox that way. On a system that cannot block that connection, such as an older Linux, the agent's commands and browser do not start while login is off, and the answer says so. Turn login on to use them there. Your own `odysseus-mail`, cron and systemd use is unchanged.
- An agent using the app’s internal API cannot save your settings (including assistant settings via `PATCH /api/assistant/settings`), change your email writing style, administer skills or revoke API tokens. These controls remain available to authorized people with login on or off. Settings changes through the native tool and default-changing scheduled `cookbook_serve` tasks require explicit approval.
- With login turned off, Theseus no longer trusts every request that reaches it. Each browser opens a sign-in link once, without a password, and stays signed in for a year ([how to get the link](website/setup.md#using-theseus-without-a-login)). API tokens, phone pairing and the Codex and Claude integrations need login on. Without it their permissions were never checked. Everything else that could show or change something is refused, from this machine, through a reverse proxy or from the network. Before, anything that could reach the port could act as you, including an agent's command through a reverse proxy.
- An agent's command outside the sandbox needs your approval every time: any command on a connected terminal's computer (`host_shell`, and there also `bash` and `python`), and a model server that the agent starts or schedules with a command of its own, and a scheduled task that runs a command (`run_local`, `run_script` or `ssh_command`) when the agent creates, changes, starts or resumes it. The card shows the whole command, where it runs, the folder, the permissions and the agent's reason. It covers that one command, and turning tool approval off, an earlier approval or an unattended terminal run does not skip it. An unattended run cannot answer, so such a command does not run there. Commands in the sandbox and presets you saved in Cookbook start as before. When a remote server is selected in Cookbook, the agent must name the server it starts a model on.
- The same approval covers mail from scheduled tasks. A result that a task sends by mail, to you or to somebody else, waits in the Scheduled folder until you approve it, also for tasks that you made earlier. The task's notification and activity say so. Reminders, urgency alerts and away replies still go out at once, and the agent can no longer change the address that reminders are mailed to.
- Connecting an external MCP server gives the agent no power to use its tools. Each tool is denied until an administrator allows it or chooses to be asked each time, for chats, scheduled tasks, plan mode and check-ins alike. Decide in **Settings > Integrations** on the server's page, where you can also run a tool yourself, or with `scripts/odysseus-tool-permissions` at a terminal, where you sign in as an administrator. A chat that needs a tool nobody has decided about leads you there. The permission ends when the server, its sign-in or the tool changes, and is checked again just before each call. Tools with a high impact, such as deleting or paying, can only ask. `ODYSSEUS_LOCAL_MCP_READ_TOOLS` and `ODYSSEUS_LOCAL_MCP_WRITE_TOOLS` grant nothing any more. The page shows the listed tools as suggestions. **This also stops tasks that you made earlier:** a result for a denied tool waits in Tasks > Activity. See [MCP tool calls](docs/theseus/CONFIGURATION.md#mcp-tool-calls).
- The agent always asks before it changes where reminders, searches or editor requests go, shares contacts or defaults with other users, adds or turns on a webhook, MCP server or model endpoint, or creates an API token, also when tool approval is off. Before, it asked only after it had read untrusted content. It cannot turn tool approval off.
- All mail is built the same way: your display name is on scheduled mail, agent mail, reminders and alerts too. An incomplete address among complete ones is an error that names it. Recipients that the mail server refused are named, while the others get the message.
- A message whose attachment is gone is not sent without it.
- `odysseus-mail send` works with Google accounts and STARTTLS, and follows the private-address rule.
- `scripts/odysseus-mail-check` checks one of your accounts against its real provider: it sends messages from the account to itself, moves them around, says what worked, and puts them in the Trash.
- On a machine without IPv6, a server whose name also has an IPv6 address is reached at its IPv4 address. Before, the connection could fail at once.

**Email: threaded conversation list**
- The Email list shows one row per conversation: the newest message, its participants, a message count and an unread mark when any message is unread. Opening it shows the whole conversation in the reader, older messages collapsed (unread ones open) above the newest, and your replies from Sent included; each older message has its own Reply and Forward. Search options › View › Conversations switches back to the flat list (stored in the browser). Bulk select picks every loaded message of a conversation; Drafts and Scheduled stay flat.

**Settings rows for the API-only settings**
- The 43 Theseus settings that could only be changed in `data/settings.json` or through `PUT /api/settings` now have rows in Settings, for admins only: **Email > Email AI** and **Mail processing**, **Reminders > Reminder service**, **Integrations > Contacts and autocomplete**, **Calendar sync and quick add** and **Outgoing webhook delivery**, **Agent Tools > Scheduled tasks** and **System > Notes and documents**. Each row shows its unit, range and default, long times in friendlier units (604800 seconds reads "1 week"), and says what 0 means. Settings search finds them by plain words or by the setting's key.
- `email_thread_max_references` (1 to 10,000), `email_thread_subject_window_days` (0 to 3,650) and `email_triage_combined` (true or false) are now validated by the server like the other settings.

**Calendar: edit one, following or all events of a repeating series**
- Editing, dragging, resizing or deleting an occurrence of a repeating event asks whether to change this event, this and following events, or all events. "This and following" ends the old series before the occurrence and starts a new one there, keeping the remaining count and any skipped or moved dates, and syncs both to CalDAV. Dragging and resizing used to change only that occurrence, and the event form always changed the whole series. A change only a series can have (the repeat rule, all-day, colour or reminder) leaves out "This event". Undo is offered for single events and single occurrences.

**Tasks: custom repeat rules, cron in plain language, and an urgency sort**
- A scheduled task can repeat on a custom rule: every N hours, days, weeks, months or years, on chosen weekdays, on a day of the month or its last day, or on the first to fourth or last weekday, ending never, on a date or after a number of runs. The form shows the rule in plain language and lists the next five run times from the server, for every schedule type.
- Cron schedules are described in words ("Every weekday at 08:30") in the form and the task list, with errors shown under the field as you type.
- The task list can sort by urgency, using Taskwarrior's formula. The weights are yours to change next to the sort menu, and both the sort and the weights are saved per user.

**Documents and Notes: modern editors**
- Source and Markdown editing in Documents, and the Markdown source mode of a note, now run on CodeMirror 6: syntax highlighting for more than 20 languages, several cursors, bracket matching and line numbers. Undo covers AI edits and other programmatic changes, and each open document keeps its own undo history. The editor is served from the app itself and works offline once loaded.
- Find in Documents gains match case, whole word and regular expression. In regular expression mode a replacement can use groups (`$1`, `$<name>`).
- **Settings > Appearance > Editors** switches back to the classic text box and sets the document sizes above which highlighting is dropped or the classic text box is used. The email composer and documents under review keep the classic text box.
- Visual mode for Markdown documents runs on ProseMirror. Undo and redo cover typing, toolbar actions, pasting and AI edits as separate steps, and survive switching tabs. Several selected paragraphs become one list or one code block, Tab in the last table cell adds a row, a table column keeps one alignment, and pasted content is reduced to what Markdown can hold instead of blocking the save. The Markdown is still written the same way, so untouched blocks keep their exact source. **Visual editor** in the same settings card switches back to the browser's own rich-text editing.
- A document with bold, italic or code text at the end of a line, followed by another line in the same paragraph, can be edited visually. It used to block saving.

**Chat: messages with images and attachments**
- Sending an image no longer freezes the app while Theseus works out which tools the message needs. It now reads the words you typed, not the encoded image.
- A follow-up sent with an image, such as "do that again", keeps the previous turn's tools like a text-only one. Text inside an attached document no longer counts as your request when a later message refers back to it.

- Text longer than 5,000 characters pasted into the chat box is attached to the message as a text document instead of filling it. The model still gets all of it. Click the document to put the text back in the message. The length is a setting (`paste_to_document_chars`, 0 turns it off, in **Settings > System > Notes and documents**). Pastes stay in the message in incognito, group chat and Compare, after a slash command, and while a reply is being written.
- On a phone, pasting text with line breaks no longer sends the message by itself.

**A slow provider no longer freezes the app**
- While a search engine, speech service, vision model or model server is slow to answer, only the request that needs it waits. In upstream, the whole app stops answering everyone until it replies.
- ChatGPT subscription sign-ins are renewed in the background before they end, so a chat does not wait for it.
- How many such calls may wait at once is a setting (`provider_wait_threads`, default 40, in **Settings > Agent Tools > Timeouts**).
- Speech, web search, memory import and reading scanned PDFs follow the timeouts of the services they call, not the general request timeout.

**Deep Research survives a restart** ([design](docs/theseus/decisions/0004-execution-contract.md))
- Research is saved after every round. After a crash or a restart it goes on from the last finished round instead of being lost, and its answer still reaches the chat that asked. If it cannot go on, you get what it had found, marked as incomplete. The limits are [settings](docs/theseus/CONFIGURATION.md#resuming-research-after-a-restart).
- A report says how many searches and pages could not be reached or read. Research that found nothing because its sources were down no longer reads as "nothing found".

**Heavy work in separate processes** ([design](docs/theseus/decisions/0004-execution-contract.md))
- Sharpen in the image editor runs in its own process. Chats and pages keep answering meanwhile, and if the process crashes or runs out of memory you get a message instead of losing Theseus. The other local image tools still run inside Theseus.
- Large pictures no longer fill Theseus' own memory: they go to disk and back in small pieces, with a size limit, and are refused before the upload when the queue is full.
- Leaving the page or cancelling stops the work instead of letting it finish unseen. A [time limit, the number of processes and the length of the queue](docs/theseus/CONFIGURATION.md#heavy-work-in-separate-processes) are settings.

**Token counts and cost estimates include cached input**
- With Anthropic's API, the input count, total and context percentage cover the whole prompt. Upstream leaves out the part read from or written to the prompt cache, which is usually most of it.
- Cost estimates price cached input at the provider's own cache rates for Claude and OpenAI models. Models whose cache rates Theseus doesn't know pay the ordinary input price. Messages saved before this change keep their old counts.

**Using the app no longer stops background work**
- Scheduled tasks, including scheduled research, keep running while you use Theseus. In upstream, almost any page visit cancels them and pushes them back 15 minutes.
- A chat still goes first on a local model. The background request it interrupts is made again afterwards instead of ending the task. How often that may happen (`background_model_restarts_max`, default 3) and how long the model must be free first (`background_model_idle_seconds`, default 1.5) are settings.
- To pause background tasks while you use the app, as upstream does, turn on `pause_background_while_active` in **Settings > Agent Tools > Scheduled tasks**.

**Commands that are stopped in Docker**
- A terminal command that runs into its time limit no longer claims that processes survived when all of them were killed, and stopped commands no longer leave dead process entries behind until the container restarts. The image now starts [tini](https://github.com/krallin/tini) as its first process.

**Commands stop when they should**
- A shell command that runs into its time limit ends together with everything it started, and the answer comes within seconds. In upstream, a command without a terminal could go on until its last child process ended. The same happens to a command whose page is closed while its output is streaming.

**Behaviour changes to know when switching from upstream**
- On first start, calendar reminder notes the app made for you become the event's own reminder and the notes are deleted. A reminder note you edited by hand is kept as an ordinary note with its own due date.
- Primary accent buttons (send, confirm, admin add) use CSS `contrast-color()` where supported, choosing black or white text automatically for higher legibility against the active theme accent.
- A failed non-optional schema migration now stops startup unless `ODYSSEUS_ALLOW_FAILED_MIGRATIONS` is set, and downgrading across a newer schema is refused unless `ODYSSEUS_ALLOW_DB_DOWNGRADE` is set.
- Plain HTTP 400/422 errors, context-overflow errors and content-filter refusals no longer try fallback models unless `failover_on_invalid_request` is enabled (for 400/422).
- A per-model `num_ctx` above a reported server/catalog ceiling is clamped to that ceiling unless `context_window_unlocked` is enabled.
- A webhook delivery that gets a server error, rate limit or timeout is sent again up to three times by default, so a receiver can see one message more than once (with the same `webhook-id`). Set `webhook_retry_max_attempts` to 0 for the old single attempt.
- The fallback context window for models that report none is 32,768 tokens instead of 128,000. Raise "Context window when unknown" in Settings if your unreported models are larger.
- Short calls and agent runs get more output room than before.
- The agent can no longer read `.pem`, `.key` (including Keynote files) or `.npmrc` files inside projects.
- The agent can only launch known model servers through Cookbook, on any server. To let it start your own script, save the command as a preset. Launches you make or schedule yourself are unchanged.
- `api_call` and `app_api` count as admin calls, so after untrusted content they ask for approval on every call, including reads.
- Note tag filters ignore ASCII case on SQLite, so `label=Work` also matches `work`.
- A built-in scheduled task that you delete comes back at the next restart rather than on the next page load.
- Multi-user installs whose non-admin users read mail through a mail server on the local network need `EMAIL_ALLOW_PRIVATE_IPS=true` for the agent's email tools, as the web app already required.
- Deleted notes go to a Trash and are purged after 30 days rather than deleted at once. Set `note_trash_retention_days` to 0 for the old behaviour.
- An API token with only `todos:read` can no longer restore or trash notes through `/api/codex/todos`; those actions, like the new body edits, need `todos:write`.
- Existing weekly and daily scheduled tasks keep their old UTC timing until you edit and save them; after that they run in your browser's time zone, which can move their next run.
- Bundled SearXNG publishes on loopback host port `7012` (`SEARXNG_HOST_PORT`, mapped to container port `8080`) and native `SEARXNG_INSTANCE` defaults to `http://localhost:7012` instead of `8080`, avoiding conflicts with `llama.cpp` and other local services on `8080`. Set `SEARXNG_HOST_PORT=8080` or `SEARXNG_INSTANCE=http://localhost:8080` in `.env` if you need the upstream port.
- Deep Research History card menus portal to the page so every action stays visible and clickable, including on cards that use `content-visibility: auto`. Card menus share one portal helper for placement, stacking, and dismiss.

> Maintainers: update this section in any PR that adds or changes user-facing behaviour, and list only what is merged.

## Troubleshooting

| Problem | Where to look |
| --- | --- |
| Containers will not start, or you lost the first admin password | [Container startup guide](docs/container-startup.md) |
| Port in use, macOS AirPlay on 7000, `.env` ignored on Windows, copy buttons blocked over HTTP | [Common self-host traps](website/setup.md#common-self-host-traps-30-second-fixes) |
| GPU not visible in Docker | `scripts/check-docker-gpu.sh`, then the GPU notes in the [setup guide](website/setup.md#apple-silicon) |
| Ollama tool calls not firing, or Docker cannot reach Ollama | The Ollama notes in the [setup guide](website/setup.md#apple-silicon) |
| Embedded ChromaDB fails | [`chromadb-client` conflicts](website/setup.md#chromadb-client-conflicts-with-embedded-chromadb) |
| Outlook or Microsoft 365 email | [Outlook email guide](website/email-outlook.md) |
| Replies cut short, or a local model times out | Check the model's detected limits and the timeouts in the [Theseus settings reference](docs/theseus/CONFIGURATION.md) |
| Titles or summaries stop appearing | `GET /api/diagnostics/utility-models` shows whether a utility model is isolated |

## Development roadmap

Theseus is moving Odysseus toward a multi-harness AI environment: the workspace hosts interchangeable models and interchangeable execution engines. The phases, from reconnaissance and technical-debt cleanup through a harness contract, shared infrastructure, external harness integration and harness evaluation, are in the [execution plan](docs/theseus/EXECUTION_PLAN.md). What has actually landed is recorded in [PROGRESS.md](docs/theseus/PROGRESS.md).

Foundational harness contract, capability, transcript, registry and handoff modules exist in `src/harness/`, but external harnesses are not yet wired into the workspace. Upstream's own direction is in [ROADMAP.md](ROADMAP.md).

## Contributing

Theseus changes target the `dev` branch of [Lodactio/odysseus-theseus](https://github.com/Lodactio/odysseus-theseus), except slices of an [authorized campaign](docs/theseus/rules/campaigns.md), which go to its own branch. Start with [CONTRIBUTING.md](CONTRIBUTING.md), which describes this fork first. Agent and project rules are in [AGENTS.md](AGENTS.md), the documentation map is [docs/README.md](docs/README.md), and engineering knowledge is in [docs/theseus/](docs/theseus/README.md). Changes that belong in upstream Odysseus go to [odysseus-dev/odysseus](https://github.com/odysseus-dev/odysseus); that route is labeled separately in the contributing guide.

## Security

Odysseus is a self-hosted workspace with powerful local tools. Treat it like an admin console.

- Keep `AUTH_ENABLED=true` for any network-accessible deployment.
- Keep `LOCALHOST_BYPASS=false` outside local development.
- Do not expose raw model or service ports publicly; put HTTPS and a trusted proxy or private access layer in front.

Details: [Security notes](website/setup.md#security-notes), [SECURITY.md](SECURITY.md) and [THREAT_MODEL.md](THREAT_MODEL.md).

## Acknowledgments and licensing

Odysseus-Theseus is built on [Odysseus](https://github.com/odysseus-dev/odysseus) and its contributors. Upstream credits and third-party notices are in [ACKNOWLEDGMENTS.md](ACKNOWLEDGMENTS.md), [THIRD_PARTY_PROVENANCE.json](THIRD_PARTY_PROVENANCE.json) and [licenses/](licenses/).

AGPL-3.0-or-later. See [LICENSE](LICENSE).

# Frontend responsibility audit: work the UI does that should live elsewhere

Read-only investigation of `lodactio/odysseus-theseus` (`dev` at `a4b9289`), 2026-12-16. No code was changed.
Method: five parallel reviews (chat pipeline; email/calendar/tasks/notes/memory; cookbook/models/admin/settings/skills; documents/gallery/image editor; cross-cutting polling, storage, auth and startup). The top items were then spot-checked by hand (marked ✔).

Effort: S = hours, M = a day or two, L = multi-day. Risk = chance of changing observable behaviour while moving it.
Per AGENTS.md, every item below is a backend or contract move. None needs a frontend redesign; the UI keeps rendering what it renders today.

---

## Tier 1: security and correctness gaps (do first)

### 1. Privileges that only the UI enforces ✔ (S, low)
`static/app.js:1376-1406` and `static/js/init.js:77-101` hide controls based on `/api/auth/status` privileges, and `init.js` claims "the backend enforces these independently". That is only partly true.
- `routes/skills_routes.py`: 22 routes and only 3 `require_admin` checks. There is no `can_manage_memory` check anywhere, yet the admin UI labels that privilege "Memory & skills" and uses it to hide the Skills rail button. Add, import-from-url, invoke, test and audit-all are open to any signed-in user.
- `routes/document/document_routes.py`: `can_use_documents` guards 5 routes (create and imports). PUT/PATCH/DELETE, `POST /api/documents/ai-tidy` (an LLM call that deletes documents) and `ai-fill-annotations` (a vision LLM call) have no check.
- `routes/memory/memory_routes.py`: only `/add` and `/import` are gated. `/extract`, `/audit`, pin, PUT and DELETE are not.
- `can_use_research`: only `/api/research/start` is gated; `/spinoff` was not checked.

**Fix:** add `require_privilege` to the mutating and LLM-calling routes.

### 2. Incoming email HTML is cleaned only in the browser ✔ (M, med)
`GET /api/email/read` returns raw `body_html` (`routes/email/email_routes.py:3964`), and `parse_thread` turns are not cleaned either. Only `static/js/emailLibrary/utils.js` `_sanitizeHtml` (used in `bodyRender.js`) strips scripts, event handlers and tracking pixels. The backend's allowlist sanitizer `_sanitize_email_html` (`:1717`) is applied only to outgoing mail. CSP reduces the risk in the browser, but MCP, exports and any future client get unsafe HTML.

**Fix:** sanitize on read (and in `parse_thread`), and keep the client pass as a second layer. The server pass must preserve the markup the reader relies on (highlights, `<mark>`).

### 3. Repeating note reminders only move forward while a browser tab is open ✔ (M, med)
`static/js/features/notes/application/reminders.js:27-73` polls every 30 s, fires reminders, and advances repeating `due_date`s with `_advanceRecurring` (`features/notes/domain/recurrence.js:114-269`). The fired set is kept per browser in localStorage. The server scanner `src/builtin_actions.py:2342 action_ping_notes` fires reminders but never reads `repeat`: no Python code advances recurrence. With no tab open, a repeating reminder fires once and stops. With two tabs or devices open, each advances it separately. Also, `_toLocalDatetimeStr` writes a time with no zone, which the server reads as server-local.

**Fix:** port the recurrence rules to the scanner with shared test vectors (the repo already does this for the notes reminder text); the client only displays.

**Also:** `static/js/calendar/reminders.js:57-114` (`startReminderPoll`) is dead code. It is never called, so delete it rather than move it.

### 4. Task schedule times are converted to UTC in the browser using today's offset (M, med)
`static/js/tasks.js:394-401` `_localTimeToUtc`, used at `:1851` and `:2998`. The stored time drifts by an hour across a daylight-saving change, and `scheduled_day` is a local weekday paired with a UTC time, so tasks near midnight run on the wrong day. `src/task_scheduler.compute_next_run` already accepts `tz_name`.

**Fix:** the routes accept the browser's IANA zone and store local wall-clock time. Existing UTC-stored tasks need a migration. A related item (unverified): UI-created calendar events are sent with a fixed offset and get no `tzid`, so repeating events probably shift across daylight-saving changes too.

### 5. Format crop rules disagree between JS and Python ✔ (S, low)
"instagram" means 1:1 in `static/js/editor/nl-edit.js:416` but 4:5 (1080×1350) in `routes/editor_agent_routes.py:373`. The client guard (`editor-agent.js:255`) re-crops the server's plans.

**Fix:** pick the intended ratio and keep only the server rule.

### 6. Notifications are cleared when read, so multiple tabs race for them (part of item 9)
`GET /api/tasks/notifications` (`task_routes.py:594`) returns and clears. With several tabs or devices, whichever polls first takes everything, and the others never show them.

---

## Tier 2: agent and business logic living in JS (biggest architectural value)

These matter most for the Theseus goal: anything decided in the browser is invisible to agents, harnesses, the companion and the CLI.

### 7. The serve command line for local models is built in the browser (L, high)
`static/js/cookbook.js:460-900` (`_detectBackend`, `_detectToolParser`, `_buildServeCmd` for vLLM, SGLang, llama.cpp and Ollama, env and venv prefixes, CUDA/HIP vars) plus `cookbook-hwfit.js:1625` (hardcoded minimum versions). The server then patches the string per model (`routes/cookbook_routes.py:1660-1665`), so per-model knowledge is split across both layers. The agent launch tool can only replay a `cmd` that a browser saved earlier (`src/builtin_actions.py:3480-3523`).

**Fix:** a `services/cookbook/launch_spec.py` that turns structured fields into the command; `/api/model/serve` accepts those fields and keeps `cmd` for compatibility.

### 8. Chat-vs-agent mode is decided twice, and the client's decision suppresses a server rule (S-M, med)
`static/js/chat.js:2916-2945` runs its own intent regexes, and "an open document means agent mode" exists only here. Because the client sends `mode=agent`, the server's own escalation (`routes/chat_routes.py:2711-2754`, `classify_tool_intent`) never marks the turn `auto_escalated`. That means the light-escalation rule that withholds bash, python and file tools (around `:3658`) never applies, and the mode pill is wrong for those turns.

**Fix:** the client sends intent signals (an open document, a pending plan), and the server decides the mode.

### 9. Image-editor agent policies run in the browser after the server agent returns (L, med)
`static/js/editor/editor-agent.js:163-330` classifies the prompt with regexes, then blocks autoTone, forces crops, replaces blur with `retouch.skin`, adds teeth and text steps, strengthens "imperceptible" edits and undoes steps that clipped highlights. The server has `src/editor_style_guide.py enforce_guards` for the same kind of rule. In addition, `nl-edit.js:16-197` holds a second planner prompt and op catalog that have drifted from `routes/editor_agent_routes.py:39-64`, plus a fallback path through `/api/chat` with a prompt built in JS.

**Fix:** keep the guards and the catalog on the server; pixel measurement stays a bridge op. Headless and harness callers of the bridge then behave the same as the popup.

### 10. Group chat is orchestrated entirely in the browser (L, med)
`static/js/group.js:595-860` creates hidden `[GRP]` sessions, writes the group system prompt, shuffles turn order, copies each reply into every other participant's session (N×(N−1) POSTs per round, possibly including `<think>` text), and keeps group state in localStorage. Closing the tab mid-round leaves sessions half-synced.

**Fix:** a group service with a streaming `POST /api/group/{id}/turn`.

### 11. Plan mode: the plan is extracted in the browser and stored under one key shared by every session (M, low-med)
`static/js/chat.js:1790-1945` parses the plan from model output and stores it in `odysseus-active-plan`, which is not per session, so a plan from session A can be executed in session B. Queued agent messages (`odysseus-queued-agent-requests-v1`) are also localStorage-only.

**Fix:** store the plan as assistant-message metadata with an approve-by-id endpoint, and keep a pending-input queue on `agent_runs`.

### 12. Thinking and reasoning parsing is duplicated and disagrees (L, high)
JS: `markdown.js:666-830`, `chat.js:4427-4470`. Python: `src/text_helpers.normalize_thinking_markup`, `routes/chat_helpers.py:1458-1635`. JS treats "let me…", "we need", "i'll" as reasoning prefixes and Python does not, so a reply starting "Let me check…" shows as thinking live but is saved and replayed as content.

**Fix:** emit reasoning on a separate channel from `src/llm_core.py` for every model, and keep the JS repair code only for old history. High risk; it needs model-specific fixtures.

### 13. Skill approval and duplicate detection are computed in the client and have drifted (S-M, low)
`static/js/skillsMetrics.js:1-100` and `skills.js:330-410`. `services/skills/publication.py:30-90` says it mirrors the UI but includes `procedure` in its similarity tokens and the JS does not, so the UI can show a different "keeper" than auto-publish enforces.

**Fix:** `GET /api/skills` returns `approved`, `proven`, `duplicate_group` and `keep`.

### 14. Steps after sending an email are fired by the client (S-M, low)
`static/js/document/ui/email/sendWorkflow.js:520-555` adds contacts (one POST each), marks the source answered (already done server-side in `_deliver`, so redundant) and deletes the compose document. Scheduled sends never add contacts.

**Fix:** do all of it in `_deliver`.

### 15. The auto-reply calendar event is synced by the client (S-M, low)
`static/js/emailLibrary/settingsPage.js:120-235` keeps the event UID in localStorage and scans years of events for a marker when it is missing. Enabling auto-reply from an agent or another device never touches the calendar. The same applies to calendar custom-time reminders (`calendar.js:666-713`), which duplicate `calendar_routes.py:762` and are linked to their event by title.

---

## Tier 3: duplicated tables and computations (drift already visible)

| # | What | JS | Python | Effort |
|---|---|---|---|---|
| 16 | Pricing table, model-key matcher and session cost total (the cost total is also kept in localStorage) | `chatRenderer.js:938+, 1253-1440`, `model/matchKey.js` | `src/model_pricing.py` ("keep in sync"), `sessions.total_cost_usd`, `metrics.cost_usd` | M, low |
| 17 | Provider catalog: at least 5 copies, all different | `slashCommands.js:42-61`, `providers.js:110-165`, `index.html` provider select | `webhook_routes.py:188`, `model_routes.py:410`, `llm_core.py:1433`, `agent_loop.py:8302` | M, low |
| 18 | Endpoint registration after serve: port fallback 8000 in JS vs 8080/11434 in Python; the `supports_tools` guess is JS-only | `cookbookRunning.js:3670-3730, 4360-4410` | `routes/cookbook/endpoint_registration.py:97` | M, med |
| 19 | Serve-error diagnosis rules: 53 in JS, a smaller set in Python, and agents only see the Python set | `cookbook-diagnosis.js` | `cookbook_helpers.py:2068` | M, med |
| 20 | Ollama hardware-fit thresholds | `cookbook-hwfit.js:633-700` | `services/hwfit/fit.py:334` | S, low |
| 21 | Email document format (headers, `---`, body) | `document/domain/emailMessage.js` | `agent_tools/document_tools.py:199-300` | M, med |
| 22 | PDF form markdown: written in JS, parsed in Python | `document/ui/pdf/persistence.js:201-266` | `src/pdf_form_doc.py` | M, med |
| 23 | Email quote, thread and signature parsing fallback | `emailLibrary/bodyRender.js`, `signatureFold.js` | `src/email_thread_parser.py` | L, med |
| 24 | Generative expand pipeline | `editor/control-commands.js:908` | `/api/image/outpaint` | M, med (?) |
| 25 | Language → file extension map (3 copies, they differ), language sniffing | `exportDocx.js:12`, `documentLibrary.js:1556`, `documentKinds.js` | `document_routes.py:~800`, `document_tools.py:157` | S, low |
| 26 | Upload size caps hardcoded; the server's are configurable via env | `chat.js:51-52` | `src/upload_limits.py` | S, low |
| 27 | API token scopes and privilege labels | `settings/apiTokens.js:11-26`, `admin.js:62` | `api_token_routes.py:131`, `core/auth.py:69` | S, low |
| 28 | Secret-detection regexes | `censor.js:17-40` | `core/log_safety.py` | S, low |

---

## Tier 4: polling, fan-out and startup (performance and multi-tab correctness)

### 29. There is no per-user push channel (L, med)
Server-sent events exist only per job. One per-user SSE stream would replace most of the steady polls and fix the notification race (item 6).

| Poll | Interval |
|---|---|
| `backgroundToolJobs.js:124` `/api/research/chat-jobs/{sid}` (always on) | 3 s |
| `tasks.js:3410` `/api/tasks/notifications` | 30 s |
| `emailInbox.js:303` unread + urgency (2 requests) | 60 s |
| `research/jobs.js:82` `/api/research/active` | 60 s |
| `chat.js:7994`, `sessions.js:3015` `/api/research/status/{sid}`, one per session (`/api/research/active` already returns them all) | 5 s |
| `cookbookRunning.js:4120` state + probe-local, with leader election across tabs | 10 s |
| `cookbook.js:3788` / `cookbookServe.js:2201` | 5 s / 4 s |
| `features/notes/index.js:275` | 20 s |

### 30. Cookbook tasks and presets are a localStorage blob synced as a whole (L, high)
`cookbookRunning.js:787-914, 1360-1480`. `POST /api/cookbook/state` needs anti-wipe and race guards because stale tabs overwrite server state.

**Fix:** server-owned records with per-item endpoints.

### 31. Bulk actions loop one request per item (S-M, low)
- Session delete in `slashCommands.js:1033` ignores the existing `/api/sessions/bulk-delete`, and with `-rf` it bypasses the server's starred-session protection.
- Memory delete and save-all (`memory.js:589, 1509`), document delete, archive and export (`documentLibrary.js:1463-1566`), gallery tag, favorite and delete (`gallery.js:3069-3145`; tagging is a read-modify-write that can lose concurrent edits), skills bulk publish (`skills.js:2045`), unsubscribe execute, per-account unread-state, and per-recipient contact add.
- Gallery "AI Tag All" (`gallery.js:2731`) runs one request per image from the browser and stops when the tab closes. It should be a server background job.

### 32. Startup makes about 15-20 separate requests (M, low)
`/api/auth/status` is fetched up to 4 times, and `/api/auth/features` and `/api/models` twice each. `static/login.html:541-549` already prefetches three of them into sessionStorage, which is a bootstrap endpoint in all but name. A `GET /api/bootstrap` would save about 8 round trips.

---

## Tier 5: per-browser state that is really per-user (product call)

`init.js:63-76` wipes all localStorage when a different user signs in, which confirms user data is being kept per browser. Keys worth moving to `/api/prefs` or onto rows:
- Which character a session uses: `odysseus-char-sessions` (`presets.js:443`). This changes server behaviour, so it is the most important key here; it belongs on the session row.
- Compare votes and scoreboard: `/api/compare/record` drops `mode` and `costs`, and the scoreboard reads localStorage only.
- Unsubscribe handled and ignored senders, the email last-seen UID, and email AI-reply drafts.
- Model favorites, recents and usage; image-model picks (which split from `/api/prefs` `image_model`); research settings; folder order and completed-session flags.
Layout keys (widths, collapsed sections, hints) are fine where they are.

---

## Checked and fine where they are
Admin and settings visibility (writes are authorized server-side); `foregroundFallbackSettings.js` (server enforces the same cap); `sessionTemperature.js`; `chatModelProvenance.js`; `streamingSegmenter.js`; `documentStats.js` / `documentOutline.js` / `markdownVisualCodec.js` (live editing); `codeRunner.js` (sandboxed); image pixel operations and workers; `draft-persistence.js`; repeating calendar events (already expanded server-side); notes reminder text (JS/Python tied by shared test vectors); `_parseTimeSpec` in slash commands (needs the browser's zone); theme (already synced via prefs).

## Suggested order
1. Item 1 (privilege checks): small, closes real gaps.
2. Items 3, 4, 5 and 6: correctness bugs users can hit today.
3. Item 2: email sanitizing on read.
4. Items 8, 13, 14, 16 and 31: cheap moves that remove drift.
5. Items 7, 9, 10, 11 and 29: larger architectural moves that line up with the harness/agent goal. Each deserves its own plan.

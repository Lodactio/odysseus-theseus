# Built-in apps: what to take from mature open source (synthesis)

- **Date:** 2026-12-19.
- **Theseus base commit:** `ed0bce8`.
- **Status:** research only. Proposals need an entry in [decisions/](../decisions/) before implementation.
- **Scope:** the default shipped apps: email, documents, notes, calendar and contacts, tasks and scheduled assistant runs. The gallery and image editor are out of scope here because [the archived upstream photo-editor roadmap](../../archive/upstream/plans/photo-editor-professional-roadmap.md) already covers them.

## Companion documents

| Document | References studied |
| --- | --- |
| [Email](2026-12-19-oss-email.md) | Python `email` (policy.default), IMAPClient, Roundcube, Mailspring-Sync, notmuch, talon, Inbox Zero |
| [Documents editor](2026-12-19-oss-documents.md) | CodeMirror 6 (search, merge), ProseMirror (markdown, changeset), Tiptap core, Milkdown, prosemirror-suggest-changes, jsdiff, Papa Parse, mammoth |
| [Notes](2026-12-19-oss-notes.md) | Joplin, TriliumNext, SilverBullet, Memos, node-diff3, SQLite FTS5 |
| [Calendar and contacts](2026-12-19-oss-calendar-contacts.md) | recurring-ical-events, icalendar, python-caldav, vdirsyncer, khard, Nextcloud calendar-js, Thunderbird calendar |
| [Tasks and scheduled runs](2026-12-19-oss-tasks.md) | APScheduler, Procrastinate, Dagu, Taskwarrior, Vikunja, Super Productivity |

## Licensing in one paragraph

Theseus is AGPL-3.0, so code can come from MIT, BSD, Apache-2.0, MPL-2.0 (file level), LGPL, GPL-3.0 and AGPL-3.0 sources, with attribution in [ACKNOWLEDGMENTS.md](../../../ACKNOWLEDGMENTS.md) and [THIRD_PARTY_PROVENANCE.json](../../../THIRD_PARTY_PROVENANCE.json). Three carve-outs inside otherwise portable projects must never be copied: Inbox Zero `apps/web/ee/`, Joplin `packages/server/`, and Tiptap's paid Pro extensions (track changes, comments, AI toolkit client, DOCX). Most references are in another language (PHP, Go, C++, Rust, TypeScript), so in practice the "mature implementation" we take is usually a **Python or JS library we adopt as a dependency** (stdlib `email`, IMAPClient, recurring-ical-events, `dateutil.rrule`, jsdiff, node-diff3, DOMPurify), plus algorithms ported by hand.

## What the research found overall

The apps are uneven rather than uniformly weak. Some parts are good and should be kept: the notes write path (compare-and-swap writes, revision tokens, agent edit scope, sharing) and the documents Markdown source-fidelity layer (it rewrites only the blocks that changed, which Milkdown and Tiptap do not). The weak parts cluster into five themes that cut across apps.

1. **Time zones are lost.** Calendar events created from the UI, agent or email invites are stored without a TZID. Scheduled tasks are converted to UTC once in the browser, so they drift an hour at each DST change and weekly tasks can fire on the wrong weekday. Note reminders are naive local strings read in the *server's* time zone (UTC in Docker). Repeating reminders only advance in an open browser tab. One fix pattern serves all three: store the IANA zone with wall-clock time, and expand recurrence on the server with `dateutil.rrule` / `recurring-ical-events`.
2. **Writes clobber other writes.** Document saves have no base-version check and version numbers are `count + 1` with no unique index; autosave overwrites explicit checkpoints. CalDAV and CardDAV write-back rebuild items from a handful of fields and overwrite the server copy without `If-Match`, wiping attendees, alarms, overrides, photos and notes. Editing one recurring occurrence rewrites the whole series. Scheduled runs have no atomic claim. The pattern from vdirsyncer, prosemirror-collab, APScheduler and Procrastinate is the same: keep the raw item and its ETag or version, edit in place, write conditionally, and use a unique key to make double writes impossible.
3. **Hand-rolled protocol and format code where a mature library exists.** MIME building and parsing (non-ASCII `To:` headers are broken), IMAP search (non-ASCII queries fail), HTML mail sanitizing (CSS `background-image` and `background=` tracking pixels load on open), iCalendar recurrence (EXDATE and RECURRENCE-ID handling), diffs, find/replace, CSV, DOCX export. Each has a drop-in replacement.
4. **Hardcoded model and hardware limits** that break the project rule: email `body[:12000]`, `[:4000]` and `_LLM_MAX_TOKENS = 8192`, calendar `_EVENT_PARSE_MAX_TOKENS = 512`, LibreOffice `_CONVERSION_TIMEOUT_SECONDS = 120`, `_SCHEDULED_RESEARCH_MAX_ROUNDS`, note version limits. These should feed the Magic Begone inventory.
5. **Duplication.** `mcp_servers/email_server.py` (4,808 lines) repeats the IMAP connection, header decoding and text extraction, so every mail fix has to be made twice. Seeding defaults on `GET /api/tasks` and per-call full note scans are similar copy-paste costs.

## Bugs found (from reading code; not yet reproduced by tests)

Spot-checked by hand in this synthesis: the notes tag filter, the scheduler `_last_run_model`, the calendar UID primary key, the document coalescing path and the email sanitizer lists. The rest are as reported in the companion documents.

| App | Bug | Where |
| --- | --- | --- |
| Email | Remote images load on open through CSS `background-image` and `background=` attributes (privacy leak) | `static/js/emailLibrary/utils.js:191-230`, CSP `core/middleware.py:150` |
| Email | Non-ASCII display names produce a broken `To:`/`Cc:` header | send route; see email doc item 1 |
| Email | Non-ASCII IMAP search fails | `imaplib` ASCII commands; email doc item 4 |
| Email | No `UIDVALIDITY` check, so a renumbered folder shows wrong subjects from cache | `routes/email/email_helpers.py` index |
| Documents | Autosave within 60 s overwrites an explicit "Save version" or "Restored from vN" snapshot | `routes/document/document_routes.py:898-913` |
| Documents | No base-version check on save; duplicate version numbers possible | five writers; documents doc item 3 |
| Documents | Find/replace offsets wrong when lowercasing changes length | `frontend/src/features/documents/ui/findReplace.js:109`, `:233` |
| Documents | Markdown DOCX export keeps only headings, bold and italic | `ui/exportDocx.js` |
| Notes | Tag filter compares the whole space-separated label, so "work urgent" never matches "work" (API, agent tool, CLI) | `routes/note/note_routes.py:1040`, `:1050`; `src/tools/notes.py:378-380` |
| Notes | Legacy null-owner notes are included in every account's reminder scan | `src/builtin_actions.py:2496` |
| Notes / Tasks | Reminders fire at the server's local time and repeats only advance in an open tab | `src/builtin_actions.py:2468-2481`; `frontend/src/features/notes/application/reminders.js:27-68` |
| Calendar | Dragging, resizing or editing one occurrence rewrites the series | `routes/calendar_routes.py:1546-1607` |
| Calendar | CalDAV write-back rebuilds the event from about nine fields and saves over the server copy | `src/caldav_writeback.py:176` |
| Calendar | Pull collapses all components with one UID into one row, losing overrides | `src/caldav_sync.py:499-588` |
| Calendar | Event UID is the global primary key; two users on one shared calendar collide | `core/database.py:2666` |
| Contacts | CardDAV edit rebuilds the vCard from five fields, losing photo, org, birthday, notes | `routes/contacts/contacts_routes.py:833` |
| Contacts | Contacts routes are admin-only, so non-admins get no compose autocomplete | `routes/contacts/contacts_routes.py` |
| Tasks | `_last_run_model` is scheduler-wide, so a concurrent action run can record the wrong model | `src/task_scheduler.py:1077`, `:1120-1123` |
| Tasks | Schedules drift at DST; weekly local-time tasks can fire on the wrong UTC weekday | `static/js/tasks.js:394-401` |
| Tasks | Outbound webhooks are not owner-scoped, so admin hooks get every user's chat text; signatures are replayable | `routes/webhook/` |

## Proposed order of work

Ordered by value for effort, grouped so each batch is one reviewable PR. Nothing below changes the frontend layout except where marked.

**Batch 1: correctness fixes, all small, own code.** Notes tag filter; document checkpoint coalescing; scheduler `_last_run_model`; find/replace offset mapping (port CodeMirror `SearchCursor`, MIT); email reader remote-content blocking with the already-vendored DOMPurify plus Roundcube's image-attribute list; `UIDVALIDITY` invalidation; null-owner reminder scope; webhook owner scoping; stop seeding on GET.

**Batch 2: time zones everywhere.** Store TZID on calendar events and scheduled tasks; note reminders in the owner's zone, advanced on the server with `dateutil.rrule`, delivery receipts in a table, catch-up window as a setting.

**Batch 3: stop clobbering.** Document `base_version` with 409 plus a unique version index; CalDAV and CardDAV non-destructive write-back with ETag and `If-Match` (vdirsyncer model, `vobject` for cards); occurrence-scoped calendar edits (minimum: edits apply to one occurrence via RECURRENCE-ID; the scope dialog **needs owner sign-off**); scheduler `scheduled_for` with a unique claim, misfire grace and a `missed` state (APScheduler, Procrastinate); three-way merge on note 409 (`node-diff3`).

**Batch 4: replace hand-rolled formats with libraries.** Stdlib `EmailMessage` for all MIME; non-ASCII IMAP search; `recurring-ical-events` for expansion and `icalendar` for export; jsdiff for document diffs; Papa Parse for CSV; Markdown DOCX export through the existing HTML walker; python-mammoth for DOCX import; pin `caldav` below 4.0 and move off `date_search`.

**Batch 5: limits rule.** Turn every hardcoded limit listed above into a setting or a model-derived budget, and add an LLM input sanitizer for mail (Inbox Zero's hidden-content stripper, AGPL root, portable).

**Batch 6: bigger moves.** IMAPClient as the single IMAP layer shared with the MCP server, then CONDSTORE incremental sync and BODYSTRUCTURE part fetches; FTS5 note search; note trash; task retries with backoff; one-call email triage; mail thread grouping (backend first).

**Needs owner sign-off before any work** (UI changes): CodeMirror 6 for document and note source modes; ProseMirror/Tiptap-core rich editor; threaded mail list; note links and backlinks; trash views; RRULE schedule form and task priority/urgency; find/replace option toggles; recurring-edit scope dialog.

## Settings this work would add

Every batch introduces settings rather than constants, per the project rule: catch-up window for reminders, misfire grace and coalescing for scheduled runs, retry count and backoff, run and version retention, trash retention, document-conversion timeouts, diff time budget, mail LLM input budget, and the IMAP IDLE and sync intervals. Each needs an entry in [CONFIGURATION.md](../CONFIGURATION.md) when implemented.

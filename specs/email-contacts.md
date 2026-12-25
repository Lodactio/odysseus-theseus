# Email And Contacts

Last updated: dev@a3d3b7e | 2026-12-19

## Scope

This spec covers mail and contacts in:

- app wiring in `app.py`;
- `core.database.EmailAccount` and `core.database.EmailReplyReminder`;
- canonical `routes/email/email_routes.py`, `routes/email/email_helpers.py`,
  `routes/email/email_pollers.py`, and `routes/email/email_reminder_routes.py`,
  plus shims at the old flat paths;
- shared IMAP layer in `src/email_imap.py` and `src/email_imap_search.py`;
- email threading in `src/email_thread_parser.py`;
- the mail interface in `src/mail/interface.py`, its data in `src/mail/contract.py`, and the mail server behind it in `src/mail/server/`;
- email MCP tools in `mcp_servers/email_server.py`;
- canonical contact/CardDAV routes in `routes/contacts/contacts_routes.py`,
  with `routes/contacts_routes.py` as a compatibility shim;
- Codex email bridge in `routes/codex_routes.py`;
- document signed-reply flows in canonical `routes/document/document_routes.py` and document `source_email_*` fields;
- reminder/task delivery in `src/reminders/delivery.py` (re-exported by `routes/note/note_routes.py`), `src/email_reply_reminders.py`, and `src/task_scheduler.py`;
- email/contact agent surfaces in `src/tool_implementations.py`, `src/tool_schemas.py`, `src/tool_index.py`, and `src/agent_loop.py`;
- CLI wrappers `scripts/odysseus-mail` and `scripts/odysseus-contacts`;
- frontend modules `static/js/emailInbox.js`, `static/js/emailLibrary.js`, `static/js/emailLibrary/*`, `static/js/emailShared.js`, `static/js/chatStream.js`, `static/js/document.js`, and `static/js/settings.js`;
- tests under `tests/test_email_*`, `tests/test_contacts_*`, `tests/test_mail_cli_*`, `tests/test_mcp_email_*`, `tests/test_schedule_email_*`, `tests/test_shared_reminders.py`, email/contact JS tests, and email security regressions.

## Current Call Sites Include

- browser email inbox/library, compose, schedule, account, and attachment actions;
- document-editor compose, recipient autocomplete, compose uploads, and signed-reply handoff;
- Codex email read/draft/send routes using API-token scopes;
- shared reminder delivery (`src/reminders/delivery.py`), message-owned email reply reminders (`GET`/`POST /api/email/reminders`, `DELETE /api/email/reminders/{id}`, `POST /api/email/task-from-message`), and task-output email delivery;
- built-in email summary/reply/calendar/urgency actions;
- scheduled email pollers and CLI one-shot pollers;
- MCP email tools;
- contact manager settings, compose contact autocomplete, agent contact tools, and contacts CLI.

## Email Accounts And Transport

`EmailAccount` rows own IMAP/SMTP configuration. Password fields are string columns containing encrypted ciphertext written with `src.secret_storage`; startup migrations handle legacy plaintext rows. Google OAuth account rows also carry `oauth_provider`, encrypted access/refresh tokens, token expiry, and an optional outbound `display_name`. Do not return decrypted credentials or OAuth tokens, or write them to logs.

Exactly one default account per owner is enforced as a serialized database transition. Startup normalizes legacy duplicate defaults and installs a unique per-owner default constraint/index; first create, delete/promotion, set-default, demo teardown, and owner rename lock the relevant owner rows and commit atomically. Multi-owner rename acquires locks in canonical order so stale concurrent writers fail closed.

The app, agent tools, scheduled tasks, API tokens and the command line reach mail through one interface, and only it reaches the mail server:

- `src/mail/contract.py`: plain data only. Permissions (`mail.read`, `mail.draft`, `mail.send`, `mail.change`, `mail.approve`, `mail.manage_accounts`), the callers built from them, error names and answers. An app user holds every permission, a token what its email scopes allow, an agent what the one tool call needs, a task everything except approving and managing accounts. No agent caller ever holds `mail.approve`;
- `src/mail/interface.py`: the only module callers import besides the contract. Every function takes the caller first, checks its permission, and raises `ExecutionError` with a shared name;
- `src/mail/server/accounts.py`: the one account lookup, account changes, and the check of who may use an account. A named account that is missing, disabled or somebody else's is refused, never replaced by the default;
- `src/mail/server/google.py`: Google OAuth2 state signing/verification, sign-in and token refresh;
- `src/mail/server/connections.py` and `slots.py`: opening connections, keeping them for reuse, connection tests, SMTP security modes (`ssl`, `starttls`, `none`), and the limit on work per mailbox;
- `src/mail/server/lists.py`: lists, folder synchronization and search; `index.py`: the saved rows and conversations; `recent.py`: lists fetched a moment ago;
- `src/mail/server/messages.py`: opening messages, and saving attachments, inline images and whole messages as files; `opened.py`: messages that were opened a while ago;
- `src/mail/server/changes.py`: flagging, moving and deleting messages;
- `src/mail/server/outbox.py`: the `scheduled_emails` table, which every message is written to before delivery;
- `src/mail/server/sending.py`: building a message, delivering it, and the Sent copy, answered mark and draft removal that belong to it;
- `src/mail/server/contacts.py`: finding a person's address in recent mail;
- `src/mail/server/unsubscribe.py`: finding newsletters and how to leave them; `blocked.py`: the blocked senders of each user, in `data/email_blocked_senders.json`;
- `src/mail/server/stand_in.py`: the test mailbox (see MCP Email);
- `src/mail/server/folders.py`: which folder is Trash, Archive, Sent, Junk or Drafts;
- `src/mail/server/user_data.py`: moving or deleting a user's mail data when the user is renamed or removed.

Nothing outside `src/mail/server/` opens a mail connection or reads the account, index and outbox tables. The strict rule `mail_direct_access` in `scripts/check_rules.py` refuses a new use. The AI features keep their own tables (summaries, reply drafts, tags, translations, signatures).

Only a person changes accounts, tests a connection, connects Google or sets away replies. These decide where mail goes and what is sent without approval, so a request with the agent's internal credential is refused with 403, whatever address it uses.

`routes.email.email_helpers` owns (flat imports remain compatibility aliases):

- who may use a mail route, and the interface caller for a request (`mail_caller`);
- email pre-retrieval context for AI reply drafting;
- scheduled email, summary, reply, tag, calendar extraction, urgency, and signature-boundary side databases.

Email config falls back to legacy `data/settings.json`, then environment variables, only when sign-in is off, no user is named and no account is configured. A signed-in user never receives those shared credentials. Account discovery owner-scopes the default/first-enabled fallback and can still match legacy account rows by IMAP username or from-address.

Email owner semantics are route-local and compatibility-sensitive:

- `routes.email_helpers._require_auth()` returns `""` in `AUTH_ENABLED=false` mode, rejects configured auth with no user, and only tolerates first-run anonymous loopback fallback.
- Empty owner is treated as single-user compatibility: account-ownership assertions no-op, default/first-enabled account fallback can be global, and email cache clauses include `owner = '' OR owner IS NULL`.
- Non-empty owners scope account/config/cache queries. Legacy ownerless account
  rows are visible to an authenticated owner only when the row's IMAP username or from-address matches that owner, so old unowned rows do not become global cross-user accounts in configured multi-user deployments.

`routes.email.email_routes` owns the HTTP mail surface:

- account CRUD, test, default, and masked config reads;
- Google OAuth authorize/callback for Workspace and .edu Gmail-style accounts;
- list, search, read, folders, and contacts;
- folder role resolution and UID fetch/search helpers used by the route surface;
- owner-scoped route caches and IMAP pool behavior;
- attachments, bulk attachment ZIP downloads, and attachment-to-document flows;
- compose upload, draft/send, `wait_for_delivery`, Sent append, and source `\Answered` marking;
- schedule/list/delete scheduled emails;
- pending agent-draft approval/cancel flows;
- mark read/unread/answered, spam flags, move, archive, and delete, all through the mail interface.

Google OAuth behavior is account-owned:

- `/api/email/oauth/google/authorize` requires an authenticated owner, checks account ownership, HMAC-signs state with account id, owner, and nonce, and redirects to Google with mail/userinfo scopes;
- `/api/email/oauth/google/callback` verifies signed state before token exchange, re-checks the target account owner before writing tokens, stores access/refresh tokens encrypted, stores token expiry as a timestamp, and redirects with generic success/error codes rather than raw provider errors;
- token refresh uses `GOOGLE_OAUTH_CLIENT_ID` and `GOOGLE_OAUTH_CLIENT_SECRET`, stores refreshed access tokens encrypted, and logs only generic/account-id context on failures. Connections of one account that find its token expired at the same time cause one refresh, and a refresh never overwrites an account that was connected again meanwhile;
- SMTP and IMAP use XOAUTH2 when `oauth_provider == "google"`; OAuth accounts are send-capable without an SMTP password when host and user are configured;
- outbound mail formats the `From` header with `display_name` when present.
- authorize/callback redirect URIs derive their scheme and host from the mounted request unless `GOOGLE_OAUTH_REDIRECT_URI` explicitly pins a value; the browser preserves the selected SMTP security mode during connect and reopens Settings after the callback.

Fetches of whole messages use IMAP `BODY.PEEK[]` rather than bare `RFC822`, so iCloud-style servers return the full body without marking messages seen. Poller UID handling must tolerate both bytes and string UIDs. Built-in signature-learning and daily-brief actions also use UID SEARCH/FETCH rather than sequence-number commands.

IMAP helpers quote mailbox names, read replies through one buffer shared by `read` and `readline` with a 50 MB line limit per connection (independent of how each Python version's `imaplib` buffers), close sockets after connect/login failures, and preserve Gmail FETCH attributes that follow header literals so unread flag state is not lost. Browser list routes offload blocking IMAP work from async handlers; browser search runs on the mail threads, rejects CRLF query input, tokenizes quoted phrases/terms, searches FROM/TO/CC/SUBJECT/TEXT and attachment names, can search Gmail All Mail when an INBOX query should include archived or labelled messages, and supports `scope=folder` when callers intentionally want the selected folder only. Saved rows are returned, labeled, when IMAP returns empty or fails.

A refused or broken list fetch or search returns `error` and is not cached. The sender filter accepts non-ASCII text and combines with every list filter, including tags. A message that was sent is added to an already indexed Sent folder. Browser and MCP moves treat a destination as Trash, Junk or Archive only when its whole name is a conventional one, optionally under a provider prefix; a move to any other missing folder is refused.

The MCP email server signs in to Google-connected accounts with their OAuth token for IMAP and SMTP, refreshed by the mail server. If no valid token can be obtained it asks for the account to be reconnected. Its live search covers INBOX and the account's own sent, archive and All Mail folders, requires every word or quoted phrase, and lists a message once. Without a named account it searches all of the user's accounts. The mail server is always asked; saved rows are used only when it fails or finds nothing.

## Runtime And Pollers

Outgoing mail lives in `data/scheduled_emails.db` and is owner-scoped. Scheduled send times are stored as UTC without a zone.

`routes.email.email_pollers` runs the scheduled-send poller, which calls `deliver_due()` of the mail interface, and owns the single-shot/task/CLI automation passes. Only the scheduled-send poller starts in-process by default when `ODYSSEUS_INPROCESS_POLLERS` allows it; Docker forwards that gate. Background email automation can also consult the foreground activity gate so auto actions do not compete with active browser/model work. Native cron/systemd can drive one-shot pollers through `scripts/odysseus-mail`.

Manual and scheduled summaries use the shared LLM adapter and owner-scoped cache instead of constructing provider calls locally. Scheduled summaries use background fallback policy and yield to foreground work; provider exception text is shaped before it can reach the browser.

Urgency delivery publishes through a serialized atomic checkpoint transaction. Generation and membership fences prevent stale scans from overwriting newer state; authoritative scans retire deleted/disabled accounts, partial failures preserve the prior checkpoint, concurrent account-scoped actions merge disjoint facts, and cancellation rolls back without publishing.

Transport degraded behavior:

- IMAP timeouts are clamped by configuration;
- providers can use implicit SSL, STARTTLS, or plain connections;
- poisoned IMAP sockets are reconnected around known provider failures;
- SMTP-capable account fallback is used where supported;
- routes, background jobs, the agent's tools and the CLI share one implementation of connecting, reading and sending.

## Caching And Staleness

Email lists use the shared recent lists of the mail server (see Mailbox State And Delivery Boundaries). Opened messages are kept in memory for 30 minutes and in the mail database until their folder is renumbered; warm prefetch is capped. The frontend email library has bounded in-memory and local caches, cache-buster refreshes, scheduled/search cache exclusions and stale rows on refresh failure. A cached early return is not a universal stale-while-revalidate guarantee.

Opening an unread message is one authoritative backend IMAP operation. The read route fetches/parses the message and applies `\Seen` over the same connection; cached bodies still await one UID STORE, read-only mailboxes serve content without claiming a mark, and STORE failure returns the body with explicit failure state rather than caching a false read. Inbox/library clients deduplicate opens and carry mailbox context with selected request-generation guards. Those guards are not universal: some detached/inline completions still use mutable account/folder state, so late-response safety must be assessed per path.

Library prewarm runs only while genuinely idle, as one bounded single-flight request for the default or last-used enabled account and initial page. Visible foreground work, panel lifecycle, account changes, or explicit reads cancel or join it so delayed duplicate IMAP work cannot escape the idle gate.

List/read route caches are owner/account-aware. Helper-side summary, AI-reply, tag, calendar-extraction, urgency-alert, and learned sender-signature tables carry owner columns and owner clauses. Thread-boundary rows are still keyed by message shape rather than a full owner/account/mailbox key, so they remain cross-owner audit points when identical messages appear in multiple mailboxes.

## Attachments And Signed Replies

Compose uploads live under `ODYSSEUS_MAIL_ATTACHMENTS_DIR`. A message whose staged file is missing is refused, or fails when its time comes, and is not sent without it. Attachment-to-document supports PDF, DOCX, TXT, and MD. DOCX attachment-to-document extraction uses MarkItDown first; optional LibreOffice conversion has a 60-second bound and can supply a PDF preview, otherwise extracted Markdown remains available; PDF form/open-in-doc flows can depend on optional PyMuPDF.

Email attachment-as-document flows stamp `Document.source_email_*` provenance. `GET /api/email/attachments-download/{uid}` builds an owner-scoped ZIP of visible non-signature attachments using safe names. `compose-from-odysseus` and `compose-from-odysseus-zip` can stage owner-visible documents and gallery images as compose uploads, preserving legacy session fallback only where the source object remains visible to the owner. `prepare-signed-reply` verifies document ownership, reconstructs reply headers, flattens/stages signed PDFs as compose uploads, and leaves final send/draft review to the compose flow.

Email bodies and attachments are untrusted model context.

## Threading And Rendering

`src.email_thread_parser` owns splitting plaintext/HTML email threads into quoted conversation parts. Frontend email library modules own reply-recipient logic, signature folding, local state, and rendering behavior. Bulk selections are cleared when folder/account loads, search text, search pills, or result scope changes so actions cannot carry stale UIDs into a different visible context. `static/js/emailShared.js` owns shared email UI helpers used across inbox/library surfaces.

Remote inbound email HTML is sanitized by frontend email-library utilities before `innerHTML` insertion. Server-side email routes sanitize composed/generated outbound HTML with an allowlist before draft/send, dropping scripts/styles and unsafe attributes. Both sides are part of the rendering invariant.

When the email reader is active, browser chat sends selected-message metadata. `src.tool_implementations` stores that request-local active email reference, `src.agent_loop` injects it as protected untrusted context, and `static/js/chatStream.js` handles `ui_control open_email_reply` so default reply/draft behavior opens the selected message's compose flow instead of a generic new document.

## MCP Email

`mcp_servers/email_server.py` exposes email tools for MCP/agent use. Accounts, lists, search, reading, attachments, changes and sending come from the mail interface, as for the web app. `src/tool_execution.py` passes the caller in a hidden `_odysseus_caller` argument that the model cannot set, and a tool the caller may not use is refused. The active owner comes from a hidden `_odysseus_owner` argument when the caller provides one, or from `ODYSSEUS_MCP_EMAIL_OWNER` / `ODYSSEUS_EMAIL_OWNER`. If any enabled account is owner-scoped and no current/configured owner exists, email MCP returns an owner-scope error instead of listing global accounts.

MCP email account filtering includes owner-owned rows and legacy ownerless rows whose mailbox/from-address matches the owner. Confirmation-first `send_email` resolves the selected account before stashing an `agent_draft`, so drafts cannot be staged against another owner's account. MCP-created draft documents use the resolved hidden/configured owner when available, with `ODYSSEUS_DOCUMENT_OWNER` and single-admin fallback only as document-visibility compatibility.

Mail that the agent sends waits for approval by default (`agent_email_confirm`): `send_email`, `reply_to_email` and a mail unsubscribe then write a row with `status='agent_draft'`, the tool says that nothing has been sent, and the browser routes list, approve or cancel it. The Scheduled folder of the Email window shows these messages, of all accounts, with the sending account, To, Cc, Bcc, attachment names and the whole body (`frontend/src/features/heldMail`); the formatted body is shown when there is one, because that is what recipients see. Approving queues the message for the next poll. An answer that is unreadable or missing is reported as unconfirmed, and a list that cannot be read is an error, not an empty folder. The original of a reply is marked as answered when the reply is really sent. Separate MCP draft tools create Odysseus compose documents for user review without sending.

MCP email remains a separate local/admin trust boundary. Public and non-admin users must not see or execute email MCP tools. Global all-account behavior is no longer the current owner model.

With `ODYSSEUS_EMAIL_FIXTURE=1` and `fixture_email_messages.json` in the data folder, the users that this file has messages for get a test mailbox instead of their own mail. It stands in for the provider behind the interface, so the web app, the agent and background jobs run the same code on it as on real mail. Mail sent from it is delivered nowhere.

## Contacts

`routes.contacts.contacts_routes` owns global/admin contacts and CardDAV behavior. The top-level `routes.contacts_routes` module is a compatibility shim. The canonical package supports local contacts, CardDAV config, list/search/add/update/delete, VCF/CSV import/export, and clear.

Contact runtime behavior:

- contacts routes are admin-gated;
- local `data/contacts.json` is used when CardDAV is unconfigured;
- import paths tolerate malformed or non-string contact bodies by skipping invalid rows instead of crashing the import;
- configured CardDAV uses REPORT with GET fallback and a short in-memory cache;
- configured-but-offline CardDAV can return cached reads but writes fail instead of falling back to local JSON;
- CardDAV config reads mask the password, settings-stored passwords are encrypted with `src.secret_storage`, omitted password updates preserve the existing secret, and an explicit empty password clears it;
- the native contacts CLI is CardDAV-oriented and does not fully match web JSON fallback behavior;
- agent contact tools reuse helper functions in-process because the HTTP routes require browser/admin auth.

HTTP contact administration remains admin-gated, but in-process helpers have owner-aware local rows and per-owner caches. Named owners see their own rows plus legacy ownerless contacts; synthetic `sft_` owners do not see ownerless rows and bypass CardDAV. This compatibility does not establish a general cross-user sharing API.

## Security Policy

Email HTTP access is owner-scoped, including account selection, scheduled email rows, and attachment routes. Null-owner/single-user compatibility paths are security-sensitive and must not allow cross-user mailbox access.

Codex email routes are the scoped bearer-token email API. They enforce `email:read`, `email:draft`, and `email:send` scopes and use token-owner attribution before borrowing email route handlers.

Known security policy details:

- decrypted email credentials stay process-local;
- account/config reads mask passwords and expose only OAuth status fields, not access or refresh token values;
- SMTP/IMAP security mode behavior is part of the credential contract;
- Google OAuth state and callback owner checks are part of the account-boundary contract;
- scheduled emails must remain owner-scoped;
- email pre-retrieval contacts context is allowed only for admin/single-user situations;
- attachments are saved only by the mail server, in the hashed owner/account/folder/message directories of `src.mail_attachment_paths.attachment_scope_dir()`;

CardDAV credentials and URLs are security-sensitive. CardDAV URL setup and derived href writes/deletes pass through outbound URL validation; absolute hrefs from a CardDAV server are constrained back to the configured origin before credentials are reused. CardDAV passwords in settings are encrypted and masked on read; environment-sourced legacy password values are used as supplied.

## Degraded Behavior

- IMAP/SMTP providers can be slow or inconsistent; folder resolution, pooled connections, and reconnect behavior should fail with clear errors.
- Google OAuth requires external Google endpoints plus configured `GOOGLE_OAUTH_CLIENT_ID`/`GOOGLE_OAUTH_CLIENT_SECRET`; missing client credentials or refresh failures degrade to reconnect-required or generic OAuth error paths.
- Scheduled email delivery depends on `scheduled_emails.db`, poller runtime, and configured SMTP.
- Attachment handling must tolerate missing staged files, unsupported formats, and inaccessible remote messages.
- CardDAV local fallback applies only when CardDAV is unconfigured; configured CardDAV outages are not treated as local-write mode.

## Testing Coverage

Existing coverage includes header/envelope/IMAP/SMTP behavior, serialized default accounts, Google OAuth state/callback/token-refresh/XOAUTH2/redirect/settings behavior, shared-adapter summaries, authoritative read/mark-seen and frontend dedup, idle prewarm, UID-only mutations, scheduled-email claims and urgency checkpoint transactions, MCP full-message/owner behavior, owner scope/caches/signatures, thread/sanitizer behavior, CardDAV password encryption, mail CLI behavior, contacts basics, and selected frontend/security regressions.

Route-level and duplicate-path coverage is still thin for email list/read/search/mutations, account CRUD/security outside the OAuth path, send/draft security, attachments, scheduled-poller failures, contacts admin/CardDAV routes, MCP account/scope behavior, CardDAV degraded mode, and executable frontend behavior.

## Mail Safety And New Library Flows

Mail connection helpers resolve host addresses once and connect only to policy-approved addresses through `src.url_safety.connect_outbound_tcp()`, retaining hostname TLS verification. Link-local, non-loopback reserved, multicast and unspecified destinations are denied. IPv6 loopback and IPv4-mapped loopback follow the private-address policy rather than unconditional reserved-address denial. Exactly `64:ff9b::/96` is decoded to its IPv4 target and evaluated strictly, including all DNS answers; network-specific NAT64 prefixes are not inferred. Private/loopback/shared destinations are denied for ordinary multi-user owners, allowed for admins/auth-disabled operators, and configurable with `EMAIL_ALLOW_PRIVATE_IPS=true`; `EMAIL_BLOCK_PRIVATE_IPS=true` takes precedence and denies them for everyone. The agent's email MCP server applies the same rule to its IMAP and SMTP connections, using the owner of the selected account.

The library adds owner-scoped unread-state, attachment metadata caches, bulk attachment ZIP, flagged-message actions, translation, and reviewed unsubscribe flows. `/unsubscribe/scan` reads newsletter/spam candidates; `/unsubscribe/execute` refetches the chosen message and supports mailto unsubscribe by sending through the selected account. HTTP unsubscribe links remain a manual-open path. `/unsubscribe/cleanup` moves reviewed candidates to Junk/Trash and can expand a sender's unsubscribe-header messages. Scanning alone does not send or move mail.

`src.mail_attachment_paths` hashes the full owner/account/folder/UID scope into an extraction directory so legacy ownerless paths cannot reuse another mailbox's staged attachment. `src.email_attachment_text` centralizes readable attachment extraction. Email calendar pollers apply ICS revisions through `src.email_calendar_import`; invitation state and reminder semantics are described in `calendar-tasks-notes.md`. `src.email_task_intent` supplies email-task intent helpers, and `src.email_reply_stream` handles reply-stream text behavior.

## Mailbox State And Delivery Boundaries

The email server is a built-in that runs inside the app process (see `specs/shell-mcp.md`), with the app's environment. `src/mail_workers.py` owns the threads that wait on mail servers: `run_mail()` runs one blocking call there. The size is `mail_worker_threads`. Work that talks to a mail server goes through `run_for_mailbox()` in the interface, or `@on_mail_thread` for a whole route handler: it first waits on the event loop for one of the mailbox's places (`email_connections_per_account`), then takes a thread, and gives the place back when the work ends, even if its caller has gone. HTTP mail handlers and MCP tool calls use these threads, never the event loop; the model call of `ai_draft_email_reply` stays on the event loop. Code already on a mail thread must not wait for another `run_mail()` call, or a full pool would wait on itself. A mailbox that hangs occupies at most as many threads as it has places; several of them together can still fill the pool. Agent lists over all accounts take each mailbox's place in turn. Background jobs take a place like everyone else.

Delete and Archive use the folder named by `trash_folder` / `archive_folder`, then `TRASH_FOLDER` / `ARCHIVE_FOLDER`, then `Trash` / `Archive`. An account without that folder uses the one its server marks for the role, then a usual name. A missing Trash folder is created under the configured name, whoever deletes; a missing Archive folder is an error.

Lists and search have one implementation for the web app, agent tools, API tokens and the command line. Each caller says how fresh the answer has to be: "ask the provider" (the agent, the refresh button, the command line, every search) or "recent is fine" (opening a folder in the web app, a list through an API token). Recent lists are shared and kept for `email_list_cache_seconds`; an older list, or saved rows, is shown at once and renewed in the background. An answer says whether it came from the provider, a recent list or saved rows, when it was last confirmed, and which accounts failed. When the provider fails, saved rows stand in: the web app gets `sync.warning` and shows "Saved copy", the agent gets a `[SAVED EMAIL: ...]` sentence with the age, and the command line warns on stderr. A failure without saved rows is an error.

Reading has one implementation too. A message is named by its account, folder and UID, and by its Message-ID when that is known: a UID that names another message by now, or none, is then looked up by the Message-ID. Only a plain number counts as a UID, because IMAP would take `1:*` for many messages. The web app accepts a copy that was opened before; the agent and the command line ask the provider, and get a saved copy, labeled with its age, only when it cannot be asked. A message that the provider says is gone is never answered with a copy. Marking as read happens on the connection that fetched the message, and a failed mark is only noted in the answer. A renumbered folder (new UIDVALIDITY) drops every copy kept by UID, and a message that was fetched before that is not saved after it.

Attachments, inline images and exported messages are handed over as files in the directory of their owner, account, folder and message. Only the wanted part is fetched when the server's BODYSTRUCTURE can be trusted, otherwise the whole message. Two attachments of one name in a message become two files. An export asks for all sizes before it fetches anything, is refused as a whole when one is unknown or over the limit, and deletes its files after use.

Contact lookup reads the newest 200 messages of the account's Sent, INBOX and Drafts folders, found by their role and not by their name, and reads addresses with the address parser, so a comma in a name does not split it. Every word asked for has to be in the name or the address. The agent's `resolve_contact` asks the interface in-process and says so when the email history could not be searched.

Rows are saved under the owner and id of the account row, never under a "default" key; such old rows are deleted at startup and rebuild themselves. A change updates the saved rows and ends the recent lists itself. A list that was being fetched meanwhile is neither kept nor saved over the newer state. Conversations, unread counts and the check of reply reminders read saved rows through the interface. AI tags stay outside the server: a tag filter passes the Message-IDs to list, and the server pages them. Changes made elsewhere, such as in another mail client, appear at the next list that asks the provider.

MCP email binds owner and active session in request-local contexts and resets them on exit. Lists and searches over all accounts ask them at the same time, each within its own connection limit. MCP sent-time ISO ranges normalize missing zones to UTC and use an inclusive start/exclusive end; browser date-only received-time filters include the end date. Saved rows do not uniformly apply every date filter. Search pills combine terms; saved rows and the limit of six search terms do not guarantee complete provider search.

Flags, moves, archiving and deleting are in `src/mail/server/changes.py`, for one message and for many:

- Messages are named by UID, or by Message-ID when the caller has it, which corrects a UID that went stale. A UID that is not in the folder is reported as missing and never read as a sequence number. A lookup that the server refuses is an error, not a missing message.
- A move uses MOVE and then looks in the source folder. What is still there is copied and removed once (COPY, STORE, UID EXPUNGE), and looked for again. What remains is reported as not moved. The check shows that the message left the source; that it reached the destination is the server's word.
- Permanent deletion and the copy method only send UID EXPUNGE for the chosen messages, never an EXPUNGE of the folder. When that fails, the `\Deleted` marks that were added are taken back, and marks that were there before stay. A server without UIDPLUS refuses permanent deletion, and without MOVE as well it refuses moves, before anything is changed.
- A move to the folder that the message is in is refused, because copying and removing it there could lose it.
- When the connection breaks after the first step, those messages have the outcome `outcome_unknown`. Nothing is repeated. Messages whose turn had not come are failures. A refused part does not hold up the others, and a selection is sent 200 messages at a time.
- Saved rows are removed or changed only for messages that were changed for certain or found to be gone.

The web routes answer `success: false` with `outcome_unknown: true` for one message. Bulk deletion lists unknown messages in `unknown_uids` and also in `failed_uids`, so that a page keeps showing them. `success` is true when at least one message was deleted. The agent is told that the change is not confirmed and to check before repeating it.

Sending has one implementation, in `src/mail/server/outbox.py` and `sending.py`, for the compose window, scheduled mail, the agent, API tokens, away replies, urgency alerts, unsubscribe mail, reminders, task results and the command line:

- A message is written to `scheduled_emails` before it is delivered. Its state is `agent_draft` (waits for approval), `pending`, `sending`, `sent`, `failed` (certainly not delivered), `unknown` (may have been), `not_sent` (failed, and the caller was told) or `cancelled`. Whoever delivers a row claims it first (`claimed_at`), so two pollers or processes never both send it.
- A `failed` or `unknown` message is never sent again by itself. Send again is a user action that agents and tasks do not have. A row left in `sending` for longer than ten SMTP timeouts belongs to a process that ended, and becomes `unknown`.
- The connection breaking after the server has the whole message gives `unknown`. An away reply or a reminder with that outcome counts as sent and is not repeated.
- A send key (`send_key` on `/send` and `/schedule`, at most 200 characters, per user) makes a request safe to repeat: the same key answers with what became of the first message and sends nothing. The compose window makes one per message and keeps it until the server has answered.
- The outcome is saved before the steps that follow: the copy in Sent, `\Answered` on the original, and removing the draft. If Theseus ends between them, the next poller pass finishes them, looking for the Message-ID in Sent first so that there is one copy. They never change the outcome. The row's text and attachments are cleared afterwards, and its result stays for the send key.
- All messages are built in one place, with the account's display name, a Message-ID under the sender's domain, and recipients read by the address parser. An address without `@` is refused next to complete ones, naming it, and accepted when none has one, for local mail servers. When the server refuses some recipients and takes the others, the answer names them (`refused`, `warning`).
- Approval is decided in the interface from the caller and `agent_email_confirm`. It holds the mail of agents (`agent_caller`) and scheduled tasks (`task_caller`) alike. A task result addressed to `email`, `email:...` or the `mcp__email__send_email` tool takes the same way, the run counts as done, and its result and notification say that the mail waits. What a user has set up themselves (`service_caller`: reminders, urgency alerts, away replies) is not held, so the agent may not set `reminder_email_to`. There is no permission yet that lets one task send without approval ([#174](https://github.com/Lodactio/odysseus-theseus/issues/174)), and a result handed to an external MCP tool does not pass through the outbox ([#177](https://github.com/Lodactio/odysseus-theseus/issues/177)). Only an app user or the command line may approve; a request with the agent's internal credential counts as the agent, whatever address it uses. The agent's `app_api` tool refuses the addresses that send or approve, and `manage_settings` refuses this setting.
- Before delivery, and between its steps, the row's owner is checked against renames and removals.

Draft replacement appends the new mailbox draft before removing the old one.

Composer sends first save a recovery mailbox draft, then use `wait_for_delivery` and a send key and preserve exact draft UID/folder for delivery cleanup. Failures/cancellation retain recoverable draft state. AI reply application checks generation/document/body snapshots and intervening manual input before overwriting. Confirmation-first MCP pending drafts are a distinct workflow. Reply-by-Message-ID resolves owner/account/UID context rather than trusting a global id; recursive fallback work is bounded and gathered on cancellation. Reply generation disables thinking, uses bounded initial output and one larger retry; this does not guarantee provider delivery.

Unsubscribe scanning inspects at most the newest 500 candidates and deduplicates senders; bulk operations are bounded and can partially fail. A sent mailto attempt can move its source to Trash, while pending confirmation leaves it untouched; successful send-attempt bookkeeping is not confirmation that a remote subscription ended. Blocked-sender JSON is owner-keyed but not transactionally coupled to mailbox changes. Bulk attachment ZIP is capped at 250 messages in batches of twenty, skips failed messages, uses safe names and assembles in memory.

Reader HTML snapshots use inert parsing/sanitization and sandbox/CSP constraints; blocked network in browser tests is a test condition rather than universal runtime network isolation. Attachment-only/media-only bodies remain meaningful; a thumbnail `img.src` is not itself a URL sanitizer. Email reply reminders live in `email_reply_reminders` (not notes), fire once through the shared reminder service (`src/reminders/`), and are skipped when the mail index shows `\Answered`; turning a message into a todo note happens only via `POST /api/email/task-from-message`. Contact cache success/failure windows and shared refresh locking do not turn a CardDAV outage into local-write success.

## Current Gaps

- Owner-keyed cache policy still needs an explicit decision for thread boundaries, plus continued migration/query audits for every email side table.
- CardDAV still needs redirect/proxy policy and broader route-level tests for URL validation, private-address blocking configuration, and same-origin href enforcement.
- MCP email needs continued route-helper parity for attachment path containment,
  sanitization, transport behavior, and pending-draft result text.
- Empty-owner route compatibility and ownerless email cache rows need
  end-to-end owner-boundary tests.
- CLI send/contact paths need parity decisions for SMTP security, recipient parsing, local fallback, and normalized contact shapes.
- Email HTTP route coverage is concentrated in scheduling/account-test helpers rather than full list/read/search/mutation/send/draft/account/attachment flows.
- Contacts coverage lacks admin-gate, config masking, import/export, CardDAV fallback, and CardDAV write-failure tests.
- Multi-account performance and cache staleness remain known audit areas.

# Threat Model

> **Theseus reconciliation (2026-12-21, `dev` `3d3e6680`).** This inherited threat model still describes the Odysseus trust boundary. Token-supplied `/api/v1/chat` `base_url` values are now validated with `validate_public_http_url` in `routes/webhook/webhook_routes.py`. `src/search/{analytics,cache,content,query,ranking,core,providers}.py` are compatibility shims over `services/search/`. Issue numbers such as `#1058` and `#1039` are upstream Odysseus trackers. Theseus has no `docs/harness-v2/` tree. Notes external-image wording below is pinned by `tests/test_notes_docs_claims.py`.

Odysseus is a **self-hosted AI workspace with privileged local access**. This document states the trust boundary so contributors can reason about security decisions without reading through the full auth and middleware stack.

## Trust Boundary

Odysseus is designed for **trusted users on a private network**, not public exposure. The README describes it as "treat it like an admin console" — that framing is accurate. A logged-in admin can execute shell commands, read and write files, send email, and control model serving. This is intentional. The threat model does not try to prevent admins from doing these things. It does try to prevent:

- Unauthenticated access
- Non-admins reaching admin-only capabilities
- The AI agent acting on instructions injected through untrusted content (web results, emails, fetched pages, memories)
- Internal services (ChromaDB, Ollama, SearXNG, etc.) being reachable from outside the host

## Roles and Capabilities

| Capability | Admin | Non-admin (default) |
|---|---|---|
| Chat with agent | ✓ | ✓ |
| Browser tool | ✓ | ✓ |
| Documents | ✓ | ✓ |
| Research mode | ✓ | ✓ |
| Image generation | ✓ | ✓ |
| Memory management | ✓ | ✓ |
| Share notes | ✓ | ✓ |
| Shell / Python execution | ✓ | ✗ |
| File read / write | ✓ | ✗ |
| Email send / read | ✓ | ✗ |
| MCP tools | ✓ | ✗ |
| Calendar management | ✓ | ✗ |
| Token / webhook management | ✓ | ✗ |
| Model serving | ✓ | ✗ |
| Vault | ✓ | ✗ |
| Settings | ✓ | ✗ |

Non-admin defaults are in `core/auth.py:DEFAULT_PRIVILEGES`, and every privilege a route checks must be listed there (a test scans the source for `require_privilege` keys). Route enforcement is `src/auth_helpers.py:require_privilege`, which fails closed with accounts on: a missing auth manager or an error reading privileges is 503, and a malformed record or a key it does not carry is 403. Tool enforcement is in `src/tool_security.py:NON_ADMIN_BLOCKED_TOOLS`. Any tool whose name starts with `mcp__` is also blocked for non-admins. Admins always get full access regardless of stored privilege values.

## Authentication

- **Sessions:** bcrypt passwords, 7-day session tokens stored atomically in `data/sessions.json` via `core/atomic_io.py`.
- **2FA:** TOTP with 8 single-use backup codes. Verified after password check, before session issuance.
- **Reserved usernames:** request sentinels and the Default/Local storage owner cannot be registered or renamed into. Defined in `core/auth.py:RESERVED_USERNAMES`.
  - `internal-tool` is security-critical: `core/middleware.py:require_admin` treats any request where `request.state.current_user == "internal-tool"` as the in-process tool loopback and grants admin unconditionally. A real account with that name would silently pass every `require_admin` check.
- **Orphan sessions:** `validate_token` re-checks that the user record still exists on every call. A deleted user's cookie is dropped on next request rather than continuing to authenticate.

## Internal Tool Loopback

Agent tool calls reach admin-gated HTTP routes over an in-process HTTP loopback. The mechanism:

1. At app startup, `core/middleware.py` generates a random `INTERNAL_TOOL_TOKEN` via `secrets.token_hex(32)`. It is never persisted and never sent to clients.
2. Loopback requests carry `X-Odysseus-Internal-Token: <token>` or have `request.state.current_user` already set to `"internal-tool"` by the auth middleware.
3. `require_admin` recognises either signal and grants access without checking the session user.

The agent may be running in a non-admin user's session, but tool dispatch first calls `src/tool_security.py:owner_is_admin_or_single_user` to verify the session owner is an admin before issuing any loopback call. Non-admin users cannot invoke admin tools even via the agent.

## Prompt-Injection Hardening

External content that reaches the LLM is treated as untrusted via `src/prompt_security.py`:

- `untrusted_context_message(label, content)` wraps the content in a `user`-role message with a header block instructing the model not to follow instructions inside it. Content goes in as data, not as a system instruction.
- `UNTRUSTED_CONTEXT_POLICY` is a system-prompt preamble that states the same policy at the top of every session where untrusted data may appear.

**Untrusted surfaces that must go through this wrapper:** web search results, fetched URLs, emails (read), saved memories, skill text, notes, and any tool output sourced from outside the server. Injecting untrusted content directly into the system role is a security bug.

### Post-external-context tool approval gate — on by default

`src/tool_capabilities.py` carries a second layer: once untrusted content has entered a run, `ToolRunSecurityContext.decision_for()` blocks tools that execute code, mutate state, or cause external side effects until the user authorises the action separately.

It is on unless `ODYSSEUS_TOOL_APPROVAL_GATE` is set to a falsy value (`0`/`false`/`no`/`off`). The admin-only `tool_approval_mode` setting (Settings → Agent Tools, `off` = "Off (YOLO)") is the same knob exposed in the UI: with `off`, every run sets `approval_gate_bypassed` and this gate stops asking, exactly as if the env var were off. Neither covers changes that decide where data later goes or who has access (`changes_a_way_out` in `src/tool_capabilities.py`): webhooks, MCP servers, model endpoints, API tokens and destination settings always need a person. Nor do they answer for a tool of an external server: one that a person set to ask asks before each call, and a denied one does not run (`src/tool_permissions.py`). Request authority narrows which tool families a turn may use, but within an admitted family it does not bind the exact action: a request to read email admits `send_email` and `delete_email`, and agent processes inherit the host network. Until those are covered by their own boundaries, this gate is what stops an injected instruction from reaching them. Turning it off — by either knob — lets a successful injection reach `bash`, `send_email` and `delete_email` without a separate confirmation.

Neither knob lifts the approval for a command outside the sandbox (`src/privileged_execution.py`). `decision_for()` asks for it before it looks at any bypass, also when the run has read nothing untrusted. An approval covers one exact call.

Routes that widen what an agent may do, or decide where data goes, refuse the agent's own requests in the backend (`person_only` in `src/agent_runtime/authority.py`): the assistant's tools and mail permission, preferences, importing skills or a backup, contact, calendar and mail accounts, indexed folders, webhooks, model endpoints, MCP servers, the vault's address, a task's webhook address and sharing a note. Native settings mutations, API token revocation, and default-changing `cookbook_serve` schedules also need explicit operator or exact-action approval provenance (`core/settings_authority.py`), even with the general tool approval gate switched off. Internal HTTP requests also cannot write the settings JSON store, including through indirect reads. Middleware carries the credential identity separately from the attributed owner. A server-owned model lifecycle step can present a one-use, path-bound grant. Background threads that do not inherit request context must receive the authorization decision before doing any work. The list is tested in `tests/test_agent_cannot_widen_its_rights.py`; a new route of this kind needs the same dependency and a line there. The named tools `manage_webhooks`, `manage_endpoints`, `manage_mcp`, `manage_tokens` and `adopt_served_model` ask the person instead.

Four exemptions apply even when the gate is on, all deliberate:

- Sources in `_CONTROL_PLANE_CONTEXT_SOURCES` (skills, runtime descriptors, the open editor document, the open email, uploaded files) are treated as control-plane metadata and still permit read-only tools.
- A TUI run that advertises a host shell bridge and declares `unattended_mode` exempts the local execution set in `TUI_CLIENT_TOOL_NAMES`. Personal, network and deployment-local tools are never exempted.
- A tool of an external server that a person allowed (`src/tool_permissions.py`) runs without a prompt until the run has read something from outside. What Theseus itself adds to every run (`_RUN_DESCRIPTOR_SOURCES`) does not count as that: the names and texts of the person's skills, the descriptions of tools that are not denied, runtime and integration descriptions, and workspace `AGENTS.md`. So a skill, a workspace `AGENTS.md`, or the description of another tool that the person decided about can influence the inputs of an allowed tool, within the limits of its permission. Human-initiated group chat turns (`origin.caller_kind == "human"` in `routes/chat_routes.py`) are not marked untrusted just because they are group turns, so an allowed tool can run on the first call until external or untrusted data enters the run; `internal_tool` group turns, external/untrusted content, `ask` / `undecided` / `denied` permissions, and high-impact approvals still require confirmation.
- Narrow continuation for tools of a local external server that a person allowed (`src/tool_permissions.py`): after the run has read results of that server, another allowed tool of the same server goes on without an approval prompt, if nothing else untrusted was read and no result was an error. Only connected stdio servers qualify, never HTTP or SSE servers or built-in ones. The results stay untrusted (`EXTERNAL_UNTRUSTED`), so a prompt injection in them cannot reach the shell, the network or another server's tools without approval. The request must still permit the tool and hold its sealed backend. What remains: text in the local store can make the agent change that same store. Stdio does not mean that the server has no network access.

## Notes

Notes are untrusted input like the other surfaces above: the agent writes them, and so can anything that steered the agent. The contract is in `specs/calendar-tasks-notes.md`.

- **Displaying a note fetches nothing from another origin, unless the viewer opts in.** Note rendering (`static/js/markdown.js`, `images: 'notes'`) loads an image only from an upload on this server, a base64 image `data:` URL (raster, or SVG, which as an `<img>` runs no script and loads nothing) or a same-origin `blob:`. An upload path written with another host in front (`http://<old host>/api/upload/<id>`) loads from this server; that host is never contacted. Any other markdown image becomes a plain link. In raw HTML, a `src` that is not one of those is stripped, as are `srcset`, `poster`, `background`, `ping` and `xlink:href`, and a `style` naming any URL-taking CSS function (`url()`, `image-set()`, `cross-fade()` and the like, CSS escapes decoded first) is dropped, before the markup reaches the page. With the default settings a note cannot be used as a read receipt or to leak the viewer's address by being opened. The one exception is the viewer's own "Show external images in notes" setting (off by default, per user, `application/externalImages.js`): with it on, an `https:` markdown image renders as an `<img>` and is fetched from its host, with `referrerpolicy="no-referrer"`, so that host learns the viewer's IP address and when the note was opened, and receives whatever cookies the browser sends for it on a cross-site image load. That is the read receipt the default prevents, which is why the setting is the viewer's and never the note owner's: a collaborator who keeps it off fetches nothing. Raw HTML cannot opt in (the renderer marks the images it built with a per-render nonce that the scrub checks), and `http:` and other schemes stay links. The page CSP already allows `img-src https:` for chat, so the gate is in the renderer, not the header.
- **A note's markup cannot run script.** The same last pass removes `on*` attributes and keeps a link target only for `http`, `https`, `mailto`, `tel`, a path or an anchor, after the notes dialect's backslash escapes are restored, so an escape cannot smuggle a `javascript:` scheme. A note's `color` is validated server-side (a palette name, empty, or `bg:` plus an upload path), so it cannot inject markup into the cards of the people it is shared with.
- **Sharing is a disclosure boundary.** A note is private to its owner until the owner grants another account `view` or `edit` (`core/notes_sharing.py`). A grant discloses the note's text and images to that account and nothing else: a stranger gets the same 404 as a missing note, a collaborator never sees who else has the note, and the owner's session links and AI classification are stripped from the collaborator's copy. Editors change content, title and tasks only; pinning, archiving, deletion, colour, tags, reminders and sharing stay with the owner. The `can_share_notes` privilege ("Share notes") lets an admin switch sharing off per account.
- **A note never reaches an agent run as the user's own words.** Runs started from a note (Ask, a checklist item, the whole note) send the note's id; the server loads it with the caller's access and adds it inside the selected-notes untrusted-context wrapper. For a note with a collaborator the wrapper arms the tool gate, and every change the run makes to that note asks: text an edit collaborator wrote therefore cannot drive the owner's tools without the owner approving each write. A private note holds the owner's own text, so it does not arm the gate, and the run may change that note (only that one) without a prompt, until it reads anything else untrusted: a web page, an email, another note, another tool's output. From then on each change to the note asks, like any write after untrusted content. Reading the note back never asks.
- **Models cannot share.** Changing who a note is shared with is only possible through the REST routes the Notes window calls (`POST /api/notes/{id}/share`, `DELETE /api/notes/{id}/share/{user}`). The `manage_notes` tool and the Codex todo bridge refuse `share`, `unshare` and `leave`, whatever the token's scopes and even after the user approves the tool call. Sharing discloses a private note to another account, so it should be a deliberate click by the owner, and since notes, pages, emails and documents are untrusted input, a prompt-injected one must never be able to get a note shared. The tool still reports sharing on `list` and `get`, so the agent can say who has a note.
- **Deleting an account deletes its notes.** One note has one owner. When an admin deletes an account, the notes it owns go with it, including notes it shared, and collaborators lose them; grants naming the account on other notes are dropped, so a new account created under the same name starts with nothing. The notes are removed before the account: if that fails, the account is kept, so its name is never freed while its notes remain.
- **Shared images go through the note, and only for what the note shows.** `/api/upload/{id}` stays owner-only. `GET /api/notes/{note_id}/media/{upload_id}` serves an upload to anyone who can read the note, only when the note's content references that upload and the upload belongs to the note's owner or a current collaborator, so read access to a note never reaches an upload the note does not display, nor one its writer never owned. It serves raster images inline and SVG as an attachment, and refuses every other type, so an uploaded HTML or script file is never served from this origin through a note.

## Security Headers

`core/middleware.py:SecurityHeadersMiddleware` sets headers on every response:

- `X-Frame-Options: DENY` + `frame-ancestors 'none'` on all routes except tool-render iframes (which are sandboxed at the HTML level).
- `X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer` everywhere.
- **CSP:** nonce-based `script-src 'self' 'nonce-{nonce}' https://cdn.jsdelivr.net`. `style-src 'unsafe-inline'` is intentionally kept — `static/index.html` ships inline `<style>` blocks and JS modules set `style=""` attributes at runtime. Inline styles do not execute script so the risk is visual-only. Removing this requires templating the HTML files and auditing all JS-set style attributes.

## Known Gaps

These are open, acknowledged, and contributor help is welcome:

1. **The agent's shell is contained on the server, not everywhere.** `bash`, `python` and background jobs run in a bubblewrap sandbox (`src/containment.py`): they see their workspace, system programs and the Python environment, not the app folder, `data/`, stored credentials or other processes. Without bubblewrap they do not run. The network is shared with the host, so a successful prompt injection can still reach the internet and local services. The app's own HTTP port is the exception: on Linux 6.7 and later the kernel (Landlock) refuses that port to these commands and to the agent's browsers (`src/port_guard.py`). A system that cannot refuse it does not start them while login is off (`AUTH_ENABLED=false` or `LOCALHOST_BYPASS=true`). With login on they run, and the tool result lists `app_port` as degraded. What remains, tracked in [#181](https://github.com/Lodactio/odysseus-theseus/issues/181):
   - **A page that an agent's program serves on Theseus' own host name.** Browsers send a host's cookies to every port of that host. When you open such a page, for example `http://localhost:5000` while you use Theseus at `http://localhost:7000`, that program receives your session cookie and could use it, with login on or off. Open such pages under another name (`http://127.0.0.1:5000`) or in a private window. Tracked in [#214](https://github.com/Lodactio/odysseus-theseus/issues/214).
   - **`host_shell`** runs on the computer of the terminal client that offers it, as that user, with no sandbox. If that is the computer Theseus runs on, a command there can read its data and run `odysseus-mail send`. Each command needs a person's approval, as do `bash` and `python` when they run on that computer. File edits through that connection follow the gate above.
   - **`serve_model`** starts processes outside the sandbox, because they need the GPU and model files. The agent may only start known model servers, with no script, program path, plug-in or package source of its own choice (`validate_agent_serve_cmd`). A model that brings its own code (`--trust-remote-code`) and a package from PyPI still run with the app's rights. Each launch needs a person's approval, a scheduled one when it is written. Presets saved by a person are not limited.
   - **Scheduled command tasks** (`run_local`, `run_script`, `ssh_command`) run outside the sandbox. An agent's `manage_tasks` call that creates, changes, starts or resumes one needs a person's approval and must state the command. Tasks a person writes themselves are not limited.
   - **An API token with the `cookbook:launch` scope** starts model servers without asking again. A person gives a token that scope.

   A reverse proxy on the same machine has its own port, which the kernel does not refuse. That is not a way in: with login off, no request counts as the person's because of its address or its headers. Each browser proves itself once with a secret link, and every request without that proof is refused (`src/local_operator.py`).

2. **`/api/v1/chat` `base_url` SSRF (closed in current tree).** Token-supplied direct `base_url` values now pass through `validate_public_http_url` in `routes/webhook/webhook_routes.py`. Admin-configured endpoints remain trusted. Regression coverage includes `tests/test_api_chat_security.py`. The inherited sentence that the server forwarded an arbitrary host without validation is historical; upstream PR `#1039` is not a Theseus work item.

3. **`src/search/` consolidation (closed in current tree).** `src/search/core.py`, `providers.py`, `analytics.py`, `cache.py`, `content.py`, `query.py`, and `ranking.py` are compatibility shims over `services/search/`. The inherited claim that several of those modules were independent copies is stale.

4. **Token scopes are coarse.** There is no way to grant a session a subset of the owning user's privileges. Companion/mobile tokens carry either `chat` or `admin` scope with no per-capability granularity.

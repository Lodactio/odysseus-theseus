# Theseus settings reference

This page documents the settings that Odysseus-Theseus adds or changes compared with upstream Odysseus. Deployment variables (`.env`), ports and the inherited settings are documented in the [setup guide](../../website/setup.md#configuration) and the generated [configuration reference](../../website/configuration-reference.md). Notably, Theseus defaults bundled SearXNG's loopback host port (`SEARXNG_HOST_PORT`) and native `SEARXNG_INSTANCE` to port `7012` (`http://localhost:7012`, container port `8080`) instead of `8080`.

Every setting below is stored in `data/settings.json`, defaults to the value shown, and is validated on the server. Most have a row in **Settings**; the location is given for each group. The defaults live in [`src/settings.py`](../../src/settings.py).

## Contents

- [Model limits: output, reasoning and context](#model-limits-output-reasoning-and-context)
- [Agent and tool limits](#agent-and-tool-limits)
- [Timeouts](#timeouts)
- [Resuming research after a restart](#resuming-research-after-a-restart)
- [Model request retries](#model-request-retries)
- [MCP tool calls](#mcp-tool-calls)
- [Tool approval](#tool-approval)
- [Utility model health](#utility-model-health)
- [Conversation compaction](#conversation-compaction)
- [Email and memory](#email-and-memory)
- [Contacts and autocomplete](#contacts-and-autocomplete)
- [Reminders](#reminders)
- [Scheduled task catch-up](#scheduled-task-catch-up)
- [Scheduled task runs](#scheduled-task-runs)
- [Outgoing webhooks](#outgoing-webhooks)
- [Note version history](#note-version-history)
- [Long pastes in chat](#long-pastes-in-chat)
- [Document conversion](#document-conversion)
- [Calendar](#calendar)
- [Older private certificates](#older-private-certificates)
- [Runtime behaviour](#runtime-behaviour)

## Model limits: output, reasoning and context

Location: **Settings > Agent Tools > Agent**.

Theseus asks each model what it can do instead of assuming. The maximum output comes from the endpoint's `/models` catalog (Anthropic `max_tokens`, OpenRouter `top_provider.max_completion_tokens`, Google `outputTokenLimit`, or the common OpenAI-style fields). The context window comes from the server, the catalog, or the known-model table, in that order.

| Setting | Default | What it does |
| --- | --- | --- |
| `default_max_output_tokens` | 32768 | Reply size used when nothing else sets one and the model does not report its maximum output. A reported maximum always wins, and also lowers larger budgets. |
| `reasoning_token_reserve` | 8192 | Extra output tokens added to every positive budget so a reasoning model can think and still answer. The total is then fitted to the remaining context and the model's maximum. Not added when the provider honours `thinking_mode="off"`. 0 turns it off. |
| `unknown_context_window` | 32768 | Context window assumed when neither the endpoint nor the known-model table reports one. Budgets built on it are marked "unknown". A per-model `num_ctx` override beats it. Shown as a slider, "Context window when unknown". |
| Per-model `num_ctx` | Auto | Blank means Auto, and the field shows what Auto resolves to and where the value came from. |

Input budgets for attachments, retrieved documents, email attachments, research pages, YouTube transcripts, file reads, memory import and web passages scale with the context window. Each equals its old upstream value at a 128k-token window and grows for larger windows; the old value is the floor.

## Agent and tool limits

Location: **Settings > Agent Tools > Agent**.

| Setting | Default | What it does |
| --- | --- | --- |
| `tool_output_max_chars` | 0 | Characters of one tool result sent back to the model. 0 scales with the context window: 2% of the window at 4 characters per token, never below 10,000 characters (about 80,000 at a 1M window). Background jobs and the native preview use the same cap. |
| `agent_max_rounds` | 20 | Max steps per message. Now honoured by the native path too, which used to stop at 64. |
| `agent_max_tool_calls` | 0 | Tool call limit per message (0 = no limit). Now honoured by the native path too, which used to stop at 32. |
| `agent_artifact_completion_nudges` | 3 | Times the agent is reminded to finish a file it promised but has not written. |

## Timeouts

Location: **Settings > Agent Tools > Timeouts**.

| Setting | Default | What it does |
| --- | --- | --- |
| `request_timeout_seconds` | 45 | Hard limit for one HTTP request. Long-running routes are exempt. The `REQUEST_HARD_TIMEOUT` environment variable overrides it. |
| `first_token_timeout_seconds` | 60 | How long to wait for a model's first token. The `ODYSSEUS_FIRST_TOKEN_TIMEOUT` environment variable overrides it. |
| `agent_stream_timeout_seconds` | 300 | Stream timeout. The preview and email streams follow it too. |
| `quick_llm_timeout_seconds` | 30 | Short model side calls (titles, classification). Each call keeps its old fixed value as a floor. |
| `background_llm_timeout_seconds` | 180 | Longer background model calls, including compaction. Automatic fact extraction and persona memory updates use a 300-second floor before local scaling. |
| `provider_wait_threads` | 40 | Calls to other servers (web search, speech, vision, model details, memory search) that may wait at the same time (1 to 1000). More of them queue. A waiting call does not hold up unrelated requests ([`src/provider_wait.py`](../../src/provider_wait.py)). |
| `local_llm_timeout_multiplier` | 2 | Multiplies the quick and background timeouts for local models. |
| `agent_command_timeout_seconds` | 120 | Wall clock for one agent bash or host shell command. Python commands keep at least one hour. |
| `research_run_timeout_seconds` | 1800 | Deep Research run budget. Now honoured throughout; it used to be capped at 120 to 3600 seconds depending on the path. |
| `mcp_call_timeout_seconds` | 1800 | See [MCP tool calls](#mcp-tool-calls). |

## Resuming research after a restart

Location: **Settings > Search > Deep Research**.

Deep Research is saved after every round. After a restart it goes on from the last finished round, and its answer still reaches the chat that asked. A normal restart resumes at once. After a crash or a power cut, the app first waits until the old claim runs out.

| Setting | Default | What it does |
| --- | --- | --- |
| `job_recovery_attempts` | 5 | How many times in a row interrupted research is tried again without finishing another round. If its model does not answer yet, the waits between tries grow from 30 seconds to 10 minutes. After the last try it ends with what it had found, marked as incomplete. 0 never resumes. |
| `job_claim_seconds` | 60 | How long research may be silent before it counts as crashed and is picked up again (10 to 3600). |
| `job_claim_renew_seconds` | 15 | How often running research reports that it is alive. At most a third of `job_claim_seconds` is used. |
| `job_history_retention_days` | 90 | How long the progress and token counts of finished research are kept. 0 keeps them forever. Reports are kept until you delete them. |

The time limit in `research_run_timeout_seconds` counts the time spent on research, not the interruption. No API key is stored with a run: resuming looks up the endpoint again and checks that the account may still use research and the model.

## Heavy work in separate processes

Location: **Settings > System > Heavy Work**.

Sharpen in the image editor runs in a process of its own, so that a crash or a lack of memory cannot take Theseus with it. The other local image tools do not yet. The defaults are starting points, not measurements of what your computer can take.

| Setting | Default | What it does |
| --- | --- | --- |
| `local_image_tool_timeout_seconds` | 600 | An image tool is stopped after this long (0 to 86400). Waiting for its turn does not count. 0 means no limit. |
| `compute_worker_processes` | 1 | How many processes may work at the same time (1 to 64). |
| `compute_queue_max` | 16 | How many more pieces of work may wait (0 to 10000). Beyond that a new one is refused at once. |
| `compute_queue_max_mb` | 1024 | Most disk space that accepted uploads may reserve together, counting results that are still being sent (0 to 1048576). An upload that does not fit is refused before its content is read. 0 means no limit. |
| `compute_input_max_mb` | 512 | Largest single upload (1 to 1048576). A picture is sent as text, which is about a third larger than its file. `compute_queue_max_mb` also applies to a single upload. |
| `compute_output_max_mb` | 1024 | Largest result (1 to 1048576). The size of a result is only known once it is written, so results can take the total over `compute_queue_max_mb` by this much for each process. No further work starts until they were sent. |
| `compute_transfer_stall_seconds` | 60 | When a browser sends or reads nothing for this long, its request is given up and its place is free again (1 to 3600). |
| `compute_worker_idle_seconds` | 60 | A process without work ends after this long and gives its memory back (0 to 86400). 0 ends it after each piece of work. |
| `worker_start_timeout_seconds` | 60 | How long a process may take to start (1 to 3600). |
| `worker_stop_grace_seconds` | 5 | How long a process may take to stop by itself before it is ended by force (0 to 600). |

- Uploads and results are kept on disk, in `workers` in the data folder, and deleted when the answer was sent. Theseus itself passes them on in small pieces and never opens them. The worker process holds a whole picture in memory, several times the size of its file.
- A new number of processes applies from the next piece of work that starts or ends.
- Places in the queue are shared by all accounts. One account can fill it.
- A separate process does not limit memory, processor or graphics card use, and it is not a sandbox. One very large picture can still fill the computer's memory. On Linux the system is then asked to end the worker rather than Theseus.
- `/api/diagnostics/workers` shows administrators the processes, the queue, and why each process ended.

## Model request retries

Location: **Settings > Agent Tools > Timeouts**.

Retries use jittered exponential backoff that depends on the error. Overload, 5xx and connection errors wait `base × 2^n`, capped. HTTP 429 waits the rate-limit delay and gets at most 2 attempts. Quota and billing errors are never retried. `Retry-After` is honoured, but the request fails at once if the wait would exceed the cap. Nothing is retried after output has started reaching you.

| Setting | Default | What it does |
| --- | --- | --- |
| `llm_retry_max_attempts` | 3 | Attempts per request, including the first. |
| `llm_retry_base_delay_seconds` | 2 | First backoff delay. |
| `llm_retry_max_delay_seconds` | 30 | Longest backoff delay. |
| `llm_rate_limit_retry_delay_seconds` | 15 | Wait after a 429. |

## MCP tool calls

Location: **Settings > Agent Tools > Timeouts**.

| Setting | Default | What it does |
| --- | --- | --- |
| `mcp_call_timeout_seconds` | 1800 | Longest one MCP tool call may run. 0 means no limit. |

Connecting a server gives an agent no power to use its tools. Every tool of a server that you add is **denied** until an administrator decides about it. The answer holds for chats, scheduled tasks, plan mode and check-ins alike, and is checked again just before each call is sent.

| Answer | What it means |
| --- | --- |
| Denied | The agent does not see the tool and cannot call it, also when tool approval is off. Every tool starts here. |
| Ask each time | You approve every call. No approval for a whole task or chat covers it, and it still asks when tool approval is off. |
| Allowed | Calls within the permission run without asking. After the agent has read outside content, such as a web page, a memory or an earlier answer of another server, the tool still asks. Human-initiated group chat turns (`origin.caller_kind == "human"`) are not marked untrusted by themselves, so an allowed tool runs on the first call until external/untrusted data enters the run; `internal_tool` group turns and high-impact approvals still ask. |

You decide in **Settings > Integrations**: open the server. Its tools are listed with the ones not decided yet first. Each shows what the server says about it, its inputs and its latest calls. Several tools can be set to ask or to be denied at once, but each is allowed on its own. A tool that you switched off before this version is denied, and stays so.

- When a chat asks for a tool by name that nobody has decided about, a notice under the message leads to it. Send the message again after you decide.
- **Run it yourself once** calls a tool with inputs that you type, also one that agents cannot use yet. It gives agents nothing, and they do not see the result. A tool that you denied runs for you only after you undo that.
- The same can be done by a signed-in administrator over HTTP (`GET /api/tool-permissions/{server_id}`, `PUT /api/tool-permissions`, `PUT /api/tool-permissions/many`, `POST /api/tool-permissions/run`). API tokens, agents and tasks are refused.

> With login turned off (`AUTH_ENABLED=false`) or `LOCALHOST_BYPASS=true`, whoever opened Theseus with a sign-in link is the administrator. Other programs on that machine cannot decide.

A permission belongs to the person who gave it. It names the tool and says what it does (reads or changes), and can be limited to:

- **places**: chats, check-ins, or both. Anywhere else the tool asks;
- **values** of its inputs, for example one repository;
- **a time** after which it asks again.

It ends, and the tool is denied again, when the server's setup or keys change, someone signs in to the server anew, or the server changes the tool's description, inputs or hints. Undoing the change does not bring it back. An automatic renewal of a sign-in does not end it. When a sign-in has ended, or a call needs more rights than it gave, the call fails and says so. Reconnect the server to sign in again. A waiting call is never sent under the new sign-in.

A tool with a high impact can only ask, never be allowed. That is what you call high impact (deletes, merges, publishes, pays, changes who has access), and any tool whose name or server says so. A name can hide what a tool does, so what you say about it matters. What a server says about its own tool can make the answer stricter, never looser.

- **A scheduled task** that hands its result to an external tool leaves the call in Tasks > Activity, with everything the tool will be given, until you approve or discard it (`GET /api/held-actions`, `POST /api/held-actions/{id}/approve`, `DELETE /api/held-actions/{id}`). A call to a denied tool waits there too, and says why. You can approve it once you have decided about the tool. An approved call runs once. When the server does not confirm it, only you can run it again. It goes only to the connection that was checked: if the server was set up differently or reconnected in the meantime, nothing is sent.
- **The agent of a scheduled task** cannot use external tools while it works, not even allowed ones and also not when tool approval is off: a permission covers chats and check-ins, and nobody is there to ask. The run stops and says which tool needed approval. A permission for one task is planned ([#174](https://github.com/Lodactio/odysseus-theseus/issues/174)).
- **Plan mode** offers only tools that a person has called reads.
- **Check-ins** read unread mail, messages and feeds from servers that have a fitting tool (`list_emails`, `get_feed` and others), with fixed arguments, once you allowed that tool for check-ins. The check-in names a fitting tool that it did not read, and why.
- Only administrators can use external tools.

Theseus sees the inputs and the connection, not what the server does with them. It notices a changed tool when the server announces it or connects again, not when a server changes it silently. **Give the server a key with few rights**, for example a read-only one. That limit holds whatever the tool does.

### Deciding from a terminal

For a machine where Settings is hard to reach, an administrator can decide with a command. It signs in to the running app and uses the same routes, record and check as Settings > Integrations.

```bash
scripts/odysseus-tool-permissions list GitHub --user alice
scripts/odysseus-tool-permissions allow GitHub list_issues --user alice --effect read --limit 'repo="me/app"' --until 2027-01-31
```

With Docker: `docker compose exec odysseus python scripts/odysseus-tool-permissions ...`. Also available: `ask`, `deny` and `revoke`. `--help` lists the options.

- **Nothing changes at first.** The command shows the server, the tool, what is decided and what would change, with a code. Run it again with `--write CODE` to make the change. The code no longer fits when the tool, its server or the decision changed in between.
- **A person has to be there.** The password, and the two-factor code if you use one, are read from the terminal only. A script, a scheduled job or an agent cannot use the command without them.
- **It does not allow or ask for** a tool that you denied, a tool with a high impact, or a tool whose effect you do not state with `--effect`. Do that in Settings > Integrations. `deny` works for every tool, and `revoke` for every tool that you did not deny.
- **It needs login to be on** and `LOCALHOST_BYPASS` off, because the app cannot tell otherwise who you are.
- **It looks for the app** at `http://127.0.0.1` and the port in `APP_PORT`, or 7011. It does not read `.env`. Give another address with `--url`, for example `http://127.0.0.1:7860` after `start-macos.sh`. The password is sent only to the same machine or over https.

### Declared tools

`ODYSSEUS_LOCAL_MCP_READ_TOOLS` and `ODYSSEUS_LOCAL_MCP_WRITE_TOOLS` **grant nothing any more.** They used to let the listed tools run without asking. When one is still set, Theseus writes a warning to its log, and Settings > Integrations says for each listed tool what the setting claimed. That is a suggestion: the tool stays denied until you decide about it like about any other. Do not trust a list that an AI assistant, a web page or a server's own instructions wrote for you.

Empty both variables before you go back to a version from before these permissions. That version does not know them and runs every listed tool without asking, also one that you have denied since. Likewise, if a tool was switched off in that older version, then undone in this version (`withdraw()` clears `McpServer.disabled_tools`), and later denied here, `is_disabled` remains `False` on rollback. Re-disable any such tool before rolling back, or verify your disabled tools after rollback.

### When approval is off

`tool_approval_mode` off does not change what you decided about a tool of an external server: a denied tool does not run, and one that asks each time still asks. In a chat you get the question. A result that a scheduled task hands to such a tool waits in Tasks > Activity. An allowed tool runs in chats without asking also after the agent has read outside content. The setting does not cover changes that decide where data goes or who has access. The agent asks before each of these, also with `ODYSSEUS_TOOL_APPROVAL_GATE=0` or after a chat-wide approval: adding or turning on a webhook, MCP server or model endpoint, creating an API token, and changing the reminder destinations, `search_url`, the editor service addresses, `share_defaults_with_users` or `contacts_shared_book_for_users`.

A failed or timed-out MCP call is never repeated automatically, because a write could run twice. A failed call on a built-in server still reconnects the server, and the error says the call's effect is unknown.

## Tool approval

Location: **Settings > Agent Tools > Agent > Tool approval**.

| Setting | Default | What it does |
| --- | --- | --- |
| `tool_confirm_every_call` | empty | Extra tool names that need approval on every call after untrusted content, even with a task- or chat-wide grant. It can add tools but cannot remove the built-in ones. |

After the agent has read untrusted content (a web page, an email, a file), destructive, admin and email-sending actions need approval on every call. The server enforces this, and the approval card offers only "this action" for those tools. `api_call` and `app_api` count as admin calls.

A command outside the sandbox needs approval every time, whatever the agent has read and whatever `tool_approval_mode`, `ODYSSEUS_TOOL_APPROVAL_GATE` or an earlier approval says. This is a fixed security guard, not a setting. It covers `host_shell`, `bash` and `python` on the computer of a connected terminal, `serve_model`, and a scheduled model launch that carries its own command. An unattended terminal run has nobody to ask, so these commands do not run there. Commands in the sandbox and saved Cookbook presets are not affected.

Credential files are also off limits to the agent's file tools, for both reads and writes: `.ssh`, `.gnupg`, `.aws`, `.azure`, `.kube`, `.docker/config.json`, `.config/gcloud`, the gh CLI's `hosts.yml`, `.npmrc`, `.pypirc`, `.git-credentials`, and files ending in `.pem`, `.key`, `.p12`, `.pfx` or `.kdbx`. This list is a fixed security guard, not a setting.

## Utility model health

Location: **Settings > Agent Tools > Timeouts**. Current state: `GET /api/diagnostics/utility-models`.

The utility model runs background side jobs such as titles and summaries. Theseus tracks each utility model's recent calls. Auth, quota and missing-model errors isolate a model at once. Otherwise enough failures in the window mark it degraded (with one notice per failure episode) and then isolated. An isolated model is tried last in its fallback chain, never removed, and gets another chance after the retry time.

| Setting | Default | What it does |
| --- | --- | --- |
| `utility_health_window` | 10 | Recent calls counted. |
| `utility_health_warn_failures` | 3 | Failures in the window that mark a model degraded. |
| `utility_health_isolate_failures` | 5 | Failures in the window that isolate a model. |
| `utility_health_retry_seconds` | 60 | How long an isolated model waits before it is tried first again. |

## Conversation compaction

| Setting | Default | What it does |
| --- | --- | --- |
| `auto_compact_threshold_percent` | 85 | Context use at which a conversation is compacted. Inherited from upstream. |

Compaction is non-destructive in Theseus. It inserts a summary record at the boundary instead of deleting the older messages. The model sees the summary followed by the later messages, while the UI, export, search and recall keep the full transcript. Sessions compacted the old way load unchanged, and a second compaction folds the earlier summary into the new one. Compaction uses the background timeout, so slower local models can finish it.

When a request is still too big, for example because the summary call failed, it is trimmed. Room goes to the instructions and the current turn first, then to the last exchange, then to the turn's memory, documents and web results, and then to older history, newest first. A memory or document block is kept whole or left out. Instructions (system messages other than a conversation summary or research report) are never cut or left out. If the model's window cannot hold them beside even a shortened message, nothing is sent and the chat says so.

## Email and memory

| Setting | Default | Location | What it does |
| --- | --- | --- | --- |
| `email_reply_temperature` | 0.7 | Settings > Email > Email AI | Temperature for AI email replies (0 to 2). |
| `email_summary_max_tokens` | 8192 | Settings > Email > Email AI | Output tokens for inbox summaries, email translation (manual and scheduled) and email synthesis (at least 256). |
| `email_reply_max_tokens` | 6144 | Settings > Email > Email AI (admins) | Output tokens for an AI email reply draft: manual, automatic and agent drafts (at least 256). Fast replies get a quarter of it. Every email budget is lowered to the model's reported maximum output. |
| `email_style_max_tokens` | 2048 | Settings > Email > Email AI (admins) | Output tokens for the description of your writing style, extracted from sent mail (at least 64). |
| `email_classification_max_tokens` | 512 | Settings > Email > Mail processing (admins) | Output tokens for tagging one message and checking it for spam (at least 64). A combined triage call uses this or the calendar budget, whichever is larger. |
| `email_calendar_max_tokens` | 16384 | Settings > Email > Mail processing (admins) | Output tokens for finding calendar events in one message (at least 64). |
| `email_urgency_max_tokens` | 220 | Settings > Email > Mail processing (admins) | Output tokens for one urgency check (at least 64). |
| `email_signature_max_tokens` | 600 | Settings > Email > Mail processing (admins) | Output tokens for learning one sender's signature (at least 64). |
| `agent_email_confirm` | true | Settings > Email > Mail processing (admins) | Mail that the agent sends, replies and unsubscribe mail included, and every result that a scheduled task sends by mail, to your own address too, is held until a person approves it in the Scheduled folder of the Email window (`GET /api/email/pending`, `POST /api/email/pending/{id}/approve`). `false` lets the agent and tasks send at once. Reminders, urgency alerts and away replies are not held. The agent can neither approve mail nor change this setting. It does not hold back `host_shell` commands on the computer that Theseus runs on ([known gaps](../../THREAT_MODEL.md#known-gaps)). Must be `true` or `false`. |
| `mail_worker_threads` | 16 | Settings > Email > Mail processing (admins) | How many requests to mail servers, from the web app and the agent together, may wait at the same time (1 to 256). Further ones queue. Other pages are not held up either way. A change applies from the next mail request. |
| `email_connections_per_account` | 4 | Settings > Email > Mail processing (admins) | How many requests one mail account may have running at once, from the web app and the agent together, each with its own connection (1 to 50). It is also how many connections are kept open for the next request. Further requests wait without using a mail thread, so one account that does not answer cannot hold up the others. Gmail allows 15 connections per account, shared with your phone and other mail apps. If several accounts can stop answering at the same time, keep `mail_worker_threads` above this number times those accounts. A change applies from the next mail request. |
| `email_list_cache_seconds` | 45 | Settings > Email > Mail processing (admins) | How long opening a mail folder may show the list fetched last instead of asking the mail server again (0 to 3600). 0 asks every time. An older list is shown at once while a new one is fetched. The refresh button and the agent always ask the mail server. The environment variable `EMAIL_LIST_CACHE_TTL_SECONDS`, when set, wins over this setting. |
| `trash_folder` | `""` | `settings.json` | Folder that Delete moves mail to, in the web app and for the agent. Empty uses the environment variable `TRASH_FOLDER`, then `Trash`. An account without a folder of that name uses the one its server marks as Trash. |
| `archive_folder` | `""` | `settings.json` | The same for Archive, with `ARCHIVE_FOLDER` and `Archive`. |
| `email_triage_combined` | true | Settings > Email > Mail processing (admins) | Background mail scans ask the model for classification (tags and spam) and calendar events in one call per message instead of one call each. A part the combined answer leaves out or garbles falls back to its own call. `false` restores separate calls. Must be `true` or `false`. |
| `email_thread_max_references` | 50 | Settings > Email > Mail processing (admins) | Most `References` IDs read from one message when grouping mail into conversations (the nearest ancestors are kept; 1 to 10000). Guards against huge or hostile headers. |
| `email_thread_subject_window_days` | 0 | Settings > Email > Mail processing (admins) | Join a message that has no `References`/`In-Reply-To` to a conversation by subject, within this many days (0 to 3650). Only exact matches after stripping `Re:`/`Fwd:`-style prefixes, and only when one side has such a prefix. 0 turns subject joining off. |
| `memory_recall_count` | 5 | Memory > Settings | Memories recalled into one chat turn. A user's own Memory-panel value overrides it. 0 recalls none. |
| `memory_history_keep` | 0 | Memory > Settings | How many past versions and tidied-away memories to keep for each account. The oldest go first. 0 keeps all. A user's own value overrides it. |
| `memory_history_days` | 0 | Memory > Settings | How many days to keep them. 0 keeps them for good. A user's own value overrides it. |
| `memory_index_compare_hours` | 24 | `settings.json` | How often the memory search index is compared completely with the stored memories, besides at startup. It finds entries that were lost or changed in ChromaDB itself; edits are picked up within seconds either way. 0 compares at startup only. |

Email model calls use `background_llm_timeout_seconds`, and the short urgency check uses `quick_llm_timeout_seconds` (see [Timeouts](#timeouts)). Summaries and translations, manual or scheduled, wait at least 240 seconds, and an urgency check at least 30; both double by default for a local model. A scheduled email-to-calendar batch may run for 240, 150 or 90 seconds depending on its size, or as long as one model call plus 30 seconds if that is longer. These minimums and the shared mail limits live in [`src/email_limits.py`](../../src/email_limits.py).

Connections to the mail server time out after 30 seconds, in the web app and in the agent's email tools. The `ODYSSEUS_IMAP_TIMEOUT_SECONDS` environment variable changes this for IMAP in both (5 to 300). The older `EMAIL_SOCKET_TIMEOUT` still works: when set, it overrides the IMAP and SMTP timeouts of the agent's tools only, within the same range.

The Email window's threaded list is a per-browser choice, not a server setting: Search options › View › Conversations, stored in `localStorage` as `odysseus.email.threadedList` (`1` threaded, the default; `0` flat). Threading itself follows `email_thread_max_references` and `email_thread_subject_window_days`.

Email text sent to a model (bodies, quoted threads, attachment excerpts, triage and translation input) is sized from the model's context window: the old fixed size at a 128,000-token window, more for a larger one, never less. Hidden HTML (preheaders, `display:none`, white-on-white text, zero-size fonts, comments, `<style>`/`<script>`) and invisible characters are removed first (`src/email_content_sanitizer.py`).

## Contacts and autocomplete

Location: **Settings > Integrations > Contacts and autocomplete** (admins only). Numbers outside the range are clamped.

| Setting | Default | What it does |
| --- | --- | --- |
| `carddav_timeout_seconds` | 10 | Timeout for one CardDAV write, edit or delete request (1 to 600). |
| `carddav_discovery_timeout_seconds` | 15 | Timeout for the CardDAV requests made while importing contacts (1 to 600). |
| `carddav_read_timeout_seconds` | 5.0 | Read timeout for fetching the address book, which backs compose autocomplete (0.5 to 600). |
| `carddav_connect_timeout_seconds` | 2.0 | Connect timeout for that fetch (0.5 to 600). |
| `contacts_cache_ttl_seconds` | 60 | How long a fetched address book is served from memory before it is fetched again (0 to 86400). |
| `contacts_failure_backoff_seconds` | 120 | After a failed CardDAV fetch, how long the last known contacts are served without retrying (0 to 86400). |
| `contacts_autocomplete_limit` | 10 | Suggestions returned by compose autocomplete (`GET /api/contacts/search`) when the request has no `limit` (1 to 100). A request's `limit` is clamped to 1 to 100. |
| `contacts_shared_book_for_users` | false | Let non-admin users see the shared address book in compose autocomplete. Off: they see only addresses they have sent mail to (and contacts that belong to them). Admins, and single-user mode with login off, always see the shared book. Must be `true` or `false`. |

Compose autocomplete is available to every signed-in user. Each user's suggestions include the addresses they have sent mail to (from **Send** and scheduled or approved sends), which no other user can see. Results are ranked: an exact address first, then a match at the start of the name, a word of the name, or an address (or a word of its local part, such as `smith` in `john.smith@`), then a match anywhere. Within each group, addresses sent to often and recently come first. Accents and case are ignored. Adding, editing, deleting, importing, exporting and clearing contacts, and the CardDAV settings, stay admin only.

## Reminders

Location: **Settings > Reminders > Reminder service** (admins only).

| Setting | Default | What it does |
| --- | --- | --- |
| `reminder_catchup_minutes` | 60 | How many minutes late the server still sends a note reminder it missed, for example because it was down at the due time (0 to 10080). 0 keeps the old 90-second window. Each occurrence is sent once. A repeating reminder that is later than this skips to its next occurrence without being sent. |
| `reminder_scan_interval_seconds` | 60 | How often the shared reminder service scans for due reminders: notes, calendar events and email reply reminders (10 to 3600). A reminder due between two scans goes out on the earlier one. |
| `reminder_receipt_retention_days` | 30 | Days a delivered calendar or email reminder's receipt is kept (1 to 36500). A receipt is what stops the same occurrence going out twice. |
| `reminder_claim_timeout_seconds` | 900 | How long a reminder that started sending but never confirmed (the server stopped mid-send) waits before another scan may send it (30 to 86400). |
| `reminder_synthesis_max_tokens` | 200 | Output budget of the optional AI rewrite of a reminder (`reminder_llm_synthesis`), in tokens (16 to 1000000). Raise it for reasoning models that spend tokens before they answer. |
| `reminder_request_timeout_seconds` | 10 | Timeout for sending a reminder to ntfy or a webhook (1 to 600). |

`reminder_catchup_minutes` applies to note reminders (`action_ping_notes()`). The remaining five settings govern the shared reminder service (`src/reminders/`), which scans and delivers reminders for notes, calendar events and email reply reminders through `dispatch_reminder()` (`src/reminders/delivery.py`).

- A note reminder's time is read in the time zone of the browser that set it. Notes saved before this change use the owner's personal-assistant time zone if one is set, otherwise the server's zone as before. The server moves a repeating reminder to its next occurrence once it has sent it, so repeats keep going with no browser tab open.
- Upcoming calendar and email reminders are listed by `GET /api/reminders/upcoming`. `POST /api/reminders/test` (admin or single-user mode) sends a test reminder with on-screen overrides.
- Email reply reminders live in `email_reply_reminders` (not notes) and are managed via `GET`/`POST /api/email/reminders` and `DELETE /api/email/reminders/{id}`; they fire once and are skipped if the mail index shows `\Answered`. Turning a message into a todo note happens only via `POST /api/email/task-from-message`.

## Scheduled task catch-up

Location: **Settings > Agent Tools > Scheduled tasks**. Both settings apply to time-scheduled tasks only; event, webhook and manual runs always run.

| Setting | Default | What it does |
| --- | --- | --- |
| `task_misfire_grace_seconds` | 604800 (one week) | How late a scheduled run may start, for example after the server was down or asleep (0 to 31536000). A slot that is later than this is not run: the task's history shows a **missed** entry and the task moves on to its next time. A one-off task that is missed this way is marked completed. 0 means no limit: every overdue task still runs once, as before this setting existed. |
| `task_misfire_coalesce` | `latest` | What to do when several slots of a recurring task were missed. `latest` runs the task once to catch up, as before. `all` runs each slot that is still within the grace time, oldest first, one after another; older slots are recorded as missed. |

The default grace time of one week keeps the old catch-up behaviour for every task that repeats at least weekly, because its newest missed slot is always less than a week old. It stops monthly tasks and one-off tasks that are more than a week overdue from running out of context. Each scheduled run also records the slot it served, and the database allows one run per task and slot, so two Odysseus processes sharing a database cannot run the same slot twice.

## Background work while you use Theseus

Opening a page, clicking around or chatting does not stop scheduled tasks. The only thing they share with a chat that needs an order of priority is a local model server, which works on one request at a time:

- A chat (or any other request you are waiting for) goes first. If a background call is using the server, that one call is ended and made again once the server is free. The task it belongs to carries on.
- Background calls to other servers, and to cloud providers, are not affected.
- After `background_model_restarts_max` interruptions the call may finish, and the chat waits for it.
- Pressing **Stop** on a task still ends the whole run.

`ODYSSEUS_LOCAL_MODEL_GATE=false` turns the one-at-a-time rule for local servers off, and the priority with it.

To get the earlier behaviour back, turn on `pause_background_while_active`. These environment variables still work. The first one overrides the setting when it is set; the others only matter while the pause is on.

| Variable | Default | What it does |
| --- | --- | --- |
| `BACKGROUND_TASK_FOREGROUND_GATE` | not set | `true` turns the pause on, `false` turns it off, whatever the setting says. |
| `BACKGROUND_TASK_QUIET_MS` | 1500 | How long the app must be quiet before background work goes on. |
| `BACKGROUND_TASK_BROWSER_ACTIVE_SECONDS` | 45 | How long after its last sign of life a visible browser tab counts as in use. |
| `BACKGROUND_TASK_MAX_WAIT_SECONDS` | 0 | Longest wait for quiet. 0 means no limit. |

## Scheduled task runs

Location: **Settings > Agent Tools > Scheduled tasks**.

| Setting | Default | What it does |
| --- | --- | --- |
| `pause_background_while_active` | off | Stops scheduled tasks when someone opens or uses Theseus, pushes them back by `task_defer_minutes`, and makes other background work wait until the app is quiet. Off, background work keeps running while you use the app. See [Background work while you use Theseus](#background-work-while-you-use-theseus). |
| `background_model_restarts_max` | 3 | How often chats may interrupt one background call to a local model server before that call may finish (0 to 1000). Each restart uses the call's tokens again. 0 means a running background call is never interrupted. |
| `background_model_idle_seconds` | 1.5 | How long a local model server must be free of foreground calls before a background call starts there (0 to 3600). A longer time keeps background work from slipping in between the steps of one agent reply. |
| `task_defer_minutes` | 15 | How many minutes a task is pushed back when `pause_background_while_active` stops it or finds you active at the time it is due, or when its queued run is cancelled (1 to 1440). It used to be a fixed 15 minutes. |
| `scheduled_research_max_rounds` | 8 | Most research rounds a scheduled Deep Research task runs (1 to 20, the same limit as a research run started from the panel). It used to be a fixed 8. The run's time limit is still `research_run_timeout_seconds`. |
| `task_retry_max_attempts` | 0 (off) | How many times a failed scheduled run of an LLM or research task is tried again (0 to 10). Only errors that are likely to pass are retried: a timeout or lost connection, a server error (HTTP 5xx) or a rate limit (HTTP 429). Quota, sign-in, permission and invalid-request errors fail at once. Action tasks, manual runs and event or webhook runs are never retried. Off by default because an LLM task can call tools (for example send an email) before the error, and a retry would do that again. The history shows the failed run as "retrying (attempt n)", and the error notification is only sent once no retry is left. |
| `task_retry_base_seconds` | 60 | Wait before the first retry, in seconds (1 to 86400). Each further retry waits twice as long, give or take 25 % at random so many tasks do not retry at the same moment. A retry that would fall on or after the task's next scheduled time is not made: that time is the retry. |
| `task_retry_max_seconds` | 3600 | Longest wait before one retry, in seconds (1 to 86400). |
| `task_run_retention_days` | 90 | Finished task runs older than this many days are deleted from the history, checked once an hour (0 to 36500). Each task's latest run, and queued or running runs, are always kept. 0 keeps every run forever, as before this setting existed. |

A run that is deferred (for example the skill audit when its model is busy) now stays in the history as a skipped "Deferred — …" entry instead of disappearing.

### Task list urgency weights

Location: the weights button beside the **Tasks** sort menu, shown while the list is sorted by **Urgency**. Saved per user as the preferences `tasks_list_sort` and `tasks_urgency_coefficients` (`PUT /api/prefs/{key}`), not in `data/settings.json`. Each weight is multiplied by a factor from 0 to 1 and the products are added up, as in Taskwarrior; weights run from -100 to 100.

| Weight | Default | Factor |
| --- | --- | --- |
| `due` | 12 | How near the next run is: 0.2 two weeks ahead, 1 a week overdue. |
| `blocking` | 8 | The task starts another task when it finishes. |
| `active` | 4 | A run is queued or running. |
| `age` | 2 | Time since the task was created, up to `ageMaxDays`. |
| `blocked` | -5 | Another task starts this one. |
| `waiting` | -3 | The task is paused. |
| `failed` | 0 | The last run failed. Not part of Taskwarrior. |
| `ageMaxDays` | 365 | Days after which age stops growing (1 to 36500). |

## Editors

Location: **Settings > Appearance > Editors**. Saved on this device (browser storage), because what a device edits smoothly depends on its hardware.

| Setting | Default | What it does |
| --- | --- | --- |
| Source editor | Modern | Modern edits source and Markdown with CodeMirror 6. Classic uses the plain text box, as upstream does. The change applies to open editors straight away. |
| Visual editor | Modern | Modern edits Markdown documents in Visual mode with ProseMirror, which has its own undo history. Classic uses the browser's rich-text editing, as upstream does. Rich-text documents and email always use the classic one. |
| Highlight up to (characters) | 1000000 | Longer documents stay in the modern editor without syntax highlighting, bracket matching and match highlighting. 0 turns highlighting off. |
| Classic editors above (characters) | 20000000 | Longer documents open in the classic source and visual editors. 0 means no limit. |
| Line numbers in Documents | On | Shows the line-number gutter of the modern editor. |
| Highlight the current line | On | Marks the line the cursor is on, in Documents and Notes. |

The find bar's match case, whole word and regular expression buttons are remembered on the device too.

## Outgoing webhooks

Location: **Settings > Integrations > Outgoing webhook delivery** (admins only). Settings are read when a message is first sent, so a change applies to the next event.

| Setting | Default | What it does |
| --- | --- | --- |
| `webhook_delivery_timeout_seconds` | 10 | How long one delivery attempt may take, in seconds (1 to 300). It used to be a fixed 10 seconds. |
| `webhook_retry_max_attempts` | 3 | How many times a failed delivery is tried again after the first attempt (0 to 10; 0 turns retries off, as before this setting existed). Only a server error (HTTP 5xx), a rate limit (HTTP 429), a timeout or a refused or dropped connection is retried; any other 4xx and a URL that fails the private-address check are final. Retries wait in the background, so the chat or task that sent the event is never held up. They stop if the hook is turned off or deleted. Test pings from the webhook settings are never retried. |
| `webhook_retry_base_seconds` | 5 | Wait before the first retry, in seconds (1 to 3600). Each further retry waits twice as long, give or take 25 % at random. A numeric `Retry-After` header on a 429 or 5xx response is honoured when it is longer, up to `webhook_retry_max_seconds`. |
| `webhook_retry_max_seconds` | 300 | Longest wait before one retry, in seconds (1 to 86400). |
| `webhook_delivery_log_max` | 20 | How many delivery attempts each hook keeps in its log (0 to 1000; 0 keeps none). `GET /api/webhooks/{id}/deliveries` lists them newest first: status code, attempt, error snippet, duration, time and `webhook-id`. Only an admin who owns the hook can read it. |

Every delivery is signed the [Standard Webhooks](https://www.standardwebhooks.com/) way when the hook has a secret: `webhook-id` (the same on every retry of one message, so receivers can drop duplicates), `webhook-timestamp` (the attempt's unix time) and `webhook-signature: v1,<base64 HMAC-SHA256 of "{id}.{timestamp}.{body}">`. Receivers should reject timestamps more than five minutes from their clock. A secret that starts with `whsec_` is base64 after the prefix and the decoded bytes are the key, as in the specification. Any other secret, including every secret created before this change, is used as its UTF-8 bytes: with the `standardwebhooks` library, pass `secret.encode()` (bytes), not the string, because the library base64-decodes a string. The old `X-Odysseus-Signature` header (hex HMAC-SHA256 of the body alone, which can be replayed) is still sent unchanged but is deprecated; switch receivers to `webhook-signature`.

## Note version history

Location: **Settings > System > Notes and documents**.

| Setting | Default | What it does |
| --- | --- | --- |
| `note_versions_max` | 50 | Most earlier versions one note keeps (1 to 10000). The oldest go first. |
| `note_versions_max_chars` | 10000000 | Most characters of stored versions one note keeps (1 to 1000000000). The oldest go first. |
| `note_version_max_age_days` | 0 | When not 0, versions older than this many days are dropped the next time the note keeps a new version (0 to 36500). 0 keeps versions however old they are, as before. |
| `note_completion_history_max` | 100 | Finished rounds one repeat-from-completion note keeps in its completion history (0 to 100000). The oldest go first; 0 keeps every round. Read it with `GET /api/notes/{id}/completions`. |
| `note_trash_retention_days` | 30 | Days a deleted note stays in the Trash, with its versions and shares, before it is removed for good (0 to 36500). The sweep runs at startup and every hour. 0 deletes a note at once, as before the Trash. |

Whatever the limits, a note always keeps its newest version and, for each person who changed it, their latest save and the version that save left, so a collaborator cannot push the owner's text out of the history.

Deleting a note (the Notes window, `DELETE /api/notes/{id}`, the CLI or the agent's `manage_notes delete`) moves it to the Trash, hidden from every list, search, share and reminder. The Notes panel's Trash button lists it, with Restore, Delete forever and Empty trash, and shows when each note will be removed for good from this setting. Over HTTP, `GET /api/notes/trash` lists it, `POST /api/notes/{id}/restore` brings a note back, `DELETE /api/notes/{id}/purge` removes it for good, and the agent can `restore` a note it deleted.

## Long pastes in chat

Location: **Settings > System > Notes and documents**.

| Setting | Default | What it does |
| --- | --- | --- |
| `paste_to_document_chars` | 5000 | Text with more characters than this, pasted into the chat box, is attached to the message as a text document (0 to 100000000). 0 keeps every paste in the message, as upstream does. A changed value applies the next time the chat box is focused. |

The model gets all of a pasted document; the inline limit for other attachments does not apply to it. Only the words typed in the message count as the request when Theseus picks tools, so type what you want done, or click the attached document to put its text back in the message.

Pastes always stay in the message in incognito (attachments are stored on the server), in group chat and Compare, after a slash command, and while a reply is being written.

## Document conversion

Location: **Settings > System > Notes and documents**.

| Setting | Default | What it does |
| --- | --- | --- |
| `document_conversion_timeout_seconds` | 120 | How long LibreOffice may take to convert a document's preserved original upload (DOCX to PDF, PDF to DOCX) before the request fails with a timeout (5 to 3600). It used to be a fixed 120 seconds; slow hosts and large files may need more. |

## Calendar

Location: **Settings > Integrations > Calendar sync and quick add** (admins only). Each used to be a fixed value equal to its default.

| Setting | Default | What it does |
| --- | --- | --- |
| `caldav_sync_lookback_days` | 90 | How many days before today a CalDAV pull asks the server for (0 to 3650). Pulled events older than the window are kept, not pruned. |
| `caldav_sync_lookahead_days` | 365 | How many days after today a CalDAV pull asks the server for (1 to 3650). |
| `calendar_rrule_expansion_limit` | 1000 | Most occurrences one recurring event expands to in one listed range (1 to 100000). Occurrences past it are marked `truncated`. |
| `caldav_timeout_seconds` | 8 | Timeout of the request that tests a CalDAV connection in Settings (1 to 300). |
| `calendar_event_parse_timeout_seconds` | 20 | Timeout of the model call that turns quick-add text into an event (1 to 3600), scaled for local models like other quick calls. |
| `calendar_event_parse_max_tokens` | 512 | Answer budget of that call (64 to 1000000). As for every model call, it is lowered to the model's reported maximum output and the reasoning reserve (`reasoning_token_reserve`) is added on top. |

Event reminders map to iCalendar alarms both ways. A CalDAV pull or ICS import reads one `VALARM` of the event into its reminder: the alarm Odysseus wrote (marked `X-ODYSSEUS-REMINDER`) if there is one, otherwise the earliest display or sound alarm set relative to the start. Alarms at a fixed time, alarms relative to the end and email alarms are kept but not shown. Changing or clearing the reminder in Odysseus updates, adds or removes only that one alarm when the event is written back to the server or exported; every other alarm stays. If you clear a reminder on an event that has several alarms, the next one becomes the reminder after the next pull. A reminder changed on the server while the same event has an unpushed edit here follows the usual conflict rule: the server copy wins.

Calendar reminders are delivered by the shared reminder service (`src/reminders/` and `src/calendar_reminders.py`) directly from each event's `reminder_minutes` column, with no note created. Recurring events are expanded over the scan window so each occurrence reminds and only the next upcoming one is pending; floating and all-day events are read in the owner's time zone (their assistant's time zone, falling back to the server's zone). On startup, `_migrate_calendar_reminder_notes()` moves app-generated calendar reminder notes onto their event and deletes them; hand-edited notes (extra text, version history, or shares) are kept as ordinary notes with their own due date.

## Older private certificates

| Setting | Default | Where | What it does |
|---|---|---|---|
| `tls_legacy_certificate_servers` | `[]` | Settings > Integrations > Older private certificates (admins) | `host:port` of servers whose certificate may lack the fields the strict checks require. Other servers are checked strictly. See [Strict checks and older certificates](../tls-trust.md#strict-checks-and-older-certificates). The agent cannot change it. |

## Runtime behaviour

Settings live in **Settings > Agent Tools > Runtime behaviour** (`data/settings.json` or `PUT /api/settings`, admin only). Numbers outside the documented range are clamped. Startup migration guards (`ODYSSEUS_ALLOW_DB_DOWNGRADE`, `ODYSSEUS_ALLOW_FAILED_MIGRATIONS`) are environment variables documented in [website/configuration-reference.md](../../website/configuration-reference.md).

| Setting | Default | What it does |
| --- | --- | --- |
| `agent_run_event_buffer_max` | 200000 | Stream events kept per running chat turn for reconnecting-tab replay (0 to 10000000; 0 = unlimited). Older events are dropped and replay is flagged as incomplete. |
| `tool_output_store_max_mb` | 256 | Disk space for full text of truncated tool results readable via `read_tool_output` (0 to 8192; 0 = off). Oldest removed first. |
| `tool_output_store_ttl_minutes` | 1440 | Minutes full text of a truncated tool result is kept after it was last read (5 to 10080). |
| `context_record_enabled` | true | Keep a record of what each chat and agent request held and what was left out: references, sizes, hashes and the provider's token counts, not the text. Temporary chats are never recorded. |
| `context_record_full_text` | false | Also save the available history, first and latest offered messages, prepared and rendered messages, provider request and web search query for owner-scoped inspection. Common secrets and recognized inline media are removed; other private content can remain. Records follow the context-record retention limits. |
| `context_record_days` | 30 | Days a request record is kept (1 to 3650). Deleting a chat or an account removes its records at once. Deleting one message of a chat does not. |
| `context_record_trace_days` | 7 | Days the step-by-step part of a record is kept: searches, trimming and timings (1 to 3650). |
| `context_record_max_mb` | 256 | Disk space for request records in `data/context_records.db` (1 to 102400). Oldest removed first. |
| `failover_on_invalid_request` | false | On HTTP 400/422 errors that are not auth, missing-model, or unsupported-parameter errors, try the next fallback model instead of surfacing the error. |
| `log_prompt_part_sizes` | false | Log byte and estimated-token sizes of each request part at INFO (never logs text). Off: DEBUG only. |
| `volatile_context_placement` | `before_history` | Where recalled memory, retrieved documents, web results and notes are placed. Choices: `before_history` (before conversation; invalidates cached history prefix on change), `before_latest_user` (keeps prefix stable for prompt caching). |
| `task_webhook_queue_max` | 10 | Webhook triggers queued per task while it is running (0 to 100; 0 = refuse with HTTP 409). Oldest is dropped when full. |
| `task_webhook_debounce_seconds` | 30 | Window in seconds during which repeat webhook deliveries with the same delivery ID or identical body are ignored (0 to 3600; 0 = off). |
| `task_webhook_payload_max_chars` | 16000 | Longest webhook request body passed to a task that opted in (0 to 1048576; 0 = off). Longer bodies are truncated. |
| `task_precheck_timeout_seconds` | 60 | Time limit for a task pre-run check before the run is recorded as an error (1 to 3600). |
| `handoff_window_fraction` | 0.30 | Largest share of the target model's context window a handoff note between harnesses may use (0.05 to 0.90). |
| `handoff_max_tokens` | 100000 | Hard cap on the size of a handoff note, in tokens (1000 to 1000000). |
| `handoff_reserve_fraction` | 0.35 | Share of the context window kept free for the next message and reply when sizing a handoff note (0.0 to 0.90). |
| `model_limit_overrides` | `{}` | JSON map of model ID to fixed context window or max output (for example `{"model-id": {"context_window": 131072}}`; a bare number means context window), overriding what the provider reports. |
| `context_window_unlocked` | false | Allow a per-model context window to exceed the ceiling reported by the provider or catalog. |
| `workspace_savepoints_enabled` | false | Snapshot the workspace git repository at each agent turn start and end as private refs (including non-ignored untracked files) so turn changes can be reviewed and undone. |
| `savepoint_max_file_mb` | 5 | Largest file included in a savepoint (0.01 to 2048 MB). Larger files are skipped and reported. |
| `savepoint_max_total_mb` | 200 | Maximum total size of a savepoint (1 to 102400 MB). Capture stops here and the savepoint is marked incomplete. |
| `savepoint_keep_per_session` | 50 | Number of turn savepoints kept per session (1 to 10000). Older refs are deleted. |
| `savepoint_git_timeout_seconds` | 30 | Time limit for each git command run by a savepoint (1 to 3600 seconds). |
| `db_migration_backups_keep` | 3 | Copies of the database kept before schema migrations run (0 to 100; 0 = off). Older copies are deleted. |

### On-demand skill injection

Saved per user via `PUT /api/prefs/{key}` (not in `data/settings.json`).

| Preference | Default | What it does |
| --- | --- | --- |
| `skill_auto_inject` | `false` | When `false` (default), agent turns keep the skill index and `manage_skills` tool available (when `_owner_skills` is non-empty) so the model can inspect eligible names (`list` with `names_only=true`; eligible drafts are marked `(draft)`, and an ineligible-only library returns `"No eligible skills available."`) and load procedures on demand (`view`). Automatic relevance-based procedure injection and skill-based toolset expansion stay off. Explicit `active_skills` activation still injects the requested skill, subject to the existing skill eligibility gate. Set to `true` to opt back in to both automatic relevance-based procedure injection and skill-based toolset expansion. Parsed fail-closed in `src/agent_loop.py` (`_skill_auto_inject_enabled`): booleans and whitespace-trimmed, case-insensitive strings in `TRUTHY_VALUES` (`1`, `true`, `yes`, `on` in `src/flag_values.py`, via `raw.strip().lower() in TRUTHY_VALUES`) enable it; any other value (including non-boolean integers such as `1`) evaluates to `false`. |

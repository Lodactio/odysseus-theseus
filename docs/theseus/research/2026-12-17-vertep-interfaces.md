# Vertep host interfaces and their server contracts

**2026-12-17 · Research only.** Read-only source traces of [Molfar.Vertep at cb177d6](https://github.com/MolfarWav/Molfar.Vertep/tree/cb177d65df5a4760213d84b676a162b982be6a6d) against [Theseus at ed0bce8](https://github.com/Lodactio/odysseus-theseus/tree/ed0bce8e3540c901faa444c36a05004cc5de9580). Vertep paths start at the host root. `client/src` owns the shell and `client-agent/src` owns the built-in agent. The separately installed Roleplay application is outside this audit. No live provider calls, usability sessions or viewport tests were performed.

The most useful interaction is answering **“Why did this particular reply come out that way?”** Vertep lets a user examine which inputs made it into a request, which caller supplied model settings and whether a repeated prefix received cache credit. Theseus already has context inventory and model-route information. The gap between those two views is an individual model call. The following comparisons propose evidence to expose through existing interfaces if authorized. No redesign is assumed.

## VUI1–3 · Work backward from a reply

### VUI1. Open a request and find the text responsible

A request row has a source, timing, estimated context share and status. Opening it gives system, tools and messages their own portions of the context bar. The source table groups parts by kind. Picking a part marks its text and can expand a long block. Omitted content, variables and unassigned overhead have distinct representations. This lets someone investigating a missing instruction distinguish an explicit omission from text the inspector could not locate.

- **Presentation.** `client-agent/src/Inspector.tsx:52-60,72-154`, `client-agent/src/inspector-sources.tsx:50-109,130-209,211-250`.
- **Capture.** `src/inspector.ts:16-22,77-111,138-186,190-215` keeps the newest 50 entries per user in memory. It estimates before clipping, represents images and tool calls in text, and stores tool names and sizes. System and ordinary text limits are 200,000 and 50,000 characters. `src/server/app.ts:3243-3254` serves summaries, one detail or a clear action scoped to the user. A detail can expire while its row is open.
- **Attribution.** `src/prompt-sources.ts:13-45,142-174,207-245` carries labels outside the provider prompt. Insertions can be inferred by comparing text before and after hooks. The locator searches unclaimed ranges forward, retries longer strings from the start and handles short whole messages specially. Identical or rewritten text can defeat attribution. An unmatched source is weak evidence of omission. Clipped text also limits replay.

**Theseus fit.** `routes/session_routes.py:1730-1764` verifies session ownership and limits host-path visibility. `static/js/chatRenderer.js:1153-1168,1226-1236` uses session context information. Keep this inventory. Link an authorized, redacted call record to the response and round already distinguished by `static/js/chatModelProvenance.js:1-29`. Use exact ranges when an adapter supplies them. Label recovered matches as inferred. Include a visible expired state. Cap stored bytes as well as item count, and filter sensitive values before retention. A user's ability to see an inventory need not imply access to every source's text.

### VUI2. Explain which setting won

The model panel maintains independent forms for chat, plugin, individual plugin and built-in agent callers. An unchecked field can be absent, which differs from sending a numeric zero. The server validates blocks and offers a preview endpoint that runs the parameter merge with selected proposed request values. The merge tracks origin and can prefer the request over the model. A preview can only cover the request fields passed to it.

**Evidence.** `client/src/model-panel.tsx:118-158,170-205,429-462`, `src/model-params.ts:1-6,73-136,285-339`, `src/server/app.ts:1581-1602`. The effective endpoint is a server facility. Its existence alone does not establish that every host settings control renders its result.

**Theseus fit.** `static/js/settings/modelDefaults.js:1-25` documents account versus server scope and serialized saves. Keep those scopes separate from the caller and request. For a next-turn preview, return the effective value, winning source and any unsupported override from the same resolver generation uses. After a fallback, show the model that actually answered alongside its recorded values. Avoid making the browser reconstruct the precedence rules.

### VUI3. Check the prompt cache deliberately

The model panel explains that the test sends roughly 2,500 tokens two or three times before the user starts it. It distinguishes a reported hit, no observed hit and missing counts, with elapsed times. The server runs the calls sequentially and retries once if the second reports prompt tokens without a cache read. **The UI can label a third-call hit as a second-call hit.** The server overwrites `second` with the last attempt and returns `calls`. The result text still names the second call.

**Evidence.** `client/src/model-panel.tsx:575-609`, `src/server/app.ts:1716`, `src/cache-probe.ts:25-29,59-63,81-92`.

**Theseus fit.** Attach a voluntary diagnostic to a selected endpoint/model. Keep each attempt's usage, route and timing. Disclose billable calls and distinguish provider silence from zero. A synthetic prefix hit says little about an actual session whose leading instructions change every turn. Pair this with VUI1 before attributing a miss to a provider.

## VUI4–6 · Set up, navigate and edit

| Interaction | What happens and where | What Theseus could use |
| --- | --- | --- |
| VUI4 · First account | The form accepts the setup link fragment, a pasted link or a bare code. It removes the fragment after success and preserves input on error. The server checks first-run state and the token, then consumes it. `client/src/App.tsx:1340-1378`, `src/server/app.ts:1109-1135`. | `routes/auth_routes.py:153-171` already checks account state, rate and input. A link or code handoff could connect a headless install to a phone. Evaluate operator recovery and expired links before changing setup policy. |
| VUI5 · Go straight to the relevant setting | Legacy “models” links resolve to Connections. The caller can specify a model. At widths up to 767 px the named section opens directly with separate Back and Close actions. Desktop uses a sidebar. Tours skip unavailable targets and model-setup steps when connected. Leaving a tour early keeps it unfinished. `client/src/settings.tsx:104-113,134-166,258-278,1758-1768,1874-1879`, `client/src/guide/guide-host.tsx:107-132`. | Use the current registry and reveal logic in `static/js/settings/search.js:1-15` for actionable errors. A model error should resolve to an accessible section and specific connection. Preserve the originating draft when returning. Keep a fallback when a model has disappeared. |
| VUI6 · Edit agent instructions | Current text, default and unsaved draft are distinct. Save clears the draft after success. Reset asks for confirmation and promises workspace history. The backend validates 32,000 characters, writes the file, attempts a Git commit and evicts cached agents. Commit failure is swallowed. A successful write therefore does not prove recoverable history. `client/src/settings.tsx:809-842,856-875`, `src/server/app.ts:3935-3959`. | Follow the scope-aware loading precedent in `static/js/settings/writingStyle.js:7-25` while keeping document style separate from agent instructions. A versioned editor should report saved text, history status and the turn where the change takes effect separately. Test a failed version write and a stale second editor. |

## VUI7–9 · Work in several places without losing the current chat

**VUI7 · State what changes on the next send.** The run bar groups mode, model, location, reasoning and permissions. It substitutes a compact control on phones and explicitly says changes apply to the next message while a run is active (`client-agent/src/RunBar.tsx:13-36,136-160`). Theseus could retain a fixed record of the live round's settings while the composer edits the next round. An in-flight route change still belongs to the existing model-provenance event, independently of edits to the composer.

**VUI8 · Make a waiting question discoverable outside its chat.** The agent client folds stream events into parked runs. It prioritizes waiting over running over unseen completion, excluding archived and current sessions. Up to three chips open the relevant chats, with an overflow count and accessible labels. The shell separately receives an agent question and can show a popup when another app has focus (`client-agent/src/parallel.ts:9-19,34-81`, `client-agent/src/OtherChats.tsx:10-53`, `client/src/App.tsx:334-357,793-822`). The chip is especially useful when the session list is behind a phone drawer.

Theseus already renders durable question cards and reconstructs unresolved questions on replay (`static/js/chatRenderer.js:3091-3104,3286-3296,3459`, `static/js/chat.js:6998`). Derive pending status from that same question ID. A dismissal should hide a notification only. Resolving a question elsewhere should clear it across devices. Avoid using a browser's parked transcript as the authoritative record after reconnect.

**VUI9 · Keep a work surface beside the agent.** The shell remembers tabs, active tab and a pinned app, reconciles removed apps on reload and can place the agent next to a live app. The launcher exposes a read-only file tree. A bridge allows background notifications but requires a visible active or pinned app for navigation and drafting. The draft path is throttled and passes text to the agent as a draft (`client/src/App.tsx:175-182,224-254,418-450,534-542,663-670,1863-1880`). These are separate capabilities. Opening a document, suggesting a prompt and running it should each have their own contract. Keep access checks on the server even if the shell suppresses unavailable actions.

## VUI10–11 · Failure and recovery

**VUI10 · Tell the user what is still usable.** A build card distinguishes a first build with no result from a failed refresh with a last good version underneath. It displays up to six errors, with Dismiss and Ask Molfar actions. The failure prompt clips text to 4,000 characters. A separate bug report shows details, can prepare an issue, and explains manual screenshot attachment on phones (`client/src/App.tsx:1266-1309`, `client/src/bug-report.tsx:126-184,239-262`). Treat diagnostic text as untrusted and editable before sharing. Theseus already distinguishes terminal provider errors from retryable transport failures (`static/js/chatStreamErrors.js:1-23`) and flags duplicate side effects in `static/js/chat.js:6386-6399`. Extend the error response with the last confirmed state, any ambiguous action and safe recovery options. A failure after a tool write needs a different action from a failed connection before dispatch.

**VUI11 · Name what Undo can reverse.** A per-run report enumerates checkpoints and eligible new memories, warns about later runs and excludes replaced memories from forgetting. App restoration and forgetting occur sequentially. The backend checks checkpoint ownership by app and accepts named data files and expected hashes. A memory error can arrive after a successful restore (`client-agent/src/RunReport.tsx:29-59`, `src/server/app.ts:3771-3776,3799-3816`). Theseus should distinguish transcript deletion (`static/js/chat.js:7429`) from reversing side effects. Have each adapter declare reversible changes and return item-level outcomes. External messages, deliveries and unrelated later edits need explicit treatment. A single success badge would conceal partial recovery.

## Evaluation order

| Priority | Exercise | Passing observation |
| --- | --- | --- |
| 1 | Two identical source strings, one omitted source, clipped tool output and a fallback model | The actual round is identifiable. Uncertain attribution, missing content and observed usage remain distinct. |
| 2 | A zero-valued override, an omitted value and a cache hit on attempt three | Preview and recorded settings explain their origins. The diagnostic credits the correct attempt. |
| 3 | At 390 px, leave a running chat, receive a question, open model setup and return | The draft survives and the pending question opens the correct session. Answering from another client clears its status. |
| 4 | Fail a history commit, then partially restore a run after a later edit | Saved, versioned, skipped and failed outcomes are individually visible. No automatic replay of actions with unknown effects. |

The [frontend responsibility audit](2026-12-16-frontend-responsibility-audit.md) is the relevant ownership reference. The backend can supply resolved values, source attribution, pending questions and recovery outcomes while each client chooses appropriate navigation and disclosure for its screen.

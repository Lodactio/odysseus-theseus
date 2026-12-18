# Marinara Engine • Interface patterns worth borrowing

2026-12-17 • [Marinara 2.5.3](https://github.com/Pasta-Devs/Marinara-Engine/tree/743be3a04298f1286cf2120dda72fd12ec5badc5) compared with [Theseus dev](https://github.com/Lodactio/odysseus-theseus/tree/ed0bce8e3540c901faa444c36a05004cc5de9580). [Related architecture study](2026-12-17-marinara-patterns-for-theseus.md). This is a source review of interface behavior. No UI was changed, launched or usability-tested. Client paths start at `packages/client/src/`, server paths at `packages/server/src/`. Theseus paths start at repository root.

## I1. Let the user answer “what did the model actually see?”

**First choice for Theseus.** Start on the reply being investigated. Let the user switch from the saved request for that reply to today's rebuilt preview. An edited instruction, a new summary or a hidden turn can make those views differ legitimately. Display the origin of each view prominently. A missing historical capture should stay visibly unavailable.

Marinara distinguishes exact text, live preview, raw messages and generic preview. The modal keeps the original separate from a newly requested view and a test view. It provides search and navigation through matches, collapsible sections and token estimates. Reported input, the last request, aggregate turn usage, cached reads and cache writes have distinct labels. A user debugging an expensive tool loop can distinguish a large prompt from repeated requests.

- Client evidence spans `components/chat/PeekPromptModal.tsx:80-90,469-510,655-721,1105-1156`. The display also parses markup and groups roles (208-268,402-469). Those inferred boundaries may differ from the model's message structure.
- Server evidence in `routes/generate/prompt-preview.ts:10-45` shows preview callers forwarding to the dry-run route with injection flags. A rebuilt preview describes current inputs. It cannot reconstruct an uncaptured historical request.
- Theseus already forwards `model_request_snapshot` in `routes/chat_routes.py:4952` and classifies prompt material in `src/prompt_footprint.py:181-207`. Keep capture opt-in. Have the backend label exactness, request ordinal, source ranges, omissions and usage units. Let the browser handle disclosure, search and copy. Preserve message order in a plain view. Never infer authoritative boundaries solely from XML-looking text inside a message.

**Acceptance check.** Capture a two-call turn, change the system instructions and inspect it again. Historical text stays stable, the preview changes, and the user can distinguish the second call's input count from the sum. With capture off, only permitted diagnostics appear.

## I2. Put the effective value and its source next to the editor

A blank override can mean inheritance, a disabled field may be omitted, and a provider policy can suppress a value already saved. Showing all three as a blank box makes the user guess which setting wins.

Marinara asks the server for the parameters of a specific connection and optional chat. The query tracks chat metadata and connection and preset revisions. Random routing and the local sidecar are excluded. The chat editor requests the preview when its content is visible, offers retry on failure and passes the result into the shared field editor. The field helper formats the winning source.

- Client evidence includes `hooks/use-effective-generation-parameters.ts:7-38`, `features/chat-settings/sections/AdvancedParametersSection.tsx:113-124,248-263` and `components/ui/GenerationParametersEditor.tsx:309-341`.
- Server `routes/generate/parameter-preview-route.ts:26-73,117-149` uses the generation resolver on stored settings and returns inherited values alongside effective value, source and enabled state. It does not assemble a full prompt or call a model.
- Theseus already exposes a temperature override and source in `static/js/sessionTemperature.js:3-29` and the origin of automatic context in `static/js/settings/modelCustomization.js:15-26,45-60`. Apply that convention to output limits, reasoning and other controls. Keep server precedence authoritative. Distinguish a draft from a saved preview, and avoid writing inherited defaults back as overrides.

**Acceptance check.** Set an explicit zero, clear it, then select a provider that suppresses the field. The display should explain each transition and the emitted request should agree. During a routing change a stale answer must not describe the new model.

## I3. Diagnose the address and the key separately during setup

Marinara splits one access check into two field states. A server can be reachable while credentials are rejected. Busy, blocked, unanswered and unsupported checks have distinct paths. The hook waits 600 ms after changes, hides the previous answer while checking and provides recheck. The account editor can test an existing credential without returning it to the browser.

- Client `hooks/use-connections.ts:305-345` and `components/connections/AccessCheck.tsx:14-52,87-104`.
- Server `routes/connections.routes.ts:2000-2045` rate-limits checks, resolves the stored account and only reuses its saved key when the normalized address matches. Its timeout stops waiting for discovery but may leave the underlying operation running.
- **Borrow the field feedback with two changes.** Avoid including a typed credential in the browser query key as the studied hook does. Use an ephemeral edit revision. Require a deliberate check before sending a newly typed key to a changed destination, and propagate cancellation through discovery. A successful catalogue lookup still leaves actual inference unverified.

The onboarding tour opens the relevant panel, centers its card on mobile or if a target is missing and commits the documentation language only on final confirmation (`components/onboarding/OnboardingTutorial.tsx:674-729,758-768`). For Theseus, make setup help reopen the existing control that needs attention. A skipped tour should leave the user's configuration untouched. Automatic panel movement can disorient users, so preserve their prior location.

## I4. Preserve routing failures on the reply and make errors recoverable

Marinara attaches a compact marker to replies produced by fallback. A focusable tooltip explains the failed route even after a transient notification disappears (`components/chat/GenerationFallbackMarker.tsx:6-25`). The connection error dialog separately gives a short failure indicator room for detailed, selectable text. After a 1.5-second clipboard timeout it falls back to selection and a manual copy path (`components/connections/ErrorDetailsDialog.tsx:1-54`).

Theseus already distinguishes requested and actual model and endpoint per response or round (`static/js/chatModelProvenance.js:1-42`). Use those facts for a persistent route explanation accessible by touch, keyboard and pointer. Offer a sanitized diagnostic copy containing attempted route, status, stage and request identifier. Exclude secret-bearing URLs, raw provider bodies and prompt text. Preserve the terminal versus recoverable error distinction in `static/js/chatStreamErrors.js:1-23`. Copying diagnostics must never trigger another model call.

## I5. Show where a long session forked without downloading every transcript

The server groups message outlines by chat, derives branch shapes and fetches contents for fork and tip labels. Snippets are bounded at 80 characters (`services/chat-branch-graph.ts:13-20,26-80`). The browser intersects the group and graph responses to avoid drawing stale members, measures available space on resize, marks the current lane and exposes expandable runs and accessible point labels (`components/chat/ChatBranchGraphWindow.tsx:90-100,133-180,262-290,490-550`).

Theseus can already fork and switch sessions through `static/js/slashCommands.js:1105-1120`. First verify durable parent and fork-message IDs on creation. Add an optional branch browser only for related sessions. Derive lineage and permission-filtered labels on the server, leave geometry and expansion to the client. A compact list of fork points should remain usable on phones. Outlines still grow with total message count. Test a long shared history before deciding whether to page or aggregate them. Never guess ancestry from matching prose.

## I6. Search broadly but make Enter predictable

Marinara records command use, adds recency and frequency to ranking and applies a separate rule for the prominent suggestion. Except for explicitly pinned results, a candidate must meet a score threshold and match the start of its visible name or a word in it. A hidden synonym alone cannot take the top position. An already leading result is not duplicated (`lib/command-center.ts:543-577,633-659`).

Theseus has fuzzy slash-command matching at `static/js/slashCommands.js:6296`. Search across actions and settings could reuse existing command IDs. Keep exact visible matches ahead of learned preferences and show the destination before execution. For example, a search for “model” can surface model settings through a synonym, but a frequently used unrelated action should never silently acquire the Enter key. Destructive actions retain their own confirmation rules.

## Suggested evaluation order

Test the request inspector and setting provenance first. They share server evidence and make later routing and setup work easier to verify. Next test setup checks and persistent fallback explanations on a phone with clipboard permissions denied. Evaluate branch navigation and command ranking separately on long-lived workspaces. Track whether users identify the right request, winning setting or branch without sending another inference request. These priorities are proposals, not measured usability outcomes.

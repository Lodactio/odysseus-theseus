# The Lazy Inn — interface features worth borrowing for Theseus

2026-12-17 · [The Lazy Inn 1714a906](https://github.com/thelazyinn/thelazyinn/tree/1714a906e8de536ae82fb5e5c42f2c7ccb3197f7) · [Theseus ed0bce8](https://github.com/Lodactio/odysseus-theseus/tree/ed0bce8e3540c901faa444c36a05004cc5de9580) · [Research scope and licenses](2026-12-17-thelazyinn-patterns-for-theseus.md)

Read-only comparison of component code, request handlers and Theseus's existing controls. Short Lazy Inn paths below start at `apps/inn/src/screens/`. Other paths begin at the indicated repository root. The interaction sequences are inferred from source. No usability test, browser run or interface change was performed.

## I1. Let someone investigate a context problem from the chat

**First choice for Theseus.** Someone asks why an assistant forgot an earlier decision. The existing context ring is a natural place to answer three different questions.

| Question | The Lazy Inn interaction and evidence | Adaptation to Theseus |
| --- | --- | --- |
| What will fit next? | The ring opens a sheet with used versus available input, a near-full warning, an explicit unknown-window warning, largest contributors first and a conditional next-message cost estimate. See `story/MemoryGauge.tsx:8-41`, `story/MemorySheet.tsx:55-109`. | Preserve the existing overall percentage. Separately label the input budget after output reserve. Surface tool schemas, attached documents, history and memory contributions from the server. |
| Where does the visible history begin for the model? | The sheet describes the message-level start control. A flag sits immediately above the matching message in the scrollback. See `story/MemorySheet.tsx:112-141`, `story/MessageList.tsx:106-123`. | Mark the first verbatim turn where the history is contiguous. For summarized or selectively retrieved history, show the covered range and distinguish summaries from direct quotes. A single line would be misleading when there are gaps. |
| What did the previous request contain? | The inspector loads the last send on demand, labels the connection and model, and lists ordered parts, approximate sizes, picture counts, contributors, editors, skipped changes and removals. See `story/PromptInspector.tsx:27-37,56-130`. | Bind inspection to a run, attempt and model round. Expose redacted metadata by default. When capture is unavailable, say so. A recalculated estimate cannot establish what a prior request contained. |

Theseus already has a context ring and popup with memory, skill, thinking, generation and compaction controls (`static/js/chat.js:583-621,713-859,881-965`). Its `src/prompt_footprint.py:181-225` counts tool schemas as well as messages. The useful addition is the path from one surprising number to the contributing material and an appropriate action. For example, when tool definitions dominate, trimming the conversation might save very little.

**Limits to carry into the design.** The Lazy Inn's ring saturates at 100%. Keep the excess token count visible when over budget. Its copy operation exports roles and text only. Its saved record is replaced by chat ID (`packages/core/src/engine/turns.ts:1529-1547`), so the inspector cannot reconstruct every tool round. Label exports by what they contain and retain Theseus's opt-in handling of sensitive prompts. See [M4–M9](2026-12-17-thelazyinn-context-and-memory.md) for the distinction between what triggered retrieval and what survived the final fit.

## I2. Give a failed reply the right recovery action

`story/ReplyProblem.tsx:7-77` renders an inline alert, help and optional provider detail. Only the latest failure exposes actions. A truncated answer can continue, a missing model can open the picker, and storage exhaustion can offer **Save again**. That last button has a precise meaning. The core retries pending database statements without starting generation again (`packages/core/src/engine/turns.ts:597-603,1572-1578`). The statements reside in memory, so the same guarantee does not extend across restart.

Theseus's `static/js/chatStreamErrors.js:1-23` already distinguishes terminal stream errors from connection-class failures. Use the backend run and effect record to narrow the available next actions further.

| Known state | Action to offer | Guard |
| --- | --- | --- |
| Reply exists, local write failed | Retry saving | Verify the pending output ID. Issue zero new model calls. |
| Stream disconnected, run still active | Reconnect | Resume from the last received event sequence. Warn if replay is incomplete. |
| Model reached its length limit | Continue | Explain that continuing spends tokens and creates a new request. |
| Tool may already have changed an external system | Inspect outcome | Consult the effect log before exposing any operation that could repeat the action. |

These are proposed actions. Theseus already exposes replay-window information in `src/agent_runs.py:190-208` and interrupted-effect recovery in `src/agent_runtime/effect_log.py:498`. A generic retry button beside a known save failure invites duplicate work. Prefer one specific primary action and bind it to the failed attempt.

## I3. Make configuration scope and reset behavior visible

- **Resume setup.** `settings/WelcomeScreen.tsx:24-68,228-245` derives the active step from model selection and a locally remembered choice to skip. Users can explore before creating content. Theseus already offers guided endpoint setup in `static/js/slashCommands.js:665-698,738-782`. Resume from server-confirmed configuration and make dismissal a separate preference. A skipped connection should never count as a working connection.
- **Separate saved from verified.** `settings/ConnectionForm.tsx:69-104,191-225,245-288` saves a connection, clears the typed secret and then tests it. It gives local-server hints and reports a model count on success. A failed test can leave a saved entry. Show saved, reachable, listed models and successful generation as separate facts. Theseus's setup path requests a model list and conditionally skips probing. Browser CORS advice belongs only where the browser contacts the service directly.
- **Keep manual selection possible.** `settings/ModelPicker.tsx:128-145,181-236` distinguishes no compatible connection, no listed models and no search match. It offers refresh and, when eligible, a typed ID explicitly marked unlisted. Keep Theseus's offline indicators and ability to try an offline endpoint (`static/js/modelPicker.js:284-319,484-487`). An unlisted model and an unreachable server need different help.
- **Reset one field.** `story/ReplySettings.tsx:13-42,46-94` labels story scope, retains a custom length outside the menu and removes an override when reset. Its displayed default temperature falls back to 1 locally, while the core can inherit a different model value (`packages/core/src/engine/prompt.ts:134-144`). Theseus's popup already uses an effective temperature and a special slider position for no override (`static/js/chat.js:873-888`). Ask the core for value, source, limit and reset result. Show a label such as “0.7 from model profile” when that is the actual source.

## I4. Preserve work while navigating and comparing

| Feature | Evidence | What to borrow and where to be careful |
| --- | --- | --- |
| Compare alternate responses | `story/Versions.tsx:21-66` shows a version count, accessible previous/next labels and a distinct continuation action. The last forward control becomes generation when allowed. | Theseus already warns before destructive truncation and offers a session fork (`static/js/chat.js:7415-7456`). Connect related attempts for browsing. Keep paid generation separate from navigation so pressing Next cannot inadvertently rerun a tool. |
| Preserve the reading position | `story/MessageList.tsx:38-91` restores scroll position using the height change after older rows load and can center a specific message ID. | Use stable message anchors when jumping from an inspector to its source. Test with images that change height after loading. A one-time height delta can drift. |
| Recover a rejected send | `story/Composer.tsx:165-178` restores original text and attachments only into empty fields. Lines 239–260 handle menu keys and guard ordinary Enter submission during IME composition. | Theseus already retains failed uploads (`static/js/chat.js:2716-2723`). Restore text and files as one recoverable draft if the user has begun a new message. Independent restoration can pair an old attachment with new words. |
| Edit simple fields or the full preset | `library/PresetTextEditor.tsx:48-98,147-163,201-219` protects built-ins, separates applying JSON from saving and allows reloading from the editor. `library/draft.ts:5-27,45-72` keeps an in-memory draft and prompts before leaving. | Theseus gathers system text and injection settings in `static/js/presets.js:469-485,790-830`. Offer a validated structured view over the same draft. Validate the schema before replacing editor state. A JSON parse followed by a type cast only verifies syntax. The in-memory guard cannot recover a crashed tab. |

## I5. Keep the browser responsible for interaction

The Lazy Inn is a local application. Its React layer instantiates an engine and derives request and result types from the core (`apps/inn/src/lib/engine.ts:13-38`). Its shared query hook keys results by request and input, rejects late responses by sequence, keeps same-input data visible during reload and refetches on watched change categories (lines 48–96). The memory hook separately delays measurement by 500 ms and ignores superseded completions (`story/useMemory.ts:8-24`).

Theseus already guards context-header updates by sequence (`static/js/chat.js:1158-1188`). Generalize that practice across inspectors and settings with a shared request contract. Scope invalidation to workspace, session and attempt. Category-only updates can refresh unrelated views. Keep measurements, permission checks, model defaults and recovery eligibility in backend services. Leave focus, scrolling, dirty-form prompts and keyboard handling in the client. This aligns with the [frontend responsibility audit](2026-12-16-frontend-responsibility-audit.md).

**First acceptance exercise.** Open a long session, switch to another while measurement is pending, then inspect an earlier attempt after changing the current model. The first session's late result must stay out of the second. The previous attempt must still identify its original model. A save-only retry must leave the inference and tool-call counts unchanged.

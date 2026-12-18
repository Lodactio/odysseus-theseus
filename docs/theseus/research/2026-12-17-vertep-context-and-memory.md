# Molfar Vertep — builder context and reviewed memory

2026-12-17 · [Research map](2026-12-17-vertep-patterns-for-theseus.md) · [Host cb177d6](https://github.com/MolfarWav/Molfar.Vertep/tree/cb177d65df5a4760213d84b676a162b982be6a6d/src/agent) · Static inspection only.

Paths without a prefix refer to the host's `src/agent/`. The separate [Roleplay study](2026-12-17-vertep-roleplay.md) covers story memory.
The distinction matters when the same model edits a roleplay app and later speaks as a character. The two requests have different tool surfaces, histories and triggers for spending more tokens.

## C1–C4. What goes into an agent step

| ID | Stage | Implementation |
| --- | --- | --- |
| C1 | Prompt | Auto selects a lighter prompt when the window is unknown or at most 32,000 tokens. Forced on and off exist. The compact path still adds app names, notes and persona. See `small-window.ts:18–40` and `agent.ts:627–665,1945–1952`. |
| C2 | Tool discovery | Small mode includes ungrouped tools and unlocked groups. Full mode initially hides app, chats and batch groups with a special case for `run_budget`. Shorter descriptions can apply in both. See `small-window.ts:44–77,157–191`. |
| C3 | Group changes | `tools_enable` validates against available groups and takes effect next step. Rebuilding from recorded calls can recover groups from ordinary use, explicit enablement, app touches and loaded skills. See `small-window.ts:192–250`. |
| C4 | Materialize | The [context transform](https://github.com/MolfarWav/Molfar.Vertep/blob/cb177d65df5a4760213d84b676a162b982be6a6d/src/agent/agent.ts#L671-L699) removes system records, folds dialogue, fits it against visible tools, adds a batching nudge, updates estimates and prepends one system record with declarations. A catch returns the original messages. Dispatch recalculates output room (`agent.ts:766–775`). |

Tool visibility is a token-saving policy. The executor retains the scoped tools, including hidden ones.
Theseus should derive the authorized set first (`src/tool_policy.py:166,233` in Theseus) and project visible schemas from it. Neither a tool-call history nor an explicit group request should grant privileges.
A projection failure should never restore content that a separate permission filter removed.

## C5–C8. Three independent ways to shorten history

### C5. Fold stale results on a copy

`context-fold.ts:25–56,96–103,114–181` associates assistant calls with results by ID.
Past-run results above the threshold retain a 300-character lead and a note.
The current run counts assistant messages containing tool calls as steps. The latest six escape age-based clipping.
Earlier long results over 2,000 characters keep 800 and a description. Old argument strings have separate 1,500/400 thresholds.
A backward scan can replace an older whole-file read when a later full read, `write_file` or `json_set` targets the same normalized path.

Important limit: the backward scan at lines 159–176 uses the operation and path. It does not check that the later action succeeded before recording the target.
A failed rewrite should leave the last confirmed read available. For Theseus, use a successful revision identifier and retain a scoped reference to the original result where available (`src/tool_output_store.py:87–115,175–217`).

### C6. Estimate twice

`context-budget.ts:18–25,48–107,109–135` estimates ASCII at 3.5 characters per token, other alphabetic text at two and remaining characters at one. Images cost an estimated 1,600 tokens and message overhead four.
The pure estimate includes the prompt, tools and all messages. The calibrated alternative starts with the latest successful, nonzero assistant usage including cache reads and writes, then adds the estimated suffix. The larger wins.
A provider reading may correspond to a previously reduced prefix. A fresh estimate protects against undercounting when additional material returns. Changed tool sets or changed system prompts can also make the old reading too high.

### C7. Fit while keeping the prefix stable

The [budget code](https://github.com/MolfarWav/Molfar.Vertep/blob/cb177d65df5a4760213d84b676a162b982be6a6d/src/agent/context-budget.ts#L138-L181)
uses the following rules, with fractional token calculations rounded down.

| Quantity | Rule for known window W | Example W = 32,768, advertised output = 32,768 |
| --- | --- | ---: |
| Output cap | Lesser of advertised output (fallback 8,192) and max(8,192, W/4) | 8,192 |
| Reply reserve | Lesser of cap and max(4,096, 15% of W) | 4,915 |
| Safety | max(4,096, 3% of W) | 4,096 |
| Input budget | max(1,024, W − reserve − safety) | 23,757 |
| Ordinary trim target | 60% of input budget | 14,254 |
| Forced target | 50% of input budget | 11,878 |

At 32,768 the user is above the automatic small-window cutoff despite the common “32k” label.
With no known window the budget returns zero, fitting skips trimming and the clamp returns the requested value. This differs from the app's 32,768 fallback.
For extremely small windows, a positive input floor and a minimum one-token output cannot guarantee the request fits.

`context-budget.ts:241–357` maintains soft, hard and cut positions. First it clips older items, protecting the last six messages and latest user request in those passes.
It can then drop a prefix at an assistant boundary and restore the task in a notice. Last resort shares space among tool results, even recent ones, with a 600-character minimum.
An already trimmed projection can be reused while under budget. State resets if a cursor exceeds the new history length.
For an edited branch with the same length, key that state to an immutable branch revision.

### C8. Compact between runs

`src/server/app.ts:2149–2152,2945–2966` accepts a numeric 1,000–10,000,000 token threshold or a mode.
Default automatic compaction triggers at 80% of a known window on successful runs. The check adds input, cache read and output, omitting the cache-write term used by the in-run estimator.
An unresolved context overflow independently triggers a compaction attempt even with the threshold disabled.

`src/server/app.ts:3166–3220` uses the session model for an isolated summary request. It logs omitted older runs and rewrites the prior JSONL with a compact marker appended.
`agent.ts:1387–1398` reconstructs model context from the summary. The auto path introduces a continuation turn, whereas manual compaction uses the summary alone.
A handoff should record the captured revision and any omitted range. A retrying model should never mistake the continuation marker for fresh user authorization.

## C9–C12. Memory is a proposed change

| ID | Mechanism | Evidence |
| --- | --- | --- |
| C9 | The main prompt gets global core text, a topic index, global skills and names of scoped skills. Compact mode clips core text to 2,000 characters. Entries normalize to at most 500 characters. Core admission checks 4,000 characters including an allowance for formatting. | `memory.ts:49,114–125,241–243,539–573` |
| C10 | New proposals that would overflow core are directed to a topic or replacement. A prior decline suppresses repeat proposals. Missing interaction or Later queues a draft. Save, edits and refusal have separate paths. | `memory.ts:692–727,751–765,879–898` |
| C11 | After-run suggestions default on. The gate requires at least eight model steps, a nonempty reply and no plan, failure, stop or existing `memory_propose` call. At most three suggestions are requested. | `memory-suggest.ts:20–60,125–164`, `agent.ts:875` |
| C12 | Candidate scopes begin with global, then optional project and distinct touched apps up to four total. The trace counts operations and can include command or path snippets. Suggested adds, replacements and retirements go to the mailbox. | `memory-suggest.ts:68–89,196–217` |

The four-scope loop can include **three** apps when there is no project, despite the comment describing two.
A scope list controls what the review model can consider. It must also respect who can see that context and whether a provider is permitted to receive command fragments.

## Theseus fit and validation

- Preserve the adaptive budget and explicit override semantics in Theseus `src/context_budget.py:28–82`. At the example window its default 85% soft ceiling is 27,852 tokens before additional constraints. Applying the full Vertep reserve again would count headroom twice.
- Use a pending-change queue in front of `src/memory_provider.py:16–63`. Bind each proposal to owner, workspace, source run, target record and original version. Recheck scope and revision at acceptance. A delayed replacement against a changed record should return a conflict.
- Compare per-request estimated prompt, schema, earlier history, new steps and results (`context-split.ts:40–66`) to billed usage. Repeated prefixes counted across calls measure traffic, not unique history size.
- Proposed regression cases include a failed rewrite, a repeated read, unknown window, 32,000 versus 32,768, a sole oversized result, a cancelled review and two editors accepting the same queued change. Reference fixtures include `test/context-budget.test.ts`, `test/context-fold.test.ts`, `test/small-window.test.ts` and `test/memory-suggest.test.ts`. These were not executed.

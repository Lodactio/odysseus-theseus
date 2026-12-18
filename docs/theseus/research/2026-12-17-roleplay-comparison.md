# Which version of a story reaches the model?

17 December 2026 · Research only · [Theseus baseline](https://github.com/Lodactio/odysseus-theseus/tree/ed0bce8e3540c901faa444c36a05004cc5de9580)

**First investigate whether a fork follows the answer the user selected.** Then use that same conversation to evaluate adapters. A perfect token count still gives a bad handoff if the next harness receives a discarded answer or memories derived from it.

## Reading paths

| Study | Where to look first | What it adds to earlier work |
| --- | --- | --- |
| [The Lazy Inn](2026-12-17-thelazyinn-patterns-for-theseus.md) · [source](https://github.com/thelazyinn/thelazyinn/tree/1714a906e8de536ae82fb5e5c42f2c7ccb3197f7) | Branch state and the record of what went into the prompt | A concrete way to ask which turn contributed a given piece of context |
| [Marinara Engine](2026-12-17-marinara-patterns-for-theseus.md) · [source](https://github.com/Pasta-Devs/Marinara-Engine/tree/743be3a04298f1286cf2120dda72fd12ec5badc5) | Lorebook activation, memory placement and the work surrounding generation | How to explain why matched information disappeared before inference |
| [Molfar.Vertep](2026-12-17-vertep-patterns-for-theseus.md) · [host](https://github.com/MolfarWav/Molfar.Vertep/tree/cb177d65df5a4760213d84b676a162b982be6a6d) · [Roleplay](https://github.com/MolfarWav/Molfar.Vertep-Roleplay/tree/f58e0e447337df8771f30b2c71f3b4e5b25c73e2) | Compare the built-in agent with the separately shipped app listed in `src/apps/store.ts:106` | Two different ways to handle context pressure inside one platform |
| [Portability](2026-12-17-portability.md) | Moving SillyTavern material between engines | Which imported fields actually influence a turn |
| [Continuity](2026-12-17-continuity.md) | Regenerate, edit, switch and fork | Which derived state follows the selected answer |

The links pin the reviewed checkouts. The host catalogue identifies the app repository. We inspected its default branch independently and did not establish which release an installed host would fetch. Source observations below are static except for the local budget probes and the linked converter fixture. No external application was deployed.

## Three checks before adopting a pattern

### 1. Identify the answer being continued

The [Cindy handoff study](2026-12-16-cindy-harness-switching-and-handoff.md) proposes replay from a host transcript. Theseus already has two ways to identify a reply. In `static/js/chat.js:7802–7823`, switching variants replaces the rendered body and raw text, then posts just the selected index. At lines 7825–7836, the fork uses an index and message ID. In `routes/history/history_routes.py:680–724` the metadata update merges fields. Lines 874–883 copy stored content and a separate metadata dictionary into the fork.

**Risk.** The selected variant can travel as metadata beside the text of a different variant. A renderer that understands the metadata can hide the discrepancy from a human. This is a source-level finding. Confirm it by capturing the next request before classifying the user-visible impact.

**Test.** Generate “key is brass”, regenerate “key is silver”, select brass and fork. Inspect the persisted parent, fork, first outgoing message list and first handoff after a harness switch. The selected path should say brass throughout. Retain silver as an alternative on the parent. Repeat after reload, then repeat with a summary created while silver was selected. If the summary still says silver, record which revision produced it.

### 2. Distinguish a match, an inclusion and a send

The [SillyTavern assembly study](2026-12-16-sillytavern-tokens-and-context-assembly.md) traces how items compete for room. The new studies show why a single prompt preview cannot explain every outcome.

* **The Lazy Inn** returns parts and removals even when preview skips conversion to provider messages (`packages/core/src/engine/prompt.ts:475–514`). The sent-prompt upsert replaces the prior record for that chat and stores part data, tool descriptions and file hashes (`packages/core/src/engine/turns.ts:1530–1547`). Useful for the last turn, insufficient by itself for comparing two historical attempts.
* **Marinara** returns activated and budget-skipped lore separately alongside timing state (`packages/server/src/services/prompt/assembler.ts:1066–1095`). The generation route consumes the split (`packages/server/src/routes/generate.routes.ts:4329–4350`). A keyword hit can therefore be diagnosed independently of final placement.
* **Vertep Roleplay** reports how many messages it drops and whether even the remaining prompt exceeds its estimate (`plugins/engine/plugin.js:6164–6183,6499`). The UI distinguishes an unknown window and a reply reserve taking at least half of it (`src/lib/context-notice.ts:24–49`).

**Test.** Trigger two entries with one keyword and give them room for only one. Run preview, send, then retry with a smaller model. For each attempt compare matched IDs, omitted IDs and reasons, final message order, requested output and observed usage. Keep IDs and counts by default. Raw prompts may contain private lore and credentials. An adapter that cannot see the final request should report that limitation explicitly.

### 3. Check whether the request actually fits

Vertep's built-in agent preserves clipping boundaries across calls (`src/agent/context-budget.ts:235–277,311–357`). An oversize user message can survive every pass. Theseus and the Vertep agent both floor a positive output allowance at one token (`src/generation_budget.py:127–155` and Vertep `src/agent/context-budget.ts:175–181`). The floor alone cannot establish that the input fits.

**Measured locally.** Node 24.24.0, single ASCII user message, no tools, window 8,192, output request and model cap 1,024. The Vertep agent calculated an input budget of 3,072. For comparison we passed its estimates directly to the Theseus helper as synthetic observed counts. This isolates the clamp and says nothing about agreement between tokenizers.

| Characters | Vertep estimate before → after | Vertep advanced | Vertep output cap | Theseus output cap |
| ---: | ---: | --- | ---: | ---: |
| 100 | 33 → 33 | false | 1,024 | 1,024 |
| 35,000 | 10,004 → 10,004 | true | 1 | 1 |

The second case reports progress while freeing zero tokens. These are helper results. Neither probe contacted a provider or established what a full application would send.

Run from the Vertep host root with Node in module mode.

```js
import {fitContext,inputBudget,clampMaxTokens} from './src/agent/context-budget.ts'
const model = {contextWindow:8192,maxTokens:1024}
for (const n of [100,35000]) {
  const ctx = {messages:[{role:'user',content:'x'.repeat(n)}]}
  const {before,after,advanced,messages} = fitContext(model,ctx)
  console.log(n,inputBudget(model),before,after,advanced,
    clampMaxTokens(model,{messages},1024))
}
```

Run from Theseus with Python.

```python
from src.generation_budget import fit_output_token_budget
for count in (33, 10004):
    print(fit_output_token_budget(1024, 8192, [], observed_input_tokens=count))
```

## A simulation test that exercises all three designs

A courier tells a guard that the north bridge collapsed. An engineer privately corrects the courier. The player leaves town. Regenerate the next off-stage event, then fork from before the correction and switch the speaking character to the guard.

| Check | Source pattern | What to inspect |
| --- | --- | --- |
| Which past survives? | [The Lazy Inn M7–M9](2026-12-17-thelazyinn-context-and-memory.md) | Trim the trigger message while a lore injection is pending. Record both the range searched and the range sent. A disappearing trigger and an invalid branch are different reasons to reconsider an injection. |
| Who can reuse a memory? | [Marinara M3–M4](2026-12-17-marinara-context-and-memory.md) | Recheck the prepared selection against the new audience and source revisions. A guard should not inherit the courier's private correction through cached context. |
| How does news travel? | [Vertep Roleplay R9–R18](2026-12-17-vertep-roleplay.md) | Compare the selected witnesses and rumour route across retries. Verify the guard can still believe the original report until the correction reaches them. Check history, lore and retrieved summaries independently. |

The test separates three questions that one transcript cannot answer alone. Did the correction happen on this branch? Did the guard hear it? Did the request include it? For a reusable harness evaluation, record all three before scoring the generated prose. Fictional knowledge rules must remain separate from authorization to access real workspace data.

## Proposed order for Theseus

| Priority | Execution plan phase | Candidate and acceptance condition | Cost or risk |
| --- | --- | --- | --- |
| 1 | 2–3 | Pin the brass/silver case in a regression test before defining transcript replay. Compare actual text at every boundary. | Small test, potentially larger change if old chats need reconciliation |
| 2 | 4, 7 | Have each adapter explain what it included, omitted and actually sent. Preserve an explicit unknown when it lacks visibility. | Medium. Redaction and retention policy matter before storing traces |
| 3 | 6, 9 | Use the same imported card, branching turn and reduced window as an adapter evaluation. Record field loss, obsolete memories, excess input and repeat attempts with identical payloads. | Medium. Engines may intentionally interpret the same preset differently |
| 4 | 9–10 | Test stable clipping across appended turns, then replace an early turn without changing history length. Recompute boundaries when the underlying path changes. | Medium. Measure cache reuse and correctness separately |

These are research proposals under the [execution plan](../EXECUTION_PLAN.md). The workspace needs to identify the selected history and what an adapter can report. Each engine can retain its own lore, summary and clipping rules. No implementation decision or source port is included.

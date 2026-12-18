# The Lazy Inn patterns mapped to Odysseus-Theseus

**2026-12-17 · Research only.** [The Lazy Inn at 1714a906e8de536ae82fb5e5c42f2c7ccb3197f7](https://github.com/thelazyinn/thelazyinn/tree/1714a906e8de536ae82fb5e5c42f2c7ccb3197f7) and [Theseus dev at ed0bce8](https://github.com/Lodactio/odysseus-theseus/tree/ed0bce8e3540c901faa444c36a05004cc5de9580). Read-only source and test inspection. No services were called and no upstream builds or tests were run. The root [license](https://github.com/thelazyinn/thelazyinn/blob/1714a906e8de536ae82fb5e5c42f2c7ccb3197f7/LICENSE) is AGPL-3.0. The [SDK license](https://github.com/thelazyinn/thelazyinn/blob/1714a906e8de536ae82fb5e5c42f2c7ccb3197f7/packages/sdk/LICENSE) is MIT, copyright 2026 THE LAZY INN Contributors. These notes describe designs in original prose. No source was incorporated. Any future reuse needs its own provenance review and a [decision record](../decisions/).

The Lazy Inn is a local-first storytelling application. Its core assembles a cast, a branch of a conversation, a preset and contributions from extensions into a model request. Its most useful contribution to Theseus is **how it separates the branch the user chose, the history the model sees, and the state that extensions inherit**. A host can switch any one of those without implying that an external action was undone.

## Evidence map

| Report | What to look for |
| --- | --- |
| [Branch state, prompt assembly and recall](2026-12-17-thelazyinn-context-and-memory.md) | M1–M13. Branch-local clears, provenance, cached injections across a trim, learned memory and lorebook selection. |
| [Provider resolution and default values](2026-12-17-thelazyinn-providers-and-defaults.md) | P1–P8 and D1–D9. Model selection, discovery, confidence, token calibration and effective runtime limits. |
| [Turn orchestration, addon contracts and engineering](2026-12-17-thelazyinn-orchestration-and-engineering.md) | O1–O4, A1–A6 and E1–E3. Stop versus skip, tool ownership, extension budgets, failure recovery and SDK checks. |

## Ranked proposals

Ranking favors contract omissions that would be expensive to repair once adapters exist. Effort is relative and phases follow the [execution plan](../EXECUTION_PLAN.md).

| Rank | Candidate and evidence | Theseus target | Phase / effort | Acceptance check |
| --- | --- | --- | --- | --- |
| 1 | Carry branch ID, source message ID, visible start and state version independently (M1–M3, O4). | Future session contract beside `src/agent_runs.py:91-129` and shared storage. | 3–4 / medium | Fork two siblings, clear one, change models and shorten history. Only the intended branch loses the value. Effect history remains unchanged. |
| 2 | Record who contributed, edited or excluded each part, and the range used for retrieval (M4–M9). | Extend the accounting behind `src/prompt_footprint.py:181-225`. | 3, 7 / medium | Trim the only trigger for a recalled fact. Explain whether it survived the rebuild and why, without logging its text by default. |
| 3 | Separate optional post-turn work from the committed response and report both outcomes (O1, O4, A6). | Run phases and recovery in `src/agent_runs.py:174-208` and `src/agent_runtime/effect_log.py:498`. | 3, 10 / medium | Skip memory learning without losing the reply. Restart midway through an external action and verify no duplicate dispatch. |
| 4 | Evaluate extension grants as a set, warn on combined read and export permissions and meter calls by owner (A1–A4). | Registry and shared inference, preserving `src/tool_approvals.py:284,387`. | 4–5, 8 / medium | A reduced grant remains valid. A new destination requires review. Replaying one request never charges twice or authorizes another operation. |
| 5 | Keep one bundled adapter on exactly the third-party interface and enforce dependency direction in CI (E1–E3). | Public contract tests and existing `scripts/check_rules.py`. | 3, 8 / small | A test adapter importing private execution internals fails checks. An SDK-only adapter can complete the same lifecycle fixture. |
| 6 | Evaluate model-specific estimate correction against recorded counts (P6, D4–D5). | `src/context_budget.py:28-58` and evaluation fixtures. | 7, 9 / medium | Compare prediction error and overflow frequency by model, language, tool schema size and cache use before enabling correction. |

## What this adds to earlier research

- [SillyTavern](2026-12-16-sillytavern-tokens-and-context-assembly.md) is the starting point for prompt budgeting and placement. The Lazy Inn adds a concrete case where an earlier retrieval remains in the rebuilt prompt after its triggering history leaves. A prompt inspector needs both selection history and final placement.
- [Cindy](2026-12-16-cindy-harness-switching-and-handoff.md) addresses transferring a task between execution engines. The Lazy Inn supplies a narrower state question for that handoff. Which branch-local values did this attempt inherit, and which did it explicitly clear?
- Theseus already has model capability provenance, separate tool-schema accounting and a durable effect log. Retain them. A guessed window, an implicitly permitted modality or a locally failed tool record supplies weaker evidence. Treat provider- and hardware-sensitive values in the catalogue as candidates for configuration or measurement.

## Decision still open

A storytelling experiment could use a small adapter that supplies branch-aware memory and attributed prompt contributions. First require it to distinguish saved story state from real side effects and to expose the actual retrieval scope after trimming. This review established the internal extension interface. It did not establish a supported remote harness API, headless deployment parity or production isolation guarantees.

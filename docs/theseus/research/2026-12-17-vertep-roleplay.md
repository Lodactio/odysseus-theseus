# Molfar Vertep Roleplay — who knows what, and when

2026-12-17 · [Research map](2026-12-17-vertep-patterns-for-theseus.md) · Static source review, no runtime checks.

The [host store](https://github.com/MolfarWav/Molfar.Vertep/blob/cb177d65df5a4760213d84b676a162b982be6a6d/src/apps/store.ts#L106) points to a **separate** [Roleplay repository at f58e0e4](https://github.com/MolfarWav/Molfar.Vertep-Roleplay/tree/f58e0e447337df8771f30b2c71f3b4e5b25c73e2).
All references below use that independent snapshot. In the tables, `engine:5521` means `plugins/engine/plugin.js:5521` in the app.
The two snapshots have independent release cycles. No version pairing was tested.

## R1–R6. Reconstructing one reply

| ID | Stage | What the code does | Evidence |
| --- | --- | --- | --- |
| R1 | Resolve limits | Discards the preset window in favour of model limits, falls back to 32,768 when unknown. The preset can still override the model's sampling/output settings. | `engine:3110–3140,5521–5551` |
| R2 | Scan lore | Includes pending text. Impersonation uses the user's name. Narration and append-mode groups take a multi-voice path. A provisional lore allowance is 25% of the usable window rounded to tokens, multiplied by four characters. | `engine:3478–3483,5557–5573` |
| R3 | Order sections | Resolves card versus preset text, generation triggers and enabled markers. The history marker partitions the rows. Consecutive same-group rows merge on the same side of history. Absolute-depth inserts follow another path. | `engine:5759–5875,6266–6275` |
| R4 | Attribute sources | Records named sources for card fields, preset sections and activated entries. Data Bank retrieval uses pending text and the last four messages. Its trace distinguishes preview from a real reply. | `engine:5639–5665,5770–5809,5886–5955` |
| R5 | Fit | Reserves requested reply tokens (fallback 1,024), estimated hook inserts and 64 extra tokens. Attempts a chapter cut, then removes oldest history while more than one message remains. Reports omitted tokens and a structured `tooSmall` when the remaining material exceeds budget. | `engine:6040–6051,6139–6183,6498–6501` |
| R6 | Leave a join key | Records the chapter boundary and up to 400 history IDs with role/content hashes. Later hooks can find corresponding request messages. Depth insertion, role merging and final parameters come later. | `engine:6184–6203,6266–6313,6477–6501` |

**Why the stage matters.** A user can enable an entry, have it match, then see only a cover story. A different entry can reach assembly and lose its matching history to trimming.
Even a retained section can be transformed after the estimate. A Theseus inspector should report separate states for eligibility, selection, budget removal, transformation and dispatch.
A `tooSmall` diagnostic alone is insufficient evidence that the final provider request was refused. The send path carries it through pending state (`engine:8789,8836`).

## R7–R11. Perspective is implemented in several places

**R7. Presence is derived state.** The relations sensor resolves names to registry entities and compares place IDs when available.
It derives known identities from cards, the prior snapshot and newly reported participants before computing presence (`relations:8571–8599`).
A mistaken sensor reading can change later retrieval even if the original transcript remains accurate.

**R8. Lore has three different disclosure levels.**
[Secret projection](https://github.com/MolfarWav/Molfar.Vertep-Roleplay/blob/f58e0e447337df8771f30b2c71f3b4e5b25c73e2/plugins/engine/plugin.js#L3846-L3859)
uses the following cases (`engine:3801–3859,4064–4065,4221–4222,4350`).

| Request | What the model receives |
| --- | --- |
| Sole speaker who knows | Actual entry |
| Sole speaker who does not know | Cover if supplied, otherwise entry omitted |
| Several or unresolved voices | Actual entry plus instructions about who knows and what others believe |

That last case is a narrative convention. For private workspace data, permission must be checked before retrieval and again when composing the outgoing request. Never send an unauthorized secret with an instruction to ignore it.

**R9. History can independently reveal an omitted fact.**
Litopys defaults to group presence filtering, with additional handling for point-of-view requests and an all-chats option (`litopys:1753,4208–4209,4588–4607`).
The [filter](https://github.com/MolfarWav/Molfar.Vertep-Roleplay/blob/f58e0e447337df8771f30b2c71f3b4e5b25c73e2/plugins/litopys/plugin.js#L4253-L4318)
assigns a player message the next reply's presence, finds history by ordered hash matches and ignores the final recorded item, unmatched turns and the speaker's own replies when identifying absences.
If the speaker appears in no snapshot, it returns a reason and skips the cut. This is forgiving in an incomplete story. It would be unsafe as an access-control default.

**R10. Retrieval has a separate fallback.** Snapshot facts use `knownBy` and other chunks use `cast`. Missing speaker, type or a populated list can let a chunk through (`engine:2147–2154`).
Tests of a secret-entry filter should also exercise matching book snapshots, raw history and linked chat summaries.

**R11. Corrections have an audience.**
[Linked-chat turning points](https://github.com/MolfarWav/Molfar.Vertep-Roleplay/blob/f58e0e447337df8771f30b2c71f3b4e5b25c73e2/plugins/litopys/plugin.js#L8616-L8645)
carry a later reversal only if the viewer knows about the reversal.
When the only voice believes a false turning point, the renderer suppresses the annotation that would reveal the lie.

Example test for Theseus: an investigator receives a preliminary report. A second team retracts it privately. The historical investigator view must still show what they knew then. An authorized reviewer sees both records, with links. A live safety check must use current authoritative state regardless of what the simulated investigator believes.

## R12–R13. Continuity across chats

- **R12.** Three nearest predecessors share the near allowance in nearest-first proportions of 50/30/20, 65/35 for two, or 100 for one. Allocation walks from older to newer, so unspent shares can flow forward. A shared set avoids repeating fact text. Group tokens can expand the audience. See `litopys:8331–8333,8363–8402`.
- **R13.** Older chats get a condensed tier, default 18% of the original budget. Its actual consumption is subtracted before dividing the remainder. The tier uses stored digests, turning points, selected facts and arc or chapter lines. The default turning-point count is 12 and a shared counter constrains both tiers. See `litopys:1964,8371–8376,8647–8653,8704–8750`.

With 5,000 tokens and a fully used far share, 900 go to the older tier. The three nearer chats start with 2,050, 1,230 and 820 tokens respectively. If the oldest near chat needs only 320, up to 500 more tokens can flow to the next chat.
A harness handoff could use this allocation for older task outcomes while retaining exact evidence references. Do not deduplicate facts across trust domains by text alone.

## R14–R18. Off-stage activity has a clock, a cast and an information path

| ID | Constraint | Source |
| --- | --- | --- |
| R14 | Meanwhile defaults off. Normal evaluation requires dashboard snapshots, no combat and enough new replies (default two), then a new scene or elapsed story time (default six hours). A clock moving backwards yields zero elapsed time. | `meanwhile:657,698–701,949–967` |
| R15 | Participants and witnesses must resolve to people outside the current scene. The player is excluded. Named place IDs are checked and effects validated. Default event target is three, configurable from one to six. | `meanwhile:787–808,861–890,912–933` |
| R16 | Before generation the host code plans rumour spread along ties, excluding those present and already informed recipients. A random source can be supplied. The model writes the requested wording. Missing text can leave a planned step unapplied. | `meanwhile:1252–1307,1683–1689,1716–1725` |
| R17 | A request stores its anchor and plan. A retry can reuse that plan. The first allowance is 1,500 tokens, with 6,000 for selected incomplete answers. A failed pass has a ten-minute cooldown unless forced. | `meanwhile:1513–1517,1662–1717` |
| R18 | Reconciliation retains passes on the current line, marks orphan events undone and rewinds the cursor. Removal follows retirement of dependent facts. World DM has an independent rollback route. | `meanwhile:984–1004,1382–1400,1632–1661`, `world:9284–9295` |

The [rumour model](https://github.com/MolfarWav/Molfar.Vertep-Roleplay/blob/f58e0e447337df8771f30b2c71f3b4e5b25c73e2/plugins/meanwhile/plugin.js#L1169-L1176)
limits live rumours to six, carriers to twelve and hops per rumour per pass to two. Four quiet passes trigger fading.
Public/local/secret spread thresholds are 60/45/25, twist 30 and birth 35 on the percentage scale.
These are simulation choices. They would be inappropriate defaults for real-world memory sharing.

## Theseus experiment

Use a synthetic three-person branch with an absent witness, one private correction and a partially filled earlier chat.
Capture the projected request and the reason for each omission. Replay with the same plan, then regenerate the anchoring turn.
Assert that the old event disappears from active retrieval, its evidence stays available to authorized auditors, and the next actor cannot infer a correction from another context source.
Include the multi-voice case to distinguish narrative discretion from enforced permission.

Useful upstream fixtures to inspect before specifying tests include `test/rp-lore-secret.test.ts:71,102`, `test/rp-litopys-beliefs.test.ts:24,95` and `test/rp-meanwhile-rumours.test.ts:34,54,104,216`.
Open questions include repeated identical turns after role merging, concurrency during branch edits and migration of snapshots across app versions.

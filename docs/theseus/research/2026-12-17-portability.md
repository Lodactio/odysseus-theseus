# What survives a roleplay import?

**2026-12-17 · Cross-project research · Theseus baseline `ed0bce8`.** Static source traces plus an isolated converter probe for P2. The predictions below describe the converters at the cited commits. No live migration or generation was run. This is a proposal for evaluation, with no adoption decision or copied code.

| Prefix | Source root for citations |
| --- | --- |
| Inn | [The Lazy Inn](https://github.com/thelazyinn/thelazyinn/tree/1714a906e8de536ae82fb5e5c42f2c7ccb3197f7) |
| ME | [Marinara Engine, packages/server/src](https://github.com/Pasta-Devs/Marinara-Engine/tree/743be3a04298f1286cf2120dda72fd12ec5badc5/packages/server/src) |
| RP | [Vertep Roleplay](https://github.com/MolfarWav/Molfar.Vertep-Roleplay/tree/f58e0e447337df8771f30b2c71f3b4e5b25c73e2) |

[Molfar.Vertep's app store](https://github.com/MolfarWav/Molfar.Vertep/blob/cb177d65df5a4760213d84b676a162b982be6a6d/src/apps/store.ts#L106) points to the separate RP repository. RP below means that app and its import plugin. A host checkout alone does not identify the user's installed app version.

## The most consequential round trip

Take a SillyTavern preset with World Info before and after the character, a text block between personality and scenario, and an unlisted experimental prompt. Move it through Marinara's preset export into Vertep Roleplay. Three things can happen before a single token is generated.

1. **P1 · An unused prompt can become active.** ME `services/import/st-prompt.importer.ts:217-233,250-281` sorts unlisted prompts last. For an ordinary text section with no enabled flag and no order entry, the fallback is enabled. Direct RP import parks unplaced non-markers in a disabled library (`src/lib/import-shapes.ts:485-493`). Inn's Preset Smith iterates only the chosen order when present (`packages/addons/preset-smith/src/convert.ts:156-181`). These are three different outcomes for the same saved experiment.
2. **P2 · A marker can disappear during conversion.** ME `services/import/st-prompt.importer.ts:241-264,330-355,366-382` consolidates character markers and represents the two World Info slots as `world_info_before` and `world_info_after`. ME `routes/prompts.routes.ts:115-132,264-275` exports those sections in a `marinara_preset`. RP `src/lib/import-shapes.ts:249-254,279-318,425-435` maps `lorebook` but has no mapping for either split type. Its loop emits zero sections for unmapped markers. A single combined lorebook marker would become `wiBefore`. The combined character marker expands into three adjacent sections, so the original interleaving cannot be inferred from that marker alone. This predicts lost **placement** in the converted preset. Whether the runtime independently injects lore is a separate test.
3. **P3 · Parameter support can mislead.** That same ME exporter removes `parameters` and `systemKey` while keeping groups and choices. RP `src/lib/import-shapes.ts:320-355` reads defaults and choices and can parse `mp.parameters`, falling back to an empty object. A reader that understands a field cannot recover values the writer omitted. Record the effective model configuration separately when comparing runs.

The highest-value differential test is a direct SillyTavern → RP import versus SillyTavern → ME → RP, with identical resources, history and model settings. Capture the ordered sections, enabled set, expanded messages and final request before comparing any prose. This isolates conversion errors from runtime defaults.

### P2 verification with synthetic sections

Ran the pinned RP converter in Node 24.24.0. Only the middle row is the combined-marker control.

| Enabled input markers, in order | Returned sections | Report |
| --- | --- | --- |
| `world_info_before`, `chat_history`, `world_info_after` | `chatHistory` | One section received, no dropped items reported |
| `lorebook`, `chat_history` | `wiBefore`, `chatHistory` | Two sections received, no dropped items reported |
| `world_info_before`, `world_info_after` | No preset | No report |

To reproduce, run the following as module input to `node --input-type=module` from the RP checkout. The loader resolves TypeScript sources directly. The unused tokenizer dependency throws if called and the synthetic base supplies sampler placeholders. No export, storage or live inference path runs here.

```js
import {registerHooks} from 'node:module'
registerHooks({resolve(s,c,next) {
 if(s.startsWith("gpt-tokenizer/")) return {shortCircuit:true,url:"data:text/javascript,export function countTokens(){throw Error('unexpected tokenizer call')}"}
 return next(s.replace(/\.js$/,'.ts'),c)
}})
const {presetImportFull}=await import('./src/lib/import-shapes.ts')
const base={samplers:new Proxy({},{get(){return {value:0}}})}
for(const types of [['world_info_before','chat_history','world_info_after'],['lorebook','chat_history'],['world_info_before','world_info_after']]){
 const sections=types.map(type=>({id:type,enabled:true,isMarker:true,markerConfig:{type}}))
 const out=presetImportFull({type:'marinara_preset',data:{preset:{},sections}},'fixture',base)
 console.log(types,out?.preset.sections.map(s=>s.marker),out?.report)
}
```

## Cards and their linked books

**P4 · The PNG is a container with potentially contradictory payloads.** Inn `packages/core/src/cards/card.ts:78-90,204-246,249-279` wraps flat V1 data, keeps unknown fields through object spreads, extracts a book and tries `ccv3` before `chara`. A parsed but nameless card fails validation and the next chunk gets a chance. PNG export writes both from the same reconstructed data with different version labels. An original disagreement disappears on re-export. RP `src/lib/import-shapes.ts:772-807` prefers a decodable V3 payload at chunk selection. RP `src/lib/engine.ts:948-973` emits a V2 envelope, duplicates common fields at the top level, removes studio edit history and rejects an embedded book still represented by a stub. A missing ID match takes a different path and can omit the book. Test both cases.

**P5 · The source of truth moves.** ME `services/import/st-character.importer.ts:338-341,439-455,534-549` normalizes the embedded book and can materialize a linked book from raw input. Its native character archive wraps V2 data, removes a local image ID and carries metadata and media separately (ME `routes/characters.routes.ts:1111-1145`). RP `plugins/studio-import/plugin.js:2417-2447` unwraps Marinara data, writes a separate book and records its new ID on the card. It initializes scan depth 4, context share 25%, budget cap 0 and recursion limit 2, then reads scan depth and recursion toggling from the book. An imported `token_budget` does not set the cap here. Inn `packages/core/src/cards/card.ts:95-106,148-154` explicitly reads and writes that budget. Treat a linked object's identity, settings and contents as three independent assertions.

## Lorebook fidelity depends on the route

| Case | Source trace and predicted outcome |
| --- | --- |
| P6 · Standalone World Info → Inn | ME `routes/lorebooks.routes.ts:296-336` emits an object keyed by regenerated indices with depth, role, probability, timing and groups. Inn `packages/core/src/engine/library.ts:944-973` projects object values onto a smaller field set. Only numeric position 1 becomes after-character. Position 4 becomes before-character, and depth, role, probability, sticky and group do not pass this projection. Export produces a V3 wrapper with an entry array (`library.ts:829-839`). |
| P7 · Embedded array → Inn | Inn `packages/core/src/cards/card.ts:95-174` carries residual book and entry properties in extras and overlays edited fields on export. This can preserve extension data without implying matching runtime behavior. The standalone array path also uses this reader. |
| P8 · Embedded RP book → ME | RP `src/lib/engine.ts:877-881,885-923` writes a broad before/after position and a numeric extension, including 4 for at-depth. ME `services/import/st-lorebook.importer.ts:238-254,282-299` promotes the extension when the broad field agrees or is absent. An explicit conflicting broad field wins. Author's Note top and bottom and at-depth converge on internal position 2. Test ordering separately. |
| P9 · Conflicting position → RP | RP `plugins/studio-import/plugin.js:1016-1039,1090-1116` prefers a numeric extension even when the broad field disagrees. At-depth defaults to depth 4 and system role. An entry with `before_char` and extension 4 therefore distinguishes the RP and ME readers. |

## Preset conversion beyond the happy path

**P10 · Order selection is part of the format.** Inn `packages/addons/preset-smith/src/convert.ts:131-171,193-235,242-247` prefers group 100001, then the longest order. Absent an order it enables all listed prompts. It keeps history even when disabled, skips World Info markers and reports removed unsupported macros. Inn `packages/core/src/engine/library.ts:829-832` exports the local preset object. ME `services/import/st-prompt.importer.ts:217-228,271-302` prefers 100001 then the first group and applies a name-based post-history depth-zero rule. RP `src/lib/import-shapes.ts:234-237,439-483` filters empty lists first, prefers 100001 then the first remaining list and uses list index for section order. An empty 100001 group beside a populated fallback is a meaningful fixture.

**P11 · Native metadata can outrank external edits.** RP `src/lib/import-shapes.ts:103-133,149-199,425-438` exports ordered prompts, samplers, scoped regex and a parallel `studio` editor object without installation-specific folder, default or read-only flags. On re-import a structurally accepted editor object wins before the generic reader runs. Edit only the public section text in a copy while retaining the original editor data and check which version is active. Comparing serialized files alone misses this conflict.

## Proposed Theseus acceptance checks

The [execution plan](../EXECUTION_PLAN.md) places external adapters in phase 6, request inspection in phase 7 and comparisons in phase 9. Keep format-specific interpretation in the adapter. Preserve source bytes privately with a digest and record the adapter revision, selected payload, field paths, inferred defaults, changes and unresolved links in a conversion report. Separate an archival copy from a shareable export so hidden drafts and local identifiers stay private.

| Fixture | What a passing evaluation must demonstrate |
| --- | --- |
| Two PNG chunks with conflicting names, then a nameless V3 chunk | Identify the chosen chunk and reason for fallback. Retain the original for recovery. Verify the two re-exported names agree. |
| One embedded book edited after import, then exported with a loaded, stub or missing link | Recover the current edit exactly once. Report or block incomplete exports. Check token budget independently from entry count. |
| Same lore as a keyed map and an array, including contradictory positions | Show normalized slot, depth, role and timing for each route. Replay a fixed trigger and inspect actual insertion relative to the character and history. |
| Split World Info, intervening text, unlisted prompt and empty custom order | Diff direct and chained paths at the section and final-message levels. Flag newly enabled text and absent markers before execution. |
| Edited public preset plus stale native object, custom sampler and unknown macro | Expose precedence and the source of each effective value. Report unsupported expressions without executing imported actions during inspection. |

These checks complement the [SillyTavern context study](2026-12-16-sillytavern-tokens-and-context-assembly.md) and [Cindy handoff study](2026-12-16-cindy-harness-switching-and-handoff.md). A transcript can transfer intact while the next turn changes because a resource was interpreted differently.

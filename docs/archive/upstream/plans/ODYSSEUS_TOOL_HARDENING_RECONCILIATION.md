# Tools-hardening reconciliation

**Reviewed Theseus `dev` commit:** `9ad605414aed18fa3d5dcff1e86a19b289fab3a7`  
**Pilot file:** [`ODYSSEUS_TOOL_HARDENING_PLAN.md`](ODYSSEUS_TOOL_HARDENING_PLAN.md)  
**Original inherited path:** `plans/ODYSSEUS_TOOL_HARDENING_PLAN.md`  
**Stage:** 3 of [DOCUMENTATION_REFACTOR_PLAN.md](../../../theseus/DOCUMENTATION_REFACTOR_PLAN.md)

This note compares the inherited upstream tools-hardening plan with current Theseus `dev`. It records origin, purpose, standing, adoption, and delivery separately. An unchecked upstream item is a review candidate only. It is not Theseus work.

## Identity

| Judgment | Record |
| --- | --- |
| Origin | Upstream Odysseus. The inherited blob at the Theseus fork base is `7de02a51651943271c81af37bcd0477be4952e79`. |
| Purpose | Historical upstream plan for a compact, model-specific tool runtime. |
| Standing | Historical. The original plan text is preserved below the provenance notice on the archived file. |
| Adoption | Unadopted by Theseus. No Theseus decision record adopts this plan. [EXECUTION_PLAN.md](../../../theseus/EXECUTION_PLAN.md) does not list it. |
| Delivery | Inherited compact-runtime code, tests, and verifier scripts exist on `dev`. Theseus did not execute this plan as a Theseus assignment. Live 7011 scores, sealed holdouts, and ship-gate claims remain unverified in this checkout. |

Original revisions for comparison:

- Theseus fork base: [plans/ODYSSEUS_TOOL_HARDENING_PLAN.md at `0c0309a`](https://github.com/Lodactio/odysseus-theseus/blob/0c0309a147b96bdae32bd158464147be22be5c75/plans/ODYSSEUS_TOOL_HARDENING_PLAN.md)
- Upstream `dev` blob matching that fork-base text: [plans/ODYSSEUS_TOOL_HARDENING_PLAN.md at `dd598be`](https://github.com/odysseus-dev/odysseus/blob/dd598be210ae1a919c84af3dfefbc12ddb60dd40/plans/ODYSSEUS_TOOL_HARDENING_PLAN.md)
- Last upstream path commit visible through GitHub history: [`84aa9a91` squash](https://github.com/odysseus-dev/odysseus/commit/84aa9a91de6504960597a1feb7b7887977df75c3)
- Stage 2 labeled copy immediately before this archive move: [plans/ODYSSEUS_TOOL_HARDENING_PLAN.md at `9ad60541`](https://github.com/Lodactio/odysseus-theseus/blob/9ad605414aed18fa3d5dcff1e86a19b289fab3a7/plans/ODYSSEUS_TOOL_HARDENING_PLAN.md)

The original plan text on current `dev` still matches the fork-base blob. Stage 2 added only the provenance notice above that text.

## Where to check current behavior

| Question | Current route |
| --- | --- |
| What Theseus is trying to ship | [EXECUTION_PLAN.md](../../../theseus/EXECUTION_PLAN.md) and [PROGRESS.md](../../../theseus/PROGRESS.md) |
| How chat routing currently selects compact versus regular runtimes | [specs/chat.md](../../../../specs/chat.md) and `src/model_profiles.py`, `routes/chat_routes.py` |
| Tool-approval settings Theseus documents | [CONFIGURATION.md](../../../theseus/CONFIGURATION.md#tool-approval) |
| Compact-runtime unit evidence | `tests/test_clean_v3_route_ownership.py`, `tests/test_clean_agent_preview.py`, `tests/test_turn_contract.py`, `tests/test_product_turn_contract_route.py` |
| Live 7011 verifier scripts inherited with the runtime | `scripts/verify_clean_v3_*.mjs`, `scripts/verify_agent_turn_contract.mjs`, `scripts/verify_regular_model_tools.mjs` |

Theseus milestone 10 in the execution plan is titled "Production hardening". That milestone is Theseus release work. It is not adoption of this upstream tools-hardening plan.

## Delivered in current source

These items are present in current `dev` source or tests. They are inherited or later Theseus-touched implementation, not proof that Theseus adopted the upstream plan.

- Compact versus regular routing exists. `_clean_v3_route_for_model` and aliases `cleanv3` / `preheret` participate in route selection. Regular models stay off the compact path (`tests/test_clean_v3_route_ownership.py`, `tests/test_context_resolution_route.py::test_regular_model_route_does_not_prepare_a_compact_resolution`).
- Turn contracts enforce `required <= offered <= executable` (`src/turn_contract.py`, `tests/test_turn_contract.py`, `tests/test_product_turn_contract_route.py`).
- Compact offering has a policy self-check (`tests/test_clean_agent_preview.py::test_every_compactly_offered_preview_tool_has_valid_policy_permitted_call`).
- Follow-ups can consume typed prior evidence (`tests/test_result_reference_followup.py`).
- Rendering has a single `render_owner` path (`static/js/turnRendering.js`, `src/agent_loop.py`).
- Transcript FTS reconciliation avoids the quadratic `message_id` scan described by the plan (`core/database.py` `_migrate_chat_messages_fts`).
- Stateful, email-read, search-quality, private-browser, VL, and write verifier scripts remain in `scripts/`.
- Non-Odysseus models are excluded from the clean compact route in unit tests.

Theseus work after the fork that touches neighboring contracts includes harness modules in `src/harness/` ([PR #10](https://github.com/Lodactio/odysseus-theseus/pull/10), [PR #11](https://github.com/Lodactio/odysseus-theseus/pull/11)), tool-approval changes in Cindy quick wins ([PR #7](https://github.com/Lodactio/odysseus-theseus/pull/7)), and later prompt migrations. None of those pull requests records adoption of this plan.

## Differs from the plan text

- Architecture rule 1 asks for exact trained-model identity. Current selection uses an Odysseus/ajax name profile in `src/model_profiles.py`, plus explicit compact schema overrides. `tests/test_clean_v3_route_ownership.py` asserts that `Odysseus`, `ajax_c375`, and the trial55 base share the compact runtime.
- The plan's nine failure layers and six-step fix protocol are documentary. Current source has no matching failure-layer type or CI gate.
- Phase 1 asks for per-chat UI provenance of the handling harness. Settings can show a build `source_commit`. Linked chats do not currently expose the compact-runtime selection as that provenance record.
- VL fixtures under `tests/fixtures/vl/` cover basic shapes and a dashboard HTML page. The plan's immediate batch asks for charts, screenshots, and image-to-tool turns.
- A maintained per-model compatibility matrix artifact is not checked in. `scripts/verify_regular_model_tools.mjs` can inventory enabled models when a live environment is available.

## Unknown from this checkout

The plan preamble reports upstream development, sealed-blind, 7011 UI, email, VL, and fine-tune comparison scores. This repository has no `reports/` tree and this reconciliation did not rerun the live 7011 suite. Those scores stay unknown as current Theseus evidence.

Also unknown without a live environment, weights, or production-like backends:

- sealed all-action holdout results and family ship floors;
- production email health versus fixture email reads;
- current OCR behavior on the fine-tune and its base model;
- whether the two previously offline local regular models are online;
- recoverability of pre-heretic weights and merged adapter backups.

## Review candidates

Useful gaps that a later engineering review could inspect, without creating Theseus assignments:

1. Whether compact routing should stay on the current Odysseus/ajax profile or return to exact trained-model identity.
2. Whether linked chats should expose which runtime handled the turn.
3. Whether VL fixtures and live 7011 verifiers should be rerun and recorded as Theseus evidence.
4. Whether a current per-model tool compatibility record should be published.
5. Whether any remaining compact-runtime defect belongs on the Theseus execution plan after an explicit decision.

Until such a decision exists, treat [`ODYSSEUS_TOOL_HARDENING_PLAN.md`](ODYSSEUS_TOOL_HARDENING_PLAN.md) as upstream history and use the current-behavior routes above.

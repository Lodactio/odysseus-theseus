# Archived upstream plans

This directory holds plans inherited from upstream Odysseus. They are **upstream history**, not current Theseus assignments. An unchecked box in these files does not create Theseus work.

**Reviewed Theseus `dev` commit:** `9ad605414aed18fa3d5dcff1e86a19b289fab3a7`

Current Theseus plans: [docs/theseus/EXECUTION_PLAN.md](../../../theseus/EXECUTION_PLAN.md).

Shipped Theseus work: [docs/theseus/PROGRESS.md](../../../theseus/PROGRESS.md).

Tools-hardening pilot reconciliation: [ODYSSEUS_TOOL_HARDENING_RECONCILIATION.md](ODYSSEUS_TOOL_HARDENING_RECONCILIATION.md).

## Path map

| Old path | New path | Subject |
| --- | --- | --- |
| `plans/ODYSSEUS_TOOL_HARDENING_PLAN.md` | [ODYSSEUS_TOOL_HARDENING_PLAN.md](ODYSSEUS_TOOL_HARDENING_PLAN.md) | Upstream tool-runtime hardening proposal |
| `plans/photo-editor-professional-roadmap.md` | [photo-editor-professional-roadmap.md](photo-editor-professional-roadmap.md) | Upstream photo-editor product roadmap |
| `plans/photo-editor-interaction-audit.md` | [photo-editor-interaction-audit.md](photo-editor-interaction-audit.md) | Upstream photo-editor interaction audit |
| `plans/photo-editor-remaining-scope.md` | [photo-editor-remaining-scope.md](photo-editor-remaining-scope.md) | Upstream photo-editor remaining-scope notes |
| `plans/README.md` | this guide | Stage 2 root label, replaced by this archive guide |

Root `plans/` was removed. The consumer check found no code, test, script, workflow, website, or packaging dependency that required a forwarding page at the old paths. Immutable GitHub blob links to earlier commits still resolve.

## Original revisions

Each inherited file is unchanged from the Theseus fork base except for the provenance notice added in Stage 2 and the relative-link repair in this archive move. Compare the original text at these immutable revisions:

| File | Fork-base original | Upstream `dev` at `dd598be` | Last upstream path commit |
| --- | --- | --- | --- |
| Tool hardening | [`0c0309a`](https://github.com/Lodactio/odysseus-theseus/blob/0c0309a147b96bdae32bd158464147be22be5c75/plans/ODYSSEUS_TOOL_HARDENING_PLAN.md) | [`dd598be`](https://github.com/odysseus-dev/odysseus/blob/dd598be210ae1a919c84af3dfefbc12ddb60dd40/plans/ODYSSEUS_TOOL_HARDENING_PLAN.md) | [`84aa9a91`](https://github.com/odysseus-dev/odysseus/commit/84aa9a91de6504960597a1feb7b7887977df75c3) |
| Photo-editor roadmap | [`0c0309a`](https://github.com/Lodactio/odysseus-theseus/blob/0c0309a147b96bdae32bd158464147be22be5c75/plans/photo-editor-professional-roadmap.md) | [`dd598be`](https://github.com/odysseus-dev/odysseus/blob/dd598be210ae1a919c84af3dfefbc12ddb60dd40/plans/photo-editor-professional-roadmap.md) | [`84aa9a91`](https://github.com/odysseus-dev/odysseus/commit/84aa9a91de6504960597a1feb7b7887977df75c3) |
| Photo-editor interaction audit | [`0c0309a`](https://github.com/Lodactio/odysseus-theseus/blob/0c0309a147b96bdae32bd158464147be22be5c75/plans/photo-editor-interaction-audit.md) | [`dd598be`](https://github.com/odysseus-dev/odysseus/blob/dd598be210ae1a919c84af3dfefbc12ddb60dd40/plans/photo-editor-interaction-audit.md) | [`218d7624`](https://github.com/odysseus-dev/odysseus/commit/218d7624273ad9258dad821b123a0b2a5a96b90f) |
| Photo-editor remaining scope | [`0c0309a`](https://github.com/Lodactio/odysseus-theseus/blob/0c0309a147b96bdae32bd158464147be22be5c75/plans/photo-editor-remaining-scope.md) | [`dd598be`](https://github.com/odysseus-dev/odysseus/blob/dd598be210ae1a919c84af3dfefbc12ddb60dd40/plans/photo-editor-remaining-scope.md) | [`84aa9a91`](https://github.com/odysseus-dev/odysseus/commit/84aa9a91de6504960597a1feb7b7887977df75c3) |

Fork-base blobs matched current upstream `dev` at `dd598be210ae1a919c84af3dfefbc12ddb60dd40` when this archive was prepared:

- `ODYSSEUS_TOOL_HARDENING_PLAN.md`: `7de02a51651943271c81af37bcd0477be4952e79`
- `photo-editor-interaction-audit.md`: `1a73266c5e5744a6b10479675e91b8c039a5b2cc`
- `photo-editor-professional-roadmap.md`: `ab528dc7f35bd35b949274746fbe00c79414b7f1`
- `photo-editor-remaining-scope.md`: `6520017c94a32942436fd4b33e608365792ae637`

## Current Theseus references

| Archived file | Adoption | Delivery | Current evidence |
| --- | --- | --- | --- |
| Tool hardening | Unadopted. No Theseus decision record. | Inherited compact-runtime code and tests exist. Live scores unverified. See the [reconciliation](ODYSSEUS_TOOL_HARDENING_RECONCILIATION.md). | [specs/chat.md](../../../../specs/chat.md), [CONFIGURATION.md](../../../theseus/CONFIGURATION.md), compact-runtime tests named in the reconciliation |
| Photo-editor roadmap | Unadopted as a Theseus plan. | Later Theseus editor prompt work is not evidence that this roadmap was adopted. Standing remains unverified. | [built-in apps research](../../../theseus/research/2026-12-19-oss-built-in-apps-synthesis.md) cites the roadmap as existing coverage only |
| Photo-editor interaction audit | Historical upstream audit. | Not revalidated in Stage 3. | Original audit text below the provenance notice |
| Photo-editor remaining scope | Unadopted as a Theseus plan. | Remaining-scope claims were not revalidated in Stage 3. | Original notes below the provenance notice |

Keep original names, attribution, and plan text. Use the provenance notice on each file for the comparison links and the current-behavior routes.

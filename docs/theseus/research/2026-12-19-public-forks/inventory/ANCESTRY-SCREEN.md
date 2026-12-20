# Independent ancestry and content-screen results

This second stage uses Git objects, not repo size, stars, or default-branch names. It complements [INVENTORY.md](INVENTORY.md) and [coverage-audit.md](coverage-audit.md).

**Pins:** upstream dev `dd598be210ae1a919c84af3dfefbc12ddb60dd40`, Theseus dev `a36dcc87246b7562cf5fc9a225f9a5e13680b403` (see [head reconciliation](../current-head-reconciliation.md)). 3,241 upstream commits reachable from the advertised upstream branch refs were used for reachability. Exact upstream PR head/merge refs were indexed separately; they are not proof of merge or a judgment of feature quality.

## Full unknown-tip screen

Every distinct direct-fork unknown SHA representative (single-owner or shared unknown, irrespective of whether bot/backup) was fetched into isolated metadata-only partial repositories. No source checkout, dependency installation, or execution was needed for this stage. Exact upstream tree snapshots and Theseus history trees were indexed separately; normalized path deltas use immutable blob identities, not names alone.

| Metric | Count |
|---|---:|
| Unknown branch-tip representatives fetched | 1,357 |
| Representative repositories fetched | 374 |
| Git merge base and changed-path list computed | 1,248 |
| No common Git ancestor | 109 |
| Fetch/compare error | 0 |
| Exact content-equivalent upstream trees at tips, despite differing commit SHA | 27 |
| Distinct tip trees | 1,320 |
| Exact duplicate tree groups (74 tips in 37 pairs) | 37 |
| Tips containing at least one other unknown candidate tip in ancestor graph | 699 |
| Tips with a content-identical ancestor snapshot used as an alternative provenance anchor (includes 27 exact tip trees) | 184 |
| Unresolved no-common-base tips after tree matching | 108 |
| Normalization errors | 0 |

Exclusive disposition categories in the work index: 1,065 graph-anchored deltas, 157 exact-tree-anchored deltas, 27 exact upstream trees (no net snapshot difference), 108 unresolved ancestry. These are branch-tip observations, **not counts of independent features**.

The exact tree anchor is supported by both fork and upstream commit identities. For example, Faustus's rewritten root is identical to an upstream snapshot despite having no graph merge base. Most disconnected histories did not have a provable exact tree anchor; their commit counts must not be interpreted as independent innovation. For rooted but inflated histories, the exact tree anchor can supersede a much older graph base while preserving both in the evidence.

### Deduplication and comparison rules

- All observed branch tips classified against the full upstream branch graph and separate PR-ref IDs. Same SHA collapsed across owners and branches. Synthetic upstream PR merge objects remain a separate upstream contribution queue.
- Each unknown candidate compared with immutable upstream dev: real merge base, exact non-merged commit identities not reachable from any pinned upstream branch, changed paths, path categories, recent independent subjects.
- If history lacked a merge base, had more than 100 exact unreachable commits, or tip tree matched upstream, searched the reachable fork history for a content-identical upstream tree. Recomputed path delta at the equivalent fork anchor. This is exact snapshot evidence, not proof of reused authorship or chronological priority.
- Compared changed path results (including deletion) against the pinned current Theseus and upstream blob IDs; counted exact path results, new paths absent in Theseus, and different existing path results. No semantic equivalence implied. A byte-identical result can occur from shared inheritance, cherry-pick or coincidental convergence.
- Deduplicated entire tree identity and retained contained candidate tip SHAs. If a large integrated branch contains a smaller tip, do not count both as independent contributions. Retain distinct unmerged branches; a contained tip may have been reverted later.
- Actual feature findings in the lane reports inspect selected source and tests, not just these metrics; overlapping approaches are synthesized in the parent README. No exhaustive patch-ID comparison over all tips was performed, and rewritten patches can remain duplicate despite the exact snapshot/ancestry filter. Do not use the automated rank as an adoption score. The 829 exact upstream PR-ref SHAs remain traceable in the inventory and need PR status/semantic checks separately, not treated as solved.

## Evidence files

- `repository-work-index.tsv`: all 2,162 direct repository rows, scan disposition, branch count, candidate counts, highest-ranked branch and recent exact-history subjects, additional candidate branch names. This is the per-repository work queue, with one heuristic lead rather than a claim of exhaustive feature review.
- `unknown-branch-screen.tsv`: 1,357 unknown SHA representatives with exact pins, verified bases, normalized path counts, matching results in Theseus and upstream, same-tree group sizes, contained-tip counts, and recent subjects.
- `ancestry-screen.jsonl`: full raw source-tree ancestry and changed path lists.
- `normalized-ancestry.jsonl`: detailed normalization, exact tree anchors, equivalent path counts and overlapping candidate tip hashes.
- `work-index-summary.json`, `normalized-summary.json`: outcome counters.
- `ancestry-screen.py`, `normalize-ancestry.py`: research-only reproducibility utilities. Run with a partial clone containing pinned upstream branches and original Theseus dev; code is not built or executed from any fork. A complete future snapshot requires re-inventorying public refs and looking at still-unreviewed candidate diffs.

Priority for follow-up should favor current-upstream base, nontrivial/tests-supported feature, narrow adoption boundary and actual unmet Theseus need. Heavy rewrites, localized branding, bot dependency bumps, stale fixes, shared historical branches and design changes that violate Theseus's preserved UI contract are deprioritized. Missing/inaccessible refs are explicitly marked in the initial inventory. The nested network and no-postfork-push sample were screened separately; do not extrapolate this full unknown-tip ancestry screen to every one of the 2,180 observed public records or claim runtime tests.

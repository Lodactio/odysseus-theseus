# Odysseus public fork inventory and triage

**Snapshot:** 2026-12-19 UTC; research-only, not an implementation or merge. Upstream `odysseus-dev/odysseus` (repository ID 1255180606) is the non-fork root according to its GitHub repository metadata. Theseus metadata names it as both parent and source. Do not conflate other similarly named repositories with this network.

## Pinned comparison

| Reference | Commit |
|---|---|
| Upstream dev | `dd598be210ae1a919c84af3dfefbc12ddb60dd40` |
| Upstream main | `9d0d3720f4ca181d87bef94da826d730acc6d483` |
| Theseus dev | `a36dcc87246b7562cf5fc9a225f9a5e13680b403` |

The upstream ancestry index includes 3,241 commits reachable from **all upstream branch refs advertised at retrieval**, not just dev and main; `upstream-branches.tsv` and `upstream-ancestry-shas.txt` preserve the index. Upstream PR heads and synthetic merge refs are separate: 4,854 advertised PR refs, 4,822 distinct SHAs. Presence in a PR ref alone does not mean that the change reached dev, main, or Theseus.

## Coverage funnel

The initial GitHub repository metadata reported 2,127 forks/network members. Independently paginating the direct forks REST collection returned **2,162 rows, all distinct repository IDs** (21 full pages of 100 plus 62 on the last page). This collection is the actual inventory snapshot, not an extrapolation from a moving counter. The discrepancy is retained as reported rather than silently reconciled; the APIs were not atomic or necessarily equally fresh.

| Stage or repository classification | Count | Meaning |
|---|---:|---|
| Direct fork records enumerated | 2,162 | All pages of the returned direct collection |
| Theseus itself | 1 | Comparison baseline, excluded from candidate queue |
| No post-creation push observed | 1,479 | Metadata screen only; not proof of no changed branch |
| Post-creation push | 683 | 682 external forks plus Theseus |
| External candidate repositories with branch scan succeeded | 676 | Advertised heads enumerated via Git smart HTTP |
| External candidate repositories with scan failed | 6 | Git auth-style failure and GitHub live metadata 404; inaccessible at time of scan |
| Scanned repositories containing at least one single-owner unknown SHA | 360 | Candidate for independent commit/diff verification, **not 360 innovations** |
| Scanned repositories with shared unknown SHA(s) only, apart from known refs | 131 | Potential historical upstream work or cross-fork sharing; exact SHA dedup |
| Scanned repositories with upstream PR work only, apart from known refs | 83 | Already in the upstream PR network, integration still requires checking |
| Scanned repositories with all heads reachable from upstream or Theseus | 102 | No independent SHA-head work relative to scanned ancestry |

All 682 metadata-active external forks have either been scanned or explicitly failed; there are no pending entries in this subset. Scanning branch heads rather than just the advertised/default branch was important: 496 of the 676 default branch heads were known upstream ancestry even though some repositories contain innovative side branches.

| Branch-level classification | Advertised heads |
|---|---:|
| Upstream reachable | 2,165 |
| Theseus reachable but not upstream | 0 |
| Upstream PR head/synthetic merge (not already reachable) | 2,149 |
| Unknown SHA shared across multiple owners | 1,243 |
| Unknown SHA found under one owner | 1,319 |
| **Total** | **6,876** |

Those branch heads collapse to **2,370 distinct SHAs**, of which 1,298 single-owner unknown, 59 multi-owner unknown, and 829 PR-ref SHAs remain outside the known branch ancestry. The non-bot/non-backup single-owner unknown count is 1,280. Multiple branches in a single repository can point at exactly the same SHA; repeated heads are discounted once, not counted as independent work. Historical deleted upstream branches can appear in forks, and a unique SHA can be a trivial edit or rebased upstream work. These counts are therefore *maximum candidate work*, not a feature count.

The default branch breakdown: 496 upstream reachable, 163 single-owner unknown, two multi-owner unknown, 15 upstream PR refs. This is why default-head-only approaches miss work such as `alteixeira20/odysseus` agent runtime branches and other PR contributors.

## Supplemental coverage and limitations

The root collection contains direct forks; nested descendants are not necessarily returned. All ten direct parents advertising children were queried, identifying 18 additional descendant repository records absent from the direct snapshot, three with post-creation pushes. All 18 advertised zero children; thus 2,180 public fork records observed, including Theseus. This is the visible API network at retrieval, not a guarantee about stale metadata or deleted/private repos. See `coverage/descendants.tsv` and `coverage-audit.md`.

A fixed-seed month-stratified spot-check sampled 30 metadata-inactive direct forks (29 accessible), plus three purposive inactive parents. From 76 random-sample heads: 40 upstream ancestry, 19 PR refs, 17 exact same SHA in other scanned direct forks, no unmatched heads. All three purposive heads were known upstream. This supports using push metadata as a cost-saving screening signal, not a mathematical exclusion. See `coverage-audit.md`, `coverage/sample-heads-classified.tsv` and `coverage/sample-summary.tsv`. All 18 nested descendants were scanned; 11 unmatched heads include six Tauri packaging branches and one MLX backend branch. The 1,479 low-signal rows are retained explicitly so a future full network sweep can cover them without redoing inventory.

The six failed active repositories are recorded in `unavailable-repos.tsv`; GitHub metadata lookup also returned 404 for each. They could have been removed, renamed, or made private between snapshots. There is no evidence of their independent commits, so they are neither scored as innovation nor silently dropped.

The coordinator completed a separate merge-base and diff-based screen of the 1,357 distinct unknown and shared-unknown SHAs (1,298 + 59). Initial graph results in `ancestry-screen.jsonl`: 1,248 verified ancestry/diff records and 109 with no common ancestor. Disconnected histories require separate root-tree reconciliation rather than automatic exclusion (Faustus has an exact root-tree match to upstream). See the coordinator’s consolidated ancestry audit for that second-stage reconciliation. Exact head SHA dedup cannot detect equivalent patches rewritten by rebases, cherry-picks, or independent implementation. The next stage must verify each selected candidate's merge base, commit range and changed paths, compare patch identities where appropriate, and compare the substantive behavior against Theseus. A SHA outside known ancestry is **not** evidence of usefulness or quality. Do not claim all 2,162 forks received source-level review.

## Reproduction and data files

Authoritative source endpoints:

- [Root metadata](https://api.github.com/repos/odysseus-dev/odysseus)
- [Theseus metadata](https://api.github.com/repos/Lodactio/odysseus-theseus)
- [Direct fork collection, page 1](https://api.github.com/repos/odysseus-dev/odysseus/forks?per_page=100&page=1) and pages 2–22; sorted newest-first by API default.
- Git smart HTTP `https://github.com/<owner>/<repo>.git`, all `refs/heads/*`, and upstream `refs/pull/*/head` plus `refs/pull/*/merge`.

Files:

- `fork-inventory.csv` / `fork-inventory.jsonl`: all 2,162 direct records, IDs, timestamps, advertised branches, description, repository size, metadata status and heuristic ranking. Only repo metadata, not application source.
- `candidate-queue.tsv`: 682 external post-creation-push repositories; sort prioritizes custom/renamed branches, description, stars, relative size difference and time since fork. Size comparison is to the closest known inherited metadata snapshot, not source changes; rank is a work-queue heuristic only.
- `refs-001-225.tsv`, `refs-226-450.tsv`, `refs-451-682.tsv`, `refs-680-682.tsv`: raw observed fork branch tips, separated into work partitions. Last file completes three missing final rows. Relevant error logs are separate.
- `repo-classification.tsv`: active candidates' branch classifications and counts plus metadata-only status for remaining direct records.
- `branch-classification.tsv`: every observed active branch SHA, branch name, default status, count of owners, upstream/Theseus reachability, any exact PR refs, and bot/backup flag.
- `deduplicated-heads.tsv`: non-upstream/non-Theseus candidate SHA rows with aliases and representative owner/branch. Distinct SHA does not imply distinct change.
- `triage-summary.json`: totals and coverage errors, derived from those datasets.
- `scan-refs.py` and `classify-refs.py`: read-only research reproducibility utilities.

For a fresh snapshot, use Git's CA configuration if required by the environment, and avoid substituting mutable branch names after recording SHA:

```sh
curl -sS 'https://api.github.com/repos/odysseus-dev/odysseus/forks?per_page=100&page=1'
git ls-remote --heads https://github.com/OWNER/REPO.git
git ls-remote https://github.com/odysseus-dev/odysseus.git 'refs/pull/*/head' 'refs/pull/*/merge'
git rev-list --remotes=upstream
git merge-base <pinned-upstream-dev> <fork-head-sha>
git rev-list --left-right --count <pinned-upstream-dev>...<fork-head-sha>
git log --cherry-pick --right-only --no-merges <pinned-upstream-dev>...<fork-head-sha>
git diff --stat <merge-base> <fork-head-sha>
git diff --name-status <merge-base> <fork-head-sha>
```

Inspect the delta from the **fork-specific merge base**, not a raw tree diff from current upstream, to avoid assigning inherited changes to the fork. Then look for already upstreamed/rebased equivalence, and assess adoption against pinned Theseus. Broad bulk adoption of an older branch may undo Theseus's modern decomposition, security and ownership fixes even where one idea is promising. No source changes, deployments, or fork code execution were performed.

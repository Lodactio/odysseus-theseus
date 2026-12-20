# Fork network coverage audit

**Date:** 2026-12-19. Upstream `odysseus-dev/odysseus` at `dd598be210ae1a919c84af3dfefbc12ddb60dd40`; all upstream remote refs in the pinned clone were enumerated (`git rev-list --remotes=upstream`). Theseus compare baseline is `a36dcc87246b7562cf5fc9a225f9a5e13680b403` (live dev can move). This is a coverage audit, not evidence that every fork was independently authored or tested.

## Network completeness

Root list: 2,162 unique direct forks; 2,127 reported by the root metadata's asynchronous count. The direct list excludes nested descendants. Ten listed repositories advertise nonzero fork counts. Querying their REST fork lists with `per_page=100` returned 18 distinct additional public forks; all 18 advertise zero children. All 18 were absent from root listing, so observed public network is **2,180 fork repositories** (includes Theseus itself). The exact descendant inventory is in `coverage/descendants.tsv`.

| Immediate parent | Additional descendants |
|---|---:|
| pewdiepie-archdaemon/odysseus-1 | 9 |
| bitboody/odysseus | 1 |
| CommanderTurtle/diogenes | 1 |
| desmvu/odysseus | 1 |
| Dr-Droid-14-21/odysseus | 1 |
| jjjzu/odysseus | 1 |
| johanesberten-sketch/odysseus | 1 |
| josuediazflores/odysseus | 1 |
| render-examples/odysseus-render | 1 |
| thelivingearthway-lab/odysseus | 1 |

Source: [root forks REST endpoint](https://api.github.com/repos/odysseus-dev/odysseus/forks?per_page=100), then `https://api.github.com/repos/{parent}/forks?per_page=100` for each parent. Counts are observations, not promises about deleted/private repos or eventual-consistency gaps.

## False-negative audit for metadata triage

The 1,479 direct forks with no observed post-fork push are not proven unchanged. Draw a fixed-seed (20261219) random sample with Python `random.Random`, after sorting each creation-month stratum lexicographically by full repo name; five per month from Jul–Dec (30), plus three purposive inactive parents (not part of random sample). Enumerate all current branch refs using `git ls-remote --heads`. Distinguish exact upstream reachability from upstream PR-head matches (captured `refs/pull/*`) and identical tips among screened active forks. This last class is not by itself proof of origin; replicated historic branch names/tips are particularly suggestive of inherited rather than independent work.

| Sample | Repos | Heads | Reachable upstream | Exact upstream PR ref | Identical tip in scanned direct fork | Unmatched head |
|---|---:|---:|---:|---:|---:|---:|
| Random month-stratified | 30 (29 accessible) | 76 | 40 | 19 | 17 | 0 |
| Purposive inactive parents | 3 | 3 | 3 | 0 | 0 | 0 |
| All nested descendants | 18 | 38 | 18 | 6 | 3 | 11 |

One random sampled repo (tmsvetlanawale/odysseus) was inaccessible over public Git transport. The 17 shared unknown direct-sample heads were present elsewhere in the active inventory; e.g. `049a81b94` (historic main backup) occurs in 134 direct forks, `98c1fd50a` (fix/api-token-agent-authorization) and `22c0f45e3` (security forward-fix) in 143 each. Four sampled inactive direct forks carry unreachable heads, all already present in the active triage or exact PR references; there are no newly observed candidate heads in this sample. This supports (but does not prove) the precision of the screening heuristic.

Artifact: `coverage/sample-summary.tsv`, `coverage/sample-heads.tsv`, `coverage/sample-heads-classified.tsv`. Classification uses exact SHA identity, not names or timestamps. Sampling 29 accessible forks cannot exclude rare dormant innovations; a future full ref crawl could resolve the remaining 1,449 inactive metadata-only rows. In particular, renamed forks, forks inheriting a non-root parent's independent commits, precreation timestamps, rewritten branches and deleted refs can evade the metadata filter.

## Nested candidates

Only three nested repos show post-creation pushes. All nested repos were nevertheless ref-scanned because inheritance from the immediate parent can hide work.

| Repo | Unmatched branch heads | Triage |
|---|---|---|
| [CocoLng/odysseus-tauri](https://github.com/CocoLng/odysseus-tauri) | `tauri` f0abeccb1, `fix/tauri-docker-compose` 3ee08ab21, `fix/tauri-installer` 4779817f3, `fix/tauri-linux` 69c07d8a7, `fix/tauri-macos` 6faee5c6c, `fix/tauri-macos-install-timeout` 43656777a | Substantive packaging desktop cluster; parent bitboody has its own `tauri` tip f07093574. Deduplicate via merge base and patch history, not separately as six features. |
| [jjmatos/odysseus](https://github.com/jjmatos/odysseus) | `patch-1` 8e6489bb5, `patch-2` 0e54e00df | Inspect two small patches before ranking. |
| [sidstuff/odysseus](https://github.com/sidstuff/odysseus) | `feat/mlx-backend-v2` ddd77d3c8 | Potential Apple Silicon inference backend; inspect ancestry, dependencies and provider architecture before deciding. |
| [notthegut09-pixel/diogenes](https://github.com/notthegut09-pixel/diogenes) | `dev` 77b44fc00 | No postfork push. Inherited immediate parent snapshot likely, explicitly unresolved pending ancestry. |
| [hieucutevl2/odysseus](https://github.com/hieucutevl2/odysseus) | `dev` 41c87b548 | No postfork push. Inherited immediate parent snapshot likely, explicitly unresolved pending ancestry. |

The other nested heads are exact reachable, upstream-PR, or identical direct-fork tips. Research-only; no application code changed. No fork code was executed.

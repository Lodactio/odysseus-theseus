# Case study: the dev-thin campaign

Read on 2026-12-26, for [campaign 251](https://github.com/Lodactio/odysseus-theseus/issues/251). The campaign is [issue 241](https://github.com/Lodactio/odysseus-theseus/issues/241) with [pull request 245](https://github.com/Lodactio/odysseus-theseus/pull/245). It makes the browser client lighter and moves work to the server. It was merged into `dev` as `391f9af9` on the same day. Nothing in it was changed for this study.

It shows how a campaign ran before there was a policy for one, and which rules came from that. The first lessons were taken at `a5cb67b1`, while it was still running. The later ones come from its [finding on the cache name](https://github.com/Lodactio/odysseus-theseus/issues/251#issuecomment-8104005945) and its [retrospective](https://github.com/Lodactio/odysseus-theseus/issues/251#issuecomment-8104760866), which its coordinator wrote.

## How it ran

| Time (UTC) | Event |
| --- | --- |
| 19:12 | Five slices merged into `dev-thin`, and one draft pull request opened into `dev` |
| from 19:15 | GitHub's checks fail: the application cannot be imported |
| 19:45 | [Acceptance report](https://github.com/Lodactio/odysseus-theseus/issues/241#issuecomment-8101721467) for `17d706e3`, with 47 selected tests and a measurement on a static file server. Promotion requested. The application still could not start |
| 20:05 | [Second report](https://github.com/Lodactio/odysseus-theseus/issues/241#issuecomment-8102096941) for `a5cb67b1`, after a full-stack test and an independent audit. It calls all gates green that the environment allows, and requests promotion |
| 20:30 | GitHub's checks for `a5cb67b1` have finished. Three of six pytest shards and the native test suites failed, for [three causes](https://github.com/Lodactio/odysseus-theseus/issues/241#issuecomment-8102582252) |
| 21:20 | [The three causes are corrected](https://github.com/Lodactio/odysseus-theseus/issues/241#issuecomment-8103545759) in `34c96507`. One Chromium shard still fails on another copy of the old cache name, in a photo editor test. The macOS job gets no machine |
| 21:45 | [All copies of the name are replaced](https://github.com/Lodactio/odysseus-theseus/issues/241#issuecomment-8104012931) in `b2430a58` |
| 22:17 | 33 of 34 checks pass. Promotion is held, because the [macOS job never started](https://github.com/Lodactio/odysseus-theseus/issues/241#issuecomment-8104633431) |
| 22:22 | The owner [accepts that one check for that one commit](https://github.com/Lodactio/odysseus-theseus/issues/241#issuecomment-8104744300). Merged, with [the final numbers](https://github.com/Lodactio/odysseus-theseus/issues/241#issuecomment-8104760215) |

## What was found, and what came of it

| Observation | Rule | Checked by |
| --- | --- | --- |
| Selected tests passed while `routes/cookbook_routes.py` lacked an import and the application could not start | The combined result must start. A subset of the suite is targeted tests | `check promote` needs GitHub's checks to pass on the commit |
| The second report was sent while GitHub's checks were running. They failed | The same | The same: an unfinished check blocks |
| Tests with stand-ins passed. The real SQLite store showed that a job lost its pending approvals when a client reconnected | Acceptance uses the real component where the builder used a substitute | People. No tool can see it |
| An independent audit found unsafe identifiers in internal request paths, after the builder had called the work complete | Someone who built none of it examines the candidate, and examines security corrections again | People. The record needs a link to the validation |
| The code was hardened after the 609 tests had run, and a few tests were repeated | Evidence belongs to one commit. Repeat what the correction can affect | `check promote` refuses evidence for another commit |
| "Not verified here: live providers, real devices" stood beside "all gates green" | A reported gap is still a gap: not verified blocks, unless the owner waives the criterion | `check promote` refuses an open criterion |
| Two rounds of corrections were made at once, without asking | A failed gate returns the campaign to implementation, within the approved scope | The phase does not stop `slice_merge` |
| The measuring script and the full-stack test were first written for one run, then committed | Validation tools that will be useful again are part of the deliverable | People |
| 226 lines of the old group turn code were removed once the server did that work. One security test that looked for the old code failed | Remove what is replaced, and find out what a failing old test was guarding | GitHub's checks |
| "Per the maintainer's request", with the label `approval: proposed` and no quoted decision | The grant is recorded with words, date and source | `check` refuses without a record |
| Its state was spread over a description, comments and a pull request | One record and one table in the parent issue | People |
| Removing the old group turn code also removed the call that made image addresses safe. A security test noticed, the audit before it had not | List what a removed block did besides its main purpose, and show where that happens now | GitHub's checks, for what a test covers |
| A Cookbook change renamed the service worker's cache. Three tests and a tool had copies of a release's name. Two of the tests failed on GitHub. The second failed one candidate later, because the browser tests had been skipped while the test manifest was incomplete | Shared-contract impact check: find every consumer first. Compare with the owner of a value instead of copying it | People, with the code graph and a text search |
| The old cache name used to test eviction stayed fixed, on purpose | Fixed expectations stay where they catch an unexpected change. Someone else reviews a generalized assertion | People |
| A new Node test was missing from the manifest, which only GitHub noticed | Run the fast checks of the whole repository first | `tests/test_coverage_decision.py` |
| The macOS job was cancelled after 15 minutes without a single step. The same job had passed at `a5cb67b1` and was stuck on `dev` too | Tell a regression, a stale test and the infrastructure apart by comparison. The owner's acceptance names one commit and one check | `check promote` keeps refusing, so the words are quoted |
| This campaign found the causes of red checks in that one, and that one sent its lessons back, through issues | Report a defect to the other campaign, and change nothing on its branch | People |

Things that already worked, and were kept: `--no-ff` merges from which the slices can be read back, one draft pull request that gives the branch GitHub's checks, closing the pull requests that the branch contains (#242 and #243), counts reported apart from timings, and timings as the middle of several runs.

The cases that the checker can detect are tests in `tests/test_campaign.py`, with names that start with `test_dev_thin_`.

## Baseline for later campaigns

What this campaign needed without the policy, as far as its records show. A later campaign can report the same measures, which the `campaign-management` skill names.

| Measure | dev-thin |
| --- | --- |
| Owner decisions | 4 reported: authorization, a stricter acceptance bar, the scope of two follow-up issues, and accepting the macOS check |
| Validations rejected | Not recorded as such. 4 audits are reported. At least the first found a blocker |
| Acceptance iterations | 4 candidates: `17d706e3`, `a5cb67b1`, `34c96507`, `b2430a58` |
| Setup time | Not recorded |
| Issue opened to merge into `dev` | 17:02 to 22:22 UTC, 5 hours 20 minutes. When the owner authorized it is not recorded |
| Defects found after the first acceptance report | The missing import, the SQLite progress error, unsafe paths, the lost image check, the manifest, and the cache name |

The scope of a campaign changes all of these. One that only changes documents, such as campaign 251, is not comparable.

## Limits

- One campaign, with one coordinator, on one day. It says nothing about two campaigns that touch the same files.
- The table shows what the rules would have refused. It does not show that agents follow them: nothing forces anyone to run the checker ([issue 253](https://github.com/Lodactio/odysseus-theseus/issues/253)).
- The number of tests, the measurements, the SQLite defect and the audit are quoted from that campaign's reports. Only the failing import, the merge, the commits, the lost image check and GitHub's checks up to `a5cb67b1` were verified for this study.

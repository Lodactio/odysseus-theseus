# Case study: the dev-thin campaign

Read on 2026-12-26 at `a5cb67b1`, for [campaign 251](https://github.com/Lodactio/odysseus-theseus/issues/251). The campaign is [issue 241](https://github.com/Lodactio/odysseus-theseus/issues/241) with [pull request 245](https://github.com/Lodactio/odysseus-theseus/pull/245). It makes the browser client lighter and moves work to the server. It was still open when this was written, and nothing in it was changed for this study.

It shows how a campaign ran before there was a policy for one, and which rules came from that. It is a snapshot, not the state of that work.

## How it ran

| Time (UTC) | Event |
| --- | --- |
| 19:12 | Five slices merged into `dev-thin`, and one draft pull request opened into `dev` |
| from 19:15 | GitHub's checks fail: the application cannot be imported |
| 19:45 | [Acceptance report](https://github.com/Lodactio/odysseus-theseus/issues/241#issuecomment-8101721467) for `17d706e3`, with 47 selected tests and a measurement on a static file server. Promotion requested. The application still could not start |
| 20:05 | [Second report](https://github.com/Lodactio/odysseus-theseus/issues/241#issuecomment-8102096941) for `a5cb67b1`, after a full-stack test and an independent audit. It calls all gates green that the environment allows, and requests promotion |
| Later | GitHub's checks for `a5cb67b1` finish. Three of six pytest shards and the native test suites failed, for [three causes](https://github.com/Lodactio/odysseus-theseus/issues/241#issuecomment-8102582252) |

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

Things that already worked, and were kept: `--no-ff` merges from which the slices can be read back, one draft pull request that gives the branch GitHub's checks, closing the pull requests that the branch contains (#242 and #243), counts reported apart from timings, and timings as the middle of several runs.

The cases that the checker can detect are tests in `tests/test_campaign.py`, with names that start with `test_dev_thin_`.

## Limits

- One campaign, with one coordinator, on one day. It says nothing about two campaigns that touch the same files.
- The table shows what the rules would have refused. It does not show that agents follow them: nothing forces anyone to run the checker ([issue 253](https://github.com/Lodactio/odysseus-theseus/issues/253)).
- The number of tests, the measurements, the SQLite defect and the audit are quoted from that campaign's reports. Only the failing import and GitHub's checks were verified for this study.

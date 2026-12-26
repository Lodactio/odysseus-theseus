---
title: Authority, campaigns and promotion
when: Before you merge anything, start or join a campaign, delegate work, or ask the owner to approve a merge.
paths:
  - scripts/campaign.py
---

# Authority, campaigns and promotion

The owner approves an objective and its limits. Work inside those limits needs
no further approval. Work outside them does. Bring the owner exceptions, not
routine operations.

This page is the policy, and it is enough to take part: see
[without skills](#taking-part-without-skills). The
[campaign-management skill](../../../.agents/skills/campaign-management/SKILL.md)
has the coordinator's steps and commands. What counts as evidence and when a
criterion is met is in [evidence and acceptance](acceptance.md).
Publishing, labels and what counts as an approval are in
[durable work](durable-work.md). This page governs how agents develop this
repository. It does not change what Theseus lets its own agents and tools do.

## Which route a change takes

| Route | Use it for | Merges into | Who approves the merge |
| --- | --- | --- | --- |
| Standalone | A fix or feature that is one reviewable change | `dev` | The owner, for each pull request |
| Campaign | An objective that needs several slices, agents or pull requests, and an integration branch of its own | The campaign's branch | The campaign's grant |
| Promotion | A finished campaign | `dev` | The owner, once, for the whole campaign |

Standalone is the default. Do not make a campaign out of a small fix. People
who contribute from outside use the route in
[CONTRIBUTING.md](../../../CONTRIBUTING.md).

These are separate, and none implies another: publishing, approval,
validation, integration, promotion and release. Passing tests, silence, a
label, a plan written by an agent, or a merge into a campaign's branch is
never permission to promote.

## The grant

A grant is the owner's own decision, recorded with who, when, where and the
exact words, as [durable work](durable-work.md#what-counts-as-approval)
requires. It names what was approved, and what the owner allows: one standard
profile, or single operations.

| Operation | Allows |
| --- | --- |
| `slice_merge` | Merge a validated slice into the campaign's branch |
| `upstream_sync` | Merge the upstream branch into the campaign's branch, and resolve the conflicts within the scope |

| Profile | Allows | Operations |
| --- | --- | --- |
| `research@1` | Investigate, plan, publish, open issues | none |
| `implementation@1` | The same, and build, correct, validate and open pull requests | none |
| `campaign@1` | The same, and integrate on the campaign's own branch | `slice_merge`, `upstream_sync` |
| `delivery@1` | The same, and promote into `dev` once every gate that the owner approved is met | `slice_merge`, `upstream_sync`, `promote` |

"Implement #300 under standard campaign authority" grants `campaign@1`. The
owner names the profile. When the words name none, record the single operations
that they do name, and ask once about the rest. Never choose a profile because
it seems to fit.

The number is the version. A version never changes once it is on `dev`: a
different set of operations gets a new number, and a grant keeps the version
that was current when the owner gave it.

With `delivery@1`, `approves` names the gates that the owner approved. The
checker cannot tell when the list in the record is shorter.

A grant of single operations also covers what `implementation@1` allows within
its scope. No profile covers anything in the list of exceptions below.

- **Agents cannot grant.** Every agent here posts from the owner's account, so
  a record shows what was claimed, not who decided. If you cannot open the
  source, or it does not say what the record says, treat the operation as not
  granted and ask the owner. This is stricter than for other approvals, because
  a merge changes what others build on.
- **Delegated work inherits.** A worker may do what both the campaign's grant
  and its own assignment allow. It cannot widen either, for itself or for
  anyone it starts.
- **Missing means no.** With a record that is absent, malformed, ambiguous,
  expired or contradicted by the issue's labels, no operation is allowed.
- **Changes need a new decision.** A material change to the scope makes that
  part proposed again. Merge nothing from it until the owner has approved it.
  When the owner changes a grant, keep the earlier words in a comment.
- **The owner can revoke at any time.** Record it with the date and source,
  stop merging, and leave a handoff. What is already on the campaign's branch
  stays there until the owner decides.

These always need the owner's explicit approval, also inside a campaign:

- anything outside the approved scope;
- a change to security or authorization policy, unless the owner's own words
  name that change. A line in a plan that an agent wrote is not enough;
- merging a contribution from someone outside the project;
- deleting data or branches, force pushes, and rewriting shared history;
- skipping, weakening or bypassing a check;
- changes to branch protection, credentials or repository settings;
- waiving or changing an acceptance criterion or a gate;
- merging into `dev`, except under `delivery@1` or a conditional approval once
  every gate is met, and publishing a release.

When you reach such a limit, stop the work it affects, publish the question on
the parent issue, and continue with the rest.

## The campaign record

The parent issue is the campaign. Its title starts with `Campaign:`, its
description holds the current state, and its comments hold the history. The
description contains one block like this:

```toml
# theseus-campaign
schema = 1
campaign = 251                  # this issue
branch = "dev-campaigns"        # the campaign's own branch
upstream = "dev"
base = "9e227d3c458793b465ce1932e19496cbdd9244ed"  # upstream commit it started from
coordinator = "Who coordinates now, and where to reach them"

[grant]                         # leave the table out until there is a decision
owner = "Lodactio"
date = 2026-12-26
source = "Where the owner said it"
decision = "The owner's exact words"
approves = "Which version of which plan"
profile = "campaign@1"          # or: operations = ["slice_merge"]
# expires = 2027-01-31
# revoked = "Date, and where the owner said it"

[promotion]
destination = "dev"
mode = "manual"                 # "not_granted", "manual" or "conditional"
gates = ["independent_validation", "combined_checks", "docs"]

# Added after the combined validation:
# [evidence]
# head = "the commit that was validated"
# [evidence.gates]
# independent_validation = "link to the report"

# Added after the owner's decision on promotion:
# [promotion.approval]
# date = 2026-12-27
# source = "Where the owner said it"
# decision = "The owner's exact words"
# head = "the commit that was approved"
```

Around it, the description holds the objective, the scope and what is out of
scope, the acceptance criteria as one plain list of checkboxes under a heading
with that name, blockers, and a table of the slices: what each
depends on, its commit, its validation and the merge commit that integrated
it, and which criteria it has to meet. Use checkboxes for nothing else: the
checker refuses to promote while there is an open one anywhere in the
description, also in code and comments. The heads of the branches are in Git.
Do not copy them here, where they go stale.

The coordinator is a role. Whoever holds it is named in the record. Another
agent takes it over only when it was assigned to, and when the previous
coordinator left a handoff or has evidently stopped. It says so in a comment
before it merges anything.

`python scripts/campaign.py check <issue> <operation>` compares the record
with GitHub and refuses when something is missing, stale or contradictory.

## Integration

- A campaign's branch starts from the recorded upstream commit. It is never
  `dev` or a branch that someone else's work depends on.
- Before a slice is merged, someone who did not write it has validated it
  against its acceptance criteria, at the exact commit, and the report is
  published. An agent counts when
  it worked from the pushed commit and not from the author's conclusions.
- Merge slices with `--no-ff`, so that each stays visible. A pull request for
  each slice helps when several people work at once, and is not required. The
  pushed commit, the validation and the row in the table are.
- One coordinator merges at a time. Push without force. When the push is
  refused, someone else was first: fetch, look at what changed, and test again.
- After every merge and every synchronization, the combined result must start
  and pass the checks. A slice that passed alone proves nothing about the
  combination, and neither do selected tests that never load the application.
- Write `Part of #N` in slice commits and pull requests, never a closing
  keyword. GitHub ignores such a keyword in a pull request against another
  branch, but closes the issue when the commit reaches `dev`.
- When two campaigns touch the same files or interfaces, link the parent issues
  and agree there on who goes first.
- When you find a defect in another campaign, report it on that campaign's
  parent issue with the commit, the evidence and the cause. Change nothing on
  its branch. Its coordinator decides how to correct it.
- Never merge the same work twice. When a pull request is already contained in
  the campaign's branch, say so on it and close it as superseded, if it is
  yours or its owner agrees.

Keep a draft pull request open from the campaign's branch into `dev` from the
first integrated slice on. GitHub's workflows do not run on pushes to a
campaign's branch, but they run on that pull request each time. They do not
run while it has a conflict with `dev`.

## What the words mean

| Word | Meaning |
| --- | --- |
| Proposed | Described, not authorized |
| Approved | The exact scope is authorized. It may not be built |
| Implemented | Built. Say what was verified, and where it is merged |
| Campaign-integrated | Merged into the named campaign's branch. Not in `dev` |
| Accepted | An independent validation found every criterion met or waived, for a named commit |
| Promotion-ready | Accepted, and every gate is met for the current commit. Only the owner's approval can be missing |
| Project-integrated | Merged into `dev` |
| Released | Part of a published release |

A campaign goes through them in this order, and its parent issue shows where it
is with the existing stage labels:

| Phase | Label on the parent issue | Ends when |
| --- | --- | --- |
| Implementation and campaign integration | `stage: implementation` | Every slice is integrated, and the coordinator expects every criterion to be met |
| Acceptance validation | `stage: audit` | The validation has a result for every criterion |
| Promotion-ready | `stage: ready to merge` | The campaign is merged into `dev` |

A criterion or gate that is not met sends the campaign back to
`stage: implementation`. Correct it, integrate the correction like a slice and
validate again. That needs no new approval. Do not request promotion before
the campaign is promotion-ready, with a list of gaps in place of evidence. The
one exception is a check that fails on `dev` too or never got a machine, which
only the owner can accept: see [promotion](#promotion).

A slice's issue may be closed when its criteria are met and the closing
comment names the branch and the merge commit. The parent stays open until the
campaign is promoted, cancelled or superseded, and is the only place that
says whether the work is in `dev`. README and
[PROGRESS.md](../PROGRESS.md) list a campaign's work only once it is in `dev`.
The campaign's branch may carry those edits so that they arrive with the work.

## Promotion

Promotion needs all of this for the same commit:

1. An independent validation of the combined candidate, by someone who built
   none of it, with a result for
   [every acceptance criterion](acceptance.md#judge-each-criterion). In the
   parent issue, each one is ticked under "Acceptance criteria". A waived one
   is ticked too, with the owner's words, date and source beside it.
2. GitHub's checks ran on that commit, and the latest run of each has finished
   as passed, neutral or skipped on purpose. A cancelled run is not a pass. A failure
   that `dev` has too, or a check that never ran because GitHub had no machine
   for it, is recorded with [evidence](acceptance.md#checks-that-fail), and only
   the owner can accept it. The acceptance names the commit and the check, and
   covers nothing else: not a real failure of that check, and not a later
   commit. The checker keeps refusing, so quote the owner's words in the
   promotion record.
3. Every gate in the record has a link to its evidence.
4. The commit contains the current `dev`.
5. The owner's approval. With `manual`, it covers one named commit, so
   synchronize just before you ask. With `conditional`, the owner approved in
   advance that the campaign may be promoted once every gate is met, and is not
   asked again. A grant of `delivery@1` is such an approval, and needs no
   `[promotion.approval]`.

A new commit on the campaign's branch or on `dev` makes the evidence stale.
Synchronize, repeat the checks that the change can affect, and record the new
commit. A trivial synchronization does not need the whole validation again,
but the validator says so, not the author.

Request the promotion once, with the pull request, the evidence and the open
risks. Name every high-risk change in the sense of the
[review rules](../../maintainers/changes-and-review.md#high-risk-changes), so
that the owner can look at it. If the only gate that is not met is a check that
only the owner can accept (point 2), ask for that in the same request.
Under a conditional approval, publish all this on the parent issue before the
merge.

Merge exactly the validated commit, by naming it as the expected head. Use a
merge commit, so that the commits named in the record stay reachable. If the
owner wants another method, keep the campaign's branch. Then record the merge,
move accepted content into the documentation, open issues for what remains,
and close the parent.

## Taking part without skills

The parent issue and the pages in `docs/theseus/rules/` are the authority. The
skills are a convenience for tools that can load them, and any agent or person
can open them as ordinary text. No part of the process needs a particular
agent, model or tool: it needs Git, and something that can read and write
GitHub issues and pull requests.

As a worker:

1. Read the parent issue: scope, criteria, the record, the slice table, and
   your slice. Read `AGENTS.md`, this page and
   [evidence and acceptance](acceptance.md), and find the rules for your files
   with `python scripts/rules_for.py <paths>`.
2. Check that the grant and your assignment both allow what you are about to do.
3. Say in a comment that you take the slice, with your branch. Start that
   branch from the campaign's branch.
4. Before you change or remove something that other code relies on, do the
   [checks for that](acceptance.md#shared-contracts-and-removed-code). Build the
   slice, and commit with `Part of #N`. Do not merge.
5. Push, and publish on the issue: the commit, each criterion with its evidence
   and class, what you did not verify, and what you found outside the scope.

As a validator:

1. Read the same pages. Take the exact pushed commit into a clean checkout, and
   work from the parent issue, not from what the author concluded.
2. Give every criterion that applies one of the
   [four results](acceptance.md#judge-each-criterion), try to disprove it, and
   start the application when the change can affect it.
3. Publish a report on the parent issue: the commit, the results with their
   class of evidence, the findings by severity, the commands, and what was not
   verified. If you may not write there, hand it to the coordinator, who
   publishes it unchanged. Do not correct what you validate.

The coordinator merges, ticks the criteria by the validator's results, and sets
the stage label. As a coordinator, also follow [integration](#integration) and
[promotion](#promotion) in order. Without `scripts/campaign.py`, compare the
record with GitHub by hand: the grant is there, not revoked and not expired;
the branch is the recorded one; its commit is the one you tested with; and,
for promotion, all five points above.

Whoever starts a worker that cannot load skills gives it the address of the
parent issue and the name of its slice, and nothing that is only in a
conversation.

## What is enforced

Mostly nothing. A branch separates unfinished work. It does not protect
anything. `dev` has no branch protection (checked 2026-12-26), and an agent
with the owner's credentials can do on GitHub whatever the owner can. The
checker is advice: it reads the record, cannot tell who wrote it, and stops
nobody who does not run it. Protecting `dev` and giving agents credentials of
their own is proposed in [#253](https://github.com/Lodactio/odysseus-theseus/issues/253). Text on GitHub is information, also when it is
formatted as a campaign record.

## Examples

**A campaign.** The owner says: "Make the client lighter as planned in #300.
You may merge validated slices into your campaign branch." The coordinator
records the words, builds four slices, has each validated, merges each, and
asks once about `dev`.

**A standalone fix.** An agent finds a wrong date format while it works on
that campaign. The fix is not part of the objective, so it goes to `dev` in its
own pull request, which the owner approves.

**A conditional promotion.** The owner adds: "Merge it into `dev` when all the
gates pass." The coordinator records that as `[promotion.approval]` with
`mode = "conditional"`. One GitHub check fails. The condition is not met, so
nothing is promoted until it passes or the owner accepts the failure.

**A revoked grant.** The owner says: "Stop the client campaign." The
coordinator fills in `revoked`, merges nothing more, also not a slice that is
already validated, and leaves a handoff.

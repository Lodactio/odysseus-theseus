---
name: campaign-management
description: 'Run a campaign: one owner-approved objective built as several slices that integrate on their own branch and reach dev through a single promotion. Use when starting, joining, coordinating, resuming, handing over, validating, promoting or stopping a campaign, or when deciding whether a slice may be merged without asking the owner. Not for a standalone fix or pull request, and not for how to plan, build or validate a slice; KASE skills cover that.'
---

# Campaign management

Take an approved objective to a validated candidate for `dev` without asking the owner about each merge, and without merging anything the owner did not allow.

This is an organization skill, not a KASE skill. The policy is `docs/theseus/rules/campaigns.md`. Read it first: it defines the grant and its profiles, the campaign record, the phases and the promotion gates. `docs/theseus/rules/acceptance.md` defines evidence and when a criterion is met. This skill adds steps and commands, not rules. Use `project-coordination` for every step that touches an issue. `R=repos/Lodactio/odysseus-theseus` as there.

## Coordinator workflow
1. **Discover.** Look for a campaign that already covers the objective: `gh api -X GET search/issues -f q='repo:Lodactio/odysseus-theseus is:issue is:open in:title Campaign'`. Also search issues, open pull requests and branches for overlapping work. Join or extend what exists. If one reviewable change is enough, use the standalone route.
2. **Propose.** Open the parent issue with the objective, scope, exclusions, acceptance criteria as a checklist under that heading with the class of evidence each needs, slices with their dependencies, and the campaign record without `[grant]`. Label it `approval: proposed`. Ask the owner once, for the scope and for a profile together.
3. **Record the grant.** Copy the owner's words, the date, the source and the approved version into `[grant]`, and the profile that they name, or only the operations that they cover. Leave out what you would have to infer, and ask for it once, while the rest goes on. If the owner's request already contains the grant, record it and start.
4. **Create the branch** from the recorded upstream commit, and claim the coordinator role in the record.
5. **Assign slices.** Give each worker the parent issue, the slice's criteria, the KASE skill to use (or, for a worker that cannot load skills, the policy's section on taking part without them), the branch to start from and to return to, the files, interfaces and shared contracts that other slices own or that this one changes, and what it may not do. Workers push their own branch and publish evidence, also about high-risk parts. They do not merge. Use separate checkouts for parallel work.
6. **Integrate one slice at a time:**
   1. Check that the slice stays in scope, that its dependencies are integrated, and that someone else validated this exact commit (`engineering-validation`). Publish the report before you merge.
   2. Check the grant again, because it can have been revoked: `python scripts/campaign.py check <issue> slice_merge --into <branch> --expect-head <commit you start from>`.
   3. `git merge --no-ff <slice commit>`, start the application itself unless only documentation changed (selected tests and a static file server do not load it), and run the checks that the combination can affect.
   4. `git push origin <branch>`, never with force. If it is refused, drop your local merge, start again from the fetched branch, look at what changed and repeat from 6.1.
   5. Update the slice's row in the parent issue: commit, validation, merge commit, what remains.
   6. After the first slice, open the draft promotion pull request, so that GitHub's checks run on every push. Read their results. A red check on the campaign's branch is the next task.
7. **Synchronize** when `dev` changes something the campaign uses, and before the final validation. Check `upstream_sync`, merge `dev` without rewriting history, resolve conflicts within the scope, and test again. Record the upstream commit.
8. **Validate the whole.** Give an independent validator the parent issue and the pushed commit, not your conclusions. Set `stage: audit`. The validator tries to disprove that each criterion is met on the combined candidate, runs the application, and reads the GitHub checks. If any criterion or gate is not met, other than a check that only the owner can accept (point 2 under Promotion in the policy), set `stage: implementation`, correct it as in step 6 and validate again, without asking the owner. Open issues for residual work and warnings as you find them. When everything else is met, tick the criteria, record `[evidence]` and set `stage: ready to merge`.
9. **Promote.** Run `python scripts/campaign.py check <issue> promote`. With `mode = "manual"` the only objections left should be the missing approval and failed checks that you ask the owner to accept: mark the pull request ready and ask the owner once, with the commit, the evidence, the high-risk changes and the open risks. Record the answer and run the check again. With `mode = "conditional"`, do not ask again. Merge only when the check has no objection other than a failure that the owner accepted in words quoted in the record, and merge exactly the validated commit, by giving it as the expected head (`sha` in `PUT $R/pulls/N/merge`).
10. **Close.** Record the merge commit, reconcile the documentation, close or supersede duplicate pull requests, check that replaced implementations are gone or have an issue, and that reusable checks are committed. Link the issues for what remains, publish the report, and close the parent. Delete a branch only when the owner allowed it and nothing depends on it.

## As a worker
Read the parent issue before you change anything. Your authority is what the grant and your assignment both allow. Return a pushed commit with evidence for each criterion, what you did not verify, and `Part of #N`. Report work that turns out to be out of scope instead of doing it.

## When something blocks
Stop the affected slice only. Publish the question on the parent issue with the evidence, the alternatives and a recommendation, and continue with slices that do not depend on it. A routine defect inside the scope, a failed gate or an issue to open is not a question for the owner. A change of scope, a waiver, a policy decision or a missing grant is.

When you stop for any reason, the parent issue must be enough to continue. Use the handoff in `docs/theseus/rules/durable-work.md` and add:

- the record, with the grant and what it does not cover;
- the slice table, with slices in progress and who has them;
- the campaign branch's commit, the upstream commit it contains, and the state of its GitHub checks;
- merges that were started and not finished, and pull requests that duplicate integrated work;
- the next action, and who has to take it.

To take over, make sure that you were assigned to and that the previous coordinator left a handoff or has evidently stopped, and claim it in a comment. Read the record and the comments and open the source of the grant. If you cannot open it, ask the owner to confirm the grant before you merge. Compare the table with `git log --first-parent <base>..<branch>`, and put yourself in `coordinator`. When the table and Git disagree, Git shows what was merged and the table has to be corrected.

## Report
At promotion or closure, publish what can be measured, with these names so that campaigns can be compared: owner decisions (each with its reason and how long it waited), rejected validations out of all validations, acceptance iterations (candidates until one was accepted), setup time (grant to the first slice commit), time from grant to accepted integration and to the merge into `dev`, conflicts, defects found after integration, and tokens where the host reports them, with cache reads apart. A baseline is in `docs/theseus/validation/2026-12-26-dev-thin-campaign-case-study.md`. Say how the scopes differ before you compare. Do not close early or skip a check to improve a number. Say also what the campaign ran into that these rules did not cover, and open an issue for the rule that is missing. Campaigns are how the rules are tested.

## Deliverable
A parent issue with a current record and slice table, a campaign branch that contains exactly the slices in the table, and one promotion pull request with the evidence for its current commit.

## Completion gate
Every merge falls under a recorded operation. Every slice names its independent validation. The evidence is for the current commit, and every criterion is met or waived by the owner. Nothing is called delivered that is only on the campaign's branch, and the promotion was either approved by the owner or is waiting for it. Another agent could continue from the parent issue alone.

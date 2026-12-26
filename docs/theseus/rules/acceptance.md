---
title: Evidence and acceptance
when: Before you say that something is verified, validate someone's work, judge acceptance criteria, or leave work unfinished.
paths: []
---

# Evidence and acceptance

Building something and accepting it are two different steps. The builder shows
that it works. Acceptance tries to show that it does not.

This page applies to every task. How a campaign passes through acceptance to
`dev` is in [campaigns](campaigns.md). What a validator
does in a campaign is [there too](campaigns.md#taking-part-without-skills). A
fuller method is in the KASE skill [engineering-validation](../../../.agents/skills/engineering-validation/SKILL.md).

## Name the evidence

Say which class of evidence a claim rests on, with the commit, the command and
the result. Do not claim more than the class shows.

| Class | Shows | Does not show |
| --- | --- | --- |
| Static analysis | Structure: syntax, imports, rules, module graphs | That it runs |
| Targeted tests | The behaviour of the changed parts, often with stand-ins for the rest | That the parts fit together, or that nothing else broke |
| Combined regression | That the repository's whole suite, as GitHub runs it, passes on the combined commit | Behaviour that no test covers |
| Controlled integration | Real components together: the application started, a real database, local servers | That an outside service behaves like the local one |
| Browser execution | What the client does in a real browser. Say whether the application or a static file server delivered the page | Real devices and networks |
| Live infrastructure | That it works with the actual provider, device or network | That it works with the others |

A subset of the suite is targeted tests, however many tests it has. A stand-in
is evidence about the stand-in: where a test replaces storage, the network or
another component, find out whether another test uses the real one.

**Independent acceptance** is not a seventh class. It says who examined the
work: someone who built none of it, at the exact commit, using any of the
classes above. A builder's own result of any class is not independent.

## Judge each criterion

When you write a criterion, name the class of evidence it needs. If an approved
criterion names none, the validator chooses by what the criterion claims, and
says so. At acceptance, every criterion gets one of these results:

| Result | Meaning | Blocks |
| --- | --- | --- |
| Met | Evidence of the needed class, for this commit | No |
| Not met | The evidence shows a defect | Yes |
| Not verified | No evidence, or a weaker class than needed | Yes |
| Waived | The owner decided to do without it. Quote the words, the date and the source | No |

Reporting a gap honestly is necessary, and does not close it. "Not verified,
needs a real provider" is still not verified.

Acceptance tries to disprove the claim that the work is complete:

- question what the builder assumed: what was replaced by a stand-in, what was
  only started and never used, what was measured without the application;
- use the real component where the builder used a substitute;
- try failure, restart, a second user, stale state and hostile input;
- read the checks that failed or did not run before the ones that passed.

When a criterion is not met, the work goes back to its builder. Correcting it
within the approved scope needs no new approval. Afterwards repeat every check
that the correction can affect, on the new commit. A correction of
security-sensitive code is examined again by someone who did not write it.

## What remains

| Decision | Who decides |
| --- | --- |
| Record residual work, a gap or a warning as an issue | Whoever finds it. Do not ask first |
| Whether it violates an approved criterion | The coordinator, or the builder when there is none, by the words of the criterion |
| Waive or change a criterion | The owner |

An issue records an obligation. It does not approve the work or change the
scope. Search for an existing issue first, and link it from the parent.

What an approved criterion requires is a **blocker**, and stays one after an
issue exists for it. What no criterion requires is **residual work**, and may
be done later. When the wording leaves it open, treat it as a blocker and ask
the owner. Never turn a requirement into future work on your own.

## What to leave behind

- **The means to check it again.** Commit a benchmark, fixture, integration
  test or validation procedure that will be useful again, with how to run it.
  It prints the commit it measured. One in a temporary directory is lost to
  everyone else. A single-use probe can stay out: put its text in the issue.
- **Measurements that can be compared.** Keep counts that are the same in
  every run apart from timings, and give timings as the middle and the range
  of several runs.
- **One implementation.** When new code replaces old code, show that both do
  the same, move the tests, and remove the old code. A test that fails because
  the old code is gone may guard something the new code still has to do. If the
  old code has to stay for a while, open an issue that says until when.

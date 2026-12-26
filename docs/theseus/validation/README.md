# Validation

Retain baseline results, regression evidence, integration checks and performance comparisons here. Distinguish executed checks from proposed tests and record the commit and environment when available.

## 2026-12-26 — Campaign case study

- [The dev-thin campaign](2026-12-26-dev-thin-campaign-case-study.md): how a campaign ran before there was a policy for one, which campaign rules and tests came from it, and a baseline for comparing later campaigns. A review of history, not test evidence for that work.

## 2026-12-26 — Integration of the approved fixes

- [Combined run of the integrated fixes](2026-12-26-integration-of-approved-fixes.md): exact commits, results and the failures that remain at `235bc8de`.

## 2026-12-25 — Three-day development review

- [Development review, December 23–25](2026-12-25-three-day-development-review.md): a milestone note on what changed and where Theseus stands, with issue and pull request statuses checked on 2026-12-26. A review of history, not test evidence.

## 2026-12-25 — Approval of mail from scheduled tasks

- [Task mail approval](2026-12-25-task-mail-approval.md): what was run for PR #175, the IPv6 tests that cannot run in the cloud container, and the open checks with a real provider.
- [External tool approval](2026-12-25-external-tool-approval.md): the security checks for PR #185, and the open checks with real services.

## 2026-12-24 — Mail code KASE evaluation

- [Mail code: KASE evaluation](2026-12-24-mail-kase-evaluation.md): live IMAP, SMTP and CalDAV checks, architecture review and Magic Begone audit at `6b2ff811`. Mail could not be read on Python 3.14 at that revision. Findings are filed as issues #78 to #87; all of them have since been fixed. Audit only; not a code fix.

## 2026-12-24 — orjson and Pillow advisories

- [Exposure check](2026-12-24-orjson-pillow-advisories.md): whether the five open `pip-audit` advisories are reachable from Theseus, at `06a0feef`. No path found. CI ignores the five IDs until a review on 2027-01-31.

## 2026-12-21 — Pre-existing CI failures

- [Pre-existing CI failures](2026-12-21-preexisting-ci-failures.md): investigation of Secret scan, pip-audit (`orjson==3.13.0`), and `ci / PR checks` failures already present on `dev` at `d1c7f02b`. Investigation only; not a code or CI fix.

## Phase 1

- [Magic Begone baseline inventory](phase-1-magic-begone/INVENTORY.md) (audit only, `a4b9289`) and its [scanner](phase-1-magic-begone/scan.py)
- [Magic Begone implementation plan](phase-1-magic-begone/PLAN.md) and its [extraction checker](phase-1-magic-begone/verify_extraction.py)
- [Magic Begone findings](phase-1-magic-begone/FINDINGS.md): duplicated definitions, implicit contracts, buried configuration, inconsistent values and latent bugs

## Historical evidence

- [Upstream main reconnaissance (9d0d372)](upstream-main-9d0d372/RECONNAISSANCE.md)
- [Resolved Python environment](upstream-main-9d0d372/PYTHON-ENVIRONMENT.txt)

The companion dependency CSV and original budget-policy patch remain in the author's Library; they are not installed as current fork evidence. The original report and its measurements concern upstream main, not this fork's newer dev baseline. See [../ARCHITECTURE.md](../ARCHITECTURE.md) for the qualification blocker.

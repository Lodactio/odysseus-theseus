# Validation

Retain baseline results, regression evidence, integration checks and performance comparisons here. Distinguish executed checks from proposed tests and record the commit and environment when available.

## Phase 1

- [Magic Begone baseline inventory](phase-1-magic-begone/INVENTORY.md) (audit only, `a4b9289`) and its [scanner](phase-1-magic-begone/scan.py)
- [Magic Begone implementation plan](phase-1-magic-begone/PLAN.md) and its [extraction checker](phase-1-magic-begone/verify_extraction.py)
- [Magic Begone findings](phase-1-magic-begone/FINDINGS.md): duplicated definitions, implicit contracts, buried configuration, inconsistent values and latent bugs

## Historical evidence

- [Upstream main reconnaissance (9d0d372)](upstream-main-9d0d372/RECONNAISSANCE.md)
- [Resolved Python environment](upstream-main-9d0d372/PYTHON-ENVIRONMENT.txt)

The companion dependency CSV and original budget-policy patch remain in the author's Library; they are not installed as current fork evidence. The original report and its measurements concern upstream main, not this fork's newer dev baseline. See [../ARCHITECTURE.md](../ARCHITECTURE.md) for the qualification blocker.

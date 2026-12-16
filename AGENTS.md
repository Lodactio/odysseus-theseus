# Odysseus-Theseus

## Objective

Evolve Odysseus into a multi-harness AI workspace while preserving its existing functionality. Models are interchangeable inference engines; harnesses are interchangeable execution engines; the workspace hosts both.

## Project constraints

- Preserve existing observable behavior and functional contracts during restructuring unless the task explicitly changes them.
- Do not redesign or rearrange the frontend without explicit authorization.
- Keep presentation, application orchestration, harness execution and shared infrastructure distinct. The core must not depend on one harness's execution strategy.
- Prefer external harness adapters over wholesale source incorporation where practical.
- Preserve upstream compatibility where practical and respect licensing and attribution.

## Project knowledge

Theseus-specific documentation lives in [docs/theseus/](docs/theseus/), separate from inherited upstream documentation. The execution plan describes the intended architecture, not a claim about current implementation.

Before changing files, run `python scripts/rules_for.py <paths>` to find the rule documents in [docs/theseus/rules/](docs/theseus/rules/INDEX.md) that govern them. `python scripts/check_rules.py` runs the strict and ratchet guards CI enforces.

Use the applicable KASE (Knowledge-Accumulating Software Engineering) skill when available. Magic Begone, documentation reconciliation and architectural conformance are independent maintenance passes, not mandatory steps during feature implementation.

When a change adds or alters user-facing behaviour, update the "Differences from upstream Odysseus" section of [README.md](README.md) in the same PR, listing only merged work, and document any new setting in [docs/theseus/CONFIGURATION.md](docs/theseus/CONFIGURATION.md).

For upstream contributions, follow [CONTRIBUTING.md](CONTRIBUTING.md). The Theseus integration branch is `dev`.

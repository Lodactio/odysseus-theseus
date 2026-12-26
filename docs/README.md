# Odysseus-Theseus documentation

This is the repository-wide guide to setup, operation, configuration, contribution, engineering, and history. Start from the task you have. The root [README](../README.md) remains the getting-started page for running the app and for the split between delivered work and the roadmap.

Theseus is the fork [Lodactio/odysseus-theseus](https://github.com/Lodactio/odysseus-theseus). Its integration branch is `dev`. Upstream Odysseus is [odysseus-dev/odysseus](https://github.com/odysseus-dev/odysseus).

## Setup

| Task | Where to read |
| --- | --- |
| Clone, configure `.env`, and start with Docker | [Root README: Quick Start](../README.md#quick-start) |
| Full install, native, GPU, HTTPS, and troubleshooting notes | [Setup guide](../website/setup.md) |
| Container credentials, upgrades, and recovery | [Container startup](container-startup.md) |
| Backups | [Backup and restore](../website/backup-restore.md) |
| Memories: the move from `memory.json`, history, memories without an account | [Memory store](memory-store.md) |

Docker Compose on this fork publishes the web UI on host port `7011` by default. Build locally: this repository does not publish a Theseus image yet. The compose files still default to the upstream image unless `ODYSSEUS_IMAGE` is set, as the root README describes.

## Operation and configuration

| Task | Where to read |
| --- | --- |
| Theseus settings: model limits, timeouts, retries, MCP, tool approval | [Theseus settings](theseus/CONFIGURATION.md) |
| Deployment `.env` values | [Setup guide: Configuration](../website/setup.md#configuration) |
| Every `ODYSSEUS_*` variable and its default | [Configuration reference](../website/configuration-reference.md) |
| Security defaults for a network-accessible install | [Security notes](../website/setup.md#security-notes), [SECURITY.md](../SECURITY.md), [THREAT_MODEL.md](../THREAT_MODEL.md) |

## Shipped work and active plans

Keep one maintained source for each of these questions:

| Question | Maintained source |
| --- | --- |
| What has Theseus already delivered? | [Theseus progress](theseus/PROGRESS.md) and [Differences from upstream Odysseus](../README.md#differences-from-upstream-odysseus) |
| Where is Theseus going? | [Theseus execution plan](theseus/EXECUTION_PLAN.md) |
| What is upstream Odysseus asking for? | [ROADMAP.md](../ROADMAP.md) (upstream help-wanted; not the Theseus plan) |

The execution plan describes intended architecture. It is not a claim that the work has landed. Confirm delivery in the progress record and in merged pull requests on `dev`.

## Contribution

Theseus changes go to `dev` of [Lodactio/odysseus-theseus](https://github.com/Lodactio/odysseus-theseus), except for slices of an [authorized campaign](theseus/rules/campaigns.md), which collect on the campaign's branch first. Follow [CONTRIBUTING.md](../CONTRIBUTING.md) for the fork workflow first.

GitHub Issues are enabled on this fork. Discussions are disabled. Search [existing Theseus issues](https://github.com/Lodactio/odysseus-theseus/issues) and [pull requests](https://github.com/Lodactio/odysseus-theseus/pulls) before starting work. Plans, findings and handoffs for work in progress are in those issues: [durable work and artifact publication](theseus/rules/durable-work.md).

Changes meant for upstream Odysseus belong on [odysseus-dev/odysseus](https://github.com/odysseus-dev/odysseus), including modularization coordinated through upstream issue [#4071](https://github.com/odysseus-dev/odysseus/issues/4071). Those routes are labeled as upstream contributions in the contributing guide.

Agent and project rules: [AGENTS.md](../AGENTS.md).

## Engineering

Theseus engineering detail lives in the [Theseus knowledge base](theseus/README.md): architecture, configuration, decisions, rules, research, and validation.

| Topic | Primary guide |
| --- | --- |
| Implementation-truth specs | [specs/_readme.md](../specs/_readme.md) |
| Frontend source and deployment | [specs/frontend.md](../specs/frontend.md), [ADR-001](frontend-architecture/ADR-001-source-and-deployment.md) |
| Notes user guide | [website/notes.md](../website/notes.md) |
| Notes module graph | [notes-module-inventory.md](frontend-architecture/notes-module-inventory.md) |
| Prompt library | [PROMPT_PILOT.md](theseus/PROMPT_PILOT.md), [ADR 0003](theseus/decisions/0003-prompt-architecture.md) |
| Security CI | [website/security-ci.md](../website/security-ci.md) |
| Documentation inventory and drift checks | [documentation-inventory](theseus/documentation-inventory/README.md), `python scripts/check_docs.py` |

The [maintainer handbook](maintainers/README.md) is inherited upstream governance; read the provenance notice at the top of that handbook before treating a named role or issue workflow as Theseus process. [website/original-harness-capability-policy.md](../website/original-harness-capability-policy.md) is inherited upstream policy, not the Theseus multi-harness plan.

Path-scoped engineering rules: [docs/theseus/rules/](theseus/rules/INDEX.md). Find the rules for files you are about to change with `python scripts/rules_for.py <paths>`.

## History

| Record | What it is |
| --- | --- |
| [Archived upstream plans](archive/upstream/plans/README.md) | Inherited upstream plans, including the tools-hardening proposal. Historical records, not current Theseus assignments. |
| [ROADMAP.md](../ROADMAP.md) | Inherited upstream help-wanted roadmap. |
| [Theseus research](theseus/research/) | Dated research. A recommendation is not adopted work unless a decision or merged change says so. |
| [Theseus validation](theseus/validation/) | Baselines and evidence reports. |
| [Documentation refactor plan](theseus/DOCUMENTATION_REFACTOR_PLAN.md) | The maintenance sequence for indexing, repairing, and later moving documentation. |

When two documents disagree, prefer current source, tests, and merged `dev` history; then Theseus pages under `docs/theseus/`; then labeled historical or upstream material. Record an unresolved conflict instead of treating an inherited plan or an intended milestone as shipped behavior.

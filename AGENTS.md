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

Humans and agents should start from the same sources:

- Getting started, delivered differences, and the Theseus roadmap split: [README.md](README.md)
- Task-oriented documentation map: [docs/README.md](docs/README.md)
- Theseus contribution destination (`Lodactio/odysseus-theseus`, branch `dev`): [CONTRIBUTING.md](CONTRIBUTING.md)
- Active Theseus plans: [docs/theseus/EXECUTION_PLAN.md](docs/theseus/EXECUTION_PLAN.md)
- Shipped Theseus work: [docs/theseus/PROGRESS.md](docs/theseus/PROGRESS.md)
- Engineering index: [docs/theseus/README.md](docs/theseus/README.md)

Inherited upstream plans now live in [`docs/archive/upstream/plans/`](docs/archive/upstream/plans/README.md). [ROADMAP.md](ROADMAP.md) remains upstream direction. Neither is a current Theseus assignment.

When documents disagree, prefer current source, tests, and merged `dev` history; then Theseus pages under `docs/theseus/`; then labeled historical or upstream material. If a conflict remains, record it. Do not treat an inherited plan, an intended milestone, or an upstream issue as shipped Theseus behavior.

Before changing files, run `python scripts/rules_for.py <paths>` to find the rule documents in [docs/theseus/rules/](docs/theseus/rules/INDEX.md) that govern them. `python scripts/check_rules.py` runs the strict and ratchet guards CI enforces.

Use the applicable KASE (Knowledge-Accumulating Software Engineering) skill when available. Magic Begone, documentation reconciliation and architectural conformance are independent maintenance passes, not mandatory steps during feature implementation. Tool-discovered filenames such as `AGENTS.md` and `.agents/skills/**/SKILL.md` stay in place.

When a change adds or alters user-facing behaviour, update the "Differences from upstream Odysseus" section of [README.md](README.md) in the same PR, listing only merged work, and document any new setting in [docs/theseus/CONFIGURATION.md](docs/theseus/CONFIGURATION.md).

For Theseus contributions, follow [CONTRIBUTING.md](CONTRIBUTING.md). For upstream contributions, use the upstream route labeled in that guide. The Theseus integration branch is `dev`.

## Finding code

This repository has a [CodeGraph](https://github.com/colbymchenry/codegraph) setup: a local index of symbols and the calls between them. Query it before searching with grep or reading whole files. `src/agent_loop.py` alone is about 38,000 lines.

- With MCP: call `codegraph_explore` with a question or symbol names. [.mcp.json](.mcp.json) registers the server for clients that read that file.
- From a shell, including subagents without MCP: `npx -y @colbymchenry/codegraph@1.6.7 <command>`.

| Question | Command |
| --- | --- |
| How does this work, or how does X reach Y? | `explore "<question or symbols>"` |
| Show one symbol's source, callers and callees | `node <symbol>` |
| What calls this? | `callers <symbol> --limit 500` (the default stops at 20) |
| What could this change break? | `impact <symbol>` |
| Is the index current? | `status` |

Name symbols or files when you can: broad questions can return unrelated matches.

If there is no index, run `npx -y @colbymchenry/codegraph@1.6.7 init --yes` once per checkout. It takes about a minute, and the index stays in the ignored `.codegraph/` directory. The MCP server picks up edits by itself; when using only the shell, run `sync` after editing or switching branches.

Use grep for text the graph does not model: string literals, setting keys, event names, CSS selectors, prompts and docs. The graph is static analysis, so an empty caller list does not prove code is unused. Confirm with a text search before deleting or renaming anything.

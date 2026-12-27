# Odysseus-Theseus

## Objective

Evolve Odysseus into a multi-harness AI workspace while preserving its existing functionality. Models are interchangeable inference engines; harnesses are interchangeable execution engines; the workspace hosts both.

## Start every engineering task

Read this file and the [KASE workflow index](docs/theseus/kase/README.md) at the working revision. Explicitly select and read only the applicable skills, including organization skills. Follow their scope, deliverables and completion gates. Read `.agents/skills/<name>/SKILL.md` as ordinary Markdown even without native discovery. Scale the depth to the task.

At cloud session start, check `${THESEUS_MANIFEST:-/tmp/theseus-environment.json}` if present and report failed steps. See [agent setup](docs/theseus/agent-setup.md) for host instructions, capability checks and test runtimes.

## Project constraints

- Preserve existing observable behavior and functional contracts during restructuring unless the task explicitly changes them.
- Do not redesign or rearrange the frontend without explicit authorization.
- Keep presentation, application orchestration, harness execution and shared infrastructure distinct. The core must not depend on one harness's execution strategy.
- Prefer external harness adapters over wholesale source incorporation where practical.
- Preserve upstream compatibility where practical and respect licensing and attribution.
- Theseus is enthusiast-grade software. Give users meaningful controls with sensible defaults or derive tuning values from actual capabilities. Never silently hardcode model or hardware limits such as context, output tokens, resource budgets or timeouts. Keep one authoritative owner for each named value. Preserve fixed security boundaries.

## Durable work and artifact publication

GitHub is the durable coordination and handoff surface for Theseus development. Agent conversations, terminal output, context windows and provider-specific artifacts are temporary working surfaces.

- Every substantive task must have an associated GitHub issue. Find or create it before you start.
- Publish plans, research findings, architectural proposals, audit results, implementation decisions and handoff artifacts to that issue as soon as they become useful. Publication does not require approval, and does not give it.
- Clearly distinguish proposed, approved, superseded and implemented artifacts.
- Large or structured artifacts may be published through draft pull requests or dedicated branches, linked from the issue.
- Reference existing artifacts rather than reconstructing them.
- Record blockers, dependencies, verification results and remaining work before suspending or terminating a task. Work awaiting approval must be resumable without the original agent.
- Never rely on another agent having access to your conversation, terminal, local workspace or provider-specific artifact.
- Never publish credentials, private user information or unredacted sensitive logs. This repository is public. The policy below says which security work is public and which goes in a private advisory.

**A task is not ready for handoff if its essential artifacts exist only within the originating agent's working context.**

Before you merge or delegate, establish which route the work takes. A standalone change goes to `dev`, and the owner approves each merge. A slice of an authorized campaign goes to that campaign's branch under the campaign's recorded grant, without an approval for each slice. Promotion of a campaign into `dev` is a separate decision by the owner. Without the owner's approval or a verified grant, merge nothing. [Authority, campaigns and promotion](docs/theseus/rules/campaigns.md) is the policy. The [campaign-management skill](.agents/skills/campaign-management/SKILL.md) has a coordinator's steps.

Tests follow [the testing standard](tests/TESTING_STANDARD.md). Before you call something verified or complete, name the evidence as [Evidence and acceptance](docs/theseus/rules/acceptance.md) defines it. A documented gap is still a gap. Record residual work as an issue without asking; only the owner waives a criterion.

These pages are the authority for every agent, whether or not it can load skills. A skill file is ordinary text, and can be read as such.

Read [the policy](docs/theseus/rules/durable-work.md) for which tasks need an issue, what counts as approval and which labels hold the state. The [project-coordination skill](.agents/skills/project-coordination/SKILL.md) has the steps. It is separate from KASE, which governs the engineering itself.

## Project knowledge

Theseus-specific documentation lives in [docs/theseus/](docs/theseus/), separate from inherited upstream documentation. The execution plan describes the intended architecture, not a claim about current implementation.

Humans and agents should start from the same sources:

- Getting started, delivered differences, and the Theseus roadmap split: [README.md](README.md)
- Task-oriented documentation map: [docs/README.md](docs/README.md)
- Theseus contribution destination (`Lodactio/odysseus-theseus`, branch `dev`, or an authorized campaign's branch): [CONTRIBUTING.md](CONTRIBUTING.md)
- Active work and task plans: [Theseus issues](https://github.com/Lodactio/odysseus-theseus/issues)
- Theseus direction and phases: [docs/theseus/EXECUTION_PLAN.md](docs/theseus/EXECUTION_PLAN.md)
- Shipped Theseus work: [docs/theseus/PROGRESS.md](docs/theseus/PROGRESS.md)
- Engineering index: [docs/theseus/README.md](docs/theseus/README.md)

Inherited upstream plans now live in [`docs/archive/upstream/plans/`](docs/archive/upstream/plans/README.md). [ROADMAP.md](ROADMAP.md) remains upstream direction. Neither is a current Theseus assignment.

When documents disagree, prefer current source, tests, and merged `dev` history; then Theseus pages under `docs/theseus/`; then labeled historical or upstream material. If a conflict remains, record it. Do not treat an inherited plan, an intended milestone, or an upstream issue as shipped Theseus behavior.

Before changing files, run `python scripts/rules_for.py <paths>` to find the rule documents in [docs/theseus/rules/](docs/theseus/rules/INDEX.md) that govern them. `python scripts/check_rules.py` runs the strict and ratchet guards CI enforces.

Magic Begone, documentation reconciliation and architectural conformance are independent maintenance passes, not mandatory steps during feature implementation. Tool-discovered filenames such as `AGENTS.md` and `.agents/skills/**/SKILL.md` stay in place.

When a change adds or alters user-facing behaviour, update the "Differences from upstream Odysseus" section of [README.md](README.md) in the same PR, listing only merged work, and document any new setting in [docs/theseus/CONFIGURATION.md](docs/theseus/CONFIGURATION.md).

For Theseus contributions, follow [CONTRIBUTING.md](CONTRIBUTING.md). For upstream contributions, use the upstream route labeled in that guide. The Theseus integration branch is `dev`. An authorized campaign integrates on its own branch first.

## Finding code

This repository has a [CodeGraph](https://github.com/colbymchenry/codegraph) setup: a local index of symbols and the calls between them. For symbol searches, query it first when available. If unavailable, trace definitions and consumers with text search and focused source reads. `src/agent_loop.py` alone is about 38,000 lines.

- With MCP: call `codegraph_explore` with a question or symbol names. [.mcp.json](.mcp.json) registers the server for clients that read that file.
- From the repository root, use the matching installed `codegraph` or, if downloads are permitted, the pin from `.mcp.json` via `npx -y @colbymchenry/codegraph@1.6.7 <command>`.

| Question | Command |
| --- | --- |
| How does this work, or how does X reach Y? | `explore "<question or symbols>"` |
| Show one symbol's source, callers and callees | `node <symbol>` |
| What calls this? | `callers <symbol> --limit 500` (the default stops at 20) |
| What could this change break? | `impact <symbol>` |
| Is the index current? | `status` |

Name symbols or files when you can: broad questions can return unrelated matches.

Check `status`. With the CLI, run `init --yes` once for a missing index, otherwise `sync` before the first query. Sync again after edits or branch changes. MCP watches edits automatically. If freshness is uncertain, verify against the checkout.

Use grep for text the graph does not model: string literals, setting keys, event names, CSS selectors, prompts and docs. The graph is static analysis, so an empty caller list does not prove code is unused. Check ambiguous names and dynamic references in source. Confirm with a text search before deleting or renaming anything.

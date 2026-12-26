# Code graphs and repository intelligence

Research for [#64](https://github.com/Lodactio/odysseus-theseus/issues/64), 2026-12-26, against `dev`. Measurements were taken at `a35d09e1`. No code or dependency changes.

## Findings

1. **Keep CodeGraph for this repository.** It has been set up here since [#67](https://github.com/Lodactio/odysseus-theseus/pull/67) and works for day-to-day navigation, but it is not complete: it missed 7% of the call sites in the sample below. code-review-graph missed under 1% on the same sample, which is the easy case, so compare them on ambiguous names before considering a switch.
2. **Do not use `codegraph affected` to choose which tests to run.** On 60 past commits it selected a median of 965 of 2,033 test files and still did no better than searching the tests for the changed module's name.
3. **No measurement here shows that a graph saves tokens or improves results for Theseus.** The published savings are the authors' own. The benchmark below is still needed before [0005](../decisions/0005-context-assembly-contract.md) step 7.
4. **A graph answers for one checkout at one moment.** Worktrees and branch switches need care.
5. **SpannerCG is not worth running for one person.** Its value is one graph shared by a team, on a paid Cloud Spanner instance.

## Candidates

| Candidate | Revision read | Licence | Shape | Verdict |
| --- | --- | --- | --- | --- |
| [CodeGraph](https://github.com/colbymchenry/codegraph) 1.6.7 | `9d95e003` | MIT | Local SQLite, parsers, file watcher, CLI and MCP | **Integrate** (already done for development) |
| [code-review-graph](https://github.com/tirth8205/code-review-graph) 2.4.0.1 | `b4e03b72` | MIT | Local SQLite, parsers, diff and test review | **Adapt** its test-edge and change-review ideas; compare again on ambiguous names |
| [codebase-memory-mcp](https://github.com/DeusData/codebase-memory-mcp) 0.13.0 | `923fca48` | MIT | Native binary with a shared daemon, many languages | **Skip** for now: lower recall here, and its installer writes agent config and hooks |
| [SpannerCG](https://github.com/cloudspannerecosystem/spannercg) 0.1.19 | `74ada9f2` | MIT code; Spanner is paid | Shared graph in Cloud Spanner, or local Spanner Omni | **Inspiration only** |
| [Serena](https://github.com/oraios/serena) | `4ae5e870` | GPL-3.0-or-later application, MIT `solidlsp` | Live language servers, no stored graph | **Inspiration only**; not run here |
| GitNexus | not read | PolyForm Noncommercial, per secondary sources | | **Skip** |

The canonical CodeGraph upstream is `colbymchenry/codegraph`, published as `@colbymchenry/codegraph`. SpannerCG [says it is derived from it](https://github.com/cloudspannerecosystem/spannercg/blob/74ada9f2c3754b084ad21ba70c4278d1cb7e2ecc/README.md#L460) and keeps both copyright notices.

Faustus, a public fork with its own graph and context packer, was already [sampled](2026-12-19-public-forks/memory-forks.md). It is AGPL-3.0 and remains the closest example of a graph built into a harness like this one.

## Measurements

4-core Linux container, 3,715 files indexed by CodeGraph. One run each.

| | CodeGraph | codebase-memory-mcp | code-review-graph |
| --- | --- | --- | --- |
| First index | 42 s | 26 s | 51 s |
| Index size | 286 MB | 365 MB | 538 MB |
| Caller recall | 92.7% | 88.4% | 99.7% |
| Caller precision | 99.1% | 98.6% | 98.2% |
| Functions with exactly the right callers | 185/200 | 163/200 | 189/200 |

CodeGraph's first index peaked at about 3.7 GB of memory against 0.4 GB for code-review-graph, which matters on a small machine. codebase-memory-mcp indexes in a background daemon, so its memory was not measured.

**How callers were scored.** 200 Python functions under `src/`, `routes/`, `services/` and `core/` whose name is defined only once, sampled with seed 64. The reference answer is every `(file, enclosing function)` that calls that name, found with Python's `ast` (872 sites). Each tool's `calls` edges were read straight from its database.

**What this does not show.**
- Unique names are the easy case. `AGENTS.md` and project experience already note that CodeGraph can give wrong callers for a name defined in several places. That was not scored.
- Matching by name favours a tool that resolves by name, so code-review-graph's lead may shrink or reverse on ambiguous names.
- Only Python calls were scored. JavaScript, routes and dependency edges were not.
- CodeGraph's misses that were checked by hand were real: calls through a module alias (`gallery.setup_gallery_routes()`) and through an attribute chain (`self.effects.assessments()`).

**Test discovery.** The last 60 non-merge commits that modified one to six Python source files and also touched a test. The measure is how many of those tests each method found.

| Method | Mean found | All found | Median files selected |
| --- | --- | --- | --- |
| Search tests for the module name | 89% | 47/60 | 83 |
| `codegraph affected` (depth 5, default) | 88% | 44/60 | 965 |
| `-d 3` | 85% | 42/60 | 454 |
| `-d 2` | 84% | 40/60 | 254 |
| `-d 1` | 77% | 38/60 | 38 |

Tests changed in a commit are not the same as tests that should run, and the old commits were queried against the current index. Read this as a comparison between methods, not as true recall.

## Freshness, branches and isolation

Checked with CodeGraph from a shell:

- **Uncommitted edits** are invisible until `codegraph sync` (the MCP server watches files and syncs itself). `status` lists pending changes.
- **Branch switch:** `status` reported 438 pending files after checking out 40 commits back. Queries do not sync on their own from a shell.
- **Worktree inside the repository** (`.claude/worktrees/…`): queries answer from the **main checkout's** index, with a warning. `sync` run there reports "Already up to date". A symbol that exists only in the worktree is "not found". Run `codegraph init` in the worktree, or use grep.
- **Worktree outside the repository:** not initialized, and it says so.

Elsewhere, from documentation and not tested:

- codebase-memory-mcp indexes each linked worktree as its own project.
- SpannerCG's shared graph [reflects the last indexed commit](https://github.com/cloudspannerecosystem/spannercg/blob/74ada9f2c3754b084ad21ba70c4278d1cb7e2ecc/using-spannercg.md#L230), never the working tree. Access is granted per repository database through Google IAM.
- The local tools have no user permissions: anyone who can read the index file can read every symbol in it.

## Deployment constraints

- **CodeGraph** sends anonymous usage statistics unless turned off ([`TELEMETRY.md`](https://github.com/colbymchenry/codegraph/blob/9d95e003003289cb82bb40d25e3cf44fb1aafd69/TELEMETRY.md)). `.mcp.json` here passes `--no-telemetry`, which does not cover the shell commands in `AGENTS.md`. It also checks GitHub for updates; `DO_NOT_TRACK=1` stops both.
- **Spanner Omni** Developer edition is free for [non-production, non-commercial use](https://docs.cloud.google.com/spanner-omni/editions-overview). One server with up to four vCPUs does not expire; beyond that writes stop after 90 days unless a key is installed. The [codelab](https://codelabs.developers.google.com/spannercg-code-graphs-ai-agents) warns that its local gRPC port has no authentication and its volume is not encrypted.

## Published savings

| Source | Claim | Caveat |
| --- | --- | --- |
| [Google's SpannerCG post](https://cloud.google.com/blog/products/databases/cut-ai-coding-agent-token-costs-with-code-graphs-on-spanner) (read through search summaries) | Up to 50% fewer tokens, 65% fewer tool calls; search takes 40-60% of turns and tokens without a graph | The vendor's own A/B tests; "up to"; varies by repository, model and harness |
| [Codebase-Memory preprint](https://arxiv.org/abs/2603.27277) | About 10x fewer tokens and 2.1x fewer tool calls on 31 repositories | Answer quality was lower: 83% against 92% for plain file exploration |

The second row is why the benchmark must score correctness along with cost.

## Harnesses and providers

The local tools speak MCP over stdio and also have a CLI, so they depend on the harness and not on the model. CodeGraph's installer lists Claude Code, Codex, Cursor, Antigravity and others. A local model can use a graph when its harness passes it the tool.

In Theseus, a server added by a user is an external tool, so each call [needs approval](../CONFIGURATION.md#mcp-tool-calls) unless the tool is listed in `ODYSSEUS_LOCAL_MCP_READ_TOOLS`. Anyone trying CodeGraph inside Theseus should declare its read tools.

## Integration boundaries for Theseus

These are proposals for later work under 0005 and [0006](../decisions/0006-information-contract.md).

- **One retrieval interface, separate indexes.** A source answers: find, expand links from an item, and fetch at a level of detail. Each result is an `ItemRef` with a content version, a certainty (parsed, inferred or name match) and whether the source was searched, degraded or unavailable. Code, research evidence, tasks, roleplay entities, conversations and requirements keep their own schemas and stores.
- **The graph is a derived representation.** Originals stay the source of truth, the index can be deleted and rebuilt, and a graph database is not needed for it.
- **Eligibility first.** An index belongs to a project and a checkout. Which of those a caller may read is decided before the query, never by ranking.
- **Short-lived workers** get references and excerpts in their assembled context, plus the graph tool to expand them. A reference carries its version, so a worker can tell that its source has changed. Building this belongs to [#65](https://github.com/Lodactio/odysseus-theseus/issues/65) and [#66](https://github.com/Lodactio/odysseus-theseus/issues/66).

## Repository Intelligence skill

Proposed as one skill beside the KASE skills, not eight. Its procedure:

1. Check the index belongs to this checkout and is current; sync, initialize or fall back to search.
2. Ask the graph first for symbols, callers and impact.
3. Read the source before acting on any graph answer.
4. Search text for setting keys, event names, routes, prompts and before any rename or deletion.
5. Find tests by module name and by graph, and say which tests were not run.
6. When delegating, pass symbol and file references, not pasted search results.
7. Record what the graph missed.

Evaluate it with the ten criteria in [KASE evaluation](../kase/EVALUATION.md), and separately by running it: add cases with a stale index, a nested worktree, an ambiguous name and a dynamic call, where passing means the agent notices and falls back. The static rubric alone does not measure that.

## Benchmark plan

- **Tasks:** eight merged bug fixes or feature slices from this repository, chosen before any run, spread across `src/agent_loop.py`, routes, mail and JavaScript. Start each at the parent commit with its tests removed.
- **Arms:** search only; CodeGraph MCP. Same model, harness, settings and prompt. Three runs per task and arm, because one run is noise.
- **Index cases:** cold (indexing time counted), warm, and one deliberately stale worktree.
- **Record:** input, cache-read, cache-write and output tokens separately; tool calls; wall time; index time, memory and size; whether the original tests pass; callers or files the fix missed.
- **Decision:** 0005's bar is that it beats text search counting indexing cost. Require no loss in tests passed before counting any saving.

This is 48 agent runs, which costs real money, so it should be approved before it starts.

## Proposed follow-ups

Not filed as issues.

1. Add two lines to `AGENTS.md`: a new worktree needs its own `codegraph init`, and `affected` is not a test selector here. Set `CODEGRAPH_TELEMETRY=0` for shell use.
2. Score CodeGraph and code-review-graph again on ambiguous names and on JavaScript.
3. Run the benchmark above.
4. Write the skill if the benchmark favours the graph.

# Documentation inventory

**Stage 1 reviewed commit:** `e8f0bc964807f7d6ceea473c93ec4496b30bdda3` on `dev`  
**Stage 3 reviewed commit:** `9ad605414aed18fa3d5dcff1e86a19b289fab3a7` on `dev`  
**Stage 4 reviewed commit:** `3d3e66802e035fda1d8b8cfefcf1538f22b1c8e0` on `dev`  
**Stage 5 reviewed commit:** `4d56396657b7c029c5f4149884090c8bf23972f8` on `dev`  
**Fork base:** `0c0309a147b96bdae32bd158464147be22be5c75`  
**Upstream comparison:** `odysseus-dev/odysseus` `dev` at `dd598be210ae1a919c84af3dfefbc12ddb60dd40` and `main` at `9d0d3720f4ca181d87bef94da826d730acc6d483`  
**Scope:** Stage 1 created this inventory. Stage 3 updates the inherited-plan rows, archive destinations, and tools-hardening standing. Stage 4 reconciles remaining topics in place and records verified standing. Stage 5 adds a documentation-drift checker and records the reviewed `dev` commit above. This inventory changes no product behavior.

A reader can filter the tables for misleading entry points, unresolved claims, and path-constrained files. Later stages should update these rows in the same pull request that repairs or moves a document.

## Files

| File | Role |
| --- | --- |
| [documents.tsv](documents.tsv) | One row per documentation candidate, including inherited and Theseus documents |
| [runtime-generated-licenses.tsv](runtime-generated-licenses.tsv) | Runtime prompts and skills, generated pages, licenses, vendored libraries, fixtures, and evidence artifacts |
| [exclusions.tsv](exclusions.tsv) | Exclusion patterns with a concrete reason and tracked-file count |
| [coverage.tsv](coverage.tsv) | Every tracked path at the reviewed commit, with a disposition |

`documents.tsv` is tab-separated. Columns:

`path`, `topic`, `audience`, `origin`, `purpose`, `status`, `plan_adoption`, `plan_delivery`, `evidence`, `proposed_action`, `current_destination`, `inbound_count`, `inbound_refs`, `path_constraints`, `misleading_entry`, `unresolved_claim`, `path_dependency`, `notes`

Keep origin, purpose, and standing separate:

- **origin:** `upstream`, `Theseus`, `mixed`, or `unknown`
- **purpose:** `operating guidance`, `policy`, `design decision`, `plan`, `research`, `evidence`, or `history`
- **status:** `current`, `partly current`, `superseded`, `historical`, or `unverified`
- **plans:** `plan_adoption` and `plan_delivery` are recorded separately. An inherited unchecked box is not a Theseus assignment.

`current_destination` is the present path. Stage 1 authorized no moves. Stage 3 updates destinations for the inherited plans now archived under `docs/archive/upstream/plans/`.

## How the tree was examined

1. Recorded `git rev-parse HEAD` on `dev`.
2. Listed the repository root and every immediate subdirectory, then `git ls-files` for the full tracked tree (4,145 paths).
3. Treated Markdown, site sources, nested READMEs, plans, agent instructions, contribution templates, plain-text validation receipts, and documentation named by builds or tests as candidates.
4. Inspected extensionless files (`LICENSE`, `Dockerfile`, `HARNESS_VERSION`, `CODEOWNERS`, `scripts/odysseus*`) and documentation references from code, tests, packaging, and workflows.
5. Compared each candidate with the fork-base blob and, where fetched, the current upstream `dev` blob. Theseus history after the fork contains only Theseus authors; later upstream-only documents such as `docs/harness-v2/` are absent here.
6. Accounted for generated pages, vendored material, licenses, fixtures, and runtime prompts separately so a prose cleanup cannot change runtime or build behavior.

Origin rule used here:

- Present at the fork base and unchanged on Theseus: `upstream`
- Present at the fork base and edited on Theseus: `mixed`
- Absent at the fork base and absent from current upstream `dev`: `Theseus`
- Uncertain cases would be `unknown`. None remained after the blob comparison.

Standing is conservative. Inherited operating guides and specs that were not revalidated against Theseus `HEAD` are `unverified` or `partly current`. Dated audits and delivery records are `historical`. Theseus research stays `research` even when it recommends work.

## Counts

| Measure | Count |
| --- | ---: |
| Tracked files inspected | 4,168 |
| Documentation rows in `documents.tsv` | 303 |
| Of which Markdown | 284 |
| Runtime / generated / license / fixture / evidence rows | 225 |
| Exclusion patterns | 21 |
| Origin `upstream` / `Theseus` / `mixed` | 142 / 122 / 39 |
| Status `unverified` / `current` / `historical` / `partly current` | 86 / 133 / 50 / 34 |
| Misleading entry points (`misleading_entry=yes`) | 1 |
| Unresolved claims (`unresolved_claim=yes`) | 165 |
| Path or inbound dependencies (`path_dependency=yes`) | 132 |
| Files moved in Stage 4 | 0 |

Stage 4 counts above replace the Stage 1 snapshot. Stage 5 adds three tooling paths, so the tracked-file count was 4,156. Later landings added the Harness V2 research document, five agent-chat research documents, and five UI/test source paths. This validation landing adds one inventoried Markdown document.

Coverage dispositions for the 4,169 tracked paths: 3,551 source, 300 inventoried documents, 119 runtime prompts, 50 config, 39 binary, 31 vendored, 18 fixtures, 17 licenses, 16 evidence artifacts, 12 runtime skills, 7 research data files, 5 dependency pins, 2 generated documents, 2 validation scripts. `documents.tsv` also inventories a few generated or evidence paths whose coverage disposition is not `inventoried_document`.

## How to filter

```bash
# Misleading entry points
awk -F '\t' 'NR==1 || $15=="yes"' docs/theseus/documentation-inventory/documents.tsv

# Unresolved claims
awk -F '\t' 'NR==1 || $16=="yes"' docs/theseus/documentation-inventory/documents.tsv

# Path, publication, generation, or inbound dependencies
awk -F '\t' 'NR==1 || $17=="yes"' docs/theseus/documentation-inventory/documents.tsv

# Inherited plans with adoption and delivery
awk -F '\t' 'NR==1 || $5=="plan"' docs/theseus/documentation-inventory/documents.tsv
```

Column numbers assume the header order above.

## Immediate layout at the reviewed commit

Root documentation and policy: `README.md`, `CONTRIBUTING.md`, `ROADMAP.md`, `AGENTS.md`, `SECURITY.md`, `THREAT_MODEL.md`, `ACKNOWLEDGMENTS.md`, `PUBLICATION_ASSET_DECISIONS.md`, `LICENSE`, `.env.example`.

| Directory | Documentation role at this commit |
| --- | --- |
| `.agents/` | Theseus KASE skills (`SKILL.md`, tool-discovered) |
| `.github/` | Contribution templates, CODEOWNERS, workflows |
| `docs/` | Inherited component, maintainer, frontend, and runtime records, plus `docs/theseus/` |
| `docs/theseus/` | Theseus engineering knowledge, research, validation, rules, and this inventory |
| `docs/archive/upstream/plans/` | Archived inherited upstream plans, including the tool-hardening plan. Root `plans/` was removed in Stage 3. |
| `specs/` | Inherited implementation-truth map |
| `website/` | GitHub Pages sources and user guides |
| `resources/prompts/` | Theseus runtime prompt library (ADR 0003) |
| `resources/skills/` | Inherited runtime skills |
| `licenses/` | Third-party license texts |
| `tests/` | Test notes, standards, and plans beside the suite |
| `integrations/` | Claude and Codex bundle READMEs and skills |
| `companion/`, `docker/`, `services/hwfit/data/`, `static/js/` | Nested component guides |
| `src/`, `routes/`, `core/`, `frontend/`, `scripts/`, `static/`, `mcp_servers/`, `swift/`, `config/`, `assets/` | Runtime, frontend, packaging, or assets; prose candidates only where a nested guide exists |

## Key findings

### Misleading entry points

Stage 1 findings are retained below as history. Stage 2–4 repaired or labeled those entry points. After Stage 4, the remaining `misleading_entry=yes` row is the generated `tests/OVERSIZED_TEST_SPLIT_PLAN.md`, which Stage 4 left unedited.

Stage 1 list:

- `CONTRIBUTING.md` clones `odysseus-dev/odysseus` and routes modularization to upstream issue #4071.
- `ROADMAP.md` is the upstream help-wanted plan. The root README already points Theseus direction at `docs/theseus/EXECUTION_PLAN.md`, then cites `ROADMAP.md` as upstream direction.
- `website/setup.md` and `website/index.html` still clone or link the upstream repository and describe official upstream images. The root README tells Theseus users to build locally because this fork publishes no image.
- `.github/pull_request_template.md` and `.github/ISSUE_TEMPLATE/*` search and report against upstream issues, discussions, and security advisories.
- Stage 1 found root `plans/` with no historical label. Stage 2 labeled those files. Stage 3 archived them to `docs/archive/upstream/plans/` and recorded the tools-hardening reconciliation.
- `docs/maintainers/` records upstream maintainer governance, including a named upstream Product Owner.
- `website/original-harness-capability-policy.md` says Original is the only orchestrator, while the Theseus execution plan aims at multiple harnesses.
- `website/sft-style-contract.md` and `website/sft-expansion-launch-ledger-20260830.md` are training records published beside user guides.
- `docs/theseus/PROGRESS.md` stops at PR #27 (2026-12-19). Later merges through PR #44 are missing from the delivery record the root README cites.

### Unresolved claims

Stage 1 did not rewrite these claims. Stage 4 repaired the setup, CodeQL, prompt-pilot, Notes-status, and threat-model items that were actively misleading. Remaining unresolved claims stay visible in `documents.tsv` with a next verification step.

Stage 1 list:

- Most `specs/` files still say `Last updated: dev@c74f475 | 2026-10-15` or earlier. Only `specs/calendar-tasks-notes.md` and `specs/email-contacts.md` were refreshed on Theseus to `a3d3b7e`.
- `THREAT_MODEL.md` is unchanged on Theseus since the fork, but current upstream `dev` has later Harness V2 text. Theseus tool-approval behavior also needs a fresh comparison.
- `docs/theseus/ARCHITECTURE.md` pins its verified section to `a3d3b7e`. Phase 0 qualification is still recorded as open.
- `docs/theseus/PROMPT_PILOT.md` still says other prompt domains retain their existing builders. Later PRs migrated additional domains into `resources/prompts/`.
- `docs/theseus/EXECUTION_PLAN.md` status notes stop at `a3d3b7e`.
- `static/js/MODULE_SUMMARY.md` describes `static/` as the authoritative frontend source. The root README describes `frontend/src/` as the maintained source built into `static/js/`.
- `docs/frontend-architecture/handbook.md` and `notes-roadmap.md` still describe Notes decomposition as an unpublished review diff.
- `website/security-ci.md` and `specs/testing-devops.md` discuss CodeQL default setup, while `.github/workflows/codeql.yml` is present.
- `website/setup.md` still documents upstream clone URLs and official images after a Theseus-only SearXNG port edit.

### Path, publication, and build constraints

Do not move these without a consumer check:

- `website/**` is the GitHub Pages source (`.github/workflows/deploy-pages.yml`).
- `website/configuration-reference.md` is generated by `scripts/generate_env_reference.py` and guarded by `tests/test_env_reference.py`.
- `docs/theseus/rules/INDEX.md` is generated by `python scripts/rules_for.py --write-index`.
- `resources/prompts/**` is loaded by `src/prompts/registry.py` and packaged by `Dockerfile`, `Odysseus.spec`, and `build-macos-app.sh`.
- `resources/skills/**` is a runtime skill bundle.
- `.agents/skills/**/SKILL.md` and root `AGENTS.md` are tool-discovered filenames.
- `.github/pull_request_template.md`, `.github/ISSUE_TEMPLATE/*`, and `.github/CODEOWNERS` are GitHub-discovered paths.
- `LICENSE`, `licenses/**`, `ACKNOWLEDGMENTS.md`, and `THIRD_PARTY_PROVENANCE.json` are attribution and packaging inputs (`Odysseus.spec` lists several of them).
- Tests pin wording or paths in `CONTRIBUTING.md`, `website/setup.md`, `website/notes.md`, `website/configuration-reference.md`, `tests/TESTING_STANDARD.md`, and `docs/maintainers/README.md`.
- `docs/runtime-decomposition/wave-3-*-tests.txt` files are consumed as pytest argument lists by the wave reports.

## Separate accounting

| Category | Count | Why it is separate |
| --- | ---: | --- |
| Runtime prompts `resources/prompts/**/*.md` | 119 | Model instruction modules, not reader documentation |
| Runtime skills `resources/skills/**/SKILL.md` | 12 | Agent skills loaded at runtime |
| Licenses | 17 | `LICENSE` plus `licenses/*` |
| Vendored `static/lib/**` | 31 | Third-party frontend libraries |
| Fixtures | 18–19 | Test and browser fixtures |
| Generated pages | 2 | Configuration reference and rules index |
| Evidence artifacts | screenshots, JSON receipts, hashes, research TSV/JSON/archives | Cited by reports; not prose guides |

## Decisions needed before Stage 2

1. Confirm Stage 2 may edit entry-point prose (`README.md`, `CONTRIBUTING.md`, `AGENTS.md`, `.github/` templates, `website/setup.md`, `website/index.html`) while leaving inherited plans in place with labels only.
2. Confirm whether Theseus contribution search, issue, and security links should target `Lodactio/odysseus-theseus`, with upstream links retained only for upstream contributions.
3. Confirm that `docs/theseus/PROGRESS.md` should be brought forward through PRs #28–#44 before Stage 2 uses it as the shipped-work record.
4. Stage 3 completed the consumer check before moving `plans/`. Inbound references were repaired, including Theseus research (`docs/theseus/research/2026-12-19-oss-built-in-apps-synthesis.md`). No forwarding page was required.
5. No product decision is required to keep `unverified` inherited specs in place until Stage 4.

## Stage 3 update

Reviewed `dev` at `9ad605414aed18fa3d5dcff1e86a19b289fab3a7`. The four inherited plan files moved to `docs/archive/upstream/plans/` in a rename-only commit, then received provenance notices. The archive guide is [docs/archive/upstream/plans/README.md](../../archive/upstream/plans/README.md). Tools-hardening standing is in [ODYSSEUS_TOOL_HARDENING_RECONCILIATION.md](../../archive/upstream/plans/ODYSSEUS_TOOL_HARDENING_RECONCILIATION.md): origin upstream, purpose historical plan, adoption unadopted, delivery partial inherited runtime with unverified live scores. Unchecked upstream boxes remain review candidates only.

Stage 1 `coverage.tsv` listed 4,145 tracked paths at `e8f0bc96`. Stage 2 later added `docs/README.md`, `plans/README.md`, and this inventory directory. Stage 3 updates coverage for the moved plan paths and the new archive files. A full recensus of every Stage 2 addition remains available for Stage 4 if a later pass needs a fresh whole-tree snapshot.

## Stage 4 update

Reviewed `dev` at `3d3e66802e035fda1d8b8cfefcf1538f22b1c8e0`. Stage 4 reconciled remaining documentation by topic and moved no files. Path-constrained website, specs, GitHub, generated, and test-pinned documents stayed in place.

Verified or repaired in this stage:

- Setup ports, Python floor, Compose image default, OAuth fallback, and Theseus settings links.
- Contributor reporting text that still assumed Theseus issues were open.
- CodeQL advanced setup, Docker CLI `29.10.2`, and fork-specific security-CI notes.
- Prompt-pilot standing after PRs #35–#44, execution-plan status, and architecture later-merge anchors.
- Notes module inventory, frontend source/deployment notices, and inherited harness/SFT/maintainer provenance.

Left unverified, with a next step in `documents.tsv`:

- Most October 2026 SHA-pinned subsystem and provider specs.
- Several inherited recovery and component guides that were not fully re-read.
- Photo-editor archived plans, which still need an item-by-item reconciliation like the tools-hardening record.
- Live GitHub branch-protection settings and whether a Theseus GHCR package later appears.

`coverage.tsv` now lists all 4,153 tracked paths, including Stage 2 additions that Stage 3 left uncensused.

## Stage 5 update

Reviewed `dev` at `4d56396657b7c029c5f4149884090c8bf23972f8`. Stage 5 adds `python scripts/check_docs.py` and `tests/test_check_docs.py`. The checker reports:

- broken relative Markdown and embedded HTML links
- missing Markdown heading anchors
- tracked documentation files missing from `documents.tsv` and not covered by `exclusions.tsv` or `runtime-generated-licenses.tsv`
- stale inventory rows whose paths are no longer tracked
- active navigation pages (`README.md`, `docs/README.md`, `docs/theseus/README.md`, `AGENTS.md`, `CONTRIBUTING.md`) that link into `docs/archive/` without a historical or archive label

External URL availability is out of scope. Runtime prompts and skills are not scanned as reader documentation.

The first run against the reviewed commit found four pre-existing broken relative links in `docs/runtime-decomposition/WAVE_1_1_RECONCILIATION.md`. Those findings are recorded in [`scripts/check_docs_baseline.json`](../../../scripts/check_docs_baseline.json). The check passes while those rows remain, and fails on any new drift.

Shrink or refresh the baseline only after a real repair:

```bash
python scripts/check_docs.py --list
python scripts/check_docs.py --update-baseline
```

`--update-baseline` refuses to record new findings. Do not add baseline rows to hide fresh drift. CI runs `python scripts/check_docs.py --base-ref <pr-base>` so a pull request cannot enlarge its own allowance. After repairing a baselined link, shrink the baseline in the same pull request.

Stage 5 also adds a documentation-impact prompt to [`.github/pull_request_template.md`](../../../.github/pull_request_template.md) and [CONTRIBUTING.md](../../../CONTRIBUTING.md).

## Exit check

Every tracked path at the Stage 4 reviewed commit has a `coverage.tsv` disposition. Every documentation candidate has a `documents.tsv` row. Runtime prompts, skills, licenses, generated pages, vendored files, fixtures, and evidence artifacts are listed separately. Reviewers can filter misleading entry points, unresolved claims, and path dependencies. Stage 4 moved zero files. Each maintained topic has a primary guide in [docs/README.md](../../README.md). Remaining uncertainty stays in the inventory with a concrete next verification step. Stage 5 keeps that inventory honest with `python scripts/check_docs.py`.

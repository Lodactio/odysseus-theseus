# Contributing to Odysseus-Theseus

Thanks for helping improve Odysseus-Theseus. The best contributions are **focused, reviewable, and backed by meaningful validation**.

> [!IMPORTANT]
> **Theseus pull requests target `dev` of [Lodactio/odysseus-theseus](https://github.com/Lodactio/odysseus-theseus).** That repository is the destination for fork work. Search existing Theseus pull requests before implementing, and follow the current [PR template](.github/pull_request_template.md). Runtime changes require relevant execution evidence, not just a green CI badge.

Theseus is a fork of [Odysseus](https://github.com/odysseus-dev/odysseus). Use this guide for work that should land in **this** repository. Use the [upstream contribution route](#upstream-odysseus-contributions) when the change belongs in upstream Odysseus.

## At a glance

| Topic | What Theseus contributors should do |
| --- | --- |
| **Repository** | Open pull requests on [Lodactio/odysseus-theseus](https://github.com/Lodactio/odysseus-theseus) |
| **Branch** | Target `dev`, unless you work on a slice of an [authorized campaign](docs/theseus/rules/campaigns.md). This fork's default branch is `dev`. There is no `main` branch on [Lodactio/odysseus-theseus](https://github.com/Lodactio/odysseus-theseus) |
| **Issues** | GitHub Issues are enabled on this fork. Discussions are disabled. Search [existing Theseus issues](https://github.com/Lodactio/odysseus-theseus/issues) and [pull requests](https://github.com/Lodactio/odysseus-theseus/pulls) before opening a new one |
| **Scope** | One coherent change per PR |
| **Validation** | Document commands, results, runtime checks, and anything not tested |
| **Visual changes** | Run the UI, match the existing visual language, and attach screenshots or clips |
| **Review** | Follow the inherited [risk-based maintainer policy](docs/maintainers/changes-and-review.md) where it still matches this fork, and any live repository protections |
| **Security** | Report Theseus vulnerabilities privately using [SECURITY.md](SECURITY.md). Upstream advisories belong on [upstream Odysseus](https://github.com/odysseus-dev/odysseus/security/advisories/new) |

**Jump to:** [Theseus workflow](#theseus-workflow) · [Setup](#setup) · [Checks](#running-checks) · [Tests](#adding-and-organizing-tests) · [Pull requests](#pull-requests) · [Upstream contributions](#upstream-odysseus-contributions) · [Visual changes](#style-and-visual-changes) · [Code conventions](#code-conventions) · [Issue reports](#issue-reports)

---

## Theseus workflow

| Item | Theseus fact at the time of this guide |
| --- | --- |
| Repository | [Lodactio/odysseus-theseus](https://github.com/Lodactio/odysseus-theseus) |
| Default / integration branch | `dev` |
| `main` | Not present on this fork. Do not target `main` here |
| Pull requests | Enabled |
| Issues | Enabled |
| Discussions | Disabled |
| GitHub Pages | Not enabled on this fork. Setup notes still live in `website/` and are linked from the README |

The exception is a slice of an authorized campaign, which targets the branch named in the campaign's parent issue and reaches `dev` when the owner approves the whole campaign. See [authority, campaigns and promotion](docs/theseus/rules/campaigns.md). If you are not working on a campaign, this does not concern you.

If a pull request accidentally targets the wrong base, use **Edit** on GitHub and set the base to `dev`, or to the campaign's branch for a slice.

End users cloning this repository land on `dev` by default.

## Before You Start

1. Search [Theseus issues](https://github.com/Lodactio/odysseus-theseus/issues) and [pull requests](https://github.com/Lodactio/odysseus-theseus/pulls) to avoid duplicate or conflicting work.
2. Prefer one bug fix, feature, or coherent refactor per PR. Avoid broad rewrites, formatting-only churn, and unrelated file moves.
3. Read [AGENTS.md](AGENTS.md) and the [documentation guide](docs/README.md). Theseus direction is in [docs/theseus/EXECUTION_PLAN.md](docs/theseus/EXECUTION_PLAN.md); delivered work is in [docs/theseus/PROGRESS.md](docs/theseus/PROGRESS.md).
4. For a change that would also help upstream Odysseus, consider the [upstream contribution route](#upstream-odysseus-contributions) as well as, or instead of, a Theseus PR.

> [!NOTE]
> **Coding agents:** Publish plans, findings and handoffs to the task's issue, as [durable work and artifact publication](docs/theseus/rules/durable-work.md) describes. If you use an LLM coding agent, keep the change focused and follow this project's contribution format and visual style. Bulk agent-generated submissions that ignore those constraints may be closed without review, even when the underlying fix is correct.

## Setup

<details open>
<summary><strong>Docker (recommended for normal testing)</strong></summary>

```bash
git clone https://github.com/Lodactio/odysseus-theseus.git
cd odysseus-theseus
cp .env.example .env
# Set ODYSSEUS_ADMIN_PASSWORD in .env before first boot.
# Build this fork locally instead of pulling the upstream image:
echo "ODYSSEUS_IMAGE=odysseus-theseus:local" >> .env
docker compose up -d --build
```

Open `http://localhost:7011` when the containers are healthy.

</details>

<details>
<summary><strong>Manual Python development (Python 3.11.5+; current maintained patch release recommended)</strong></summary>

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements-dev.txt
python -m uvicorn app:app --host 127.0.0.1 --port 7000
```

Debian 12 (bookworm) ships Python 3.11.2, which is below the floor. There the install stops inside pip with `No matching distribution found for soupsieve>=4.0.0`, before Odysseus can print its own version message. Use a newer interpreter for the venv instead of the system one, for example with [uv](https://docs.astral.sh/uv/):

```bash
uv venv venv --python 3.12
source venv/bin/activate
uv pip install -r requirements-dev.txt
```

Ask for 3.12 or newer, not `3.11`: uv can satisfy `--python 3.11` with the system 3.11.2. A pyenv-built 3.11.5+ works too.

</details>

> [!NOTE]
> Native Windows is not actively tested. Docker on Linux or a Linux/macOS manual installation is the safer path for now. Document the environment actually used for testing.

The [setup guide](website/setup.md) has the longer install and troubleshooting notes.

## Running Checks

Run relevant checks for the affected area. Examples from the existing contributor workflow:

```bash
python -m pytest
python -m py_compile app.py routes/*.py src/*.py
node --check static/js/<file-you-changed>.js
python scripts/rules_for.py <paths-you-changed>
python scripts/check_rules.py
python scripts/check_docs.py
```

For Docker-related changes:

```bash
docker compose config
docker compose up -d --build
docker compose logs --tail=120 odysseus
```

> [!IMPORTANT]
> **Report what actually ran.** Include commands, results, and relevant manual/runtime verification in the PR description. If a check was not run, mark it as **not run** and explain the limitation. Passing syntax checks and unit tests do not automatically prove changed behavior works in the running application.

See the inherited [testing and releases handbook](docs/maintainers/testing-and-releases.md) for risk-based validation notes. That handbook describes upstream Odysseus process, including a `main` release branch that this fork does not have.

## Adding and organizing tests

Read the [testing standard](tests/TESTING_STANDARD.md) before adding
or moving tests. The [test suite notes](tests/README.md) document
current runners, helpers, taxonomy, and CI behavior.

- **Placement:** Follow the existing taxonomy. Inherited notes mention upstream migration under [#2523](https://github.com/odysseus-dev/odysseus/issues/2523). That tracker is an **upstream** issue, not a Theseus assignment.
- **Behavior:** Prefer deterministic behavioral tests covering
  meaningful outcomes, failures, and recovery.
- **Discovery:** Verify new tests execute through the intended pytest,
  Node, or CI runner. Node tests are not automatically pytest tests.
- **Organization:** Group tests by cohesive responsibility within
  approved categories. Coordinate new feature directories.
- **Migration:** Move older tests in small batches without changing
  assertions or fixtures in the same change.
- **Quality:** Avoid redundant coverage, unnecessary mocks, brittle
  source assertions, and premature shared helpers. Never weaken
  tests merely to obtain passing CI.

## Maintainer guidance

The [maintainer handbook](docs/maintainers/README.md) is inherited from upstream Odysseus. It records upstream roles, including a named upstream Product Owner, and upstream issue workflows. It does not by itself define Theseus GitHub settings.

On this fork, live facts override inherited handbook claims: Issues are enabled, Discussions are disabled, and `dev` is the only long-lived branch listed for integration. Repository protections, if any, still apply.

## Pull Requests

Keep PRs **cohesive**. Small, focused changes are the default. Unrelated cleanup, formatting, refactors, and behavior changes must not be mixed.

| Include in the PR | Why it matters |
| --- | --- |
| **Summary and scope** | Explain the problem, intended behavior, and areas changed |
| **Linked work** | Connect the PR to a Theseus issue or related PR, for example `Fixes #NNN` or `Part of #NNN`. A campaign's slice uses `Part of`. Do not invent a number |
| **Validation evidence** | Show manual test steps or automated results that exercise the actual behavior |
| **Documentation impact** | Say whether docs changed. If they did, update the [documentation inventory](docs/theseus/documentation-inventory/README.md), keep relative links and heading anchors valid, and run `python scripts/check_docs.py` |
| **UI evidence, when applicable** | Attach screenshots or short recordings from the running application |
| **Limitations** | Clearly identify tests or environments that were not exercised |

For exact required sections and attestations, follow the current [PR template](.github/pull_request_template.md). The inherited description checker still expects a `#NNN` reference in **Linked Issue**; a Theseus issue or pull request number satisfies that pattern.

When importing upstream changes, classify any new documents in the inventory and confirm that a root `plans/` directory was not reintroduced. Inherited upstream plans belong under [`docs/archive/upstream/plans/`](docs/archive/upstream/plans/README.md). When a Theseus plan closes, link the delivery evidence in [PROGRESS.md](docs/theseus/PROGRESS.md) and remove it from active navigation.

When a change adds or alters user-facing behaviour, update the "Differences from upstream Odysseus" section of [README.md](README.md) in the same PR, listing only merged work, and document any new setting in [docs/theseus/CONFIGURATION.md](docs/theseus/CONFIGURATION.md).

### Structural changes and modularization

**One coherent responsibility is the unit of review.** A larger PR can be appropriate when extracting that responsibility from an oversized module is safer or simpler than splitting the work into many conflicting or interdependent PRs.

Before implementation and review:

- **Coordinate:** Read existing Theseus PRs and agree on the boundary with maintainers of this fork.
- **Constrain scope:** Keep one subsystem or responsibility per PR. Avoid unrelated features, formatting, and opportunistic cleanup.
- **Preserve contracts:** Maintain observable behavior, imports, public interfaces, persistence contracts, and runtime invariants unless an approved change explicitly scopes otherwise.
- **Validate behavior:** Include targeted regression tests and runtime checks. Frontend work needs browser validation and screenshots or recordings when rendering may change.
- **Explain tradeoffs:** Describe extraction boundaries, compatibility, validation results, and known limitations in the PR.

Upstream Odysseus modularization is coordinated separately. See [upstream contributions](#upstream-odysseus-contributions) and upstream issue [#4071](https://github.com/odysseus-dev/odysseus/issues/4071). That tracker is **not** the Theseus work queue.

> [!TIP]
> **Large does not mean broad.** There is no arbitrary line-count limit for a well-scoped extraction. Correctness, reviewability, and integration risk determine whether the scope is acceptable.

## Upstream Odysseus contributions

Use this route when the change should land in upstream Odysseus rather than, or before, this fork.

| Item | Upstream destination |
| --- | --- |
| Repository | [odysseus-dev/odysseus](https://github.com/odysseus-dev/odysseus) |
| Integration branch | `dev` |
| Issues and Discussions | Enabled on the upstream repository |
| Modularization tracker | Upstream issue [#4071](https://github.com/odysseus-dev/odysseus/issues/4071) |
| Contribution guide | [Upstream CONTRIBUTING.md](https://github.com/odysseus-dev/odysseus/blob/dev/CONTRIBUTING.md) |
| Security reports | [Upstream security advisories](https://github.com/odysseus-dev/odysseus/security/advisories/new) |

Inherited notes in this repository that still mention upstream issue trackers, Discussions, or a curated `main` branch describe **upstream** Odysseus. They are not instructions for opening work on Lodactio/odysseus-theseus.

## Style and visual changes

Odysseus has an intentional visual language. Changes that ignore it can be closed without merge even when their underlying code is correct.

For any change affecting buttons, icons, typography, colors, spacing, layout, CSS, HTML, SVG, or JavaScript that renders into the DOM:

1. **Run the application locally** and inspect the change in a browser. Type checks and unit tests alone are insufficient.
2. **Attach a screenshot or short clip** from the running app, plus a mobile screenshot when mobile behavior changes.
3. **Reuse the existing design system:**
   - Prefer existing CSS tokens (`--red`, `--fg`, `--bg`, `--card`, `--border`, etc.). Do not introduce parallel colors, type scales, or spacing systems.
   - Reuse existing button, input, card, and border classes rather than creating duplicate patterns.
   - Do **not** add Unicode emoji in UI or code. Use inline SVG consistent with `static/index.html` or plain text.
   - Preserve the existing primary monospaced font (`Fira Code`).
   - Keep dark mode as the default; route any light-mode work through the existing theme system.
4. **Extend existing components** instead of introducing a parallel component for the same purpose.

> [!IMPORTANT]
> If you are unsure whether a change is visual, assume that it is and provide a screenshot. Visual evidence does not replace behavioral validation.

## Code conventions

**Use existing constants and helpers.** Hardcoded duplicates drift, break non-default deployments, and can reintroduce previously fixed issues.

- **Filesystem paths:** Do not derive writable paths from `Path(__file__)...` into the source tree, hardcode `/app/...`, or use a relative `"data/..."` string. Persisted files and directories have named constants in `src/constants.py`, such as `AUTH_FILE`, `USER_PREFS_FILE`, `SETTINGS_FILE`, `TTS_CACHE_DIR`, and `CHROMA_DIR`. Import those names rather than deriving paths with `os.path.join(DATA_DIR, "x.json")` or `DATA_DIR / "x.json"`. `DATA_DIR` reads `ODYSSEUS_DATA_DIR` and is intended directly only for dynamic paths without fixed names, such as per-owner files. Add a constant when a fixed path does not yet have one. The source tree is read-only in Docker, and `/app/...` does not exist on native runs. Guard directory creation so unwritable paths degrade gracefully rather than crashing at import.
- **Internal API and loopback URLs:** Do not hardcode `http://localhost:7000`. Use `internal_api_base()` from `src.constants`, which honors `ODYSSEUS_INTERNAL_BASE` and `APP_PORT`.
- **Ports, limits, and model lists:** Reuse existing constants. When a value is shared by multiple locations and has no constant, add one in `src/constants.py` instead of duplicating a literal. `core/constants.py` is a compatibility re-export, not another source of truth.

**Commits:** Use [Conventional Commits](https://www.conventionalcommits.org) with `type(scope): summary`, for example `fix(search): ...`, `feat(notes): ...`, or `docs(contributing): ...`. Common types include `fix`, `feat`, `refactor`, `docs`, `test`, `chore`, and `ci`. Keep the subject short and imperative, with the motivation in the body when useful.

**Pull requests:** The `ci / PR checks` workflow requires a Conventional Commits title and a description built on the [template](.github/pull_request_template.md) with:

- a **Summary** of at least 20 characters;
- a `#NNN` reference under **Linked Issue** (`Part of #NNN` with a related issue or pull request is enough);
- at least one ticked **Type of Change** box;
- the "I searched" box ticked in the **Checklist**, once you have searched;
- at least 30 characters under **How to Test**.

## Issue Reports

Report Theseus bugs and feature requests in [Theseus issues](https://github.com/Lodactio/odysseus-theseus/issues). If you already have a concrete fix, you can open a pull request directly. Do not open a public issue for a vulnerability in this fork; follow [SECURITY.md](SECURITY.md).

If you are reporting a problem against **upstream** Odysseus, use the upstream issue tracker and include:

| Bug reports should include | Model-serving reports should additionally include |
| --- | --- |
| Installation method (Docker, Python, WSL, etc.) | Backend (Ollama, vLLM, SGLang, llama.cpp, LM Studio, etc.) |
| OS, browser, and device when relevant | Model name |
| Exact reproduction steps | GPU/CPU and operating system |
| Expected versus actual behavior | Cookbook task logs or backend/server logs |
| Relevant logs, screenshots, or terminal output | Relevant backend configuration |

Upstream setup questions belong in [upstream Discussions](https://github.com/odysseus-dev/odysseus/discussions).

## Security

> [!CAUTION]
> **Do not publish secrets.** Keep API keys, sensitive logs, personal documents, and public IP addresses out of public issues and PRs. Report Theseus vulnerabilities privately through [SECURITY.md](SECURITY.md). Report upstream Odysseus vulnerabilities through [upstream security advisories](https://github.com/odysseus-dev/odysseus/security/advisories/new).

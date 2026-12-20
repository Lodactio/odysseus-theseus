# Refactoring the Odysseus-Theseus documentation

**Proposed maintenance plan · integration branch `dev`**

A reader who finds an old tool-hardening proposal should be able to tell whose proposal it was, what Theseus ships today, and where to check for remaining work. They should be able to answer those questions without reconstructing three months of pull requests.

This plan covers discovery, indexing, reconciliation, migration and maintenance. It authorizes no product changes. Record discrepancies between behavior and intent for separate engineering review.

## Where readers should start

| Reader's question | Entry point | Evidence or destination |
| --- | --- | --- |
| What can I run today? | [Root README](../../README.md) | Verified setup, merged differences and [configuration](CONFIGURATION.md) |
| How does it work? | [Architecture](ARCHITECTURE.md) | Current source, tests and validation evidence at the reviewed revision |
| Where is Theseus going? | [Execution plan](EXECUTION_PLAN.md) | Accepted decisions and active work plans linked from the [engineering index](README.md) |
| Did that work land? | [Progress](PROGRESS.md) | Merged changes and tests, with outstanding work identified separately |
| How do I contribute here? | [Contributing](../../CONTRIBUTING.md) | Theseus workflow first, clearly separated upstream instructions |
| What governs this change? | [Agent instructions](../../AGENTS.md) | Applicable local instructions, [path rules](rules/INDEX.md) and task-specific procedures |
| Why was this considered? | Research, decisions and historical records | Identify whether anyone adopted the recommendation and link the decision if available |

Keep current plans in `docs/theseus/`. Use the engineering index to identify active plans explicitly. Research, validation reports and proposals in the same directory have different purposes. Neither a directory name nor a recent edit establishes approval.

## Delivery sequence

Each stage should leave a usable repository. Use separate reviewable PRs against `dev`. Run `python scripts/rules_for.py <paths>` before changing each set of files and follow applicable instructions. Use the documentation reconciliation procedure when available.

### 1. Inventory before moving files

Record the reviewed commit. Start with `git ls-files` and examine the root and every immediate subdirectory first. Then recurse through the full tracked tree. Include Markdown, reStructuredText, plain text guides, site sources, nested READMEs, plans, agent instructions, contribution templates and documentation referenced by builds. Inspect extensionless files and links from code or configuration. Account for generated pages, vendored material, licenses, fixtures and runtime prompts separately so a prose cleanup cannot change their behavior.

Create a searchable inventory under `docs/theseus/`. Give each inherited document a row with its path, topic, audience, origin, purpose, status, evidence, proposed action and current destination. Track inbound references and publication constraints for moves. Record exclusions by path or pattern with a reason. Compare against shared upstream ancestry and subsequent fork edits where available. Mark uncertain provenance explicitly.

Keep three judgments separate.

- **Origin** can be upstream, Theseus, mixed or unknown.
- **Purpose** can be operating guidance, policy, design decision, plan, research, evidence or history.
- **Standing** can be current, partly current, superseded, historical or unverified. For a plan, also record adoption and delivery separately. A proposal can remain unadopted even when similar work shipped independently.

**Exit check** — Every tracked candidate has a disposition or a documented exclusion. Reviewers can filter the inventory for misleading entry points, unresolved claims and files with path dependencies. No moves yet.

### 2. Repair the first places people look

- Preserve the root README's existing split between roadmap and delivered work. Add a short route to a proposed `docs/README.md` organized around reader tasks. Keep the full inventory out of the getting-started path.
- Make `docs/README.md` the repository-wide guide to setup, operation, configuration, contribution, engineering and history. Link to the existing Theseus index for engineering detail. Avoid maintaining two roadmaps.
- Review `CONTRIBUTING.md`, `.github/`, maintainer guidance and site setup together. The contribution guide currently directs modularization work to upstream issue #4071. Label that route for upstream contributions and verify the fork's actual process before describing it. Check issue destinations, branch names, setup commands and relative links.
- Keep `AGENTS.md` concise. Point to the same sources humans use and explain how to handle conflicting claims. Preserve scoped instructions and tool-discovered filenames.
- Label the inherited root `plans/` as upstream history while it remains in place. Put a visible notice on individual high-traffic plans so search and direct links also work. Point to current Theseus plans and progress.

**Exit check** — Starting at the root, a newcomer can reach setup, shipped work and active plans within two links. A contributor can identify which repository will receive their work.

### 3. Pilot the migration with inherited plans

Use the upstream tools-hardening plan as the first case. Identify the exact file and original revision. Compare each actionable item with current code, tests and merged PRs. Record what was delivered, what differs and what remains unknown. Treat any useful gap as a candidate for review. An unchecked upstream box creates no Theseus assignment.

Move the inherited plans to `docs/archive/upstream/plans/` after checking consumers. Preserve names, attribution and original text. Add an archive guide mapping old paths to new paths, original revisions, subjects and current references. Put short provenance notices above historical text where direct readers need them. Preserve an immutable link to the original for comparison.

Use rename-only commits before editorial changes within the same PR. Repair inbound links, relative assets, anchors and outbound links in the moved files. Check site navigation, scripts and templates for literal paths. Retain a clearly labeled forwarding page only where a known consumer requires one. Remove the root plans directory when no such dependency remains. Update the Theseus index's statement that inherited docs remain in their original locations.

**Exit check** — Searching for tools hardening leads to a clearly labeled historical record and a route to verified current behavior. No active task list treats it as pending Theseus work.

### 4. Reconcile remaining documentation by topic

Work through setup and operations, contributor and maintainer policy, architecture and tools, then component guides and remaining reference material. Prioritize misleading instructions over cosmetic inconsistencies.

| Finding | Action |
| --- | --- |
| Accurate guide beside its component | Keep it there and index it |
| Useful instructions mixed with obsolete claims | Verify and extract current guidance, then preserve the historical context |
| Multiple current explanations of one contract | Choose one maintained source and replace copies with links |
| Superseded design or completed plan | Preserve provenance and link to the successor or delivery evidence |
| Unresolved conflict | Record competing claims, evidence needed and review owner or area. Keep it out of recommended instructions |
| Published, generated or tool-discovered file | Preserve required paths and edit the source of truth |

For each batch, update the inventory and navigation in the same PR. Recheck against the latest `dev` changes before merging. Keep attribution and licensing intact. If a move breaks a consumer, restore the affected path and its links together, then document the dependency before retrying.

**Exit check** — Each maintained topic has a discoverable primary guide. Every remaining uncertainty is visible in the inventory and has a concrete next verification step.

### 5. Prevent drift

Extend existing checks where practical. Start with a report of broken relative links, missing anchors, unindexed documents, stale inventory entries and active navigation pointing into the archive without a historical label. Include Markdown and embedded HTML links. Respect generated sources and intentional exclusions. Keep external URL availability separate from deterministic local checks.

Baseline existing failures and block new ones once the checks are reliable. Test the checker with a moved file, a broken anchor, an excluded fixture and a legitimate historical link. Run the repository's existing `python scripts/check_rules.py` alongside the relevant documentation checks. Review meaning manually. A valid link can still send a contributor to the wrong project.

Add a short documentation-impact prompt to the contribution workflow. When importing upstream changes, classify new documents and check for reintroduced root plans. When a Theseus plan closes, link the delivery evidence in progress and remove it from active navigation.

## Final acceptance walkthrough

Have a reader unfamiliar with the fork start from each location below. Record the route taken and the evidence found in the closing PR.

1. **Repository root** — Find installation instructions and distinguish a shipped capability from a future milestone.
2. **Direct historical search result** — Identify the upstream tools-hardening proposal, locate current evidence and explain whether Theseus has any approved follow-up.
3. **Contribution guide** — Find the correct destination for a Theseus change and separately for an upstream contribution.
4. **Component directory** — Reach the maintained contract and applicable engineering rules without reading the entire research collection.
5. **Fresh agent session** — Identify the active plan, actual implementation and relevant constraints without reviving inherited tasks.

Close the pass when those routes work, the inventory accounts for the reviewed tree, moved references resolve, and unresolved claims are clearly separated from current instructions.

> **Inherited upstream governance.** This handbook comes from upstream Odysseus. Named roles, issue workflows, and the `main` release branch describe that project. Theseus work lands on `dev` of [Lodactio/odysseus-theseus](https://github.com/Lodactio/odysseus-theseus). GitHub Issues are enabled on this fork; Discussions are disabled. The body below still records upstream Product Owner, Feature Request, and `main` release process; treat those sentences as upstream history unless a Theseus decision adopts them. See [CONTRIBUTING.md](../../CONTRIBUTING.md) for the Theseus workflow. Who may merge Theseus work is in [authority, campaigns and promotion](../theseus/rules/campaigns.md), which wins over every self-merge rule in this handbook. Which testing and review rules apply here is said at the top of [testing and releases](testing-and-releases.md), the [review playbook](review-playbook.md) and [changes and review](changes-and-review.md). Who counts as an independent reviewer is in [evidence and acceptance](../theseus/rules/acceptance.md#name-the-evidence), not under "Accountability" below.

# Odysseus maintainer handbook

Odysseus maintainers are trusted to act, not to wait for permission. The default is individual responsibility; additional review is required when the **risk** warrants it.

This handbook records the project's maintainer governance and gives reviewers a reusable process. It complements [CONTRIBUTING.md](../../CONTRIBUTING.md) and [SECURITY.md](../../SECURITY.md); it does not replace the PR template, repository protections, or product decisions.

## At a glance

| Area | Working rule |
|---|---|
| Product direction | Pewds is the Product Owner |
| New feature | Feature Request issue; big, new-direction or hard-to-undo features need a recorded Product Owner decision ([workflow](product-and-features.md#feature-proposal-workflow)) |
| Ordinary, reversible maintainer PR | Self-merge allowed after appropriate validation and applicable repository checks |
| External contribution | Maintainer review required |
| High-risk change | At least one **independent, qualified** maintainer review |
| Access | Need-to-have, least privilege, separately granted per system |
| Release | A designated Release Maintainer owns preparation and publish |
| Inactivity | Access review after 2 months without activity, notice, or response |
| Documentation | Repository Markdown is canonical |

These are governance rules, not guarantees that a GitHub permission or branch-protection setting permits a particular action. Respect the stronger applicable automated gate.

## Start here

- [Roles and access](roles-and-access.md): responsibility, permissions, and continuity.
- [Product and feature proposals](product-and-features.md): product approval versus technical ownership, and the feature proposal workflow.
- [Changes and review](changes-and-review.md): review thresholds, self-merge, contributor corrections.
- [Practical review playbook](review-playbook.md): risk, provenance, CI, CodeQL, independent audit, and handoff evidence.
- [Triage](triage.md): turning incoming reports into actionable work.
- [Testing and releases](testing-and-releases.md): evidence, platform validation, promotion to main.
- [Documentation](documentation.md): canonical sources, updates, and traceability.

## Accountability

Maintainers own the changes they take on, including validation, regression prevention, follow-up, and rollback when needed. Roles describe responsibilities, not a hierarchy of technical approval.

Important product-direction decisions go through the Product Owner. Maintainers retain responsibility for feasibility, implementation, maintainability, and security.

AI coding or review agents can help collect evidence, test hypotheses, and prepare changes, but they are not the qualified human reviewer required for high-risk changes. A maintainer must inspect and accept the evidence.

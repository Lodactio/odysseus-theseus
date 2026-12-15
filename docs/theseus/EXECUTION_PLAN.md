# Odysseus-Theseus execution plan

## Objective

Transform Odysseus into a general-purpose, multi-harness AI execution environment. Preserve the existing workspace and functional contracts while separating presentation, orchestration, harness execution and shared infrastructure. The native Odysseus harness is the initial implementation, not the definition of the platform.

The following milestones are proposed targets; their implementation order and boundaries may be refined by source reconnaissance.

| Phase | Scope | Completion criteria |
| --- | --- | --- |
| 0 — Reconnaissance | Repository topology, dependencies, feature inventory, execution lifecycles, ownership, tests and performance baseline | Source-anchored architecture, prioritized backlog and reproducible baseline with gaps identified |
| 1 — Magic Begone | Consolidate inherited technical debt using the KASE maintenance skill | Reviewed, risk-prioritized findings and validated scoped repairs; no behavior changes outside authorized scope |
| 2 — Architectural consolidation | Establish ownership and boundaries between presentation, orchestration, execution, domain services and infrastructure | Responsibilities and contracts are explicit; migrations preserve existing behavior |
| 3 — Harness abstraction | Place native execution behind a harness contract covering capabilities, session lifecycle, events, approvals, cancellation, artifacts, recovery and usage | Existing native execution functions through the contract with functional parity |
| 4 — Shared infrastructure | Expose inference, storage, memory, retrieval, tools, permissions, scheduling, artifacts and telemetry to compatible harnesses | Harnesses can consume common services or supply their own via adapters |
| 5 — Registry and workspace integration | Harness discovery, configuration, capability-driven presentation and session selection | Multiple harnesses can be selected and operated without unrelated core changes |
| 6 — External harness integration | Evaluate OpenCode, Aider, OpenHands, SillyTavern-compatible systems and other candidates | At least one materially different external harness validates the contract; integration selection is evidence-based |
| 7 — Prompt and context engineering | Inspect prompt composition, variables, history, retrieval, tool schemas, budgets and final requests with appropriate redaction | Supported harness requests can be inspected and reproduced; supported resources can be edited and versioned |
| 8 — Custom harness development | Registration, manifests, lifecycle hooks, configuration and shared service interfaces | Third parties can register a harness without changing the core |
| 9 — Harness evaluation | Compare models, harnesses, prompt configurations and context strategies | Reproducible task comparisons with usage, latency, tool, cost and outcome evidence |
| 10 — Production hardening | Security, isolation, recovery, concurrency, migrations, deployment, accessibility and performance | Verified release criteria with unresolved limitations recorded |

## Architecture direction

Workspace → application orchestration → harness contract → native and external harness implementations. Shared services are available through defined interfaces; external harnesses may retain independent execution and infrastructure where necessary. The interface should support conversational, coding, simulation, research and asynchronous workflow execution rather than imposing one chat loop.

No unsolicited frontend redesigns. Preserve observable contracts during extraction. Prefer adapters to wholesale incorporation when practical. Preserve upstream compatibility and licensing obligations.

Magic Begone, documentation reconciliation and architectural conformance are independent KASE maintenance passes. No blanket magic-free implementation requirement.

## Definition of success

Adding or replacing a harness extends the platform without requiring redesign of unrelated harnesses or the core workspace. Existing Odysseus behavior remains available, and new harnesses can be configured, observed and evaluated independently.

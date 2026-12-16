# 0001: Harness contract (phase 3)

- **Status:** Accepted for implementation, 2026-12-16.
- **Decided by:** the owner asked to implement the synthesis items of the Cindy research (ranks 1-5, 9 and 10 of the ranked promotions).
- **Sources:** [Cindy patterns for Theseus](../research/2026-12-16-cindy-patterns-for-theseus.md) (ranked promotions), [harness switching and handoff](../research/2026-12-16-cindy-harness-switching-and-handoff.md) §8 (H1-H23) and Summary, [engineering practices](../research/2026-12-16-cindy-engineering-practices.md) (E32, E37).
- **Code:** `src/harness/` (contract, registry, events, capabilities, interactions, usage, `adapters/native.py`); tests `tests/test_harness_*.py`.

## Context

Phase 3 of the [execution plan](../EXECUTION_PLAN.md) puts native execution behind a harness contract so that other harnesses can be added without redesigning the core. Today Odysseus has one harness, the native agent loop (`src/agent_loop.py`), chosen by a boolean rule that picks the native or the compact preview runtime (`src/agent_runtime/runtime_selection.py`). Its output is about sixty ad hoc SSE `type` strings plus `{"delta": ...}` and `[DONE]`, with no turn identity. Approvals are strong (`src/tool_approvals.py`: sealed exact actions, single claim) but only turn-ending. Usage is a terminal `metrics` event with partly estimated counts. There is no capability record for a harness.

Cindy runs four kinds of engine behind one abstraction. Its shape (small required core, capability-gated extras, one event vocabulary, one interaction resolver, typed close reasons, a usage snapshot) fits Theseus; its handle with about sixty optional, partly vendor-specific members and its limits fixed in code do not.

## Decision

1. **Two-level contract** (`src/harness/contract.py`; rank 1, H2, H5, H6). A `Harness` adapter per kind declares `kind`, `static_capabilities`, `start_session(options)` and `dispose()`; `auth_state()` and `list_models()` are optional. A `HarnessSession` has a small required core: `send`, `steer`, `abort`, `graceful_stop`, `close(reason)`, `events()`, `usage_snapshot()`, `set_interaction_resolver()`, `negotiated_capabilities`, `native_session_id`. `steer`, `abort` and `graceful_stop` are always callable but raise `NotSupported` when the negotiated record says so. Optional operations (`set_model`, `set_permission_mode`, `compact`, `fork`, `rewind`) default to `NotSupported`; an adapter that declares a feature must override the matching method (`undeclared_overrides` checks this). `HarnessStartOptions` is a typed record with an open, read-only `vendor_options` map and a `StartupCancel` token distinct from `close`. The task id (`task_id`) is separate from the harness's own `native_session_id`. No vendor-specific member is ever added to the core; vendor operations go in a named extension protocol owned by the adapter.
2. **Closed kind registry** (`src/harness/registry.py`; rank 1, H1, H4). `HarnessKind` is a closed enum (today only `native`). `parse_kind` raises `UnknownHarnessKind` for anything else; there is no fallback to native. `dispatch` requires a table covering every kind. The registry starts sessions in named stages (`prepare`, `harness_start`, `storage`), refuses a session whose negotiated record claims a feature the adapter did not declare, records a typed `CloseReason` (`requested`, `harness_switch`, `runtime_refresh`, `stalled`, `unexpected`, and teardown reasons `navigation`, `account_boundary`, `app_shutdown`), and calls lifecycle hooks.
3. **One typed event envelope** (`src/harness/events.py`; rank 2, H7-H9). Seventeen kinds plus `extension`. Every envelope carries `turn_generation`, `attempt_token`, `scope` (turn or background), `origin` and `source`, a `seq` when the transport has one, and `schema_version`. `is_terminal`, `is_liveness` and `belongs_to_turn` are functions over events. Error data carries `message`, `reason`, `will_retry`, optional `retry_attempt`, `max_retries`, `terminal`, `status`. Every native SSE type maps to an envelope; types with no harness-neutral meaning travel as `extension` with the original payload, and `native_sse_frame` reproduces the exact native frame, so the UI does not change.
4. **Capability status per feature** (`src/harness/capabilities.py`; rank 3, H21). Each feature is supported or unsupported with a closed reason (`not_implemented`, `platform_limited`, `harness_missing`, `disabled_by_setting`), a message and an upstream reference. Adapters declare a static record; each session exposes a negotiated record that can only narrow it (`negotiate`). Absent features are unsupported. Capabilities are presentation and dispatch facts, never authority.
5. **Wire-compatibility rule** (rank 4, E37). For every contract wire shape (events, capability records, usage snapshots, start options, close reasons):
   - add fields only; never remove, rename or reuse a field, kind, feature or reason;
   - preserve unknown fields on a round trip (`extra`, `unknown_features`, unknown event kinds kept under their original name);
   - unknown values fail closed: an unknown feature is unsupported, an unknown event kind is an extension, an unknown scope is never foreground, an unknown close reason reads as `unexpected`;
   - use new behaviour only when the peer declares the matching capability;
   - `CONTRACT_VERSION` and `EVENT_SCHEMA_VERSION` change only for an additive change a peer must declare first. Deploy order: the reader that tolerates a new field ships before the writer that sends it.
6. **One interaction resolver** (`src/harness/interactions.py`; rank 5, H10, T12). A tagged union of requests (permission, question, plan review) and decisions (allow, deny, answer, accept, reject, dismissed), each with a `source` (user, policy, history). The resolver takes `(request, cancel)` and returns a decision; `deny_all_resolver` is the fail-closed default and `checked_decision` turns any malformed or mismatched answer into a denial. `ToolApprovalBridge` seals external permission requests in the existing `ToolApprovalStore` and allows an action only after consuming the approval for one action (`allow_continuation=False`) and claiming it against the exact tool and content. **Approvals found in history are never new permission:** a decision from `history` never grants. `src/tool_approvals.py` is unchanged; the native loop keeps its turn-ending approvals.
7. **Usage snapshot** (`src/harness/usage.py`; rank 9, H20). Per-model usage with input, output, cache read, cache write and reasoning tokens, request count and cost (kept only with a currency), plus served and requested model, context tokens and window (unknown stays `None`). `CumulativeUsageTracker` turns cumulative counters into deltas and detects a reset when any counter goes down, treating the new reading as the delta and bumping the snapshot's `epoch`.
8. **Recovery stays inside the fault** (rank 10, E32). One harness's failure never restarts shared services or other harnesses. The registry contains hook, close and dispose failures, `retire_kind` closes only that kind's sessions and disposes only its adapter, and a failed start closes only the session it created.
9. **Native harness declared, not rewired** (`src/harness/adapters/native.py`). The native kind declares its static capabilities (abort, graceful stop, per-turn model choice, ask and plan permission modes, compaction, fork, rewind, detach, usage, reasoning display; no steering, in-turn interactions, startup cancel or native resume yet, each with a reason). `start_session` fails at `prepare` with a clear message until the chat path is routed through the registry. The compact preview runtime is a runtime of the native harness, not a kind.

Every timer, cap and fraction the contract introduces later (cancel grace, stall timeout, resume caps, buffer sizes, handoff budgets) is a setting with a default or derived from model capabilities; security guards may stay constants. This decision introduces none.

## Alternatives considered

- **Copy Cindy's handle as is.** Rejected: about sixty optional members, several vendor-specific, and hidden extras. A small core plus capability-gated optional methods keeps adapters honest.
- **Keep the boolean runtime choice and add kinds as more booleans.** Rejected: no exhaustiveness, and unknown values silently run native.
- **Fall back to native for an unknown kind.** Rejected: a task would run in a harness the owner did not choose, with different tools and authority.
- **Replace native SSE types with the envelope on the wire.** Rejected for now: it would change the frontend. Extension events carrying the original payload keep the UI unchanged.
- **A separate approval system for external harnesses.** Rejected: `ToolApprovalStore` already seals and claims exact actions; bridging gives external harnesses the same authority model.
- **In-turn approvals for the native loop too.** Deferred (open question H10): keeping the turn-ending path is cheaper and preserves behaviour.

## Consequences

- New harness kinds extend `HarnessKind`, add an adapter and a factory entry; the registry refuses to import without the factory and dispatch tables fail loudly when they miss a kind.
- Code that needs to know whether a feature exists reads capability records instead of checking the harness kind.
- Presentation can keep reading native payloads from extension events while new code reads envelopes.
- The native harness cannot yet be started through the registry; the chat route is still the only native entry point. Callers of the contract get a staged `HarnessStartError` instead of a silent fallback.
- The usage snapshot is ready for the native loop to fill from provider usage; the native `metrics` event is unchanged.

## Deferred

These need their own decision records or follow-up work:

- **Mid-task handoff** between harnesses (H24, H25, H27, H28).
- **Parked native sessions** with delta replay on switching back (H26).
- **ACP adapter** and strict handshake (H22) as the first external protocol candidate.
- **Inbound model gateway** for external harnesses (P8, P9, P12).
- **Rewiring the chat path** (`routes/chat_routes.py`, `src/agent_loop.py`) through `HarnessRegistry`, so native turns run as `HarnessSession`s; storing envelopes in `src/agent_runs.py`.
- Turn stall watchdog and interrupted-turn auto-resume (H14, H15), with their limits as settings.
- Shared permission-mode enum (H11); `permission_modes` stays free strings until then.

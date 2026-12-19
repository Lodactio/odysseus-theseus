# 0002: Transcript interchange format and deterministic handoff builder

- **Status:** Accepted for implementation, 2026-12-18. Builder only; no chat wiring yet.
- **Decided by:** the owner asked to implement the synthesis items of the Cindy research (ranks 11 and 16 of the ranked promotions).
- **Sources:** [Cindy patterns for Theseus](../research/2026-12-16-cindy-patterns-for-theseus.md) (ranked promotions), [harness switching and handoff](../research/2026-12-16-cindy-harness-switching-and-handoff.md) §5 and §8.6 (H24, H25, H28), [memory, prompts and sessions](../research/2026-12-16-cindy-memory-prompts-and-sessions.md) (M26, M32).
- **Builds on:** [0001](0001-harness-contract.md), whose wire-compatibility rule applies to the transcript format and whose "Deferred" list named mid-task handoff.
- **Code:** `src/harness/transcript.py`, `src/harness/handoff.py`; tests `tests/test_harness_transcript.py`, `tests/test_harness_handoff.py`.

## Context

A conversation sometimes has to continue in a context that does not already hold it: another harness takes over the task, the user rewinds, the context overflows, the session moves to a model with a smaller window, a native session cannot be resumed, or a session is imported from another tool. Odysseus has one way to shrink history today, LLM compaction (`src/context_compactor.py`), which stores a summary record next to the messages it covers. It has no harness-neutral history format and no way to rebuild context for a different harness.

Cindy uses one deterministic builder for all of these cases. It frames the history as history, says the workspace outranks it, lists the work done from tool records, replays the conversation under a budget with gap markers, and ends with a fixed line. We take that shape and write our own implementation.

## Decision

1. **Transcript interchange format** (`src/harness/transcript.py`; M32). A transcript is a flat, ordered list of entries of kind `user`, `assistant`, `tool_use`, `tool_result`, `thinking`, `system` or `summary`, each with an id, timestamp, harness kind and model where known, a `message_id` that groups entries from one stored message, and tool fields (`tool_name`, `call_id`, `arguments`, `exit_code`, `is_error`). The transcript carries `schema_version` (`TRANSCRIPT_SCHEMA_VERSION`, now 1), `session_id` and `harness`. It follows the 0001 wire-compatibility rule: fields are only added; unknown fields of the transcript and of each entry survive a JSON round trip; an unknown entry kind keeps its name.
2. **Converters.** `from_session_messages` maps stored session messages (`ChatMessage` or `{"role", "content", "metadata"}` dicts): `metadata.thinking` becomes a `thinking` entry, each `metadata.tool_events` item a `tool_use`/`tool_result` pair, and a compaction record (`role == "system"` with `metadata.compacted`) a `summary` entry. Every source field the format does not map is kept in `extra`, so `to_message_dicts` (and `to_chat_messages`) reproduce stored messages exactly. Entries from another harness convert back where meaningful: assistant-side entries between two user entries fold into one assistant message.
3. **A summary is presented, never substituted.** The transcript keeps every stored message next to its summary entry. Handoff and any later consumer may *show* a summary in place of records it drops, but the stored conversation stays complete and available to history tools.
4. **One deterministic builder** (`src/harness/handoff.py`; H24, H28, M26). `build_handoff(transcript, reason=..., target_window=...)` never calls a model and reads no clock or randomness; the same inputs and settings give the same text. `HandoffReason` is `harness_switch`, `rewind`, `context_overflow`, `smaller_window_model`, `native_resume_failed` or `import` (add members only); each has its own sentence. The note, wrapped in `<prior_task_context reason=.. from=.. to=.. coverage=..>`, holds in order:
   - framing: the workspace outranks the record, so check `git status`, the diff and the files before changing anything;
   - a work ledger built from tool entries (files changed, commands with outcomes, failed or refused attempts), plus, when the caller passes the run's `ActionJournal`, its receipts and the filesystem paths of attempted mutations from the effect log; write and execute tools are recognised through `src/tool_capabilities.py` effects rather than a name list where the registry knows the tool;
   - a chronological replay of user, assistant and tool records, newest first under the budget while always keeping the first user request, one record limited to a share of the replay budget (long ones keep head and tail), gap markers where records are left out, the latest stored compaction summary shown at the first gap, and a coverage flag `complete` or `condensed`; thinking and plain system entries are not replayed;
   - a sentence that the full stored conversation is kept (naming a history tool when the caller passes one), and that approvals in the history are not new permission;
   - the fixed terminator `End of handoff note. The user's new message follows.`
   Record text cannot open or close the wrapper tag.
5. **Budget** (H25). `tokens = min(fraction × window, max_tokens, window − reserve × window − next_input)`, at least 0, from the settings `handoff_window_fraction` (0.30, clamped 0.05-0.90), `handoff_max_tokens` (100000, clamped 1000-1000000) and `handoff_reserve_fraction` (0.35, clamped 0-0.90). An unknown window (`None`, non-positive, or `model_context.UnknownContextWindow`) uses the `unknown_context_window` setting and is flagged `window_known = False`. Tokens are estimated with `src.model_context.estimate_text_tokens`. When even the fixed parts do not fit, the ledger collapses to counts and the replay is left out; the result reports `over_budget`.

Ledger line counts (20 files, 10 commands, 10 failures, 120 characters per command) and the per-record share (25 %) are presentation limits, not model limits, and stay module constants.

## Alternatives considered

- **Let a model write the handoff.** Rejected: not reproducible, costs a call at the moment the context is already under pressure, and can invent work that did not happen. The ledger comes from records.
- **Replace stored history with the summary.** Rejected: history tools and later rebuilds need the verbatim record. The summary is presented, the record stays.
- **Separate code paths per reason.** Rejected: one builder with a reason enum keeps overflow, rewind, recovery and switching consistent.
- **Cindy's three simultaneous budgets (characters, tokens, bytes) and an engine-change cap.** Deferred: one token budget is enough until an external adapter needs a byte cap or a cross-harness cap (Cindy uses 32k); both would be new settings declared by the adapter.

## Consequences

- External harness adapters map their native histories into the transcript format; importers (H29) produce transcripts.
- Nothing calls the builder yet. Wiring it into the chat path (overflow, rewind, native recovery), attaching the note to the next user message (H27) and parked native sessions with delta replay (H26) need follow-up work.
- The coordinator adds the three handoff settings to `src/settings.py`, the Settings UI and `docs/theseus/CONFIGURATION.md`; until then the module defaults apply.

## Deferred

- Pending-handoff registry and attachment rules for the next send (H27).
- Parked native sessions and delta handoffs (H26), with a `parked_min_remaining_tokens` setting.
- Retrieval through a dedicated history tool scoped by session id (today the caller may name `search_chats`).
- Stripping safety-refused turns from the replay.
- Real token counts from a provider tokenizer where available.

# The Lazy Inn — turn orchestration, addon contracts and engineering

2026-12-17 · [Source at 1714a906](https://github.com/thelazyinn/thelazyinn/tree/1714a906e8de536ae82fb5e5c42f2c7ccb3197f7) · [Theseus mapping and licensing](2026-12-17-thelazyinn-patterns-for-theseus.md)

Static inspection only. Short paths start in `packages/core/src/`. Root-relative paths start with `packages/`, `scripts/` or `.github/`, plus the root package manifest.

## O1–O4. Who owns the turn?

**O1.** The turn manager maintains a map by chat. A second request during active generation gets a busy error. During the addon stage it waits for completion and rechecks the map. A turn has separate cancellation controls for stopping the whole reply and skipping trailing work. Full stop waits and requests cancellation of deferred jobs. See `engine/turns.ts:235-237,270-298,564-580`. This coordinates one manager instance. Cross-process ownership would need a stronger mechanism.

**O2.** When no valid explicit speaker is supplied, selection filters absent and muted AI members. A sole candidate wins immediately, then an explicit mention matched longest name first. Otherwise a helper sees up to 12 recent messages, each truncated to its last 1,500 code units. It falls back to the next eligible speaker after the previous assistant on an unrecognized or failed selection, propagating cancellation. Empty history takes the first candidate. See `engine/turns.ts:605-658,927-937`. The helper uses substring matching in cast order. A reply containing “Anna” could also match “Ann”. Use stable IDs for multi-agent routing, and require explicit authority before changing execution harnesses.

**O3.** The engine defines a turn-scoped addon interface, a longer-lived port and a no-addon implementation (`engine/turns.ts:61-178`). Tool enumeration can ask an addon which tools are active against a read-only view. The host checks manifest membership and constructs unique model-facing names while retaining the original owner (`addons/host.ts:2348-2380`). Keep the owning service and its tool ID in every event even if the wire name changes.

**O4.** The engine batches final message updates, prompt details, changed addon state, usage and any new context start. An unsuccessful save retains statements in memory for a save-only retry (`engine/turns.ts:597-603,1514-1579`). Only changed states with a running owner contribute statements (`addons/host.ts:2793-2808`). Completed and cut-off replies can enter post-turn processing. That later phase reads the saved story at the reply ID, runs after-reply and optional learning handlers and observes the skip signal (`engine/turns.ts:1587-1596`, `addons/host.ts:2812-2847`). Skipping learning can leave a valid reply without a corresponding update. A future Theseus event should name the skipped operation and its source message.

## A1–A4. Extension permissions and resource controls

**A1.** Approval snapshots cover permissions, hosts, named tool descriptions, slots, frame IDs and WebAssembly flags, chat styling and dependency versions. The coverage check compares requested entries with earlier grants. It permits a subset and checks exact tool description equality. This is a capability comparison. It cannot prove unchanged code behavior. A separate warning detects combinations of read access and network or frames (`addons/manifest.ts:208-257`). Keep Theseus's per-action approval in addition to install review.

**A2.** The browser host constructs a scripts-only sandboxed iframe, adds a content security policy and transfers a message port after checking the source window. Worker mode starts a worker inside the frame (`addons/frame.ts:16,68-90`). This browser-specific implementation provides a useful message boundary. Theseus should preserve process containment for native harnesses. No runtime isolation assessment was performed.

**A3.** Per-addon limits default to 10 AI calls per turn, 60 per rolling hour, 300,000 tokens per hour and 2,000 prompt tokens. Approval can override defaults (`addons/manifest.ts:195-224`). The host expires old entries, groups calls by turn or press, and records estimated spend before dispatch (`addons/calls.ts:141-173,450,711-723`). Prompt admission separately subtracts preset usage from each allowance and from the 8,000-token shared ceiling, sorting contributions by priority (`addons/host.ts:147,2325-2345`). An addon can have available hourly spend and still lose its prompt contribution.

**A4.** Persistence saves timestamps and estimates asynchronously. Reply adjustment raises the last spending entry when the assembled estimate exceeds it (`addons/host.ts:1351-1362,1907-1915`). This is useful throttling. For a strict shared budget, reserve by unique request ID before dispatch, reconcile against usage and make replay idempotent. Test two concurrent requests from one addon completing in reverse order and simulate an interrupted persistence write.

## A5–A6. Failure and recovery

| ID | Mechanism | Boundaries |
| --- | --- | --- |
| A5 | Stage-specific limits in `addons/host.ts:119-149` | 50 ms live-text edits, 2 s injection and tool-list changes, 5 s prompt changes, 10 s startup, 30 s reply editing, 60 s tool, 10 min tool total, 15 min deferred tool, 120 s after reply. Serialized state uses a 256 × 1,024 JSON string-length limit at line 2060. That measure differs from UTF-8 bytes. |
| A6 | Failure handling in `addons/host.ts:592-643,1691-1719` | Three recorded failures inside ten minutes trigger disabling, dependent shutdown and a notice. Startup marks stale starting or running tool calls failed in visible nondeleted message records and saved originals. A failed local record cannot establish whether an external service already performed the action. |

Theseus has separate effect claims, outcomes, observations and interrupted recovery in `src/agent_runtime/effect_log.py:345-355,498`. Keep that evidence authoritative. A restarted adapter can derive a display state without treating a stale call as safe to replay.

## E1–E3. How the project keeps its public interface honest

- **E1.** CI uses a frozen lockfile and runs verification on pull requests and main pushes (`.github/workflows/ci.yml:3-24`). Root `package.json:19-25` puts boundary checks before lint, typecheck, tests and build.
- **E2.** The boundary script parses imports, exports, import types, literal dynamic imports and require calls. It checks package documentation, MIT SDK metadata, dependency restrictions, browser code imports and addon access via the SDK (`scripts/check-boundaries.mjs:44-132,150-206`). This is a structural check over the scanned source. Computed module names are outside that literal analysis.
- **E3.** Behavioral fixtures complement import checks. `packages/core/tests/engine.test.ts:196,253,351` covers busy/stop, cutoff recovery and speaker selection. `packages/core/tests/addons.test.ts:564,1241,1345,2893,3315` exercises failures, concurrent spending and restart, question timeouts, prompt change attribution and runaway autoplay. These are test definitions, not reported test results.

For a Theseus conformance fixture, create one reference adapter with access only to the proposed public contract. Require it to stop a turn, skip optional follow-up work, record usage, reject an expanded permission set and reconnect after a tool interruption without replaying the tool. Check dependency direction separately from the runtime scenarios.

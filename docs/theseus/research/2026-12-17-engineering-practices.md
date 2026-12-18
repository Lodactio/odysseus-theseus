# Engineering practices worth adopting in Theseus

17 December 2026 · Static source review of [The Lazy Inn](https://github.com/thelazyinn/thelazyinn/tree/1714a906e8de536ae82fb5e5c42f2c7ccb3197f7), [Marinara Engine](https://github.com/Pasta-Devs/Marinara-Engine/tree/743be3a04298f1286cf2120dda72fd12ec5badc5), the [Molfar.Vertep host](https://github.com/MolfarWav/Molfar.Vertep/tree/cb177d65df5a4760213d84b676a162b982be6a6d) and [Theseus](https://github.com/Lodactio/odysseus-theseus/tree/ed0bce8e3540c901faa444c36a05004cc5de9580). Paths start at the named repository root. This study describes designs, with no code copied or suites executed from the references. Proposed changes require review in [decisions](../decisions/).

**Start with one conversation fixture that every adapter can read and one migration test that compares fresh and upgraded installations.** Both catch cases where separately passing components disagree. Theseus already has tests of registry behavior, upgrade idempotence, atomic writes and frontend architecture. The opportunities below build on those checks.

## E1. Test what crosses the adapter boundary

**Vertep.** The host identifies trusted tasks by versioned ID and keeps operations and limits in a registry (`src/agent/assistant-contract.ts:1-28`). The test suite reads synthetic JSON and verifies the input's revision against its actual text. It exercises success, escalation, an unknown key and a proposal that parses but refers to text absent from the target (`test/assistant.test.ts:20-21,82-102`). This separates a well-formed response from a response that can still be applied. The host comment describes sharing fixtures with Roleplay. The host test alone does not establish parity with a separately installed app.

**Theseus.** Existing tests cover exhaustive dispatch, incomplete factories and capability narrowing (`tests/test_harness_contract.py:141-183,302-346`). Add a tiny corpus of serialized turns beside those tests. Feed the same files to a native adapter and a second implementation or deliberately simple fake. Compare observable results, allowing different internal prompts.

| Input | Required observation | Why this case matters |
| --- | --- | --- |
| Two assistant alternatives, earlier answer selected, later fork | The next request contains the authoritative answer exactly once | [The continuity study](2026-12-17-continuity.md) found selection, display and fork can read different fields. |
| A completed tool call followed by handoff | The result survives, the external operation runs once | Valid JSON can still repeat a side effect. |
| Valid edit targeting a stale revision | A conflict is reported and the original survives | Tests applicability separately from syntax. |
| Unknown optional field and unsupported required capability | Preserve the former where round trips are supported and decline the latter before work | Makes version skew observable without granting authority. |

Give each fixture a contract version and expected outcomes. Keep the canonical corpus in one place and record its digest in consumers that package a copy. Comparing raw provider request bytes would reject legitimate adapter differences. Compare roles, selected content, tool IDs and terminal status instead.

## E2. Make dependency direction executable

**The Lazy Inn.** A compiler-based scan recognizes imports, re-exports, import types and literal dynamic imports or require calls. It separately inspects package metadata, disallows runtime dependencies in the SDK, limits add-ons to the SDK and local files, and rejects Node imports in browser-facing code (`scripts/check-boundaries.mjs:44-75,88-115,150-212`). Tests include a compliant workspace, import-like prose and disallowed dependencies (`scripts/tests/check-boundaries.test.ts:54-97`). The same verification command runs locally and in CI (`package.json:25`, `.github/workflows/ci.yml:23-24`).

**Theseus.** The registry deliberately imports the native implementation inside its factory (`src/harness/registry.py:64-70`). A blanket ban on adapter imports would reject the composition point. Extend the existing AST machinery (`scripts/check_rules.py:103-125`) with a narrower check for imports from concrete adapters or the native agent loop inside contract, event and capability modules. Permit registry construction through a named factory. Use existing trusted-baseline enforcement (`.github/workflows/ci.yml:90-115`).

**Acceptance.** Exercise absolute and relative imports, aliases, function-local imports, the approved factory, a comment and a string. Add a cold-import test proving that importing the contract does not initialize the native loop. Static analysis misses computed import names, while a cold import only exercises one execution path. Their coverage complements each other.

## E3. Compare fresh and migrated systems, then prove recovery

**The Lazy Inn.** Opening storage distinguishes contention, a newer database, and a nonempty database with no version. The migration planner rejects missing steps. Setup or upgrade uses a work copy promoted after the batch, with discard on failure (`packages/core/src/db/store.ts:85-146`). Tests cover backup retention and a failed check (`packages/core/tests/stories.test.ts:290-330`). Another test creates a fresh database and upgrades an old one, comparing object names and column attributes from SQLite metadata (`packages/core/tests/pictures.test.ts:138-171`). Its comparison does not prove equivalence of every index definition, trigger or constraint.

**Vertep.** Version-change snapshots are distinct from format changes. The rollback code checks whether the current format exceeds the snapshot format and checks a requested target against the snapshot when restoration is necessary. Compatible data stays in place (`src/rollback.ts:24-28,45-62`). Tests cover compatible and incompatible data, a mismatched target and a missing old executable (`test/rollback.test.ts:31-76`). Restoration can rewind account settings and keys. That cost should be explicit before any restore.

**Theseus.** The representative legacy test already runs upgrades twice and checks selected columns, indexes and preserved data. A separate test exercises required migration failure (`tests/test_database_portable_migrations.py:118-190`). Extend this with a normalized comparison against a fresh database built by the same release. Include ordered index columns, uniqueness, foreign keys, nullability and defaults. Record intentional differences individually. Compare within a database dialect so SQLite and PostgreSQL naming differences do not dominate the result.

**Tradeoff.** A full work copy costs space and requires a consistent snapshot. For a live SQLite database, use a database-aware snapshot and validate before promotion. For a shared PostgreSQL service, test the migration and recovery procedure against a disposable restored database. Copying a live database file is not a portable recovery plan. Fail an upgrade halfway through and prove either that the old release can still read the result or that the documented restore works.

## E4. Migrate only the setting the release owns

**Marinara.** A migration recognizes an exact legacy prompt prefix, replaces only that prefix with the first line of the bundled prompt and retains the remaining text. A changed opening is left alone. The caller skips an unchanged write (`packages/server/src/db/default-conversation-prompt-migration.ts:1-14`, `packages/server/src/db/seed.ts:252-262`). Regression cases exercise retained customization and a custom opening (`scripts/regressions/chat/conversation-prompts.regression.ts:659-668`). An exact prefix can still be intentional user text. This approach works best for a known shipped template.

**Theseus.** The legacy Custom preset migration matches a name, an empty character name and an old prompt, then changes the prompt, enabled flag, temperature and output budget. A separate merge gives existing presets precedence over newly introduced built-ins (`src/preset_manager.py:88-111`). A user who kept the old prompt but tuned only temperature can meet the migration predicate. Before extending this pattern, test a default prompt with a customized sampler, a custom prompt with stock sampler values, missing built-ins, and a second load. Define ownership per field. If provenance is unknown, preserve the customization and report the unresolved difference.

## E5. Schedule the checks around the artifact being shipped

**Marinara.** The check runner accounts for builds that omit type checking under memory pressure. It runs required checks serially first to avoid concurrent writes to shared declarations, then bounds independent jobs and names failed jobs (`scripts/check.mjs:16-39,59-65,115-132`). On staging-targeted PRs, the workflow opens the production build in Chromium and retains failure evidence for seven days. Several checks skipped in the main job run on a second runner (`.github/workflows/pull-request-checks.yml:45-72,127-140`). A skip list is safe only while another required job covers those tasks.

**Theseus.** Existing CI checks generated frontend modules, architecture, Chromium availability and a mobile layout suite (`.github/workflows/ci.yml:85-87,128-143,352-356,505-510`). Add one smoke test against served production assets with a deterministic provider. Open a saved session, send a turn, switch an alternative, reload, fork and inspect the fake provider's next input. On failure retain the synthetic transcript, trace and asset version. Never upload a real profile. Test the same served artifact that passed the build check, so a rebuild cannot hide stale packaging.

**Cost control.** Start with a desktop browser on one integration job. Measure peak memory and duration before adding more browsers. Keep cheap schema and contract checks independent of the browser. If CI divides a local command across jobs, assert that every required check appears in the union of scheduled jobs.

## E6. Test file replacement from the reader's side

**Vertep.** A separate process repeatedly reads a file while another process rewrites it (`test/atomic-write.test.ts:48-83`). The helper normally renames a sibling temporary file. On repeated access or sharing errors it falls back to writing in place (`src/plugins/atomic-write.mjs:17-21,29-51`). That fallback sacrifices the reader guarantee precisely when the destination stays locked.

**Theseus.** Keep the existing requirement that a failed replacement preserves the target (`tests/test_atomic_io.py:128-163,212-229`). Extend the concurrent writer test (`tests/test_atomic_io.py:89-127`) with an independent reader alternating between two large, distinguishable valid documents. Synchronize startup and require samples during writes. Every read must match one complete generation. Inject a permanent replacement failure separately and require an unchanged target and no leftover temporary file. This probes visibility to readers. Crash durability requires separate tests of file and directory synchronization.

## Suggested sequence

1. Add the small handoff corpus and fresh-versus-upgraded schema comparison. Both can run offline on synthetic data.
2. Add the import guard and reader test with their own failing examples. Check that the existing native factory still passes.
3. Run a production browser smoke test using the same handoff case. Use failures to locate disagreements among UI, storage and adapter behavior.
4. Review ownership of migrated fields and restore policy before changing persisted user data. These require product decisions even when the tests are straightforward.

Related work includes [Cindy engineering practices](2026-12-16-cindy-engineering-practices.md) and [SillyTavern default values](2026-12-16-sillytavern-default-values.md).

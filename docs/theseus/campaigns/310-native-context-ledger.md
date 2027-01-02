# Campaign #310 — Native role context assembly and canonical inference ledger

**Status:** Active (`stage: implementation`) · **Last updated:** 2027-01-02 UTC
**Parent issue:** [#310](https://github.com/Lodactio/odysseus-theseus/issues/310)
**Source proposal:** [#309](https://github.com/Lodactio/odysseus-theseus/issues/309) proposal v1 ([deliverables and slice plan](https://github.com/Lodactio/odysseus-theseus/issues/309#issuecomment-8291915846))
**Campaign branch:** `dev-native-context-ledger`
**Upstream branch:** `dev`
**Base commit:** `60f5626fc2449742c7bc1b747a23dc4a2e4a42a3`
**Coordinator session:** `7476683e-4a77-4e6b-ac18-de40b02005d6` (Gemini Helium, High)
**Opening claim comment:** [#310#issuecomment-8297539463](https://github.com/Lodactio/odysseus-theseus/issues/310#issuecomment-8297539463)

> This file is the structured durable handoff for Campaign #310. Update it at every slice integration or state change so a fresh coordinator session can resume without access to prior conversations. Git history and GitHub issues remain authoritative when anything here conflicts.

## Authorization and grant

- **Profile:** `campaign@1` (authorizes `slice_merge` and `upstream_sync` on `dev-native-context-ledger` for slices A–D)
- **Promotion mode:** `manual` into `dev` (**NOT authorized**)
- **Owner grant source:** [#310#issuecomment-8295208284](https://github.com/Lodactio/odysseus-theseus/issues/310#issuecomment-8295208284) (2027-01-01 UTC)
- **Verbatim grant:** *"Approve #309 proposal v1 and authorize implementation slices A–D under `campaign@1`, with manual promotion."*
- **Handoff from #309:** Accepted in [#310#issuecomment-8297539463](https://github.com/Lodactio/odysseus-theseus/issues/310#issuecomment-8297539463). All 8 comments on #309 were read and nothing further is needed from investigation session `f96e0ca7-1998-4f82-b88b-932081143086`.

### Pending authorizations / out of scope

| Item | Status | Required decision |
| --- | --- | --- |
| Promotion into `dev` | **Not authorized** | Separate owner approval of the exact validated commit after criteria A–I pass |
| Paid hosted experiments | **Not authorized** | Separate owner decision with budget ceiling |
| Authority-conveyance changes | **Out of scope** | Refer to #278, #279 and the owner |
| Projection implying assistant initiative for harness-acquired observations | **Not authorized** | Separate owner decision |
| Production synthetic assistant calls, graph index migration, UI redesign, new simulation harness, Deep Research rewiring | **Out of scope** | Requires new scope decision |

## Operating rules

- **Coordinator role:** Does not write behavioral implementation patches (including review fixes). Routes slices and fixes to `Implementation` route workers (`a5d25491-310b-4327-a954-26a83299b6a4`) in isolated worktrees off `dev-native-context-ledger`.
- **Independent review rule:** Every behavioral commit requires an exact-SHA independent review on the `Independent validation` route (`0c4a1333-f0bd-4fee-add8-5d37ed05c340`).
- **Cross-model rule:** Work authored by Claude 5.6 (Sonnet 5.6, Opus 5.6 or later) must be reviewed at its exact SHA by GPT or Gemini — never by another Claude 5.6 session. Author model and reviewer model must be recorded for every integrated commit.
- **Evidence rules:** Pin every claim to an exact commit SHA, exact command text, real exit code (using `set -o pipefail` or `PIPESTATUS` when piping), and state explicitly what was not checked.

## Slice status

| Slice | Depends on | Status | Author session / model | Slice commit | Reviewer session / model | Validation verdict | Integrated at |
| --- | --- | --- | --- | --- | --- | --- | --- |
| A. Canonical request view in shadow | #291 base (`60f5626f`) | Pending dispatch | — | — | — | — | — |
| B. Versioned profile and adapter diagnostics | A | Waiting on A | — | — | — | — | — |
| C. One read-only Auto-Assembler and ephemeral evaluation | A, B | Waiting on A, B | — | — | — | — | — |
| D. Durable acquisition epochs for that source | A–C; #284 integration review | Waiting on A–C and #284 | — | — | — | — | — |

### Slice definitions (from #309 proposal v1)

- **Slice A:** Add typed canonical request records and a pure projection beside exactly one native entry path. Reuse `PromptSlot`, `ItemRef`, `Manifest`, transcript and actual-wire recorder. No request behavior or storage change. Outbound bytes and authored history must be identical with shadow enabled, including ordered/repeated roles, media, tool-only assistant turns and parallel tool batches.
- **Slice B:** Small versioned registry of native transport families aligned with existing capability ownership, compared only at first. Prove pair mapping, strict rejection, attachment boundaries, loss records and stable prefixes with synthetic payloads. No new wire behavior for profiles lacking native tools.
- **Slice C:** One chat autosearch source through current owner-scoped lookup. Opt-in with the #291 baseline still available. Fixtures prove provenance, eligibility, relevance, duplicate suppression, no new dialogue authorship, no extra side effects, and honest unavailable states. Retrieved content is contextual evidence, never an instruction.
- **Slice D:** Scoped, versioned durable acquisition epochs for that source after #284 integration review. Validated against real storage with a started app: crash, restart, fence, immutability, owner isolation, selective retention/deletion, stale authorization, reconstruction, rollback, and preserved loss reporting.

## Acceptance criteria (A–I)

| Criterion | Status | Required evidence | Evidence references |
| --- | --- | --- | --- |
| **A.** Canonical inference records independent of provider payload; unchanged outbound bytes & authored history with shadow enabled | Open | Targeted tests + controlled integration on exact SHA | Pending Slice A |
| **B.** Versioned provider profile selects roles, placement, serialization; synthetic checks; no new wire behavior without native tools | Open | Targeted tests + synthetic payload checks + controlled integration | Pending Slice B |
| **C.** Opt-in read-only autosearch pilot; provenance/eligibility/relevance/dedup; evidence-not-instruction; honest unavailable states | Open | Deterministic fixtures + independent controlled integration | Pending Slice C |
| **D.** Durable acquisition epochs validated against real storage with started app (crash/restart/fence/isolation/retention/rollback/loss) | Open | Controlled integration with real storage + started app | Pending Slice D + #284 review |
| **E.** Investigation of append-only tool results persisted across later turns and prompt-caching effect vs ephemeral control | Open | Observed cache reads vs ephemeral control | Pending Slice C/D evaluation |
| **F.** Measured provider behavior, model output quality, context fidelity, token consumption, cache performance (naming profile/backend/model/template/count semantics) | Open | Empirical measurements with full provenance | Pending evaluation |
| **G.** Live provider testing, signed inference replay, and application integration validation complete before promotion request | Open | Live infrastructure + replay + started app | Pending pre-promotion gate |
| **H.** Exact-SHA independent review satisfying cross-model rule for every integrated commit, with author and reviewer models recorded | Open | Independent validation reports per commit | Pending Slice A–D integrations |
| **I.** Combined candidate passes affected regressions & required CI at exact head, independent controlled integration report, and reconciled docs | Open | Combined regression + CI + independent report + docs | Pending combined candidate |

## Coordination dependencies

| Issue | Role in Campaign #310 | Current notes |
| --- | --- | --- |
| [#291](https://github.com/Lodactio/odysseus-theseus/issues/291) | Role-integrity base (PR #303 reconciled #278/#291) | Open criteria C2–C11 and pending hosted/model matrix remain visible in slice gates. |
| [#278](https://github.com/Lodactio/odysseus-theseus/issues/278) / #279 | Authority policy | Any change to how authority instructions are conveyed is referred to #278, #279 and owner. |
| [#284](https://github.com/Lodactio/odysseus-theseus/issues/284) | Durable execution & claim fencing (`dev-exec`, `stage: audit`) | Request integration review on durable-write seam after Slices A–C and before starting Slice D. |
| [#308](https://github.com/Lodactio/odysseus-theseus/issues/308) | Test execution infrastructure (`dev-test-execution-infrastructure`) | In restricted sandboxes `scripts/test-isolated` fails at `sudo` under `no-new-privileges`; record limits honestly and use sanctioned runners/hosted CI rather than bypassing sandbox restrictions. |
| #64, #65, #66, #290 | Design references | Prior context/handoff research and Deep Research bounded stage prompt reference. |

## Decisions log

| Date (UTC) | Decision | Source / rationale |
| --- | --- | --- |
| 2027-01-01 | Approve #309 proposal v1 and slices A–D under `campaign@1`, manual promotion; add 9 owner requirements (criteria A–I) | [#310#issuecomment-8295208284](https://github.com/Lodactio/odysseus-theseus/issues/310#issuecomment-8295208284) |
| 2027-01-02 | Campaign branch `dev-native-context-ledger` created at `60f5626fc2449742c7bc1b747a23dc4a2e4a42a3`; #309 handoff accepted | [#310#issuecomment-8297539463](https://github.com/Lodactio/odysseus-theseus/issues/310#issuecomment-8297539463) |

## Outstanding findings and risks

1. **Test execution in restricted sandbox (#308):** During #309, `python -m pytest --version` failed (pytest absent in system Python) and `scripts/test-isolated` failed before pytest due to `sudo` under `no-new-privileges`. Workers should check actual environment capability and report honestly; hosted GitHub Actions remains the sanctioned path for full/integration runs.
2. **No live local endpoint verified yet:** During #309, `OLLAMA_HOST=http://127.0.0.1:11434 ollama list` exited 1 at socket creation in the sandbox. Live provider testing and cache measurements (Criteria E, F, G) require sanctioned live access.
3. **Existing wire-contract constraints (from #309 independent static check):** Existing tagged carrier requires a lawful conversation or tool-result anchor and cannot host text in a call-only assistant message; tagged observation does not make a native tool batch compatible with ChatGPT Subscription (`build_responses_input` at `src/chatgpt_subscription.py:937`); actual HTTP body remains authoritative for `Manifest` (`src/context/recorder.py:247`).

## Resume instructions

1. Read this file and `#310` (body + latest comments).
2. Run `git log --first-parent 60f5626fc2449742c7bc1b747a23dc4a2e4a42a3..origin/dev-native-context-ledger` and compare against the slice table above (Git wins on any discrepancy).
3. Before any slice merge or upstream sync, verify the grant and run `python scripts/campaign.py check 310 <operation> --into dev-native-context-ledger --expect-head <sha>` (or verify manually if `gh` is unavailable).
4. Never merge a commit without an exact-SHA independent validation report satisfying the cross-model rule.

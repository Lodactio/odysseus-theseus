# Pre-existing CI failures on Lodactio/odysseus-theseus

- **Date:** 2026-12-21
- **Status:** investigation and validation note only. This document records findings. It is not a code fix, CI configuration change, credential rotation, or authorization to rewrite history.
- **Scope:** investigation only. No application code, history, or CI configuration was changed.
- **Method:** KASE `engineering-validation` (independent verification). `publication-readiness` secret-handling rules were applied to the gitleaks findings: locators only, no secret values.
- **Target revision:** `dev` at `d1c7f02b748ef95d782af845c5314d0518524965` (squash merge of PR #52).
- **Compared with:** PR #52 head `cc848eada81ecdc2071fba8aea371b700018e8a7`; Stage 5 PR #51 head `4df08ac13b9554f5e1ef3787c2f6bb9244cd4aa5`.
- **Evidence standard:** current source, CI logs, and git history. Plans were not treated as shipped behavior.

PR #52 changed five documentation and inventory paths only. None of the findings below is in that diff.

This note is retained as Theseus validation evidence. Later repairs, if authorized, need their own change. Do not treat this landing as a repair of Secret scan, pip-audit, or `ci / PR checks`.

## Verdict

| Failure | Real or false positive | First entered | Blocks merges today? | Blast radius |
| --- | --- | --- | --- | --- |
| Secret scan / gitleaks | Three scanner hits. One research-doc false positive. Two test-fixture hits that match secret *shapes* but are synthetic, not live credentials. | Fixtures: 2026-12-16, commit `19c55362`, PR #8. Research line: 2026-12-19, commit `91038faa`, PR #32. | Check is red and documented as a merge gate, but PRs #51–#54 still merged. Live ruleset settings were not readable. | Every later PR that runs Secret scan. Full-history scan, so editing current files alone does not clear it. |
| pip-audit (`orjson==3.13.0`, PYSEC-2026-4403 through 4406) | Real advisories. No patched upstream `orjson` release. | Transitive install via `chromadb-client`, already on the fork baseline `0c0309a1`. Advisories published 2026-12-10. | Advisory. Job has `continue-on-error: true`. Workflow conclusion stayed `success`. | RAG / memory path and the Compose Chroma sidecar. Theseus application code does not import `orjson`. |
| `ci / PR checks` `startup_failure` | Real startup block. Workflow never created jobs. | First recorded run is PR #51 on 2026-12-21. Workflow file dates from 2026-06-03. | Annotation is a GitHub default policy block, not a description-check failure. PRs still merged. | PR description, title, and mergeable-label jobs never ran on this public repository. |

GitHub Actions history on this repository currently contains 50 runs, all from 2026-12-21. PR #50 and the commits that introduced the gitleaks findings have no Secret scan runs. The findings therefore predate the first observed CI execution.

## Check matrix

| Check | Disposition | Evidence |
| --- | --- | --- |
| PR #52 file list excludes finding paths | Pass | GitHub PR files and `git diff d1c7f02b^1 d1c7f02b`: five docs/inventory paths. |
| PR #52 gitleaks job failed with the three reported findings | Pass (reported CI) | Job `156696583709`, run `50777905292`. Same fingerprints as PR #51 job `156666704357`. |
| Independent gitleaks 8.30.1 scan of `d1c7f02b` | Fail, same 3 findings | Local pinned binary, `--redact --verbose`. 2965 commits scanned. |
| Research-doc hit is a live credential | Fail (false positive) | Line 55 is OAuth prose. Redacted span sits between `refresh-token disclosure,` and `and no leaking`. |
| Test fixtures are live credentials | Fail as live secrets; Pass as scanner shape matches | JWT payload is a public example (`alg` HS256, `sub` 1234). OpenSSH block decodes to a 21-byte dummy starting with the OpenSSH magic, not a usable key. |
| PR #52 pip-audit advisory job | Fail, advisory | Job `156696586433`. Same four IDs on PR #51 job `156666705609`. |
| Independent pip-audit of the resolved `requirements.txt` tree | Fail, same four IDs | `orjson==3.13.0` required only by `chromadb-client==1.5.9`. No fix versions listed. |
| `dependency-review (PR gate)` | Skipped | Workflow `if:` requires `github.repository == 'odysseus-dev/odysseus'`. |
| `ci / PR checks` on PR #52 | Startup failure | Run `50777905382`, 0 jobs. Annotation: GitHub restricts `pull_request_target` on public repositories by default. |
| Branch protection / ruleset contents | Not run | API returned 403 for rulesets and `dev` protection. Merge behavior is observed from merged PRs. |
| Secret scan on `dev` pushes | Not applicable | Workflow triggers on pull requests, `main` pushes, and manual dispatch. This fork has no `main`. |

## 1. Secret scan / gitleaks

### What CI reported

Workflow `.github/workflows/secret-scan.yml` checks out full history and runs pinned gitleaks 8.30.1:

`gitleaks git --no-banner --redact --verbose .`

PR #52 job: [Secret scan](https://github.com/Lodactio/odysseus-theseus/actions/runs/50777905292). Three findings, none in the PR #52 diff:

1. `docs/theseus/research/2026-12-19-public-forks/interaction-runtime-forks.md` line 55, rule `generic-api-key`, commit `91038faa78df9d6fe66e3d01530533e2e7a0d787`.
2. `tests/test_log_safety.py` line 58, rule `jwt`, commit `19c553629e20a052f40655a686277e50a67687af`.
3. `tests/test_log_safety.py` line 62, rule `private-key`, same commit.

Independent rescan of current `dev` `d1c7f02b` reproduced the same three fingerprints. `.gitleaks.toml` allowlists other reviewed fixtures; it does not cover these three.

### Real or false positive

**Research line 55: false positive.** The line is research prose about Microsoft OAuth mail handling. Gitleaks redacted a token after the phrase `refresh-token disclosure,`. That span is ordinary English with a slash, not a credential. No rotation is warranted.

**Test lines 58 and 62: scanner true positives for secret-shaped fixtures; false positives as leaked live secrets.** The file tests `core.log_safety.sanitize_log_text`. Line 58 holds a JWT-shaped fixture whose decoded payload is a public example subject, not an issued token. Lines 62–63 hold a truncated OpenSSH private-key block whose body is dummy base64, not a usable key. A later truncated RSA fixture on line 67 was not reported. Treat the committed fixtures as test data. Do not print or reuse them.

These hits are still real CI failures: the job exits 1 whenever gitleaks reports any leak.

### When it entered

- JWT and private-key fixtures: commit `19c55362` on 2026-12-16, merged the same day as [PR #8](https://github.com/Lodactio/odysseus-theseus/pull/8). That commit extended log redaction and added the fixtures. `tests/test_log_safety.py` already existed from upstream commit `0f82410e` (2026-06-22) for URL redaction only.
- Research line: commit `91038faa` on 2026-12-19, merged 2026-12-20 as [PR #32](https://github.com/Lodactio/odysseus-theseus/pull/32).

Neither landing has a Secret scan run in current Actions history. The first Secret scan runs are the four pull requests on 2026-12-21, all failed.

### Blocks merges or advisory

`website/security-ci.md` lists Secret scan as blocking. The workflow itself has no `continue-on-error`. Observed merge behavior: PR #51, #52, #53, and #54 all merged with gitleaks red. `docs/maintainers/native-test-coverage.md` says the repository ruleset `Protect dev` is currently disabled. Live protection settings were not readable from this run.

Until a required-check rule actually enforces `gitleaks`, the red check does not stop merges. If that rule is later enabled, every subsequent PR will be blocked until these history findings are cleared.

Secret scan does not run on `dev` pushes, so the default branch itself does not re-report the failure after merge.

### Blast radius

- Every pull request that runs Secret scan, including documentation-only PRs.
- Full-history scan: deleting or rewriting the current lines does not remove the historical blobs.
- No evidence of a live credential in these three findings. The operational risk is a permanently red scanner and a blocked gate if enforcement is turned on, plus scanner fatigue that can hide a later real leak.

### What a later fix would need to change

A later fix should keep full-history scanning and avoid printing fixture values.

1. **Research false positive:** reword line 55 so the generic-api-key rule no longer matches, or add a narrow `.gitleaks.toml` allowlist for that reviewed prose. Because gitleaks scans history, a current-tree edit alone is not enough unless the historical finding is allowlisted by fingerprint, path, and rule.
2. **Synthetic fixtures:** keep the redaction tests, but stop committing JWT- and PEM-shaped literals, or add reviewed allowlists like the existing dummy-key exception for `tests/test_trace_artifact_sanitizer.py`. History still contains commit `19c55362`, so allowlisting is required unless history is rewritten. This investigation does not authorize a history rewrite.
3. Re-run `gitleaks git` on full history and confirm zero findings before treating Secret scan as green.

Do not rotate credentials for these three findings.

## 2. Dependency review / pip-audit (`orjson==3.13.0`)

### What CI reported

Workflow `.github/workflows/dependency-review.yml`:

- `dependency-review (PR gate)` is skipped on this fork.
- `pip-audit (advisory)` has `continue-on-error: true` and runs `pip-audit -r requirements.txt --strict` first.

PR #52 job: [Dependency review](https://github.com/Lodactio/odysseus-theseus/actions/runs/50777905361). The advisory job failed on the first requirements file:

```
orjson 3.13.0  PYSEC-2026-4404
orjson 3.13.0  PYSEC-2026-4405
orjson 3.13.0  PYSEC-2026-4403
orjson 3.13.0  PYSEC-2026-4406
```

No fix versions were listed. The workflow conclusion was still `success` because the failing job is advisory. PR #51 showed the same four IDs. PR #52 did not change dependency files.

Independent audit of a fresh install of current `requirements.txt` reproduced the same four IDs and the same package version.

### Real or false positive

**Real advisories, not scanner noise.** `orjson` is not named in `requirements.txt`, `requirements-dev.txt`, or `requirements-optional.txt`. It is installed because `requirements.txt` depends on unpinned `chromadb-client`, which resolved to 1.5.9 and requires `orjson>=3.9.12`. The only installed distribution that requires `orjson` is `chromadb-client`.

Public records:

| pip-audit ID | Alias | Effect |
| --- | --- | --- |
| PYSEC-2026-4403 | CVE-2026-111182 | `orjson.loads()` key-cache hash collisions can substitute one JSON object key for another, including across requests in the same process. CVSS 8.2. Affected 2.0.10 through 3.13.0. |
| PYSEC-2026-4404 | CVE-2026-111186 | Heap buffer overflow in `orjson.dumps()` when serializing strings followed by numbers. |
| PYSEC-2026-4405 | CVE-2026-111189 | Use-after-free in `orjson.loads()` on a released `memoryview`. Affected 3.5.0 through 3.13.0. |
| PYSEC-2026-4406 | CVE-2026-120506 | Heap buffer overflow in `orjson.dumps()` when closing nested arrays. |

Trail of Bits and OpenAI published these on 2026-12-10. Upstream `orjson` 3.13.0 has no patch. Downgrading is not a fix. Public write-ups recommend leaving `orjson` for the standard library `json` module, `jiter`, or the temporary `meteorjson` fork.

### When it entered

- `chromadb-client` is already on fork baseline `0c0309a1` (2026-12-15) and remains unpinned on current `dev`.
- `orjson==3.13.0` appears in the Phase 0 environment snapshot `docs/theseus/validation/upstream-main-9d0d372/PYTHON-ENVIRONMENT.txt`.
- The advisories were published 2026-12-10, before this fork existed. The first observed pip-audit failure on this repository is PR #51 on 2026-12-21.

This is a pre-existing transitive dependency, not a PR #52 introduction.

### Blocks merges or advisory

Advisory. The job is documented as non-blocking, `continue-on-error: true` is set, and the Dependency review workflow stayed green on PR #51 and PR #52. The blocking dependency-review gate does not run on this fork.

### Blast radius

Theseus application code has no `import orjson`. Runtime exposure is through Chroma:

- `src/chroma_client.py` builds `chromadb.HttpClient`. The installed client imports `orjson` and uses `orjson.loads` on HTTP responses and `orjson.dumps` on requests (`chromadb/api/fastapi.py`, `chromadb/api/base_http_client.py`).
- Compose files pin `docker.io/chromadb/chroma:1.5.9`. The matching Python server package calls `orjson.loads` on request bodies.

If RAG or memory talks to that sidecar, attacker-influenced JSON can reach `orjson` in the Theseus process (client response parse) and in the Chroma process (server request parse). Default Compose binds Chroma to `127.0.0.1:8100`, which limits remote exposure of the sidecar port. It does not remove in-process client parsing of Chroma responses, or parsing of documents and metadata that Chroma stores and returns.

Optional extras were not fully audited here: CI stops at the first failing `pip-audit -r requirements.txt`.

### What a later fix would need to change

There is no patched `orjson==3.13.x` to pin.

A later fix needs one of:

1. A `chromadb-client` / Chroma release that stops depending on vulnerable `orjson`. Upstream Chroma issue 8073 and PR 8076 were still open as of this investigation; they are not shipped Theseus behavior.
2. A reviewed replacement or compatibility shim such as `meteorjson`, including the Chroma client import path, plus a pin so pip-audit no longer resolves `orjson==3.13.0`.
3. Removal or replacement of the Chroma dependency, which is a product change and needs its own authorization.

After the dependency change, re-run all four CI pip-audit commands, including `requirements-dev.txt` and `requirements-optional.txt`. Keep the job advisory unless the project decides otherwise. Do not treat a green advisory job as proof that Chroma JSON parsing is safe until the vulnerable library is gone from both the app environment and the sidecar image.

## 3. `ci / PR checks` startup failure

### What CI reported

PR #52 run [50777905382](https://github.com/Lodactio/odysseus-theseus/actions/runs/50777905382): event `pull_request_target`, conclusion `startup_failure`, duration none, **zero jobs**. PR #51 run `50768992961` is the same. All four recorded runs of workflow `ci / PR checks` (`.github/workflows/pr-description-check.yml`) are `startup_failure`.

The public run page annotation is:

> GitHub restricts `pull_request_target` on public repositories by default. To allow the event trigger, configure an Actions policy.

That matches GitHub's documented default policy for public repositories.

### Real or false positive

**Real startup failure, not a failed description check.** The workflow never started `Check PR description`, `Check PR title (Conventional Commits)`, or `Flag unmergeable PRs`. The YAML is otherwise a normal inherited workflow: it checks out the base branch scripts and comments or labels through the API. Jobs are also written to skip bot authors, but that `if:` never ran because startup failed first.

### When it entered

The workflow file was added upstream on 2026-06-03. This fork's Actions history currently starts on 2026-12-21 with PR #51. The first observed `startup_failure` is that PR. There is no earlier successful run of this workflow in the 50 stored runs.

### Blocks merges or advisory

The run is red/`startup_failure`, but PR #51 and PR #52 still merged. Whether GitHub treats a startup failure as a required check depends on ruleset configuration, which was not readable here. Observed behavior: it did not block those merges.

Because the jobs never ran, PR template completeness, Conventional Commit titles, and conflict labels were not enforced by this workflow on those PRs.

### Blast radius

Every pull request on this public repository that would have triggered `pull_request_target` for `ci / PR checks`. Same-repository PRs are affected, not only fork PRs. Issue description checks use a different workflow and event.

### What a later fix would need to change

A later fix needs a repository Actions policy decision, not a PR-description script change:

1. If `pull_request_target` is still required for label and comment writes, an administrator must opt this public repository into allowing that event, then confirm the workflow still checks out only the base branch and never executes pull-request code.
2. If the elevated token is unnecessary, move the workflow to `pull_request` and accept the usual fork-token limits, or split comment/label writes from untrusted checkout.

Until one of those lands, `ci / PR checks` will keep failing at startup on this public repository.

## Residual risks and limits

- Branch protection and ruleset enforcement were not readable (HTTP 403). Merge-blocking conclusions use workflow configuration plus observed merges.
- Secret scan history coverage is the current `dev` clone plus CI logs. Other forks, tags, and deleted refs were not separately scanned.
- pip-audit of optional extras was not independently completed; CI fails closed on `requirements.txt` first.
- Exploitability of the orjson advisories against a live Theseus/Chroma deployment was not demonstrated. The finding is that vulnerable code is installed and reachable on the Chroma client/server JSON path.
- Post-merge `dev` checks on `d1c7f02b` were still running when this report was written. They are outside the three failures under investigation. Secret scan does not run on that push event.

## Readiness conclusion

Within the inspected evidence, PR #52 did not introduce these three failures. Gitleaks is a real red merge-gate check caused by one prose false positive and two synthetic fixtures already on `dev`. pip-audit is a real advisory finding against transitive `orjson==3.13.0` with no upstream fix. `ci / PR checks` is a real public-repository `pull_request_target` policy startup failure. None of the three currently stops merges on this repository, based on PRs #51 and #52 merging while the checks were red.

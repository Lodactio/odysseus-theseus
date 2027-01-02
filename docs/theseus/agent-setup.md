# Coding agent setup

Use this instruction in the host's project settings or first task message.

> Read the checkout's `AGENTS.md` and follow its startup steps. Use repository files for procedures. Report host limitations and any checks they prevent.

| Host | Where to put it |
| --- | --- |
| Claude | Use the instruction in project guidance. Allow the repository MCP server only where authorized. |
| Helium / Antigravity | Put it in workspace instructions and give workers the checkout path. |
| Codex | If the root instructions are already in context, follow them directly. Otherwise supply the instruction in the task. |
| Cursor | Use a project rule scoped to this repository. |
| Other agents | Paste it into the task. A file reader or shell can open the referenced Markdown. |

## Cloud capabilities

[Cloud setup](../../scripts/cloud-setup.sh) can exit successfully after optional failures. Read the manifest named in [AGENTS.md](../../AGENTS.md) as data. Check `repository`, `generated_at` and schema version before relying on it. For schema 1, report failed `steps` by name and distinguish `not_attempted`. Keep raw logs private. If missing, stale or unreadable, probe only what the task needs. Verify paths locally before use. Install missing dependencies only within the authorized environment and report changes.

- Check `runtimes` for executable, version and `dependencies_verified`. Use the CI environment (normally `./venv/bin/python`, Python 3.11) for development. Repeat runtime-sensitive checks with the production interpreter (Docker Python 3.14). Paths vary by host. Record actual versions and missing coverage.
- Start with `./venv/bin/python -m pytest <test-path>` when that environment is available. For large parallel-safe runs with pytest-xdist, choose workers within CPU, memory and service capacity, accounting for other jobs. Use `-n 4` only if it fits. Run shared-state tests serially.
- For whole suites and anything that starts servers or handles hostile input, use the runner that CI uses: `scripts/test-isolated scripts/with-test-postgres ./venv/bin/python -m pytest <test-path>`. It gives the tests an ordinary user, no outside network and a disposable PostgreSQL server. It works as root in a cloud container and stops when it cannot isolate. There, changes to the checkout and report files are gone afterwards, so read the output. See the [test suite notes](../../tests/README.md#running-focused-subsets-taxonomy-markers).
- The manifest records setup, not what this session may do. Run the [capability preflight](../../tests/README.md#capability-preflight-and-inventory) to measure that before choosing how to run tests.
- Check `capabilities` before relying on Chromium, containment, history or [CodeGraph](../../AGENTS.md#finding-code). A smoke test covers setup only. For `integration_servers`, Dovecot binary and Radicale and aiosmtpd import checks leave protocol tests unattempted. Exercise the required service separately.

## Worktree-local CodeGraph

From the actual implementation checkout root, run `codegraph status`, including
inside a nested worktree when that is where the implementation lives. If the
index points to another checkout, run `codegraph init --yes` from the
implementation root. After edits or branch switches, run `codegraph sync` and
then `codegraph status` again; rely on query results only when the status names
the intended checkout and reports an up-to-date index. Do not index unrelated
nested checkouts, seek write access to the parent repository's `.codegraph/`
index, or commit `.codegraph/` artifacts. Routine environment initialization
does not need individual owner approval.

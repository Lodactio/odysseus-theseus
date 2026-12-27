---
title: Engineering guards (strict and ratchet rules)
when: Before adding or changing a test, a route handler, async code that starts tasks, or the rule checker itself.
paths:
  - tests/**/*.py
  - routes/**/*.py
  - app.py
  - companion/**/*.py
  - scripts/check_rules.py
  - src/mail/**/*.py
  - scripts/check_rules_baseline.json
  - scripts/check_rules_public_routes.json
---

# Engineering guards

What a good test looks like is in
[the testing standard](../../../tests/TESTING_STANDARD.md), and what a test
proves is in [evidence and acceptance](acceptance.md#tests-that-count-as-evidence).
This page describes the parts that a script checks, and one rule for
[async code](#async-code) that no script checks.

`scripts/check_rules.py` runs two kinds of rule (standard library only):

- **strict**: any finding fails the check.
- **ratchet**: findings are counted per file and compared with the committed
  baseline `scripts/check_rules_baseline.json`. A file may not go above its
  allowance. When a count goes down the check also fails until you run
  `python scripts/check_rules.py --update-baseline`, so each fix is locked in.
  New files start with an allowance of 0.

In CI the allowance is the lower of the working-tree baseline and the baseline
committed on the pull request base (`--base-ref origin/<base>`, read with
`git show`), so a pull request cannot raise its own allowance by editing the
baseline. `--init-baseline` writes current counts even when they are higher;
use it only when adding a new rule, and say so in the pull request.

Useful commands:

```bash
python scripts/check_rules.py                    # all rules
python scripts/check_rules.py --list             # every finding with file:line
python scripts/check_rules.py --rule route_privilege --list
python scripts/check_rules.py --update-baseline  # after fixing findings
```

A justified exception is a comment on the line or the line above:
`# <marker>: <reason>`. The reason is required.

## Rules

### `test_real_sleep` (ratchet)

Real `time.sleep(...)` calls (or a bare `sleep(...)` imported from `time`) in
`tests/**/*.py`. `time.sleep(0)` is a scheduler yield and is not counted.
Use a fake clock, an event or a condition instead (see
`tests/TESTING_STANDARD.md`). Marker: `# real-wait: <reason>`.

False positives: a `sleep` inside a helper subprocess script written as code
in a test file is counted, as is a sleep that a test patches away later
through a different name. `asyncio.sleep` is not counted.

### `test_sys_modules_patch` (ratchet)

Uncontrolled writes to `sys.modules` in tests: `sys.modules[x] = ...`,
`del sys.modules[x]`, and `sys.modules.pop/update/setdefault/clear/popitem`.
`monkeypatch.setitem(sys.modules, ...)`, `patch.dict(sys.modules, ...)` and the
`tests.helpers.import_state` helpers restore state themselves and are not
counted. Marker: `# sys-modules: <reason>`.

False positives: a write inside a `try/finally` that restores the entry, and
the isolation helpers themselves (`tests/helpers/import_state.py`), are
counted. Aliases (`mods = sys.modules; mods[x] = y`) are missed.

### `test_source_read` (ratchet)

Tests that read repository source as text instead of exercising behaviour:
`inspect.getsource*`, and `read_text`, `read_bytes` or `open` whose path
expression contains a source-path literal (a string starting with a source
root such as `static`, `src`, `routes`, `core`, `app.py`, or ending in a source
extension such as `.py`, `.js`, `.css`, `.html`). Simple name assignments in
the same file are followed, so `SRC = ROOT / "src/x.py"` then
`SRC.read_text()` is counted. Paths built from `tmp_path`, `tmpdir` or
`tempfile` are skipped. Marker: `# source-read: <reason>` (for real contract
tests, for example a check that a vendored file keeps its licence header).

False positives: reading a checked-in fixture whose name ends in `.py` or
`.html` outside a `fixture` path; reading a generated file under `static/`
that is itself the product. False negatives: paths built by a helper in
another module, or from `__file__` with no literal.

### `test_kill_by_name` (strict)

Tests must kill only the PIDs they started, never processes by name
(`pkill`, `killall`, `taskkill /IM`). Marker: `# kill-by-name: <reason>`.

### `route_privilege` (ratchet)

How auth works today: `AuthMiddleware` in `app.py` authenticates every request
(session cookie, API bearer token, or the loopback internal-tool header) when
`AUTH_ENABLED`, except the paths in `AUTH_EXEMPT_EXACT`, `AUTH_EXEMPT_PREFIXES`
and `AUTH_EXEMPT_PATTERNS`. With login off, `LocalOperatorMiddleware`
(`src/local_operator.py`) asks every request for the local sign-in instead.
Authentication only says *someone* is signed in.
Scoping data to the caller and checking privileges is each handler's job:
`require_user` / `get_current_user` / `effective_user`, `require_admin`,
`require_privilege(...)`, owner checks, or reading
`request.state.current_user` / `api_token*`.

The rule walks every `@<router>.<method>(...)` handler in `app.py`,
`routes/**` and `companion/**` with `ast` and counts handlers with no
caller check. A handler counts as guarded when any of these holds:

- the router was built with `APIRouter(dependencies=[...guard...])`;
- the decorator has `dependencies=[...guard...]`;
- a parameter default or annotation is `Depends(guard)` or a guard call;
- the body calls a guard, reads the caller identity from `request.state`, or
  calls a helper in the same file that does (resolved to a fixed point, also
  through `run_in_threadpool(helper, ...)`).

A guard is a call named `require_*` (except a few non-auth names such as
`require_launch`), `get_current_user`, `effective_user`, `is_admin`,
`protect_native_control`, or `verify_/assert_/check_/ensure_*` with an
auth-related word (`owner`, `user`, `admin`, `access`, `token`, ...).

Intentionally public routes go in `scripts/check_rules_public_routes.json`
with a reason; the strict rule `public_route_allowlist` fails on an entry with
no reason or one that no longer names an unguarded route.

False positives: a handler that is protected only by a check in a helper from
another module that is not named like a guard. False negatives: a guard call
that does not gate the response (for example a `require_user` whose result is
ignored on one branch). The rule proves a check is declared, not that it is
correct; targeted tests such as `tests/test_app_api_privileged_boundaries.py`
prove behaviour.

### `prompt_library` (strict)

ADR 0003 prompt bodies in `resources/prompts/**/*.md` use `###` headings,
`***` between sections and `*` bullets indented two spaces per level.
Split bullet lines above 240 characters and paragraph lines above 450.
Remove uppercase emphasis crutches. JSON examples must parse. The guard
warns when two bodies share more than 70% of their combined word trigrams.
The companion `tests/test_prompts_lint.py` loads the typed registry, checks
declared placeholders and validates examples against referenced Python
JSON schemas. Run both guards when adding an asset.

Each ID needs a literal reference in application code. Dynamically computed
IDs are missed and a literal in a comment or dead branch can look live.
The style check skips fenced code but can flag literal uppercase enum values
in ordinary prose.

### `inline_prompt` (ratchet)

In application Python and frontend JavaScript, move long prompt literals
(over 240 characters) into the library. The heuristic looks for assignments
to prompt/instruction/system names, including adjacent Python strings and
simple JavaScript arrays. It also covers Python system-message dictionaries
and named prompt arguments. Generic variable names and dynamically assembled
fragments can escape detection. Long non-instruction literals with similar
names can be flagged. The first CI run against a base predating the rule
calculates allowances directly from those files in the base commit.

### `mail_direct_access` (strict)

Only `src/mail/server/` may reach a mail provider or use the tables of the
accounts, the message index and the outbox, and only `src/mail/interface.py`
may import it. Everything else calls the interface, which checks who is asking
and limits how much one mailbox has running.

In application Python and the command line tools in `scripts/`, the rule
reports imports of `src.mail.server` and of the mail libraries (`imaplib`,
`smtplib`, IMAPClient), the names that open a connection in
`src/email_imap.py`, the `EmailAccount` model, and SQL that names one of the
tables. The tables of the AI features (summaries, tags, translations) are in
the same database file but belong to those features.

Not checked are `src/mail/` and the modules it is built on
(`src/email_imap.py`, `src/email_imap_search.py`, `src/email_threading.py`),
and three places that are listed with their reasons in `_MAIL_EXEMPT` in
`scripts/check_rules.py`: the database schema, the script that assigns old
mailboxes, and the demo mail server's scripts. SQL with a table name put
together from pieces is missed.

## Async code

No script checks this. Code that starts a task owns it on every way out: a
normal end, an error, and a cancellation from outside. Cancel the task and wait
for it in a `finally` block. A cancellation from outside can arrive during that
wait, and `except asyncio.CancelledError: pass` would swallow it. Note
`asyncio.current_task().cancelling()` before the `try`. After the wait, raise
`CancelledError` when the number has gone up. Check this also when the wait
raised nothing, because the child can absorb the cancellation
([finding](https://github.com/Lodactio/odysseus-theseus/issues/267#issuecomment-8111639626)).

# Approval of mail from scheduled tasks

- **Date:** 2026-12-25
- **Revision:** [PR #175](https://github.com/Lodactio/odysseus-theseus/pull/175), on top of `dev` at `6e1761f7`
- **Environment:** Linux cloud container without IPv6, Python 3.11

## What was run

| Check | Result |
| --- | --- |
| The app with a local SMTP server, a stand-in model and sign-in off: a task that mails another address, and one that uses the `send_email` tool | Both messages were held. The one approved in the Scheduled folder was delivered, and the other was not. |
| Tests that a result is held for every form of mail output, that agents, tasks and Theseus' own services cannot approve it, and that reminders and away replies are not held (`tests/test_mail_senders.py`) | Passed |
| The 545 test files that touch mail, tasks, reminders or settings | 10,032 passed, 4 failed |

## Limits

- **IPv6.** The 4 failures are `test_mail_connects_to_dual_stack_localhost[True-...]` in `tests/test_codeql_python_residual_closure.py`. They open an IPv6 socket, which this container does not support (`Address family not supported by protocol`). They fail the same way without this change, so mail over IPv6 is only checked in CI or on a machine that has it. *Later the same day:* the failure was a fault in Theseus. On a machine without IPv6 it gave up at the first IPv6 address instead of trying the IPv4 one. The four tests now pass in this container too.
- **No real provider.** Neither Gmail nor any other provider was tried. The open checks are in [#178](https://github.com/Lodactio/odysseus-theseus/issues/178).
- **External tools.** Mail that a task sends through an external MCP server is not held ([#177](https://github.com/Lodactio/odysseus-theseus/issues/177)). This was read in the code, not run. It was later run and closed.

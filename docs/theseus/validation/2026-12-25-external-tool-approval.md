# Approval of external tool actions

- **Date:** 2026-12-25
- **Revision:** [PR #185](https://github.com/Lodactio/odysseus-theseus/pull/185)
- **Environment:** Linux cloud container, Python 3.11

## What was checked

| Question | Result |
| --- | --- |
| Can a server be changed between the approval of a call and the call? | Yes, before this check: the call went to whatever was connected under the server's ID. Now it goes only to the connection that was checked, which must have the saved setup, and otherwise nothing is sent. A slow connect could also pass for a newer setup; it no longer can. An agent's approved call in a chat was already bound to its connection. |
| Can a server get a call from a check-in by naming or describing its tools? | Yes, before this check: a tool called `list_emails` was enough. Now the owner must have declared the tool, and the task's owner must be an administrator. |
| Does turning tool approval off also turn it off for changes that decide where data goes or who has access? | Yes, before this check. Now these always ask, whether approval is off by setting or environment, granted for the chat, or the run is unattended. |

The tests are in `tests/test_external_actions.py`. They use the real connection manager with stand-in sessions.

In the running app, with a stand-in stdio server and model: a task's result was held for `send_message` and `drop_table`, and approving one made exactly that call.

## Not checked

- **Real services.** No real MCP server was tried: not a hosted one over HTTP, not one with OAuth sign-in, and not a real mail or feed server for check-ins.
- **Another account at the same server.** If someone signs in to another account while a call waits, and the server's setup stays the same, Theseus does not notice. A sign-in replaces only a token, which also changes when it is renewed.
- **What a server does.** Theseus can check which server gets a call, not what that server does with it.

# Mail code: KASE evaluation

- **Date:** 2026-12-24
- **Status:** audit only. No application code was changed. Repairs are tracked in the linked issues.
- **Scope:** the mail routes, helpers and pollers, the shared IMAP layer, the agent's email MCP server and the mail actions in `src/builtin_actions.py`. CalDAV sync was tested but its code was not reviewed. Frontend files were not inspected.
- **Method:** KASE `engineering-validation`, `architectural-conformance` and `magic-begone`.
- **Target revision:** `dev` at `6b2ff811`.
- **Later fixes:** [#89](https://github.com/Lodactio/odysseus-theseus/pull/89), [#90](https://github.com/Lodactio/odysseus-theseus/pull/90) and [#91](https://github.com/Lodactio/odysseus-theseus/pull/91) fixed [#78](https://github.com/Lodactio/odysseus-theseus/issues/78) and [#80](https://github.com/Lodactio/odysseus-theseus/issues/80) to [#86](https://github.com/Lodactio/odysseus-theseus/issues/86) the same day. [#79](https://github.com/Lodactio/odysseus-theseus/issues/79) (permanent delete can remove other messages) and [#87](https://github.com/Lodactio/odysseus-theseus/issues/87) (mail limits and timeouts) were fixed after that. The findings below describe the target revision and were not re-tested here.

## Verdict

Mail is not usable on Python 3.14, which the Docker image ships: no message can be listed or opened ([#78](https://github.com/Lodactio/odysseus-theseus/issues/78)). On Python 3.13 the main mail and CalDAV paths work, but two mail actions can remove or misplace messages without saying so ([#79](https://github.com/Lodactio/odysseus-theseus/issues/79), [#80](https://github.com/Lodactio/odysseus-theseus/issues/80)), and the agent's mail tools do not work properly with Gmail ([#81](https://github.com/Lodactio/odysseus-theseus/issues/81), [#82](https://github.com/Lodactio/odysseus-theseus/issues/82)).

## Findings

| Issue | Finding | Evidence |
| --- | --- | --- |
| [#78](https://github.com/Lodactio/odysseus-theseus/issues/78) | On Python 3.14, fetching a header or body hangs until the timeout. `PolicyIMAP4.readline` reads `self.file`, which conflicts with the buffering `imaplib` does itself since 3.14. | Executed |
| [#79](https://github.com/Lodactio/odysseus-theseus/issues/79) | Permanently deleting one message runs a folder-wide `EXPUNGE`, so other messages flagged `\Deleted` are lost too. | Executed for the web route; the other callers were read |
| [#80](https://github.com/Lodactio/odysseus-theseus/issues/80) | Moving to a missing folder whose name contains "bin", such as Cabinet, puts the message in Trash and reports success. | Executed for the web route; for the agent, only the role function was run |
| [#81](https://github.com/Lodactio/odysseus-theseus/issues/81) | The agent's mail server has no OAuth support, so it cannot log in to or send from a Google sign-in account. | Configuration loaded and code read; not tested against Google |
| [#82](https://github.com/Lodactio/odysseus-theseus/issues/82) | The agent's live search skips Gmail's sent and archived mail, and treats several words as one phrase. | Executed with the local index bypassed |
| [#83](https://github.com/Lodactio/odysseus-theseus/issues/83) | A failed header fetch is returned as an empty list with no error, then cached. | Executed on 3.14 |
| [#84](https://github.com/Lodactio/odysseus-theseus/issues/84) | With sign-in enabled, web compose is refused by a mail server on a private address, even for an admin. | Address check run on its own and code read |
| [#85](https://github.com/Lodactio/odysseus-theseus/issues/85) | Filtering by a sender name with accents fails with an encoding error. | Executed |
| [#86](https://github.com/Lodactio/odysseus-theseus/issues/86) | The Sent list stays stale after sending until it is refreshed. | Executed |
| [#87](https://github.com/Lodactio/odysseus-theseus/issues/87) | Limits and timeouts for one decision differ between copies, and some model limits are not settings. | Source scan |

## Check matrix

The criteria are provisional, because none are written down for mail against a live server. Servers: Dovecot 2.3.21 with Gmail-style folder names, a local SMTP test server, and Radicale 3. Connections were plain text on the local machine.

| Check | Python 3.13.18 | Python 3.14 |
| --- | --- | --- |
| Log in, list folders | Pass | Pass |
| List, read and search messages | Pass | Fail, [#78](https://github.com/Lodactio/odysseus-theseus/issues/78) |
| Filter by a sender with accents | Fail, [#85](https://github.com/Lodactio/odysseus-theseus/issues/85) | Not run |
| Download an attachment | Pass | Not run |
| Flag, archive, move to an existing folder, trash, save a draft | Pass | Not run on the unmodified app |
| Permanently delete one message | Fail, [#79](https://github.com/Lodactio/odysseus-theseus/issues/79) | Not run |
| Send a message and file it in Sent | Pass | Pass |
| CalDAV: sync, create, edit one occurrence, delete one occurrence | Pass | Pass |
| Gmail, Google sign-in, TLS connections, the Docker image | Not run | Not run |

The 3.14 app run used the 3.14.6 interpreter with `imaplib.py` from 3.14.10, the version in the Docker image. The bare fetch also fails on unmodified 3.14.6. Restoring the standard library `readline` makes the same fetch succeed. With the override removed in a scratch copy, the 3.14 app matched 3.13 on list, search, read, flag, archive, delete, move and draft.

### Repository tests

- The mail and CalDAV test files on 3.13.18 gave 1,083 passed, 11 failed, 3 skipped and 2 errors. The causes seen in the output were test certificates rejected for a missing Authority Key Identifier, and a missing Playwright package or browser build in the test environment. They were not traced further.
- The same set on 3.14.6 did not finish within its time limit, because of the hangs. A run of `tests/test_email_imap_layer.py`, `tests/test_email_routes_imap_session.py` and `tests/test_email_helpers_imap_session.py` stopped at its limit of 6 failures, with 15 passed.
- `ci.yml` and `native-test-suites.yml` set up Python 3.11, so CI does not see a failure specific to 3.14.

## Architectural conformance

Governing sources: `AGENTS.md` (keep presentation, application orchestration, harness execution and shared infrastructure distinct) and [specs/email-contacts.md](../../../specs/email-contacts.md).

- **Conforms:** IMAP and SMTP sockets, TLS and the private-address rule have one owner, `src/email_imap.py`, used by the web app, the pollers and the agent server.
- **Drift: mail behaviour has two owners.** The web app and `mcp_servers/email_server.py` each implement account loading, folder resolution, search and sending. They share 28 function names, and most of those have different bodies. [#80](https://github.com/Lodactio/odysseus-theseus/issues/80), [#81](https://github.com/Lodactio/odysseus-theseus/issues/81) and [#82](https://github.com/Lodactio/odysseus-theseus/issues/82) are in this duplicated code. The spec already lists the parity gap.
- **Risk (inference): `setup_email_routes` is 6,266 lines.** The caches, connection pool, folder sync and handlers are nested in it, so they cannot be imported or tested alone.
- **Risk (inference): broad exception handling.** The four main mail files contain 375 `except Exception` lines. [#83](https://github.com/Lodactio/odysseus-theseus/issues/83) is one case where a failure looks like a normal result. Many are deliberate, so this is not a count of defects.
- **Stale comment:** `_invalidate_list_cache` says list entries last 8 seconds. `_LIST_TTL` is 45.

## Magic Begone

Scope: module-level constants and functions defined more than once in the files above, plus timeouts and token limits passed to calls. Prompts, SQL and CSS were not inspected.

| Value | Verdict | Reason |
| --- | --- | --- |
| Folder role words and candidate folder names, in the web app and agent server | FIX | Drifted: only the web list has `[Gmail]/Bin`. The role words cause [#80](https://github.com/Lodactio/odysseus-theseus/issues/80). |
| Urgency check: 200 tokens and 60 s in `email_pollers.py`, 220 and 30 s in `builtin_actions.py` | FIX | One decision, two values |
| Summary timeout: 180 s in `email_routes.py`, 240 s in `email_pollers.py` | FIX | One decision, two values |
| Fixed output limits: style 2,048, spam 512, calendar 16,384 | FIX | Model-dependent limits should be settings or derived from the model |
| IMAP timeout: 30 s for the web app, 20 s for the agent | CONTRACT | Two environment variables; `EMAIL_SOCKET_TIMEOUT` is not in the configuration reference |
| Unsubscribe scan limits, in both servers | CONTRACT | Equal today. `tests/test_action_menu_order.py` pins the 500-message scan limit in both; no test was found for the default and maximum result limits |
| Google OAuth timeout and token lifetime, in routes and helpers | NAME | Exact duplicates that can share one definition |
| Port 993, preview size and bulk download caps | FINE | Protocol value and fixed security guards |

## Repair order

1. [#78](https://github.com/Lodactio/odysseus-theseus/issues/78), with the mail tests run in CI on the Python version the image ships.
2. [#79](https://github.com/Lodactio/odysseus-theseus/issues/79) and [#80](https://github.com/Lodactio/odysseus-theseus/issues/80), because they lose or misplace mail.
3. [#83](https://github.com/Lodactio/odysseus-theseus/issues/83), so a failure is visible.
4. [#81](https://github.com/Lodactio/odysseus-theseus/issues/81) and [#82](https://github.com/Lodactio/odysseus-theseus/issues/82). Giving account loading, folder resolution and search one shared owner would remove the cause, but it changes agent behaviour and needs its own plan.
5. [#84](https://github.com/Lodactio/odysseus-theseus/issues/84), [#85](https://github.com/Lodactio/odysseus-theseus/issues/85), [#86](https://github.com/Lodactio/odysseus-theseus/issues/86), then [#87](https://github.com/Lodactio/odysseus-theseus/issues/87).

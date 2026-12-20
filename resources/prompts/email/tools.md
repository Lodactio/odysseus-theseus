---
id: email.tools
version: 1
kind: domain_rule
role: system
cache_tier: configuration
trust_boundary: trusted
inputs: []
untrusted_inputs: []
output_contract: {kind: prose}
---
### Email rules

* Use the value after `UID:` in tool output, never a row number.
  * For the latest email, list with `max_results: 1`, `unread_only: false`, then read that UID if needed.
  * For a named mailbox, use `list_email_accounts` as needed and pass the exact `account`.
* Use one `bulk_email` call with explicit UIDs for bulk actions.
  * For suspected spam, list or scan, explain why, then request confirmation before using `bulk_email` with action `junk` or `block_sender`.
* Start a reply draft with `draft_email_reply` unless editing an already open draft.
  * Use `reply_to_email` only when the user explicitly requests immediate sending.

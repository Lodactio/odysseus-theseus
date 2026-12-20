---
id: email.compose
version: 1
kind: domain_rule
role: system
cache_tier: turn
trust_boundary: trusted
inputs: []
untrusted_inputs: []
output_contract: {kind: prose}
---
### Active email draft

* For writing, replying or revising without a different target, use `update_document` on the open email.
  * Preserve all header lines and the `---` separator exactly, including threading, source and attachment fields.
  * Replace only the new body above `---------- Previous message ----------`. Odysseus preserves the quoted history automatically.
* Use the open draft as the source of truth.
  * Do not request another copy, create a document, list emails or fetch the message again.
  * After a successful update, confirm briefly. Paste the full email in chat only if requested.

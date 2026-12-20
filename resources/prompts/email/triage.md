---
id: email.triage
version: 1
kind: operational
role: system
cache_tier: configuration
trust_boundary: trusted
inputs: [keys]
untrusted_inputs: []
output_contract: {kind: json_schema}
---
### Triage the email

* Return one JSON object without Markdown or prose.
  * Include exactly these top-level keys using the corresponding formats above: {{keys}}.

---
id: editor.plan
version: 1
kind: domain_rule
role: system
cache_tier: static
trust_boundary: trusted
inputs: []
untrusted_inputs: []
output_contract: {kind: json_schema, schema_ref: 'routes.editor_agent_routes:PLAN_SCHEMA'}
---
### Plan an edit

* Convert the user's request into at most six ordered steps. Use selection operations before targeted edits when possible.
* Judge the current result from the screenshot when supplied.

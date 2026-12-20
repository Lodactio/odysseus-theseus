---
id: editor.agent
version: 1
kind: domain_rule
role: system
cache_tier: static
trust_boundary: trusted
inputs: []
untrusted_inputs: []
output_contract: {kind: json_schema, schema_ref: 'routes.editor_agent_routes:PLAN_SCHEMA'}
---
### Drive the open editor

* Plan the minimum ordered steps needed to perform the requested edit on the open document.

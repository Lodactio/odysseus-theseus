---
id: editor.check
version: 1
kind: domain_rule
role: system
cache_tier: static
trust_boundary: trusted
inputs: []
untrusted_inputs: []
output_contract: {kind: json_schema, schema_ref: 'routes.editor_agent_routes:PLAN_SCHEMA'}
---
### Check the current result

* Compare the current screenshot and state with the user's request.
  * If satisfied, set done to true and return empty steps with a reply.
  * Otherwise set done to false and propose at most four corrective steps. Never repeat completed steps.

```json
{"done": true, "reply": "The edit is complete.", "steps": []}
```

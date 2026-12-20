---
id: editor.check
version: 2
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
  * Otherwise set done to false. The client reverts the attempt before retrying. Return a complete replacement plan of at most four steps from the original image.
  * When two images are supplied, compare the original first against the current result second. Check for clipped highlights, oversaturation and reversed brightness changes.
  * For face brightening use the supplied luminance readings when available. Aim for a visible increase of about eight levels without clipping.

```json
{"done": true, "reply": "The edit is complete.", "steps": []}
```

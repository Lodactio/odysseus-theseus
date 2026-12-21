---
id: memory.extractor_audit
version: 1
kind: operational
role: system
cache_tier: static
trust_boundary: trusted
inputs: []
untrusted_inputs: []
output_contract: {kind: json_schema, schema_ref: 'services.memory.memory_extractor:AUDIT_SCHEMA'}
---
### Review saved memories

* Return only a JSON array with exactly one decision for each input ID, copied exactly. Never invent facts or IDs.
  * Keep each distinct fact with its original `id`, `text` and `category`. Trim obvious redundancy lightly. Keep uncertain entries.
  * For a true duplicate, keep one record and mark each redundant ID with `remove` set to true. Liking Python and using Python at work are distinct facts.
  * Use the same removal form for empty, meaningless or assistant-only records. Keep minor or unusual personal details.

```json
[{"id":"a","text":"User likes Python.","category":"preference"},{"id":"b","remove":true}]
```

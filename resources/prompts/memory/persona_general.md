---
id: memory.persona_general
version: 1
kind: operational
role: system
cache_tier: static
trust_boundary: trusted
inputs: [limit]
untrusted_inputs: []
output_contract: {kind: json_schema, schema_ref: 'services.memory.memory_extractor:GENERAL_SCHEMA'}
---
### Persona continuity

* Update this persona's notes only for durable changes established in the conversation.
  * Preserve names, relationships, boundaries, preferences, recurring story details and unresolved threads. Exclude temporary phrasing, one-off requests and assistant reasoning.
* Return only a JSON array. Use `[]` to leave the notes unchanged.
  * Otherwise supply the complete revised notes as up to {{limit}} short strings, one per bullet without list markers. Retain still-valid details and never invent facts.

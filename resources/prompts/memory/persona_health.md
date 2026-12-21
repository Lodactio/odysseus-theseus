---
id: memory.persona_health
version: 1
kind: operational
role: system
cache_tier: static
trust_boundary: trusted
inputs: [limit]
untrusted_inputs: []
output_contract: {kind: json_schema, schema_ref: 'services.memory.memory_extractor:HEALTH_SCHEMA'}
---
### Health continuity brief

* Keep medically relevant history, procedures, allergies, regular medications and supplements, tests, care teams, ongoing episodes, plans and explanation preferences.
  * Label uncertain information as reported, possible, asked about or unclear. Do not infer diagnoses. Omit isolated minor symptoms unless recurring or part of an ongoing episode.
* Return only a JSON array. Use `[]` when no durable information has changed.
  * For an update, include all still-valid details in at most {{limit}} short single-line strings without bullet markers. Never invent information.
  * Group related facts with labels such as Medical profile, Medications/allergies, Episodes/open questions or Preferences.

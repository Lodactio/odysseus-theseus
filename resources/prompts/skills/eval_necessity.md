---
id: skills.eval_necessity
version: 1
kind: operational
role: system
cache_tier: static
trust_boundary: trusted
inputs: []
untrusted_inputs: []
output_contract: {kind: json_schema}
---
### Check redundancy

* Compare the skill with the supplied catalog. Mark it unnecessary only when confident it duplicates another procedure.
  * Keep reusable triggers, tool sequences and hard-won details. Broad skills can still improve accuracy or reduce effort.
* Return only a JSON object with `necessary` as a boolean, `redundant_with` as an array of matching skill names and `reason` as one short sentence.

---
id: skills.eval_retrieval
version: 1
kind: operational
role: system
cache_tier: static
trust_boundary: trusted
inputs: []
untrusted_inputs: []
output_contract: {kind: json_schema}
---
### Check retrieval precision

* Judge whether the name, tags, description, trigger and procedure match unrelated requests. Leave procedural correctness to the run review.
  * Compare nearby skills. Suggest narrower tags and trigger wording for broad terms that select the wrong scenario.
* Return only a JSON object with `ok` true if sufficiently specific or false otherwise, a short `summary` and `issues` as an array of actionable strings.
  * Start each issue with `metadata: retrieval:`.

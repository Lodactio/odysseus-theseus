---
id: skills.catalog_matched
version: 1
kind: domain_rule
role: template
cache_tier: static
trust_boundary: trusted
inputs: []
untrusted_inputs: []
output_contract: {kind: prose}
---
### Relevant skills for this request

* Apply a supplied procedure directly when its prerequisites and steps fit this environment. Check its pitfalls and verification steps.
  * Fetch a referenced sub-file only when the procedure requires it. Do not call `manage_skills` to re-read the supplied procedure.
  * Answer the request without quoting the skill text or announcing its use.

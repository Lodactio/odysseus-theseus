---
id: skills.eval_catalog
version: 1
kind: context_wrapper
role: user_context
cache_tier: execution
trust_boundary: untrusted_wrapper
inputs: []
untrusted_inputs: [skill, catalog]
output_contract: {kind: prose}
---
### Skill under review

{{skill}}

***

### Other visible skills

{{catalog}}

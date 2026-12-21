---
id: skills.eval_feedback
version: 1
kind: context_wrapper
role: user_context
cache_tier: execution
trust_boundary: untrusted_wrapper
inputs: []
untrusted_inputs: [skill, summary, issues, transcript]
output_contract: {kind: prose}
---
### Current skill

{{skill}}

***

### Review and issues

{{summary}}

{{issues}}

***

### Test transcript

{{transcript}}

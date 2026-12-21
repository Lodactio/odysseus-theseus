---
id: teacher.trace
version: 1
kind: context_wrapper
role: user_context
cache_tier: execution
trust_boundary: untrusted_wrapper
inputs: []
untrusted_inputs: [turn_record]
output_contract: {kind: prose}
---
### Captured turn

{{turn_record}}

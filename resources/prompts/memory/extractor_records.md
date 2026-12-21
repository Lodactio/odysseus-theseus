---
id: memory.extractor_records
version: 1
kind: context_wrapper
role: user_context
cache_tier: turn
trust_boundary: untrusted_wrapper
inputs: []
untrusted_inputs: [records]
output_contract: {kind: prose}
---
### Saved memory records

{{records}}

---
id: memory.extractor_transcript
version: 1
kind: context_wrapper
role: user_context
cache_tier: turn
trust_boundary: untrusted_wrapper
inputs: []
untrusted_inputs: [transcript]
output_contract: {kind: prose}
---
### Conversation to analyze

{{transcript}}

---
id: memory.persona_source
version: 1
kind: context_wrapper
role: user_context
cache_tier: turn
trust_boundary: untrusted_wrapper
inputs: []
untrusted_inputs: [persona, notes, transcript]
output_contract: {kind: prose}
---
### Persona and existing notes

{{persona}}

{{notes}}

***

### Recent transcript

{{transcript}}

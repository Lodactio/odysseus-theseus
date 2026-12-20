---
id: email.contacts
version: 1
kind: context_wrapper
role: user_context
cache_tier: turn
trust_boundary: untrusted_wrapper
inputs: []
untrusted_inputs: [email_context]
output_contract: {kind: prose}
---
### Retrieved email and contact context

{{email_context}}

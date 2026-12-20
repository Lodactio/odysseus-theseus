---
id: email.source
version: 1
kind: context_wrapper
role: user_context
cache_tier: turn
trust_boundary: untrusted_wrapper
inputs: []
untrusted_inputs: [email_message]
output_contract: {kind: prose}
---
### Email source

{{email_message}}

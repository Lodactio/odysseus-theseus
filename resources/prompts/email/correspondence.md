---
id: email.correspondence
version: 1
kind: context_wrapper
role: user_context
cache_tier: turn
trust_boundary: untrusted_wrapper
inputs: []
untrusted_inputs: [email_thread_reference]
output_contract: {kind: prose}
---
### Referenced sender correspondence and attachments

{{email_thread_reference}}

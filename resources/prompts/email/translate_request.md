---
id: email.translate_request
version: 1
kind: context_wrapper
role: user_context
cache_tier: turn
trust_boundary: trusted
inputs: [mode, target_language]
untrusted_inputs: []
output_contract: {kind: prose}
---
### Translation request

* Translate the email above.
  * AUTO mode: {{mode}}
  * Target language: {{target_language}}

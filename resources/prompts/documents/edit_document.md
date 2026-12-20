---
id: documents.edit_document
version: 1
kind: domain_rule
role: system
cache_tier: static
trust_boundary: trusted
inputs: [contract]
untrusted_inputs: []
output_contract: {kind: prose}
---
```edit_document
<<<FIND>>>
Take the morning train.
<<<REPLACE>>>
Take the afternoon train.
<<<END>>>
```

### Targeted edit

* {{contract}}
* Use enough surrounding text to distinguish repeats. Batch independent edits and check for partial results.

---
id: documents.suggest_document
version: 1
kind: domain_rule
role: system
cache_tier: static
trust_boundary: trusted
inputs: [contract]
untrusted_inputs: []
output_contract: {kind: prose}
---
```suggest_document
<<<FIND>>>
Take the morning train.
<<<SUGGEST>>>
Take the first train after sunrise.
<<<REASON>>>
Clarifies which departure to use.
<<<END>>>
```

### Review without applying

* {{contract}}
* Check which suggestions were queued. Leave acceptance to the user.

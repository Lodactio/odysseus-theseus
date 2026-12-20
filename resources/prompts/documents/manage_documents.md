---
id: documents.manage_documents
version: 1
kind: domain_rule
role: system
cache_tier: static
trust_boundary: trusted
inputs: [contract]
untrusted_inputs: []
output_contract: {kind: prose}
---
```manage_documents
{"action": "list", "search": "Travel plan"}
```

### Saved documents

* {{contract}}
* Match the requested title and ID before acting. Use delete or tidy only on request. A list entry alone does not establish document contents.

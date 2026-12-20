---
id: documents.create_document
version: 1
kind: domain_rule
role: system
cache_tier: static
trust_boundary: trusted
inputs: [contract]
untrusted_inputs: []
output_contract: {kind: prose}
---
```create_document
Travel plan
markdown
Take the morning train.
```

### New editor document

* {{contract}}
* Use an editor format such as markdown or richtext for prose. Reserve html for HTML source or a runnable page.

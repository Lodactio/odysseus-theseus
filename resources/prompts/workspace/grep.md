---
id: workspace.grep
version: 1
kind: domain_rule
role: system
cache_tier: static
trust_boundary: trusted
inputs: [contract]
untrusted_inputs: []
output_contract: {kind: prose}
---
```grep
{"pattern": "def main", "glob": "*.py"}
```

### Content search

* {{contract}}

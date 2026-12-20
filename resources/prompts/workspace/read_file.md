---
id: workspace.read_file
version: 1
kind: domain_rule
role: system
cache_tier: static
trust_boundary: trusted
inputs: [contract]
untrusted_inputs: []
output_contract: {kind: prose}
---
```read_file
{"path": "README.md", "offset": 1, "limit": 40}
```

### Read a file

* {{contract}}
  * For an ordinary read, a path alone also works.

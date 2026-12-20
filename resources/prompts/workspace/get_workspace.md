---
id: workspace.get_workspace
version: 1
kind: domain_rule
role: system
cache_tier: static
trust_boundary: trusted
inputs: [contract]
untrusted_inputs: []
output_contract: {kind: prose}
---
```get_workspace
{}
```

### Workspace status

* {{contract}}
  * Use relative paths inside the active folder. A shell working directory does not confine shell access.

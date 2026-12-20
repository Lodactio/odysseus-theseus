---
id: runtime.host_shell
version: 1
kind: domain_rule
role: system
cache_tier: static
trust_boundary: trusted
inputs: [contract]
untrusted_inputs: []
output_contract: {kind: prose}
---
```host_shell
{"command": "git status --short"}
```

### Host commands

* {{contract}}
* Check the target before acting. A running job is unfinished. Wait for completion and check the exit code before claiming success.

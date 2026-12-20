---
id: runtime.manage_bg_jobs
version: 1
kind: domain_rule
role: system
cache_tier: static
trust_boundary: trusted
inputs: [contract]
untrusted_inputs: []
output_contract: {kind: prose}
---
```manage_bg_jobs
{"action": "list"}
```

### Backend jobs

* {{contract}}
* Confirm the job ID and command before stopping it. Host bridge jobs and research tasks use separate controls.

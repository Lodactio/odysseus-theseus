---
id: tasks.todowrite
version: 1
kind: domain_rule
role: system
cache_tier: static
trust_boundary: trusted
inputs: [contract]
untrusted_inputs: []
output_contract: {kind: prose}
---
```todowrite
{"todos": [{"content": "Inspect code", "status": "in_progress", "priority": "high"}, {"content": "Run tests", "status": "pending", "priority": "medium"}]}
```

### Coding checklist

* {{contract}}
  * For multi-step work, resend every item when updating progress. Mark completed steps `completed` and leave future steps `pending`.

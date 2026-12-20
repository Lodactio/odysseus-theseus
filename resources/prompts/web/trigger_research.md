---
id: web.trigger_research
version: 1
kind: domain_rule
role: system
cache_tier: static
trust_boundary: trusted
inputs: [contract]
untrusted_inputs: []
output_contract: {kind: prose}
---
```trigger_research
{"topic": "Compare regional rail timetables", "category": "comparison"}
```

### Start research

* {{contract}}
* Use the requested scope to choose max_rounds. Do not start another job to read an existing report.

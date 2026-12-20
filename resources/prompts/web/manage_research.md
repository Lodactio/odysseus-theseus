---
id: web.manage_research
version: 1
kind: domain_rule
role: system
cache_tier: static
trust_boundary: trusted
inputs: [contract]
untrusted_inputs: []
output_contract: {kind: prose}
---
```manage_research
{"action": "list"}
```

### Saved research

* {{contract}}
* For “that report”, use `action: list` and match the topic and completion time. Ask if ambiguous. Pass the raw id without the #research- link prefix.
* Read existing reports here. Avoid `web_fetch` or `app_api` on `/api/research/report/` and avoid starting a fresh search.

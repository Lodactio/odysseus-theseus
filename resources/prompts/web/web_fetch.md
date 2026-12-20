---
id: web.web_fetch
version: 1
kind: domain_rule
role: system
cache_tier: static
trust_boundary: trusted
inputs: [contract]
untrusted_inputs: []
output_contract: {kind: prose}
---
```web_fetch
{"urls": ["https://example.org/a", "https://example.org/b"], "query": "opening date, timetable"}
```

### Read known pages

* {{contract}}
* A bare domain defaults to HTTPS. Check each page for errors or truncation. A larger download budget still has a limit.

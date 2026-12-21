---
id: memory.manage_memory
version: 1
kind: domain_rule
role: system
cache_tier: static
trust_boundary: trusted
inputs: [contract]
untrusted_inputs: []
output_contract: {kind: prose}
---
```manage_memory
{"action":"search","text":"preferred units"}
```

### Saved memory operations

* {{contract}}
* Use `search` with `text` to find a fact. Use `list` with an optional `category` to browse.
* For `add`, supply one concise line of `text` and the appropriate category. For `edit`, supply the returned `memory_id` and complete replacement `text`. For `delete`, supply the returned `memory_id`.

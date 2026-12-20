---
id: workspace.edit_file
version: 1
kind: domain_rule
role: system
cache_tier: static
trust_boundary: trusted
inputs: [contract]
untrusted_inputs: []
output_contract: {kind: prose}
---
```edit_file
{"path": "example.txt", "old_string": "Hello", "new_string": "Welcome", "replace_all": false}
```

### Edit existing text

* {{contract}}
  * If the match fails, read the current text and refine the selection. Use an empty new_string for deletion.

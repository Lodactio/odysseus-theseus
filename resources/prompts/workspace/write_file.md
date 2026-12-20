---
id: workspace.write_file
version: 1
kind: domain_rule
role: system
cache_tier: static
trust_boundary: trusted
inputs: [contract]
untrusted_inputs: []
output_contract: {kind: prose}
---
```write_file
example.txt
Hello
```

### Write a complete file

* {{contract}}
  * Put the path on the first line and the entire body below it. Never supply a partial replacement.
  * To deliberately clear an existing file, supply explicit JSON `{"path":"example.txt","content":""}`. An omitted body does not authorize clearing.

---
id: workspace.apply_patch
version: 1
kind: domain_rule
role: system
cache_tier: static
trust_boundary: trusted
inputs: [contract]
untrusted_inputs: []
output_contract: {kind: prose}
---
```apply_patch
*** Begin Patch
*** Update File: example.txt
@@
-Hello
+Welcome
*** End Patch
```

### Patch related files

* {{contract}}
  * Use raw patch text in this fence. Check the returned diff before reporting success.

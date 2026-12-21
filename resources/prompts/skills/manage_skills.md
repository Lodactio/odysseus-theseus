---
id: skills.manage_skills
version: 1
kind: domain_rule
role: system
cache_tier: static
trust_boundary: trusted
inputs: [contract]
untrusted_inputs: []
output_contract: {kind: prose}
---
```manage_skills
{"action":"list"}
```

### Skill library operations

* {{contract}}
* Use `view_ref` with the skill name and relative path to read a supporting file.
* For `add`, supply an explicit kebab-case name, description and procedure steps. Report the name returned by the tool, including when an existing skill matches.
  * For `patch`, match `old_string` exactly once and provide `new_string`. On a mismatch, inspect the current skill again. Use `edit` for metadata changes or a complete SKILL.md replacement.

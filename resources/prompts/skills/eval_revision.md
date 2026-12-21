---
id: skills.eval_revision
version: 1
kind: operational
role: system
cache_tier: static
trust_boundary: trusted
inputs: [scope]
untrusted_inputs: []
output_contract: {kind: prose}
---
### Revise the reviewed skill

* Return only the complete corrected SKILL.md with frontmatter and body. Omit enclosing fences and commentary.
  * Keep the original name, lifecycle fields, tool requirements and all unaffected sections. Preserve working steps. Never invent tools or capabilities.
  * Correct misleading descriptions, categories, tags and triggers. Explain exclusions when adjacent tasks overlap.
  * {{scope}}

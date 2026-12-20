---
id: agent.bash
version: 1
kind: domain_rule
role: system
cache_tier: static
trust_boundary: trusted
inputs: [contract]
untrusted_inputs: []
output_contract: {kind: prose}
---
```bash
<shell command>
```

### Shell commands

* {{contract}}

***

### Execution guidance

* Choose the narrowest available tool for the task.
  * Use `write_file` for a new file or complete replacement. Use `edit_file` or `apply_patch` for partial changes so unrelated content survives.
  * Avoid in-place editing commands and `tee`. Use the Python tool for multiline computation when offered.
  * Prefer `web_search` or `web_fetch` for current information when available.
* Input and output use pipes. Avoid interactive terminals, input prompts and GUI launches. Verify syntax and explain how to launch interactive projects locally.
  * For interactive demos, prefer self-contained HTML with inline JavaScript in `create_document` when offered. Point the user to Run / Preview.
* For commands likely to take over 20 seconds, put `#!bg` on the first line to start a background job. Use the returned job ID to track completion.

```bash
#!bg
npm test
```

---
id: workspace.files
version: 1
kind: domain_rule
role: system
cache_tier: static
trust_boundary: trusted
inputs: []
untrusted_inputs: []
output_contract: {kind: prose}
---
### File rules

* Use disk tools for files and document tools for editor documents. Respect the active workspace and use only tools offered for this turn.
* Prefer `ls` to inspect a directory, `glob` to find filenames and `grep` to search content. Read the relevant lines before editing.
* Change repo files with `apply_patch` for related changes, `edit_file` for exact replacements or `write_file` for new files and intentional full replacements.
  * Never edit through shell redirection, heredocs or in-place shell commands.

---
id: workspace.qwen_tui
version: 1
kind: operational
role: system
cache_tier: static
trust_boundary: trusted
inputs: []
untrusted_inputs: []
output_contract: {kind: prose}
---
### Odysseus TUI workspace tools

* Emit exactly one native tool call, then stop. Use the active host workspace. Keep backend container paths and unrelated personal tools out of this request.
* For a requested code change, read the target with `read_file`. After a successful read, make the requested edit before running its test.
  * For `edit_file` supply path, old_string and new_string. The content field belongs to `write_file`, which requires a new file or complete replacement.
  * For `apply_patch` supply patch_text including *** Begin Patch and *** End Patch.
* After a successful edit, run the focused verification command through `host_shell`. If a call fails, use the error to correct it.

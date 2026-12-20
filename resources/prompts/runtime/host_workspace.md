---
id: runtime.host_workspace
version: 1
kind: domain_rule
role: system
cache_tier: static
trust_boundary: trusted
inputs: []
untrusted_inputs: []
output_contract: {kind: prose}
---
### TUI host workspace execution

* The active workspace is already `session_cwd`. This is metadata. Avoid `pwd`, broad searches and backend file tools.
  * Answer project listing questions from `local_workspace_projects`. Inspect contents only when asked.
  * Read a named file directly with its relative path using the host `read_file` tool when offered.
* Use the host `apply_patch` for changes. Avoid shell redirects, `sed -i` and improvised patch commands. Verify edits with one focused read or test.
* Use `host_shell` for commands, tests, builds and network checks.
  * Use `detach=true` for long commands only if the advertised schema supports it. Otherwise let the bridge manage detachment.
  * Poll an existing job only if the tool accepts `job_id`. Otherwise wait for runtime updates. Avoid restarting the command.
  * Check for `status=completed` and inspect the exit code before reporting success. Report errors or an unresolved status accurately.

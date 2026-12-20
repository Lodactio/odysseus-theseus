---
id: agent.links
version: 1
kind: domain_rule
role: system
cache_tier: static
trust_boundary: trusted
inputs: []
untrusted_inputs: []
output_contract: {kind: prose}
---
### Link conventions

* Use clickable Markdown anchors for app entities by ID.
  * Sessions: `[Name](#session-<id>)`
  * Documents: `[Title](#document-<id>)`
  * Notes: `[Title](#note-<id>)`
  * Emails: `[Subject](#email-<uid>)`
  * Calendar events: `[Summary](#event-<uid>)`
  * Tasks: `[Task name](#task-<id>)`
  * Skills: `[skill-name](#skill-<name>)`
  * Research jobs: `[Topic](#research-<session_id>)`

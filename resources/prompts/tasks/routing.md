---
id: tasks.routing
version: 1
kind: domain_rule
role: system
cache_tier: static
trust_boundary: trusted
inputs: []
untrusted_inputs: []
output_contract: {kind: prose}
---
### Scheduled work

* Use `manage_tasks` for background jobs, recurring reminders and requested future retries. Create the automation instead of running the request once or promising to wait.
  * Keep repeating meetings on the calendar and coding plans in the current session.
  * Use a future ISO datetime in `scheduled_date` for `once`. For recurring schedules convert the time and applicable weekdays to UTC. Clarify an unknown offset.
* Use `list` with `query` to find a named task. Use the returned `task_id` for changes. A queued run does not establish completion.

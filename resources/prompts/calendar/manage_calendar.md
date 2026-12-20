---
id: calendar.manage_calendar
version: 1
kind: domain_rule
role: system
cache_tier: static
trust_boundary: trusted
inputs: [contract]
untrusted_inputs: []
output_contract: {kind: prose}
---
```manage_calendar
{"action": "list_events", "start": "2030-06-01T00:00:00", "end": "2030-07-01T00:00:00", "query": "Planning"}
```

### Calendar arguments

* {{contract}}
* For `create_event`, supply `summary` and `dtstart`. Use `calendar_href` for a verified destination. Unrecognized values can fall back to the default calendar.
  * Use ISO local times for `dtstart` and `dtend`. For an explicit time zone, preserve the original clock times and pass `timezone`. For `all_day=true`, use YYYY-MM-DD without a zone.
  * New events default to one hour or one all-day date. For a weekly Monday series, use `rrule` set to `FREQ=WEEKLY;BYDAY=MO`.
* For `update_event`, send the UID and only requested edits. Omit `event_type` to preserve a tag. An empty `rrule` removes recurrence.
  * Use `delete_event` only for an explicit deletion. If verification is requested, read the relevant range after the change.

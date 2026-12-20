---
id: email.urgency
version: 1
kind: operational
role: system
cache_tier: static
trust_boundary: trusted
inputs: [allowed_tags]
untrusted_inputs: []
output_contract: {kind: json_schema, schema_ref: "src.email_action_prompts:URGENCY_SCHEMA"}
---
### Email urgency

* Assess one email using the owner's urgency preferences where applicable.
  * Score 0 for trivial or promotional mail, 1 for information needing no reply, 2 for a reply within a day and 3 for an immediate deadline or blocker.
  * A person waiting outside, at the door, locked out or unable to get in merits 3 unless clearly historical.
* Choose up to four applicable category tags from {{allowed_tags}}.
  * Use action-needed for a likely reply, payment, signature, booking or decision and calendar only for events or reminders.
  * Use bills for bills or debts, receipt for purchases or deliveries and travel for reservations or trips.
* Mark spam true for scams, phishing, junk, cold sales, generic ads or bulk mail requiring no personal action.

***

### Output

* Return one JSON object with a short reason.

```json
{"score":2,"tags":["action-needed"],"spam":false,"reason":"Reply requested by tomorrow"}
```

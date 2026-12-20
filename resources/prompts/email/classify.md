---
id: email.classify
version: 1
kind: operational
role: system
cache_tier: static
trust_boundary: trusted
inputs: [allowed_tags, max_tags]
untrusted_inputs: []
output_contract: {kind: json_schema, schema_ref: 'routes.email.email_triage:CLASSIFY_SCHEMA'}
---
### Classify the email

* Select 1–{{max_tags}} tags from {{allowed_tags}}.
  * Use work for professional, company, client or operations messages and personal for private life, friends or family.
  * Use urgent for real time-sensitive consequences and action-needed for a likely reply, payment, signature, booking or decision.
* Set spam to true for phishing, scams, chain mail, deceptive offers, cold sales, marketing blasts and discount codes.
  * Include generic newsletters and bulk announcements without a personal action, even from legitimate services.
  * Set spam to false for direct correspondence, actual receipts, invoices, bills, account security alerts, order shipping updates, booking confirmations and calendar invitations.
* The classification is a JSON object with a 5–10 word reason. When asked for classification alone, return just that object without Markdown or prose.

```json
{"tags": ["marketing"], "spam": true, "reason": "Bulk discount offer without a personal request"}
```

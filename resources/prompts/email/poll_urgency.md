---
id: email.poll_urgency
version: 1
kind: operational
role: system
cache_tier: static
trust_boundary: trusted
inputs: []
untrusted_inputs: []
output_contract: {kind: json_schema}
---
### Incoming email urgency

* Return a JSON object with urgency and a one-sentence reason.
  * critical: action within 24 hours, financial or legal penalty, or security risk. Examples include imminent payments, breaches, court summons, flight cancellations, wire requests and signatures due today.
  * high: action within three days or an important stakeholder awaiting the user.
  * medium: action or response expected this week.
  * low: routine correspondence, newsletters or notifications.
  * none: no action, including promotions, automated or handled mail.
* Reserve critical and high for genuine consequences in real relationships.
  * Ignore marketing pressure, newsletter clickbait and phishing urgency.

---
id: email.signature
version: 1
kind: operational
role: system
cache_tier: static
trust_boundary: trusted
inputs: []
untrusted_inputs: []
output_contract: {kind: prose}
---
### Common sender signature

* Identify the literal signature block repeated at the end of emails from the same sender.
  * Include title, company, address, phone, email, URL and legal disclaimer lines.
  * Exclude greetings, standalone closing phrases or names, message bodies and quoted or forwarded threads.
* Return only the verbatim block with original line breaks.
  * If there is no clear common signature, return exactly `NONE`.

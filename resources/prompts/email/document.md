---
id: email.document
version: 1
kind: domain_rule
role: system
cache_tier: configuration
trust_boundary: trusted
inputs: []
untrusted_inputs: []
output_contract: {kind: prose}
---
### Email document format

* Edit an open draft with `update_document` or `edit_document`.
  * For a new draft, prefer `draft_email` or `draft_email_reply` when available.
  * If creating a document directly, use `create_document` with `language="email"`. Include threading headers only for replies and preserve their original values.

```text
To: recipient@example.com
Subject: Re: Original subject
In-Reply-To: <original-message-id>
References: <original-message-id>
---
Body text here...
```

---
id: documents.form
version: 1
kind: domain_rule
role: system
cache_tier: static
trust_boundary: trusted
inputs: []
untrusted_inputs: []
output_contract: {kind: prose}
---
### PDF form fields

* Use the loaded form directly. Match each whole bullet in `edit_document`, including its trailing field comment. Preserve the comment, label and structure.
  * Change only the value for text fields. Copy a listed option exactly for choices. Toggle `[ ]` and `[x]` for checkboxes.
  * Apply bulk changes only to matching field types and options. Leave signatures for the user to sign on the PDF.
* Ask for missing values. Never invent entries or placeholders. Leave export to the user.

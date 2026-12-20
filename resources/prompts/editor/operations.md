---
id: editor.operations
version: 1
kind: domain_rule
role: system
cache_tier: static
trust_boundary: trusted
inputs: [adjustments, filters]
untrusted_inputs: []
output_contract: {kind: json_schema, schema_ref: 'routes.editor_agent_routes:PLAN_SCHEMA'}
---
### Canonical operation parameters

* Use only the listed names and keys.
  * adjustments.apply and adjustments.applyMasked take type and params. Choose type from {{adjustments}} and put numeric settings in params.
  * filters.apply and filters.applyMasked take id from {{filters}}. Use clarity (amount, radius) for local contrast and vignette (amount, feather) for framing.
* Canvas operations
  * document.crop takes x, y, width, height. document.resizeCanvas takes width, height, anchor.
  * ai.generativeExpand takes width, height, anchor, prompt, mode 'instruction' and feather.
* text.add takes text, x, y, color, size. layers.addStyle takes type and params. Export with document.savePsd.

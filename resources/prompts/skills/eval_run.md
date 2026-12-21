---
id: skills.eval_run
version: 1
kind: context_wrapper
role: user_context
cache_tier: execution
trust_boundary: untrusted_wrapper
inputs: []
untrusted_inputs: [skill, task, stats, transcript, baseline_stats, baseline]
output_contract: {kind: prose}
---
### Procedure and task

{{skill}}

{{task}}

***

### Skill run

{{stats}}

{{transcript}}

***

### Baseline without the skill

{{baseline_stats}}

{{baseline}}

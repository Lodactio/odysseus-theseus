# C1 follow-up: local synthetic comparison

Status: exploratory evidence for #291 C10, not acceptance of the campaign.

`python scripts/evaluate_c1_followup.py` reads the sanitized provider payload at
`90ef6816906f4e6e13e83d424c9139071fa2ed65` and the candidate C1 fixture, adds the
same genuine two-message synthetic history to each, and sends both to the local
OpenAI-compatible Gemma endpoint. The history says the amber classifier broke;
the final authored question asks which classifier broke. Temperature 0, seed 42
and a 512-token limit were requested. The script prints a simple stopped-response
keyword observation, never the model's potentially private reasoning.

On 2026-12-28, KoboldCpp `koboldcpp/gemma-4-26B-A4B-APEX-I-Compact` produced:

| Case | Roles (including inserted synthetic test history) | U+2063 | Finish | Input / output tokens | Time |
| --- | --- | --- | --- | --- | --- |
| Baseline | 12 messages, including synthetic turns | yes | stop | 957 / 148 | 4.17 s |
| Candidate | system, user, assistant, user | no | stop | 1120 / 225 | 6.11 s |

Both stopped responses contained the expected keyword; this heuristic alone does
not prove a correct answer. A separate run using the same request parameters
reached the output limit in the baseline case, while the candidate returned the
correct short answer (957 / 512 tokens, 13.13 s versus 1120 / 225 tokens,
6.19 s). Despite the requested seed and temperature,
the endpoint produced different baseline results, so timing and success are not
stable estimates. The fixtures contain sanitized placeholders, not a captured
complete production conversation. Context lengths differ and this is not an
isolated benchmark of a single change. No conclusions about actual tool execution,
configuration fidelity, provider-wide compatibility, cache behavior, security, or
other models follow from this probe. The candidate fixture still retains the
historical policy text for C1 characterization; this is not an evaluation of
the later preset-policy change or a Gen 4 experiment.

## Additional runs at `caa7b1609da874750cd03fa9ca23d9e2c6c526e0`

The same command ran three times on 2026-12-28 (each invocation exited 0).
The baseline stopped and mentioned the expected keyword twice and reached the
output limit once; the candidate stopped and mentioned it in all three runs.
Baseline elapsed seconds were 12.92, 4.07 and 4.08 (median 4.08, range
4.07–12.92); candidate seconds were 6.15, 6.18 and 6.14 (median 6.15, range
6.14–6.18). Input counts were 957 and 1120 tokens respectively. These are three
observations of the same synthetic fixture, not a reliable latency benchmark.

An isolated running app was also exercised with two synthetic chat requests
against this local model. Both returned HTTP 200, and the second response
stream contained `amber`. This keyword check does not establish answer quality,
tool execution, or all provider paths. Reproduce with
`PYTHONPATH=/tmp/pydeps:$PWD /tmp/theseus-slice2-venv/bin/python scripts/evaluate_c1_chat_app.py`
or use the project's configured Python environment; no production user data was
used. The script prints the checked-out revision and whether the tree is dirty.

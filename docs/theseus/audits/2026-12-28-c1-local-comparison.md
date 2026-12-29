# C1 follow-up: local synthetic comparison

Status: exploratory evidence for #291 C10, not acceptance of the campaign.

`python scripts/evaluate_c1_followup.py` reads the sanitized provider payload at
`90ef6816906f4e6e13e83d424c9139071fa2ed65` and the candidate C1 fixture, adds the
same genuine two-message synthetic history to each, and sends both to the local
OpenAI-compatible Gemma endpoint. The history says the amber classifier broke;
the final authored question asks which classifier broke. Temperature 0, seed 42
and a 512-token limit were requested. The script prints a simple stopped-response
keyword observation, never the model's potentially private reasoning.

For a new comparison, run `python scripts/evaluate_c1_followup.py --strict-answer`
with an isolated model endpoint supplied through `--url` and the served model
through `--model`. This mode adds the same one-word instruction immediately
after each fixture's authored question. It reports `correct_choice` only when a
stopped reply selects amber with no other answer text. An answer that says
blue broke and mentions amber fails this check. The original mode is retained
to reproduce the historical measurements below. The strict format is a separate
closed-answer case and still does not measure tool use or general answer quality.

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

## C8 native schema surface probe

On 2026-12-28, with source at `65f6c40d271386e2f68ecbe1472a940adfa8b21b`
and an untracked copy of `scripts/evaluate_c8_tool_schema.py`, a local
KoboldCpp `koboldcpp/gemma-4-26B-A4B-APEX-I-Compact` endpoint was sent
synthetic document creation, skill viewing, and web search requests. The probe
compared the existing full and compact schema projections with temperature 0,
seed 42, and a 512-token output limit. It checks native tool-call selection,
selected argument values, and JSON Schema validity against the full schema;
it does not execute the tools. Each command exited 0 (successful HTTP and
parsing; exit status does not assert behavioral success).

With only the three relevant tools offered, all six calls selected the expected
tool and supplied matching, schema-valid arguments. Prompt token counts for
full were 1185, 1180 and 1182; compact counts were 556, 551 and 553. Elapsed
seconds were 1.73, 0.86 and 1.33 for full, versus 2.99, 1.89 and 1.82 for
compact. Command:

```sh
set -o pipefail; PYTHONPATH=/tmp/pydeps:$PWD /tmp/theseus-slice2-venv/bin/python scripts/evaluate_c8_tool_schema.py
```

With all 93 built-in tools offered, each of six requests selected the expected
tool. Full produced matching, schema-valid arguments in all three cases;
compact did so for skill and search, but document creation produced arguments
that both failed schema validation and did not match the expected fields.
Prompt token counts for full were 23746, 23741 and 23743; compact counts were
8481, 8476 and 8478. Elapsed seconds were 58.98, 1.95 and 1.59 for full,
versus 10.81, 2.42 and 1.43 for compact. Command:

```sh
set -o pipefail; PYTHONPATH=/tmp/pydeps:$PWD /tmp/theseus-slice2-venv/bin/python scripts/evaluate_c8_tool_schema.py --all-tools
```

The full and compact 93-tool schemas occupied 99017 and 32534 JSON bytes;
the repository estimator reported 29226 and 9611 schema tokens, respectively.
Removing descriptions and titles recursively from the full structures yielded
the compact structures in a separate structural comparison; this does not
establish model-facing semantic equivalence. The full inventory is not a
policy-filtered production toolbox. This is one run of each synthetic case,
not a controlled latency benchmark, execution-success test, answer-quality
evaluation, permission test, or evidence of general capability. In particular,
the compact document-creation result is a concrete negative observation and
precludes treating these surfaces as equivalent on this evidence.

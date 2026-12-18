# Molfar Vertep — provider resolution, request settings and defaults

2026-12-17 · [Research map](2026-12-17-vertep-patterns-for-theseus.md) · [Host cb177d6](https://github.com/MolfarWav/Molfar.Vertep/tree/cb177d65df5a4760213d84b676a162b982be6a6d/src)

Paths relative to `src/`. This is a static review of a client implementation. Values below are local choices. No live endpoints, credentials, pricing, provider quotas, cache lifetimes or account terms were tested or independently verified.

## P1–P5. Resolve the endpoint before choosing request syntax

| ID | Mechanism | Implication for Theseus |
| --- | --- | --- |
| P1 | Custom-provider credential resolution checks endpoint binding. Code-defined targets can accept unbound credentials. Dynamic discovery checks the stored binding again before using a key. See `providers/custom.ts:252–259,515–553`. | Apply the same credential resolver to catalog refresh and actual generation. Rebinding an endpoint should invalidate earlier observations. |
| P2 | Auto discovery sends GET to the base plus `/models` with optional query, supplied headers and bearer auth when present. Error text strips the query. Single-model local lists missing context may trigger a second request to `/props` after removing a trailing `/v1`. See `providers/custom.ts:554–593`. | The extra lookup accepts nested generation settings or a root `n_ctx`. A server-wide observation is ambiguous when multiple models are listed. |
| P3 | Custom conversion combines endpoint data with a matched catalog entry. Unknown context falls back to zero and output to 8,192. It can combine affirmative capability flags from either source. See `providers/custom.ts:428–483`. | Record conflict and confidence. A fallback output value should not become a measured capability. |
| P4 | A missing named model triggers a bounded catalog wait and recheck. A model already available avoids the wait. The selector accepts a qualified reference or bare ID and uses the first match. See `models.ts:803–812,1122–1153`. | Persist the qualified identity. Two providers can return the same model ID with different credentials and cost. |
| P5 | Custom OpenAI-completions endpoints outside the recognized OpenAI host use `max_tokens`, disable store and developer-role support, and tolerate missing finish reasons. Text completion has separate template selection. See `providers/custom.ts:443–470` and `models.ts:1246–1290`. | Track compatibility per endpoint and transport. A stream ending without a finish reason is weaker evidence than an explicit completion. |

Theseus already reads active context from llama.cpp slots and props (`src/model_context.py:540–562`) and tracks training context separately (`src/model_capability_readers/llamacpp.py:106–110`).
The useful addition is an identity check before attaching a server-wide result to a model. A local KoboldCpp fixture could return one model, two models and then a reloaded model under the same display ID.

## P6–P8. Same model, different jobs

[Block selection](https://github.com/MolfarWav/Molfar.Vertep/blob/cb177d65df5a4760213d84b676a162b982be6a6d/src/model-params.ts#L198-L214)
distinguishes the following request purposes.

| Caller | Selected block |
| --- | --- |
| Agent or agent summary | `molfar` |
| App call with reply key | `chat` |
| Other app call | Specific plugin block, with top-level fallback fields from `plugins` |
| Other source | `chat` |

**P6.** Selection is separate from precedence. `model-params.ts:258–303` gives defined model values priority unless `paramsSource` is request.
Zero and false-like numeric values survive presence checks. Individual parameters get a winning source. A plugin-specific nested `params` object replaces the general nested object at the block selection stage because the merge is shallow.

**P7.** `models.ts:1538–1563` derives the block from provider/model and source/key, removes incoming model headers and reintroduces configured headers from the applied block.
`model-params.ts:61–81` restricts plugin blocks to temperature, token limit, reasoning, thinking budget, service tier and extra parameters. Credential and transport headers have separate exclusions.

**P8.** A Theseus experiment should resolve one model as foreground reply, background extraction and summary. Record requested, selected, effective and transmitted values separately.
For a chat temperature of 0.8 and request temperature zero, ordinary model precedence yields 0.8 and request precedence yields zero. A provider compatibility rewrite after this step needs its own explanation. A model selector alone cannot reconstruct a request.

## P9–P11. Distinguish failure modes before retrying

- **P9.** When a reasoning model lacks an off setting the helper takes its first supported level. An explicit refusal of disabled reasoning can also trigger a retry with the lowest listed level, then a supported fallback or `low`. A learned floor is stored for a named request (`models.ts:457–480,1229–1243`). Revalidate after a provider or model revision.
- **P10.** [Output starvation](https://github.com/MolfarWav/Molfar.Vertep/blob/cb177d65df5a4760213d84b676a162b982be6a6d/src/models.ts#L486-L501) requires a positive requested cap, non-error result, no output callback, no tool trace, output at least 90% of cap and reasoning at least 50% of cap. It allows one larger attempt up to three times the original, bounded by a positive model maximum. The gate does not require an empty visible answer.
- **P11.** `models.ts:1467–1492` suppresses that retry on abort and combines both attempts' usage, including cache reads, writes and spend. A 2,000-token request reporting 1,850 output and 1,100 reasoning could become 6,000 on attempt two. There is no independent total-spend check in that helper. Theseus should apply remaining run budget and available window first.

## P12–P14. Cache measurement and recurring spend

**P12. Probe.** `cache-probe.ts:59–91` sends a nonce-bearing synthetic request twice with the same prompt. A third attempt is possible if the second reports prompt tokens and no cache read.
The verdict distinguishes an observed cache read, absent prompt accounting and a miss. It cannot establish a provider's lifetime guarantee.

**P13. Long retention.** `model-cache.ts:14–16,69–75` defines default, long and keepalive modes. Its long-mode allowlist checks API/host and, for OpenRouter, a model prefix. Treat that as a client compatibility list requiring review.

**P14. Replays.** `models.ts:1470–1472,1506–1536` associates an eligible reply with session and model. Keepalive excludes unknown pricing, local or text-completion connections, absent cache evidence, certain thinking requests, tools and schemas.
The closure holds the previous request, including user material, for further transmission. `cache-keepalive.ts:130–163` checks session identity before and after sending, stops on errors or misses and caps successful pings.
For Theseus, start with telemetry only. Automatic replay would need an explicit retention, consent, budget and cancellation policy. A 16-token output limit does not cap input cost.

## Reference values

| Value | Default or bound | Owner |
| --- | --- | --- |
| Discovery / local props timeouts | 15 s / 3 s | `providers/custom.ts:554–585` |
| Retry failed catalog / wait for missing model | 30 s minimum interval / 20 s wait | `models.ts:35–37,807,1129–1132` |
| Agent stream options when omitted | 5 retries, 30 s maximum retry delay | `agent/agent.ts:74,769–774` |
| Temperature / top-p / min-p | 0–2 / 0–1 / 0–1 | `model-params.ts:47–60` |
| Top-k / repetition penalty | Integer 0–100,000 / 0–3 | `model-params.ts:47–60` |
| Frequency / presence penalties | −2 to 2 each | `model-params.ts:47–60` |
| Seed / output / thinking budget | Signed 32-bit / 1–1,000,000 / 0–1,000,000 | `model-params.ts:47–60` |
| Probe / replay output | 16 tokens each | `cache-probe.ts:65–78`, `models.ts:1529–1534` |
| Replay interval / maximum / call timeout | 280 s / 8 pings / 60 s | `cache-keepalive.ts:14–15,130–163`, `models.ts:1530–1534` |

The sampler ranges are validation bounds, not initial values. Model-dependent limits should follow Theseus capability discovery and settings. Security policy belongs outside tunable sampling controls.
Useful upstream fixtures include `test/model-params.test.ts`, `test/model-list-retry.test.ts`, `test/custom-finish-reason.test.ts`, `test/cache-probe.test.ts` and `test/cache-keepalive.test.ts`.
Open checks include misleading usage records, duplicate bare IDs, template changes during a session and cancellation after the first billable attempt.

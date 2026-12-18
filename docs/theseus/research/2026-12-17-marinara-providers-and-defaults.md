# Marinara Engine • Providers, recovery and default values

2026-12-17 • [Marinara 2.5.3 source](https://github.com/Pasta-Devs/Marinara-Engine/tree/743be3a04298f1286cf2120dda72fd12ec5badc5/packages/server/src) • [Theseus mapping](2026-12-17-marinara-patterns-for-theseus.md). Paths start in `packages/server/src/services/` unless specified. These are client implementation choices observed in source. Live service behavior, quotas, costs and account eligibility were outside this review.

## P1. Resolve by capability before making a request

`llm/provider-registry.ts:70-165,178-182` rejects Decision connections for ordinary chat and agent output. It groups many compatible services behind one implementation while retaining separate paths for custom endpoints, subscriptions and native APIs. From outside in, the returned wrappers apply rate control, connection admission, shared GPU scheduling and connection defaults before the underlying provider. Consequently a delay between attempts can happen outside the scarce hardware turn.

The runtime context probe accepts local or explicitly local-treated custom and OpenAI connections. It normalizes the API root, probes in parallel, then selects the first valid result **in configured order**. An earlier slow endpoint can delay the result. The code accepts positive safe integers including strings of digits (`llm/local-context-limit.ts:13-39,42-79`).

| Preference | Probe | Candidate field |
| --- | --- | --- |
| 1 | `/props` | `default_generation_settings.n_ctx` |
| 2 | `/api/extra/true_max_context_length` | `value` |
| 3 | `/v1/model` | `parameters.max_seq_len` |
| 4 | `/v1/internal/model/info` | `model_info.truncation_length` or `settings.truncation_length` |

The second probe is especially interesting for KoboldCpp. Theseus already reads llama.cpp slot and props metadata (`src/model_context.py:546-564`). Preserve the slot-specific path. Test the second response shape against a local fixture where the model advertises a larger training window. Confirm the loaded model and endpoint identity before caching it. A local designation alone should never grant arbitrary network access.

## P2. Learn a refusal only after a successful correction

Follow the Chat Completions route in `llm/providers/openai.provider.ts:1152-1160,1260-1286` and the classifier in `llm/parameter-refusals.ts:16-36,54-81`.

1. Look up previously rejected fields. Preserve explicit custom parameters.
2. On HTTP 400 or 422, consider only recognized fields actually sent and named by a refusal. A numeric range complaint has a separate exclusion. For a joint temperature and top-p conflict the classifier picks top-p alone.
3. Remove eligible fields and retry. Each pass reduces the candidate set. A failed correction can reveal another field.
4. Persist the accumulated dropped fields only when a resend succeeds. The mapping also exposes generation-setting names to the settings panel.

The cache uses service and normalized model. Custom services include the base URL with trailing slashes removed. Entries share one timestamp per key, so a later refusal renews previous fields (`llm/parameter-refusals.ts:84-90,130-171`). A successful request without top-p proves a working combination. It does **not** prove that top-p fails by itself. Represent the evidence as a conditional conflict in Theseus. Also scope observations to endpoint, API mode and profile, with a reset path for server upgrades. Store reason codes without provider error bodies.

## P3. Retry and fallback solve different failures

The retry classifier prioritizes rate limiting. The transient branch handles selected connection errors and HTTP 502/503. It excludes 504 because upstream completion is ambiguous. Transient retries depend on the feature switch and output state. The two budgets are independent (`llm/rate-limit-aware-provider.ts:71-90,238-262,298-330`).

The streaming fallback wrapper tracks non-whitespace output both through callbacks and yielded chunks. An empty completion can switch connections. A failure after usable output, cancellation or an admission failure propagates. The wrapper explicitly closes an abandoned primary generator so a slot cannot remain held. It reports the active fallback model and rebuilds its options (`llm/connection-fallback-provider.ts:128-151,279-357`). Its advertised context takes the smaller available cap (187-207). That trades primary context space for a request that can survive a switch.

One user-visible attempt can involve two physical admissions. The fallback takes its own slot while the chain settles the original booking (`generation/connection-admission.ts:196-240`). For Theseus keep physical usage and any cost evidence per leg. A user-visible success must not erase the first provider's consumption. Preserve Theseus failure classification (`src/llm_failover.py:245-298`) and require a fresh decision before sending private context to a different trust domain.

## P4. Default catalogue

| Mechanism | Observed value or derivation | Source |
| --- | --- | --- |
| Local metadata | 3 s per probe, optional configured bearer credential | `llm/local-context-limit.ts:53-68` |
| Refusal memory | 30 days, 500 keys, oldest map entry evicted on insert at capacity | `llm/parameter-refusals.ts:84-90,139-170` |
| Rate limiting | 6 retries, 2 s exponential base, 60 s ceiling including Retry-After | `llm/rate-limit-aware-provider.ts:31-41,106-125` |
| Transient errors | 2 retries when enabled, 1 s exponential base with half-to-full jitter, 5 s ceiling | `llm/rate-limit-aware-provider.ts:31-41,119-133,238-262` |
| Output | Floor requested tokens to an integer, minimum 1 before applying known model and positive connection ceilings | `generation/output-token-limits.ts:3-27` |
| Thinking allowance | Low 1,024, medium 4,096, high 8,192, xhigh 12,288, max 16,384. Unknown falls back to 8,192. Cap at the greater of 1,024 and twice the visible budget rounded down. | `generation/output-token-limits.ts:30-46` |
| Background work | 30 s idle, 3 consecutive recorded failures trigger 6 hours of quarantine. Completion clears it. | `generation/connection-admission.ts:17-20,87-124` |
| Request safety margin | Greater of 500 and 2% of context rounded up | `llm/base-provider.ts:304-305,347-349` |

See [memory allowances](2026-12-17-marinara-context-and-memory.md) and [job and tool round limits](2026-12-17-marinara-orchestration-and-engineering.md). Derive model limits from verified capabilities. Expose workload-dependent budgets as settings. Keep correctness constraints such as cancellation and exact approval independent of performance preferences.

## P5. Verification plan

Use synthetic responses. Reject a range, a pair, an explicit override and two successive unsupported fields. Only the corrected success should leave evidence. Replace the final success with a transport failure and expect no new entry. Repeat on two endpoints serving the same model. Then test empty output, whitespace, one visible token, cancellation, and a consumer that stops iterating. Verify released slots and both physical and logical counts. The upstream classifier fixtures begin at `scripts/regressions/connections/parameter-refusals.regression.ts:33-50` from the source root. No requests or fixtures were run.

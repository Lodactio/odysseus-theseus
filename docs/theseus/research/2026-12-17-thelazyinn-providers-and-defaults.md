# The Lazy Inn — provider resolution and default values

2026-12-17 · [Source at 1714a906](https://github.com/thelazyinn/thelazyinn/tree/1714a906e8de536ae82fb5e5c42f2c7ccb3197f7) · [Theseus mapping and licensing](2026-12-17-thelazyinn-patterns-for-theseus.md)

Static review of the text-generation client. These are application policies at the pinned revision. No live API limits, prices, retention terms or service behavior were checked. Short paths start in `packages/core/src/`.

## P1–P5. From a character to a request

| ID | Resolution step | Evidence and implication |
| --- | --- | --- |
| P1 | Select a connection and model together | `engine/prompt.ts:124-144` tries speaker, story, then main model. A partial pair cannot select a model. Generation properties merge in the reverse order of specificity, starting with model settings and ending with speaker fields. Keep inference selection separate from which harness runs the turn. |
| P2 | Choose the wire protocol | `engine/ai.ts:52-89,392-407` maps twelve service templates to three stream adapters. Anthropic and Google have their own protocols. OpenRouter, DeepSeek and several others use OpenAI completions. Keyless local templates use localhost ports 11434 (Ollama), 1234 (LM Studio), 5001 (KoboldCpp) with a v1 path. A template is a starting configuration, not capability evidence. |
| P3 | Bind credentials to a destination | `engine/ai.ts:193-223,355-366` passes a placeholder to the SDK and delegates transport with a connection ID. Keyless requests strip the protocol's auth header. The platform helper checks saved origin before setting the actual header (`packages/platform/src/net.ts:86-104`). Header forms are Bearer authorization, x-api-key or x-goog-api-key. Check a changed base origin and keyless local service separately. |
| P4 | Discover available IDs | `engine/ai.ts:225-270` uses an Anthropic v1 models request with limit 1,000, Google models with pageSize 1,000 or a generic models request. OpenRouter first checks the key. Each read times out after 20 seconds. This method has no pagination loop. A missing entry does not establish that the provider removed the model. |
| P5 | Normalize and store | `engine/ai.ts:122-162,272-283` handles data/models arrays and id/name fields, strips the models prefix and filters listed generation methods. It normalizes price per token to price per million and falls back to input price for absent cache rates. Refresh deletes the connection's catalogue and inserts deduplicated rows in a batch, returning the pre-deduplication count. An unexpected successful JSON shape can produce an empty replacement. Validate response shape and completeness before retiring prior Theseus evidence. |

## P6–P8. What is actually known?

**P6.** `engine/ai.ts:286-351` looks up settings and discovery by connection and model. The bundled catalogue lookup uses hostname and model ID. An explicit context override wins over discovery, then catalogue. Price overrides require both input and output values. Discovery leads the catalogue for output limits, images and reasoning. Flags record whether price and window were known before fallback. Underlying cost fields can be zero even when price is unknown. Usage reporting checks price evidence at `engine/turns.ts:755-779`.

**P7.** The renderer permits images unless explicitly unsupported and blocks a real send with image parts for a known text-only model (`engine/prompt.ts:485-488`). Requested thinking is allowed unless explicitly unsupported. The stream wrapper can set reasoning on a model for such a request (`engine/ai.ts:355-381`). For non-OpenAI hosts using the completions adapter, compatibility defaults disable store and choose max_tokens, subject to catalogue overrides. Keep unknown, denied and observed support distinct in Theseus's `src/model_capabilities.py:391-433`.

**P8.** `engine/ai.ts:411-449` cleans HTTP errors and distinguishes rejected credentials, no credit, unknown model, transient throttling and generic failures. A 429 containing quota, credit or billing text is classified as exhausted credit. This heuristic can misclassify a temporary quota. Preserve the provider status and structured reason where available. The SDK receives two retries and a 10-second maximum retry delay, while a non-abort transport exception invokes a local stop callback (`engine/ai.ts:215-221,355-388`). The retry settings do not guarantee three actual requests.

## D1–D9. Defaults with their scope and units

| ID | Item | Value | Scope and source |
| --- | --- | --- | --- |
| D1 | Unknown model | 32,768-token guessed window. Missing output limit becomes the smaller of 4,096 and half the effective window, rounded down. | Code fallback, `engine/ai.ts:169,317-350`. Preserve Theseus's conservative unknown-window policy in `src/context_budget.py:28-58`. |
| D2 | Memory limit | Story override, then model override, then 200,000 tokens. Clamp to window. | Per-story/model with code fallback, `engine/turns.ts:193,224-232`. Includes output reserve. |
| D3 | Reply reserve | Explicit maximum or 8,192 tokens, 16,384 if thinking requested and permitted. Bound by model output and one quarter of memory. | Generation override and code policy, `engine/turns.ts:224-232`. Actual normal reply options impose a 256-token floor at line 1248. |
| D4 | Input estimate | Text at 1 token per 3.6 code units through U+2E7F and 0.9 tokens per unit above it. Add 4 per part and 1,500 per picture, then scale. | Approximation, `engine/prompt.ts:204-211,440-468`. This counts UTF-16 units, including surrogate pairs. |
| D5 | Calibration | Initial factor 1. Replace by old factor times reported input divided by estimate, clamped to 0.4–2.5. Requires reported count over 200, one usage record and no pictures. | Learned per connection/model, `engine/ai.ts:350`, `engine/turns.ts:1507,1558-1571`. Reported count adds input, cache reads and cache writes. |
| D6 | Preview | Near limit above 85% of usable input. Cost projection uses up to 800 output tokens. | Display estimate, `engine/turns.ts:1882-1898`. Separate from the 60% overflow target in [M8](2026-12-17-thelazyinn-context-and-memory.md). |
| D7 | Helper generation | 2,048 output tokens unless supplied. Temperature 0.3 except addon requests, where the helper leaves it unset. | Helper request, `engine/turns.ts:660-679`. Do not apply to main chat. |
| D8 | Live updates and partial saves | 50 ms send interval and 1,000 ms save threshold. | Streaming policy, `engine/turns.ts:195-196,1209-1224`. Elapsed time checks do not promise a write every second. |
| D9 | Tool rounds | Eight execution rounds. Loop indices can reach 9. Starting at index 8 further tools get an error asking for prose. | Turn loop, `engine/turns.ts:194,1261-1269,1310-1315`. A round can contain multiple calls. [Extension quotas](2026-12-17-thelazyinn-orchestration-and-engineering.md) are separate. |

## Two tests worth carrying forward

1. For a model with no metadata and no overrides, D1–D3 give a 4,096-token reserve and 28,672 input tokens. Asking for thinking still leaves that reserve capped at 4,096. In a separate case, set a 128-token explicit reply maximum. The normal request floor then exceeds the requested maximum. Theseus should honor explicit caps and reject impossible budgets before transport.
2. Replay equal-length Latin, CJK and tool-heavy turns against known token counts. D5 can absorb uncounted fixed request overhead into the model factor. Compare absolute error before and after, segment by request shape and reset on tokenizer changes. Avoid double-counting cache tokens where the provider already includes them in input.

Existing upstream tests for key changes, reasoning and image support are in `packages/core/tests/engine.test.ts:10-50,105-157,269-286`. These were inspected as source only.

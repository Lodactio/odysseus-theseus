# KoboldCpp patterns mapped to Odysseus-Theseus

- **Date:** 2026-12-19.
- **KoboldCpp source:** [LostRuins/koboldcpp](https://github.com/LostRuins/koboldcpp) at commit `bc74893ef2ea394273bdc0a43bb4368a85d13151` (v`1.126.2`, 2026-12-06), read-only static inspection.
- **Theseus base commit:** `2bfb90e` (`dev` branch).
- **Status:** research only. Proposals need an entry in [decisions/](../decisions/) before implementation.
- **Scope:** Synthesis of four parallel source audits covering KoboldCpp's launcher/hardware/deployment stack, inference/context/sampling engine, unified multimodal/auxiliary engines, and HTTP API/router/MCP/agent surface — evaluated against Odysseus-Theseus's local serving, capability discovery, prompt assembly, multimodal services, and multi-harness roadmap.

## Companion documents

| Area | Document | Focus |
| --- | --- | --- |
| L | [Launcher, hardware, and deployment](2026-12-19-koboldcpp-launcher-hardware-and-deployment.md) | CLI/GUI, `.kcpps`/`.kcppt`, GGUF/Safetensors probing, hardware/Vulkan/SIMD, dynamic backends, VRAM auto-sizing, packaging, lifecycle |
| I | [Inference and context engine](2026-12-19-koboldcpp-inference-and-context-engine.md) | C ABI (`ctypes`), ContextFastForward/ContextShift/SmartCache/SWA/RNN-Lifeboat, continuous batching, samplers/GBNF, templates, reasoning, tools |
| M | [Multimodal and auxiliary engines](2026-12-19-koboldcpp-multimodal-and-auxiliary-engines.md) | Single-GGML 7-modality co-existence (`mmproj`, `sd.cpp`, Whisper/`Audio.cpp`, 5-engine TTS, ACE-Step/YuE2 music, embeddings), 6-layer VRAM defense |
| A | [HTTP APIs, router, and agent](2026-12-19-koboldcpp-apis-router-and-agent.md) | 9 text + 6 multimodal API dialects, `/api/extra/version` & `/props` quirks, `--admin`/`--routermode`/`--autoswapmode`, MCP/WebSearch/TextDB, `kcpp_agent.py` |

## What KoboldCpp accomplishes

KoboldCpp (`koboldcpp.py`, 16,211 lines, plus `kcpp_src/`, `otherarch/`, and `kcpp_agent.py`) turns `llama.cpp` and six auxiliary native engines into a **zero-prerequisite, single-artifact local AI server**. A user hands one portable executable a local model, a HuggingFace URL, or a shareable `.kcpps`/`.kcppt` profile; KoboldCpp detects CPU SIMD and GPU backends without requiring CUDA/ROCm/Vulkan SDKs, estimates cross-modality VRAM taxes, delegates exact layer and sub-layer fitting to `llama.cpp`'s `common_fit_params`, and exposes OpenAI, Anthropic, Ollama, KoboldAI, `llama.cpp`, A1111, ComfyUI, `sd.cpp`, Whisper, TTS, embeddings, music, and MCP endpoints on one port — optionally behind a supervisor/router proxy that hot-swaps models and heavy modalities on demand and unloads them when idle.

For Theseus, KoboldCpp is orthogonal to earlier research: where SillyTavern informed client settings and Cindy informed the multi-harness contract, KoboldCpp informs **local serving ergonomics, hardware/model probing, VRAM co-existence, KV-cache prefix invariants, and external local-engine interoperability**.

## How it accomplishes it

### 1. Launcher, probing, and dynamic backends ([L](2026-12-19-koboldcpp-launcher-hardware-and-deployment.md))
- **Two-tier launch profiles:** Concrete `.kcpps` profiles and hardware-agnostic `.kcppt` templates serialize `argparse` state with `CLI > config > defaults` precedence (`get_cli_arg_overrides`) and a 24-key `protected_args` reload boundary (`onready` shell hooks are blanked unless `--allow-config-onready` is passed on CLI).
- **Three-path file probing:** C++ `kcpp_file_probe` reads GGUF/Safetensors/index/JSON/ZIP headers without allocating weights and drives content-based `mmproj`/diffusion classification (`kcpp_classify_path`); Python `--analyze` runs a full GGUF/Safetensors binary dumper; sizing still relies on a fragile 16 KB raw-byte substring scanner (`read_gguf_metadata`).
- **Zero-SDK dynamic backend dispatch:** Portable builds separate `koboldcpp_common` from swappable CPU-ISA (`default`/`noavx2`/`failsafe`) and Vulkan backend libraries using identical ELF `SONAME` (`koboldcpp_backend.so` + `RTLD_GLOBAL`) on POSIX and generated PE forwarder DLLs (`backend_routes/`) on Windows; cuBLAS/hipBLAS ship monolithically with runtime libraries.
- **Two-stage VRAM sizing:** Python `autoset_gpu_layers()` deducts live `usedmem` and auxiliary modality taxes, then C++ invokes `llama.cpp`'s dry-run `common_fit_params` (augmented with `mtmd_get_memory_usage()` and draft/MTP reserves) to solve per-GPU splits and sub-layer MoE/FFN CPU spills.

### 2. C ABI, KV-cache reuse, batching, and templates ([I](2026-12-19-koboldcpp-inference-and-context-engine.md))
- **Flat C ABI (`ctypes`):** `kcpp_src/expose.{h,cpp}` exposes plain-old-data C structs (`load_model_inputs`, `generation_inputs`, `generation_outputs`) instead of `pybind11` to keep cross-platform single-binary builds simple (at the cost of file-scoped C++ singletons and static return buffers).
- **Layered KV-cache reuse:** Combines exact-prefix **ContextFastForward**, surgical mid-context **ContextShift** (`llama_memory_seq_rm`/`seq_add`), RAM-resident **SmartCache** snapshots, **SWA Warmup Replay**, and **RNN/Hybrid Lifeboat** checkpoints (auto-enabled for recurrent/SSM/hybrid architectures where mid-cache mutation is invalid).
- **Dual concurrency:** Legacy mode serializes via `modelbusy` + `--queuelimit`; experimental `--parallelrequests` (2–32) runs a C++ continuous-batching worker over a unified KV pool with strict FIFO cell admission and a single-entry `batch_prefix_cache`, draining back to single-slot mode for CFG, draft/MTP, or Antislop.
- **Sampling, grammars, reasoning, and tools:** Supports configurable `sampler_order`, DRY, XTC, Mirostat, Antislop KV rewind, server-side JSON Schema → GBNF (`kcpp_src/json_to_gbnf.py`), token-enforced `reasoning_budget`, 30 `kcpp_adapters/` + sandboxed Jinja2, 8 `thinkformats` dialects with `think_tag_buf` split-tag streaming buffers, and `common_chat_parse` + regex/AST tool-call fallbacks.

### 3. Unified single-GGML 7-modality co-existence ([M](2026-12-19-koboldcpp-multimodal-and-auxiliary-engines.md))
- **Single-GGML ownership:** LLM + `libmtmd` vision/audio, `stable-diffusion.cpp`, `whisper.cpp` + `Audio.cpp` ASR/aligners, 5 TTS engines (22+ families), ACE-Step + YuE2 music, GGUF embeddings, and legacy GGML v1–v3 all link against one `ggml` graph backend (with 19 lowering patches for `Audio.cpp`).
- **Six-layer single-GPU VRAM defense:** (1) up-front `autofit_tax_mb`, (2) CPU-first defaults for diffusion CLIP/T5, TTS, and embeddings, (3) `sd.cpp` `ModelManager` CPU weight staging/prefetch, `--sdvramlimit` graph cuts, on-the-fly Q8/Q4 quant, auto VAE tiling (`>512px`), and hard/soft resolution clamps (`sd_fix_resolution`), (4) `--musiclowvram` per-stage load/unload, (5) `--autoswapmode` keeping families `<= 256 MB` resident while swapping heavy families via worker restart, and (6) `modelbusy` serialization.
- **Cross-modality chaining:** Voice-cloning TTS automatically calls co-hosted STT when `reference_text` is omitted, and `/v1/audio/transcriptions` falls back to an audio-capable LLM `mmproj` when no dedicated Whisper/ASR model is loaded.

### 4. Multi-protocol HTTP server, router/admin, MCP, and agent ([A](2026-12-19-koboldcpp-apis-router-and-agent.md))
- **Stdlib HTTP server & 9 text protocols:** Forty daemon threads share pre-bound IPv4/IPv6 sockets (`http.server` + per-request `asyncio.run` for SSE, `MSG_PEEK` disconnect aborts, and SSE/whitespace JSON keepalives), translating KoboldAI, OpenAI Chat/Completions/Responses, Anthropic Messages, Ollama, and `llama.cpp` `/props` plus 6 multimodal API families onto one backend.
- **Supervisor, router, and autoswap:** `--admin` splits parent supervisor and disposable `multiprocessing.Process` worker with directory-jailed reloads, `fault_recovery_mode` rollback to `original_args`, and `--adminunloadtimeout` idle unloading; `--routermode` fronts the worker with `KcppProxyHandler` to swap models by `"model"` field and poll `/api/v1/info/version`.
- **MCP, WebSearch, TextDB, and `kcpp_agent.py`:** `POST /mcp` aggregates `--mcpfile` servers and an SSRF-checked DuckDuckGo `--websearch` tool (behind a single blocking `mcp_lock`); TextDB RAG is strictly client-side inside `embd_res/klite.embd`. Bundled `kcpp_agent.py` (3,792 lines) is a stdlib-only interactive TTY REPL with 10 tools, loopback `/mcp` auto-discovery, prefix-preserving LLM tool review, and Esc socket cancellation.

## Licensing and provenance

- **Root license asymmetry (spot-checked):** KoboldCpp's `README.md:290-291` and `LICENSE.md` license the project under **GNU AGPL v3.0** without an "or any later version" grant, whereas Odysseus-Theseus (`README.md:227`, `LICENSE`) is **AGPL-3.0-or-later**. Copying AGPL-3.0-only code verbatim from `koboldcpp.py` or `kcpp_src/` risks constraining Theseus's "or later" terms.
- **Permissive `otherarch/` engines:** Vendored C++ components carry permissive licenses — **MIT** (`ggml`, `llama.cpp`, `stable-diffusion.cpp`, `TTS.cpp`, `qwen3-tts.cpp`, `acestep.cpp`, `mp3enc.h`, upstream `whisper.cpp`), **Apache-2.0** (`Audio.cpp`, though `otherarch/audiocpp/README.kcpp.md:50-52` notes `AUDIOCPP_VERSION=dev` with no pinned upstream commit), and BSD-2/3 / MIT-0 sub-libraries (`dr_wav.h`, `darts_clone`, `oniguruma`).
- **Non-permissive / separate-redistribution release artifacts:** KoboldCpp's prebuilt binaries redistribute NVIDIA CUDA and MSVC CRT DLLs, `aria2c-win.exe` (GPL-2.0+), and AMD ROCm `rocblas`/`libamd_comgr.so`. Theseus must not vendor or redistribute these artifacts.
- **Safe boundary & human review:** Integrating KoboldCpp over **HTTP / external subprocess boundaries** and doing **clean-room reimplementation** of patterns (GGUF header parsing against the public spec, structured launch specs, prefix stability) creates zero license entanglement and avoids owning a C++ toolchain. Legal interpretation requires **human review** before any verbatim code port (and any approved port must be logged in `THIRD_PARTY_PROVENANCE.json` and `ACKNOWLEDGMENTS.md`).

## Baseline: Theseus's local LLM launching infrastructure today

### Where Theseus is already ahead (preserve these)

| Theseus strength | Source | Why it beats KoboldCpp |
| --- | --- | --- |
| Out-of-process multi-host & multi-engine serving | `routes/cookbook_routes.py`, `services/hwfit/hardware.py` | Local + remote SSH (Linux/macOS/Windows/Termux) across `vLLM`, `SGLang`, `llama-server`, `Ollama`, `MLX`, `Diffusers`; engine crashes/OOMs cannot kill the workspace. |
| Deeper GPU & unified-memory modeling (where present) | `services/hwfit/hardware.py`, `services/hwfit/profiles.py` | Homogeneous multi-GPU pools for vLLM/SGLang, AMD RDNA/CDNA `classify_amd_gfx`, Apple Silicon `iogpu.wired_limit_mb` + GPU core count, NVIDIA GB10 unified memory, container GPU-visibility warnings, Quality/Balanced/Speed profiles. |
| Capability-token local model authority | `src/agent_runtime/local_model_control.py` | One-use, 60s-TTL, SHA-256 payload-bound loopback tokens (`secrets.compare_digest`), far stronger than KoboldCpp's static Bearer `--password` / `--adminpassword`. |
| Production MCP & model-trust hygiene | `src/mcp_manager.py`, `scripts/diffusion_server.py` | Async multi-transport/OAuth MCP with schema sanitization and fail-closed read-only tagging; diffusion pickle-checkpoint blocking (`_authorize_diffusion_model`) + OOM fallback. |
| CPU embeddings & TTS caching | `src/embeddings.py`, `services/tts/tts_service.py` | Local `fastembed` ONNX defaults to CPU (zero VRAM contention); 500 MB LRU TTS disk cache KoboldCpp lacks. |

### Concrete bugs and architectural gaps uncovered (static code audit)

**Hand spot-checked in source during this synthesis (6/6 verified):** (1) KoboldCpp `README.md:290-291` & `LICENSE.md` vs. Theseus `README.md:227` & `LICENSE`; (2) `koboldcpp.py` `get_capabilities()` (`1684-1707`) & `autoset_gpu_layers()` (`1983-2069`); (3) `src/model_discovery.py:180-191` `/props` probe + `src/model_capability_readers/llamacpp.py:59-61, 374` `PurePosixPath` strip vs. `koboldcpp.py:8038-8048, 8227-8257, 15115`; (4) `services/hwfit/hardware.py:21-24, 35-40` module-level globals; (5) `src/prompt_footprint.py:26-51` `PART_ORDER` & `_DATETIME_PREFIX`; (6) `services/tts/tts_service.py:301-334` Kokoro `cuda:0` hardcoding. All items below are source-verified code findings; none were reproduced against a live server.

| Area | Source-verified defect or gap | Where |
| --- | --- | --- |
| **Discovery & capability merge** *(spot-checked)* | `_fingerprint_provider()` probes `/props` and will misclassify KoboldCpp as `llamacpp`. `llamacpp.py` strips `"koboldcpp/"` via `PurePosixPath(model_path).name`, breaking `props_record.model_id == model_id` and dropping `n_ctx`/modalities; KoboldCpp `/props` also hardcodes `total_slots: 1` and `/slots` returns `501`. | `src/model_discovery.py:180-191`; `src/model_capability_readers/llamacpp.py:59-61, 374` |
| **Hardware probe thread safety** *(spot-checked)* | `_remote_host`, `_remote_port`, `_remote_platform`, and `_last_gpu_error` are mutable module-level globals read by `_run()`, racing across concurrent sync FastAPI requests targeting different hosts. | `services/hwfit/hardware.py:21-24, 35-40, 809-923` |
| **KV-cache prefix busting** *(spot-checked)* | `PART_ORDER` places dynamic blocks (`memory`, `rag`, `web`, `notes`, `document`, `runtime` including `_DATETIME_PREFIX`) **before** `history`, invalidating local KV-cache prefix reuse on every turn. | `src/prompt_footprint.py:26-51` |
| **Local TTS/STT VRAM lock-in** *(spot-checked)* | `_KokoroPipeline` requires `torch.cuda.is_available()` and hardcodes `cuda:0` (failing on CPU-only/AMD/Apple Silicon and permanently holding GPU 0 VRAM); local `faster-whisper` likewise lacks a CPU toggle and idle unload. | `services/tts/tts_service.py:301-334`; `services/stt/stt_service.py:61-91` |
| **Browser-owned serve commands** | Serve CLI flags, backend selection (with comment/code drift on Apple Silicon `mlx`), and tool parsers are assembled as raw shell strings in JS, requiring an ~800-line server bash/PowerShell lexer; `supports_tools` misses `llama-server --jinja` and Ollama (Audit Items 7, 18, 30). | `static/js/cookbook.js:462-920`; `routes/cookbook_helpers.py:635-1436`; `routes/cookbook/endpoint_registration.py:183` |
| **Zero binary model probing** | `_inspect_model_path()` requires a directory with `config.json`, failing on standalone `.gguf` files and uncataloged GGUFs; `profiles.py` guesses 32/40/48/64 layers and `8e-6 GB/active-B/tok` KV math; `mmproj` relies on `find mmproj-*.gguf`. | `routes/hwfit_routes.py:168-211, 412-420`; `services/hwfit/profiles.py:67-82` |
| **VRAM & multi-GPU blind spots** | `hardware.py` omits `memory.free`, classifies Windows non-NVIDIA GPUs as `cpu_x86`, only checks `vulkaninfo` on Linux AMD, and skips CPU SIMD. `fit.py` blocks multi-GPU GGUF despite `cookbook.js` emitting `--tensor-split`. `fit.py` & `image_models.py` ignore co-hosted GPU consumers. | `services/hwfit/hardware.py:95, 302, 629-630`; `services/hwfit/fit.py:497-549`; `services/hwfit/image_models.py:377-485` |
| **Brittle lifecycle & streaming** | `_parse_serve_phase()` regex-scrapes tmux scrollback for readiness; scheduled stops shell out via `/api/shell/exec` with no idle unload; `<think>` stream parsing searches single SSE deltas without partial-tag buffering (`</thi` + `nk>`). | `routes/cookbook_helpers.py:1900-1955`; `src/cookbook_serve_lifecycle.py:81-122`; `src/llm_core.py:4135-4176` |

## What Theseus can gain (prioritized and ordered)

### A. External KoboldCpp interoperability & optional Cookbook backend

1. **Fix discovery & add `VENDOR_KOBOLDCPP` capability reader (Phase 2/4, Small, High value):**
   - Add port `5001` in `src/model_discovery.py` and probe `GET /api/extra/version` (`result == "KoboldCpp"`) **before** `/props`.
   - Add pure-parsing `src/model_capability_readers/koboldcpp.py` merging `/api/extra/version` + `/api/extra/true_max_context_length` + `/v1/models` (and optional `/props` for `chat_template`), preserving the `koboldcpp/` prefix, skipping `/slots` (`501`), ignoring `/props`'s hardcoded `total_slots: 1`, and recording `limits["parallel_slots"] = parallelrequests`, `CAP_STRUCTURED_OUTPUT`, `CAP_TOOL_CALL`, `CAP_VISION`/`CAP_AUDIO_INPUT`, `REASONING_CONTROL_EFFORT`/`BUDGET`, and non-LLM modality flags (`txt2img`, `tts`, `transcribe`, `embeddings`). Note `get_capabilities()`'s `audio` field (`koboldcpp.py:1696`, `#todo: not always correct`) does not check autoswap state, so do not treat `audio: false` as unsupported under `--autoswapmode`.
   - Filter KoboldCpp's virtual `"unload_model"` entry out of selectable chat models in `--routermode`, and tag router models with a cold-swap hint so `_first_token_timeout` and `_mark_host_dead` tolerate worker restarts.
2. **Capability-sized local concurrency & native KoboldCpp hooks (Phase 4, Small, Medium-High value):**
   - Size `_local_model_slot()` (`src/llm_core.py:198-265`) from discovered `parallel_slots` (default `1`) instead of a hardcoded single `asyncio.Lock`, retaining foreground preemption when slots saturate.
   - Keep OpenAI `/v1/chat/completions` as the primary wire dialect, optionally augmenting KoboldCpp endpoints with per-request `genkey` + `POST /api/extra/abort` on cancel, `POST /api/extra/tokencount` for exact token counts, and `X-KoboldCpp-Keepalive: true` on non-streaming calls.
3. **Optional Cookbook serving target (after Audit Item 7, Medium, requires owner UI sign-off):**
   - Add prebuilt `koboldcpp` strictly where it outperforms current `llama-server` provisioning: **Windows** (CUDA 12/11, Vulkan, CPU — replacing brittle `llama-cpp-python` builds), **AMD RDNA / Vulkan-only / no-sudo Linux**, and **single-GPU multimodal `--autoswapmode`** (`--autoswapthreshold 256`). Keep `vLLM`/`SGLang` for multi-GPU AWQ/FP8 throughput and `MLX` for native Apple Silicon MLX weights.

### B. Architectural & algorithmic patterns for Theseus's own local stack

Ordered into reviewable batches aligned with [EXECUTION_PLAN.md](../EXECUTION_PLAN.md) and the [frontend responsibility audit](2026-12-16-frontend-responsibility-audit.md):

| Batch | Phase / Audit | Work items | Effort / UI impact |
| --- | --- | --- | --- |
| **B1. Correctness & hardware probing** | Phase 2, 10 | Replace `hardware.py` globals with immutable `ProbeContext`; add `memory.free` (`gpu_vram_free_gb`), Windows + Linux `vulkaninfo` device-local heap probing, and CPU SIMD flags; unblock multi-GPU GGUF ranking in `fit.py`; fix Kokoro `cuda:0` hardcoding to CPU-first + configurable device + idle unload for both local STT and TTS. | S / backend-only (Settings toggles later) |
| **B2. Structured launch spec, binary probing & VRAM tax** | Phase 2–4; Audit Items 7, 18, 30 | Build server-owned `services/cookbook/launch_spec.py` (`.kcpps` concrete vs. `.kcppt` portable template split, `request > spec > template > defaults` precedence, `protected_args`, keeping `ServeRequest.cmd` backward-compatible and fixing `supports_tools` for `llama-server --jinja` & Ollama); add pure-Python bounded GGUF/Safetensors/index prober (`services/hwfit/model_probe.py`) with content-based `mmproj`/diffusion classification; add exact GGUF KV math + co-hosted VRAM tax (`reserved_vram_gb`) + `llama-server --fit on --fit-target <reserve_mb>`. | M–L / backend first; UI cards need sign-off |
| **B3. KV-cache prefix stability, reasoning & structured output** | Phase 2, 4, 7 | Stabilize `prompt_footprint.py` & prompt builders so volatile blocks (`_DATETIME_PREFIX`, per-turn RAG/web/document injections) sit **after** `history`, with per-turn prefix-stability logging; port `think_tag_buf` partial-tag streaming buffer + 8 reasoning dialects (Gemma-4, Mistral3, Seed-OSS, Cohere) into `llm_core.py`; propagate capability-gated `reasoning_effort`, `thinking_budget_tokens` (`thinking_off_honoured`), and `response_format: {type: "json_schema"}`; add `seed`/`stop`/`extra_body` in `model_customization.py`. | M / backend-only (sampler UI later) |
| **B4. Local lifecycle, diffusion clamps & `NativeHarness` patterns** | Phase 3–4, 10 | Replace `_parse_serve_phase` tmux regexes with active HTTP health checks + dedicated stop helper; add idle auto-unload, last-known-good reload rollback (`fault_recovery_mode`), and single-GPU size-threshold wake/autoswap (or per-GPU semaphore); port hard/soft pixel-area clamps and auto VAE tiling to `scripts/diffusion_server.py`; borrow `kcpp_agent.py`'s prefix-preserving `review_tool_call`, hardened `tool_delete` (mount/Windows junction checks without following symlinks), credential-free versioned session exports, and agent-mode local context/Jinja safeguards. | M / backend first; Cookbook controls need sign-off |

### C. Explicit non-goals & anti-patterns to reject

- **Do NOT wrap `kcpp_agent.py` as a `HarnessKind`:** It is an interactive TTY-only REPL without streaming events, machine-readable `InteractionResolver` approvals, subagents, or OS sandboxing; a PTY wrapper would violate `src/harness/contract.py` while delivering less than `NativeHarness`.
- **Do NOT vendor C++/GGML engines or legacy GGML v1–v3 loaders**, and **do NOT bind engines in-process via `ctypes` over C++ global singletons** (violates `AGENTS.md` separation and crashes the host on CUDA/OOM faults).
- **Do NOT copy architectural/algorithmic shortcuts:** the 16,211-line single-file monolith, PyInstaller `--onefile` (`_MEI*` / `LD_LIBRARY_PATH` hazards), raw-byte 16 KB GGUF substring scanning, deprecated `SmartContext`, `kcpp_adapters/` prompt-string concatenation, raw base64 media cache keys (use SHA-256), or silent parameter/prompt mutations.
- **Do NOT copy security or concurrency pitfalls:** arbitrary `Origin` CORS reflection with `Access-Control-Allow-Credentials: true` and `Access-Control-Allow-Private-Network: true`; router-mode `--password` escalating to `--adminpassword`; non-constant-time `==` token checks; process-global cross-endpoint locks (`modelbusy`, `mcp_lock`); unverified `cloudflared` binary downloads; global SSL verification bypasses (`--nocertify` / `API_SSL_CONTEXT`); unescaped 404 HTML; or proxy bindings that ignore `--host`.

## Proposed ADR candidates & items requiring owner sign-off

**ADR candidates for [decisions/](../decisions/):**
1. **Structured Cookbook launch spec & portable template schema** (Audit Item 7 + `.kcpps`/`.kcppt` split + `protected_args` + `llama-server --fit on` vs. optional KoboldCpp target).
2. **Co-hosted local GPU VRAM budgeting & single-GPU lifecycle** (`reserved_vram_gb` + live free VRAM in `hwfit`, CPU-first STT/TTS + idle unload, idle auto-unload/wake-on-request/autoswap coordinator).
3. **Local KV-cache prefix stability contract** (moving volatile injections behind `history` and prefix-hit telemetry).
4. **First-class KoboldCpp capability reader & endpoint multi-modality fan-out** (`VENDOR_KOBOLDCPP`, `"unload_model"` filtering, and single multi-capability endpoint vs. linked per-modality rows).

**Frontend / UI changes requiring explicit owner sign-off (`AGENTS.md`) before implementation:**
- Exposing **KoboldCpp** as a selectable engine in the Cookbook UI.
- Surfacing probed GGUF metadata, `mmproj` content-validation warnings, or co-hosted VRAM tax breakdowns on Cookbook cards.
- Adding idle-unload timeout, autoswap/router status indicators, or `.kcpps`/`.kcppt` launch-profile import/export controls in Cookbook.
- Adding Settings UI controls for local STT/TTS device selection (`cpu`/`cuda`/`auto`), idle unload timers, or per-model `seed`/`stop`/`extra_body` pass-through.

**New settings requiring [CONFIGURATION.md](../CONFIGURATION.md) (and `README.md` "Differences from upstream Odysseus" when merged):** local serve idle-unload timeout, autoswap residency size threshold, STT/TTS device and idle-unload timeout, `llama-server` auto-fit reserve margin, diffusion VAE-tiling threshold and resolution clamps, and KoboldCpp router cold-start timeout grace.

## Unresolved questions & not-assessed empirical checks

**No live KoboldCpp binary was compiled, executed, or benchmarked in this research pass.** Before locking ADRs or implementation PRs, verify empirically:

1. **Continuous batching vs. SmartCache under mixed traffic:** `batch_prefix_cache` retains only **one** finished slot (`gpttype_adapter.cpp:5718`); benchmark foreground chat + background utility concurrency on `--parallelrequests > 1` vs. single-slot `--smartcache`.
2. **Router/autoswap cold-start timing:** Verify how `KcppProxyHandler`'s worker restart (`3s` sleep + reload) interacts with `src/llm_core.py`'s `_first_token_timeout`, `_mark_host_dead`, and `STTService`/`TTSService` 60s timeouts.
3. **Streamable HTTP MCP & keepalive interop:** Test Theseus's `McpManager` (`transport="http"`) against KoboldCpp's `POST /mcp` (`405` on `GET /mcp`, no `Mcp-Session-Id` header), and verify `X-KoboldCpp-Keepalive: true` leading-whitespace JSON responses with `httpx`.
4. **Structured output + reasoning & image edits:** Validate `response_format: {type: "json_schema"}` alongside `reasoning_effort` on Qwen3/Gemma-4/DeepSeek, and check whether KoboldCpp's `/v1/images/edits` multipart mask semantics match `routes/gallery/gallery_routes.py` or if `/sdapi/v1/img2img` is needed.
5. **UX policy for total vs. free VRAM & backend sequencing:** Decide whether `hwfit/fit.py` ranks models against *total* host VRAM (hardware capability) while `hwfit/profiles.py` sizes against *currently free* VRAM (loadable right now), and whether upgrading `llama-server --fit on` first covers enough non-Windows demand to keep KoboldCpp optional.

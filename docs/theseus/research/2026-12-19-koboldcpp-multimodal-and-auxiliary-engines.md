# KoboldCpp Unified Multimodal and Auxiliary Local Model Engines

- **Date:** 2026-12-19
- **KoboldCpp source:** `https://github.com/LostRuins/koboldcpp` — commit `bc74893ef2ea394273bdc0a43bb4368a85d13151` (2026-12-06), version `1.126.2`, license `AGPL-3.0`
- **Odysseus-Theseus base:** branch `dev`, commit `2bfb90e`, license `AGPL-3.0-or-later`
- **Status:** `research only`
- **Scope:** How KoboldCpp co-hosts and manages heterogeneous local models alongside an LLM in a single local runtime (image/video diffusion, STT/ASR, TTS, music generation, embeddings, vision/audio `mmproj`, and legacy GGML architectures) — covering VRAM budgeting, offloading, lazy loading/swapping, locking, adapter contracts, and licensing — compared against Odysseus-Theseus.

---

## 1. What KoboldCpp Accomplishes

KoboldCpp packages a complete multi-modality local AI server into a single Python front-end (`koboldcpp.py`) paired with one compiled C/C++ shared library (`kcpp_src/expose.cpp` + GGML backends). On a single consumer GPU, one KoboldCpp instance can advertise and serve seven distinct local model families over a single HTTP port while maintaining compatibility with OpenAI, AUTOMATIC1111, ComfyUI, Ollama, `sd.cpp`, and KoboldAI clients (`koboldcpp.py:1686-1707`, `9004-9028`):

1. **Core LLM + Native Vision/Audio Multimodal Input (`mmproj`):** GGUF LLMs with `llama.cpp`'s `libmtmd` vision and native audio encoders (e.g., LLaVA, Qwen-VL, Gemma4 audio/vision), supporting inline image/audio placeholders, resolution clamping, letterboxing, and KV-cache-aware media invalidation.
2. **Image & Video Diffusion + Upscaling + Face Cloning:** `stable-diffusion.cpp` (`otherarch/sdcpp`) covering SD 1.x/2.x/XS/XL, Flux.1/Kontext, Flux.2/Klein, Qwen-Image, Z-Image, WAN 2.x video, LTX-AV, MiniMax-H3, and Boogu, plus ESRGAN upscaling, SDXL PhotoMaker, dynamic runtime LoRAs, and animated GIF/WebP/AVI video output (`otherarch/sdcpp/sdtype_adapter.cpp:823-859`, `3624-3658`).
3. **Speech-to-Text, Music-to-ABC & Forced Alignment:** Dual-backend transcription slot supporting both `whisper.cpp` (`.bin`) and `Audio.cpp` GGUF models (`qwen3_asr`, `audio8_asr`, `sense_asr`, `sheetsage2` music-to-ABC), plus optional word-level timestamp forced aligners (`qwen3_forced_aligner`, `mms_forced_aligner`) (`otherarch/whispercpp/whisper_adapter.cpp:39-61`, `158-294`).
4. **Multi-Engine Text-to-Speech (TTS):** Five distinct TTS engines unified behind one `/api/extra/tts` and `/v1/audio/speech` surface: `llama.cpp` `libmtmd` gen-audio, 17 selectively vendored `Audio.cpp` families (Supertonic, Fish Audio S2 Pro, Maya1, Chatterbox/Turbo, Kitten TTS 2, Soprano, CosyVoice3, VoxCPM1/2, OmniVoice, BreezeTTS 2, Ming 3.0, NeuTTS 2E, VibeVoice, Pocket TTS, Qwen3-TTS), `TTS.cpp` (Kokoro, Parler-TTS, Dia, Orpheus), legacy split-file `qwen3-tts.cpp`, and `OuteTTS` v0.2/v0.3 (`otherarch/tts_adapter.cpp:588-939`).
5. **Two-Phase Local Music Generation:** `ACE-Step` (4-component LM + Embedding + DiT + VAE pipeline with per-stage `--musiclowvram` unloading) and `Audio.cpp` `YuE2` (2-component LLM + Oobleck VAE pipeline), both exposing `/api/extra/music/prepare` (plan/codes) and `/api/extra/music/generate` (audio synthesis) (`otherarch/acestep/music_adapter.cpp:49-383`).
6. **Local GGUF Text Embeddings:** Dedicated `llama.cpp` embedding context serving `/api/extra/embeddings`, OpenAI `/v1/embeddings` (float arrays and base64 float32), and Ollama `/api/embed` (`otherarch/embeddings_adapter.cpp:82-284`; `koboldcpp.py:9714-9742`).
7. **Legacy Pre-GGUF LLM Architectures:** Backward-compatible C++ loaders for historical `ggml_v1`/`v2`/`v3` binary checkpoints (`LLaMA` v2/v3, `GPT-J`, `GPT-2`, `GPT-NeoX`, `MPT`, `RWKV`) (`otherarch/otherarch.h`, `kcpp_src/expose.cpp:46-181`, `kcpp_src/model_adapter.cpp:130-383`).

Crucially, KoboldCpp connects these co-hosted modalities into cross-modality workflows:
- **TTS + STT auto-transcription:** When a voice-cloning TTS model requires `reference_text` and none is supplied, `koboldcpp.py:3790-3799` automatically invokes the co-hosted speech model (`whisper_is_speech_model_loaded()`), transcribes the reference WAV/MP3, and caches the transcript in `voice_transcript_cache`.
- **Native audio `mmproj` fallback for STT:** If `/api/extra/transcribe` or `/v1/audio/transcriptions` is called with no dedicated Whisper/ASR model loaded, `koboldcpp.py:9640-9657` falls back to the loaded LLM's native audio projector (`has_audio_support`) with a low-temperature transcription prompt.
- **SheetSage2 → YuE2 pipeline:** Audio uploaded to `/api/extra/music/transcribe` produces ABC notation that feeds directly into `/api/extra/music/prepare` for YuE2 continuation (`otherarch/audiocpp/README.kcpp.md:246-256`).

---

## 2. How KoboldCpp Accomplishes It

### 2.1 Engine Inventory & C-ABI Adapter Architecture

All auxiliary C++ engines are compiled into the same native library as `llama.cpp` and exposed to Python via plain `extern "C"` POD structs (`kcpp_src/expose.h:34-337`, `kcpp_src/expose.cpp:23-500`) consumed through `ctypes` in `koboldcpp.py`. Rather than adopting `pybind11` (explicitly avoided for MSVC portability, `kcpp_src/expose.cpp:3-8`), KoboldCpp uses fixed-shape C structs for older engines and JSON-over-`const char*` payloads for newer or rapidly evolving surfaces (`sd_load_model_inputs.params_json`, `sd_generation_inputs.params_json`, `audiocpp_extra_params_json`, `music_generation_inputs.input_json`).

| Modality | Adapter Entry Point | Backing Engine(s) | Build / GGML Sharing Model |
| --- | --- | --- | --- |
| LLM + Vision/Audio `mmproj` | `kcpp_src/gpttype_adapter.cpp` | `llama.cpp` + `tools/mtmd` + legacy `otherarch/*_v{1,2,3}.cpp` | Owns canonical `ggml/`; legacy models compiled against isolated `ggml_v{1,2,3}.c` (`Makefile:731-754, 934`) |
| Image / Video / Upscale | `otherarch/sdcpp/sdtype_adapter.cpp`, `kcpp_media.cpp` | `stable-diffusion.cpp` + `kcpp_src/sdcpp_gguf_tokenizer.cpp` | Shares KoboldCpp's `ggml`; extracts HF BPE / T5 Unigram / Gemma vocab+merges straight from GGUF text encoders (`kcpp_src/sdcpp_gguf_tokenizer.cpp:211-484`) |
| STT / Music-to-ABC / Aligner | `otherarch/whispercpp/whisper_adapter.cpp` | `whisper.cpp` + `Audio.cpp` transcription registry | Shares KoboldCpp's `ggml`; registry headers generated by `sync-audiocpp.ps1` (`otherarch/audiocpp/upstream/generated/kcpp_transcription_registry_loaders.inc`) |
| TTS | `otherarch/tts_adapter.cpp` | `llama.cpp` `mtmd` gen-audio, `Audio.cpp` (17 families), `TTS.cpp` (4 archs), `qwen3-tts.cpp`, `OuteTTS` (`llama.cpp`) | Unity-style `#include` of `ttscpp` & `qwen3tts` sources (`tts_adapter.cpp:37-68`); shares KoboldCpp's `ggml` |
| Music Generation | `otherarch/acestep/music_adapter.cpp` | `acestep.cpp` + `Audio.cpp` `YuE2` + bundled `mp3enc.h` | Shares KoboldCpp's `ggml`; 2-file (`--musicllm` + `--musicvae`) auto-selects YuE2, 4-file selects ACE-Step (`music_adapter.cpp:64-150`) |
| Embeddings | `otherarch/embeddings_adapter.cpp` | `llama.cpp` (`ctx_params.embeddings = true`) | Separate `llama_model` + `llama_context` sharing `llama_backend_init()` (`embeddings_adapter.cpp:91-128`) |

**Single-GGML ownership rule:** KoboldCpp strictly avoids bundling competing `ggml` forks. For `Audio.cpp`, `otherarch/audiocpp/README.kcpp.md:3-6, 309-314` and `otherarch/audiocpp/patches/README.md:1-19` document an explicit selective-sync boundary (`sync-audiocpp.ps1`): Audio.cpp's GGML, CLI/server, YAML/libyaml, and pickle loaders are stripped out, and 19 small compatibility patches lower Audio.cpp's private ops (`ggml_round_bf16`, `ggml_mul_mat_pack4`, CUDA-only head-40 flash attention, fused interleaved RoPE) onto standard portable GGML graph ops so CUDA, ROCm, Vulkan, Metal, and CPU builds all link against one `ggml`.

---

### 2.2 VRAM Sharing, Budgeting, Lazy Offloading & Concurrency

KoboldCpp solves single-GPU multi-modality co-existence through **six layered defenses**, ranging from startup VRAM reservation down to tensor-level staging and process-level modality swapping:

#### Layer 1: Up-Front Cross-Modality VRAM Overhead Accounting (`autoset_gpu_layers` + `autofit_tax_mb`)
Before loading any models, `koboldcpp.py:1942-1982` (`extract_modelfile_params`) inspects file sizes for every configured auxiliary model (LLM, SD, Whisper + aligner, `mmproj`, draft model, TTS, embeddings, music LM/DiT/VAE) and `autoset_gpu_layers()` (`koboldcpp.py:1983-2069`) computes a heuristic VRAM reservation (`calulated_gpu_overhead` + `unsubmitted_overhead`):
- **SD / SDXL:** `> 5 GiB` file reserves `(9 - 1.5 * sdquant) GiB` (`9 / 7.5 / 6 GiB` for quant `0/1/2`); `> 512 MiB` reserves `(4.25 - 0.5 * sdquant) GiB` (`koboldcpp.py:2017-2020`).
- **Whisper / Aligner:** `max(350 MiB, 1.5 * file_size)` (`koboldcpp.py:2021-2022`).
- **MMProj & Draft model:** Tracked locally in `unsubmitted_overhead` (`max(350 MiB, 1.5x)` for `mmproj`; `1.6x + 150 MiB` for draft) because C++ autofit computes them accurately itself (`koboldcpp.py:2023-2026`).
- **TTS:** `< 1 GiB` (assumed OuteTTS + KV/WavTokenizer overhead) reserves `max(600 MiB, 3.0 * file_size)`; `>= 1 GiB` reserves `max(600 MiB, 150 MiB + 1.3 * file_size)` (`koboldcpp.py:2027-2031`).
- **Embeddings:** `max(350 MiB, 1.5 * file_size)` (`koboldcpp.py:2032-2033`).
- **Music:** `LM: 1.1x + 400 MiB`, `DiT: 1.1x + 400 MiB`, `VAE: 1.1x`; summed normally, or `max(oh1, oh2, oh3)` when `--musiclowvram` is set (`koboldcpp.py:2034-2043`).

When loading the LLM first (`koboldcpp.py:15342`, followed sequentially by SD `15445`, Whisper `15482`, TTS `15504`, Embeddings `15522`, Music `15547-15594`), Python passes `inputs.autofit_tax_mb = int(args.autofitpadding) + int(calulated_gpu_overhead / MiB)` (`koboldcpp.py:2331`). Inside C++ (`kcpp_src/gpttype_adapter.cpp:3782-3870`), if `--autofit` is active, KoboldCpp additionally queries exact per-device `mmproj` memory via `mtmd_get_memory_usage()` (`mmproj_reserves`) and estimates draft/MTP VRAM via `estimate_draft_autofit_tax_mb()`, then feeds both into `common_fit_params()` so the LLM leaves guaranteed VRAM headroom for the auxiliary models loaded immediately afterward.

#### Layer 2: Conservative CPU-First Defaults for Auxiliary Engines
KoboldCpp minimizes baseline VRAM pressure by keeping auxiliary components off GPU unless explicitly requested or cheap:
- **Diffusion text encoders (`CLIP` / `T5` / `LLM`):** Default to **CPU** (`default_sdclipdevice = 'CPU'`, `koboldcpp.py:68`, `2898`, `16119`), whereas diffusion UNet/DiT (`--sdmaingpu`, default `'main'`) and VAE (`default_sdvaedevice = 'main'`, `koboldcpp.py:67`, `16137`) default to the main GPU and can each be independently pinned to CPU or a secondary GPU (`--sdclipdevice`, `--sdvaedevice`, `--sdmaingpu`).
- **TTS:** Defaults to **CPU** (`inputs.gpulayers = 999 if args.ttsgpu else 0`, `koboldcpp.py:3673`, `16147`).
- **Embeddings:** Defaults to **CPU** (`inputs.gpulayers = 999 if args.embeddingsgpu else 0`, `koboldcpp.py:3810`, `16162`), with `ctx_params.offload_kqv = false` (`otherarch/embeddings_adapter.cpp:122`).
- **MMProj:** Defaults to GPU for speed, with `--mmprojcpu` (`inputs.mmproj_cpu`, `koboldcpp.py:2290`) to force CPU vision/audio encoding.
- **Whisper / Audio.cpp ASR & Music:** Default to GPU (`cparams.use_gpu = true`, `whisper_adapter.cpp:281`; `BackendType::BestAvailable`, `whisper_adapter.cpp:198`, `music_adapter.cpp:83`).

#### Layer 3: Diffusion Tensor Residency, Dynamic Offloading, Tiling & Clamping (`sd.cpp`)
Image/video diffusion is the largest VRAM spike alongside an LLM. KoboldCpp exposes fine-grained memory controls mapped into `sd.cpp`'s `ModelManager` / `DeviceResidencyManager` (`otherarch/sdcpp/src/model_manager.h:17-300`, `otherarch/sdcpp/sdtype_adapter.cpp:1956-2166`, `koboldcpp.py:2887-2941`):
- **Weight offloading + mmap (`--sdoffloadcpu`, `--usemmap`):** Sets `params_backend = "CPU"` (`koboldcpp.py:2922`). `ModelManager` stores model weights in `ParamsStorageBlock` buffers on CPU RAM (optionally `mmap`-backed) and dynamically stages needed tensors into GPU `ComputeStagingBlock`s with asynchronous `PrefetchBlock` prefetching (`model_manager_prefetch.cpp`) and LRU/priority eviction (`ensure_compute_backend_capacity`, `evict_compute_backend_block`).
- **Hard VRAM cap (`--sdvramlimit <MB>`):** Maps to `max_vram` in GiB (`koboldcpp.py:2935`), enforced by `otherarch/sdcpp/src/core/ggml_graph_cut.cpp:137-273` (`set_max_graph_vram_bytes` across conditioners and runners) to cut/segment graphs and evict weights within the budget. (`auto_fit` exists in `SDLoadParams` but is currently hardcoded `False` in `koboldcpp.py:2936`.)
- **On-the-fly quantization (`--sdquant 0|1|2`):** Quantizes unquantized safetensors weights at load time to `SD_TYPE_Q8_0` (`1`) or `SD_TYPE_Q4_0` (`2`) (`sdtype_adapter.cpp:2048-2050`).
- **Automatic VAE Tiling (`--sdtiledvae <px>`, legacy `--sdnotile`):** Defaults to `default_vae_tile_threshold = 512` (`koboldcpp.py:66`, `13526-13527`, `16132`); any image above the threshold enables tiled VAE decode/encode automatically. `--sdvaeauto` swaps in a lightweight TAESD autoencoder and disables tiling (`sdtype_adapter.cpp:2085-2092`).
- **Hard & Soft Resolution Clamping (`--sdclamped`, `--sdclampedsoft`):** Enforced in `sd_fix_resolution()` (`sdtype_adapter.cpp:2530-2610`). `--sdclamped` caps the long side (preserving aspect ratio) and steps for shared servers; `--sdclampedsoft` caps total pixel area (`N * N`), allowing aspect-ratio trade-offs (e.g., `640` allows `512x768`) without blowing up attention/VAE memory.
- **Threading & Ops (`--sdthreads`, `--sdflashattention`, `--sdconvdirect`):** Separate CPU thread pool for diffusion (`koboldcpp.py:2891-2894`), Flash Attention toggle, and optional direct Conv2D (`off` / `full` / `vaeonly`).

#### Layer 4: Per-Stage On-Demand Unloading in Music Gen (`--musiclowvram`)
ACE-Step requires four distinct models (Qwen3 LM planner, Qwen3 text embedding encoder, DiT denoiser, and stereo VAE encoder/decoder). Under `--musiclowvram` (`otherarch/acestep/music_adapter.cpp:105-150`, `ace-qwen3.cpp:1307-1607`, `dit-vae.cpp:60-632`):
- At startup, each component is loaded once to validate the files and then **immediately freed** (`unload_acestep_lm()`, `unload_acestep_dit_core()`, `unload_acestep_dit_others()`, `unload_acestep_vae_enc()`, `unload_acestep_vae_dec()`).
- During generation, each stage loads just before execution and unloads immediately after producing its intermediate tensors (e.g., VAE encode → unload → text encoder + DiT → unload → VAE decode → unload). Only one sub-model occupies VRAM at a time.

#### Layer 5: Process-Level Modality Autoswapping (`--autoswapmode` & `--autoswapthreshold`)
When even offloaded co-residency exceeds available VRAM (e.g., 8–12 GB GPU running a 12B LLM + Flux + Music), KoboldCpp provides `--autoswapmode` on top of its admin/router proxy architecture (`koboldcpp.py:6232-6335`, `14769-14915`, `16180-16181`):
- A lightweight **proxy HTTP server** intercepts every request and classifies the path into one of 6 modality families: `text`, `stt`, `tts`, `embed`, `music`, `image` (`koboldcpp.py:6283-6303`), each mapped to its config fields (`autoswap_model_fields`, `14769-14776`).
- `disableSwappedFieldsInConfig()` (`koboldcpp.py:14818-14837`) sums on-disk file sizes per modality (`getAutoswapModelSize`). Any configured family whose total size is `<= --autoswapthreshold` (default **256 MB**, `koboldcpp.py:71`) remains **permanently co-resident** alongside whichever heavy (`> 256 MB`) family is active.
- When a request arrives for a non-resident heavy modality (`requestedType not in loadedReqTypes`), the proxy acquires `proxy_reload_lock`, posts `/api/admin/reload_config` to restart the worker subprocess with only the requested heavy family (plus sub-threshold families) enabled, polls `/api/v1/info/version` until ready (`wait_for_upstream_ready`), and forwards the request transparently (`koboldcpp.py:6240-6339`).
- Capability endpoints (`/api/extra/version`, `/sdapi/v1/sd-models`, etc.) continue advertising all configured modalities from saved names (`textName`, `imageName`, `sttName`, `ttsName`, `embedName`, `musicName`, `mmprojName`, `koboldcpp.py:1686-1707`) even while unloaded.
- Combined with idle timeout (`koboldcpp.py:14603-14606`), inactivity swaps to `"nomodel"`, releasing 100% of VRAM until the next wake request.

#### Layer 6: Concurrency Serialization & Locking
Inside a worker process, KoboldCpp enforces **strict mutual exclusion across all heterogeneous GPU workloads** via a single global mutex `modelbusy = threading.Lock()` (`koboldcpp.py:182`):
- Every generation route (LLM, SD txt2img/img2img/upscale, Whisper/ASR, TTS, Embeddings, Music planner/render) must acquire `modelbusy` at `koboldcpp.py:8887` before dispatching and releases it in `finally:` at `9789`.
- When any auxiliary model is configured (`transcribemodel`, `sdmodel`, `ttsmodel`, or `embeddingsmodel`), KoboldCpp automatically raises the queue depth `queuelimit` to at least `2` (`koboldcpp.py:8879-8880`) so overlapping voice/image + text requests queue cleanly instead of returning HTTP 503.
- **Interaction with continuous batching (`--parallelrequests > 1`):** Only batch-eligible text requests release `modelbusy` (`koboldcpp.py:9143-9148`) and increment `batched_request_runner_count`. Any non-batchable request — which includes **all** image, STT, TTS, embeddings, and music requests — waits on `batched_cond` until `batched_request_runner_count == 0` (`koboldcpp.py:9131-9135`) before running exclusively under `modelbusy`. Thus, an image or audio job can never contend with active batched LLM GPU kernels.
- `sdtype_adapter.cpp` adds an internal `g_sd_op_mutex` (`try_to_lock` safety net against concurrent `sd_ctx_t` use) and `g_sd_params_mux` for safe model reload (`sdtype_adapter.cpp:567-601, 2170-2235`), while `image_recovery_lock` (`koboldcpp.py:163`) coordinates non-blocking progress polling (`/sdapi/v1/progress`), disconnect-safe recovery (`/sdapi/v1/recovery-status`), and abort (`/sdapi/v1/interrupt`, handled *before* `modelbusy`, `8506`).

---

### 2.3 Multimodal Input Pipelines: Vision/Audio `mmproj` vs. Whisper STT

KoboldCpp maintains a sharp architectural split between **native multimodal LLM projection (`mtmd`)** and **standalone audio transcription (`whisper_adapter.cpp`)**:

- **Loading & Backend Quirks (`kcpp_src/gpttype_adapter.cpp:3235-3269, 4035-4053`):** `init_mtmd_ctx_params()` loads the GGUF `mmproj` via `mtmd_init_from_file()`, setting `vision_multimodal_supported = mtmd_support_vision(mtmd_ctx)` and `audio_multimodal_supported = mtmd_support_audio(mtmd_ctx)`. Notably, it disables Flash Attention on GPU for `mtmd` (citing Turing head-size bugs from v1.102.2, `3249`) while allowing it on CPU, and forces BOS token insertion for `LLM_ARCH_GEMMA4` even when GGUF metadata says `add_bos_token=false` (`4085`).
- **Image Preprocessing (`kcpp_mtmd_bitmap_init_image_from_buf`, `6714-6802`):** Decodes base64 via `stbi_load_from_memory` with a `libwebp` fallback (`kcpp_decode_webp_from_memory`). Scales down proportionally if either dimension exceeds `visionmaxres` (clamped to `512..2048` px, default `1024` at `koboldcpp.py:61, 16095`, overwriting `expose.h:51`'s `2048` initializer at `koboldcpp.py:2291`), then pads with black letterboxing if aspect ratio exceeds `4:1` or `1:4` (`maxaspect = 4.0f`, `6763-6794`). Token budgets can also be constrained via `--visionmintokens` / `--visionmaxtokens` (`koboldcpp.py:2292-2300`).
- **Native Audio Decoding (`6827-6829`):** Passes raw decoded audio bytes directly to `mtmd_helper_bitmap_init_from_buf()`, allowing models with audio encoders (e.g., Gemma4 E2B/E4B, Qwen2-Audio/Omni) to ingest audio directly as `mtmd` chunks alongside images.
- **Context Injection & KV-Cache Invalidation (`74-75, 2770-2971, 6804-6951, 7711-7752`):**
  - Each attached image/audio is tokenized via `mtmd_tokenize()` into `media_chunk`s. Invalid model-specific boundary tokens gracefully fall back to `<media>`/`</media>` text (`6863-6912`).
  - Rather than storing raw embeddings in the text token array, KoboldCpp reserves synthetic negative placeholder token IDs (`current_media_identifier - i * 2`, alternating between `MEDIA_TOKEN_IDENTIFIER_A = -998` and `MEDIA_TOKEN_IDENTIFIER_B = -999`).
  - Inline prompt markers `(Attached Image N)` and `(Attached Audio N)` are parsed and replaced with exact-length spans of these sentinel IDs (`kcpp_tokenize_prompt_with_inline_media`, `2890-2945`). Context truncation and KV fast-forward guard helpers (`kcpp_adjust_media_truncation_start`, `kcpp_media_span_boundary_ok`, `2947-2971`) ensure a media span is never split mid-embedding.
  - **Cache key:** `media_composite_image_signature` is formed by concatenating the raw base64 strings of all attached images and audio (`7714-7752`). When this string changes, KoboldCpp flips `current_media_identifier` between `-998` and `-999`, automatically causing prefix-match / KV fast-forward to diverge at the media boundary and invalidating SmartCache slots whose `savestate_data.media_signature` differs (`7442, 8099, 8162, 9645`). Note: this compares full concatenated base64 strings in RAM rather than a cryptographic digest.
- **Native Audio vs. Whisper STT:** Dedicated STT (`--transcribemodel`) converts audio to plain text via Whisper or Audio.cpp ASR before (or independently of) LLM chat, consuming zero LLM context tokens for raw audio. Native audio `mmproj` consumes audio tokens directly inside the LLM context window (enabling non-speech/tone understanding) and doubles as a fallback transcriber on `/v1/audio/transcriptions` when `--transcribemodel` is unset (`koboldcpp.py:9640-9657`).

---

### 2.4 Voice (STT + TTS), Music & Embeddings Details

#### Speech-to-Text (`otherarch/whispercpp/whisper_adapter.cpp`)
- **Single-slot dispatch:** `--transcribemodel` loads either a legacy Whisper `.bin` (`whisper_init_from_file_with_params`, 16 kHz mono PCM, greedy decoding, `n_threads = 4`, `no_timestamps = true`, `whisper_adapter.cpp:272-522`) or an `Audio.cpp` GGUF detected via `general.architecture == "audiocpp"` or `audiocpp.model_spec.family` (`166-190`): `qwen3_asr`, `audio8_asr`, `sense_asr` (16 kHz ASR), or `sheetsage2` (24 kHz music-to-ABC, with `sheetsage2.attention_tile_rows = "1024"` to avoid >3 GiB untiled attention buffers, `201-204`).
- **Chunking & timestamps:** Audio.cpp ASR defaults to `audio_chunk_mode = "fixed"` (no external VAD weights required, `354-356`) and accepts `audio_chunk_duration_sec`, `keep_tags` (SenseVoice emotion/event tags), `enable_itn`, and `punc`. Adding `--transcribealigner` loads either `qwen3_forced_aligner` (integrated into Qwen3-ASR) or `mms_forced_aligner` (separate CTC alignment session) to emit OpenAI-style `words: [{word, start, end}]` timestamps (`129-149, 205-250, 324-409`).
- **Endpoints:** `/api/extra/transcribe`, `/api/extra/music/transcribe`, `/v1/audio/transcriptions` (accepts both JSON base64 and `multipart/form-data` uploads, plus a `voice` parameter to transcribe a file from `--ttsdir`, `koboldcpp.py:9055-9060, 9602-9627`).

#### Text-to-Speech (`otherarch/tts_adapter.cpp`, `koboldcpp.py:3668-3805`)
- **Five-way automatic model detection (`tts_adapter.cpp:588-689`):**
  1. `llama.cpp` `libmtmd` gen-audio (detected via `clip.has_gen_audio_encoder` in `--ttswavtokenizer` / `--ttsmmproj`).
  2. `Audio.cpp` (17 families via GGUF metadata or directory/safetensors probe `audiocpp_probe_tts_loader`, `637-656`; note `kitten_tts2` automatically falls back from Vulkan to CPU due to non-finite hybrid-Q4 logits, `813-826`).
  3. `qwen3-tts` legacy split-file implementation (`qwen3tts/`).
  4. `TTS.cpp` (`kokoro`, `parler-tts`, `dia`, `orpheus`, `otherarch/ttscpp/include/ttscommon.h:24-29`).
  5. `OuteTTS` v0.2/v0.3 (`llama.cpp` text-to-codes LLM + WavTokenizer embeddings model + custom CPU iRFFT overlap-add vocoder, `151-231, 859-935, 1027-1438`), using word-level guide tokens to prevent hallucinations and caching generated speaker token prefixes (`last_speaker_codes`).
- **Voice selection, cloning & instructions:** Maps OpenAI voice names (`alloy`, `onyx`, `echo`, `nova`, `shimmer`), KoboldCpp aliases (`kobo`, `cheery`, `sleepy`, `shouty`, `chatty`), built-in speakers, OuteTTS `speaker_json`, or WAV/MP3/FLAC reference files discovered in `--ttsdir` (`voicebank`). Extracts `[delivery instruction]` brackets from text or accepts OpenAI `instructions` / `instruction` (`koboldcpp.py:3708-3789`).
- **Output & streaming:** Strictly **offline/non-streaming** (even for Audio.cpp families like BreezeTTS/NeuTTS/OmniVoice whose upstream streaming code is synchronized but intentionally not exposed, `otherarch/audiocpp/README.kcpp.md:96-97, 104-105, 208-209`). Returns complete WAV or MP3 (`mp3enc.h`) binary payloads on `/api/extra/tts`, `/v1/audio/speech`, and `/tts_to_audio`, bounded by `--ttsmaxlen` (default 8192 words, `koboldcpp.py:59`).

#### Music Generation (`otherarch/acestep/music_adapter.cpp`, `koboldcpp.py:3851-3900`)
- **Unified two-phase API:** `/api/extra/music/prepare` (`is_planner_mode = true`) returns JSON containing lyrics/metadata/caption/semantic codes (ACE-Step LM or YuE2 ABC + `semantic_prefix`); `/api/extra/music/generate` (`is_planner_mode = false`) renders mono or stereo WAV/MP3 audio (ACE-Step DiT + VAE with optional `music_reference_audio_data`, or YuE2 NAR + Oobleck VAE).

#### Local Embeddings (`otherarch/embeddings_adapter.cpp`, `koboldcpp.py:3806-3849`)
- Runs a dedicated `llama_context` (`embeddings = true`, `kv_unified = true`, `offload_kqv = false`, `max_batchsize = min(embeddingsmaxctx, n_ctx_train)`).
- Always normalizes vectors with L2/Euclidean norm (`embd_normalize = 2`, `240`). When input exceeds `max_batchsize` and `truncate=true`, keeps the **tail** tokens while re-inserting BOS at index 0 (`186-202`).
- Python loops over list inputs sequentially (`koboldcpp.py:3831-3848`), serving OpenAI `/v1/embeddings` (JSON floats or packed little-endian float32 base64, `9726-9733`), `/api/extra/embeddings`, and Ollama `/api/embed`.

---

### 2.5 Legacy GGML Architectures

KoboldCpp preserves pre-GGUF inference code directly inside `otherarch/` (`ggml_v1.{c,h}`, `ggml_v2.{c,h}`, `ggml_v2-cuda*.cu`, `ggml_v3.{c,h}`, `ggml_v3-cuda.cu`, `llama_v{2,3}.cpp`, `gpt2_v{1,2,3}.cpp`, `gptj_v{1,2,3}.cpp`, `neox_v{2,3}.cpp`, `mpt_v3.cpp`, `rwkv_v{2,3}.cpp`) compiled into `GPTTYPE_ADAPTER` (`Makefile:731-754, 934`, `CMakeLists.txt:87-89, 471-490`). `check_file_format()` (`kcpp_src/model_adapter.cpp:130-383`) sniffs legacy magic bytes (`0x67676d6c` ggml, `0x67676d66` ggmf/RWKV, `0x67676a74` ggjt) plus vocab-size heuristics, and `expose.cpp:46-181` executes multi-step version retry loops (while warning users to migrate to GGUF). These legacy runtimes represent ~2.8 MB of historical C/C++ weight in `otherarch/` maintained purely for KoboldCpp's backward-compatibility promise.

---

### 2.6 Third-Party Provenance & Licensing

All licenses below were verified directly from files in the inspected KoboldCpp tree (`bc74893e`):

| Component / Path | Upstream Project | Verified License | Notes |
| --- | --- | --- | --- |
| KoboldCpp root (`LICENSE.md`) | `LostRuins/koboldcpp` | **AGPL-3.0** | Overall combined binary/library license |
| `otherarch/sdcpp/` (`SDCPP_LICENSE`) | `leejet/stable-diffusion.cpp` | **MIT** | Includes `darts_clone` (BSD-3), `oniguruma` (BSD-2), `utf8proc` (MIT), `stb_*`/`miniz`/`zip` |
| `otherarch/whispercpp/` (`whisper.cpp`, `dr_wav.h`) | `ggerganov/whisper.cpp`, `mackron/dr_libs` | **MIT** (upstream whisper.cpp; no standalone license file in subdir), `dr_wav.h` **Public Domain / MIT-0** | Uses KoboldCpp `kcpp_backend.h` & shared `ggml` |
| `otherarch/ttscpp/` (`TTSCPP_LICENSE`) | `mmwillet/TTS.cpp` | **MIT** | Minimal subset (Kokoro, Parler, Dia, Orpheus) |
| `otherarch/qwen3tts/` (`QWEN3TTS_LICENSE`) | `predict-woo/qwen3-tts.cpp` | **MIT** | MIT grant linked in `QWEN3TTS_LICENSE` (issue #4) |
| `otherarch/acestep/` (`ACESTEP_LICENSE`, `mp3/mp3enc.h`) | `ServeurpersoCom/acestep.cpp` | **MIT** | Includes MIT-licensed `mp3enc.h` CBR encoder |
| `otherarch/audiocpp/upstream/` (`AUDIOCPP_LICENSE`) | `0xShug0/audio.cpp` (ShugoAI LLC) | **Apache-2.0** | Selective sync; `AUDIOCPP_VERSION=dev`, no upstream commit recorded (`README.kcpp.md:49-52`); bundles `cJSON` (MIT), `sentencepiece` (Apache-2.0), `absl` (Apache-2.0), `protobuf-lite` (BSD-3), `darts_clone` (BSD-3) |
| `otherarch/ggml_v{1,2,3}.*` | Historical `ggml` / `llama.cpp` / `rwkv.cpp` | **MIT** (historical upstream; no local header license block in `ggml_v3.h`) | Legacy pre-GGUF C/CUDA runtimes |

---

## 3. Comparison with Odysseus-Theseus

| Dimension | KoboldCpp (`1.126.2`) | Odysseus-Theseus (`2bfb90e`) | Key Architectural Gap |
| --- | --- | --- | --- |
| **Deployment topology** | Single local process / shared library (or proxy + 1 worker in `--autoswapmode`) | Multi-process workspace: FastAPI app (in-process STT/TTS/FastEmbed) + Cookbook-managed external servers (`llama-server`, `vLLM`, `SGLang`, `Ollama`, `diffusion_server.py`, `mlx_image_server.py`) in tmux/PowerShell (`routes/cookbook_routes.py:1672-2597`) | Theseus cleanly separates core orchestration from inference engines, avoiding C++ coupling — but lacks a single coordinator across those independent GPU processes. |
| **Local image / video serving** | Built-in `sd.cpp` (C++/GGML, GGUF + safetensors, image + video + ESRGAN + PhotoMaker + dynamic LoRA) | `scripts/diffusion_server.py` (Python/PyTorch/`diffusers`, safetensors/HF repos, `--cpu-offload`, `--attention-slicing`, `--vae-slicing`, OOM retry to sequential CPU offload, `scripts/diffusion_server.py:703-753, 894-903`) + `scripts/mlx_image_server.py` (Apple Silicon MLX/mflux/Boogu/LaMa/DDColor) | `diffusion_server.py` has good single-server OOM fallback and strong model-trust enforcement (`_authorize_diffusion_model`, blocking pickle checkpoints by default), but lacks GGUF diffusion quantization, automatic VAE tiling thresholds, hard/soft pixel-area clamps, video gen, and hard VRAM caps. |
| **Local STT** | `whisper.cpp` + `Audio.cpp` ASR/aligners (GPU default, single shared mutex, native audio `mmproj` fallback) | `services/stt/stt_service.py`: in-process `faster-whisper` (CTranslate2, auto-picks `cuda` fp16 if `torch.cuda.is_available()` else `cpu` int8, lines `61-91`), **OR** OpenAI-compatible `"endpoint:<id>"` (`/audio/transcriptions`, `122-155`), **OR** browser Web Speech API | Local `faster-whisper` loads lazily into VRAM on first call and stays resident permanently with no idle unload, no CPU-override toggle, and no coordination with Cookbook LLM/diffusion servers. |
| **Local TTS** | 5 C++ engines (22+ model families), CPU-default (`--ttsgpu` opt-in), voice cloning + auto-Whisper transcription, WAV/MP3 | `services/tts/tts_service.py`: in-process `_KokoroPipeline` (Kokoro-82M) hardcoded to **`cuda:0`** (`torch.cuda.is_available()` required — fails on CPU-only/AMD/Apple Silicon, lines `301-322`), **OR** OpenAI-compatible `"endpoint:<id>"` (`/audio/speech`, `169-203`), **OR** browser Web Speech API; 500 MB LRU disk cache (`108-152`) | Local Kokoro permanently pins VRAM on `cuda:0` with no CPU fallback, no unload, and no voice cloning. Conversely, Theseus's 500 MB persistent audio cache is a capability KoboldCpp lacks. |
| **Local Embeddings** | Dedicated `llama.cpp` GGUF context (CPU-default, `--embeddingsgpu` opt-in) | `src/embeddings.py` & `routes/embedding_routes.py`: HTTP `/v1/embeddings` primary (`EmbeddingClient` with SSRF pinning & length-trim retry) + zero-config local `fastembed` ONNX on **CPU** (`FastEmbedClient`, `156-200`) | Theseus's embeddings architecture is already well-behaved for VRAM co-existence (ONNX CPU default avoids GPU contention while supporting any `/v1/embeddings` endpoint). |
| **Vision & Native Audio Inputs** | `libmtmd` in-process; clamps/letterboxes images; supports native audio `mmproj` + STT fallback | `src/chat_helpers.py:89-490`: vision capability detection (name heuristics + LM Studio API metadata + live 1x1 `image_url` probe); Cookbook auto-discovers `mmproj*.gguf` (`routes/cookbook_helpers.py:416, 661, 1770`); `inspect_media` tool handles local video/PDF/SVG frame extraction | Theseus has richer client-side vision discovery and workspace media tooling, but has no native `input_audio` multimodal chat path or automatic `mmproj` audio-to-STT fallback. |
| **Music Generation** | Built-in ACE-Step + YuE2 + SheetSage2 | None | Out of scope for Theseus core today; available externally if KoboldCpp is connected. |
| **VRAM Budgeting & GPU Scheduling** | Up-front multi-modality VRAM tax (`autoset_gpu_layers` + `autofit_tax_mb`), per-component device placement, `ModelManager` staging/eviction, `--autoswapmode`, single `modelbusy` mutex | `services/hwfit/fit.py` and `services/hwfit/image_models.py:377-485` each score models against **full** detected `gpu_vram_gb` (90% usable fraction for images) independently, unaware of already-running LLM, image, STT, or TTS processes. Cookbook isolates GPUs only via manual `CUDA_VISIBLE_DEVICES` (`routes/cookbook_routes.py:1861, 1936`) and exposes live GPU telemetry (`/api/cookbook/gpus`, `2915-2938`), with no cross-server VRAM budget, autoswap, or single-GPU lock. | **Biggest operational gap in Theseus:** on a single consumer GPU, launching an LLM + `diffusion_server.py` + local `faster-whisper` + local `Kokoro` can silently oversubscribe VRAM and OOM. |

---

## 4. What Theseus Can Gain

### 4.1 Leverage KoboldCpp as a Unified Multimodal External Runtime
Because Theseus's architecture explicitly favors external adapters over bundling C++ engines, KoboldCpp is an unusually high-leverage external backend to support cleanly:
- **Zero-code API compatibility already exists across 4 modalities:** One running KoboldCpp server exposes `/v1/chat/completions` (LLM + vision), `/v1/images/generations` + `/v1/images/edits` + `/sdapi/v1/img2img` (matching `src/ai_interaction.py:1404, 1646` and `routes/gallery/gallery_routes.py:648-655, 2451-2473`), `/v1/audio/transcriptions` (matching `services/stt/stt_service.py:136`), `/v1/audio/speech` (matching `services/tts/tts_service.py:183`), and `/v1/embeddings` (matching `src/embeddings.py:141-153`).
- **One-stop capability discovery:** A thin KoboldCpp capability reader in `src/model_capability_readers/` querying `/api/extra/version` (`koboldcpp.py:1707`) could immediately discover `llm`, `vision`, `audio`, `txt2img`, `transcribe`, `tts`, `embeddings`, and `music` on a single endpoint — replacing heuristics and live 1x1 vision probes for KoboldCpp endpoints, and enabling Cookbook to auto-register one KoboldCpp process as an LLM, image, STT, TTS, and/or embedding endpoint.
- **Single-GPU local multimodal without Python/PyTorch stack fragility:** For users on 8–16 GB GPUs (or AMD/Vulkan/Windows hosts where PyTorch + `diffusers` + `kokoro` + `faster-whisper` dependency stacks are brittle), offering KoboldCpp as a Cookbook serve target gives them GGUF LLM + quantized diffusion + Whisper + 20+ TTS models + `--autoswapmode` from a single binary.

### 4.2 Resource-Orchestration & VRAM-Budgeting Patterns to Port into Theseus
Even when users run Theseus's native Cookbook servers (`llama-server`, `vLLM`, `diffusion_server.py`, `mlx_image_server.py`) and local services, five concrete patterns from KoboldCpp translate cleanly into Theseus's Python orchestration layer:

1. **Co-Hosted VRAM Tax Accounting in `hwfit` (`services/hwfit/fit.py` & `services/hwfit/image_models.py`):**
   Extend `analyze_model()` and `rank_image_models()` to accept an optional `reserved_vram_gb` (computed from active Cookbook-served models, in-process local STT/TTS footprints, or live `memory.used` from `/api/cookbook/gpus`), plus explicit overhead formulas for co-hosted auxiliary services (just as KoboldCpp's `autoset_gpu_layers` / `autofit_tax_mb` subtracts SD/Whisper/TTS/mmproj taxes before sizing LLM GPU offload).
2. **CPU-First Defaults & Idle Unloading for In-Process Local STT & TTS:**
   - Fix `services/tts/tts_service.py:_KokoroPipeline` to support CPU fallback (and default to CPU or configurable device when an LLM/diffusion server is active on GPU 0, mirroring KoboldCpp's `--ttsgpu` default `False`).
   - Add an explicit device setting (`cpu` / `cuda` / `auto`) and configurable idle unload timer (`del model; gc.collect(); torch.cuda.empty_cache()`) to both `STTService` and `TTSService` so idle voice models do not hold gigabytes of VRAM indefinitely.
3. **Cookbook Modality Autoswap & Idle Sleep (Process-Level):**
   Port KoboldCpp's `--autoswapmode` / `--autoswapthreshold` pattern into Cookbook for single-GPU hosts: keep lightweight/CPU services (`fastembed`, CPU STT/TTS, small models below a configurable size threshold) resident, while automatically stopping an idle heavy LLM server (or putting it to sleep) before starting `diffusion_server.py` (or vice versa) on the same GPU index, with transparent wake-on-request proxying or explicit UI confirmation.
4. **Hard/Soft Resolution Clamping & Automatic VAE Tiling in `scripts/diffusion_server.py`:**
   Add KoboldCpp's `sd_fix_resolution()` (`--sdclamped` long-side limit + `--sdclampedsoft` pixel-area budget preserving aspect ratio) and automatic `enable_vae_tiling()` above a configurable resolution threshold (e.g., `> 512px` or `> 1024px`) to `scripts/diffusion_server.py`, reducing OOM spikes without penalizing small generations.
5. **Cross-Modality Fallbacks & Single-GPU Serialization:**
   - When multiple local Cookbook servers share one GPU (`CUDA_VISIBLE_DEVICES=0`), provide an opt-in per-GPU execution semaphore in Theseus's backend router so an image generation request waits for an in-flight LLM turn (or pauses it) instead of racing CUDA allocators.
   - Adopt KoboldCpp's graceful fallback pattern: if no dedicated STT provider is configured, allow routing audio transcription to an audio-capable multimodal LLM endpoint when available.

### 4.3 What NOT to Bring Into Theseus
- **Do NOT bundle C++ inference engines (`sd.cpp`, `whisper.cpp`, `tts.cpp`, `qwen3tts`, `acestep`, `audio.cpp`, `llama.cpp`) into Theseus's Python repository.** Carrying 800+ vendored files of `Audio.cpp` plus 19 custom GGML lowering patches, unity-included `tts_adapter.cpp`, and CUDA/ROCm/Vulkan toolchains contradicts Theseus's external-adapter architecture and would make Theseus own a C++ compiler matrix.
- **Do NOT port legacy pre-GGUF GGML v1/v2/v3 or legacy GPT-2/GPT-J/NeoX/MPT/RWKV loaders.** These exist solely for KoboldCpp's 2023-era backward compatibility and carry zero value for modern GGUF/safetensors/MLX ecosystems.
- **Do NOT adopt KoboldCpp's monolithic single-file Python server (`koboldcpp.py`, 16,211 lines) or process-global `modelbusy` lock across independent services.** In a multi-endpoint workspace like Theseus, serialization should be scoped **per physical GPU device**, not globally (so a remote API LLM, CPU FastEmbed, and local GPU diffusion can still run in parallel).
- **Do NOT copy raw concatenated base64 strings as multimodal cache keys** (`media_composite_image_signature`, `kcpp_src/gpttype_adapter.cpp:7726, 7739`); use fixed-size content hashes (e.g., SHA-256) to avoid holding multi-megabyte base64 copies in memory for comparison.
- **Do NOT replicate KoboldCpp's offline-only TTS constraint** if streaming TTS is desired for low-latency voice conversation — Theseus should preserve streaming-capable TTS abstractions for endpoints that support chunked audio output.

---

## 5. Licensing, Constraints, and Unresolved Questions

### 5.1 Source-Verified Facts
- **License compatibility & governance:** KoboldCpp's root license is **AGPL-3.0** (`LICENSE.md`, `README.md:290-291`, without an explicit "or later" grant), while Odysseus-Theseus is **AGPL-3.0-or-later** (`LICENSE`, `README.md:227`). Communicating with KoboldCpp as an external HTTP server over OpenAI/Kobold/A1111 APIs and clean-room pattern adoption create no license conflict, whereas verbatim copying from KoboldCpp root files should be avoided (and legal interpretation requires human review). All vendored engines in `otherarch/` carry permissive licenses (**MIT**, **Apache-2.0**, **BSD-2/3**, **MIT-0 / Public Domain**), compatible with AGPL-3.0 when distributed inside KoboldCpp. Implementation proposals require an ADR in `docs/theseus/decisions/` before implementation, and any Cookbook or Settings UI changes require explicit owner sign-off (`AGENTS.md`).
- **Audio.cpp provenance gap:** `otherarch/audiocpp/README.kcpp.md:50-52` explicitly states that the vendored `Audio.cpp` snapshot reports `AUDIOCPP_VERSION=dev` with no `.git` metadata, so no exact upstream commit hash is recorded, and notes (`118-120`) that runtime output for newly imported families still needs validation with real weight packages.
- **Hardware/backend caveats documented in source:**
  - `kitten_tts2` falls back to CPU on Vulkan builds due to non-finite hybrid-Q4 logits (`otherarch/tts_adapter.cpp:813-826`).
  - `mtmd` disables GPU Flash Attention due to Turing head-size issues (`kcpp_src/gpttype_adapter.cpp:3247-3250`).
  - `sd.cpp` intentionally leaks the loaded `SDParams*` at process exit to avoid Windows shutdown crashes touching destroyed global backend state (`otherarch/sdcpp/sdtype_adapter.cpp:549-572`).
  - `sd.cpp`'s `auto_fit` option is wired in C++ (`sdtype_adapter.cpp:1990`) but hardcoded `False` in `koboldcpp.py:2936`.
  - Theseus's local Kokoro pipeline (`services/tts/tts_service.py:306-314`) requires CUDA (`cuda:0`) and has no CPU/MPS/ROCm code path.

### 5.2 Inferences
- Because `koboldcpp.py` computes `calulated_gpu_overhead` from on-disk file sizes using coarse multipliers (e.g., fixed `9 / 7.5 / 6 GiB` for SDXL regardless of whether CLIP/T5 is on CPU or `--sdoffloadcpu` is enabled, `koboldcpp.py:2017-2020`), VRAM reservation will likely over-reserve when `--sdoffloadcpu` is used and may under-reserve for high-resolution video models (WAN/LTX) unless `--sdvramlimit` or `--autoswapmode` is configured.
- In `--autoswapmode`, swapping heavy modalities restarts the entire worker subprocess (`koboldcpp.py:6273, 6327`) with a hardcoded `time.sleep(3)` before polling readiness (`6275, 6329`), which guarantees clean VRAM release (avoiding CUDA/Vulkan fragmentation leaks) at the cost of multi-second cold-reload latency on every modality switch — a trade-off that is acceptable for infrequent image/music generation alongside chat, but disruptive if chat + heavy TTS + heavy STT are all above `--autoswapthreshold` and interleaved on every turn.

### 5.3 Unverified Runtime Behaviors & Open Questions
- **No live GPU execution was performed** in this research pass; all findings are static source analysis.
- **Unverified runtime questions for any future Cookbook/adapter integration:**
  1. How does KoboldCpp's `/api/extra/version` capability report interact with Theseus's `ModelEndpoint` auto-registration when `--autoswapmode` is enabled (especially around request timeouts in `STTService` / `TTSService`, currently 60s, while KoboldCpp swaps a large worker)?
  2. Does KoboldCpp's `/v1/images/edits` multipart form handling (`koboldcpp.py:9061-9062`) match every mask/inversion expectation of `routes/gallery/gallery_routes.py:1808-2150`, or should Theseus prefer `/sdapi/v1/img2img` when targeting KoboldCpp?
  3. On multi-GPU hosts, how does Cookbook's `CUDA_VISIBLE_DEVICES` pinning compare in user ergonomics against a single KoboldCpp process using `--sdmaingpu`, `--sdclipdevice`, and `--sdvaedevice` across GPUs?
  4. For `services/hwfit/`, should co-hosted VRAM reservation query live free VRAM (`nvidia-smi` / DRM `mem_info_vram_used`) or sum declared model budgets (or take `min(declared_free, live_free)`) to handle non-Cookbook GPU consumers safely?

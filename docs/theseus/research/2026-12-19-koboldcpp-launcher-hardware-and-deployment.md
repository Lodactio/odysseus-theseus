# KoboldCpp — launcher, hardware detection, auto-sizing, dynamic backends, and deployment audit for Odysseus-Theseus

- Date: 2026-12-19.
- Source: [LostRuins/koboldcpp](https://github.com/LostRuins/koboldcpp/tree/bc74893ef2ea394273bdc0a43bb4368a85d13151), commit `bc74893ef2ea394273bdc0a43bb4368a85d13151` (2026-12-06), version `1.126.2`, License: GNU AGPL v3.0 (`LICENSE.md`, `README.md:290-291`). Read-only local checkout.
- Comparison baseline: `Lodactio/odysseus-theseus`, branch `dev` at commit `2bfb90e`, License: AGPL-3.0-or-later (`LICENSE`).
- Status: **research only** — static source inspection only; no builds, runtime benchmarks, hardware probes, or test executions were run. Source observations below are grounded in pinned files and line ranges; architectural assessments, adoption priorities, and effort/risk judgments are explicitly labeled as engineering inference.
- Scope: KoboldCpp's CLI/GUI launcher and `.kcpps`/`.kcppt` launch profiles, pre-load GGUF/Safetensors file probing, CPU/GPU hardware detection and multi-backend shared-library dispatch, automatic GPU layer offloading and VRAM/multi-GPU sizing, and packaging/process-lifecycle/deployment architecture — compared directly against Odysseus-Theseus's Cookbook and `services/hwfit` local LLM launching infrastructure.

---

## Executive summary

KoboldCpp is engineered around a single overarching operational goal: **zero-prerequisite local AI serving from one portable artifact**. A user downloads one executable (or runs one script), hands it a local GGUF file, a HuggingFace URL, or a `.kcpps`/`.kcppt` JSON profile, and KoboldCpp detects CPU SIMD and GPU backends, loads the matching precompiled native runtime without requiring a CUDA/ROCm/Vulkan SDK install, estimates VRAM budgets across co-hosted modalities, delegates exact layer/tensor fitting to `llama.cpp`'s dry-run `common_fit_params`, and exposes OpenAI, Anthropic, Ollama, Kobold, A1111/ComfyUI, Whisper, TTS, embeddings, and music endpoints — optionally behind a built-in hot-swapping router proxy.

Odysseus-Theseus's Cookbook + `services/hwfit` stack already surpasses KoboldCpp in several areas that matter for a multi-harness workspace: **multi-host SSH orchestration**, **container-visibility warnings**, **homogeneous multi-GPU pool grouping for vLLM/SGLang**, **Apple Silicon and Grace-Blackwell unified-memory modeling**, **AMD RDNA vs. CDNA ISA classification**, **server-verified one-use capability tokens for agent-launched models**, and **out-of-process engine isolation**.

Where KoboldCpp exposes concrete gaps in Theseus's current local-launch stack:
1. **Pre-load binary model probing**: KoboldCpp inspects GGUF and Safetensors headers without loading weights (`kcpp_src/model_file_probe.{h,cpp}`, `koboldcpp.py:1747-1940`). Theseus's `_inspect_model_path` (`routes/hwfit_routes.py:168-211`) only reads `config.json` from directories and sums file sizes, failing on standalone `.gguf` files and uncataloged GGUFs.
2. **Declarative, hardware-separable launch specs (`.kcpps` / `.kcppt`)**: KoboldCpp separates concrete host launch specs from portable templates and enforces CLI-override precedence and non-overridable security keys (`koboldcpp.py:10043-10058, 13685-13825`). Theseus still builds raw shell command strings in the browser (`static/js/cookbook.js:462-920`, Audit Item 7), requiring an ~800-line bash/PowerShell lexer/validator in `routes/cookbook_helpers.py:635-1436`.
3. **Co-hosted VRAM budgeting, free-VRAM awareness, and multi-GPU GGUF fitting**: KoboldCpp accounts for live used VRAM, co-hosted auxiliary models (mmproj, draft/MTP, SD, Whisper, TTS, embeddings, music), and delegates exact per-device layer/sub-layer fitting to `common_fit_params`. Theseus uses a flat 0.5–0.6 GB runtime overhead against *total* VRAM, omits `memory.free` in `services/hwfit/hardware.py`, and assumes GGUF models cannot span multiple GPUs (`services/hwfit/fit.py:497-508, 533-549`).
4. **Zero-compile GGUF runtime & Windows/Vulkan detection**: KoboldCpp detects Vulkan devices (`vulkaninfo`) and CPU AVX/AVX2 (`simplecpuinfo.exe` / `/proc/cpuinfo`) and dispatches precompiled shared libraries. Theseus misclassifies non-NVIDIA Windows GPUs as `cpu_x86` (`services/hwfit/hardware.py:629-630`), only checks `vulkaninfo` on Linux AMD sysfs cards, and falls back to 5+ minute CMake source builds or `pip install llama-cpp-python` when `llama-server` is missing.
5. **Process lifecycle primitives**: KoboldCpp implements HTTP readiness polling, idle auto-unload (`--adminunloadtimeout`), last-known-good reload rollback (`fault_recovery_mode`), and size-thresholded on-demand family autoswap (`--autoswapmode`). Theseus relies on tmux scrollback regexes (`_parse_serve_phase`) and fixed time-window kills via `/api/shell/exec`.

Conversely, KoboldCpp's **16,211-line single-file Python monolith**, **in-process `ctypes` binding to C++ global singletons**, **PyInstaller `--onefile` self-extraction**, **16 KB raw-byte GGUF substring scanner**, and **unchecked `cloudflared` / `--nocertify` / `shell=True` shortcuts** are clear anti-patterns Theseus must not copy.

---

## 1. What KoboldCpp accomplishes

From a user and operator perspective, KoboldCpp v1.126.2 delivers five tightly integrated launcher and runtime capabilities:

1. **Unified single-command / single-profile multi-modal launcher**: One CLI (`koboldcpp.py:15971-16211`) and optional `customtkinter` GUI (`show_gui`, `koboldcpp.py:10072-12436`) configure and launch text LLMs, multimodal projectors (`--mmproj`), speculative draft models (`--draftmodel` / `--usemtp`), LoRAs (`--lora`), Stable Diffusion / Flux / video diffusion (`--sdmodel` + CLIP/VAE/T5/LoRA/upscaler/photomaker), speech-to-text (`--transcribemodel` + `--transcribealigner`), TTS (`--ttsmodel` + `--ttswavtokenizer`), vector embeddings (`--embeddingsmodel`), music generation (`--musicllm` / `--musicdiffusion` / `--musicembeddings` / `--musicvae`), MCP servers (`--mcpfile`), and distributed RPC GPU workers (`--rpcmode host|connect`).
2. **Shareable launch profiles & hardware-portable templates**: Any configuration can be saved as a concrete `.kcpps` JSON profile or exported as a hardware-agnostic `.kcppt` template (stripping GPU layers, thread counts, backend pins, tensor splits, and secrets so another machine auto-detects its own hardware on load). Both formats can be passed locally, via drag-and-drop, or as remote HTTPS/HuggingFace URLs, with explicit CLI flags always overriding file values.
3. **Zero-weight-load model file inspection & classification**: Before allocating weights, KoboldCpp can classify and inspect GGUF, Safetensors, Safetensors index JSON, tokenizer JSON, and Torch ZIP files — both for CLI diagnostics (`--analyze`), pre-load layer estimation, and preventing misplaced CLIP/VAE/LLM/mmproj/connector files in multi-file pipelines.
4. **Zero-SDK multi-backend runtime selection & automatic VRAM fitting**: Users do not need to install CUDA Toolkit, ROCm SDK, Vulkan SDK, or a C++ compiler. Prebuilt single-file releases bundle multiple CPU ISA and GPU backend shared libraries plus required runtime DLLs/data, auto-select CUDA/ROCm vs. Vulkan vs. AVX2/AVX/SSE3 CPU at startup, and combine a Python auxiliary-model VRAM tax estimator with `llama.cpp`'s dry-run `common_fit_params` solver to calculate exact per-GPU layers, tensor splits, and partial-layer CPU offloads (`--moecpu`, `--ffncpu`, `--overridetensors`).
5. **Managed single-node serving lifecycle**: Built-in `--admin` process supervision enables authenticated runtime model/config reloading inside a directory jail, automatic rollback to the last known-good config on load crash, idle-timeout unloading to reclaim VRAM, `--routermode` transparent request-driven hot-swapping, `--autoswapmode` single-config multi-modality swapping with a small-model resident threshold, optional TLS (`--ssl`), and zero-config Cloudflare tunneling (`--remotetunnel`).

---

## 2. How KoboldCpp accomplishes it

### 2.1 CLI / GUI Launcher & `.kcpps` / `.kcppt` Launch Profiles

#### Argument structure, validation, and legacy migration
- `koboldcpp.py:15971-16211` defines the full `argparse.ArgumentParser` divided into mutually exclusive groups for backend selection (`--usecuda`/`--usecublas`/`--usehipblas`, `--usevulkan`, `--usecpu`, `--noblas`), model input (`--model`/`-m` list vs. positional `model_param`), port (`--port` vs. positional `port_param`), I/O mode (`--usemmap`, `--usedirectio`, `--nommap`), and GUI mode (`--showgui` vs. `--skiplauncher`), plus grouped flags for Advanced, Horde, BeaverNet, Image Generation, Audio Transcription, TTS, Music Gen, Embeddings, RPC, Administration, Deprecated (`argparse.SUPPRESS`), and Internal commands.
- Useful Cookbook-mapping flags include explicit device selection (`--device` / `-dev`, `koboldcpp.py:1236, 16021`), KV-cache offload disabling for tight VRAM (`--lowvram` / `-nkvo`, `koboldcpp.py:16043`), and server-side default sampler injection/overrides (`--gendefaults` and `--gendefaultsoverwrite`, `koboldcpp.py:9080-9095, 16032-16033`).
- Range-checked types use a closure `check_range(value_type, min_value, max_value)` (`koboldcpp.py:15974-15983`) — e.g., `--contextsize` in `[256, 524288]` (default `16384`), `--defaultgenamt` in `[64, 32768]` (default `2048`), `--parallelrequests` in `[0, 32]`, `--autoswapthreshold` in `[0, 1048576]` MB (default `256`).
- Because JSON config files bypass `argparse` validation, `load_model()` explicitly re-validates critical runtime fields (`args.lazy_mode`, `args.moe_cache_mib`, `args.paralleltotalcontext`) at `koboldcpp.py:2253-2259`, and `convert_invalid_args()` (`koboldcpp.py:13479-13579`) migrates 20+ legacy flags/schemas (e.g., `usecublas` → `usecuda`, `blasbatchsize` → `batchsize`, `sdconfig` array → `sdmodel`/`sdclamped`/`sdthreads`/`sdquant`, `flashattention` → inverted `noflashattention`, `jinjathink` → `jinja_kwargs["enable_thinking"]`, `sdvaecpu` → `sdvaedevice`).
- **Precedence (`CLI > config > defaults`)**: `get_cli_arg_overrides(parser)` (`koboldcpp.py:13725-13739`) deep-copies the `ArgumentParser`, sets every action's `.default = None`, re-parses `argv`, and records the set of keys explicitly supplied on the command line (excluding positional `.kcpps`/`.kcppt` paths from counting as `model_param` overrides). When `load_config_cli()` (`koboldcpp.py:13750-13774`) loads a `.kcpps`/`.kcppt`, it skips any key present in `cli_arg_overrides`.

#### `.kcpps` (concrete profile) vs. `.kcppt` (portable launch template)
- Both are plain indented JSON dictionaries serialized from `args.__dict__` via `save_config_dict()` (`koboldcpp.py:10043-10058`).
- `save_config_dict()` strips ephemeral/control/deprecated keys via `do_not_save` (`agent_api_key`, `agent_base_url`, `allow_config_onready`, `analyze`, `config`, `exportconfig`, `exporttemplate`, `run_bundled_agent`, `testmemory`, `unpack`, `version`) unioned with `deprecated_keys` (`koboldcpp.py:337-355`).
- `convert_args_to_template()` (`koboldcpp.py:13798-13824`) turns a concrete `.kcpps` into a portable `.kcppt` by setting:
  - `istemplate = True`, `gpulayers = -1`, `threads = -1`, `maingpu = -1`, `sdmaingpu = -1`, `sdthreads = 0`, `ttsthreads = 0`, `splitmode = "layer"`
  - clearing host-bound flags (`usecuda = usevulkan = usecpu = tensor_split = draftgpusplit = ssl = None`, `usemmap = usemlock = usedirectio = nommq = False`)
  - scrubbing secrets (`password = adminpassword = None`, `hordekey = hordeworkername = beavernetkey = ""`).
- When a `.kcppt` (`istemplate: true`) is loaded via CLI (`load_config_cli:13769-13773`) or reload (`reload_from_new_args:13700-13701`), KoboldCpp automatically runs `auto_set_backend_cli()` so the receiving host selects its own CUDA/ROCm/Vulkan/CPU backend and auto-sizes GPU layers.
- The GUI Help menu (`koboldcpp.py:12306-12380`) fetches live `.kcppt` catalogs from HuggingFace API repos `koboldcpp/newbie-templates` (sorted into `LowSpec` 6 GB / `MidSpec` 12 GB / `HighSpec` 24 GB) and `koboldcpp/popular-templates`, loading remote templates directly into GUI state.

#### Config security boundaries
- Untrusted `.kcpps`/`.kcppt` files cannot inject post-load shell execution: `load_config_cli()` (`koboldcpp.py:13758-13761`) blanks `onready` and deletes `allow_config_onready` from loaded configs unless `--allow-config-onready` was explicitly passed on the CLI.
- During runtime `--admin` reloads, `reload_from_new_args()` (`koboldcpp.py:13689-13694`) enforces a 24-key `protected_args` list (`remotetunnel`, `showgui`, `port`, `host`, `port_param`, `admin`, `adminpassword`, `password`, `adminunloadtimeout`, `routermode`, `admindir`, `ssl`, `nocertify`, `benchmark`, `prompt`, `config`, `baseconfig`, `downloaddir`, `rpcmode`, `rpchost`, `rpcport`, `rpcdevice`, `rpccache`, `allow_config_onready`) that swapped configs cannot overwrite.

#### Remote URLs, HuggingFace Xet resolution, and multipart GGUF fetching
- Every model path field (text, extra `--model` URLs, SD/CLIP/VAE/LoRA/upscaler, mmproj, Whisper/aligner, draft, TTS, embeddings, music, custom Jinja template, and `.kcpps`/`.kcppt` configs themselves) passes through `download_model_from_url()` (`koboldcpp.py:13988-14011`, invoked at `14446, 14466, 15004-15100`).
- `downloader_internal()` (`koboldcpp.py:13903-13985`):
  - Rewrites HuggingFace `/blob/main/` URLs to `/resolve/main/` and strips trailing `?download=true`.
  - Pre-resolves HuggingFace Xet redirects via `resolve_huggingface_xet_url()` (`koboldcpp.py:13869-13901`), sending a `HEAD` (fallback `GET`) request and switching to the redirected `xet-bridge` URL if present.
  - Checks for existing non-truncated files (above `min_file_size`, e.g., `500000` bytes for weights, and ensuring no `.aria2` control file > 16 bytes remains).
  - Runs downloaders in fallback order: bundled `aria2c-win.exe` (Windows) → system `aria2c` (`-x 16 -s 16 --continue=true --file-allocation=none --max-tries=3 --retry-wait=5`) → `curl -fLo` → `wget -O`.
  - Avoids unwritable `Windows\System32` / `SysWOW64` working directories when `--downloaddir` is unset (`13919-13927`).
- **Split/multipart GGUF**: When `handle_multipart=True` and the URL contains `-00001-of-00`, regex `-(\d{5})-of-(\d{5})\.` extracts `total_parts` (up to 999) and loops `downloader_internal()` for parts `00002..N` (`koboldcpp.py:13999-14009`).

---

### 2.2 GGUF / Safetensors / Model File Probing

A key finding from source inspection is that KoboldCpp does **not** have a single unified prober; it maintains **three distinct probing implementations** across C++ and Python, each with different completeness and trade-offs:

| Mechanism | Source location | Format coverage | What it reads / extracts | Consumers |
|---|---|---|---|---|
| **1. C++ `kcpp_file_probe`** | `kcpp_src/model_file_probe.h:29-88`, `kcpp_src/model_file_probe.cpp:1-426` | `GGUF`, `SAFETENSORS`, `SAFETENSORS_INDEX`, `JSON`, `TORCH_ZIP`, `UNKNOWN` | Reads headers only (no weights). GGUF via `gguf_init_from_file(path, {true, nullptr})` (`no_alloc=true`); lazy tensor table `(name, dtype, shape)`; all KV types serialized to string (arrays capped at `4096` elements). Safetensors reads 8-byte little-endian length (capped at 1 GiB) + JSON header + `__metadata__` + tensors. JSON validated via streaming `nlohmann::json::sax_parse` (`index_probe`, lines `218-295`) extracting `weight_map` shard keys without building a DOM. | `gguf_tensor_exists()` (`kcpp_src/model_adapter.cpp:87-93`); diffusion/multimodal slot classifier `kcpp_classify_path()` (`otherarch/sdcpp/sdtype_adapter.cpp:1170-1360`). |
| **2. Python full binary dumper** (`dump_gguf_metadata`, `dump_safetensors_metadata`) | `koboldcpp.py:1747-1906` | GGUF v2+, Safetensors | Pure-Python `struct.unpack` parser reading up to 20 MB of GGUF (all 13 GGUF KV types, tensor names, dims, and 42 quant type names including `mxfp4`, `nvfp4`, `q1_0`); Safetensors reads 8-byte header size (capped at 100 MB) + full JSON metadata and tensor list. | CLI `--analyze <file>` and GUI Analyze button (`analyze_gguf_model`, `14013-14039`). Prints human-readable dump; does **not** feed launcher sizing! |
| **3. Python fast 16 KB raw-byte scanner** (`read_gguf_metadata`) | `koboldcpp.py:1907-1940` | GGUF only | Reads only the first `16,384` bytes after the 4-byte `GGUF` magic and runs `bytes.find()` for `.block_count`, `.attention.head_count_kv`, `.attention.key_length`, `.attention.value_length`, expecting a `uint32` type tag (`4`) followed immediately by a `uint32` value. | `extract_modelfile_params()` (`1942-1982`) → `autoset_gpu_layers()` (`1983-2070`). |

#### Important nuances and failure modes in KoboldCpp's probing
- **What `kcpp_classify_path` gets right (`otherarch/sdcpp/sdtype_adapter.cpp:1263-1360`)**: Instead of trusting filenames (which frequently misroute `mmproj`, T5/CLIP text encoders, VAEs, or standalone connectors), it opens the file with `kcpp_file_probe` and classifies by content:
  - GGUF `mmproj` detection checks `general.type in ("mmproj", "clip-vision")`, `metadata_has_prefix("clip.vision.")`, `clip.has_vision_encoder == "1"`, or non-empty `clip.projector_type` (`1328-1333`).
  - GGUF text encoder detection checks `token_embd.weight` or substring `embed_tokens.weight` (`1339-1340`).
  - Safetensors classification counts tensor-name prefixes across six buckets (`text_t5`, `text_clip`, `vision`, `llm`, `diffusion`, `vae`), identifies combined VLMs (`llm >= 3 && vision >= 3`), and recognizes standalone connectors by exact tensor set + shape (`1216-1304`).
  - Filename heuristics (`"mmproj" in basename`) are strictly a fallback when header probing fails (`1356-1359`).
- **What `read_gguf_metadata()` misses (`koboldcpp.py:1907-1940`)**:
  - Does **not** extract `context_length`, `embedding_length`, `expert_count` / `expert_used_count` (MoE), `general.file_type` / quant types, `tokenizer.chat_template`, or vision/audio projector metadata before launch.
  - **Fragility**: If metadata keys appear beyond byte `16,388` (e.g., when a model stores a long `tokenizer.chat_template` or large metadata strings ahead of architecture keys), or if a key is stored as `uint64`/`int32` instead of `uint32` (`type == 4`), `read_gguf_metadata()` returns `0` for those fields and silently degrades `autoset_gpu_layers()` to its coarse fallback formula (`fsize * csmul * 0.052`).
- **Post-load metadata**: Chat template (`handle.get_chat_template()`), EOS token text (`handle.get_eos_token_text()`), and actual multimodal capability (`handle.has_vision_support()`, `handle.has_audio_support()`) are only queried via C++ **after** `load_model()` succeeds (`koboldcpp.py:15348-15362`, `kcpp_src/expose.cpp:320-327, 371-381`).
- **Legacy GGML detection**: `kcpp_src/model_adapter.cpp:130-260` (`check_file_format`) still inspects legacy `0x67676d6c` magic bytes and vocabulary sizes to disambiguate GPT-J, GPT-2, NeoX, MPT, RWKV, and GGML v1–v3, driving retry loops in `kcpp_src/expose.cpp:46-181`.

---

### 2.3 Hardware & Backend Detection + Dynamic Library Dispatch

#### CPU SIMD detection (`old_cpu_check`, `simplecpuinfo.cpp`)
- `old_cpu_check()` (`koboldcpp.py:1466-1493`) only runs on x86_64/amd64 Linux and Windows (returns `-1` on ARM/macOS/other):
  - **Linux**: reads `/proc/cpuinfo` (lowercased) and checks substring presence of `'avx'` and `'avx2'`.
  - **Windows**: spawns the bundled 44-line C++ binary `simplecpuinfo.exe` (`kcpp_src/simplecpuinfo.cpp:9-43`), which runs `__cpuid(1)` (ECX bit 28 = AVX) and `__cpuidex(7, 0)` (EBX bit 5 = AVX2) and prints `{"avx":1, "avx2":1}` to stdout.
  - Return codes: `0` = AVX2 (uses `default` / `vulkan` / `cublas`), `1` = AVX only (sets `args.noavx2 = True` → `noavx2` / `vulkan_noavx2`), `2` = neither (sets `args.noavx2 = True; args.failsafe = True` → SSE3/SSSE3 `failsafe` / `vulkan_failsafe`), `-1` = non-x86 or undetermined.
- **Not runtime-dispatched**: AVX-512 is compile-time only (`CMakeLists.txt:29-31`, `OFF` by default; no AVX-512 check in `old_cpu_check()` or `simplecpuinfo.cpp`). ARM NEON is compile-time enabled on ARM targets (`Makefile:466-472`, `CMakeLists.txt:325-329`), not runtime-probed.

#### GPU & VRAM detection (`detect_memory_cu`, `detect_memory_vk`, `fetch_gpu_properties`)
- **NVIDIA CUDA (`koboldcpp.py:2077-2085`)**: runs `nvidia-smi --query-gpu=name,memory.total,memory.free --format=csv,noheader` (10s timeout). Stores up to 4 GPU names in `CUDevicesNames[0..3]`. **Does not probe CUDA compute capability (SM version) at runtime** — SM compatibility is handled at compile time via multi-arch fatbins (`LLAMA_ARCHES_CU11`: sm 35/50/61/75; `CU12`: 50/61/75/80; `CU13`: 75/80/86/89/120; `LLAMA_PORTABLE`: `-arch=all`, `Makefile:265-295`) and build-time toolkit matching in `koboldcpp.sh:93-129` (driver CUDA `>=12.8` → toolkit `12.8.0` for Blackwell SM 100/120 + Maxwell/Pascal/Volta; `11.x`/`12.0` → `11.4.0`; else `12.1.0`).
- **AMD ROCm/HIP (`koboldcpp.py:2086-2129`)**: fallback when `nvidia-smi` returns no devices; parses `rocminfo` line-by-line for `Marketing Name:`, `Device Type: ... GPU`, `Pool Info:`, `Segment: GLOBAL ... COARSE GRAINED`, and `Size: <N>(0x...) KB` → `vram_kb // 1024`. Note: `rocminfo` does not report *free* VRAM, so `FetchedCUfreeMem` stays empty on ROCm.
- **Multi-GPU minimum bug/quirk (`koboldcpp.py:2133-2144`)**: Both `detect_memory_cu` and `detect_memory_vk` cap probing at 4 GPUs and record `lowestcumem` / `lowestvkmem` — the **smallest single-GPU VRAM** rather than total VRAM or per-GPU maps — and line `2139` has a dead ternary (`(int(...)*1024*1024) if AMDgpu else (int(...)*1024*1024)`).
- **Vulkan (`koboldcpp.py:2151-2195`)**: runs `vulkaninfo --summary` to extract `deviceName` and `deviceType` (`VKIsDGPU[i] = 1` iff `PHYSICAL_DEVICE_TYPE_DISCRETE_GPU`). If any discrete GPU is found, runs full `vulkaninfo`, splits on `VkPhysicalDeviceMemoryProperties`, iterates all `memoryHeaps[`, and extracts `size = <bytes>` for heaps carrying `MEMORY_HEAP_DEVICE_LOCAL_BIT` within `[600 MB, 300 GB]`.
- **Apple Metal & Unified Memory**: Metal is compiled directly into `koboldcpp_default.so` on macOS (`Makefile:409-437`, copying `.metal` kernels into `kernels/`). `init_library()` sets `GGML_METAL_PATH_RESOURCES` if `<dir>/kernels` exists (`koboldcpp.py:1016-1019`). Python does **not** probe macOS unified memory capacity or `iogpu.wired_limit_mb`; instead `kcpp_main_process()` hardcodes `args.gpulayers = 200` on `sys.platform == "darwin"` (`koboldcpp.py:15216-15218`).
- **OpenCL / CLBlast & SYCL**: OpenCL/CLBlast is completely absent in v1.126.2 (zero runtime or build targets; `koboldcpp.sh:222` temporarily removes `ocl-icd` only so PyInstaller does not bundle it). SYCL appears only as a compile-time `#elif defined(GGML_USE_SYCL)` branch in `kcpp_src/kcpp_backend.cpp:123-124`.

#### Auto backend selection (`auto_set_backend_cli`, `koboldcpp.py:2221-2250`)
1. Runs `fetch_gpu_properties(True, True)` and `old_cpu_check()`.
2. Computes `eligible_cuda = (cpusupport < 1 and not is_oldpc_ver) or (cpusupport < 2 and is_oldpc_ver)`; downgrades CPU flags (`noavx2`, `failsafe`) if the CPU lacks AVX2/AVX.
3. Priority order:
   - **CUDA / hipBLAS**: if `eligible_cuda`, `MaxMemory[0] > 3.5 GB`, a CUDA/ROCm device name was found, and `koboldcpp_cublas` or `koboldcpp_hipblas` exists → sets `args.usecuda = ["normal", "mmq"]`.
   - **Vulkan**: else if any `VKIsDGPU[i] == 1` and a Vulkan shared library exists → sets `args.usevulkan = []`.
   - **CPU fallback**: else uses `koboldcpp_default` / `noavx2` / `failsafe`.

#### Dynamic library split & zero-toolkit-install shipping
To avoid duplicating all of `llama.cpp`, `sd.cpp`, `whisper`, `tts`, `music`, and `expose.cpp` inside every ISA/backend shared library, KoboldCpp v1.126.2 uses a **common + swappable backend** architecture (`Makefile:1147-1290`, `koboldcpp.py:959-1070`):

- **High-level shared library (`koboldcpp_common.{so,dll}`)**: contains all portable model adapters and the `extern "C"` C ABI (`kcpp_src/expose.{h,cpp}`).
- **Swappable ISA/backend variants**: `koboldcpp_default`, `koboldcpp_noavx2`, `koboldcpp_failsafe`, `koboldcpp_vulkan`, `koboldcpp_vulkan_noavx2`, `koboldcpp_vulkan_failsafe` — plus separate SPIR-V shader libraries (`koboldcpp_vulkan_shaders`, `koboldcpp_vulkan_noext_shaders`) so shaders aren't duplicated across Vulkan CPU-ISA variants.
- **POSIX dynamic binding (`Makefile:1195-1206`, `koboldcpp.py:1062-1067`)**: Every CPU/Vulkan variant is linked with the **same SONAME**: `-Wl,-soname,koboldcpp_backend.so`. `koboldcpp_common.so` links against `./koboldcpp_default.so` (recording `NEEDED koboldcpp_backend.so` and `-rpath '$ORIGIN'`). At runtime, Python loads the chosen variant first with `ctypes.CDLL(backend_path, mode=ctypes.RTLD_GLOBAL)`, then loads `koboldcpp_common.so`, whose dynamic dependency on `koboldcpp_backend.so` resolves to the already-loaded variant.
- **Windows PE forwarder routing (`Makefile:1149-1193`, `kcpp_src/packaging/backend_forwarder.awk`, `koboldcpp.py:1046-1061`)**: Because Windows PE loaders match DLL names strictly and lack ELF SONAME aliasing, the build uses `nm` + `backend_forwarder.awk` + `dlltool` to:
  1. Generate a fixed-name import library `koboldcpp_backend.dll.a` that `koboldcpp_common.dll` imports.
  2. Build a tiny forwarding DLL at `backend_routes/<variant_stem>/koboldcpp_backend.dll` for each variant whose export table forwards every symbol `foo=<variant_stem>.foo`.
  3. At runtime, Python adds `backend_routes/<variant_stem>` via `os.add_dll_directory()`, preloads `<variant_stem>.dll` by absolute path (Windows 7 compatibility), loads the route forwarder DLL, and finally loads `koboldcpp_common.dll` — no runtime file renaming or copying required.
- **Monolithic GPU exceptions**: `koboldcpp_cublas.{so,dll}` and `koboldcpp_hipblas.{so,dll}` remain monolithic (`koboldcpp.py:1038-1041`), bundled directly with CUDA runtime DLLs (`cublas64_12.dll`, `cublasLt64_12.dll`, `cudart64_12.dll`, or CUDA 11 equivalents in `make_pyinstaller_cuda_oldpc.bat`, plus MSVC CRT DLLs) on Windows, and `rocblas/` + `libamd_comgr.so` on Linux ROCm (`koboldcpp.sh:17-54, 226-230`).
- **Cross-CRT environment propagation (`koboldcpp.py:1188-1241`, `expose.cpp:491-499`)**: `set_backend_props()` sets `CUDA_DEVICE_ORDER=PCI_BUS_ID` (also set at line 13 before any imports), sets `CUDA_VISIBLE_DEVICES`/`HIP_VISIBLE_DEVICES` when single-GPU mode has no `--tensor_split`, and calls C++ `handle.set_environment_variable()` (`_putenv_s` on Windows, `setenv` on POSIX) to set `GGML_VK_VISIBLE_DEVICES` and `GGML_VK_ENABLE_MEMORY_PRIORITY=1` directly inside the loaded library's C runtime.
- **C++ backend abstraction (`kcpp_src/kcpp_backend.{h,cpp}`)**: `kcpp_backend_check(name_list, backend)` tests `|`-separated prefixes (`cuda|rocm`, `metal|mtl`, `blas|cuda|rocm|vulkan|sycl`), defaulting to compile-time `#if defined(GGML_USE_*)` unless `KCPP_BACKEND_DYNAMIC` is set to non-zero, in which case it queries `ggml_backend_dev_by_type()` (`GPU` → `IGPU` → `CPU`).

---

### 2.4 Automatic GPU Layer Offloading, VRAM Overhead & Multi-GPU Sizing

KoboldCpp uses a **two-stage sizing pipeline**: a Python heuristic that estimates auxiliary model VRAM taxes and computes a fallback layer count, followed by `llama.cpp`'s native dry-run allocator (`common_fit_params`) inside C++.

#### Stage 1: Python heuristic & auxiliary-model VRAM tax (`koboldcpp.py:1942-2070, 15212-15248`)
When `--gpulayers -1` (default) is active on a non-macOS GPU backend and `MaxMemory[0] > 0`:
1. **Live used VRAM & base reserve (`1985-1992`)**:
   - `usedmem = MaxMemory[0] - MaxFreeMemory[0]` (prints a warning once if `usedmem > 2.5 GiB`).
   - `reservedmem = max(1.25 GiB, 0.5 GiB + usedmem)`.
2. **Multipart GGUF size scaling (`2002-2010`)**: If the filename contains `-00001-of-00`, `fsize` is multiplied by `total_parts` (assuming equal shard sizes; emits a warning that estimates may be inaccurate).
3. **Co-hosted auxiliary model taxes (`2012-2047`)**: Split into `calulated_gpu_overhead` (passed into C++ AutoFit as `autofit_tax_mb = int(args.autofitpadding) + int(calulated_gpu_overhead / 1024 / 1024)` at line `2331`, where `default_autofit_padding = 1024` MiB) and `unsubmitted_overhead` (used only in Python's fallback formula because C++ estimates `mmproj` and `draft` natively):
   - **Image diffusion (`sdmodel`)**: if file `> 5 GiB` (SDXL-class), `(9 - 1.5 * sdquant) GiB` (`9 / 7.5 / 6 GiB` for quant `0/1/2`); elif `> 512 MiB` (SD1.5-class), `(4.25 - 0.5 * sdquant) GiB` (`4.25 / 3.75 / 3.25 GiB`).
   - **Whisper / STT (`transcribemodel` + `transcribealigner`)**: if `> 10 MiB`, `max(350 MiB, 1.5 * size)`.
   - **MMProj (`mmproj`, unsubmitted)**: if `> 10 MiB`, `max(350 MiB, 1.5 * size)`.
   - **Draft model (`draftmodel`, unsubmitted)**: if `> 10 MiB`, `1.6 * size + 150 MiB`.
   - **TTS (`ttsmodel`, only when `--ttsgpu`)**: if `< 1 GiB` (e.g., OuteTTS), `max(600 MiB, 3.0 * size)`; else `max(600 MiB, 150 MiB + 1.3 * size)`.
   - **Embeddings (`embeddingsmodel`, only when `--embeddingsgpu`)**: if `> 10 MiB`, `max(350 MiB, 1.5 * size)`.
   - **Music (`musicllm`, `musicdiffusion`, `musicvae`)**: `LLM = 1.1 * size + 400 MiB`, `DiT = 1.1 * size + 400 MiB`, `VAE = 1.1 * size`; summed normally, or `max(oh1, oh2, oh3)` when `--musiclowvram` is set (since models unload between phases).
   - Available memory becomes `mem = max(0, gpumem - calulated_gpu_overhead - unsubmitted_overhead)`.
4. **KV-cache & batch-size layer formula (`2049-2067`)**:
   - Context multiplier: `csmul = cs/4096` if `cs >= 8192`, `1.8` if `cs > 4096`, `1.2` if `cs > 2048`, else `1.0`.
   - **Without GGUF metadata** (`ggufmeta is None` or `layers == 0`): `layerlimit = min(200, int((mem - usedmem) / (fsize * csmul * 0.052)))`.
   - **With GGUF metadata** (`layers`, `headcount = head_count_kv`, `headkvlen = max(key_len, val_len) or 128`):
     - `batch_factor = 1.0 if bbs <= 512 else 1.2`
     - `ratio_base = (mem - usedmem) / (fsize * csmul * 1.6 * batch_factor)`
     - `fattn_discount = 1.0` *(source-verified: FlashAttention discount is hardcoded to `1.0` — i.e., currently a no-op in the Python formula!)*
     - `mem1 = layers * (4 if bbs <= 512 else bbs / 128) * headkvlen * cs * fattn_discount * 4 * 1.45`
     - `mem2 = layers * headcount * headkvlen * cs * fattn_discount * 4 * 1.15`
     - `ratio = max(ratio_base, (mem - reservedmem - mem1) / (fsize + mem2))`
     - `layerlimit = min(int(ratio * layers), layers + 1)`; clamped to `0` if `layerlimit <= 2`.

#### Stage 2: Native C++ `llama.cpp` AutoFit (`koboldcpp.py:15240-15245`, `kcpp_src/gpttype_adapter.cpp:3782-3871`, `common/fit.cpp:58-1013`)
- Whenever `--gpulayers -1` was used and the user did **not** specify `--tensor_split`, `--overridetensors`, `--moecpu`, or `--ffncpu`, Python automatically enables `args.autofit = True` (`autofitpadding = 1024` MiB). If `--autofit` was explicitly forced by the user, Python zeroes out `overridetensors`, `moecpu`, and `ffncpu` (`15225-15229`).
- Inside `gpttype_adapter.cpp:3782-3871`:
  1. Calls `kcpp_backend_hip_initialize()` so ROCm memory queries work cleanly.
  2. If `mmproj` is on GPU (`!inputs.mmproj_cpu`), calls `mtmd_get_memory_usage(mmproj_filename, ctx_mtmd_params).backend_mem_usage` (`3787-3805`) for exact per-device vision/audio projector reserves.
  3. If a draft model or `--usemtp` is enabled, calls `estimate_draft_autofit_tax_mb()` (`581-710, 3808-3830`) — notably matching `n_outputs_max = max(1, n_seq_max)` so MTP draft compute buffers are not over-reserved by ~2 GB on large-vocab models like Gemma (`703`).
  4. Initializes `fit_params_target` to `1 GiB` per device (`3781`), then sets `fit_params_target[0] = taxmb * 1024 * 1024` (`3851`). **Subtle multi-GPU asymmetry**: auxiliary model taxes (SD/Whisper/TTS/embeddings/music/draft) are only added to device `0`'s reserve margin; secondary GPUs retain the fixed `1 GiB` reserve.
  5. Calls `common_fit_params(...)` (`common/fit.cpp:58-160, 987-1013`), which:
     - Loads the model with `no_alloc = true, load_mode = LLAMA_LOAD_MODE_NONE` and constructs a dry-run `llama_context` (`fit.cpp:70-83`).
     - Queries real per-device free/total memory via `ggml_backend_dev_memory()` and exact `model`, `context` (KV cache, respecting `quant_k`/`quant_v`, SWA, FlashAttention, and `n_seq_max`), and `compute` graph buffer sizes via `llama_get_memory_breakdown()` (`88-145`).
     - Iteratively solves per-device `n_gpu_layers`, `tensor_split`, and **sub-layer overflow tensor overrides** (`LAYER_FRACTION_ATTN`, `LAYER_FRACTION_UP`, `LAYER_FRACTION_GATE`, `LAYER_FRACTION_MOE` at `fit.cpp:20-26, 940-968`) — keeping attention/shared weights on GPU while spilling MoE experts or dense FFN projections of overflowing layers to CPU.
  6. **Fallback behavior**: If `common_fit_params` returns failure/error (for example, `SPLIT_MODE_TENSOR` is explicitly unsupported by `common_fit_params` and throws `common_params_fit_exception` at `common/fit.cpp:270`), `gpttype_adapter.cpp:3865-3870` reverts cleanly to `original_model_params` / `original_ctx_params` (which still carry Python's Stage 1 `autoset_gpu_layers` estimate).

#### Explicit MoE, FFN, KV-cache, and multi-GPU controls
- `--moecpu N` (`gpttype_adapter.cpp:3693-3710`): when `ggml_backend_dev_count() > 1`, appends regex overrides `blk\.<i>\.ffn_(up|down|gate|gate_up)_(ch|)exps=CPU` for `i in 0..N-1` (capped at 200 in Python at `koboldcpp.py:2366`).
- `--ffncpu N` (`gpttype_adapter.cpp:3711-3728`): appends `blk\.<i>\.ffn_(up|down|gate)\.=CPU` for dense FFN offload.
- `--overridetensors` (`gpttype_adapter.cpp:3729-3770`): comma-separated `<regex>=<buffer_type>` entries validated against `ggml_backend_dev_buffer_type()` names.
- `--moe-cache-mib` (`koboldcpp.py:16051`, `gpttype_adapter.cpp:3540`): experimental GPU cache in MiB for CPU-resident MoE experts, split across GPUs like layers (zeroed on guidance/MTP sub-contexts to prevent double allocation at `997, 3990`).
- `--lazy-mode auto|on|off` (`koboldcpp.py:16050`, `gpttype_adapter.cpp:3539`): on-demand reading for large architecture-marked tensors (e.g., Qwen PLE embeddings > 4 GiB).
- `--splitmode` (`koboldcpp.py:10060-10069`): `layer` (`1`) or `tensor` (`3`); legacy `row` (`2`) was removed and prints a warning before mapping to `tensor` (`3`).
- `--quantkv` (`koboldcpp.py:2308-2327`): supports `f16`, `bf16`, `q8_0`, `q5_1`, `q4_0`; if `--noflashattention` is set, only K cache is quantized (except `bf16`) and a prominent warning is logged.
- **Post-load OOM handling**: There is **no** in-process OOM retry loop after `llama_model_load_from_file()` fails (`gpttype_adapter.cpp:3873-3878` returns `FAIL` → `koboldcpp.py:15344-15346` exits with code 3). Recovery only exists at the process level in `--admin` mode, where the parent manager catches child exit during `fault_recovery_mode` and relaunches `original_args` (`koboldcpp.py:14572-14593`).

---

### 2.5 Packaging, Distribution, Process Lifecycle & Deployment

#### Packaging & distribution scripts
- **Windows PyInstaller (`make_pyinstaller.bat`, `make_pyinstaller_cuda.bat`, `make_pyinstaller_cuda_oldpc.bat`)**:
  - Builds a nested `--onedir` helper (`koboldcpp-launcher.exe` with runtime hook `tools/kcpplauncherhook.py` that adds `<_MEIPASS>/pyds` to `sys.path`), then embeds it inside a `--onefile` executable (`koboldcpp.exe`, `koboldcpp-nocuda.exe`, `koboldcpp-oldpc.exe`) along with `customtkinter`, `jinja2`, `psutil`, `simplecpuinfo.exe`, `aria2c-win.exe`, `kcpp_adapters/`, `embd_res/` (compressed HTML UIs), `backend_routes/` (PE forwarders), all variant DLLs, CUDA 12 (or CUDA 11 for `oldpc`) runtime DLLs, MSVC CRT DLLs, and `vendor_licenses/`.
  - `--unpack <dir>` (`unpack_to_dir`, `koboldcpp.py:1497-1560`) lets users extract the `--onefile` bundle into a permanent directory (relocating `.pyd` files into `pyds/` or `_internal/pyds/` for PyInstaller 6) to avoid cold-start extraction overhead on every launch.
  - `delete_old_pyinstaller()` (`koboldcpp.py:13838-13863`) sweeps orphaned `_MEI*` temp folders older than 4 hours containing KoboldCpp markers.
- **Linux PyInstaller & reproducible build bootstrap (`make_pyinstaller.sh`, `koboldcpp.sh`)**:
  - `koboldcpp.sh:1-246` downloads `micromamba 1.5.3` (`linux-64` or `linux-aarch64`), probes `nvidia-smi` / `rocminfo`, selects CUDA `12.8.0`/`12.1.0`/`11.4.0` or `rocm`, provisions an isolated conda env (`conda/envs/linux`), runs `make LLAMA_VULKAN=1 LLAMA_CUBLAS=1|LLAMA_HIPBLAS=1 LLAMA_USE_BUNDLED_GLSLC=1`, and in `dist` mode locates `rocblas/` + `libamd_comgr.so` (`kcpp_find_rocm_data`, `17-54`), temporarily uninstalls `ocl-icd` (with an `EXIT` trap to restore it), and emits portable `--onefile` Linux binaries (`koboldcpp-linux-x64-cuda*`, `-nocuda`, `-rocm`).
- **Build systems (`Makefile`, `CMakeLists.txt`)**:
  - `Makefile` is the canonical multi-platform build system (Linux, macOS with Accelerate/Metal, FreeBSD/NetBSD/OpenBSD, Haiku, MinGW Windows, Android Termux); `CMakeLists.txt:1-8` explicitly warns it is **only** for Visual Studio Windows cuBLAS builds (`CMAKE_WINDOWS_EXPORT_ALL_SYMBOLS`).
- **Android / Termux (`android_install.sh`)**: interactive Termux bootstrapper installing `openssl`, `wget`, `git`, `python`, cloning KoboldCpp, compiling CPU-only `make -j 2`, and optionally downloading `gemma-3-1b-it-Q4_K_M.gguf`.
- **Docker, Colab & CI release workflows**: `examples/docker-reference/` (`docker-compose.yml` requires `security_opt: [apparmor:unconfined]`, and `docker-helper.sh` enables a Cloudflare tunnel by default unless `KCPP_DONT_TUNNEL=true`), `colab.ipynb` (hosted GPU notebook launcher), and GitHub Actions release workflows including `.github/workflows/kcpp-build-release-win-arm64.yaml` and `kcpp-build-release-linux-cu13.yaml`.

#### Process lifecycle, hot-swapping, router mode, and autoswap
- **Single-process vs. Admin Supervisor (`koboldcpp.py:14543-14689`)**:
  - Without `--admin`, `kcpp_main_process()` runs directly in-process.
  - With `--admin`, `main()` creates a `multiprocessing.Manager().dict` (`global_memory`) and spawns `kcpp_main_process` as a daemon `multiprocessing.Process`. Because unloading C++ global singletons cleanly in-process is unreliable, **every model swap terminates the worker (`kcpp_instance.terminate(); join(10)`) and spawns a fresh worker process**.
  - Config layering on reload (`14647-14669`): `default_args` ← `baseconfig` (CLI `--baseconfig` or per-request `baseconfig`) ← target `.kcpps`/`.kcppt`/`.gguf`, with strict `os.path.commonpath([admindir, target]) == admindir` directory-jail enforcement (`8744-8758, 14621-14629`) and Bearer auth via `--adminpassword` (`header_password_matches`, `6163-6170`).
  - **Fault recovery (`14566-14593`)**: During reload, `fault_recovery_mode = True` until the new worker sets `global_memory["load_complete"] = True`. If the worker dies before completing load, the parent automatically relaunches `original_args`.
  - **Idle auto-unload (`admin_idle_timeout_expired`, `6155-6161, 14598-14613`)**: When `--adminunloadtimeout > 0`, `load_complete == True`, `active_requests == 0`, no restart is pending, and `(now - last_active_timestamp) > timeout`, the manager automatically transitions the worker to `unload_model` (or `swapReqType = "nomodel"` in autoswap mode), setting `triggered_sleeping = True`.
- **Router proxy (`--routermode`, `KcppProxyHandler`, `koboldcpp.py:6175-6460, 14509-14533`)**:
  - Moves the worker to an internal free port in `15001..15010` and binds `KcppProxyHttpServer` on the public port (`5001` or `--port`).
  - Under `proxy_reload_lock`, inspects authenticated `POST` requests to completion/chat/wake paths: if the JSON `"model"` field differs from `current_model` and is in `get_current_admindir_list()` (or if the worker is auto-unloaded/sleeping), the proxy issues `POST /api/admin/reload_config`, sleeps 3 s, polls `GET /api/v1/info/version` every 0.5 s up to `--reqtimeout` (`wait_for_upstream_ready`, `6188-6210`), and then forwards and streams the client request.
  - While the worker is reloading/down, returns an auto-refreshing `502` HTML splash page (`6343-6383`).
- **Multi-modality single-config Autoswap (`--autoswapmode`, `koboldcpp.py:6282-6335, 14769-14915`)**:
  - Classifies incoming endpoints into six families (`text`, `stt`, `tts`, `embed`, `music`, `image`).
  - `disableSwappedFieldsInConfig()` (`14818-14836`) measures each family's combined on-disk size (`getAutoswapModelSize`): any family `<= --autoswapthreshold` (default `256 MB`) stays resident alongside the active heavy family, while heavy inactive families have their paths blanked before worker startup — while `kcpp_main_process` preserves advertised capabilities (`textName`, `imageName`, `sttName`, etc.) so clients still see all configured modalities as available.
- **Single-instance port handoff (`--singleinstance`, `14521-14531, 15190-15200`)**: Before binding, if the port is already in use, posts to `http://localhost:<port>/api/extra/shutdown` to politely stop the prior instance.
- **TLS & Remote Tunneling**:
  - `--ssl cert.pem key.pem` validates the PEM pair up front with `password=lambda: ""` (fails fast if encrypted, `create_server_ssl_context`, `6429-6442`), terminating TLS at `KcppProxyHttpServer` when `--routermode` is active or directly on dual-stack IPv4/IPv6 sockets (`RunServerMultiThreaded`, `9819-9909`, 40 daemon threads).
  - `--remotetunnel` (`setuptunnel`, `13581-13684`) and standalone polyglot `Remote-Link.cmd` auto-download `cloudflared` from GitHub latest releases, scrub PyInstaller's `LD_LIBRARY_PATH` on Linux (`13610-13612`), launch `cloudflared tunnel --url`, and parse the ephemeral `https://*.trycloudflare.com` URL from stderr.

#### Single-executable portability trade-offs
- **Strengths**: Zero system dependencies; works on locked-down machines without root/sudo, compilers, or CUDA toolkits; one file to distribute; built-in `--unpack` escape hatch.
- **Costs**: Very large binary sizes (hundreds of MB to >1 GB for CUDA/ROCm builds); cold-start extraction latency into `/tmp/_MEI*`; orphaned temp directory cleanup hazards (`delete_old_pyinstaller`); `LD_LIBRARY_PATH` pollution when spawning external binaries (`zenity`, `cloudflared`, terminal emulators in `koboldcpp.py:9935, 9981, 13611, 14141-14151`); Windows antivirus false positives on self-extracting PyInstaller stubs; and coarse coupling of all modalities into one monolithic process image.

---

## 3. Comparison with Theseus's current local LLM launching infrastructure

### 3.1 Side-by-side capability matrix

| Dimension | KoboldCpp (`v1.126.2`) | Odysseus-Theseus (`dev` @ `2bfb90e`) |
|---|---|---|
| **Launch target model** | Single local node (plus llama.cpp RPC GPU workers). | Local container/host **and** multi-host remote SSH (Linux, macOS, Windows PowerShell, Termux) (`services/hwfit/hardware.py:35-58`, `routes/cookbook_routes.py:1852-1960`). |
| **Supported inference engines** | Bundled `llama.cpp` (+ `sd.cpp`, `whisper`/Audio.cpp, `tts.cpp`/Qwen3-TTS, `acestep`/YuE2) via in-process `ctypes`. | Out-of-process `vLLM`, `SGLang`, `llama-server`, `llama-cpp-python`, `Ollama` (native + Docker sidecar), `MLX`, `Diffusers` (`routes/cookbook_helpers.py:635-640`, `static/js/cookbook.js:486-547`). |
| **Launch spec ownership** | Server-owned CLI/JSON schema (`.kcpps`/`.kcppt`) with `CLI > config > defaults` and `protected_args`. | **Browser-assembled shell command strings** (`static/js/cookbook.js:664-920`) sent as `ServeRequest.cmd` (`routes/cookbook_helpers.py:1885-1897`), then lexed/validated/patched on server (`cookbook_helpers.py:635-1436`, `cookbook_routes.py:1713-1724`). Agents can only replay saved `cmd` or presets (`src/builtin_actions.py:3512-3540`). |
| **Pre-load model file probing** | C++ `kcpp_file_probe` (GGUF/Safetensors/index/JSON/ZIP) + Python `--analyze` full GGUF/Safetensors parser + 16 KB fast GGUF scan. | `_inspect_model_path()` (`routes/hwfit_routes.py:168-211`) **only** checks `test -d`, reads first 240 lines of `config.json`, and sums file sizes via `find`. Zero binary GGUF or Safetensors header parsing. |
| **Hardware detection** | `nvidia-smi` (total+free), `rocminfo` (total), `vulkaninfo` (dGPU + device-local heaps), `/proc/cpuinfo` & `simplecpuinfo.exe` (AVX/AVX2). No Apple RAM probe, no SM/gfx family, min-GPU VRAM cap at 4 GPUs. | `nvidia-smi` (total only in `hardware.py:95`; free+processes in `/api/cookbook/gpus`), NVIDIA GB10 unified memory (`146-171`), AMD `/sys/class/drm` + `classify_amd_gfx` RDNA/CDNA (`186-314`), Apple Silicon `sysctl` + `iogpu.wired_limit_mb` + GPU core count (`317-424`), Windows PowerShell/WMI (`576-696`), container visibility warnings (`715-799`), homogeneous GPU pool grouping (`61-89`). **Missing**: general/Windows Vulkan detection, CPU SIMD flags, free VRAM in `hwfit`, thread-safe probe state. |
| **VRAM & layer auto-sizing** | Stage 1 Python heuristic with live `usedmem` + co-hosted auxiliary taxes → Stage 2 native `llama.cpp` `common_fit_params` dry-run allocator (exact per-device layers, `tensor_split`, sub-layer MoE/FFN overflow). | `services/hwfit/models.py` (`pb * bpp + 8e-6 * active_b * ctx + 0.5 GB`) + `services/hwfit/profiles.py` (Quality/Balanced/Speed profiles computing `--n-cpu-moe`, KV quant, ctx clamp; hardcoded `0.6 GB` buffer + `0.4/1.1 GB` slack; layer count guessed as 32/40/48/64 when absent). Multi-GPU GGUF blocked in `fit.py:497-549`. |
| **Binary provisioning** | Single-executable precompiled multi-backend bundles (zero SDK/compiler needed). | Prebuilt GitHub Release download for x86_64 Linux `llama-server`, else `sudo -n apt/pacman/dnf` + 5+ min CMake source compile (`cookbook_helpers.py:1492-1676`); remote Windows falls back to `pip install llama-cpp-python[server]` (`cookbook_routes.py:1871-1877`). |
| **Process lifecycle & readiness** | Parent supervisor (`--admin`), HTTP readiness probe (`/api/v1/info/version`), idle auto-unload (`--adminunloadtimeout`), crash rollback (`fault_recovery_mode`), transparent router/autoswap proxy. | Tmux pane (POSIX) or detached PowerShell (Windows); readiness/phase scraped via regex on tmux scrollback (`_parse_serve_phase`, `cookbook_helpers.py:1900-1955`); scheduled hard-stop loop (`src/cookbook_serve_lifecycle.py`) shells out to `/api/shell/exec` (`tmux kill-session`); no idle auto-unload or autoswap router; Cookbook tasks/presets stored as browser-synced JSON blob with anti-wipe/race guards (`cookbook_routes.py:3177-3296`). |
| **Security & authority** | Bearer `--password` / `--adminpassword` (plain `==`), `admindir` jail, `protected_args`, `onready` blocked by default. | Admin-gated routes, strict command allowlist + interpreter inline-exec rejection (`cookbook_helpers.py:835-1024`), one-use SHA-256 payload-bound capabilities for agent-initiated local launches (`src/agent_runtime/local_model_control.py:1-110`). |

### 3.2 Concrete strengths Theseus must preserve

1. **Out-of-process engine isolation**: Running inference servers as separate OS processes (local or remote over SSH) keeps the Odysseus control plane immune to GPU driver hangs, CUDA OOMs, and C++ segfaults, and allows concurrent models across different engines (vLLM + llama.cpp + Diffusers).
2. **Server-side authority & capability model**: `src/agent_runtime/local_model_control.py` binds every agent-initiated local download/serve to a one-use, 60-second, SHA-256 payload-digested capability on loopback — strictly stronger than KoboldCpp's static Bearer tokens.
3. **Rich hardware classification where it exists**: Homogeneous GPU pooling (`_group_gpus`), AMD RDNA vs. CDNA routing (`classify_amd_gfx`), Apple Silicon unified-memory working-set tiers + `iogpu.wired_limit_mb` + GPU-core bandwidth modeling, NVIDIA GB10 unified-memory handling, Docker container-visibility warnings (`container_no_gpu_visible`), and per-process GPU occupancy in `/api/cookbook/gpus` are all genuinely superior to KoboldCpp's Python detection.
4. **Structured multi-profile recommendations**: `services/hwfit/profiles.py`'s Quality / Balanced / Speed tradeoff generation (explicitly separating Download mode vs. Serve mode for fixed on-disk GGUFs) is a clean UX/API concept that KoboldCpp lacks (KoboldCpp produces only one auto-fitted configuration).

### 3.3 Concrete gaps, bugs, and brittle areas observed in Theseus source

1. **Frontend-owned serve command construction (`static/js/cookbook.js:462-920`, Audit Item 7)**:
   - Backend selection (`_detectBackend`), tool-call parser selection (`_detectToolParser`), env/venv prefixes, GPU env-var prefixes, and all engine CLI flags are assembled in browser JS, then validated and partially rewritten in Python (`routes/cookbook_routes.py:1713-1724`, `routes/cookbook_helpers.py:635-1436`).
   - Concrete drift already visible in source: `static/js/cookbook.js:531-536` has a comment stating *"Apple Silicon (Metal) → llama.cpp (GGUF)"*, while line `535` returns `{ backend: 'mlx', label: 'MLX' }`.
   - Agents and scheduled tasks (`src/builtin_actions.py:3512-3540`) cannot construct a serve launch from structured fields (model, quant, ctx, gpu_ids, backend); they can only replay a saved preset or raw `cmd`.
2. **No binary GGUF or Safetensors probing (`routes/hwfit_routes.py:168-211, 358-450`)**:
   - `_inspect_model_path()` requires `test -d <path>` and `config.json`. Passing a direct `.gguf` file path fails `test -d`; passing a GGUF folder without `config.json` fails with `"config.json not found"`.
   - For any GGUF not present in the HF catalog (or with a non-matching local filename), `/api/hwfit/profiles` returns `"profiles": [], "error": "model not in catalog"` (`412-420`).
   - Even for cataloged GGUFs, `services/hwfit/profiles.py:67-82` guesses layer counts from four parameter buckets (`32/40/48/64`) and estimates KV cache with a flat `8e-6 GB / active-B / token` (`models.py:91, 209`), which can diverge significantly across GQA/MQA/MLA architectures (e.g., Qwen3 vs. Gemma vs. DeepSeek MLA vs. SWA models).
   - Multimodal `mmproj` discovery relies on a shell `find mmproj-*.gguf` pattern (`cookbook_helpers.py:659`, `cookbook.js:887`) rather than verifying GGUF header metadata (`clip.vision.*` / `general.type == "mmproj"`).
3. **Thread-safety bug in `services/hwfit/hardware.py:21-24, 809-923`**:
   - `_remote_host`, `_remote_port`, `_remote_platform`, and `_last_gpu_error` are **mutable module-level globals** assigned and cleared around `detect_system()`. Because `GET /api/hwfit/system` and `GET /api/hwfit/models` are synchronous FastAPI routes executed in the ASGI threadpool, concurrent requests targeting different hosts (e.g., local + remote SSH) can race and corrupt `_remote_host` mid-probe!
4. **Hardware detection blind spots (`services/hwfit/hardware.py`)**:
   - **Windows non-NVIDIA GPUs**: `_detect_windows()` (`611-632`) reads WMI/registry VRAM for AMD/Intel GPUs but hardcodes `$r.gpu_backend = 'cpu_x86'`, discarding GPU acceleration entirely on Windows Radeon/Arc boxes instead of probing Vulkan.
   - **Linux Vulkan-only non-AMD hosts**: `vulkaninfo` is only checked inside `_detect_amd()` (`302`) for PCI vendor `0x1002`. Intel Arc / integrated Vulkan GPUs or NVIDIA hosts without `nvidia-smi` are never probed for Vulkan.
   - **No live free-VRAM awareness in `hwfit`**: `_detect_nvidia()` (`95`) queries only `memory.total,name` (never `memory.free`), even though `/api/cookbook/gpus` (`cookbook_routes.py:2938`) already queries `memory.free` and running compute processes. As a result, `fit.py` and `profiles.py` size models as if 100% of VRAM is free and ignore co-hosted services (TTS, STT, embeddings, diffusion, or another LLM).
   - **No CPU SIMD probing**: Neither `hardware.py` nor `cookbook_helpers.py` checks AVX/AVX2/AVX-512 support when selecting prebuilt binaries or recommending CPU-only serves.
5. **Contradictory multi-GPU GGUF handling (`services/hwfit/fit.py:497-508, 533-549` vs. `static/js/cookbook.js:869-874`)**:
   - `fit.py` explicitly comments *"GGUF models can't be sharded across GPUs — use single GPU VRAM"* and drops non-targeted GGUF rows whenever `gpu_count >= 2`, even though `llama-server` (and KoboldCpp) natively support multi-GPU `--split-mode layer/tensor` and `--tensor-split` — flags that `cookbook.js:869-874` already generates!
6. **Fragile `llama.cpp` provisioning & Windows fallback (`routes/cookbook_helpers.py:1492-1676`, `routes/cookbook_routes.py:1871-1877`)**:
   - Prebuilt `llama-server` fetching only handles `x86_64` Linux and relies on grepping GitHub API JSON with `cut`/`grep`; fallback compiles from source inside tmux (failing without passwordless `sudo` or matching `libcudart`).
   - Remote Windows falls back to `pip install llama-cpp-python[server]` (frequently building CPU-only wheels or lagging behind modern GGUF architectures/Jinja templates).
7. **Brittle lifecycle, readiness, and state sync**:
   - `_parse_serve_phase()` (`cookbook_helpers.py:1900-1955`) infers readiness by regex-matching tmux pane output (`Application startup complete`, `Ollama API ready`, HTTP access logs) — which misses `llama-server` startup banners until an HTTP request happens and breaks if log formatting changes.
   - `src/cookbook_serve_lifecycle.py:81-122` stops scheduled serves by POSTing `tmux kill-session` to `/api/shell/exec` (not a dedicated `/api/model/stop` route) and has no idle-timeout auto-unload.
   - `routes/cookbook_routes.py:3177-3296` stores Cookbook tasks/presets as a browser-posted blob requiring multi-layer anti-wipe, race-window, and anti-poisoning guards (Audit Item 30).
   - `endpoint_registration.py:183` sets `supports_tools = True` only when `--enable-auto-tool-choice` is literally in `req.cmd` (vLLM/SGLang flag), leaving `supports_tools = None` for `llama-server` (`--jinja`) and Ollama (Audit Item 18).

---

## 4. What Theseus can gain

### 4.1 Integrate as a backend / launcher target

Adding **KoboldCpp** as an optional external Cookbook serving backend alongside `llama-server`, `vLLM`, `SGLang`, `Ollama`, and `MLX` aligns directly with Theseus's constraint *"Prefer external harness adapters over wholesale source incorporation where practical"*:

- **Why KoboldCpp is a strong optional target**:
  1. **Zero-compile GGUF runtime on hard platforms**: On Windows (CUDA 12, CUDA 11 old-PC, Vulkan, CPU) and AMD RDNA / Vulkan-only / no-sudo Linux hosts where `llama-server` compilation or `llama-cpp-python` wheels fail, a single prebuilt `koboldcpp` binary provides immediate GPU-accelerated GGUF serving without CUDA/ROCm/Vulkan SDK installation.
  2. **First-class OpenAI, Anthropic, and Ollama API compatibility**: KoboldCpp exposes `/v1/chat/completions`, `/v1/completions`, `/v1/responses`, `/v1/models`, `/v1/embeddings`, `/v1/audio/transcriptions`, `/v1/audio/speech`, `/v1/images/generations`, `/v1/messages`, and `/api/chat` out of the box (`koboldcpp.py:15704-15716`) — meaning Odysseus's existing OpenAI-compatible `ModelEndpoint` and image/audio clients can talk to it with zero protocol translation.
  3. **Built-in `--autofit` + `--moecpu` + `--ffncpu` + `--moe-cache-mib` + `--jinja`**: Offloads the hardest per-model layer/VRAM fitting decisions to KoboldCpp's native `common_fit_params` + auxiliary tax layer when desired.
  4. **Optional single-host multi-modal sidecar**: For resource-constrained single-GPU boxes, a single KoboldCpp process launched with `--autoswapmode --autoswapthreshold 256` can host LLM + embeddings + Whisper + TTS + SD without OOMing VRAM.
- **Concrete integration seams in Theseus** (should be built on top of a server-owned launch spec rather than adding more JS string building):
  - Allowlist `koboldcpp` / `koboldcpp.exe` (and/or `koboldcpp-linux-*`) in the server-owned launch spec builder (`services/cookbook/launch_spec.py`) and `_SERVE_CMD_ALLOWLIST` (`routes/cookbook_helpers.py:635`).
  - Support KoboldCpp's default port `5001`, `--port`, `--host`, `--contextsize`, `--gpulayers -1` (auto + autofit), `--moecpu`, `--quantkv`, `--jinja`, `--mmproj`, `--skiplauncher`, and `--password` (if bound non-loopback).
  - Add readiness probing against `GET /api/v1/info/version` (or `/v1/models`) and register `supports_tools = True` when `--jinja` is enabled in `routes/cookbook/endpoint_registration.py`.
  - **Caveat**: KoboldCpp is *not* a replacement for `vLLM`/`SGLang` (high-throughput multi-GPU tensor-parallel AWQ/FP8/BF16 serving) or `MLX` (native Apple Silicon MLX weights). Its sweet spot is GGUF serving on consumer GPUs, Windows, AMD RDNA/Vulkan, and single-node all-in-one deployments.

### 4.2 Adopt / port patterns or algorithms (clean-room implementation in Theseus)

These patterns transfer cleanly into Theseus's own Python services **even if KoboldCpp is never added as a serving binary**:

1. **Pure-Python GGUF + Safetensors Binary Header Prober (`services/hwfit/model_probe.py`)** *(High value, Small-Medium effort)*:
   - **Port the algorithm, not the C++ code**: Implement a bounded, read-only pure-Python prober combining:
     - KoboldCpp's full binary GGUF v2/v3 KV + tensor-table parser (`dump_gguf_metadata`, `koboldcpp.py:1747-1869`, reading only header bytes up to e.g. 20 MB, skipping weight data).
     - Bounded Safetensors JSON header parsing (`dump_safetensors_metadata`, `koboldcpp.py:1871-1906`) and streaming `weight_map` inspection (`index_probe`, `model_file_probe.cpp:218-295`).
     - Content-based role classification from `sdtype_adapter.cpp:1263-1360` (`general.type`, `clip.vision.*`, `clip.projector_type`, `token_embd.weight`, tensor prefix buckets) so `mmproj` projectors, diffusion checkpoints, VAEs, and LLMs are validated by header content rather than `find mmproj-*.gguf` filename globs.
   - **Extract pre-load**: `general.architecture`, `<arch>.block_count`, `<arch>.attention.head_count`, `<arch>.attention.head_count_kv`, `<arch>.attention.key_length`, `<arch>.attention.value_length`, `<arch>.embedding_length`, `<arch>.context_length`, `<arch>.expert_count`, `<arch>.expert_used_count`, `<arch>.sliding_window`, `general.file_type` / tensor quant breakdown, `tokenizer.chat_template`, and multipart shard count (`split.count` / `-00001-of-00NNN`).
   - **Impact on Theseus**: Upgrades `_inspect_model_path()` (`routes/hwfit_routes.py:168-211`) to work on standalone `.gguf` files (locally and over SSH via a short Python one-liner), unlocks `/api/hwfit/profiles` for uncataloged local GGUFs, eliminates the 32/40/48/64 layer-count guess in `profiles.py:67-82`, and detects native `chat_template` / thinking / tool-calling capabilities before launch.
2. **Server-Owned Structured Launch Spec & Portable Template Schema (`services/cookbook/launch_spec.py`)** *(High value — directly resolves Frontend Audit Item 7)*:
   - Adopt KoboldCpp's clean two-tier config model (`.kcpps` concrete launch spec + `.kcppt` portable hardware-agnostic template) with:
     - Explicit precedence: `engine_defaults` ← `portable_template` ← `host_launch_spec` ← `explicit_request_overrides` (mirroring `get_cli_arg_overrides` + `load_config_cli`).
     - Non-overridable security fields (mirroring `protected_args` and default-disabled `onready` hooks) so imported templates can never alter bind host, auth tokens, remote SSH targets, or shell hooks.
     - Single server-side command compiler turning structured fields (`backend`, `model_id`, `model_path`, `quant`, `ctx`, `gpu_ids`, `gpu_layers`, `n_cpu_moe`, `kv_cache_type`, `tensor_split`, `split_mode`, `mmproj_path`, `port`, `tool_parser`, `reasoning_parser`) into argv/command lines for vLLM, SGLang, llama-server, Ollama, MLX, and optionally KoboldCpp — while keeping raw `cmd` acceptance on `/api/model/serve` for backward compatibility.
   - **Impact on Theseus**: Eliminates JS/Python drift (Audit Items 7, 18, 19), shrinks the ~800-line shell-string validator surface for structured launches, and enables agents, harnesses, and schedulers to launch models directly without needing a browser-saved `cmd`.
3. **Exact KV-Cache Math, Live Free-VRAM Headroom, Co-Hosted Auxiliary Tax & Multi-GPU GGUF Support (`services/hwfit/models.py`, `fit.py`, `profiles.py`)** *(High value, Medium effort)*:
   - When GGUF header metadata is available, compute exact KV cache bytes per token (`2 * n_layers * n_head_kv * head_dim * bytes_per_elem`, adjusted for SWA window when present) instead of `8e-6 * active_B`.
   - Subtract **live used VRAM** (from `nvidia-smi` `memory.free` / `/api/cookbook/gpus`) and **co-hosted auxiliary model budgets** (active Cookbook serves on the same host/GPU — e.g., Diffusers, Whisper, TTS, embeddings, mmproj, draft/MTP) rather than assuming a flat 0.5–0.6 GB overhead against total VRAM.
   - Expose `llama-server --fit on --fit-target <reserve_mb>` (the exact same `llama.cpp` `common_fit_params` engine KoboldCpp delegates to!) as the recommended default auto-fit mode for `llama-server` launches when the user hasn't pinned manual splits/MoE overrides.
   - Fix `services/hwfit/fit.py:497-549` so multi-GPU boxes can rank and serve GGUF models across multiple GPUs via `--split-mode layer` + `--tensor-split` (proportionally weighted by per-GPU VRAM, including heterogeneous GPUs where vLLM tensor-parallel cannot run!).
4. **Thread-Safe Hardware Probing + Cross-Platform Vulkan & CPU SIMD Detection (`services/hwfit/hardware.py`)** *(Medium-High value, Small effort)*:
   - Replace the module-level `_remote_host` / `_remote_port` / `_remote_platform` / `_last_gpu_error` globals with an immutable per-call `ProbeContext` passed explicitly to helpers (fixes a latent multi-request concurrency bug).
   - Add `memory.free` alongside `memory.total` in `_detect_nvidia()` (preserving `gpu_vram_gb` as total and adding `gpu_vram_free_gb`).
   - Add `vulkaninfo --summary` + `MEMORY_HEAP_DEVICE_LOCAL_BIT` probing (bounded to `[600 MB, 300 GB]` as in `koboldcpp.py:2151-2200`) as a fallback on Linux and **especially on Windows** (so Windows AMD Radeon and Intel Arc GPUs report `backend="vulkan"` instead of `"cpu_x86"`).
   - Add lightweight CPU SIMD probing (`/proc/cpuinfo` flags on Linux, `sysctl machdep.cpu.features` on macOS, PowerShell/WMI or small probe on Windows) to surface `avx` / `avx2` / `avx512` / `neon` for prebuilt binary selection and CPU-only speed estimation.
5. **HTTP Readiness Probing, Idle Auto-Unload, Fault Recovery & On-Demand Swap (`src/cookbook_serve_lifecycle.py`, `routes/cookbook_routes.py`)** *(High value, Medium effort)*:
   - Replace tmux-log regex readiness detection (`_parse_serve_phase`) with active HTTP health checks (`/health`, `/v1/models`, `/api/tags`, `/api/v1/info/version`) backed by tmux pane output only for pre-bind phases (downloading/compiling/loading progress and crash diagnosis).
   - Add a dedicated server-side stop endpoint/helper (instead of shelling out through `/api/shell/exec`) and support optional **idle-timeout auto-unload** (modeled on `admin_idle_timeout_expired`: only unload when `ready`, `active_requests == 0`, and idle duration exceeds threshold) alongside existing fixed `end_after_min` scheduled stops.
   - Consider an optional **on-demand wake/swap coordinator** for single-GPU local servers using KoboldCpp's `--autoswapthreshold` insight (keep lightweight embedding/STT models <= ~256–512 MB resident, swap heavy LLM/diffusion servers cleanly on demand).
6. **Download Resilience Patterns (`routes/cookbook_routes.py` `/api/model/download`)** *(Low-Medium effort)*:
   - Normalize HuggingFace `/blob/` → `/resolve/` URLs, handle multipart GGUF shards (`-00001-of-00NNN`) automatically, and optionally support `aria2c` resumable multi-connection downloads for direct GGUF URLs when installed.

### 4.3 Do NOT adopt / anti-patterns to avoid

1. **Monolithic single-file Python architecture & module-global mutable state**: `koboldcpp.py` is 16,211 lines with ~100 mutable module globals (`args`, `handle`, `MaxMemory`, `friendlymodelname`, `calulated_gpu_overhead`, `global_memory`, `modelbusy`, etc.) coupling CLI, Tk GUI, HTTP server, ctypes FFI, MCP client, Jinja/tool parsing, and distributed workers. This violates Theseus's core separation between presentation, application orchestration, harness execution, and shared infrastructure.
2. **In-process `ctypes` FFI over C++ global singletons (`kcpp_src/expose.cpp`)**: Loading inference engines into the host web server's address space means a single C++ OOM or driver crash kills the entire application, prevents multi-model concurrency, and forces `multiprocessing.Process.terminate()` / `os._exit(0)` just to release VRAM. Keep Theseus's out-of-process server model.
3. **PyInstaller `--onefile` self-extracting bundles & desktop GUI (`customtkinter`/Zenity) assumptions**: Self-extracting temp directories (`_MEI*` leaks), `LD_LIBRARY_PATH` leakage into child processes, antivirus false positives, and desktop file-picker dialogs do not fit Theseus's web/API/container/SSH server architecture.
4. **Raw-byte 16 KB substring GGUF scanning (`read_gguf_metadata`) and ad-hoc heuristic shortcuts**: Searching raw bytes in the first 16 KB silently breaks when chat templates push keys past 16 KB or when keys use `uint64`; taking `min()` GPU VRAM (`lowestcumem`) mis-sizes heterogeneous multi-GPU setups; leaving `fattn_discount = 1.0` dead misleads maintainers; hardcoding `gpulayers = 200` on macOS ignores unified RAM limits. Always use a proper bounded GGUF binary parser (and/or `llama-server --fit on`).
5. **Weak transport/execution security shortcuts**:
   - Do **not** auto-download and execute unverified binaries (`cloudflared` from `/releases/latest/` without checksum/signature verification in `setuptunnel`).
   - Do **not** monkey-patch global SSL verification (`ssl._create_default_https_context = ssl._create_unverified_context` in `--nocertify`).
   - Do **not** execute arbitrary `shell=True` post-load hooks (`--onready`) or compare auth tokens with `==` instead of `secrets.compare_digest` (`header_password_matches`, `koboldcpp.py:6170`).
6. **Legacy GGML v1–v3 format maintenance & bespoke `http.server` thread pools**: Theseus already uses FastAPI/ASGI and modern GGUF/Safetensors/MLX; carrying legacy GGML retry heuristics (`expose.cpp:46-181`) or a 40-thread `BaseHTTPRequestHandler` pool would add dead complexity.

---

## 5. Licensing, constraints, and unresolved questions

### 5.1 Licensing & provenance

- **Root license compatibility**: KoboldCpp's root `LICENSE.md` is **GNU AGPL v3.0** (`README.md:291`: *"licensed under the GNU AGPL v3.0, unless a file states otherwise"* — note it does not explicitly state "or any later version" in `README.md`, whereas Odysseus-Theseus is **AGPL-3.0-or-later**). Therefore:
  - **External adapter / subprocess invocation** (launching a user-installed or separately downloaded `koboldcpp` binary and speaking HTTP to its OpenAI/Kobold API) introduces no license conflict and preserves Theseus's AGPL-3.0-or-later license cleanly.
  - **Clean-room reimplementation** of patterns/algorithms described in this document (e.g., GGUF binary header parsing against the public GGUF v2/v3 spec, structured launch specs, Vulkan probing) avoids any AGPL-3.0-only vs. AGPL-3.0-or-later relicensing friction.
  - **Do not copy source code verbatim** from `koboldcpp.py` without verifying exact license compatibility and recording provenance in `THIRD_PARTY_PROVENANCE.json`.
- **Third-party bundled components inside KoboldCpp** (`make_pyinstaller.sh:10-16`, `README.md:291`):
  - **MIT**: `ggml` (`ggml/src/GGML_LICENSE`), `llama.cpp` (`src/LLAMACPP_LICENSE`), `stable-diffusion.cpp` (`otherarch/sdcpp/SDCPP_LICENSE`), `acestep.cpp` (`otherarch/acestep/ACESTEP_LICENSE`), `qwen3-tts.cpp` (`otherarch/qwen3tts/QWEN3TTS_LICENSE`), `TTS.cpp` (`otherarch/ttscpp/TTSCPP_LICENSE`), and the `zenity` helper (`koboldcpp.py:9910-10041`).
  - **Apache-2.0**: `Audio.cpp` (`otherarch/audiocpp/upstream/AUDIOCPP_LICENSE`).
  - **Proprietary / separate redistribution terms**: Prebuilt Windows CUDA releases redistribute NVIDIA CUDA runtime libraries (`cudart64_12.dll`, `cublas64_12.dll`, `cublasLt64_12.dll` / CUDA 11 equivalents), Microsoft Visual C++ runtime DLLs, and `aria2c-win.exe` (GPL-2.0+). Linux ROCm releases redistribute AMD `rocblas` data and `libamd_comgr.so`. Theseus should **not** vendor or redistribute those binaries inside its repository.

### 5.2 Project constraints & UI changes requiring explicit owner sign-off

Per `AGENTS.md`: *"Preserve existing observable behavior and functional contracts during restructuring unless the task explicitly changes them. Do not redesign or rearrange the frontend without explicit authorization."*

- **Backend-only improvements (no UI redesign required)**:
  - Adding `services/hwfit/model_probe.py` (GGUF/Safetensors header probing) to enrich `/api/hwfit/profiles` and `_inspect_model_path()`.
  - Fixing thread-safety (`ProbeContext`), adding `memory.free`, Vulkan detection (Windows + Linux), and CPU SIMD probing in `services/hwfit/hardware.py`.
  - Allowing multi-GPU GGUF ranking in `services/hwfit/fit.py` and co-hosted VRAM accounting in `services/hwfit/profiles.py`.
  - Introducing `services/cookbook/launch_spec.py` while keeping `ServeRequest.cmd` backward-compatible for existing browser callers (Audit Item 7).
  - Adding HTTP readiness probing and a clean internal stop helper in `src/cookbook_serve_lifecycle.py`.
- **Items that WOULD alter the frontend and REQUIRE explicit owner sign-off before implementation**:
  - Exposing **KoboldCpp** as a selectable engine/backend in the Cookbook serve UI.
  - Displaying probed GGUF header metadata (layer count, KV head count, SWA, quant breakdown, `mmproj` content-validation warnings) or co-hosted VRAM overhead breakdowns in Cookbook cards.
  - Adding **idle-unload timeout** or **autoswap / router-mode** toggles and status indicators to the Cookbook UI.
  - Adding **import/export `.kcpps` / `.kcppt`-style launch profile** buttons in the Cookbook UI.
  - Documenting any new user-facing setting or Cookbook backend will also require updating `README.md` ("Differences from upstream Odysseus") and `docs/theseus/CONFIGURATION.md` in the implementing PR.

### 5.3 Not assessed & unresolved questions

**Not empirically assessed (static source inspection only):**
- Real-world VRAM estimation accuracy and failure rates of KoboldCpp's Stage 1 `autoset_gpu_layers` vs. Stage 2 `common_fit_params` vs. Theseus's `services/hwfit/profiles.py` across dense, MoE, SWA, and multimodal models.
- Runtime throughput (`tok/s`), cold-start latency, and memory overhead of KoboldCpp vs. upstream `llama-server` on identical GGUFs (CUDA, ROCm, Vulkan, Metal).
- Runtime compatibility of KoboldCpp's OpenAI `/v1/chat/completions` streaming and native tool-call parser (`parse_chat_tool_calls`, `koboldcpp.py:4660-4746`) with Odysseus-Theseus's `src/llm_core.py` and agent loop.
- Windows PE forwarder DLL (`backend_routes/`) and `simplecpuinfo.exe` behavior across Windows 10/11 and antivirus scanners.

**Unresolved design questions for follow-up planning:**
1. **KoboldCpp backend vs. `llama-server --fit on`**: Upstream `llama-server` already includes the same `common_fit_params` (`--fit on`) engine KoboldCpp uses, and Theseus already supports `llama-server`. Should Theseus add KoboldCpp as a full Cookbook backend target (highest payoff on Windows + Vulkan/old-PC + all-in-one autoswap), or prioritize upgrading `llama-server` provisioning/probing first and treat KoboldCpp as an optional secondary adapter?
2. **Sequencing with Audit Item 7**: Should `services/cookbook/launch_spec.py` (structured serve launch specs + portable templates) be implemented *before* adding any new backend or auto-fit flag, so neither JS nor the ~800-line bash allowlist has to be extended again?
3. **Idle auto-unload policy**: In multi-user or scheduled-task deployments, how should idle auto-unload interact with `src/cookbook_serve_lifecycle.py`'s fixed `end_after_min` windows and active chat/agent sessions (who owns activity tracking — the proxy/router or `llm_core` request timestamps)?
4. **Co-hosted VRAM accounting scope**: When sizing a new local model on a host that already has running Cookbook serves (e.g., Diffusers or Whisper), should `services/hwfit/fit.py` rank against *total* hardware VRAM (showing what the machine can do) while `services/hwfit/profiles.py` sizes against *currently free* VRAM (showing what will actually load right now)?

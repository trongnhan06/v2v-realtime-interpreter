# ADR-004: Phase 1 Empirical Model Lock-In (RTX 3050 6GB + i7-13620H)

- **Status:** `ACCEPTED` (Locked for Phase 2 – Phase 6 Production Implementation)
- **Date:** `2026-12-13`
- **Author:** Gemini Neon (Technical Director & Orchestrator)
- **Empirical Evidence:**
  - `P1-T01`: [golden_manifest.json](file:///D:/BTL/benchmarks/golden_manifest.json) (30 WAVs 16 kHz PCM16 VI/EN/ZH + stress)
  - `P1-T02`: [asr_benchmark.json](file:///D:/BTL/benchmarks/asr_benchmark.json) (`savepoint/P1-T02`)
  - `P1-T03`: [mt_benchmark.json](file:///D:/BTL/benchmarks/mt_benchmark.json) (`savepoint/P1-T03`)
  - `P1-T04`: [tts_benchmark.json](file:///D:/BTL/benchmarks/tts_benchmark.json) (`savepoint/P1-T04`)
  - `P1-T05`: [joint_benchmark.json](file:///D:/BTL/benchmarks/joint_benchmark.json) (`savepoint/P1-T05`, `milestone/phase-1`)

---

## 1. Context & Constitutional Constraints

Per `CONSTITUTION.md` & `ADR-002`, the Python AI Engine Sidecar (`127.0.0.1:8001`) + isolated `llama-server.exe` (`127.0.0.1:8081`) must execute simultaneous real-time Voice-to-Voice meeting interpretation across **Vietnamese (`vi`), English (`en`), and Chinese (`zh`)** on a single **NVIDIA RTX 3050 6GB Laptop GPU + Intel Core i7-13620H** workstation under hard ceilings:
- **System Peak VRAM:** `<= 4.80 GB` (`4800 MB`) with all 4 AI engines resident concurrently.
- **CPU-Only VAD & TTS:** `0 MB` GPU VRAM for Silero VAD and TTS synthesis.
- **Ultra-Fast Processing TTFA (`t_vad_commit -> t_first_tts_audio`):** `p50 < 850 ms`, `p95 < 1000 ms`.
- **Zero Hallucination on Silence/Noise:** Mandatory VAD gating + 4-layer hallucination shield.

---

## 2. Locked Production Model Stack

| Stage | Locked Engine & Exact Artifact | Device & Precision | Measured VRAM Delta | Key Empirical Metrics | Rejected Alternative(s) |
|---|---|---|---|---|---|
| **1. VAD** | **Silero VAD v5** (`faster_whisper.vad.get_vad_model()`, ONNX) | **CPU** (`onnxruntime==1.32.0`, `CPUExecutionProvider`) | **`0.00 MB`** | `3.9 ms` p50; **5/5 (100%)** no-speech stress clips gated (`max_prob <= 0.13`, 0 phantom text); 32 ms (`512`-sample) frames, `threshold=0.5`, `min_speech=256 ms` | GPU VAD (forbidden by Constitution) |
| **2. ASR** | **`faster-whisper large-v3-turbo`** (`mobiuslabsgmbh/faster-whisper-large-v3-turbo`, rev `0a363e91`, `CTranslate2 4.9.2`) | **GPU CUDA**, **`compute_type="int8"`** | **`1306.53 MB`** (`~1.31 GB`) | Joint `asr_ms` `365 / 475 ms` (`p50/p95`); EN WER `0.0–2.7%`, ZH CER `0.0–2.2%`, VI WER `9.0–9.5%`; Glossary **`100%`** (`initial_prompt` + `hotwords`); `beam_size=1`, `temperature=0.0`, `without_timestamps=True`, `condition_on_previous_text=False`, `vad_filter=False` | `Qwen3-ASR-0.6B` (no Windows CUDA/vLLM wheel); `int8_float16` (no speedup); `float16` (`2331 MB` > budget, slower) |
| **3. MT** | **`tencent/HY-MT1.5-1.8B-GGUF`** (`HY-MT1.5-1.8B-Q4_K_M.gguf`, 1.13 GB) via isolated **`llama-server.exe b13171`** (`127.0.0.1:8081`) | **GPU CUDA 12.4** (`--ctx-size 1024 --n-gpu-layers 99 --parallel 1 --cache-reuse 256 --flash-attn on`) | **`1286.53 MB`** (`~1.29 GB`) | Joint SSE TTFT **`19.9 / 26.5 ms`** (`p50/p95`), first-clause **`96.6 / 230.0 ms`**, `55.4 tok/s`, **`100%` KV prompt cache hit**, `100%` clean & glossary (`temperature=0.1`) | `TranslateGemma-4B Q4_K_M` (`2.69 GB` delta VRAM, `0%` KV cache hit, `709/1018 ms` first-phrase) |
| **4. TTS (Default / Ultra-Fast)** | **`sherpa-onnx==1.13.4`** (**PINNED!**) Piper VITS: `vi_VN-vais1000-medium`, `en_US-lessac-medium`, `zh_CN-huayan-medium` | **CPU** (`provider="cpu"`, `num_threads=4`, 22.05 kHz) | **`0.00 MB`** | Standalone TTFA `63.8–88.4 ms` (`RTF 0.028–0.031`); Joint first-chunk `87.4 ms` p50; native speed control `1.0x → 1.25x` | `Kokoro-82M int8` (CPU RTF > 4); `Kokoro-82M fp32` (`526–548 ms` TTFA); `sherpa-onnx>=2.0` (removed `espeak-ng`, breaks Piper) |
| **4b. TTS (Optional Balanced VI Voice)** | **`VieNeu-TTS v3 Nano`** (`vieneu==3.8.7` isolated runtime in `models/tts/vieneu/runtime`, `mode="v3nano"`, `steps=4`, voice `"Minh Quân"`, 24 kHz) | **CPU** (`ONNX CPUExecutionProvider`, `threads=4`) | **`+84.00 MB`** (ONNX arena, still well under ceiling) | Standalone TTFA `148.3 ms` (`RTF 0.055`); Joint `->vi` E2E TTFA **`710.9 / 928.9 ms`** (`+2.5` chrF & 24 kHz natural VI prosody vs Piper VI `597.4 / 734.4 ms`) | — (Offered as optional high-naturalness Vietnamese voice in Balanced / user-selectable profile!) |

---

## 3. Verified 4-Engine Joint Co-Residency & E2E SLA Proof (`P1-T05`)

All 4 engines (plus optional `VieNeu-TTS v3 Nano`) were verified resident simultaneously under continuous 50 ms NVML polling:

- **System Peak VRAM:** **`2738.05 MB` (`2.74 GB` / `6144 MB`)** vs constitutional ceiling **`4800.00 MB` (`4.80 GB`)** → **`2061.95 MB` (`> 2.0 GB`) safety headroom**.
  - Stage progression: `baseline 143.00` → `+Silero VAD 143.00 (+0.0)` → `+faster-whisper int8 1239.53` → `+llama-server HY-MT 2526.05` → `+Piper VI/EN/ZH Router 2526.05 (+0.0)` → `+VieNeu v3 Nano 2610.05` (inference peak `2738.05 MB`).
  - Clean exit: `0` residual `llama-server` PIDs; GPU VRAM returned to `143.00 MB` baseline immediately (`0.0 ms`).
- **Overlapped Ultra-Fast Processing TTFA (`t_vad_commit -> t_first_tts_audio`, `N=24`, 6 directions `VI↔EN↔ZH`):**
  - **`p50 = 543.81 ms`** (target `< 850 ms` ✅ — **306 ms faster than target**)
  - **`p95 = 942.53 ms`** (target `< 1000 ms` ✅)
  - `audio_valid_rate = 1.0`, `prompt_cache_hit_rate = 1.0`.
- **Balanced Multi-Clause Mode (`N=6`, 6 directions):**
  - TTFA `630.2 / 713.0 ms` (`p50/p95`), `overlap_saved_ms = 92.3 ms` p50, chrF `59.84`.
- **Clause Detector Thresholds Locked for `P3-T04`:**
  - `ultra_fast`: punct after `>= 3` words (`>= 5` CJK chars), soft whitespace split at `>= 6` words (`>= 10` CJK chars), never splitting mid-word.
  - `balanced`: punct after `>= 5` words (`>= 9` CJK chars), soft split at `>= 10` words (`>= 18` CJK chars).

---

## 4. Mandatory Engineering Directives for Phase 2 – Phase 6

1. **Strict Dependency Pins:** Never install CUDA `onnxruntime-gpu` (keep CPU-only `onnxruntime==1.32.0`); pin `sherpa-onnx==1.13.4` in `backend/requirements.txt` during `P3-T05` (`2.0.4` breaks Piper).
2. **CUDA DLL Registration First:** Every GPU worker process MUST call `app.register_cuda_dll_dirs()` before importing `ctranslate2` or `faster_whisper`.
3. **CPU Thread Hygiene:** Pin TTS ONNX synthesis to `num_threads=4` and serialize clause playback via a dedicated single-worker FIFO queue (`ThreadPoolExecutor(max_workers=1)` or bounded async queue) so CPU-scheduling jitter never inflates `p95` tail latency.
4. **VAD Gate Before ASR:** Every audio path (`WASAPI Per-Process`, `Mic`, `Browser Tab AudioWorklet`) MUST pass through CPU Silero VAD v5 (`512`-sample frames, `min_speech_frames` per mode) before invoking `faster-whisper`.
5. **Dual VI Voice Policy:** Use **Piper VI (`vais1000-medium`)** as the default Ultra-Fast Vietnamese voice (`597 / 734 ms` E2E, `0 MB` extra VRAM), and expose **`VieNeu-TTS v3 Nano` (`Minh Quân`, 24 kHz)** as the optional high-naturalness Vietnamese voice (recommended for Balanced mode or user preference) loaded lazily on demand to keep default VRAM at `~2.53 GB`.

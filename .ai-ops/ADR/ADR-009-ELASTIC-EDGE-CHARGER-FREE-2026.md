# ADR-009: Hardware-Elastic & Charger-Free 2026 Edge-AI Architecture (`v1.4-elastic-edge`)

- **Status:** Accepted
- **Date:** 2026-12-14
- **Author:** Gemini Neon (Technical Director & Orchestrator)
- **Supersedes / Extends:** `ADR-004`, `ADR-007`, `ADR-008`

---

## 1. Context & Problem Statement

Field usage and Attempt 3 verification of `P9-T01` exposed two structural limitations in `ADR-007`:
1. **Startup-Only Power Detection Blind Spot:** `build_production_runtime()` queried `GetSystemPowerStatus` **only once at Sidecar boot**. If a user started on AC (loading `faster-whisper-large-v3-turbo:int8` + `skip_partial_asr=False`) and then unplugged (or the power cable wiggled loose mid-meeting), the RTX 3050 dropped from `60–75 W` to `30 W` while `large-v3-turbo` remained pinned in VRAM — causing processing latency to spike to **`7,146 ms`**.
2. **Rigid High-End CUDA Dependency:** `StreamingAsrWorker` and `LlamaServerManager` assumed a discrete NVIDIA CUDA GPU (`device="cuda"`, `--n-gpu-layers 99`). On thin-and-light laptops without a discrete GPU, or low-VRAM (`4 GB`) GPUs, or pure battery operation, the interpreter either demanded a charger or fell into degraded mode.

The user explicitly requires late-2026 edge-AI engineering so the product **achieves high performance flexibly WITHOUT requiring a charger or high-end GPU hardware**.

---

## 2. 2026 State-of-the-Art Technology Evaluation (`VI ↔ EN ↔ ZH`)

| Technology / Optimization (Late 2026) | Role & Evidence | Decision |
| :--- | :--- | :--- |
| **`faster-whisper-small:int8` (CTranslate2 `4.9.2`)** | Native 99-language accuracy including tonal Vietnamese & Mandarin (`~350 MB` VRAM on GPU; `~7–10x` real-time on Intel 13th-Gen P-core CPU `int8`). Already downloaded locally (`D:\BTL\models\asr\faster-whisper-small`). Proven `574/644 ms` TTFA & `593/1317 ms` perceived lag on `30 W` battery! | **ADOPT as Elastic Low-Power / Battery / CPU-Edge ASR tier** |
| **SenseVoiceSmall / Parakeet TDT (`sherpa-onnx`)** | Ultra-fast CTC/TDT on EN/ZH, but weak native out-of-the-box Vietnamese support compared to Whisper without custom fine-tunes. | **DEFER** (Vietnamese is a core required language) |
| **`llama.cpp` Flash Attention (`-fa on`) + Q8_0 KV Cache (`-ctk q8_0 -ctv q8_0`)** | Natively supported by our `D:\BTL\models\llama-bin\llama-server.exe`. Cuts KV cache memory **~47%**, reduces VRAM bandwidth round-trips & GPU wattage/heat on battery, with negligible perplexity loss (`q4_0` KV rejected due to prefill dequant overhead). | **ADOPT unconditionally on all tiers** |
| **Mid-Session Live `PowerProfileWatcher` + Lock-Safe ASR Hot-Swap** | Polls Win32 `GetSystemPowerStatus` every `2.0 s` (`~0.01 ms`, zero subprocess). On `AC → Battery`: immediately toggles `skip_partial_asr = True` (`< 1 ms`) and hot-swaps ASR `large-v3-turbo → small:int8` between utterances (releasing `~800 MB` VRAM, zero dropped session). Uses `5.0 s` anti-flap hysteresis on `Battery → AC`. | **ADOPT (eliminates mid-session unplug spikes forever)** |
| **3-Tier Hardware-Elastic Compute Ladder (`gpu_ac` / `gpu_battery` / `cpu_edge`)** | Auto-probes `ctranslate2.get_cuda_device_count()`, total VRAM, AC/battery status, and Intel hybrid physical P-core count (`GetLogicalProcessorInformationEx` / fallback). Gracefully runs 100% CPU (`0 MB` VRAM: `faster-whisper-small:int8` on CPU P-cores + `llama-server --n-gpu-layers 0 -fa on -ctk q8_0 -ctv q8_0 --threads <p_cores>`) when no CUDA GPU is present or `V2V_DEVICE=cpu`. | **ADOPT (works on any modern laptop without RTX GPU)** |
| **Hybrid P-Core Thread Pinning** | On Intel 12th/13th/14th Gen / Core Ultra hybrid CPUs (e.g., i7-13620H: 6 P-cores + 4 E-cores), pinning `llama-server --threads` and CTranslate2 `cpu_threads` to physical P-cores avoids E-core contention & lowers tail latency + power draw. | **ADOPT** |

---

## 3. Architecture Design: The 3-Tier Elastic Compute Ladder

| Tier ID | Trigger Condition | ASR Engine & Device | Partial GPU ASR | MT `llama-server` Flags | Peak VRAM | Target SLA |
| :--- | :--- | :--- | :---: | :--- | :---: | :--- |
| **`gpu_ac`** | CUDA GPU (`>= 4.5 GB` VRAM) + AC power + `power_profile != "battery"` | `faster-whisper-large-v3-turbo:int8` (CUDA) | Enabled | `-ngl 99 -fa on -ctk q8_0 -ctv q8_0 -t <p_cores>` | `~2.6 GB` | TTFA `<600/<1000 ms`, p50 `<=950 ms`, p95 `<=2000 ms` |
| **`gpu_battery`** | CUDA GPU on Battery (`30 W`) **OR** GPU VRAM `2.5–4.5 GB` **OR** `power_profile == "battery"` | `faster-whisper-small:int8` (CUDA) | **Skipped** (`0` GPU queue wait) | `-ngl 99 -fa on -ctk q8_0 -ctv q8_0 -t <p_cores>` | **`~1.8 GB`** | **STRICT:** TTFA `<600/<1000 ms`, p50 `<=950 ms`, **p95 `<=1500 ms`** |
| **`cpu_edge`** | No CUDA GPU (`cuda_devices == 0`) **OR** VRAM `< 2.5 GB` **OR** `V2V_DEVICE=cpu` | `faster-whisper-small:int8` (CPU `int8`, `cpu_threads=<p_cores>`) | **Skipped** | `-ngl 0 -fa on -ctk q8_0 -ctv q8_0 -t <p_cores>` | **`0 MB`** | Best-effort low-power edge realtime on GPU-less laptops |

### Charger-Free Development & Verification Policy (Permanent Rule)
- **Workers MUST NEVER demand that the user plug in a charger to pass release gates.**
- `benchmarks/verify_continuous_realtime.py` MUST pass `12/12` gates cleanly on **Battery (`gpu_battery`)** (strict `<= 1500 ms` p95, `~1.8 GB` VRAM) **AND** on **AC (`gpu_ac`)** (`<= 2000 ms` p95), with zero manual intervention.

---

## 4. Consequences & Rollout Plan

1. **Immediate (`P9-T01` Unblock):** Complete `P9-T01` (`milestone/v1.3-semantic-prosody`) directly on the laptop's current **Battery** power state (preserving 100% of Attempt 3's tonal-$F_0$, lone-`"?"`, ToBI Break Index 1, and echo fixes!).
2. **Next (`Phase 10 — P10-T01` → `milestone/v1.4-elastic-edge`):** Implement full `ADR-009` (`detect_hardware_tier()`, P-core detection, `llama-server` `-fa on -ctk q8_0 -ctv q8_0`, live mid-session `PowerProfileWatcher` + `StreamingAsrWorker.switch_model()`, `cpu_edge` zero-GPU path, and end-to-end tests proving charger-free resilience + live unplug survival + CPU-only smoke).

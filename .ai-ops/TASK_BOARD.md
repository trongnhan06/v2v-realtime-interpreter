# MASTER TASK BOARD — 14 Phases / 40 Micro-Tasks (`D:\BTL`)

> **Governance:** Edited **ONLY** by **Gemini Neon**. Updated per `ADR-002`..`ADR-011`, and **`ADR-012` (`v1.7` Turbo Translation Speed, High-Precision Sentence Segmentation, CPU Multi-Speaker Diarization/Overlap Separation & 10 World Languages)**.
> **Status Legend:** `TODO` | `ASSIGNED` | `IN_REVIEW` | `CHANGES_REQUESTED` | `DONE` | `REPLANNED`
> **Progress:** `40 / 40` tasks completed (`100.0%`) — **ALL 14 PHASES DONE!** **`milestone/v1.7-turbo-diarization-world`** (`ADR-012`) shipped on `feat/teacher-feedback`!

---

## Phase 0 — Environment Audit, Toolchain & Shared Contracts (3 Tasks — DONE)

| Task ID | Title | Complexity | Status | Attempt | Save Point Tag | Notes |
|---|---|---|---|---|---|---|
| `P0-T01` | Workstation Hardware/CUDA/Audio/ZCode-CLI Audit & `savepoint.ps1` Hardening | `Standard` | `DONE` | 1 | `savepoint/P0-T01` | Approved; Win11 26200, RTX 3050 6GB CUDA 13.3, Python 3.12 pinned |
| `P0-T02` | Python 3.12 `.venv`, Core Dependencies & Prebuilt CUDA `llama-server.exe` Setup | `Standard` | `DONE` | 1 | `savepoint/P0-T02` | Approved; 58 binary wheels incl. `capture-system-or-process-audio`, `llama-server b13171` CUDA OK |
| `P0-T03` | Core Config, Frozen Python & C# .NET 8.0 Shared DTO Contracts (`camelCase`), Telemetry & `.gitignore` | `Standard` | `DONE` | 1 | `savepoint/P0-T03` | Approved (`milestone/phase-0`); `dotnet build` 0 err/warn, 67 xUnit + 175 pytest PASS |

---

## Phase 1 — Empirical Model Benchmarking & Model Lock-In (5 Tasks — DONE)

| Task ID | Title | Complexity | Status | Attempt | Save Point Tag | Notes |
|---|---|---|---|---|---|---|
| `P1-T01` | Golden Benchmark Audio Dataset (VI/EN/ZH + Silence/Noise) & Evaluation Harness | `Standard` | `DONE` | 1 | `savepoint/P1-T01` | Approved; 30 WAV 16kHz PCM16 (3.66 MB), 151 harness tests PASS |
| `P1-T02` | ASR Benchmark: `faster-whisper large-v3-turbo INT8` (AlignAtt/Streaming) vs `Qwen3-ASR-0.6B` | `Standard` | `DONE` | 1 | `savepoint/P1-T02` | Approved; `large-v3-turbo` INT8 delta 1.34 GB VRAM, EN 2.7% WER / ZH 2.2% CER, Glossary 100%; Qwen3-ASR eliminated |
| `P1-T03` | MT Benchmark: `HY-MT1.5-1.8B GGUF` vs `TranslateGemma-4B GGUF` (`llama-server` KV Cache) | `Standard` | `DONE` | 1 | `savepoint/P1-T03` | Approved (DeepSeek V4.1 Flash); `HY-MT1.5-1.8B Q4_K_M` wins: delta 1.29 GB VRAM, TTFT 87ms, first-phrase 264/403ms, 55 tok/s, 100% KV cache & Glossary |
| `P1-T04` | CPU TTS Benchmark: `VieNeu-TTS` (VI) + `sherpa-onnx` Kokoro-82M / Piper (EN/ZH) | `Standard` | `DONE` | 1 | `savepoint/P1-T04` | Approved; 0.0 MB VRAM across all 6 CPU engines! Piper EN/ZH/VI 64–101ms (RTF 0.03), VieNeu v3 Nano VI 148ms (RTF 0.055); `sherpa-onnx==1.13.4` pinned |
| `P1-T05` | Joint Co-Residency VRAM Stress, `int8_float16` ASR Tuning & E2E Synthetic Latency Proof | `Deep-Focus` | `DONE` | 1 | `savepoint/P1-T05` | Approved (`milestone/phase-1`, `ADR-004`): 4-engine Peak VRAM 2.74 GB (≤ 4.80 GB), TTFA p50 544ms / p95 943ms, 5/5 VAD gated, 0 zombies |

---

## Phase 2 — Clean Windows Audio Capture, Output & Auto-Ducking (4 Tasks — DONE)

| Task ID | Title | Complexity | Status | Attempt | Save Point Tag | Notes |
|---|---|---|---|---|---|---|
| `P2-T01` | Unified 16kHz/32ms Audio Ring Buffer & Windows Device / Process Discovery Service | `Deep-Focus` | `DONE` | 1 | `savepoint/P2-T01` | Approved; O(1) 512-sample ring buffer (`0.135 ms`/32ms block), WASAPI + COM-safe discovery, 21/21 PASS |
| `P2-T02` | Windows 11 WASAPI Per-Process Loopback Capture & Physical Microphone Capture | `Deep-Focus` | `DONE` | 1 | `savepoint/P2-T02` | Approved; live Win11 WASAPI loopback (`78 ms`, `-120 dBFS` 0% echo) + mic + browser ingestor, 17/17 PASS |
| `P2-T03` | Direct Local Headphone Output Engine & Adaptive Speed Catch-Up (`1.0x → 1.25x`) | `Deep-Focus` | `DONE` | 1 | `savepoint/P2-T03` | Approved; WSOLA `440Hz ±0.5Hz` @ `1.25x` (`2.4ms`), `<1ms` enqueue, off-callback speaking notifier, 20/20 PASS |
| `P2-T04` | `pycaw` Per-App Auto-Ducking Controller with Smooth Ramp & Crash-Safe Restore | `Standard` | `DONE` | 1 | `savepoint/P2-T04` | Approved (`milestone/phase-2`); STA COM worker, cached `0.11ms` writes, exact baseline + `atexit`/`__exit__` restore, 20/20 PASS |

---

## Phase 3 — Streaming AI Pipeline Modules (5 Tasks — DONE)

| Task ID | Title | Complexity | Status | Attempt | Save Point Tag | Notes |
|---|---|---|---|---|---|---|
| `P3-T01` | Silero VAD v5 (CPU ONNX) Dual-Mode Endpointing (⚡ Ultra-Fast vs 🎯 Balanced) | `Standard` | `DONE` | 1 | `savepoint/P3-T01` | Approved; bit-exact streaming (`diff=0.0`, `0.085ms`/frame, `0 MB` VRAM), 5/5 stress gated, 26/26 PASS |
| `P3-T02` | Streaming ASR Worker (GPU) + 4-Layer Hallucination Shield + Live Glossary Bias | `Deep-Focus` | `DONE` | 1 | `savepoint/P3-T02` | Approved; GPU `int8` delta `1.31 GB`, `367–389ms`, 4-layer shield blocked real HVAC phantom, 18/18 PASS |
| `P3-T03` | Isolated `llama-server` Process Manager & SSE Token-Streaming MT Client | `Deep-Focus` | `DONE` | 1 | `savepoint/P3-T03` | Approved; Win32 Job Object (`0.3ms` kill), live `:8081` delta `1.29 GB`, warm TTFT `24.15ms` (`cache_n=41`), 25/25 PASS |
| `P3-T04` | 3-Sentence Sliding Context Manager, Live Glossary Formatter & Clause Chunker | `Standard` | `DONE` | 1 | `savepoint/P3-T04` | Approved; 3-turn context, relevance-ranked glossary, `ADR-004` dual-mode chunker + SSE integration, 19/19 PASS |
| `P3-T05` | Language-Routed CPU TTS Engine (`VieNeu-TTS` VI + `sherpa-onnx` EN/ZH) | `Standard` | `DONE` | 1 | `savepoint/P3-T05` | Approved (`milestone/phase-3`); 0.0 MB VRAM, Piper 73–83ms + lazy VieNeu 24kHz, `sherpa-onnx==1.13.4` pinned, 20/20 PASS |

---

## Phase 4 — Overlapped Orchestrator & Python AI Engine Sidecar API (`127.0.0.1:8001`) (3 Tasks — DONE)

| Task ID | Title | Complexity | Status | Attempt | Save Point Tag | Notes |
|---|---|---|---|---|---|---|
| `P4-T01` | 3-Stage Overlapped Async Pipeline Orchestrator with Backpressure & Cancellation | `Deep-Focus` | `DONE` | 1 | `savepoint/P4-T01` | Approved; proven MT∥TTS overlap, bounded backpressure, barge-in, crash-safe teardown, 22/22 PASS |
| `P4-T02` | Python AI Sidecar FastAPI REST API (`127.0.0.1:8001`: Devices, Processes, Session, Glossary, Export, Health) | `Standard` | `DONE` | 1 | `savepoint/P4-T02` | Approved; all 11 frozen `camelCase` endpoints + `.txt`/`.md`/`.srt` UTF-8 export + `SidecarRuntime`, 22/22 PASS |
| `P4-T03` | Python AI Sidecar WebSocket Hubs (`/ws/events`, `/ws/audio-in`), CORS (`localhost:5000`) & Lifespan Cleanup | `Standard` | `DONE` | 1 | `savepoint/P4-T03` | Approved (`milestone/phase-4`); `/ws/events` + `/ws/audio-in`, strict localhost CORS, lifespan teardown, 21/21 PASS |

---

## Phase 5 — C# .NET 8.0 Blazor Interactive Server Web Cockpit (`http://localhost:5000`) (3 Tasks — DONE)

| Task ID | Title | Complexity | Status | Attempt | Save Point Tag | Notes |
|---|---|---|---|---|---|---|
| `P5-T01` | C# .NET 8.0 Blazor Interactive Server App (`web/V2VInterpreter.Web`), Sidecar REST/WS Client (`IAsyncDisposable`) & Companion Shell | `Standard` | `DONE` | 1 | `savepoint/P5-T01` | Approved; `net8.0` (`8.0.428`), 11 REST + `/ws/events` `IAsyncDisposable`, Companion Shell, `dotnet build -warnaserror` 0 warn/err, 87/87 xUnit PASS |
| `P5-T02` | Blazor JS Interop Browser Tab Capture (`getDisplayMedia` + `AudioWorklet` 16kHz) & Session Control Panel | `Standard` | `DONE` | 1 | `savepoint/P5-T02` | Approved; 2 vanilla JS files (`AudioWorklet` 16kHz 512-sample → `/ws/audio-in`) + rollback/hot-config/barge-in UI, 109/109 xUnit PASS |
| `P5-T03` | Live SignalR Bilingual Subtitle Stream, Live Glossary Drawer, Ducking Slider, Telemetry Strip & Export UI + `dotnet test` | `Standard` | `DONE` | 1 | `savepoint/P5-T03` | Approved (`milestone/phase-5`); live subtitle ring (200), live glossary hot-update, `/downloads/transcript`, 134/134 xUnit PASS |

---

## Phase 6 — End-to-End Integration, Soak Testing & 1-Click Delivery (3 Tasks — DONE)

| Task ID | Title | Complexity | Status | Attempt | Save Point Tag | Notes |
|---|---|---|---|---|---|---|
| `P6-T01` | End-to-End Pipeline & Blazor-to-Sidecar SLA Verification (VI↔EN↔ZH, p50 < 850ms, p95 < 1000ms, ≤ 4.8 GB) | `Standard` | `DONE` | 1 | `savepoint/P6-T01` | Approved; real RTX 3050 6-dir `ultraFast` TTFA `592.8/675.6ms`, Peak VRAM `2740MB`, 0 hallucinations, Live C#↔Python PASS, 16 pytest + 138 xUnit PASS |
| `P6-T02` | 30-Minute Stability Soak Test & Fault-Injection Hardening | `Deep-Focus` | `DONE` | 1 | `savepoint/P6-T02` | Approved; 36 utterances/6 dirs TTFA `583.9/611.1ms`, VRAM drift `+4MB`, 0 hallucinations, 5/5 live faults PASS (`llama` kill/restart, WS churn, pycaw restore, 10 C# circuits), `TtsStatus` latency fix, 142 xUnit + 32 pytest PASS |
| `P6-T03` | 1-Click Windows Launcher (`start_interpreter.bat` / `scripts/start_app.ps1`: Sidecar `:8001` + `dotnet run` `:5000`) & Demo Guide | `Standard` | `DONE` | 1 | `savepoint/P6-T03` | Approved (`milestone/v1.0-production`); live 1-Click `start_interpreter.bat -SmokeTest` PASS (`12s`, `0` zombies), `USER_GUIDE.md` + `README.md`, 142 xUnit + 108 pytest PASS |

---

## Phase 7 — `v1.1` True-Realtime Hardening & Live Field Fixes (`ADR-005`) (3 Tasks — DONE)

| Task ID | Title | Complexity | Status | Attempt | Save Point Tag | Notes |
|---|---|---|---|---|---|---|
| `P7-T01` | True-Realtime Continuous Latency Overhaul (`≤ 2.0 s`): Priority ASR Queue, Micro-Phrase VAD & Latency-Bounded TTS (`1.35x`) | `Deep-Focus` | `DONE` | 1 | `savepoint/P7-T01` | Approved; continuous 54s speech Processing TTFA `554.8/696.2ms`, Perceived Audio Lag `589.1/1401.4ms` (down from 10s!), 137/137 pytest PASS |
| `P7-T02` | Dynamic Windows Default Audio Output Hot-Swap & 3-Layer Cross-Lingual Proper-Noun Shield (Thai/Foreign Names) | `Deep-Focus` | `DONE` | 1 | `savepoint/P7-T02` | Approved; live Windows default swap `73–85ms` FIFO-preserving + 3-layer sentinel shield (`4/4` live RTX 3050 Thai names verbatim EN/VI/ZH), 138/138 pytest PASS |
| `P7-T03` | Newest-First Live Subtitles, System-Default Audio UI, Quick Proper-Noun Input & Smart 1-Click Launcher (`stop_interpreter.bat`) | `Standard` | `DONE` | 1 | `savepoint/P7-T03` | Approved (`milestone/v1.1-realtime`); newest-first #1 pinned, default Windows audio, quick names box, smart reclaim + `stop_interpreter.bat`, 155 xUnit + 130 pytest PASS |

---

## Phase 8 — `v1.2` Sub-Second Complete-Sentence & Battery-Resilient Realtime (`ADR-006` + `ADR-007`) (2 Tasks — DONE)

| Task ID | Title | Complexity | Status | Attempt | Save Point Tag | Notes |
|---|---|---|---|---|---|---|
| `P8-T01` | Zero Prompt Leakage (Multi-Turn HY-MT Context), Zero `"Silence"` Hallucination Shield & Fast-Speech Rolling ASR Context | `Deep-Focus` | `DONE` | 1 | `savepoint/P8-T01` | Approved; native multi-turn HY-MT (`0/6` leaks, `5/6` KV hits, `47ms` TTFT, `7/7` Thai names), `Silence`/stage shield, rolling ASR tail, 128/128 pytest PASS |
| `P8-T02` | 100% Complete-Sentence Adaptive WSOLA (`1.0x→1.55x`), TTS Dead-Air Trimming & Battery-Resilient Sub-1s Power-Aware AI (`ADR-007`) | `Deep-Focus` | `DONE` | 2 | `savepoint/P8-T02` | Approved (`milestone/v1.2-subsecond-complete`); on 30W battery: `34/34` complete (`0` cuts), TTFA `574/644ms`, Perceived Lag `593/1317ms` (`609ms` on Fast EN `1.25x`), VRAM `1938MB`, 146 pytest + 155 xUnit PASS |

---

## Phase 9 — `v1.3` Semantic Interrogative Preservation & ToBI Prosodic Pauses (`ADR-008`) (1 Task — DONE)

| Task ID | Title | Complexity | Status | Attempt | Save Point Tag | Notes |
|---|---|---|---|---|---|---|
| `P9-T01` | Dynamic EVS Semantic Fragment Coalescer (Interrogative Modality + $F_0$ Rising Pitch) & Controlled ToBI Prosodic Boundary Pauses | `Deep-Focus` | `DONE` | 3 | `savepoint/P9-T01` | Approved (`milestone/v1.3-semantic-prosody`); `6/6` live RTX 3050 questions (`5/6` KV hits), tonal-`vi`/`zh` $F_0$ guard, ToBI `120/260/320 ms` pauses, `12/12` strict gates (`p50 508ms / p95 1215ms`, `fast_en 1148ms`, VRAM `1938MB`), `244` pytest + `155` xUnit + Smoke PASS |

---

## Phase 10 — `v1.4` Hardware-Elastic & Charger-Free 2026 Edge-AI Engine (`ADR-009`) (1 Task — DONE)

| Task ID | Title | Complexity | Status | Attempt | Save Point Tag | Notes |
|---|---|---|---|---|---|---|
| `P10-T01` | Live Mid-Session Power-Transition Hot-Swap (`PowerProfileWatcher`), `llama.cpp` Flash-Attn + Q8_0 KV Cache, P-Core Affinity & 0-GPU `cpu_edge` Tier (`ADR-009`) | `Deep-Focus` | `DONE` | 1 | `savepoint/P10-T01` | Approved (`milestone/v1.4-elastic-edge`); `PowerProfileWatcher` live unplug hot-swap, `-fa on -ctk q8_0 -ctv q8_0 --threads 6`, `cpu_edge` proven `0.00 MB` VRAM, `12/12` strict battery gates (`513/919 ms` TTFA, `534/1417 ms` perceived, `1916 MB` VRAM), `304` pytest + `155` xUnit + Smoke PASS |

---

## Phase 11 — `v1.5` Simultaneous Cabin-Interpreting Discourse Engine & Prosodic Suspension (`ADR-010`) (1 Task — DONE)

| Task ID | Title | Complexity | Status | Attempt | Save Point Tag | Notes |
|---|---|---|---|---|---|---|
| `P11-T01` | Neuro-Symbolic Cabin Interpreter: Salami Cohesive Glue, Structural Anticipation, Seamless Pivoting, Disfluency Compression & Tonal-Safe Prosodic Suspension (`ADR-010`) | `Deep-Focus` | `DONE` | 1 | `savepoint/P11-T01` | Approved (`milestone/v1.5-cabin-interpreter`); `3/3` live RTX 3050 cabin scenarios (`cache_n=160`, `0` leaks, `0` apologies), tonal-safe `,`+`75ms`+`4ms` suspension, EcoQoS TTS fix (`500→75ms`), `12/12` strict battery gates (`498/949ms` TTFA, `516/1387ms` perceived, `1918MB` VRAM), `330` pytest + `155` xUnit + Smoke PASS |

---

## Phase 12 — `v1.6` Compact Spoken Diction, Multi-Voice Studio & Continuous Typewriter Transcript (`ADR-011`) (2 Tasks — DONE)

| Task ID | Title | Complexity | Status | Attempt | Save Point Tag | Notes |
|---|---|---|---|---|---|---|
| `P12-T01` | Zero Over-Gluing, Anti-Replay Continuation, Embedded-WH Guard, Spoken Lexical Condensation & Multi-Voice Studio CPU TTS (`GET /api/tts/voices`, `ttsVoiceId`) | `Deep-Focus` | `DONE` | 1 | `savepoint/P12-T01` | Approved; fixes screenshot bugs (`"và"` spam, replay `"Vẫn là bí ẩn."`, embedded `"how"`), VI/EN/ZH spoken condenser (`28–49%` shorter), 13 local `0.00 MB` VRAM studio voices (`7 VI + 3 EN + 3 ZH`), `12/12` battery gates (`474/990ms`, `534/1409ms`, `1918MB`), `439` pytest + `155` xUnit PASS |
| `P12-T02` | C# `.NET 8.0` Blazor Continuous Typewriter Paragraph Transcript UI, Studio Voice Selector Dropdown & `v1.6-studio-flow` Release | `Standard` | `DONE` | 1 | `savepoint/P12-T02` | Approved (`milestone/v1.6-studio-flow`); C# v1.1 contract sync, default `Văn bản liền mạch` flowing paragraphs + blinking `▍` caret + smart auto-scroll + `Dạng thẻ chi tiết` toggle, 13-voice live hot-switch dropdown, `dotnet build -warnaserror` 0W/0E, `169/169` xUnit, `67/67` pytest, live `v1.6` Smoke PASS (`0` zombies) |

---

## Phase 13 — `v1.7` Turbo Speed, Smart Sentence Segmentation, CPU Multi-Speaker Separation & 10 World Languages (`ADR-012`) (4 Tasks — DONE)

| Task ID | Title | Complexity | Status | Attempt | Save Point Tag | Notes |
|---|---|---|---|---|---|---|
| `P13-T01` | Contract v1.5 (10 Languages + Speaker Fields), `setup_world_models.ps1` & Turbo Translation Speed Acceleration (ASR/MT/TTS/Preload) | `Standard` | `DONE` | 1 | `savepoint/P13-T01` | Approved; Contract v1.5 parity (201 xUnit + 1069 pytest PASS), 9/9 world+diarization ONNX models verified, TTFA `474→422.5 ms` p50 / `963.7 ms` p95, Perceived `534→459.8 ms`, VRAM `2017.9 MB`, `12/12` gates PASS |
| `P13-T02` | High-Precision Acoustic+Semantic Sentence Segmentation & 10-Language Pipeline Engine (`vad`, `asr`, `prosody`, `context`, `discourse`, `mt_client`, `tts`) | `Deep-Focus` | `DONE` | 1 | `savepoint/P13-T02` | Approved; energy-valley VAD + 96ms seam overlap + multi-sentence split + 10-lang shield/MT/prosody/discourse + 26-voice lazy CPU TTS (`0.00 MB` VRAM across `ja/ko/fr/de/es/it/ru`), TTFA `443.9/871.2 ms`, Perceived `459.8/1058.9 ms` (`-350ms` p95!), VRAM `2028.5 MB`, `1087` pytest + `12/12` gates PASS |
| `P13-T03` | 100% CPU Multi-Speaker Diarization (`pyannote` + `3D-Speaker`) & Overlapped Speech Separation (`focusDominant`) + Orchestrator/Exporter Wiring | `Deep-Focus` | `DONE` | 1 | `savepoint/P13-T03` | Approved; `0.00 MB` VRAM CPU (`pyannote` 43.0ms warm, 100% 8/8 clustering, 0.987 overlap detection, STFT Wiener target corr `0.82→0.87` / interferer `0.74→0.52`), `22/22` new + `1109` full pytest PASS |
| `P13-T04` | C# `.NET 8.0` Blazor Cockpit (10 Languages, Speaker Badges, Overlap Isolation & Focus Speaker) + Full E2E Regression & `milestone/v1.7-turbo-diarization-world` | `Standard` | `DONE` | 1 | `savepoint/P13-T04` | Approved (`milestone/v1.7-turbo-diarization-world`); 10-language UI + 3-mode speaker controls + color pills + `Nói song song` + 1-click focus + auto paragraph break, `dotnet build -warnaserror` 0W/0E, `213/213` xUnit, `57/57` pytest, live `v1.7` Smoke PASS (`0` zombies) |

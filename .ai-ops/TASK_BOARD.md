# MASTER TASK BOARD — 7 Phases / 26 Micro-Tasks (`D:\BTL`)

> **Governance:** Edited **ONLY** by **Gemini Neon**. Updated per `ADR-002` (C# .NET 8.0 Blazor Interactive Server + Python AI Engine Sidecar `:8001` + GLM-5.4 Effort Tier Routing).
> **Status Legend:** `TODO` | `ASSIGNED` | `IN_REVIEW` | `CHANGES_REQUESTED` | `DONE` | `REPLANNED`
> **Progress:** `5 / 26` tasks completed (`19.2%`) — Phase 0 DONE (`milestone/phase-0`), Phase 1 in progress (`2/5`)

---

## Phase 0 — Environment Audit, Toolchain & Shared Contracts (3 Tasks)

| Task ID | Title | Effort | Status | Attempt | Save Point Tag | Notes |
|---|---|---|---|---|---|---|
| `P0-T01` | Workstation Hardware/CUDA/Audio/ZCode-CLI Audit & `savepoint.ps1` Hardening | `Low` | `DONE` | 1 | `savepoint/P0-T01` | Approved; Win11 26200, RTX 3050 6GB CUDA 13.3, Python 3.12 pinned, `GUI_RELAY` |
| `P0-T02` | Python 3.12 `.venv`, Core Dependencies & Prebuilt CUDA `llama-server.exe` Setup | `Low` | `DONE` | 1 | `savepoint/P0-T02` | Approved; 58 binary wheels incl. `capture-system-or-process-audio`, `llama-server b13171` CUDA OK, 85 tests PASS |
| `P0-T03` | Core Config, Frozen Python & C# .NET 8.0 Shared DTO Contracts (`camelCase`), Telemetry & `.gitignore` | `High` | `DONE` | 1 | `savepoint/P0-T03` | Approved (`milestone/phase-0`); `dotnet build` 0 err/warn, 67 xUnit + 175 pytest PASS, `ruff` 0 err |

---

## Phase 1 — Empirical Model Benchmarking & Model Lock-In (5 Tasks)

| Task ID | Title | Effort | Status | Attempt | Save Point Tag | Notes |
|---|---|---|---|---|---|---|
| `P1-T01` | Golden Benchmark Audio Dataset (VI/EN/ZH + Silence/Noise) & Evaluation Harness | `Low` | `DONE` | 1 | `savepoint/P1-T01` | Approved; 30 WAV 16kHz PCM16 (3.66 MB), 151 harness tests PASS (264 total), `ruff` 0 err |
| `P1-T02` | ASR Benchmark: `faster-whisper large-v3-turbo INT8` (AlignAtt/Streaming) vs `Qwen3-ASR-0.6B` | `High` | `DONE` | 1 | `savepoint/P1-T02` | Approved; `large-v3-turbo` INT8 delta 1.34 GB VRAM, EN 2.7% WER / ZH 2.2% CER / VI 9.5% WER, Glossary 100%; Qwen3-ASR eliminated (Win incompatible); `int8_float16`+`temp=0` tuning queued for `P1-T05` |
| `P1-T03` | MT Benchmark: `HY-MT1.5-1.8B GGUF` vs `TranslateGemma-4B GGUF` (`llama-server` KV Cache) | `High` | `TODO` | 0 | — | Measures VRAM (≤ 1.8GB), TTFT, tok/s, VI↔EN↔ZH translation fidelity |
| `P1-T04` | CPU TTS Benchmark: `VieNeu-TTS` (VI) + `sherpa-onnx` Kokoro-82M / Piper (EN/ZH) | `High` | `TODO` | 0 | — | Enforces 0 MB VRAM, measures CPU load, TTFA, RTF, intelligibility |
| `P1-T05` | Joint Co-Residency VRAM Stress & End-to-End Synthetic Latency Proof | `Max` | `TODO` | 0 | — | Concurrent ASR + MT + CPU VAD + CPU TTS ≤ 4.8 GB VRAM, TTFA < 1.0s → Neon ADR Lock-In |

---

## Phase 2 — Clean Windows Audio Capture, Output & Auto-Ducking (4 Tasks)

| Task ID | Title | Effort | Status | Attempt | Save Point Tag | Notes |
|---|---|---|---|---|---|---|
| `P2-T01` | Unified 16kHz/32ms Audio Ring Buffer & Windows Device / Process Discovery Service | `Max` | `TODO` | 0 | — | Lists WASAPI devices & capturable meeting PIDs (`Zoom.exe`, `ms-teams.exe`, browsers) |
| `P2-T02` | Windows 11 WASAPI Per-Process Loopback Capture & Physical Microphone Capture | `Max` | `TODO` | 0 | — | `capture-system-or-process-audio` + `sounddevice` mic, verified 0% echo loop |
| `P2-T03` | Direct Local Headphone Output Engine & Adaptive Speed Catch-Up (`1.0x → 1.25x`) | `Max` | `TODO` | 0 | — | Low-latency `sounddevice` playback queue with pitch-preserving speed controller |
| `P2-T04` | `pycaw` Per-App Auto-Ducking Controller with Smooth Ramp & Crash-Safe Restore | `High` | `TODO` | 0 | — | COM-safe worker thread; restores exact original volume on stop/exception/exit |

---

## Phase 3 — Streaming AI Pipeline Modules (5 Tasks)

| Task ID | Title | Effort | Status | Attempt | Save Point Tag | Notes |
|---|---|---|---|---|---|---|
| `P3-T01` | Silero VAD v5 (CPU ONNX) Dual-Mode Endpointing (⚡ Ultra-Fast vs 🎯 Balanced) | `High` | `TODO` | 0 | — | 32ms frames, 256ms pre-speech ring buffer, 0 MB VRAM |
| `P3-T02` | Streaming ASR Worker (GPU) + 4-Layer Hallucination Shield + Live Glossary Bias | `Max` | `TODO` | 0 | — | Incremental partial/final clause emission with zero phantom outputs on silence |
| `P3-T03` | Isolated `llama-server` Process Manager & SSE Token-Streaming MT Client | `Max` | `TODO` | 0 | — | Windows Job Object cleanup, KV prompt caching, health checks & auto-restart |
| `P3-T04` | 3-Sentence Sliding Context Manager, Live Glossary Formatter & Clause Chunker | `High` | `TODO` | 0 | — | Emits first speakable phrase immediately for overlapped MT→TTS execution |
| `P3-T05` | Language-Routed CPU TTS Engine (`VieNeu-TTS` VI + `sherpa-onnx` EN/ZH) | `High` | `TODO` | 0 | — | 0 MB VRAM streaming synthesis with language switching and adaptive speed hook |

---

## Phase 4 — Overlapped Orchestrator & Python AI Engine Sidecar API (`127.0.0.1:8001`) (3 Tasks)

| Task ID | Title | Effort | Status | Attempt | Save Point Tag | Notes |
|---|---|---|---|---|---|---|
| `P4-T01` | 3-Stage Overlapped Async Pipeline Orchestrator with Backpressure & Cancellation | `Max` | `TODO` | 0 | — | Connects Audio/VAD → ASR → MT → TTS → Headphone/Ducking concurrently |
| `P4-T02` | Python AI Sidecar FastAPI REST API (`127.0.0.1:8001`: Devices, Processes, Session, Glossary, Export, Health) | `High` | `TODO` | 0 | — | Updated per `ADR-002`: strict `camelCase` JSON matching C# `V2VInterpreter.Contracts`, `.txt`/`.md`/`.srt` export |
| `P4-T03` | Python AI Sidecar WebSocket Hubs (`/ws/events`, `/ws/audio-in`), CORS (`localhost:5000`) & Lifespan Cleanup | `High` | `TODO` | 0 | — | Updated per `ADR-002`: streams events to C# Blazor + ingests 16kHz PCM from Blazor JS Interop `AudioWorklet` |

---

## Phase 5 — C# .NET 8.0 Blazor Interactive Server Web Cockpit (`http://localhost:5000`) (3 Tasks — Replanned via `ADR-002`)

| Task ID | Title | Effort | Status | Attempt | Save Point Tag | Notes |
|---|---|---|---|---|---|---|
| `P5-T01` | C# .NET 8.0 Blazor Interactive Server App (`web/V2VInterpreter.Web`), Sidecar REST/WS Client (`IAsyncDisposable`) & Companion Shell | `High` | `TODO` | 0 | — | Replanned (`ADR-002`): replaces React/Vite/TS; compact sidebar-friendly Blazor cockpit, `dotnet build` 0 errors |
| `P5-T02` | Blazor JS Interop Browser Tab Capture (`getDisplayMedia` + `AudioWorklet` 16kHz) & Session Control Panel | `High` | `TODO` | 0 | — | Replanned (`ADR-002`): 1 minimal JS Interop pair streaming PCM to `:8001/ws/audio-in` + Source/Device/Process/Language/Mode UI |
| `P5-T03` | Live SignalR Bilingual Subtitle Stream, Live Glossary Drawer, Ducking Slider, Telemetry Strip & Export UI + `dotnet test` | `High` | `TODO` | 0 | — | Replanned (`ADR-002`): full realtime SignalR UI + xUnit service/UI tests (`dotnet test` 100% PASS) |

---

## Phase 6 — End-to-End Integration, Soak Testing & 1-Click Delivery (3 Tasks)

| Task ID | Title | Effort | Status | Attempt | Save Point Tag | Notes |
|---|---|---|---|---|---|---|
| `P6-T01` | End-to-End Pipeline & Blazor-to-Sidecar SLA Verification (VI↔EN↔ZH, p50 < 850ms, p95 < 1000ms, ≤ 4.8 GB) | `High` | `TODO` | 0 | — | Automated E2E across all 6 language directions, both speed modes, and C#↔Python contract round-trip |
| `P6-T02` | 30-Minute Stability Soak Test & Fault-Injection Hardening | `Max` | `TODO` | 0 | — | Verifies zero VRAM leak, zero hallucination spam, volume restoration, Blazor circuit cleanup & zero zombies |
| `P6-T03` | 1-Click Windows Launcher (`start_interpreter.bat` / `scripts/start_app.ps1`: Sidecar `:8001` + `dotnet run` `:5000`) & Demo Guide | `Low` | `TODO` | 0 | — | Final Milestone `milestone/v1.0-production`, full `pytest` + `dotnet build`/`dotnet test` gate, non-technical Vietnamese user guide |

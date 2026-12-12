# MASTER TASK BOARD — 7 Phases / 26 Micro-Tasks (`D:\BTL`)

> **Governance:** Edited **ONLY** by **Gemini Neon**.
> **Status Legend:** `TODO` | `ASSIGNED` | `IN_REVIEW` | `CHANGES_REQUESTED` | `DONE` | `REPLANNED`
> **Progress:** `1 / 26` tasks completed (`3.8%`)

---

## Phase 0 — Environment Audit, Toolchain & Project Scaffolding (3 Tasks)

| Task ID | Title | Status | Attempt | Save Point Tag | Notes |
|---|---|---|---|---|---|
| `P0-T01` | Workstation Hardware/CUDA/Audio/ZCode-CLI Audit & `savepoint.ps1` Hardening | `DONE` | 1 | `savepoint/P0-T01` | Approved; Win11 26200, RTX 3050 6GB CUDA 13.3, Python 3.12 pinned, `GUI_RELAY` |
| `P0-T02` | Python Venv, Core Dependencies, `llama-server` Binary Setup & Repo Scaffolding | `TODO` | 0 | — | Creates `.venv`, installs validated packages, verifies `llama-server.exe` CUDA startup |
| `P0-T03` | Core Config, Frozen Domain Contracts, Structured Logger & GPU/CPU Telemetry Utility | `TODO` | 0 | — | Pydantic schemas (`contracts/`), `pynvml` VRAM monitor, Windows-safe config loader |

---

## Phase 1 — Empirical Model Benchmarking & Model Lock-In (5 Tasks)

| Task ID | Title | Status | Attempt | Save Point Tag | Notes |
|---|---|---|---|---|---|
| `P1-T01` | Golden Benchmark Audio Dataset (VI/EN/ZH + Silence/Noise) & Evaluation Harness | `TODO` | 0 | — | Standardized 16kHz test corpus + automated WER/CER/Latency/VRAM profiler |
| `P1-T02` | ASR Benchmark: `faster-whisper large-v3-turbo INT8` (AlignAtt/Streaming) vs `Qwen3-ASR-0.6B` | `TODO` | 0 | — | Measures VRAM (≤ 1.7GB), VI/EN/ZH accuracy, streaming chunk TTFT |
| `P1-T03` | MT Benchmark: `HY-MT1.5-1.8B GGUF` vs `TranslateGemma-4B GGUF` (`llama-server` KV Cache) | `TODO` | 0 | — | Measures VRAM (≤ 1.8GB), TTFT, tok/s, VI↔EN↔ZH translation fidelity |
| `P1-T04` | CPU TTS Benchmark: `VieNeu-TTS` (VI) + `sherpa-onnx` Kokoro-82M / Piper (EN/ZH) | `TODO` | 0 | — | Enforces 0 MB VRAM, measures CPU load, TTFA, RTF, intelligibility |
| `P1-T05` | Joint Co-Residency VRAM Stress & End-to-End Synthetic Latency Proof | `TODO` | 0 | — | Concurrent ASR + MT + CPU VAD + CPU TTS ≤ 4.8 GB VRAM, TTFA < 1.0s → Neon ADR Lock-In |

---

## Phase 2 — Clean Windows Audio Capture, Output & Auto-Ducking (4 Tasks)

| Task ID | Title | Status | Attempt | Save Point Tag | Notes |
|---|---|---|---|---|---|
| `P2-T01` | Unified 16kHz/32ms Audio Ring Buffer & Windows Device / Process Discovery Service | `TODO` | 0 | — | Lists WASAPI devices & capturable meeting PIDs (`Zoom.exe`, `ms-teams.exe`, browsers) |
| `P2-T02` | Windows 11 WASAPI Per-Process Loopback Capture & Physical Microphone Capture | `TODO` | 0 | — | `capture-system-or-process-audio` + `sounddevice` mic, verified 0% echo loop |
| `P2-T03` | Direct Local Headphone Output Engine & Adaptive Speed Catch-Up (`1.0x → 1.25x`) | `TODO` | 0 | — | Low-latency `sounddevice` playback queue with pitch-preserving speed controller |
| `P2-T04` | `pycaw` Per-App Auto-Ducking Controller with Smooth Ramp & Crash-Safe Restore | `TODO` | 0 | — | COM-safe worker thread; restores exact original volume on stop/exception/exit |

---

## Phase 3 — Streaming AI Pipeline Modules (5 Tasks)

| Task ID | Title | Status | Attempt | Save Point Tag | Notes |
|---|---|---|---|---|---|
| `P3-T01` | Silero VAD v5 (CPU ONNX) Dual-Mode Endpointing (⚡ Ultra-Fast vs 🎯 Balanced) | `TODO` | 0 | — | 32ms frames, 256ms pre-speech ring buffer, 0 MB VRAM |
| `P3-T02` | Streaming ASR Worker (GPU) + 4-Layer Hallucination Shield + Live Glossary Bias | `TODO` | 0 | — | Incremental partial/final clause emission with zero phantom outputs on silence |
| `P3-T03` | Isolated `llama-server` Process Manager & SSE Token-Streaming MT Client | `TODO` | 0 | — | Windows Job Object cleanup, KV prompt caching, health checks & auto-restart |
| `P3-T04` | 3-Sentence Sliding Context Manager, Live Glossary Formatter & Clause Chunker | `TODO` | 0 | — | Emits first speakable phrase immediately for overlapped MT→TTS execution |
| `P3-T05` | Language-Routed CPU TTS Engine (`VieNeu-TTS` VI + `sherpa-onnx` EN/ZH) | `TODO` | 0 | — | 0 MB VRAM streaming synthesis with language switching and adaptive speed hook |

---

## Phase 4 — Overlapped Orchestrator & FastAPI Realtime Backend (3 Tasks)

| Task ID | Title | Status | Attempt | Save Point Tag | Notes |
|---|---|---|---|---|---|
| `P4-T01` | 3-Stage Overlapped Async Pipeline Orchestrator with Backpressure & Cancellation | `TODO` | 0 | — | Connects Audio/VAD → ASR → MT → TTS → Headphone/Ducking concurrently |
| `P4-T02` | FastAPI REST API (Devices, Processes, Session, Live Glossary CRUD, Export, Health) | `TODO` | 0 | — | Full OpenAPI contracts, `.txt`/`.md`/`.srt` transcript export |
| `P4-T03` | FastAPI WebSocket Hubs (`/ws/events` & `/ws/audio-in`) & Lifespan Cleanup | `TODO` | 0 | — | Real-time subtitle/telemetry broadcast + Browser Tab Capture PCM ingestion |

---

## Phase 5 — Compact Web Cockpit Frontend (3 Tasks)

| Task ID | Title | Status | Attempt | Save Point Tag | Notes |
|---|---|---|---|---|---|
| `P5-T01` | React + Vite + TypeScript (Strict) + Tailwind Scaffold & Compact Companion Shell | `TODO` | 0 | — | Clean companion layout (`420px+` sidebar or desktop), typed API/WS client |
| `P5-T02` | Browser Tab Capture (`getDisplayMedia` + `AudioWorklet` 16kHz) & Session Controls | `TODO` | 0 | — | Source/Device/Process picker, VI↔EN↔ZH selector, ⚡ Ultra-Fast / 🎯 Balanced toggle |
| `P5-T03` | Live Bilingual Subtitle Stream, Live Glossary Drawer, Ducking & Telemetry Strip | `TODO` | 0 | — | Partial→final smooth updates, live TTFA/VRAM/speed telemetry, transcript export |

---

## Phase 6 — End-to-End Integration, Soak Testing & 1-Click Delivery (3 Tasks)

| Task ID | Title | Status | Attempt | Save Point Tag | Notes |
|---|---|---|---|---|---|
| `P6-T01` | End-to-End Pipeline SLA Verification (VI↔EN↔ZH, p50 < 850ms, p95 < 1000ms, ≤ 4.8 GB) | `TODO` | 0 | — | Automated E2E verification across all 6 language directions and both speed modes |
| `P6-T02` | 30-Minute Stability Soak Test & Fault-Injection Hardening | `TODO` | 0 | — | Verifies zero VRAM leak, zero hallucination spam, volume restoration & zero zombies |
| `P6-T03` | Production Static Bundle, 1-Click Windows Launcher (`start_interpreter.bat`) & Demo Guide | `TODO` | 0 | — | Final Milestone `milestone/v1.0-production` + non-technical Vietnamese user guide |

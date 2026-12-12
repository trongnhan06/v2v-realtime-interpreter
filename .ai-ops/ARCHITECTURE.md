# SYSTEM ARCHITECTURE — Realtime Voice-to-Voice Personal Meeting Interpreter (`D:\BTL`)

> **Version:** 2.0 (`ADR-002`: C# .NET 8.0 Blazor Interactive Server Web App + Python AI Engine Sidecar)
> **Target Machine:** Windows 11 Build 26200 | NVIDIA RTX 3050 6 GB VRAM (CUDA 13.3) | Intel Core i7-13620H CPU | .NET 8.0.428 SDK

---

## 1. Architectural Overview

The application is a **single-user Localhost Real-Time Companion Interpreter** structured as a **C# .NET 8.0 Blazor Interactive Server Web App (`http://localhost:5000`)** communicating over localhost REST/WebSocket (`< 2 ms`) with a **Python 3.12 AI Engine Sidecar (`http://127.0.0.1:8001`)** that manages Windows audio I/O, GPU ASR, an isolated **`llama-server.exe` (`127.0.0.1:8081`)** MT process, and 100% CPU VAD + TTS.

```mermaid
flowchart LR
    subgraph Web["C# .NET 8.0 Blazor Interactive Server (http://localhost:5000)"]
        UI["Compact Companion Cockpit\nSignalR Realtime Subtitles,\nGlossary, Ducking, Telemetry"]
        JS["Minimal JS Interop\ngetDisplayMedia + AudioWorklet\n(16kHz Mono Int16 PCM)"]
        SVC["SidecarClient & EventStreamService\n(HttpClient + ClientWebSocket\nIAsyncDisposable)"]
    end

    subgraph Sidecar["Python 3.12 AI Engine Sidecar (127.0.0.1:8001)"]
        subgraph Ingress["1. Clean Audio Ingress (16kHz / 32ms Mono Float32)"]
            A1["Mode A: Win11 WASAPI\nPer-Process Loopback\n(Zoom.exe / ms-teams.exe)"]
            A2["Mode B: WS /ws/audio-in\n(Browser Tab PCM Stream)"]
            A3["Mode C: Physical Mic\n(sounddevice)"]
        end

        subgraph CPU1["2. Endpointing (CPU - 0 MB VRAM)"]
            VAD["Silero VAD v5 (ONNX CPU)\nPre-Speech Ring Buffer\nUltra-Fast / Balanced Gate"]
        end

        subgraph GPU1["3. Streaming ASR (GPU <= 1.7 GB)"]
            ASR["Streaming ASR Worker\n+ 4-Layer Hallucination Shield\n+ Live Glossary Bias"]
        end

        subgraph CPU2["5. Streaming TTS Router (CPU - 0 MB VRAM)"]
            TTS["TTS Router\nVI: VieNeu-TTS (CPU)\nEN/ZH: sherpa-onnx (CPU)"]
        end

        subgraph Output["6. Headphone Output & Auto-Ducking"]
            OUT["sounddevice Direct Headphone\nAdaptive Speed (1.0x -> 1.25x)"]
            DUCK["pycaw Per-App Auto-Ducking\n(Smooth Ramp + Crash-Safe Restore)"]
        end
    end

    subgraph GPU2["4. Isolated MT Process (GPU <= 1.8 GB)"]
        MT["llama-server.exe (127.0.0.1:8081)\nKV Prompt Cache + 3-Sent Context\n+ Live Glossary + Clause Chunker"]
    end

    JS -->|"Binary PCM WS (< 2ms)"| A2
    UI <-->|"SignalR Circuit"| SVC
    SVC <-->|"REST /api/* & WS /ws/events"| Sidecar
    A1 --> VAD
    A2 --> VAD
    A3 --> VAD
    VAD -->|"Active Speech Chunks"| ASR
    ASR -->|"Stable Partial / Final Clause"| MT
    MT -->|"First Speakable Phrase (SSE)"| TTS
    TTS -->|"PCM Audio Chunks"| OUT
    OUT <-->|"Playback Active Signal"| DUCK
```

---

## 2. Resource & Latency Budgets

### 2.1 GPU VRAM Budget (Hard Ceiling: ≤ 4.80 GB / 6.00 GB)

| Component | Device | Process | Budget Ceiling | Notes |
|---|---|---|---|---|
| C# .NET 8.0 Blazor Web App | CPU | `V2VInterpreter.Web` (`:5000`) | **0.00 GB** | Lightweight Kestrel + SignalR server (~80–150 MB RAM) |
| Silero VAD v5 (ONNX) | CPU (i7-13620H) | Python Sidecar (`:8001`) | **0.00 GB** | CPU-only `onnxruntime` (~3–5% of 1 core) |
| Streaming ASR Engine | GPU (RTX 3050) | Python Sidecar (`:8001`) | **≤ 1.70 GB** | `faster-whisper large-v3-turbo INT8` vs `Qwen3-ASR-0.6B` |
| Streaming MT Engine | GPU (RTX 3050) | Isolated `llama-server.exe` (`:8081`) | **≤ 1.80 GB** | `HY-MT1.5-1.8B GGUF` vs `TranslateGemma-4B GGUF`, `n_ctx=1024`, KV cache |
| TTS Router (`VieNeu-TTS` + `sherpa-onnx`) | CPU (i7-13620H) | Python Sidecar (`:8001`) | **0.00 GB** | 100% CPU, multi-threaded |
| CUDA Context Overhead + Safety Buffer | GPU (RTX 3050) | Dual-process CUDA runtime | **≤ 1.30 GB** | Covers 2 CUDA contexts + scratchpads |
| **TOTAL SYSTEM AI PEAK** | **RTX 3050 6GB** | **All AI Processes** | **≤ 4.80 GB** | Leaves ≥ 1.20 GB for Windows 11 DWM + Zoom/Teams/Browser |

### 2.2 Processing TTFA Latency Waterfall (Ultra-Fast Mode SLA: p50 < 850 ms, p95 < 1000 ms)

| Stage | Target p50 | Target p95 | Key Optimization |
|---|---|---|---|
| Audio Frame Capture + VAD Endpoint Commit | 60 ms | 90 ms | 32ms native Silero frames, zero-copy ring buffer |
| Incremental ASR Finalization of Active Clause | 240 ms | 300 ms | Overlapped streaming decode |
| MT TTFT + First Speakable Phrase (6–10 tokens) | 230 ms | 310 ms | Isolated `llama-server` with KV Prompt Cache (`cache_prompt: true`) |
| CPU TTS First-Chunk Synthesis (TTFA) | 180 ms | 240 ms | Phrase-level dispatch on 16-thread i7-13620H CPU |
| Playback Buffer Handoff + Ducking Trigger | 30 ms | 40 ms | Pre-opened `sounddevice` WASAPI stream |
| **Total Processing TTFA** | **~740 ms (< 850 ms)** | **~980 ms (< 1000 ms)** | Overlapped 3-stage concurrency (Blazor UI updates asynchronously via WS/SignalR — zero audio-path blocking) |

---

## 3. Core Subsystems Specification

### 3.1 Clean Audio Ingress (Zero Echo Loop)
Unified internal audio frame contract: `16,000 Hz`, `mono`, `float32` (`[-1.0, 1.0]`), `512 samples = 32.0 ms`.
1. **Mode A — Windows 11 WASAPI Per-Process Loopback:** `capture-system-or-process-audio` (`1.4.1` prebuilt wheel verified in `P0-T02`) targeting a selected meeting PID (`Zoom.exe`, `ms-teams.exe`, `chrome.exe`, `msedge.exe`). Captures only the target process tree → 0% acoustic echo.
2. **Mode B — Browser Tab Capture (Blazor JS Interop):** `web/V2VInterpreter.Web/wwwroot/js/tabAudioCapture.js` calls `navigator.mediaDevices.getDisplayMedia({ audio: true, video: true })`, downsamples via `AudioWorklet` (`pcmWorkletProcessor.js`) to `16kHz mono Int16` (32ms frames), and streams binary frames directly to `ws://127.0.0.1:8001/ws/audio-in` (`< 2 ms` localhost latency, zero SignalR binary overhead).
3. **Mode C — Physical Microphone:** Local `sounddevice` WASAPI input for in-person meetings.

### 3.2 Dual-Mode Endpointing (Silero VAD v5 on CPU)
- Pre-speech ring buffer: `256 ms` (8 frames).
- **⚡ Ultra-Fast (`< 1.0s`):** `min_silence_duration_ms = 240`, `max_clause_duration_ms = 2800`, incremental ASR streaming every `320–480 ms`.
- **🎯 Balanced (`~1.3–1.8s`):** `min_silence_duration_ms = 550`, `max_clause_duration_ms = 6500`.

### 3.3 Streaming ASR & 4-Layer Hallucination Shield
- Phase 1 candidates: `faster-whisper large-v3-turbo INT8` (`SimulStreaming` AlignAtt / LocalAgreement) vs `Qwen3-ASR-0.6B`.
- 4-layer Hallucination Shield: (1) VAD ratio + RMS gate, (2) `no_speech_prob` / `avg_logprob` / `compression_ratio` gate, (3) VI/EN/ZH phantom blocklist, (4) consecutive n-gram loop filter.
- Live Glossary terms dynamically injected into ASR biasing.

### 3.4 Isolated Token-Streaming MT (`llama-server.exe` on `127.0.0.1:8081`)
- Managed by `LlamaServerManager` with Windows Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) + explicit shutdown cleanup.
- Phase 1 candidates: `HY-MT1.5-1.8B GGUF` vs `TranslateGemma-4B GGUF` (`--ctx-size 1024`, `--n-gpu-layers 99`, KV Prompt Cache enabled).
- Rolling 3-sentence context window + Live Glossary prompt block + Incremental Clause Chunker dispatching first speakable phrase immediately to CPU TTS.

### 3.5 Language-Routed CPU TTS & Adaptive Speed Catch-Up
- `vi` → `VieNeu-TTS` (CPU ONNX/GGUF); `en` & `zh` → `sherpa-onnx` (`Kokoro-82M` / `Piper` CPU). Strict 0 MB VRAM.
- Adaptive Speed Catch-Up (`1.00x → 1.10x → 1.18x → 1.25x`) based on queued headphone audio depth with smooth hysteresis.

### 3.6 Direct Headphone Output & `pycaw` Auto-Ducking
- Dedicated `sounddevice` WASAPI output stream to selected headphone device.
- `pycaw` per-app volume ducking on a COM-initialized worker thread (`CoInitialize`/`CoUninitialize`) with smooth attack/release ramp and unconditional volume restoration (`try/finally`, `atexit`, signal handlers, FastAPI lifespan shutdown).

### 3.7 C# .NET 8.0 Blazor Interactive Server Web Cockpit (`http://localhost:5000`)
- **Projects:**
  - `web/V2VInterpreter.Contracts/` — Shared C# `record` DTOs & enums (`camelCase` JSON parity with Python Sidecar `Pydantic v2` models).
  - `web/V2VInterpreter.Web/` — ASP.NET Core 8.0 Blazor Interactive Server app:
    - `Services/ISidecarApiClient.cs` & `SidecarApiClient.cs` (typed `HttpClient` → `http://127.0.0.1:8001/api/*`).
    - `Services/SidecarEventStreamService.cs` (`ClientWebSocket` → `ws://127.0.0.1:8001/ws/events`, auto-reconnect with backoff, strongly typed events pushed to Blazor components via `InvokeAsync(StateHasChanged)`, clean `IAsyncDisposable`).
    - `Components/` — Compact Companion Shell (`420px–540px` sidebar friendly + responsive desktop view): Source/Process/Headphone Pickers, VI↔EN↔ZH Language Selector + Swap, ⚡ Ultra-Fast / 🎯 Balanced Toggle, Auto-Ducking Slider, Live Bilingual Subtitle Stream (smooth partial→final updates), Live Glossary Drawer, Telemetry Strip (TTFA ms, VRAM GB, Speed multiplier, Sidecar/llama health), Transcript Export (`.txt`/`.md`/`.srt`).
    - `wwwroot/js/tabAudioCapture.js` + `wwwroot/js/pcmWorkletProcessor.js` — minimal JS Interop for Browser Tab Capture.
  - `web/V2VInterpreter.Tests/` — `xUnit` tests validating JSON `camelCase` round-trip parity with Python contracts, `SidecarApiClient`, `SidecarEventStreamService` disposal/reconnection, and UI state logic.

---

## 4. Target Repository Layout

```text
D:\BTL\
├── .ai-ops/                    # Gemini Neon Control Plane (STATE, plans, contracts, ADRs, logs)
│   ├── ADR/                    # ADR-002 (Web Stack .NET 8 Blazor) + Phase 1 Model Lock-In ADRs
│   ├── contracts/              # Frozen Sidecar REST/WS JSON contracts (camelCase)
│   ├── prompts/                # Master prompts (Neon & GLM)
│   ├── reports/                # GLM-5.4 execution reports
│   ├── reviews/                # Gemini Neon audit verdicts
│   └── tasks/                  # 10-section Micro-Task Work Orders
├── backend/                    # Python 3.12 AI Engine Sidecar (127.0.0.1:8001)
│   ├── app/
│   │   ├── api/                # FastAPI REST routes & WebSockets (/ws/events, /ws/audio-in)
│   │   ├── audio/              # Ring buffer, WASAPI loopback, Mic, Headphone output, Auto-Ducking
│   │   ├── core/               # Config, camelCase Pydantic contracts, logging, pynvml telemetry
│   │   ├── pipeline/           # VAD, Streaming ASR, Hallucination Shield, MT, Chunker, TTS, Orchestrator
│   │   └── main.py             # FastAPI Sidecar entrypoint + lifespan cleanup
│   ├── pyproject.toml
│   └── requirements.txt
├── web/                        # C# .NET 8.0 Blazor Interactive Server Web App (http://localhost:5000)
│   ├── global.json             # Pins .NET SDK 8.0.428 (rollForward: latestFeature)
│   ├── V2VInterpreter.sln
│   ├── V2VInterpreter.Contracts/   # Shared C# record DTOs & enums (net8.0)
│   ├── V2VInterpreter.Web/         # Blazor Interactive Server Web App (net8.0)
│   └── V2VInterpreter.Tests/       # xUnit tests (net8.0)
├── benchmarks/                 # Environment audit + Phase 1 Golden Audio & empirical benchmarks
├── models/                     # Git-ignored local AI weights & llama-bin/llama-server.exe
├── scripts/                    # savepoint.ps1, env_audit.py, setup_llama_server.ps1, start_app.ps1
├── tests/                      # Python pytest unit, integration, and soak tests
├── start_interpreter.bat       # 1-Click Windows launcher (Sidecar :8001 + Blazor :5000)
└── README.md
```

---

## 5. Localhost Sidecar API & WebSocket Surface (`127.0.0.1:8001`)

All JSON payloads strictly follow **`camelCase`** naming (`D:\BTL\.ai-ops\contracts\sidecar_contract.md`):
- **REST (`http://127.0.0.1:8001/api/...`):**
  - `GET /api/health` — Sidecar status, `llama-server` status, loaded models, GPU VRAM MB, CPU %.
  - `GET /api/audio/devices` — Input (mic) and output (headphone) WASAPI devices.
  - `GET /api/audio/processes` — Capturable Windows meeting processes (`Zoom.exe`, `ms-teams.exe`, browsers) with PIDs.
  - `POST /api/session/start` / `POST /api/session/stop` / `PATCH /api/session/config` — Session lifecycle & live config updates.
  - `GET /api/glossary` / `PUT /api/glossary` — Manage Live Glossary terms.
  - `GET /api/transcript/export?format=txt|md|srt` — Export current session bilingual transcript.
- **WebSockets:**
  - `WS ws://127.0.0.1:8001/ws/events` — Sidecar → Blazor C# `SidecarEventStreamService` stream (`partialAsr`, `finalAsr`, `partialMt`, `finalMt`, `ttsStatus`, `telemetry`, `duckingState`, `error`).
  - `WS ws://127.0.0.1:8001/ws/audio-in` — Browser JS Interop `AudioWorklet` → Sidecar binary stream of `16kHz mono Int16` PCM frames.

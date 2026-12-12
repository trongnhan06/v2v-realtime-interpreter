# SYSTEM ARCHITECTURE — Realtime Voice-to-Voice Personal Meeting Interpreter (`D:\BTL`)

> **Version:** 1.0 (Pre-Benchmark Baseline — Exact ASR/MT/TTS winning checkpoints to be locked via Phase 1 ADRs)
> **Target Machine:** Windows 11 | NVIDIA RTX 3050 6 GB VRAM | Intel Core i7-13620H CPU

---

## 1. Architectural Overview

The application is a **single-user Localhost Real-Time Companion Interpreter** that runs alongside Zoom, MS Teams, Google Meet, or in-person speech. It captures meeting audio with **0% echo feedback**, runs a **3-stage overlapped streaming AI pipeline** split cleanly across GPU (ASR + isolated `llama-server` MT) and CPU (VAD + Language-Routed TTS), plays translated speech directly to the user's headphones with **Adaptive Speed Catch-Up**, and automatically ducks the meeting app's volume while the AI speaks.

```mermaid
flowchart LR
    subgraph Ingress["1. Clean Audio Ingress (16kHz / 32ms Mono Float32)"]
        A1["Mode A: Win11 WASAPI\nPer-Process Loopback\n(Zoom.exe / ms-teams.exe)"]
        A2["Mode B: Browser Tab\ngetDisplayMedia + AudioWorklet\n(WS /ws/audio-in)"]
        A3["Mode C: Physical Mic\n(sounddevice)"]
    end

    subgraph CPU1["2. Endpointing (CPU - 0 MB VRAM)"]
        VAD["Silero VAD v5 (ONNX)\nPre-Speech Ring Buffer\nUltra-Fast / Balanced Gate"]
    end

    subgraph GPU1["3. Streaming ASR (GPU <= 1.7 GB)"]
        ASR["Streaming ASR Worker\n+ Hallucination Shield\n+ Live Glossary Bias"]
    end

    subgraph GPU2["4. Isolated MT Process (GPU <= 1.8 GB)"]
        MT["llama-server (127.0.0.1:8081)\nKV Prompt Cache + 3-Sent Context\n+ Live Glossary + Clause Chunker"]
    end

    subgraph CPU2["5. Streaming TTS Router (CPU - 0 MB VRAM)"]
        TTS["TTS Router\nVI: VieNeu-TTS (CPU)\nEN/ZH: sherpa-onnx (CPU)"]
    end

    subgraph Output["6. Headphone Output & Auto-Ducking"]
        OUT["sounddevice Direct Headphone\nAdaptive Speed (1.0x -> 1.25x)"]
        DUCK["pycaw Per-App Auto-Ducking\n(Smooth Ramp + Crash-Safe Restore)"]
    end

    subgraph UI["7. Compact Web Cockpit (React + TS)"]
        WEB["127.0.0.1:8000 / :5173\nDual Subtitles, Glossary,\nControls, Telemetry Strip"]
    end

    A1 --> VAD
    A2 --> VAD
    A3 --> VAD
    VAD -->|"Active Speech Chunks"| ASR
    ASR -->|"Stable Partial / Final Clause"| MT
    MT -->|"First Speakable Phrase (SSE)"| TTS
    TTS -->|"PCM Audio Chunks"| OUT
    OUT <-->|"Playback Active Signal"| DUCK
    ASR -.->|"WS /ws/events"| WEB
    MT -.->|"WS /ws/events"| WEB
    OUT -.->|"Telemetry"| WEB
```

---

## 2. Resource & Latency Budgets

### 2.1 GPU VRAM Budget (Hard Ceiling: ≤ 4.80 GB / 6.00 GB)

| Component | Device | Process | Budget Ceiling | Notes |
|---|---|---|---|---|
| Silero VAD v5 (ONNX) | CPU (i7-13620H) | Backend Python | **0.00 GB** | ~3–5% of 1 CPU core |
| Streaming ASR Engine | GPU (RTX 3050) | Backend Python (CTranslate2 / ONNX / PyTorch) | **≤ 1.70 GB** | `faster-whisper large-v3-turbo INT8` vs `Qwen3-ASR-0.6B` |
| Streaming MT Engine | GPU (RTX 3050) | Isolated `llama-server.exe` (`:8081`) | **≤ 1.80 GB** | `HY-MT1.5-1.8B GGUF` vs `TranslateGemma-4B GGUF`, `n_ctx=1024`, KV prompt cache |
| TTS Router (`VieNeu-TTS` + `sherpa-onnx`) | CPU (i7-13620H) | Backend Python | **0.00 GB** | 100% CPU, multi-threaded ONNX/GGUF |
| CUDA Context Overhead + Safety Buffer | GPU (RTX 3050) | Dual-process CUDA runtime | **≤ 1.30 GB** | Covers 2 CUDA contexts + peak scratchpads |
| **TOTAL SYSTEM AI PEAK** | **RTX 3050 6GB** | **All AI Processes** | **≤ 4.80 GB** | Leaves ≥ 1.20 GB for Windows 11 DWM + Zoom/Teams/Browser |

### 2.2 Processing TTFA Latency Waterfall (Ultra-Fast Mode SLA: p50 < 850 ms, p95 < 1000 ms)

*Processing TTFA* is measured from the end of a short spoken clause (endpoint trigger / stable AlignAtt confirmation) to the first translated PCM audio chunk queued into `sounddevice`:

| Stage | Target p50 | Target p95 | Key Optimization |
|---|---|---|---|
| Audio Frame Capture + VAD Endpoint Commit | 60 ms | 90 ms | 32ms native Silero frames, zero-copy ring buffer |
| Incremental ASR Finalization of Active Clause | 240 ms | 300 ms | Overlapped streaming decode (decode starts *before* pause) |
| MT TTFT + First Speakable Phrase (6–10 tokens) | 230 ms | 310 ms | Local `llama-server` with KV Prompt Cache (`cache_prompt: true`), no thinking tokens |
| CPU TTS First-Chunk Synthesis (TTFA) | 180 ms | 240 ms | Phrase-level dispatch on multi-core i7-13620H CPU |
| Playback Buffer Handoff + Ducking Trigger | 30 ms | 40 ms | Pre-opened `sounddevice` WASAPI stream |
| **Total Processing TTFA** | **~740 ms (< 850 ms)** | **~980 ms (< 1000 ms)** | Overlapped 3-stage concurrency |

---

## 3. Core Subsystems Specification

### 3.1 Clean Audio Ingress (Zero Echo Loop)
All 3 capture sources normalize audio into an identical internal frame contract:
- **Sample Rate:** `16,000 Hz`
- **Channels:** `1` (Mono)
- **Format:** `float32` normalized to `[-1.0, 1.0]`
- **Chunk Size:** `512 samples` (`32.0 ms` exact Silero VAD v5 window)
- **Metadata:** monotonic `timestamp_ms`, `source_mode`, `rms_db`

Capture modes:
1. **Mode A — Windows 11 WASAPI Per-Process Loopback:** Uses `capture-system-or-process-audio` (Windows `AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS`, `PROCESS_LOOPBACK_MODE_INCLUDE_TARGET_PROCESS_TREE`) targeting a selected PID (`Zoom.exe`, `ms-teams.exe`, `chrome.exe`, `msedge.exe`, etc.). Because it captures only the target process tree, our own backend's headphone TTS audio is physically absent from the capture stream (**0% acoustic echo**).
2. **Mode B — Browser Tab Capture:** Frontend requests `navigator.mediaDevices.getDisplayMedia({ audio: true, video: true })`, extracts the audio track, runs a dedicated `AudioWorkletProcessor` to downsample to `16kHz mono Int16` chunks (32ms), and streams binary frames to `ws://127.0.0.1:8000/ws/audio-in`. (Video track is immediately stopped or ignored once audio stream is bound where browser permits.)
3. **Mode C — Physical Microphone:** Captures local microphone via `sounddevice` (WASAPI input) for in-person conversations or outbound speaking.

### 3.2 Dual-Mode Endpointing (Silero VAD v5 on CPU)
- Pre-speech ring buffer: `256 ms` (8 frames) prepended upon speech onset so initial syllables are never clipped.
- **⚡ Ultra-Fast Mode (`< 1.0s`):**
  - `speech_threshold = 0.50`, `min_silence_duration_ms = 240`, `max_clause_duration_ms = 2800`.
  - Streams incremental audio every `320–480 ms` to ASR while speech is ongoing; emits stable clauses early on micro-pauses or max-clause cut at word boundary.
- **🎯 Balanced Mode (`~1.3–1.8s`):**
  - `speech_threshold = 0.50`, `min_silence_duration_ms = 550`, `max_clause_duration_ms = 6500`.
  - Waits for stronger sentence boundary for higher translation fluency on complex grammar.

### 3.3 Streaming ASR & Hallucination Shield
- **Candidates to benchmark in Phase 1 (`P1-T02`):**
  1. `faster-whisper large-v3-turbo` (`compute_type="int8"`, CUDA) + `SimulStreaming` (AlignAtt) / LocalAgreement-2 incremental decoding.
  2. `Qwen3-ASR-0.6B` (GPU streaming/chunked evaluation).
- **Hallucination Shield (4 layers):**
  1. **Acoustic Gate:** Reject chunks with active VAD ratio < 15% or RMS below noise floor (`-48 dBFS`).
  2. **Confidence Gate:** Reject segments with `no_speech_prob > 0.65`, `avg_logprob < -1.1`, or `compression_ratio > 2.4`.
  3. **Known Phantom Blocklist (VI/EN/ZH):** Exact/fuzzy match against known Whisper silence hallucinations (e.g., `"Cảm ơn các bạn đã xem"`, `"Hãy đăng ký kênh"`, `"Thank you for watching"`, `"Subtitles by"`, `"字幕由"`, `"请不吝点赞"`, `"谢谢观看"`).
  4. **Repetition Loop Filter:** Detect and strip/discard degenerate 3+ consecutive repeated n-grams.
- **Live Glossary Injection:** Active glossary source terms are formatted into ASR `initial_prompt` / hotwords dynamically without reloading the model.

### 3.4 Isolated Token-Streaming MT (`llama-server`)
- **Process Isolation:** Managed by `LlamaServerManager` (`subprocess.Popen` on `127.0.0.1:8081`).
  - Launches with `--ctx-size 1024`, `--n-gpu-layers 99`, `--flash-attn`, `--cache-reuse 256` (or server slot prompt caching), `--parallel 1`, `--host 127.0.0.1`, `--port 8081`.
  - Bound to a Windows Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) plus explicit `terminate()`/`kill()` cleanup so the server can never leak GPU VRAM after backend exit.
- **Candidates to benchmark in Phase 1 (`P1-T03`):**
  1. `HY-MT1.5-1.8B` (GGUF Q4_K_M & Q8_0).
  2. `TranslateGemma-4B` (GGUF Q4_K_M).
  3. *(Optional fallback only if needed: `Qwen3-4B` with Thinking Mode strictly disabled.)*
- **Prompt Structure & KV Prompt Cache:**
  - Fixed static system prompt prefix (cached permanently in KV cache across turns) + Live Glossary block + Rolling 3-sentence context window (`[(src_1, tgt_1), (src_2, tgt_2), (src_3, tgt_3)]`) + current source clause.
- **Incremental Phrase Chunker:**
  - Consumes SSE tokens from `llama-server` in real time.
  - Emits the first TTS phrase immediately upon hitting clause punctuation (`, . ? ! ; : ， 。 ？ ！ ； ：`) once ≥ 4 words (or ≥ 6 CJK chars), or at a safe soft boundary (~12 words / ~18 CJK chars) if no punctuation arrives, enabling MT-to-TTS overlap.

### 3.5 Language-Routed CPU TTS & Adaptive Speed Catch-Up
- **Zero-VRAM CPU Router (`P1-T04` & `P3-T05`):**
  - `target_lang == "vi"` → `VieNeu-TTS` (ONNX/GGUF CPU backend).
  - `target_lang in ("en", "zh")` → `sherpa-onnx` (`Kokoro-82M` / `Piper` / VITS CPU ONNX models selected by `P1-T04`).
- **Adaptive Speed Catch-Up (`1.0x → 1.25x`):**
  - Continuously monitors pending audio seconds in the headphone playback queue (`queued_audio_sec`):
    - `queued_audio_sec < 1.0s` → `speed = 1.00x`
    - `1.0s ≤ queued_audio_sec < 2.5s` → `speed = 1.10x`
    - `2.5s ≤ queued_audio_sec < 4.5s` → `speed = 1.18x`
    - `queued_audio_sec ≥ 4.5s` → `speed = 1.25x`
  - Smooth hysteresis prevents jarring speed oscillations between consecutive phrases.

### 3.6 Direct Headphone Output & `pycaw` Auto-Ducking
- **Playback:** Dedicated `sounddevice.OutputStream` targeting the user-selected headphone device ID (independent of meeting speaker routing).
- **Auto-Ducking (`pycaw`):**
  - Tracks original `SimpleAudioVolume.GetMasterVolume()` for the target meeting process (or selected ducking PIDs) before any attenuation.
  - When TTS audio starts playing: ramp target app volume down over ~80 ms to `duck_level` (default `0.30`, user-configurable `0.10–1.00`).
  - When TTS queue becomes idle: wait `release_hold_ms` (~300 ms), then ramp smoothly back over ~200 ms to exact `original_volume`.
  - **Safety Guarantee:** Dedicated COM-initialized worker thread + `try/finally` + `atexit` + FastAPI shutdown hook restore `original_volume` unconditionally.

---

## 4. Target Repository Layout

```text
D:\BTL\
├── .ai-ops/                    # Gemini Neon Control Plane (STATE, plans, contracts, ADRs, logs)
│   ├── ADR/                    # Architecture Decision Records (model lock-ins, re-plans)
│   ├── contracts/              # Frozen API / WS / Pipeline schemas
│   ├── prompts/                # Master prompts (Neon & GLM)
│   ├── reports/                # GLM-5.4 execution reports
│   ├── reviews/                # Gemini Neon audit verdicts
│   ├── tasks/                  # Micro-task Work Orders
│   ├── ARCHITECTURE.md
│   ├── CONSTITUTION.md
│   ├── MEMORY.md
│   ├── PROGRESS_LOG.md
│   ├── RESUME_CONTEXT.md
│   ├── STATE.json
│   └── TASK_BOARD.md
├── backend/
│   ├── app/
│   │   ├── api/                # FastAPI REST routes & WebSocket handlers
│   │   ├── audio/              # Ring buffer, WASAPI loopback, Mic, Headphone output, Auto-Ducking
│   │   ├── core/               # Config, contracts/schemas, logging, hardware telemetry
│   │   ├── pipeline/           # VAD, Streaming ASR, Hallucination Shield, MT, Chunker, TTS Router, Orchestrator
│   │   └── main.py             # FastAPI app entrypoint + lifespan + static frontend serving
│   ├── pyproject.toml
│   └── requirements.txt
├── frontend/
│   ├── src/
│   │   ├── audio/              # AudioWorklet 16kHz PCM streamer for Browser Tab Capture
│   │   ├── components/         # Compact Cockpit UI components
│   │   ├── hooks/              # WebSocket & session state hooks
│   │   ├── services/           # Typed REST & WS client
│   │   ├── types/              # Strict TS interfaces matching backend contracts
│   │   └── App.tsx
│   ├── package.json
│   └── tsconfig.json
├── benchmarks/
│   ├── golden_audio/           # Small golden WAV test clips (VI/EN/ZH + silence/noise)
│   ├── env_audit.json          # Workstation baseline generated by P0-T01
│   └── ...                     # Phase 1 benchmark scripts & JSON results
├── models/                     # Git-ignored local AI model weights & llama-server binary
├── scripts/
│   ├── savepoint.ps1           # Automated Save Point & GitHub sync
│   ├── env_audit.py            # P0-T01 environment & ZCode CLI probe
│   └── start_app.ps1           # P6-T03 1-click launcher
├── tests/                      # Unit, integration, and soak tests
├── start_interpreter.bat       # P6-T03 1-click user launcher
└── README.md
```

---

## 5. API & WebSocket Surface Summary

- **REST (`http://127.0.0.1:8000/api/...`):**
  - `GET /api/health` — Backend status, `llama-server` status, loaded models, GPU VRAM & CPU %.
  - `GET /api/audio/devices` — Input (mic) and output (headphone) devices with WASAPI flags.
  - `GET /api/audio/processes` — Running Windows processes with active audio sessions / capturable PIDs (`Zoom.exe`, `ms-teams.exe`, browsers).
  - `POST /api/session/start` / `POST /api/session/stop` / `PATCH /api/session/config` — Configure & toggle live translation (source mode, PID/device, language pair, Ultra-Fast/Balanced mode, ducking level, speed catch-up).
  - `GET /api/glossary` / `PUT /api/glossary` — Manage Live Glossary terms (live-injected without restart).
  - `GET /api/transcript/export?format=txt|md|srt` — Export current session bilingual transcript.
- **WebSockets:**
  - `WS /ws/events` — Server → Client stream of `partial_asr`, `final_asr`, `partial_mt`, `final_mt`, `tts_status`, `telemetry`, `ducking_state`, `error`.
  - `WS /ws/audio-in` — Client → Server binary stream of `16kHz mono Int16` PCM frames from Browser Tab Capture `AudioWorklet`.

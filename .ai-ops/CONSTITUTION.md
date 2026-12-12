# TECHNICAL CONSTITUTION — Realtime Voice-to-Voice Personal Meeting Interpreter (`D:\BTL`)

> **Authority:** Maintained exclusively by **Gemini Neon (Technical Director)**. Binding on all architecture decisions, Work Orders, implementations by **GLM-5.4**, and automated audits.

---

## 1. Product Identity & Scope Boundary

1. **Product Form Factor:** A **Personal Localhost Web App** for **01 user**, designed to sit cleanly alongside Zoom, Microsoft Teams, Google Meet, or run standalone during in-person meetings.
2. **Core Languages:** Bidirectional real-time voice-to-voice translation across **Vietnamese (`vi`) ↔ English (`en`) ↔ Chinese (`zh`)** (all 6 directed pairs).
3. **Explicit Non-Goals (Anti-Over-Engineering):**
   - NO multi-user meeting rooms, NO LiveKit/Mediasoup SFU server, NO user accounts/OAuth/database auth stack, NO cloud SaaS billing/deployment.
   - NO model fine-tuning or custom weight training. **100% Open-Source Plug-and-Play models only.**

---

## 2. Hard Hardware & Latency Ceilings (NON-NEGOTIABLE)

Target workstation: **Windows 11 + NVIDIA GeForce RTX 3050 (6 GB VRAM) + Intel Core i7-13620H CPU**.

| Constraint | Hard Limit | Measurement Method |
|---|---|---|
| **System Peak VRAM (all models + runtime)** | **≤ 4.80 GB** (leaves ≥ 1.20 GB for Windows DWM + Zoom/Teams/Browser) | `pynvml` / `nvidia-smi` peak during concurrent load |
| **ASR GPU VRAM Budget** | **≤ 1.70 GB** | Isolated & concurrent `pynvml` measurement |
| **MT GPU VRAM Budget (`llama-server`)** | **≤ 1.80 GB** | Isolated & concurrent `pynvml` measurement |
| **VAD VRAM Usage** | **0 MB (100% CPU)** | `Silero VAD v5` via ONNX Runtime CPU |
| **TTS VRAM Usage** | **0 MB (100% CPU)** | `VieNeu-TTS` (VI) + `sherpa-onnx` (EN/ZH) on CPU |
| **Processing TTFA — Ultra-Fast Mode (`p50`)** | **< 850 ms** | End of short phrase/clause → first translated audio byte ready for playback |
| **Processing TTFA — Ultra-Fast Mode (`p95`)** | **< 1000 ms** | Measured on Golden Audio Benchmark (`≥ 20` utterances across VI/EN/ZH) |
| **Echo / Acoustic Feedback Loop** | **0%** | Per-Process Loopback / Tab Capture + Direct Headphone Output + Auto-Ducking |

*Note:* Any deviation from CPU-only VAD/TTS or model choices requires a formal ADR in `D:\BTL\.ai-ops\ADR\` authored by Gemini Neon based on empirical benchmark data.

---

## 3. Architectural Mandates

1. **Process Isolation (CUDA Stability & Zero GIL Contention):**
   - `llama-server` MUST run as an isolated child process (`127.0.0.1:8081`) managed by the backend orchestrator.
   - NEVER load `llama-cpp-python` CUDA inside the same Python process as `faster-whisper` / `ctranslate2` / `torch` to prevent CUDA DLL conflicts and Python GIL starvation.
2. **3-Stage Overlapped Streaming Pipeline:**
   - Audio capture, VAD, ASR, MT token streaming, and TTS phrase synthesis MUST run concurrently (overlapped), never sequentially waiting for full-sentence completion before starting downstream stages in Ultra-Fast mode.
   - Never run blocking CPU/GPU inference directly on FastAPI's `asyncio` event loop; offload to dedicated worker threads/executors or IPC HTTP/SSE streams.
3. **Clean Audio & Safe Windows OS Resource Cleanup:**
   - Support 3 clean input modes: (a) **Windows 11 WASAPI Per-Process Loopback**, (b) **Browser Tab Capture (`getDisplayMedia` + `AudioWorklet`)**, (c) **Physical Microphone**.
   - Direct headphone playback via `sounddevice` with **Adaptive TTS Speed Catch-Up (`1.0x → 1.25x`)**.
   - `pycaw` Auto-Ducking MUST guarantee restoration of every ducked app's original volume on stop, error, `SIGINT`/`SIGTERM`, or unexpected shutdown.
   - Every spawned child process (`llama-server.exe`) MUST be cleanly terminated on backend shutdown/crash (no zombie processes holding GPU VRAM).
4. **Meeting-Grade Quality Guards:**
   - **Hallucination Shield:** Multi-stage filter blocking Whisper phantom outputs on silence/noise/applause across VI/EN/ZH.
   - **3-Sentence Sliding Context:** Maintain rolling context in KV-cached prompt prefix for coherent pronoun & terminology continuity.
   - **Live Glossary:** Real-time user-editable term mappings injected into both ASR biasing and MT prompts.

---

## 4. Zero-Sloppiness Gate (Automatic Rejection Rules)

A task submission from GLM-5.4 is **AUTOMATICALLY `REJECTED`** if ANY of the following is detected:
1. Missing real raw terminal output for any Verification Command in the Work Order.
2. Missing `pytest`/`unittest`, `ruff`, `tsc` (for frontend), or required VRAM/Latency measurements.
3. Any `TODO`, `FIXME`, `XXX`, empty `pass`, `NotImplementedError`, hardcoded fake outputs, or mock/stub implementations inside production source files (`backend/`, `frontend/src/`, `scripts/`).
4. Any file created or modified outside the Work Order's `Allowed Files` list (excluding the 3 allowed `.ai-ops/` touchpoints: `reports/P{x}_T{yy}_REPORT.md`, append-only `PROGRESS_LOG.md`, and `"next_actor"` in `STATE.json`).
5. Non-Windows-compatible code or shell commands (e.g., POSIX `&&`, `rm -rf`, `grep`, hardcoded `/` path assumptions instead of `pathlib.Path`).
6. Unreleased resources: leaked `llama-server` child processes, unclosed audio streams, or un-restored `pycaw` session volumes.
7. Missing type annotations (Python 3.11+ full type hints; TypeScript `strict: true` with zero `any` leaks).

---

## 5. Governance, Save Points & Escalation Rules

1. **Strict Role Separation:**
   - **Gemini Neon (Antigravity):** Designs architecture, authors Control Plane files in `.ai-ops/`, issues micro-task Work Orders, audits code & evidence, triggers Dynamic Re-Planning (ADRs), and executes `scripts/savepoint.ps1`. NEVER writes product code in `backend/`, `frontend/`, `benchmarks/`, `scripts/`, `tests/`.
   - **GLM-5.4 (ZCode):** Executes Work Orders strictly within `Allowed Files`, appends progress to `PROGRESS_LOG.md`, runs all verification commands, and submits reports. NEVER edits `TASK_BOARD.md`, `CONSTITUTION.md`, `ARCHITECTURE.md`, `RESUME_CONTEXT.md`, `tasks/`, `reviews/`, and NEVER runs `git commit`/`tag`/`push`.
2. **Zero Technical Interrupts:** Neither agent may ask the user technical questions. Resolve technical uncertainty via empirical Phase 1 benchmarks and ADRs.
3. **3-Strike Escalation:** If a task is `REJECTED` twice consecutively, Gemini Neon MUST NOT write the code itself; instead, decompose the task smaller, add explicit pseudocode/contracts, or issue a Diagnostic Micro-Task.
4. **Save Point Discipline:** Every `APPROVED` task triggers `scripts/savepoint.ps1 -Action Save -TaskId "P{x}-T{yy}"` to commit cleanly (blocking files > 50 MB), create tag `savepoint/P{x}-T{yy}`, and sync to GitHub `origin`.

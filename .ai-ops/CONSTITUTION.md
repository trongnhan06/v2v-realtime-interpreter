# TECHNICAL CONSTITUTION — Realtime Voice-to-Voice Personal Meeting Interpreter (`D:\BTL`)

> **Authority:** Maintained exclusively by **Gemini Neon (Technical Director)**. Binding on all architecture decisions, Work Orders, implementations by **DeepSeek V4.1 Flash (OpenCode)**, and balanced audits.
> **Updated:** `2026-12-13` (Aligned with `ADR-002` .NET 8 Blazor + Sidecar & `ADR-003` DeepSeek V4.1 Flash Balanced Quality-Efficiency Protocol)

---

## 1. Product Identity, Mandatory Stack & Scope Boundary

1. **Product Form Factor:** A **Personal Localhost Web App** for **01 user**, designed to sit cleanly alongside Zoom, Microsoft Teams, Google Meet, or run standalone during in-person meetings.
2. **Mandatory Two-Tier Stack (`ADR-002`):**
   - **Web App Layer (`web/`):** **C# .NET 8.0 (`ASP.NET Core 8.0 Blazor Interactive Server`)** running at `http://localhost:5000` via `dotnet run` (pinned to preinstalled `.NET 8.0.428 SDK` via `global.json`). Built-in SignalR drives live bilingual subtitles and telemetry; **1 minimal JS Interop pair** handles Browser Tab Capture `AudioWorklet`. **NO React / Vite / Next.js / TypeScript / Node.js.**
   - **Python AI Engine Sidecar (`backend/`):** Localhost FastAPI + Uvicorn engine on `127.0.0.1:8001` (Python `3.12.10` `.venv`) running Windows audio capture/output/ducking and the GPU/CPU AI pipeline, plus isolated `llama-server.exe` on `127.0.0.1:8081`.
3. **Core Languages:** Bidirectional real-time voice-to-voice translation across **Vietnamese (`vi`) ↔ English (`en`) ↔ Chinese (`zh`)** (all 6 directed pairs).
4. **Explicit Non-Goals (Anti-Over-Engineering):**
   - NO multi-user meeting rooms, NO LiveKit/Mediasoup SFU server, NO user accounts/OAuth/database auth stack, NO cloud SaaS billing/deployment.
   - NO model fine-tuning or custom weight training. **100% Open-Source Plug-and-Play models only.**

---

## 2. Hard Hardware & Latency Ceilings (NON-NEGOTIABLE)

Target workstation: **Windows 11 Build 26200 + NVIDIA GeForce RTX 3050 (6 GB VRAM, CUDA 13.3) + Intel Core i7-13620H CPU + .NET 8.0.428 SDK**.

| Constraint | Hard Limit | Measurement Method |
|---|---|---|
| **System Peak VRAM (all models + runtime)** | **≤ 4.80 GB** (leaves ≥ 1.20 GB for Windows DWM + Zoom/Teams/Browser) | `pynvml` / `nvidia-smi` peak during concurrent load |
| **ASR GPU VRAM Budget** | **≤ 1.70 GB** | Isolated & concurrent `pynvml` measurement |
| **MT GPU VRAM Budget (`llama-server`)** | **≤ 1.80 GB** | Isolated & concurrent `pynvml` measurement |
| **VAD VRAM Usage** | **0 MB (100% CPU)** | `Silero VAD v5` via CPU-only `onnxruntime` |
| **TTS VRAM Usage** | **0 MB (100% CPU)** | `VieNeu-TTS` (VI) + `sherpa-onnx` (EN/ZH) on CPU |
| **Processing TTFA — Ultra-Fast Mode (`p50`)** | **< 850 ms** | End of short phrase/clause → first translated audio byte ready for playback |
| **Processing TTFA — Ultra-Fast Mode (`p95`)** | **< 1000 ms** | Measured on Golden Audio Benchmark (`≥ 20` utterances across VI/EN/ZH) |
| **Localhost C# ↔ Python Sidecar Overhead** | **< 2 ms** | Loopback REST / WebSocket on `127.0.0.1:8001` |
| **Echo / Acoustic Feedback Loop** | **0%** | Per-Process Loopback / Tab Capture + Direct Headphone Output + Auto-Ducking |

*Note:* Any deviation from CPU-only VAD/TTS or model choices requires a formal ADR in `D:\BTL\.ai-ops\ADR\` authored by Gemini Neon based on empirical benchmark data.

---

## 3. Architectural Mandates

1. **Process Isolation (CUDA Stability & Zero GIL Contention):**
   - `llama-server.exe` MUST run as an isolated child process (`127.0.0.1:8081`) managed by the Python Sidecar (`127.0.0.1:8001`).
   - NEVER install or load `llama-cpp-python` or `onnxruntime-gpu` inside `.venv`.
2. **3-Stage Overlapped Streaming Pipeline:**
   - Audio capture, VAD, ASR, MT token streaming, and TTS phrase synthesis MUST run concurrently (overlapped) in Ultra-Fast mode.
   - Never run blocking CPU/GPU inference directly on FastAPI's `asyncio` event loop; offload to worker threads/executors or async HTTP/SSE streams.
3. **Clean Audio & Safe Windows OS / .NET Resource Cleanup:**
   - Support 3 clean input modes: (a) **Windows 11 WASAPI Per-Process Loopback** (`capture-system-or-process-audio`), (b) **Browser Tab Capture** (`getDisplayMedia` + `AudioWorklet` via Blazor JS Interop → `ws://127.0.0.1:8001/ws/audio-in`), (c) **Physical Microphone**.
   - Direct headphone playback via `sounddevice` with **Adaptive TTS Speed Catch-Up (`1.0x → 1.25x`)**.
   - `pycaw` Auto-Ducking MUST guarantee restoration of every ducked app's original volume on stop, error, `SIGINT`/`SIGTERM`, or unexpected shutdown.
   - Every spawned child process (`llama-server.exe`, Python Sidecar) MUST be cleanly terminated on exit/crash (zero zombie processes holding GPU VRAM).
   - Every C# Blazor component/service holding SignalR/WebSocket/JS Interop/`CancellationTokenSource` resources MUST implement `IAsyncDisposable`.
4. **Meeting-Grade Quality Guards:**
   - **Hallucination Shield:** 4-layer filter blocking Whisper phantom outputs on silence/noise across VI/EN/ZH.
   - **3-Sentence Sliding Context:** Rolling context in KV-cached prompt prefix.
   - **Live Glossary:** Real-time editable term mappings injected into both ASR biasing and MT prompts.

---

## 4. Balanced Quality Gate (Automatic Rejection Rules — Hard Engineering Bugs Only)

A task submission from **DeepSeek V4.1 Flash** is **`REJECTED`** if ANY of the following hard engineering defects is detected:
1. Missing real terminal verification output, or failing `pytest` / `ruff` (Python) or `dotnet build` (0 Errors) / `dotnet test` (100% PASS) (C# .NET 8.0), or missing real VRAM/Latency measurements on AI/audio tasks.
2. Any `TODO`, `FIXME`, `XXX`, empty `pass`, `NotImplementedError`, `throw new NotImplementedException()`, hardcoded fake outputs, or mock/stub implementations inside production source files (`web/`, `backend/`, `scripts/`).
3. Any file created or modified outside the Work Order's `Allowed Files` list (excluding the 3 allowed `.ai-ops/` touchpoints: `reports/P{x}_T{yy}_REPORT.md`, append-only `PROGRESS_LOG.md`, and `"next_actor"` in `STATE.json`).
4. Non-Windows-compatible code or shell commands (POSIX `&&`, `rm -rf`, `grep` in PowerShell 5.1; missing `pathlib.Path` / `Path.Combine` / `CultureInfo.InvariantCulture`).
5. Unreleased resources: leaked `llama-server`/Sidecar child processes, unclosed audio streams, un-restored `pycaw` session volumes, or missing `IAsyncDisposable` in Blazor components/services.
6. Missing type safety: Python 3.12 full type hints; C# .NET 8.0 `<Nullable>enable</Nullable>`, `<ImplicitUsings>enable</ImplicitUsings>`, strict `camelCase` JSON contract match.

*(Balanced Efficiency Rule: Do NOT reject for cosmetic nitpicks such as concise 80–180 line reports, right-sized 10–25 sharp test suites, or internal variable naming that respects all frozen contracts.)*

---

## 5. Governance, Balanced Efficiency & Save Points

1. **Strict Role Separation:**
   - **Gemini Neon (Antigravity):** Designs architecture, manages `.ai-ops/`, issues 10-section Work Orders (with explicit pseudocode/teardown design on `Deep-Focus` tasks), audits code & evidence, authors ADRs, and runs `scripts/savepoint.ps1`. NEVER writes product code in `web/`, `backend/`, `benchmarks/`, `scripts/`, `tests/`.
   - **DeepSeek V4.1 Flash (OpenCode):** Executes Work Orders strictly within `Allowed Files`, appends concise milestones to `PROGRESS_LOG.md`, runs verification commands cleanly, and submits concise evidence-backed reports (~80–180 lines). NEVER edits Control Plane docs or runs `git commit`/`tag`/`push`.
2. **Smart Token Efficiency (`ADR-003` — Zero Crippling Throttles):**
   - Tag every task as `Standard` or `Deep-Focus` (front-loading architecture pseudocode on `Deep-Focus` tasks so Attempt 1 succeeds cleanly).
   - Prefer compact verification commands (`pytest -q --tb=short`, `dotnet test --nologo --verbosity minimal`, 1-line JSON summaries) and right-sized sharp tests (10–25 tests/task).
   - Start a fresh OpenCode session (`/new`) every **2–3 completed tasks** (or at Phase boundaries) to preserve KV cache efficiency and prevent context rot.
   - Stop after 3 identical self-repair failures and escalate via `[DEVIATION/BLOCKER]` to Gemini Neon.
3. **Zero Technical Interrupts & 3-Strike Escalation:** Never interrupt the user with technical questions. After 2 consecutive rejections on a task, Gemini Neon decomposes or issues a Diagnostic Micro-Task (never writes product code itself).
4. **Save Point Discipline:** Every `APPROVED` task triggers `scripts/savepoint.ps1 -Action Save -TaskId "P{x}-T{yy}" -NoPush` + GitHub `origin` push.

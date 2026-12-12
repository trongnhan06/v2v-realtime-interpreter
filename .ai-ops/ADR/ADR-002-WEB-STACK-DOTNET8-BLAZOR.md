# ADR-002: Web Application Stack — C# .NET 8.0 Blazor Interactive Server + Python AI Engine Sidecar

- **Date:** `2026-12-12`
- **Status:** `ACCEPTED` (Supersedes React/Vite/TypeScript/Node.js frontend choice in `ARCHITECTURE.md` v1.0)
- **Author:** Gemini Neon (Technical Director)
- **Trigger:** User Architectural Change Request + Verified Preinstalled `.NET 8.0.428 SDK`

---

## 1. Context

The baseline architecture (`ARCHITECTURE.md` v1.0) proposed a React + Vite + TypeScript + Node.js frontend connecting to a single FastAPI backend (`127.0.0.1:8000`). The user has updated the project requirements to standardize the entire Web Application layer on **C# .NET 8.0 (`ASP.NET Core 8.0 Blazor Interactive Server`)**, completely removing React / Vite / TypeScript / Node.js, while keeping 100% of the completed Python CUDA + `llama-server` foundation (`P0-T01`, `P0-T02`) and Phases 1–3 intact.

Workstation verification (`dotnet --list-sdks`) confirmed:
- `8.0.428 [C:\Program Files\dotnet\sdk]`
- `9.0.316 [C:\Program Files\dotnet\sdk]`
- `11.0.100 [C:\Program Files\dotnet\sdk]`

Because newer SDKs (`9.0`, `11.0`) are co-installed, pinning `.NET 8.0` via `web/global.json` is essential for deterministic builds.

---

## 2. Decision

Adopt a clean **Two-Tier Localhost Companion Architecture**:

1. **Web Application Layer (`D:\BTL\web\` — C# .NET 8.0 `ASP.NET Core 8.0 Blazor Interactive Server`):**
   - Solution: `web/V2VInterpreter.sln`
   - Web App Project: `web/V2VInterpreter.Web/V2VInterpreter.Web.csproj` (`<TargetFramework>net8.0</TargetFramework>`, `<Nullable>enable</Nullable>`, `<ImplicitUsings>enable</ImplicitUsings>`)
   - Test Project: `web/V2VInterpreter.Tests/V2VInterpreter.Tests.csproj` (`xUnit` + C# contract/service/component tests)
   - SDK Pin: `web/global.json` pinning `"version": "8.0.428"`, `"rollForward": "latestFeature"`
   - Runs at **`http://localhost:5000`** via `dotnet run`.
   - Uses native **Blazor Interactive Server (SignalR)** for real-time bilingual subtitles, session controls, live glossary, auto-ducking controls, and hardware telemetry — **ZERO Node.js, ZERO npm, ZERO React/Vite/TypeScript**.
   - Browser Tab Capture (`getDisplayMedia` + `AudioWorklet` 16kHz mono Int16 PCM) uses a minimal Blazor JS Interop pair (`wwwroot/js/tabAudioCapture.js` + `wwwroot/js/pcmWorkletProcessor.js`) streaming binary PCM directly to `ws://127.0.0.1:8001/ws/audio-in` to avoid double-hopping binary audio through SignalR and keep ingress latency `< 2 ms`.

2. **Python AI Engine Sidecar (`D:\BTL\backend\` — FastAPI + Uvicorn on `127.0.0.1:8001`):**
   - Retains **100% of `P0-T01` and `P0-T02`** (`.venv` Python 3.12.10, `faster-whisper`/`ctranslate2` CUDA, CPU-only `onnxruntime`, `sounddevice`, `pycaw`, `capture-system-or-process-audio`, isolated `models/llama-bin/llama-server.exe` on `127.0.0.1:8081`).
   - Exposes internal localhost REST + WebSockets (`/api/*`, `/ws/events`, `/ws/audio-in`) on `127.0.0.1:8001` with CORS configured for `http://localhost:5000` (and `http://127.0.0.1:5000`).
   - All Phase 1 (Benchmarks), Phase 2 (Windows Audio/WASAPI/Auto-Ducking), and Phase 3 (Streaming VAD/ASR/MT/TTS) tasks remain unchanged in core scope.

3. **Shared Cross-Language Contract Parity (`camelCase` JSON):**
   - Single source of truth at `D:\BTL\.ai-ops\contracts\sidecar_contract.md`.
   - Python Sidecar (`Pydantic v2`) serializes/deserializes using `alias_generator=to_camel` + `populate_by_name=True`.
   - C# .NET 8.0 (`System.Text.Json` `record` DTOs in `web/V2VInterpreter.Contracts/` or `V2VInterpreter.Web/Contracts/`) uses `JsonNamingPolicy.CamelCase` + `JsonStringEnumConverter` matching every field name and enum string verbatim.

4. **Strict Lifecycle & Resource Hygiene:**
   - Every Blazor component/service owning a `ClientWebSocket`, `CancellationTokenSource`, `PeriodicTimer`, or `IJSObjectReference` MUST implement `IAsyncDisposable` and cleanly close connections on tab close / app shutdown.
   - `dotnet build` MUST pass with **0 Errors**; `dotnet test` MUST pass 100%; zero `throw new NotImplementedException()` or `TODO`/`FIXME` stubs.

5. **GLM-5.4 Token-Budget Governance (100M Token Pool):**
   - Every Work Order (10 mandatory sections) and every user relay message explicitly declares `Khuyến nghị mức GLM-5.4: Low | High | Max` and reminds the user to open a fresh ZCode chat tab every 2 completed tasks (or phase boundary).

---

## 3. Impact on Plan (`TASK_BOARD.md`)

- **`P0-T01` & `P0-T02`:** Preserved 100% as `DONE` (`savepoint/P0-T01`, `savepoint/P0-T02`).
- **`P0-T03`:** Expanded to deliver Python Core Config/Schemas/Telemetry **AND** C# .NET 8.0 shared DTO contracts (`web/V2VInterpreter.Contracts/` + `web/V2VInterpreter.sln` + `web/global.json` + contract parity unit tests) + `.gitignore` updates (`bin/`, `obj/`, `.vs/`, `*.user`).
- **Phases 1, 2, 3:** Unchanged core AI & Windows audio scope.
- **Phase 4:** Targets Python AI Engine Sidecar on `127.0.0.1:8001` with CORS for `http://localhost:5000`.
- **Phase 5 (`P5-T01`..`P5-T03`):** Fully migrated from React/Vite/TS to **C# .NET 8.0 Blazor Interactive Server Web Cockpit** (`http://localhost:5000`).
- **Phase 6 (`P6-T01`..`P6-T03`):** E2E verification includes Blazor-to-Sidecar integration, `dotnet build`/`dotnet test` gate, and 1-click launcher starting Sidecar (`:8001`) + Blazor Web App (`:5000`) with full teardown cleanup.

# TECHNICAL MEMORY & WINDOWS/CUDA/WASAPI/.NET PITFALLS (`D:\BTL\.ai-ops\MEMORY.md`)

> Maintained by **Gemini Neon**. Read by **GLM-5.4** before every Work Order to avoid repeating known workstation/OS/AI/.NET runtime traps.

---

## 1. Workstation Facts & Shell Gotchas (Verified by `P0-T01` & `P0-T02`)

1. **Verified Hardware & OS (`benchmarks/env_audit.json`):**
   - **OS:** Windows 11 Build `26200` → WASAPI Per-Process Loopback (`>= 20348`) is **SUPPORTED**.
   - **CPU / RAM / Disk:** Intel Core i7-13620H (16 logical cores), `15.71 GB` RAM, `663.08 GB` free on `D:\`.
   - **GPU:** NVIDIA GeForce RTX 3050 6GB Laptop GPU (`6144 MiB`), Driver `610.78`, **CUDA `13.3`**.
   - **.NET SDKs Installed (`dotnet --list-sdks`):** `8.0.428`, `9.0.316`, `11.0.100` (`C:\Program Files\dotnet\sdk`).
   - **Automation Mode:** Locked to `GUI_RELAY`.
2. **CRITICAL — .NET 8.0 SDK Pinning (`ADR-002`):**
   - Because `.NET 9.0.316` and `11.0.100` SDKs are also installed on this machine, `web/global.json` MUST pin `"sdk": { "version": "8.0.428", "rollForward": "latestFeature" }` and all `.csproj` files MUST target `<TargetFramework>net8.0</TargetFramework>` with `<Nullable>enable</Nullable>` and `<ImplicitUsings>enable</ImplicitUsings>`.
   - **Workstation locale uses decimal comma (`vi-VN`):** Always use `CultureInfo.InvariantCulture` in C# when formatting floats/doubles for logs, messages, or serialization.
   - **Note for Phase 4 (`SidecarEventDto`):** Extend `contracts/sidecar_contract.md` with optional `sessionState: SessionState | null` before implementing `/ws/events` in `P4-T03`.
   - Zero Node.js / npm / React / Vite / TypeScript anywhere in the project.
3. **CRITICAL — Python 3.12 `.venv` & Explicit CUDA DLL Registration (`P0-T02`):**
   - `pynvml` is supplied by the `nvidia-ml-py` distribution (`13.620.70`, not `pynvml` in `pip list`).
   - Default `python` on `PATH` is **3.14.6** and MSVC C++ Build Tools are **NOT installed**.
   - ALL Python commands MUST use `D:\BTL\.venv\Scripts\python.exe` (**Python `3.12.10`**) and prebuilt wheels (`--only-binary=:all:`).
   - Always pass `-c D:\BTL\backend\pyproject.toml` when running `pytest` so `asyncio_mode = "auto"` and `asyncio_default_fixture_loop_scope = "function"` load with zero warnings.
   - `app.register_cuda_dll_dirs()` is explicit (not called at import) — call it ONCE at process startup BEFORE importing `ctranslate2` or `faster_whisper` and before spawning worker threads.
   - Prebuilt `capture-system-or-process-audio==1.4.1` (`cp311-abi3-win_amd64`) is already installed in `.venv`.
   - `llama-server.exe` build `b13171` (CUDA 12.4) is installed in git-ignored `D:\BTL\models\llama-bin\` and detects `CUDA0: NVIDIA GeForce RTX 3050 6GB Laptop GPU`.
4. **`nvidia-smi` Banner Format on Driver 610.78:**
   - Prints `CUDA UMD Version: 13.3` instead of legacy `CUDA Version: X.Y`. Always parse both formats.
5. **Git Path & Dubious Ownership on `D:\BTL`:**
   - `git.exe` is at `C:\Program Files\Git\cmd\git.exe`. `scripts/savepoint.ps1` passes `-c safe.directory=D:/BTL` on all Git calls.
6. **Windows PowerShell 5.1 Compatibility:**
   - NEVER use `&&`, `||`, `rm -rf`, `grep`, `head`, `tail`, `export`. Use `;`, `$LASTEXITCODE`, `Remove-Item`, `Select-String`.
   - Use `pathlib.Path` (Python) and `Path.Combine` (C#).

---

## 2. CUDA, RTX 3050 6GB VRAM & Process Isolation Rules

1. **Strict Process Isolation:**
   - `llama-server.exe` (`127.0.0.1:8081`) runs as an isolated child process managed by Python Sidecar (`127.0.0.1:8001`), bound to a Windows Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`).
   - NEVER install `llama-cpp-python` or `onnxruntime-gpu`.
2. **VRAM Headroom Reality on Windows 11:**
   - Peak VRAM across all AI processes MUST stay **≤ 4.80 GB**. Keep Silero VAD v5 and ALL TTS engines 100% CPU (`onnxruntime` CPU-only).
3. **Qwen3 Thinking Mode Trap:**
   - If `Qwen3` models are ever evaluated for MT, Thinking Mode MUST be explicitly disabled.

---

## 3. Windows Audio (WASAPI / `pycaw` / `sounddevice`) & Blazor Resource Rules

1. **COM Apartment Threading (`pycaw` & WASAPI):**
   - Call `comtypes.CoInitialize()` at worker thread entry and `comtypes.CoUninitialize()` at exit.
2. **Auto-Ducking Safety:**
   - Record exact original volume per PID before ducking; restore unconditionally in `finally`, `atexit`, signal handlers, and FastAPI lifespan shutdown.
3. **Blazor Interactive Server Hygiene (`ADR-002`):**
   - Every Blazor component/service holding `ClientWebSocket`, `CancellationTokenSource`, `PeriodicTimer`, or `IJSObjectReference` MUST implement `IAsyncDisposable` and never leak background tasks when a browser tab disconnects.
   - All Python ↔ C# JSON payloads MUST strictly use `camelCase` keys matching `.ai-ops/contracts/sidecar_contract.md`.

---

## 4. Whisper / ASR Hallucination Patterns (VI / EN / ZH)

- Blocklist + VAD speech-ratio + RMS + logprob/no_speech_prob + n-gram repetition filters for phantom outputs (`"Cảm ơn các bạn đã xem video"`, `"Hãy đăng ký kênh"`, `"Thank you for watching"`, `"Subtitles by"`, `"谢谢观看"`, `"请不吝点赞"`, `"字幕由"`).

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

## 4. Whisper / ASR Empirical Findings (`P1-T02`) & Hallucination Patterns (VI / EN / ZH)

- **Verified RTX 3050 6GB ASR Baseline (`benchmarks/asr_benchmark.json`):**
  - `mobiuslabsgmbh/faster-whisper-large-v3-turbo` (`int8`, `beam_size=1`): `delta_vram_mb = 1338.53 MB` (`peak = 1481.53 MB`), `EN WER = 2.70%`, `ZH CER = 2.23%`, `VI WER = 9.51%`, Live Glossary (`initial_prompt` + `hotwords`) lifts technical term accuracy `83.3% → 100.0%` (+2–13 ms).
  - `Qwen3-ASR-0.6B` is incompatible with clean Windows wheel-only deployment (vLLM streaming has 0 Windows wheels, PyPI Windows torch wheel is CPU-only, downgrades `huggingface-hub`/`tokenizers`) → eliminated.
  - **Latency Optimization Note for `P1-T05` / `P3-T02`:** Default `compute_type="int8"` + multi-temp fallback gave ~388 ms p50 clause decode and 2781 ms spike on keyboard clicks (`no_speech_prob == 0.0` on all 5 no-speech stress clips, emitting `"Thank you."`). In production (`P3-T02`) and joint proof (`P1-T05`), ALWAYS gate ASR behind CPU Silero VAD v5, set `temperature=0.0` + `without_timestamps=True`, and benchmark `int8_float16` / `float16` on RTX 3050 FP16 Tensor Cores.
- **Phantom Blocklist:** Combine VAD speech-ratio + RMS + logprob/no_speech_prob + blocklist + n-gram repetition filters (`"Thank you."`, `"Cảm ơn các bạn đã xem video"`, `"Hãy đăng ký kênh"`, `"Thank you for watching"`, `"Subtitles by"`, `"谢谢观看"`, `"请不吝点赞"`, `"字幕由"`).

---

## 5. MT Empirical Findings (`P1-T03`)

- **Verified RTX 3050 6GB MT Winner (`benchmarks/mt_benchmark.json`):**
  - **`tencent/HY-MT1.5-1.8B-GGUF` (`HY-MT1.5-1.8B-Q4_K_M.gguf`, 1.13 GB)** on `llama-server.exe b13171` (`--ctx-size 1024 --n-gpu-layers 99 --parallel 1 --cache-reuse 256 --flash-attn on`):
    - `peak_vram_mb = 1429.53 MB` (`delta = 1286.53 MB` ≤ `1800 MB` MT budget), `TTFT p50/p95 = 86.7 / 120.3 ms`, `first_phrase p50/p95 = 264.2 / 402.8 ms`, `55.4 tok/s`, `kv_cache_hit_rate = 1.00`, `clean_rate = 1.00`, `glossary = 100%`, `chrF = 55.24`.
    - Projected ASR (`1.34 GB`) + MT (`1.29 GB`) + Desktop (`0.14 GB`) co-residency ≈ **`2.77 GB` total VRAM** (huge `> 2.0 GB` headroom under `4.80 GB`!).
  - **`TranslateGemma-4B Q4_K_M`** rejected: `2.84 GB` peak VRAM (exceeds 1.8 GB MT cap), `0%` prefix KV cache reuse in `llama.cpp`, 2× slower (`522/681 ms` first-phrase), and `google/` repo is gated (`401`).
  - **Chunker Tuning Note (`P1-T05`/`P3-T04`):** Tune Ultra-Fast soft boundary from 10 words → 6–7 words (`vi`/`en`) / 10 chars (`zh`) to pull `first_phrase p95` below `~280 ms`.

---

## 6. CPU TTS Empirical Findings (`P1-T04`)

- **Verified 0.0 MB VRAM CPU TTS Matrix (`benchmarks/tts_benchmark.json`, `num_threads=4`):**
  - **CRITICAL PIN:** **`sherpa-onnx==1.13.4`** MUST be pinned (`2.0.4` removed `espeak-ng`, breaking Piper tokenization!).
  - **English & Chinese Winners:** `sherpa-onnx` Piper (`vits-piper-en_US-lessac-medium`: `63.8/73.7 ms` short TTFA, RTF `0.028`; `vits-piper-zh_CN-huayan-medium`: `88.4/100.6 ms` short TTFA, RTF `0.031`). Kokoro-82M `int8` has RTF > 4 on CPU and `fp32` is `526–548 ms` TTFA (ruled out for Ultra-Fast).
  - **Vietnamese Options (both 0.0 MB VRAM & beat `< 180/240 ms` SLA!):**
    - `sherpa_piper_vi` (`vits-piper-vi_VN-vais1000-medium`): `67.4/69.4 ms` short TTFA, RTF `0.030`.
    - `vieneu_tts_vi` (`vieneu==3.8.7`, `v3nano`, 4-step ONNX CPU, 24 kHz `Minh Quân`, isolated in `models/tts/vieneu/runtime`): `148.3/151.4 ms` short TTFA, RTF `0.055`, exact `0.830` speed ratio at `1.2x`.
  - Both VI options will be evaluated in `P1-T05` E2E co-residency before final Phase 1 ADR lock-in.


---

## 7. Phase 1 Joint Co-Residency Proof & Model Lock-In (`P1-T05`, `ADR-004`)

- **Locked Production Stack (`D:\BTL\.ai-ops\ADR\ADR-004-PHASE1-MODEL-LOCK-IN.md`):**
  - **VAD (CPU, `0.0 MB` VRAM):** Silero VAD v5 (`faster_whisper.vad.get_vad_model()`, `CPUExecutionProvider`), 512-sample (32 ms) frames (pad trailing zeros to multiple of 512), `threshold=0.5`, `min_speech_frames=8` (`256 ms`). Proven **5/5 (100%)** no-speech stress clips gated before ASR (`max_prob <= 0.13`, 0 phantom text).
  - **ASR (GPU, `1.31 GB` delta VRAM):** `faster-whisper large-v3-turbo` **`compute_type="int8"`** (`beam_size=1`, `temperature=0.0`, `without_timestamps=True`, `condition_on_previous_text=False`, `vad_filter=False`). `int8_float16` gave no speedup; `float16` took `2331 MB` and was slower.
  - **MT (Isolated GPU `:8081`, `1.29 GB` delta VRAM):** `HY-MT1.5-1.8B-Q4_K_M.gguf` on `llama-server.exe b13171` (`--ctx-size 1024 --n-gpu-layers 99 --parallel 1 --cache-reuse 256 --flash-attn on`), `100%` KV prompt cache hit, SSE TTFT `19.9 ms` p50.
  - **TTS (CPU, `0.0 MB` VRAM default):** `sherpa-onnx==1.13.4` Piper VI/EN/ZH (`num_threads=4`, 22.05 kHz) as Ultra-Fast default; `VieNeu-TTS v3 Nano` (`Minh Quân`, 24 kHz, `+84 MB` ONNX arena) as optional natural VI voice.
- **Verified Joint Numbers:** System Peak VRAM = **`2738.05 MB` (`2.74 GB` / `6144 MB`, `2.06 GB` headroom below `4.80 GB`)**; Overlapped Ultra-Fast TTFA (`N=24`, 6 directions `VI↔EN↔ZH`) = **`p50 543.81 ms`, `p95 942.53 ms`** (both beat `< 850 / < 1000 ms` SLA!); `balanced_e2e` (`N=6`) = `630.2 / 713.0 ms` (`overlap_saved p50 = 92.3 ms`); VieNeu VI (`N=8`) = `710.9 / 928.9 ms`.
- **Tooling Quirk (IMPORTANT for Phase 2–6 Verification Commands):**
  - Always invoke pytest as `D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml ...` (not bare `pytest.exe`) so repo root `D:\BTL` is on `sys.path`.
  - Always invoke ruff with `--config D:\BTL\backend\pyproject.toml` so project rule configuration applies cleanly.


---

## 8. Phase 2 Windows Audio Layer Summary (`milestone/phase-2`, `P2-T01`..`P2-T04`)

- **Complete `backend/app/audio/` Stack (`0.00 GB` VRAM, 78 Phase-2 unit + live Windows tests PASS):**
  - `ring_buffer.py`: `AudioRingBuffer` (`16 kHz / 512`-sample `32 ms` FIFO, O(1) fixed memory, `0.135 ms`/48k-stereo block via `scipy.signal.resample_poly`, `read_pre_speech(256 ms)` = `4096` samples non-destructive).
  - `discovery.py`: `AudioDiscoveryService` (WASAPI endpoint deduplication, COM-safe `pycaw` active audio PIDs, multi-process browser root/active dedupe, excludes `os.getpid()`).
  - `capture.py`: `ProcessLoopbackCapture` (`capture-system-or-process-audio==1.4.1`, `ProcessScope.TREE`, live verified `78.1 ms` first frame / `-120.0 dBFS` 0% echo loop), `MicrophoneCapture` (auto native-rate fallback), `BrowserTabAudioIngestor` (PCM16LE `/ws/audio-in`), `create_capture_source()`.
  - `playback.py`: `HeadphoneOutputEngine` (`sounddevice.OutputStream`, `< 1 ms` enqueue, pitch-preserving WSOLA `1.0x→1.25x` `440 Hz ±0.5 Hz` in `2.4 ms`, 5 ms Hann fade, bounded FIFO, off-callback `playback-state-notifier`).
  - `ducking.py`: `AutoDuckingController` (dedicated `ducking-com-worker` STA thread, thread-cached `PycawVolumeBackend` `0.11 ms`/write, write-once baseline, smooth interruptible ramp, crash-safe restore via `__exit__`/`stop()`/`atexit`).
- **Session Wiring Order for Phase 4 (`P4-T01`):** `ducker.start()` → `playback.start()` → `playback.set_playback_state_callback(ducker.on_speaking_changed)` → `capture.start()` (keep mic/loopback/playback warm across utterances to eliminate `~0.6 s` PortAudio cold init!).


---

## 9. Phase 3 Streaming AI Pipeline Summary (`milestone/phase-3`, `P3-T01`..`P3-T05`)

- **Complete `backend/app/pipeline/` Stack (108 Phase-3 unit + live GPU/CPU tests PASS, `ADR-004` locked):**
  - `vad.py`: `SileroStreamingVadScorer` (stateful CPU ONNX, `0.0` batch diff, `0.085 ms`/frame, `0 MB` VRAM) + `DualModeVadEndpointing` (`ULTRA_FAST` 320 ms / `BALANCED` 640 ms, 256 ms pre-speech, 480 ms partials, 5/5 stress gated).
  - `asr.py`: `StreamingAsrWorker` (`faster-whisper large-v3-turbo int8`, `1.31 GB` delta, `367–389 ms`), 4-layer `HallucinationShield` (L1 pre-gate + L2 confidence + L3 repetition + L4 phantom blacklist), `LocalAgreementTracker`, `GlossaryBiasFormatter`.
  - `mt_server.py` & `mt_client.py`: `LlamaServerManager` (`127.0.0.1:8081`, pure `ctypes` `WindowsJobObject` `0.3 ms` kill-on-close, bounded auto-restart) + `LlamaMtClient` (async SSE streaming, `STATIC_SYSTEM_PROMPT`, warm TTFT `24.15 ms`, `cache_n=41`, `CancelledError` barge-in).
  - `context.py`: `SlidingContextManager` (3 turns / 600 chars), `MtGlossaryFormatter` (relevance-ranked live glossary), `StreamingClauseChunker` (`ADR-004` dual-mode VI/EN/ZH clause emitter).
  - `tts.py`: `CpuTtsRouter` (`0.0 MB` VRAM, `sherpa-onnx==1.13.4` pinned in `backend/requirements.txt`, Piper VI/EN/ZH `73–83 ms` + lazy `VieNeu-TTS v3 Nano` 24 kHz, `prewarm()`, `already_speed_adjusted=True`, `loaded_model_labels()`).
- **Important Sandbox Testing Note:** On Windows inside Antigravity sandbox, `asyncio` `ProactorEventLoop` tests require `BypassSandbox: true` (outside sandbox they pass in seconds).



---

## 10. Phase 4 Python AI Engine Sidecar Summary (`milestone/phase-4`, `P4-T01`..`P4-T03`)

- **Complete `backend/app/orchestrator/` & `backend/app/api/` + `backend/app/main.py` Stack (65 Phase-4 unit & integration tests PASS):**
  - `orchestrator/pipeline_orchestrator.py`: 4-task overlapped async pipeline (`vad_capture_loop` → `asr_worker_loop` → `mt_worker_loop` ∥ `tts_worker_loop`), bounded queues, barge-in `cancel_current()`, thread-safe `call_soon_threadsafe` event fanout, crash-safe teardown.
  - `api/routes.py`, `api/runtime.py`, `api/exporter.py`: All 11 frozen `camelCase` REST endpoints under `/api/*` (`health`, `audio/devices`, `audio/processes`, `session/status`, `session/start`, `session/stop`, `session/config`, `session/cancel`, `glossary` GET/PUT, `transcript/export?format=txt|md|srt` UTF-8 with BOM-safe `.txt`/`.md`/`.srt`), thread-safe `SidecarRuntime`.
  - `api/websockets.py` & `main.py`: `WS /ws/events` (immediate initial `telemetry` + periodic telemetry + orchestrator `SidecarEventDto` fanout with slow-client drop-oldest isolation), `WS /ws/audio-in` (binary 1024-byte `16 kHz` mono PCM16LE ingress for `browserTab` mode), strict CORS allowing `http://localhost:5000` & `http://127.0.0.1:5000`, FastAPI `lifespan` guaranteed `runtime.shutdown()`, import-safe (`0 MB` VRAM delta on import).
- **Sidecar Launch Command (for Phase 5–6):** `D:\BTL\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir D:\BTL\backend --host 127.0.0.1 --port 8001`
- **Phase 5 .NET 8.0 Reminder:** Always run `dotnet` from `D:\BTL\web` (or targeting `D:\BTL\web\V2VInterpreter.sln`) so `web/global.json` pins SDK **`8.0.428`**; always format numbers with `CultureInfo.InvariantCulture` (workstation culture is `vi-VN` decimal comma); ZERO Node.js/React/Vite/TypeScript (`ADR-002`).



---

## 11. Phase 5 C# .NET 8.0 Blazor Interactive Server Web Cockpit Summary (`milestone/phase-5`, `P5-T01`..`P5-T03`)

- **Complete `web/V2VInterpreter.Web/` Stack (`net8.0`, SDK `8.0.428` pinned via `web/global.json`, 134/134 xUnit tests PASS, `0` warnings with `-warnaserror`, ZERO Node.js/npm/CDN):**
  - `Options/SidecarOptions.cs` + `Services/SidecarApiClient.cs` (all 11 frozen `camelCase` REST endpoints via `SidecarJson.Options` + `SidecarApiException` + `ExportTranscriptAsync`) + `Services/SidecarEventStreamClient.cs` (Scoped `IAsyncDisposable`, `/ws/events`, 1 MiB multi-frame, capped backoff reconnect).
  - `wwwroot/js/{pcm16WorkletProcessor,tabAudioCapture}.js` (only 2 vanilla JS files: phase-continuous 16 kHz mono Int16 512-sample `AudioWorklet` → direct binary `ws://127.0.0.1:8001/ws/audio-in`, `GainNode(0)` sink for Chromium stability, zero speaker echo) + `Services/BrowserTabAudioInterop.cs` + `Services/SessionControlController.cs` (rollback on cancel, hot `PATCH`, barge-in) + `Components/SessionControlPanel.razor`.
  - `Services/LiveSubtitleFeedController.cs` (4-stage merge, `MaxItems = 200`, 20-sample `MedianTtfaMs`, Ducking/TTS/Telemetry) + `Services/GlossaryDrawerController.cs` (live `PUT /api/glossary`, dedupe, bulk `=>`/`=`) + `Program.cs` Minimal API `GET /downloads/transcript?format=txt|md|srt` + `Components/{LiveSubtitlePanel,GlossaryDrawer,Pages/Home}.razor`.
- **Web App Launch Command (for Phase 6):** `dotnet run --project D:\BTL\web\V2VInterpreter.Web\V2VInterpreter.Web.csproj --configuration Release --urls http://localhost:5000` (with cwd `D:\BTL\web`).



---

## 12. Phase 6 Final Verification & `milestone/v1.0-production` Delivery Summary (`P6-T01`..`P6-T03`)

- **Project Complete (`26 / 26` tasks — `100%`, zero retries across all 26 tasks!):**
  - `P6-T01`: Real RTX 3050 6-dir `VI↔EN↔ZH` E2E (`benchmarks/verify_e2e_sla.py`) — `ultraFast` TTFA `p50 592.83 ms / p95 675.56 ms`, Peak VRAM `2740.05 MB` (≤ `4800 MB`), `0` hallucinations, Live C#↔Python Round-Trip PASS.
  - `P6-T02`: Real dense soak (`benchmarks/soak_and_fault_test.py`, supports `--duration-minutes 30`) — 36 utterances/6 dirs TTFA `p50 583.9 / p95 611.1 ms`, VRAM drift `+4.0 MB`, `0` hallucinations, **5/5 live fault injections PASS** (`llama-server.exe` kill→restart PID, 20 WS churn, barge-in, live `pycaw` restore `1.0→0.25→1.0`, 10 C# Blazor circuits), plus `LiveSubtitleFeedController.cs` `TtsStatus` latency hardening.
  - `P6-T03`: 1-Click Windows Launcher (`start_interpreter.bat` + `scripts/start_app.ps1`, live `-SmokeTest` PASS in `12 s` with `0` zombies & clean port release), `USER_GUIDE.md` (Vietnamese end-user guide + 3-minute demo), updated `README.md`, `tests/test_launcher.py` (PowerShell 5.1 AST gate), **142/142 xUnit** + **108/108 release-gate pytest** PASS.
- **Launch Note:** Kestrel binds both `127.0.0.1` and `[::1]` automatically when given `--urls http://localhost:5000` (do NOT pass `127.0.0.1:5000` simultaneously).



---

## 13. Phase 7 `v1.1-realtime` Hardening Summary (`ADR-005`, `P7-T01`..`P7-T03`)

- **All 4 Field Defects Resolved & Verified (`29 / 29` tasks — `100%`, zero retries):**
  - `P7-T01`: `_AsrPriorityInbox` (final-first, 1-slot coalesced partial), breath-pause VAD (`1.216 s / 128 ms`, `2.08 s` ceiling), `1.35x` WSOLA + `3.5 s` latency-bounded playback + deadline-aware TTS shedding → 54 s real continuous speech **Processing TTFA `554.8 / 696.2 ms`**, **Perceived Audio Lag `589.1 / 1401.4 ms`** (down from `~10 s`!).
  - `P7-T02`: Pre-constructed generation-gate Windows Default Render Endpoint hot-swap (**`72.75–85.27 ms`** preserving FIFO + resampling) + 3-layer Proper-Noun Shield (`STATIC_SYSTEM_PROMPT` + `SessionProperNounTracker` + deterministic streaming ASCII sentinel unmasker `ZXQTERM1QXZ`, `4/4` live RTX 3050 Thai names verbatim across EN/VI/ZH).
  - `P7-T03`: Newest-First pinned #1 live subtitles + honest `Độ trễ loa` telemetry + default `OutputDeviceId = null` ("Theo mặc định hệ thống Windows") + quick **"Tên riêng cần giữ nguyên"** box + smart stale-port reclaim in `start_app.ps1` + **`stop_interpreter.bat`** (**155/155 xUnit** + **130/130 pytest** PASS, live `-SmokeTest` PASS).



---

## 14. Phase 8 `v1.2-subsecond-complete` Summary (`ADR-006` + `ADR-007`, `P8-T01`..`P8-T02`)

- **Complete Sub-Second Realtime on BOTH AC & 30 W Battery (`31 / 31` tasks — `100%`):**
  - `P8-T01`: Native multi-turn HY-MT (`0/6` prompt leaks, `5/6` KV hits, `47 ms` TTFT, `7/7` Thai proper names verbatim), Layer-4 `Silence` / `[Silence]` / `[Music]` / `[BLANK_AUDIO]` shield, rolling 10-word ASR tail context.
  - `P8-T02`: 100% Complete-Sentence Iron Law (`dropped_continuation_clauses == 0`), `trim_tts_dead_air()` + linear pitch-preserving WSOLA `1.0x→1.55x`, Dual-Signal WPM + Queue-Depth speed controller, and `ADR-007` Battery-Resilient Power-Aware AI (`backend/app/core/power.py` Win32 P-core EcoQoS opt-out + `SetThreadExecutionState`, Dual-Tier ASR `large-v3-turbo` on AC / `faster-whisper-small` on 30 W battery + battery partial-ASR gating + dynamic token bounds).
  - **Measured ON 30 W BATTERY (`57%`, 71.4 s continuous incl. Fast EN `1.25x`):** `34/34` complete sentences (`0` cuts), Processing TTFA **`574.0 / 643.8 ms`**, Perceived Audio Lag **`593.4 ms` p50 / `1316.9 ms` p95** (`609.25 ms` on Fast EN `1.25x`), Peak VRAM **`1938.05 MB`**, `0` hallucinations, `0` zombies, **146/146 pytest + 155/155 xUnit + live 1-Click Smoke PASS**.



---

## 15. Phase 9 `v1.3-semantic-prosody` Summary (`ADR-008`, `P9-T01`)

- **Semantic Interrogative Preservation & ToBI Prosodic Pauses (`32 / 33` tasks — Phase 9 DONE):**
  - `backend/app/pipeline/prosody.py` (`0 MB` VRAM, pure `numpy` + stdlib):
    - `detect_rising_intonation()` ($F_0$ autocorrelation on final `350 ms` speech, `>= 1.18x`) restricted strictly to non-tonal English (`en`) when `not ends_strong` and `commit_reason != "max_duration"` (preventing Vietnamese *sắc*/*hỏi* and Mandarin Tone 2 lexical-tone false positives).
    - `analyze_fragment()` + `SemanticFragmentCoalescer` (Dynamic EVS holding ONLY cut interrogative/dangling fragments up to `750 ms`; complete sentences take the `0 ms` fast path) + `STATIC_SYSTEM_PROMPT` modality rule + `ensure_question_punctuation()` (**6/6 live RTX 3050 questions preserved**, **5/6 KV cache hits**).
    - Controlled ToBI prosodic boundary pauses appended **AFTER** `trim_tts_dead_air()` + WSOLA (`12 ms` cosine tail fade-out): `0 ms` mid-phrase soft splits (Break Index 1), `120 ms` clauses `,`/`;` (floor `80 ms`), `260 ms` sentences `.`/`!` (floor `180 ms`), `320 ms` questions `?` (floor `220 ms`).
  - `tts.py` + `pipeline_orchestrator.py`: `bound_speech_duration_speed()` (`max_speech_duration_s`), `adaptive_speed_enabled=False` guard, zero lone-punctuation TTS chunks, consecutive ASR echo guard + short-fragment context guard.
  - **Verified Proof (`benchmarks/continuous_realtime_report.json` — Low-Power `faster-whisper-small:int8` tier, `12/12` STRICT GATES PASS):** `34/34` complete (`0` cuts), Processing TTFA **`478.75 / 936.08 ms`**, Perceived Audio Lag **`507.98 ms` p50 / `1215.07 ms` p95**, Fast EN `1.25x` **`478.75 / 1147.74 ms`**, Peak VRAM **`1938.05 MB`**, `shed_events = 0`, `lone_punct = 0`, `0` tonal false questions, `0` hallucinations, `0` zombies; **`244/244` pytest + `155/155` xUnit + live 1-Click Smoke `v1.3` PASS**.



---

## 16. Phase 10 `v1.4-elastic-edge` Summary (`ADR-009`, `P10-T01`)

- **Hardware-Elastic & Charger-Free 2026 Edge-AI Engine (`33 / 33` tasks — `100%` DONE, Attempt 1 First-Shot PASS!):**
  - `backend/app/core/power.py` + `config.py`: `ComputeTier` (`gpu_ac` / `gpu_battery` / `cpu_edge`), Win32 `GetLogicalProcessorInformationEx` P-core probe (`detect_p_core_count()` → `6` P-cores on i7-13620H), `detect_cuda_device_count()`, `detect_hardware_tier()`, `V2V_DEVICE_PREFERENCE=auto|cuda|cpu`, and `PowerProfileWatcher` (poll `2.0 s`, immediate `AC → Battery`, `5.0 s` anti-flap `Battery → AC`).
  - `backend/app/pipeline/mt_server.py`: `--flash-attn on --cache-type-k q8_0 --cache-type-v q8_0 --threads <p_cores>`; `build_environment()` sets `CUDA_VISIBLE_DEVICES=-1` ONLY when `n_gpu_layers == 0`, guaranteeing an exact **`0.00 MB` GPU VRAM delta** on `cpu_edge`.
  - `backend/app/pipeline/asr.py`, `orchestrator/pipeline_orchestrator.py`, `api/runtime.py`, `main.py`: Lock-safe `StreamingAsrWorker.switch_model()`, `orchestrator.set_skip_partial_asr()`, `runtime.set_asr_model_label()`, and lifespan `PowerProfileWatcher` hot-swapping ASR mid-session without dropping active meetings or leaking resources on shutdown.
  - **Verified Proof:** `304/304` pytest (12 suites incl. 32 new `test_elastic_edge.py` tests: live Q8_0 KV cache hit + live `cpu_edge` `0.00 MB` VRAM ASR+MT!), `ruff` 0 errors, `155/155` C# xUnit, **`12/12` STRICT continuous gates PASS** (`gpu_battery`: `34/34` complete, Processing TTFA **`512.82 / 918.76 ms`**, Perceived Lag **`534.16 / 1417.41 ms`**, Peak VRAM **`1916.05 MB`**, `shed_events=0`, `0` hallucinations, `0` zombies), and live 1-Click Launcher `v1.4` Smoke PASS!



---

## 17. Phase 11 `v1.5-cabin-interpreter` Summary (`ADR-010`, `P11-T01`)

- **Neuro-Symbolic Simultaneous Cabin-Interpreting Discourse Engine & Prosodic Suspension (`34 / 34` tasks — `100%` DONE, Attempt 1 First-Shot PASS!):**
  - `backend/app/pipeline/discourse.py` (`0 MB` VRAM, `< 0.5 ms` CPU): `clean_spoken_disfluencies()` (EN/VI/ZH fillers + stutter collapse with reduplication allowlist), `DiscourseStateTracker` (correlative anticipation, heavy-subject detection, `4.5 s` stale expiry, session/barge-in reset), `apply_discourse_bridge()` (Salami cohesive glue + zero-apology seamless pivoting, proper-noun-safe lowercasing, no double-glue).
  - `backend/app/pipeline/prosody.py` + `tts.py` + `pipeline_orchestrator.py`: Decoupled `is_continuation_open` (open mid-sentence VAD cut: `,`/`，` Piper VITS conditioning + `75 ms` breath floor `50 ms` + `4 ms` energy-sustain fade + English-only `+4%` pitch sustain keeping VI/ZH lexical tones 100% pure!) from completed semantic sentences (`260 / 320 ms` ToBI Break Index 4 + `12 ms` terminal fade). Added `disable_process_eco_qos()` in `CpuTtsRouter.load()` (`~500 ms → ~75 ms` on 30 W battery).
  - `backend/app/pipeline/mt_client.py`: Added crisp 1-sentence linear spoken-order directive to byte-stable `STATIC_SYSTEM_PROMPT` (`cache_n = 160` KV hits, `0` leaks).
  - **Verified Proof:** `330/330` pytest (13 suites incl. 3 live RTX 3050 cabin scenarios + 6 live questions + live Q8_0 KV + live `0.00 MB` VRAM `cpu_edge`), `31/31` playback tests, `ruff` 0 errors, `155/155` C# xUnit, **`12/12` STRICT continuous gates PASS** (`gpu_battery`: `34/34` complete, Processing TTFA **`498.02 / 948.58 ms`**, Perceived Lag **`515.90 / 1386.63 ms`**, Fast EN `1.25x` **`516.16 / 1418.70 ms`**, Peak VRAM **`1918.05 MB`**, `0` hallucinations, `0` zombies), and live 1-Click Launcher `v1.5` Smoke PASS!

---

## 18. Phase 12 `v1.6-studio-flow` Summary (`ADR-011`, `P12-T01`..`P12-T02`)

- **Compact Spoken Diction, Anti-Replay Continuation, 13-Voice Local Studio & Continuous Typewriter Flowing Paragraph Transcript (`36 / 36` tasks — `100.0%` DONE, both tasks Attempt 1 First-Shot PASS!):**
  - `P12-T01` (Backend AI Precision & Multi-Voice Studio): Eliminated `"và "` over-gluing on `salami_additive`, shortened discourse bridges to 1–3 syllables (`"nên "`, `"nhưng "`, `"mà còn "`, `"nhưng thực tế "`), prevented context replay on short fragments (`<= 5` words / `<= 16` CJK) + `strip_context_replay()`, fixed embedded indirect WH-clauses & continuation predicates not turning into `?`, added VI/EN/ZH meaning-preserving spoken lexical condensation (`condense_spoken_translation()`, `28–49%` syllable reduction), and unlocked **13 pre-installed `0.00 MB` VRAM CPU Studio voices** (`7 VI`: Piper + 6 VieNeu 24 kHz presets sharing 1 lazy engine; `3 EN`: Piper + Kokoro `af_heart`/`am_michael`; `3 ZH`: Piper + Kokoro `zf_xiaobei`/`zm_yunxi`) exposed via `GET /api/tts/voices` and hot-switchable `SessionConfigDto.ttsVoiceId`.
  - `P12-T02` (C# `.NET 8.0` Blazor Cockpit & Release): Synced C# v1.1 contracts (`TtsVoiceId`, `TtsVoiceDto`, `TtsVoicesResponse`, `GetTtsVoicesAsync()`), upgraded `LiveSubtitlePanel.razor` + `LiveSubtitleFeedController.cs` + `transcriptScroll.js` (31-line vanilla ES module, `IAsyncDisposable`) to default **Continuous Typewriter Flowing Paragraphs (`Văn bản liền mạch`)** with blinking `▍` caret, smart `>= 6 s` / language-pair / `>= 420`-char paragraph breaks, `Hiện bản gốc`, `↓ Về cuối văn bản`, and 1-click toggle to `Dạng thẻ chi tiết`; added dynamic `Giọng đọc bản dịch` 13-voice dropdown in `SessionControlPanel.razor` with automatic live `PATCH /api/session/config` hot-switch; updated launcher & docs to `v1.6-studio-flow`.
  - **Verified Proof:** `439/439` Python pytest (15 suites) + `67/67` release-gate pytest, `ruff` 0 errors, `dotnet build --configuration Release -warnaserror` (`0` warnings / `0` errors), **`169/169` C# xUnit**, **`12/12` STRICT battery gates PASS** (`474.24/990.24 ms` TTFA, `534.46/1408.74 ms` perceived, `511.32/1293.07 ms` Fast EN, `1918.05 MB` VRAM, `0.00 MB` CPU studio TTS delta), and live `v1.6` 1-Click Smoke + clean Stop PASS (`0` zombies, ports `8001/5000/8081` free).

---

## 19. Phase 13 `P13-T01` Verified World Models & Speed Baseline (`ADR-012`)

- **Verified On-Disk CPU ONNX Assets (`0.00 MB` VRAM, downloaded by `scripts/setup_world_models.ps1`):**
  - Diarization Segmentation: `models/diarization/sherpa-onnx-pyannote-segmentation-3-0/model.onnx`
  - Speaker Embedding: `models/diarization/3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx`
  - French Piper: `models/tts/vits-piper-fr_FR-siwis-medium/fr_FR-siwis-medium.onnx`
  - German Piper: `models/tts/vits-piper-de_DE-thorsten-medium/de_DE-thorsten-medium.onnx`
  - Spanish Piper: `models/tts/vits-piper-es_ES-davefx-medium/es_ES-davefx-medium.onnx`
  - Italian Piper: `models/tts/vits-piper-it_IT-paola-medium/it_IT-paola-medium.onnx`
  - Russian Piper: `models/tts/vits-piper-ru_RU-irina-medium/ru_RU-irina-medium.onnx`
  - Korean Mimic3 VITS: `models/tts/vits-mimic3-ko_KO-kss_low/ko_KO-kss_low.onnx` (verified `sherpa_onnx.OfflineTts`, 1 speaker, 22050 Hz, `espeak-ng-data`)
  - Japanese / Multi-Lang Kokoro (existing): `models/tts/kokoro-multi-lang-v1_0/model.onnx` (54 speakers: `af_heart=3`, `am_michael=16`, `ef_dora=28`, `em_alex=29`, `ff_siwis=30`, `if_sara=35`, `im_nicola=36`, `jf_alpha=37`, `jm_kumo=41`, `zf_xiaobei=45`, `zm_yunxi=50` — note `am_michael` is `16` and `zf_xiaobei` is `45`!).
- **P13-T01 Speed Baseline (Charger-Free `gpu_battery`):** Processing TTFA `422.51 / 963.70 ms` (`-10.9%` p50 vs `v1.6`), Perceived Lag `459.77 / 1358.94 ms` (`-14.0%` p50), Peak VRAM `2017.94 MB`, `12/12` STRICT gates PASS, `1069` pytest + `201` xUnit PASS.

---

## 20. Phase 13 `P13-T02` Verified 10-Language & Smart Segmentation Baseline (`ADR-012`)

- **Sentence Segmentation (`vad.py`, `prosody.py`, `asr.py`, `pipeline_orchestrator.py`):**
  - Energy-valley inter-word cut (`valley_search_frames=6`, `max_duration_overlap_frames=3` = `96 ms` seam carry-over), `stitch_boundary_seam()`, `deduplicate_leading_seam()`, abbreviation-safe `split_complete_sentences()` (`utt-<id>-<n>`), tonal/pitch-accent $F_0$ exclusion (`vi`/`zh`/`ja`), and 10-language Layer-4 phantom shield.
- **10-Language Lazy CPU TTS (`26` catalog voices, `0.00 MB` GPU VRAM delta):**
  - Core `vi`/`en`/`zh` preloaded at startup (`CORE_TTS_LANGS`); `fr/de/es/it/ru` Piper (`67–96 ms`, RTF `0.042–0.052`), `ko` Mimic3 VITS (`122 ms`, RTF `0.056`), and `ja` Kokoro (`712 ms`, RTF `0.371`, `lang="ja"`, `lexicon=""`) lazy-load under per-language lock on first use.
- **Verified Live RTX 3050 Battery Benchmark:** Processing TTFA **`443.91 / 871.24 ms`**, Perceived Lag **`459.81 / 1058.91 ms`**, Peak VRAM **`2028.5 MB`**, `36/36` utterances, `12/12` STRICT gates PASS, `1087` pytest PASS.

---

## 21. Phase 13 `P13-T03` Verified 100% CPU Multi-Speaker Diarization & Overlap Separation (`ADR-012`)

- **New Modules (`0.00 MB` GPU VRAM, Lazy-Loaded CPU ONNX):**
  - `backend/app/pipeline/diarization.py`: `PyannoteOverlapDetector` (`CPUExecutionProvider`, 7-class powerset, warm `43.04 ms`, `0.9867` overlap detection vs `0.00` single) + `OnlineSpeakerDiarizer` (`3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx`, `provider="cpu"`, `100%` 8/8 clustering on real male/female clips, `spk-1..8` / `"Người nói 1..8"`, EMA `0.20` on clean turns only, per-speaker spectral envelopes).
  - `backend/app/audio/speaker_separation.py`: `OverlappedSpeechSeparator` (mid-chunk sequential split with `32 ms` cosine cross-fade + `focusDominant` STFT Wiener isolation improving target correlation `0.8205 → 0.8741` while suppressing interferer `0.7379 → 0.5160`).
- **Orchestrator & Exporter:** `off` (zero overhead), `diarize` (concurrent with GPU ASR + no cross-speaker coalescer merge), `focusDominant` (pre-ASR isolation + pinned `focusedSpeakerId`), speaker-aware `.TXT`/`.MD`/`.SRT` preserving byte-identical legacy output. **`22/22` new + `1109` full Python pytest PASS**, `0` zombies.

---

## 22. Phase 13 Complete — `milestone/v1.7-turbo-diarization-world` (`ADR-012`, `40/40` DONE)

- **All 4 Phase 13 Micro-Tasks (`P13-T01`..`P13-T04`) Approved First-Shot (Attempt 1):**
  - `P13-T04` Blazor Cockpit (`net8.0`, SDK `8.0.428`): 10-language dropdowns across `SessionControlPanel`/`GlossaryDrawer`/`LiveSubtitlePanel`, 3-mode CPU speaker separation selector with live hot-switch, color-coded speaker pills (`.speaker-color-1..4`), `Nói song song` overlap chip, automatic paragraph break on speaker change in `Văn bản liền mạch`, 1-click `FocusSpeakerAsync` speaker pin/unpin, `v1.7-turbo-diarization-world` launcher & docs (`README.md`, `USER_GUIDE.md`, `FEEDBACK_TRACKER.md`).
  - **Final Verified Release Gates:** `dotnet build --configuration Release -warnaserror` (`0W/0E`), **`213/213` C# xUnit PASS**, **`1109` Python pytest PASS** (`57/57` release subset PASS), `ruff` 0 errors, **`12/12` STRICT battery gates** (`443.9/871.2 ms` TTFA, `459.8/1058.9 ms` perceived, `2028.5 MB` Peak VRAM, `0.00 MB` CPU TTS/diarization delta), and live **`start_interpreter.bat -SmokeTest` PASS (`0` zombies, ports `5000/8001/8081` free)**.

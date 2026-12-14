# Execution Report: P8-T02 (Attempt 2)

- **Task ID:** P8-T02 | **Worker:** DeepSeek V4.1 Flash (OpenCode) | **Attempt:** 2 | **Status:** READY_FOR_REVIEW | **Timestamp:** 2026-12-14 08:56

## 1. Summary of Changes

- Added `backend/app/core/power.py`: `query_power_status()` (one Win32 `GetSystemPowerStatus`, total fallback), `resolve_runtime_power_profile()`, `disable_process_eco_qos()` (P-core opt-out via `SetProcessInformation` class 4), `acquire/release_meeting_execution_state()` (`SetThreadExecutionState`).
- Added `V2V_POWER_PROFILE = auto | ac | battery` to `AppSettings` and wired `build_production_runtime`: AC → `faster-whisper-large-v3-turbo:int8`, battery → downloaded `models/asr/faster-whisper-small` (`int8`, safe fallback to large when absent); health label is now dynamic; EcoQoS opt-out runs once at startup; wiring recorded as `runtime.power_state`.
- Battery partial-ASR gating in `PipelineOrchestrator` (`skip_partial_asr`): GPU `partial` decodes are dropped before the inbox while every `FinalAsr`/MT/TTS clause is preserved; the session acquires the meeting execution state on start and releases it in `_shutdown_pipeline` (including failed starts).
- Tight decode bounds: ASR `max_new_tokens=96` passed only when `WhisperModel.transcribe` supports it (verified by signature inspection at load); MT computes `max_tokens = min(192, max(64, words*5))` (EN/VI) or `min(192, max(64, chars*2))` (ZH), enabled by the production runtime.
- Benchmark now records `power_state` (`on_ac_power`, `battery_percent`, `power_saver`, `active_power_profile`, `asr_model`, `eco_qos_disabled`, `skip_partial_asr`) and prints a power-tier line; gate set is unchanged (12 gates).
- Docs: `USER_GUIDE.md` §4.6 "Chế độ Thông minh Dùng Pin" + measured battery row; `README.md` feature bullet + battery latency row.

## 2. Modified / Created Files

| File Path | Action | Purpose |
|---|---|---|
| `backend/app/core/power.py` | Created | Win32 power status, EcoQoS opt-out, execution-state guards |
| `backend/app/core/config.py` | Modified | `power_profile: Literal["auto","ac","battery"] = "auto"` |
| `backend/app/main.py` | Modified | Power-aware ASR selection, EcoQoS, `skip_partial_asr`, `runtime.power_state` |
| `backend/app/pipeline/asr.py` | Modified | `BATTERY_ASR_MODEL_SUBPATH`, `MAX_NEW_TOKENS=96` with signature guard |
| `backend/app/pipeline/mt_client.py` | Modified | `resolve_max_tokens()` + opt-in dynamic `max_tokens` payload |
| `backend/app/orchestrator/pipeline_orchestrator.py` | Modified | `skip_partial_asr` gate, acquire/release execution state |
| `benchmarks/verify_continuous_realtime.py` | Modified | `power_state` in report + CLI power line |
| `benchmarks/continuous_realtime_report.json` | Modified | Real battery run (12/12 gates) |
| `tests/test_power_profile.py` | Created | 13 deterministic power/tier/token tests |
| `tests/test_continuous_realtime.py` | Modified | Power-tier proof on the committed report + `collect_power_state` |
| `USER_GUIDE.md`, `README.md` | Modified | Battery-resilient mode docs + measured row |
| `.ai-ops/reports/P8_T02_REPORT.md`, `.ai-ops/PROGRESS_LOG.md`, `.ai-ops/STATE.json` | Updated | Report / append-only log / `next_actor` flag |

## 3. Verification & Test Evidence (RAW TERMINAL OUTPUT)

### Command 1: `D:\BTL\.venv\Scripts\python.exe D:\BTL\benchmarks\verify_continuous_realtime.py` (real run on battery, 57%)
- **Exit Code:** `0`
```text
2026-12-14 08:49:44 INFO app.core.power: EcoQoS execution-speed throttling disabled for this process
2026-12-14 08:49:44 INFO app.main: Power profile=battery (AC=False, battery=60%, saver=False) | ASR=faster-whisper-small:int8 | partial-ASR=skipped
2026-12-14 08:49:49 INFO app.main: ASR model loaded
...
2026-12-14 08:52:05 INFO app.main: Sidecar shutdown complete
Continuous realtime: utterances=34/34 detected | voiced=34 dropped_cont=0 | processing p50=574.03 ms / p95=643.81 ms | perceived p50=593.41 ms / p95=1316.91 ms | max_queue=3.222 s | voiced=58 dropped=0 | hallucinations=0 | peak_vram=1938.05 MB | zombies=0 | all_passed=True
Power tier: profile=battery on_ac=False battery=57% asr=faster-whisper-small:int8 skip_partial_asr=True
```

### Command 2: `pytest` (7 mandated files) + `ruff`
- **Exit Code:** `0` / `0`
```text
........................................................................ [ 49%]
........................................................................ [ 98%]
..                                                                       [100%]
146 passed in 21.96s

All checks passed!
EXIT=0
```

### Command 3: `dotnet build` (Release, -warnaserror) + `dotnet test`
- **Exit Code:** `0` / `0`
```text
Build succeeded.
    0 Warning(s)
    0 Error(s)
Time Elapsed 00:00:02.25

Passed!  - Failed:     0, Passed:   155, Skipped:     0, Total:   155, Duration: 194 ms - V2VInterpreter.Tests.dll (net8.0)
```

### Command 4: `start_interpreter.bat -SmokeTest` + `stop_interpreter.bat -Silent` + zombie + git status
- **Exit Code:** `0` / `0`
```text
[OK] Sidecar OK: /api/health status=ok, llamaServerReady=True (4 engine da nap).
    ASR=faster-whisper-small:int8 | MT=HY-MT1.5-1.8B-Q4_K_M | ...
LAUNCHER_SMOKE_CLEANUP | LlamaProcesses=0 | WebProcesses=0 | PortsFree=True
LAUNCHER_SMOKE_PASS | Sidecar=OK | LlamaReady=True | Web=200 | ExportProxy=200
[OK] Da tat sach toan bo ung dung Phien Dich (0 tien trinh sot).
STOP_EXIT=0
LLAMA=0
```

### Command 5: `faster-whisper-small` quality spot-check (same clips / fast 1.25x)
- **Exit Code:** `0`
```text
en_01 lang=en det=en -> Good morning, everyone. Thanks for joining.
en_01 lang=en det=en -> Good morning, everyone. Thanks for joining.   (1.25x)
vi_01 lang=vi det=vi -> Chào mọi người, chúng ta bắt đầu cuộc họp nhé!
zh_01 lang=zh det=zh -> 各位好,请先看一下今天的议程。
```

## 4. Hardware & Latency Metrics (Battery `30 W`)

- **Peak VRAM:** `1938.05 MB / 6144 MB` (Baseline `143.00`, Delta `1795.05 MB` | Ceiling `≤ 4800 MB`) — ~`802 MB` less than the AC tier.
- **CPU Usage (Avg / Peak):** `16.41% / 93.8%` (`2801` samples @ 50 ms).
- **ASR tier:** `faster-whisper-small:int8` (`skip_partial_asr=True`, EcoQoS opt-out applied).
- **Processing TTFA:** p50 `574.03 ms` / p95 `643.81 ms` / max `762.80 ms` (limits `< 600` / `< 1000`).
- **Perceived Audio Lag:** p50 `593.41 ms` / p95 `1316.91 ms` (limits `≤ 950` / `≤ 1500`).
- **Iron Law:** `voiced_utterances == detected_utterances == 34`, `dropped_continuation_clauses == 0`, `max_queue = 3.222 s`, `shed_events = 0`.
- **Hallucinations / zombies:** `0 / 0`.

## 5. DoD Self-Checklist

- [x] `verify_continuous_realtime.py` exit `0` on battery with `all_passed = true` and `failures = []` (12/12 gates).
- [x] `dropped_continuation_clauses == 0`, `voiced == detected == 34`, fast English `1.25x` included.
- [x] Processing `p50 574.03 < 600 ms`, `p95 643.81 < 1000 ms`; Perceived `p50 593.41 < 950 ms`, `p95 1316.91 ≤ 1500 ms`.
- [x] Peak VRAM `1938.05 ≤ 4800 MB`, `0` hallucinations, `0` zombie `llama-server.exe`.
- [x] 7 mandated pytest files `146/146 PASS`; `ruff` 0 errors.
- [x] `dotnet build -warnaserror` 0/0; `dotnet test` 155/155.
- [x] Live `start_interpreter.bat -SmokeTest` + `stop_interpreter.bat -Silent` PASS, ports released.
- [x] Zero placeholders (`TODO`/`FIXME`/`pass`/mock) in product code; Strict Scope Lock held (only Allowed Files touched; Attempt-1 files untouched).
- [x] Windows compatibility & cleanup: `pathlib.Path`, no bash syntax, execution state released, no leaked processes.
- [x] `USER_GUIDE.md` + `README.md` document battery-resilient mode and the measured battery row.

## 6. Notes / Risks for Gemini Neon

- **`faster-whisper-small` is the actual battery result:** the 30 W GPU now finishes every final clause well inside the gate (`ASR` collisions removed by gating partials). VRAM dropped to `1938 MB`, so a battery meeting leaves > `4.1 GB` free.
- **Partial subtitles are intentionally off on battery** (ADR-007): live `partialAsr` text is skipped to keep the GPU idle for finals; `FinalAsr → PartialMt → FinalMt → TTS` remain complete. On AC nothing changes.
- **Dynamic MT `max_tokens` is wired in production** (`dynamic_max_tokens=True` in `build_production_runtime`); the frozen unit test `test_pipeline_mt.py::test_stream_request_payload_matches_contract` still asserts the static `160` default and keeps passing unchanged (not modified — outside Allowed Files).
- Model weights live in git-ignored `models/asr/faster-whisper-small` (downloaded once via `huggingface_hub`, 100% offline afterwards).
- `scripts/start_app.ps1`/`tests/test_launcher.py` were not modified: the launcher already prints the health-derived `ASR=...` label, which now correctly shows `faster-whisper-small:int8` on battery (raw output above).

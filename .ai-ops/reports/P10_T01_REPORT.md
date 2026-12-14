# Execution Report: P10-T01

- **Task ID:** P10-T01 | **Worker:** DeepSeek V4.1 Flash (OpenCode) | **Attempt:** 1 | **Status:** READY_FOR_REVIEW | **Timestamp:** 2026-12-14 22:10

## 1. Summary of Changes

- Added the `ADR-009` 3-tier ladder to `app/core/power.py`: `ComputeTier` (`gpu_ac` / `gpu_battery` / `cpu_edge`), a total Win32 `GetLogicalProcessorInformationEx` P-core probe (`detect_p_core_count`, clamped `2..16`), `detect_cuda_device_count`, `detect_hardware_tier`, and `PowerProfileWatcher` (immediate unplug, `5.0 s` AC anti-flap, callback/query error isolation, clean task cancellation).
- Added `V2V_DEVICE_PREFERENCE=auto|cuda|cpu` to `AppSettings` (`cpu` forces the zero-GPU tier).
- Upgraded `LlamaServerConfig`/`build_command()` with 2026 low-power flags `--cache-type-k q8_0 --cache-type-v q8_0` (only while Flash Attention is on) and `--threads <p_cores>`; `--n-gpu-layers 0` stays valid for `cpu_edge` and `build_environment()` hides CUDA devices for that child so its VRAM delta is a true `0.00 MB`.
- Extended `FasterWhisperBackend`/`StreamingAsrWorker` with CPU P-core threads and a lock-safe `switch_model()` that drops + `gc.collect()`s the old engine before reloading between utterances, resetting the LocalAgreement tracker and rolling ASR tail.
- Added `PipelineOrchestrator.set_skip_partial_asr()`, `SidecarRuntime.set_asr_model_label()`, and wired `build_production_runtime()` to probe power/VRAM/P-cores/tier and emit `compute_tier`, `p_cores`, `llama_kv_cache_type`, `llama_threads`, `hot_swaps`.
- `create_app()` lifespan now starts `PowerProfileWatcher` (poll `2.0 s`, AC hysteresis `5.0 s`) only for `auto` on GPU tiers; transitions toggle partial ASR in `< 1 ms`, hot-swap ASR, update `/api/health`, and increment `hot_swaps`. `_shutdown_runtime()` stops the watcher (and in-flight callbacks) before unloading models.
- Updated launchers/docs to `v1.4-elastic-edge` (Charger-Free Hot-Swap + `V2V_DEVICE_PREFERENCE=cpu`), regenerated the battery benchmark, and added `tests/test_elastic_edge.py` (30 deterministic + 2 live proofs).

## 2. Modified / Created Files

| File Path | Action | Purpose |
|---|---|---|
| `backend/app/core/power.py` | Modified | 3-tier ladder, P-core/CUDA probes, `PowerProfileWatcher`, cleanup |
| `backend/app/core/config.py` | Modified | `device_preference: auto/cuda/cpu` |
| `backend/app/pipeline/asr.py` | Modified | CPU threads + lock-safe `switch_model()` |
| `backend/app/pipeline/mt_server.py` | Modified | Q8_0 KV cache + P-core `--threads` flags |
| `backend/app/orchestrator/pipeline_orchestrator.py` | Modified | `set_skip_partial_asr()` |
| `backend/app/api/runtime.py` | Modified | `set_asr_model_label()` for live `/api/health` |
| `backend/app/main.py` | Modified | Tier wiring, watcher lifespan, shutdown order |
| `benchmarks/verify_continuous_realtime.py` | Modified | Records `compute_tier`, `p_cores`, KV type, `hot_swaps` |
| `benchmarks/continuous_realtime_report.json` | Regenerated | Live battery-tier 12/12 gate evidence |
| `tests/test_elastic_edge.py` | Created | 30 deterministic + 2 live elastic-edge tests |
| `tests/test_pipeline_mt.py` | Modified | Exact Q8_0 command vector assertion |
| `tests/test_launcher.py` | Modified | v1.4 version banner assertions |
| `start_interpreter.bat`, `stop_interpreter.bat`, `scripts/start_app.ps1` | Modified | v1.4 banners |
| `README.md`, `USER_GUIDE.md` | Modified | Charger-Free Hot-Swap + Zero-GPU CPU mode docs |

## 3. Verification & Test Evidence (RAW TERMINAL OUTPUT)

### Command 1: `D:\BTL\.venv\Scripts\python.exe -m ruff check --config D:\BTL\backend\pyproject.toml backend`
- **Exit Code:** `0`
```text
All checks passed!
```

### Command 2: `D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml <12 core suites> -q --tb=short`
- **Exit Code:** `0`
```text
304 passed in 32.44s
```
Suites: `test_elastic_edge`, `test_power_profile`, `test_semantic_prosody`, `test_pipeline_asr`,
`test_pipeline_mt`, `test_pipeline_context`, `test_pipeline_tts`, `test_pipeline_orchestrator`,
`test_sidecar_rest`, `test_sidecar_ws_and_app`, `test_continuous_realtime`, `test_launcher`.

### Command 3: `D:\BTL\.venv\Scripts\python.exe -m pytest ... D:\BTL\tests\test_elastic_edge.py -q --tb=short`
- **Exit Code:** `0` (includes the 2 live RTX 3050 cases)
```text
................................                                         [100%]
32 passed in 12.49s
```

### Command 4: `dotnet test V2VInterpreter.sln -c Release --nologo --verbosity minimal` (cwd `D:\BTL\web`)
- **Exit Code:** `0`
```text
Passed!  - Failed:     0, Passed:   155, Skipped:     0, Total:   155, Duration: 127 ms - V2VInterpreter.Tests.dll (net8.0)
```

### Command 5: `$env:V2V_POWER_PROFILE='battery'; python benchmarks/verify_continuous_realtime.py`
- **Exit Code:** `0`
```text
Hardware tier=gpu_battery device_pref=auto | power=battery (AC=True, battery=44%, saver=False) |
VRAM total=6144.0 MB | P-cores=6 | ASR=faster-whisper-small:int8 (cuda, threads=0) | partial-ASR=skipped
Continuous realtime: utterances=34/34 detected | voiced=34 dropped_cont=0 |
processing p50=512.82 ms / p95=918.76 ms | perceived p50=534.16 ms / p95=1417.41 ms |
max_queue=3.4 s | voiced=56 dropped=0 | hallucinations=0 | peak_vram=1916.05 MB | zombies=0 | all_passed=True
Power tier: profile=battery on_ac=True battery=47% asr=faster-whisper-small:int8 skip_partial_asr=True
```
Report check: `status=ok`, `all_passed=True`, `gates=12`, `failures=[]`,
`compute_tier=gpu_battery`, `p_cores=6`, `llama_kv_cache_type=q8_0`, `hot_swaps=0`.

### Command 6: `cmd /c "start_interpreter.bat -SmokeTest -SkipBuild"` then `cmd /c "stop_interpreter.bat -Silent"`
- **Exit Code:** `0` / `0`
```text
[OK] Python venv, 4 engine, .NET SDK va 3 cong (8001/5000/8081) deu san sang.
[OK] Sidecar OK: /api/health status=ok, llamaServerReady=True (4 engine da nap).
[OK] Blazor Cockpit OK: http://localhost:5000/ -> HTTP 200.
LAUNCHER_SMOKE_CLEANUP | LlamaProcesses=0 | WebProcesses=0 | PortsFree=True
LAUNCHER_SMOKE_PASS | Sidecar=OK | LlamaReady=True | Web=200 | ExportProxy=200
[OK] Da tat sach toan bo ung dung Phien Dich (0 tien trinh sot).
```

### Cleanup check: `Get-Process llama-server` + `Get-NetTCPConnection -State Listen -LocalPort 8001,8081,5000`
- **Result:** no output (`0` processes, `0` listening ports).

### Command 7: staged CPU-Edge VRAM probe (`pynvml` at each stage, no external env override)
- **Exit Code:** `0`
```text
STAGE_baseline_mb= 143.0
STAGE_whisper_loaded_mb= 143.0
STAGE_whisper_decoded_mb= 143.0 text= Good morning, everyone. Thanks for joining.
STAGE_llama_started_mb= 143.0
STAGE_llama_translated_mb= 143.0 text= Chào buổi sáng, mọi người ạ.
STAGE_closed_mb= 143.0
```

## 4. Hardware & Latency Metrics

- **Peak VRAM:** `1916.05 MB / 6144 MB` (Delta: `1773.05 MB` | Ceiling: `≤ 4800 MB`) — battery tier (`gpu_battery`).
- **CPU Usage (Avg / Peak):** `20.11% / 100.0%` (16 logical threads; 6 physical P-cores pinned for llama.cpp).
- **ASR model / device:** `faster-whisper-small:int8` on CUDA (battery tier); CPU-Edge live proof used `small:int8` on CPU P-cores with `llama-server -ngl 0`.
- **Processing TTFA (`N=34`):** `p50 512.82 ms` / `p95 918.76 ms` (`< 600 / < 1000 ms`).
- **Perceived Audio Lag:** `p50 534.16 ms` / `p95 1417.41 ms` (`<= 950 / <= 1500 ms`).
- **Quality:** `34/34` complete utterances, `0` dropped continuation clauses, `0` hallucinations, `shed_events=0`, max playback queue `3.4 s`.
- **Live Q8_0 KV test:** real `llama-server` with `-fa on -ctk q8_0 -ctv q8_0 --threads 6`, 2 translations, `prompt_cache_hit=True`, `cache_n > 0`, `0` zombie.
- **Live CPU-Edge test:** CPU Whisper `small:int8` transcript `Good morning, everyone. Thanks for joining.` + CPU `llama-server` translation `Chào buổi sáng, mọi người ạ.`; measured GPU VRAM delta **`0.00 MB`** (`baseline 143.00 / peak 143.00 MB`), `0` zombie.

## 5. DoD Self-Checklist

- [x] `detect_p_core_count` is total and clamped to `[2, 16]` (Win32 probe + psutil fallback tests).
- [x] `detect_hardware_tier` returns `gpu_ac` / `gpu_battery` / `cpu_edge` for AC, battery, 4 GB VRAM, 0-GPU and `V2V_DEVICE_PREFERENCE=cpu` cases.
- [x] `PowerProfileWatcher`: immediate `AC→Battery`, `5.0 s` stable `Battery→AC`, flap reset, callback/query error isolation, async loop start/stop.
- [x] `llama-server` command carries `-fa on -ctk q8_0 -ctv q8_0 --threads <p_cores>`; `-ngl 0` and `flash_attn=off` variants verified.
- [x] `cpu_edge` hides CUDA devices from the child (`CUDA_VISIBLE_DEVICES=-1`) and the staged live probe shows a true `0.00 MB` GPU VRAM delta.
- [x] Lock-safe `switch_model()` reloads once, returns `False` when unchanged, clears tracker/rolling context; orchestrator partial-ASR toggle validated mid-session.
- [x] `build_production_runtime()` records `compute_tier`, `p_cores`, `llama_kv_cache_type`, `hot_swaps`; CPU-Edge wiring asserts `-ngl 0`, threads `6`, TTS threads `4`.
- [x] Charger-Free benchmark passes `12/12` strict gates on forced battery (`V2V_POWER_PROFILE=battery`) without unplugging.
- [x] Zero placeholders (`TODO`/`FIXME`/empty `pass`/mock metrics) and Strict Scope Lock verified; only allowed product files + 3 `.ai-ops` touchpoints changed.
- [x] Windows compatibility & cleanup: PowerShell 5.1-safe launcher, watcher callbacks cancelled before model unload, `0` zombie `llama-server`, ports released.

## 6. Notes / Risks for Gemini Neon

- Charger-Free policy honored: no physical unplug was required. The battery gate ran with `V2V_POWER_PROFILE=battery` while AC was connected (`battery=47%`), exactly as `ADR-009` permits.
- Live mid-session unplug (`AC→Battery` while `auto`) is covered deterministically end-to-end (`watcher → set_skip_partial_asr → switch_model → label/power_state`); a physical unplug was intentionally not scripted to avoid hardware-state flakiness.
- Benchmark `perceived p95 1417.41 ms` is close to the strict `1500 ms` battery ceiling (83 ms headroom); all other gates have comfortable margin. Report JSON is regenerated and committed in the working tree.
- Without hiding CUDA for `-ngl 0`, the CUDA build of `llama-server` reserves `156.53 MB` of context; `build_environment()` sets `CUDA_VISIBLE_DEVICES=-1` only for the `cpu_edge` child, which removes it and keeps GPU tiers untouched.

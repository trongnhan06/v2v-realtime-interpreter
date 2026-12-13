# Execution Report: P6-T01

- **Task ID:** P6-T01 | **Worker:** DeepSeek V4.1 Flash (OpenCode) | **Attempt:** 1 | **Status:** READY_FOR_REVIEW | **Timestamp:** 2026-12-13 16:21

## 1. Summary of Changes

- Tạo `benchmarks/verify_e2e_sla.py` chạy **E2E thật 100% tầng sản phẩm**: `build_production_runtime` + `create_app` (uvicorn in-process `127.0.0.1:8001`, `preload_models=True`) → VAD CPU Silero, ASR GPU `int8`, `llama-server.exe` `:8081`, TTS CPU Piper, REST `/api/*`, WS `/ws/audio-in` & `/ws/events`.
- Thay duy nhất `playback_factory` bằng `RecordingPlaybackSink` (ghi PCM TTS thật, phát hiện NaN/silence) — không chạm bất kỳ mã sản phẩm nào trong `backend/`.
- Giai đoạn A: **12 lượt `ultraFast`** đủ 6 chiều `VI↔EN↔ZH`; B: **3 chiều `balanced`** qua hot `PATCH`; C: **3 clip stress** không lời; D: **Glossary + Export** `.txt/.md/.srt`; E: **C# .NET 8.0 ↔ Python live round-trip** (`dotnet test` thật trong lúc Sidecar sống); F: teardown + zero-zombie.
- Đo TTFA từ `LatencyBreakdownDto` thật trên `/ws/events`; Peak VRAM bằng NVML thật (`VramPeakMonitor`, 50 ms/sample).
- Tạo `tests/test_e2e_sla.py` (16 pytest deterministic: helper + gate + toàn bộ invariant của report thật) và `web/V2VInterpreter.Tests/SidecarLiveRoundTripTests.cs` (4 xUnit live/offline-safe).
- Kết quả: **`sla_gates.all_passed = true`**, exit `0`, **0** zombie `llama-server.exe`.

## 2. Modified / Created Files

| File Path | Action | Purpose |
|---|---|---|
| `benchmarks/verify_e2e_sla.py` | Created | Script E2E thật + helper thuần + `RecordingPlaybackSink` + gate evaluator + C# subprocess runner |
| `benchmarks/e2e_sla_report.json` | Created | Báo cáo JSON UTF-8 của lượt chạy thật (12 + 3 + 3 lượt, VRAM, C#, cleanup) |
| `tests/test_e2e_sla.py` | Created | 16 pytest: framing PCM, percentile, 8 kịch bản gate, sink, report thật |
| `web/V2VInterpreter.Tests/SidecarLiveRoundTripTests.cs` | Created | 4 xUnit live C#↔Python (health/devices/processes/status, glossary, export, `/ws/events`) |
| `.ai-ops/reports/P6_T01_REPORT.md` | Created | Báo cáo này |
| `.ai-ops/PROGRESS_LOG.md` | Modified (append-only) | `[START]`, `[CHECKPOINT]`, `[SUBMIT]` |
| `.ai-ops/STATE.json` | Modified | Chỉ chuyển `"next_actor": "NEON"` |

## 3. Verification & Test Evidence (RAW TERMINAL OUTPUT)

### Command 1: `Set-Location D:\BTL\web; dotnet build D:\BTL\web\V2VInterpreter.sln --configuration Release -warnaserror --nologo`
- **Exit Code:** `0`
```text
  Determining projects to restore...
  All projects are up-to-date for restore.
  V2VInterpreter.Contracts -> D:\BTL\web\V2VInterpreter.Contracts\bin\Release\net8.0\V2VInterpreter.Contracts.dll
  V2VInterpreter.Web -> D:\BTL\web\V2VInterpreter.Web\bin\Release\net8.0\V2VInterpreter.Web.dll
  V2VInterpreter.Tests -> D:\BTL\web\V2VInterpreter.Tests\bin\Release\net8.0\V2VInterpreter.Tests.dll

Build succeeded.
    0 Warning(s)
    0 Error(s)

Time Elapsed 00:00:05.37
```

### Command 2: `D:\BTL\.venv\Scripts\python.exe D:\BTL\benchmarks\verify_e2e_sla.py --run-csharp-roundtrip`
- **Exit Code:** `0`
```text
16:17:36 INFO app.main: ASR model loaded
16:17:38 INFO app.main: TTS voices loaded and prewarmed
16:17:40 INFO app.main: llama-server started at http://127.0.0.1:8081
16:17:40 INFO app.orchestrator.pipeline_orchestrator: Session b1b086717312 started (browserTab)
16:17:51 INFO verify_e2e_sla: ultraFast vi->en vi_01: 675.1 ms (audio valid=True)
16:17:56 INFO verify_e2e_sla: ultraFast vi->en vi_02: 565.7 ms (audio valid=True)
16:18:01 INFO verify_e2e_sla: ultraFast vi->zh vi_01: 616.7 ms (audio valid=True)
16:18:06 INFO verify_e2e_sla: ultraFast vi->zh vi_02: 631.8 ms (audio valid=True)
16:18:11 INFO verify_e2e_sla: ultraFast en->vi en_01: 676.1 ms (audio valid=True)
16:18:16 INFO verify_e2e_sla: ultraFast en->vi en_02: 640.8 ms (audio valid=True)
16:18:21 INFO verify_e2e_sla: ultraFast en->zh en_01: 457.3 ms (audio valid=True)
16:18:25 INFO verify_e2e_sla: ultraFast en->zh en_02: 548.9 ms (audio valid=True)
16:18:30 INFO verify_e2e_sla: ultraFast zh->vi zh_01: 519.5 ms (audio valid=True)
16:18:36 INFO verify_e2e_sla: ultraFast zh->vi zh_02: 453.4 ms (audio valid=True)
16:18:41 INFO verify_e2e_sla: ultraFast zh->en zh_01: 569.0 ms (audio valid=True)
16:18:46 INFO verify_e2e_sla: ultraFast zh->en zh_02: 634.3 ms (audio valid=True)
16:18:54 INFO verify_e2e_sla: balanced en->vi en_05: 641.4 ms (audio valid=True)
16:19:03 INFO verify_e2e_sla: balanced vi->en vi_05: 707.3 ms (audio valid=True)
16:19:13 INFO verify_e2e_sla: balanced zh->en zh_05: 746.5 ms (audio valid=True)
16:19:20 INFO verify_e2e_sla: stress stress_01_silence: final events=0
16:19:30 INFO verify_e2e_sla: stress stress_02_hvac_hum: final events=0
16:19:40 INFO verify_e2e_sla: stress stress_03_keyboard_clicks: final events=0
16:19:46 INFO verify_e2e_sla: C# live round-trip passed=True (exit=0)
16:19:46 INFO app.orchestrator.pipeline_orchestrator: Session b1b086717312 stopped
16:19:46 INFO app.main: Sidecar shutdown complete
E2E SLA: ultraFast p50=592.83 ms / p95=675.56 ms | directions=6/6 | audio_valid_rate=1.0 | balanced_valid=True | hallucinations=0 | peak_vram=2740.05 MB | csharp=True | zombies=0 | all_passed=True
E2E_EXIT=0
```

### Command 3a: `D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests\test_e2e_sla.py -v --tb=short`
- **Exit Code:** `0`
```text
backend::test_slice_wav_pads_final_partial_frame_and_keeps_16_bit_samples PASSED [  6%]
backend::test_slice_wav_handles_exact_frames_empty_and_invalid_input PASSED [ 12%]
backend::test_silent_frames_are_digital_zero_and_reject_negative_count PASSED [ 18%]
backend::test_compute_percentiles_uses_linear_interpolation PASSED       [ 25%]
backend::test_compute_percentiles_rejects_empty_and_invalid_samples PASSED [ 31%]
backend::test_evaluate_sla_gates_passes_a_complete_report PASSED         [ 37%]
backend::test_evaluate_sla_gates_fails_when_p50_exceeds_850_ms PASSED    [ 43%]
backend::test_evaluate_sla_gates_fails_when_p95_exceeds_1000_ms PASSED   [ 50%]
backend::test_evaluate_sla_gates_fails_when_a_direction_is_missing PASSED [ 56%]
backend::test_evaluate_sla_gates_fails_when_audio_valid_rate_drops PASSED [ 62%]
backend::test_evaluate_sla_gates_fails_when_balanced_is_incomplete_or_invalid PASSED [ 68%]
backend::test_evaluate_sla_gates_fails_on_hallucinations_or_vram_overflow PASSED [ 75%]
backend::test_evaluate_sla_gates_fails_on_bad_export_csharp_or_zombie PASSED [ 81%]
backend::test_recording_playback_sink_records_chunks_and_flags_silence_and_nan PASSED [ 87%]
backend::test_live_report_proves_every_sla_gate PASSED                   [ 93%]
backend::test_live_report_has_full_direction_matrix_and_evidence PASSED  [100%]
============================= 16 passed in 0.40s ==============================
```

### Command 3b: `D:\BTL\.venv\Scripts\ruff.exe check --config D:\BTL\backend\pyproject.toml D:\BTL\benchmarks\verify_e2e_sla.py D:\BTL\tests\test_e2e_sla.py`
- **Exit Code:** `0`
```text
All checks passed!
```

### Command 3c: `Set-Location D:\BTL\web; dotnet test D:\BTL\web\V2VInterpreter.sln --configuration Release --no-build --verbosity minimal --nologo`
- **Exit Code:** `0`
```text
Passed!  - Failed:     0, Passed:   138, Skipped:     0, Total:   138, Duration: 166 ms - V2VInterpreter.Tests.dll (net8.0)
```

### Command 4: `@(Get-Process -Name "llama-server" -ErrorAction SilentlyContinue).Count; git -C D:\BTL status -s`
- **Exit Code:** `0`
```text
0
 M .ai-ops/PROGRESS_LOG.md
 M .ai-ops/RESUME_CONTEXT.md
 M .ai-ops/STATE.json
 M .ai-ops/TASK_BOARD.md
?? .ai-ops/tasks/P6_T01.md
?? benchmarks/e2e_sla_report.json
?? benchmarks/verify_e2e_sla.py
?? tests/test_e2e_sla.py
?? web/V2VInterpreter.Tests/SidecarLiveRoundTripTests.cs
```

> `RESUME_CONTEXT.md`, `TASK_BOARD.md`, `tasks/P6_T01.md` và phần cũ của `STATE.json` là thay đổi **có sẵn của Gemini Neon** khi giao task (chưa commit), không do DeepSeek tạo.

## 4. Hardware & Latency Metrics

- **GPU:** `NVIDIA GeForce RTX 3050 6GB Laptop GPU` (6144 MiB, driver `610.78`).
- **Peak VRAM (NVML, toàn bộ Sidecar + ASR + MT + TTS):** `2740.05 MB` / `6144 MiB` — **dưới trần `4800 MB`**, delta `2597.05 MB`; VRAM sau teardown `233.53 MB`.
- **CPU (psutil trong lúc E2E):** avg `20.37%` / peak `100%` (xung một mẫu khi ASR/TTS burst).
- **ultraFast TTFA (`N=12`, 6 chiều):** p50 **`592.83 ms`** (< 850), p95 **`675.56 ms`** (< 1000), min `453.36`, max `676.13`, `audio_valid_rate = 1.0`.
- **balanced (`N=3`):** p50 `707.29 ms`, p95 `742.58 ms`; cả 3 lượt audio hợp lệ.
- **Stress:** 3/3 clip không lời (`silence`, `hvac_hum`, `keyboard_clicks`) → **0** `finalAsr`/`finalMt` (0 ảo giác).
- **TTFA =** `commit_timestamp` của VAD final → lúc chunk PCM TTS đầu tiên sẵn sàng (lấy từ `LatencyBreakdownDto.totalTtfaMs` phát trên `ttsStatus`).

| Direction | Clip | ASR ms | MT TTFT ms | TTS TTFA ms | Total TTFA ms | Audio |
|---|---|---|---|---|---|---|
| vi->en | vi_01 | 394.85 | 33.24 | 77.43 | 675.09 | OK |
| vi->en | vi_02 | 384.00 | 40.77 | 81.92 | 565.72 | OK |
| vi->zh | vi_01 | 380.58 | 56.94 | 123.79 | 616.66 | OK |
| vi->zh | vi_02 | 390.60 | 45.64 | 147.79 | 631.81 | OK |
| en->vi | en_01 | 552.53 | 41.62 | 32.01 | 676.13 | OK |
| en->vi | en_02 | 393.82 | 30.93 | 113.97 | 640.80 | OK |
| en->zh | en_01 | 345.63 | 35.95 | 42.76 | 457.28 | OK |
| en->zh | en_02 | 373.16 | 27.11 | 97.31 | 548.86 | OK |
| zh->vi | zh_01 | 370.09 | 32.07 | 50.45 | 519.51 | OK |
| zh->vi | zh_02 | 344.13 | 34.29 | 22.17 | 453.36 | OK |
| zh->en | zh_01 | 376.95 | 38.96 | 38.18 | 569.00 | OK |
| zh->en | zh_02 | 556.07 | 31.63 | 23.05 | 634.32 | OK |

- **Exports:** `.txt` `2810 B`, `.md` `3010 B`, `.srt` `2926 B`, HTTP `200`, UTF-8, `.srt` có `-->`.
- **Glossary:** `PUT` + `GET` `Kubernetes=>Kubernetes`, `latency=>độ trễ` khớp 100%.
- **C# live round-trip:** `dotnet test --filter SidecarLiveRoundTripTests` với `V2V_LIVE_SIDECAR_URL` → **PASS** (exit `0`, `5512.99 ms`).

## 5. DoD Self-Checklist

- [x] `verify_e2e_sla.py --run-csharp-roundtrip` exit `0`, `e2e_sla_report.json` có `sla_gates.all_passed = true`.
- [x] `ultraFast` đủ 6 chiều (`12` lượt): p50 `592.83 ms` < `850`, p95 `675.56 ms` < `1000`, `audio_valid_rate == 1.0`.
- [x] `balanced` đủ 3 chiều qua hot `PATCH /api/session/config`, tất cả audio hợp lệ.
- [x] 3/3 stress clip không lời: `0` ảo giác.
- [x] Peak VRAM `2740.05 MB` ≤ `4800.0 MB` (NVML thật).
- [x] Live C#↔Python round-trip 100% PASS; offline `dotnet test` `138/138` PASS.
- [x] `pytest tests/test_e2e_sla.py` `16/16` PASS; `ruff` 0 lỗi.
- [x] `0` zombie `llama-server.exe`; `0 Warning(s) / 0 Error(s)` khi build `-warnaserror`.
- [x] Zero placeholder (`TODO`/`FIXME`/`pass` rỗng/mock) & Strict Scope Lock verified (chỉ 4 file sản phẩm mới + 3 touchpoint `.ai-ops/`).

## 6. Notes / Risks for Gemini Neon

1. **Nhịp replay WAV:** lần chạy đầu dùng `6 ms/khung` theo gợi ý Work Order → ASR partial queue bị nghẽn (p50 `1901.9 ms`) vì VAD sinh partial nhanh gấp ~5× realtime. Lần chạy đạt SLA dùng **`32 ms/khung` đúng cadence `AudioWorklet`** của sản phẩm. Đây là **artifact của benchmark replay**, không phải lỗi sản phẩm; `backend/` không bị sửa.
2. **Vị trí `LatencyBreakdownDto`:** trong mã sản phẩm hiện tại, `finalMt` **không mang latency**; latency được phát trên event `ttsStatus` đầu tiên của utterance (`_tts_loop`). Script đo từ `ttsStatus` (đúng số liệu thật), khác mô tả Work Order.
3. **Tên method `RecordingPlaybackSink`:** Work Order ghi `enqueue_pcm`/`queue_depth_seconds`/`current_speed_multiplier`, nhưng `PipelineOrchestrator` thực tế gọi `enqueue`/`queued_seconds`/`recommended_tts_speed`/`set_adaptive_speed`/`set_playback_state_callback`. Sink cài đúng interface thật đang được gọi.
4. **Stress clip ID:** manifest có `stress_03_keyboard_clicks` (không phải `..._typing`); dùng đúng ID thật.
5. **Auto-ducking:** benchmark chạy `autoDuckingEnabled=false` (không có app họp nào để duck); `AutoDuckingController` thật vẫn được khởi tạo/stop qua factory mặc định. Không ảnh hưởng SLA TTFA.
6. **Harness HTTP:** đặt `uvicorn timeout_keep_alive=30` và retry `httpx.TransportError` để tránh stale keep-alive socket giữa các lượt ~6 s (lỗi `ReadError` quan sát ở lần chạy thử, không phải lỗi sản phẩm).
7. **Không có thay đổi mã sản phẩm** (`backend/`, `web/V2VInterpreter.Web/`) → không cần diff tích hợp trong báo cáo này.

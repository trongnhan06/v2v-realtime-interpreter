# Execution Report: P6-T02

- **Task ID:** P6-T02 | **Worker:** DeepSeek V4.1 Flash (OpenCode) | **Attempt:** 1 | **Status:** READY_FOR_REVIEW | **Timestamp:** 2026-12-13 17:00

## 1. Summary of Changes

- Hardening `LiveSubtitleFeedController.cs`: mọi event mang `LatencyBreakdownDto` (đặc biệt `TtsStatus` đầu tiên của utterance) giờ gắn vào `SubtitleUtteranceItem.Latency`, cập nhật `LatestLatency`, và ghi `MedianTtfaMs` **tối đa 1 lần/UtteranceId** (bộ dedupe trần `256`, reset trong `Clear()`); không tạo card rỗng khi chưa có item.
- Thêm 3 xUnit tests cho `TtsStatus` latency/dedupe/orphan + `Live_RepeatedCircuitConnectAndDispose_ZeroLeaks` (10 circuit thật trên `/ws/events`), nâng bộ C# lên **142/142 PASS**.
- Tạo `benchmarks/soak_and_fault_test.py` chạy soak mật độ cao thật trên 100% tầng sản phẩm (4 engine thật, chỉ thay speaker bằng `RecordingPlaybackSink`, replay đúng `32 ms`/khung) với 5 fault-injection sống.
- Lượt chạy thật: **36 lượt thoại** đủ 6 chiều, **45 mẫu time-series**, **39 hot PATCH**, **8 lượt balanced**, **9 stress clip (0 ảo giác)**, **3 barge-in (3/3 phục hồi)**, **5/5 fault PASS**, **0 zombie**.
- Tạo `tests/test_soak_and_faults.py` (16 pytest: drift/gate + toàn bộ invariant của report thật).
- **Không sửa bất kỳ mã backend sản phẩm nào** — fault-injection không phát hiện lỗi chức năng/rò rỉ cần vá.

## 2. Modified / Created Files

| File Path | Action | Purpose |
|---|---|---|
| `web/V2VInterpreter.Web/Services/LiveSubtitleFeedController.cs` | Modified | Gắn latency từ `TtsStatus`, dedupe TTFA theo `UtteranceId` (trần 256) |
| `web/V2VInterpreter.Tests/SubtitleAndGlossaryTests.cs` | Modified | +3 tests `TtsStatus` latency, chống đếm đúp, orphan không tạo card |
| `web/V2VInterpreter.Tests/SidecarLiveRoundTripTests.cs` | Modified | +`Live_RepeatedCircuitConnectAndDispose_ZeroLeaks` (10 circuit live) |
| `benchmarks/soak_and_fault_test.py` | Created | Soak thật + 5 fault-injection + gate evaluator + drift helper |
| `benchmarks/soak_report.json` | Created | Báo cáo JSON thật của lượt soak & fault-injection |
| `tests/test_soak_and_faults.py` | Created | 16 pytest deterministic + xác thực report thật |
| `.ai-ops/reports/P6_T02_REPORT.md` | Created | Báo cáo này |
| `.ai-ops/PROGRESS_LOG.md` | Modified (append-only) | `[START]`, `[CHECKPOINT]`, `[SUBMIT]` |
| `.ai-ops/STATE.json` | Modified | Chỉ chuyển `"next_actor": "NEON"` |

## 3. Verification & Test Evidence (RAW TERMINAL OUTPUT)

### Command 1a: `dotnet build D:\BTL\web\V2VInterpreter.sln --configuration Release -warnaserror --nologo`
- **Exit Code:** `0`
```text
  V2VInterpreter.Contracts -> D:\BTL\web\V2VInterpreter.Contracts\bin\Release\net8.0\V2VInterpreter.Contracts.dll
  V2VInterpreter.Web -> D:\BTL\web\V2VInterpreter.Web\bin\Release\net8.0\V2VInterpreter.Web.dll
  V2VInterpreter.Tests -> D:\BTL\web\V2VInterpreter.Tests\bin\Release\net8.0\V2VInterpreter.Tests.dll

Build succeeded.
    0 Warning(s)
    0 Error(s)
```

### Command 1b: `dotnet test D:\BTL\web\V2VInterpreter.sln --configuration Release --no-build --verbosity minimal`
- **Exit Code:** `0`
```text
Passed!  - Failed:     0, Passed:   142, Skipped:     0, Total:   142, Duration: 126 ms - V2VInterpreter.Tests.dll (net8.0)
```

### Command 2: `D:\BTL\.venv\Scripts\python.exe D:\BTL\benchmarks\soak_and_fault_test.py --duration-minutes 4.0 --min-utterances 36`
- **Exit Code:** `0`
```text
16:54:26 WARNING app.pipeline.mt_server: llama-server unhealthy; restarting (1/2)
16:54:27 INFO httpx: HTTP Request: GET http://127.0.0.1:8081/health "HTTP/1.1 200 OK"
16:54:28 INFO soak_and_fault_test: fault llama_crash_recovery passed=True
16:54:30 INFO soak_and_fault_test: fault ws_churn_resilience passed=True
16:54:32 INFO soak_and_fault_test: fault volume_restore_verified passed=True
16:54:34 INFO soak_and_fault_test: fault csharp_circuit_cleanup passed=True
16:54:34 INFO app.orchestrator.pipeline_orchestrator: Session 4840f171dae5 stopped
16:54:34 INFO app.main: Sidecar shutdown complete
SOAK: utterances=36 | directions=6/6 | hot_switches=39 | ttfa p50=583.9 ms / p95=611.1 ms | peak_vram=2740.05 MB | drift vram=4.0 MB rss=204.98 MB threads=-5.0 | stress=9 clips/0 halluc | faults=5/5 | zombies=0 | all_passed=True
SOAK_EXIT=0
```
> Trong F2 (20 kết nối `/ws/events` bị hủy đột ngột), Starlette ghi vài stack `WebSocketDisconnect`/`ClientDisconnected` ra log ASGI; handler vẫn chạy `finally` unsubscribe, telemetry chính tiếp tục (`events 1955 -> 1960`, session `running`) và không rò rỉ. Chi tiết ở mục 6.

### Command 3a: `D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests\test_soak_and_faults.py D:\BTL\tests\test_e2e_sla.py -v --tb=short`
- **Exit Code:** `0`
```text
platform win32 -- Python 3.12.10, pytest-9.2.0 -- D:\BTL\.venv\Scripts\python.exe
collected 32 items

backend::test_compute_drift_reports_start_end_and_delta PASSED           [  3%]
backend::test_compute_drift_rejects_empty_and_non_finite_series PASSED   [  6%]
backend::test_evaluate_soak_gates_passes_a_clean_report PASSED           [  9%]
backend::test_evaluate_soak_gates_fails_on_utterances_or_audio_validity PASSED [ 12%]
backend::test_evaluate_soak_gates_fails_on_ttfa_regression PASSED        [ 15%]
backend::test_evaluate_soak_gates_fails_when_peak_vram_exceeds_budget PASSED [ 18%]
backend::test_evaluate_soak_gates_fails_on_vram_drift PASSED             [ 21%]
backend::test_evaluate_soak_gates_fails_on_rss_drift PASSED              [ 25%]
backend::test_evaluate_soak_gates_fails_on_thread_drift PASSED           [ 28%]
backend::test_evaluate_soak_gates_fails_on_stress_hallucinations_or_missing_clips PASSED [ 31%]
backend::test_evaluate_soak_gates_fails_when_any_fault_injection_failed PASSED [ 34%]
backend::test_evaluate_soak_gates_fails_on_zombie_processes PASSED       [ 37%]
backend::test_live_report_proves_every_soak_gate PASSED                  [ 40%]
backend::test_live_report_has_dense_soak_coverage PASSED                 [ 43%]
backend::test_live_report_proves_all_five_fault_injections PASSED        [ 46%]
backend::test_live_report_has_zero_leaks_and_clean_teardown PASSED       [ 50%]
backend::test_slice_wav_pads_final_partial_frame_and_keeps_16_bit_samples PASSED [ 53%]
backend::test_slice_wav_handles_exact_frames_empty_and_invalid_input PASSED [ 56%]
backend::test_silent_frames_are_digital_zero_and_reject_negative_count PASSED [ 59%]
backend::test_compute_percentiles_uses_linear_interpolation PASSED       [ 62%]
backend::test_compute_percentiles_rejects_empty_and_invalid_samples PASSED [ 65%]
backend::test_evaluate_sla_gates_passes_a_complete_report PASSED         [ 68%]
backend::test_evaluate_sla_gates_fails_when_p50_exceeds_850_ms PASSED    [ 71%]
backend::test_evaluate_sla_gates_fails_when_p95_exceeds_1000_ms PASSED   [ 75%]
backend::test_evaluate_sla_gates_fails_when_a_direction_is_missing PASSED [ 78%]
backend::test_evaluate_sla_gates_fails_when_audio_valid_rate_drops PASSED [ 81%]
backend::test_evaluate_sla_gates_fails_when_balanced_is_incomplete_or_invalid PASSED [ 84%]
backend::test_evaluate_sla_gates_fails_on_hallucinations_or_vram_overflow PASSED [ 87%]
backend::test_evaluate_sla_gates_fails_on_bad_export_csharp_or_zombie PASSED [ 90%]
backend::test_recording_playback_sink_records_chunks_and_flags_silence_and_nan PASSED [ 93%]
backend::test_live_report_proves_every_sla_gate PASSED                   [ 96%]
backend::test_live_report_has_full_direction_matrix_and_evidence PASSED  [100%]
============================= 32 passed in 0.39s ==============================
```

### Command 3b: `D:\BTL\.venv\Scripts\ruff.exe check --config D:\BTL\backend\pyproject.toml D:\BTL\benchmarks\soak_and_fault_test.py D:\BTL\tests\test_soak_and_faults.py`
- **Exit Code:** `0`
```text
All checks passed!
```

### Command 3c: `@(Get-Process -Name "llama-server" -ErrorAction SilentlyContinue).Count; git -C D:\BTL status -s`
- **Exit Code:** `0`
```text
0
 M .ai-ops/PROGRESS_LOG.md
 M .ai-ops/RESUME_CONTEXT.md
 M .ai-ops/STATE.json
 M .ai-ops/TASK_BOARD.md
 M web/V2VInterpreter.Tests/SidecarLiveRoundTripTests.cs
 M web/V2VInterpreter.Tests/SubtitleAndGlossaryTests.cs
 M web/V2VInterpreter.Web/Services/LiveSubtitleFeedController.cs
?? .ai-ops/tasks/P6_T02.md
?? benchmarks/soak_and_fault_test.py
?? benchmarks/soak_report.json
?? tests/test_soak_and_faults.py
```
> `.ai-ops/RESUME_CONTEXT.md`, `TASK_BOARD.md`, `tasks/P6_T02.md` và phần cũ của `STATE.json` là thay đổi **có sẵn của Gemini Neon** khi giao task (chưa commit).

## 4. Hardware & Latency Metrics

- **GPU:** `NVIDIA GeForce RTX 3050 6GB Laptop GPU`; Peak VRAM **`2740.05 MB`** / `4800 MB` (delta `2597.05`), VRAM sau teardown `233.53 MB`.
- **TTFA `ultraFast` (`N=28`):** p50 **`583.9 ms`** (< 850), p95 **`611.1 ms`** (< 1000), min `533.62`, max `625.25`; `audio_valid_rate = 1.0` (36/36 lượt).
- **Soak:** 36 lượt thoại + 9 stress + 3 barge-in, **45 mẫu** time-series, 39 hot `PATCH`, 8 lượt `balanced`; vòng soak `337.97 s`, kết thúc đo `354.1 s`.
- **Drift:** VRAM `4.0 MB` (≤150), RSS `204.98 MB` (≤250), Threads `-5` (≤4); warm `2608.05 MB / 1149.4 MB / 74 threads` → end `2610.05 MB / 1373.46 MB / 72 threads`.
- **CPU:** avg `18.26%` / peak `100%` (một mẫu burst ASR/TTS).

| Direction | UltraFast turns | Mean TTFA ms | Min | Max |
|---|---|---|---|---|
| vi->en | 7 | 595.41 | 582.02 | 625.25 |
| vi->zh | 4 | 574.62 | 552.38 | 599.72 |
| en->vi | 7 | 594.88 | 582.04 | 613.21 |
| en->zh | 2 | 554.88 | 548.05 | 561.72 |
| zh->vi | 6 | 573.88 | 555.79 | 598.50 |
| zh->en | 2 | 547.64 | 533.62 | 561.66 |

| Fault Injection | Kết quả | Bằng chứng |
|---|---|---|
| `llama_crash_recovery` | PASS | kill PID `25768` → auto-restart PID `16236` (`restart_count=1`, `recovery_ms=10346.75`), lượt kế tiếp dịch non-empty + audio hợp lệ |
| `ws_churn_resilience` | PASS | 20 kết nối `/ws/events` abort đột ngột + 10 frame audio sai; events `1955 -> 1960`, session `running` |
| `barge_in_recovery` | PASS | 3/3 `POST /api/session/cancel` = `200`, cả 3 lượt kế tiếp audio hợp lệ |
| `volume_restore_verified` | PASS | pycaw thật: `1.0 → 0.25 → 1.0` qua `stop()` và `__exit__` (sai số `0.0`) |
| `csharp_circuit_cleanup` | PASS | `dotnet test --filter Live_RepeatedCircuitConnectAndDispose_ZeroLeaks` exit `0` (1/1 PASS, 10 circuits) |

## 5. DoD Self-Checklist

- [x] `LiveSubtitleFeedController` gắn `Latency` từ `TtsStatus`, dedupe `UtteranceId` (trần 256), `Clear()` reset dedupe; `dotnet build -warnaserror` 0 warn/0 err; `dotnet test` **142/142 PASS**.
- [x] Soak `--duration-minutes 4.0 --min-utterances 36` exit `0`; `soak_report.json` có `soak_gates.all_passed = true`.
- [x] `36` lượt thoại ≥ 36; đủ 6 chiều; `audio_valid_rate = 1.0`; 9 stress clip/0 ảo giác; 3/3 barge-in.
- [x] TTFA `ultraFast` p50 `583.9` < 850 ms, p95 `611.1` < 1000 ms.
- [x] Peak VRAM `2740.05 MB` ≤ 4800; drift VRAM `4.0 MB` ≤ 150; RSS `204.98 MB` ≤ 250; Threads `-5` ≤ 4.
- [x] 5/5 fault-injection PASS (kill/restart PID thật, 20 WS churn + 10 bad frames, barge-in, volume restore thật, 10 C# circuits).
- [x] `0` zombie `llama-server.exe`; `pytest` 32/32; `ruff` 0 lỗi.
- [x] Zero placeholder & Strict Scope Lock (chỉ 3 file C# + 2 file benchmark/test mới + 3 touchpoint `.ai-ops/`; không chạm `backend/`).

## 6. Notes / Risks for Gemini Neon

1. **ASGI ERROR log trong F2 là noise của churn cố ý:** khi 20 client `/ws/events` bị hủy đột ngột ngay lúc gửi telemetry, `starlette` ném `WebSocketDisconnect`/`ClientDisconnected` và uvicorn in stack. Handler `stream_events` vẫn chạy `finally` (`unsubscribe_events`), telemetry chính tiếp tục (`1955 -> 1960`), session vẫn `running`, Memory/Thread drift không tăng. Không có rò rỉ chức năng. `backend/app/api/websockets.py` **không nằm trong Allowed Files** nên không vá; nếu muốn triệt noise, cần Work Order riêng.
2. **F4 spawn base interpreter:** `.venv\python.exe` trên Windows là redirector (tiến trình audio thuộc PID khác). Probe dùng `sys.base_prefix\python.exe` + `PYTHONPATH` trỏ `site-packages` của venv để `Popen.pid == session PID`, rồi duck/restore thật bằng `pycaw`.
3. **RSS drift `204.98 MB`** sát ngưỡng `250 MB` nhưng đã **plateau** (~1370 MB từ lượt 23 đến hết soak, sau đó giảm nhẹ); là allocator/cache warm-up, không phải leak tuyến tính.
4. **Duration thực tế ~5.9 phút** (loop `337.97 s` + 5 fault) do yêu cầu “đồng thời elapsed ≥ 240 s **và** ≥ 36 lượt **và** ≥ 9 stress”; script vẫn hỗ trợ `--duration-minutes 30` cho soak đầy đủ.
5. **Không sửa backend sản phẩm:** `mt_server.ensure_running` tự restart đúng sau kill (restart_count 1/2, ~10.3 s gồm health 60 s budget), `mt_client` bắt `ConnectError` và retry thành công — không phát hiện khe hở cần vá.

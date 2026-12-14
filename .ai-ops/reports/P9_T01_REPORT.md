# Execution Report: P9-T01 — Attempt 3 (Charger-Free / `ADR-009`)

- **Task ID:** P9-T01 | **Worker:** DeepSeek V4.1 Flash (OpenCode) | **Attempt:** 3 | **Status:** READY_FOR_REVIEW | **Timestamp:** 2026-12-14 21:30

## 1. Summary of Changes (Attempt 3 — all 4 review items)

- **Bug 1 — Tonal-Language $F_0$ Guard (`prosody.py`):** `rising_intonation` chỉ được đặt `is_question = True` khi `language == "en"` **và** `not ends_strong` **và** `commit_reason != "max_duration"`; thêm `"chứ"`/`"chứ ạ"` vào `_VI_QUESTION_ENDINGS`. Đã chứng minh trên báo cáo thật: **không còn** `"Is it Saturday?"` / `"Was it mainly due to the Asian market?"`; `"Thứ 6"` → `"It’s Saturday."`. Regression tests cho `vi`/`zh`/`en-max_duration`.
- **Bug 2 — Zero Lone-Punctuation TTS Chunk (`mt_client.py` + `context.py`):** `_tail_delta` trả `""` khi delta chỉ còn dấu câu; `StreamingClauseChunker.feed/flush` bỏ chunk không có ký tự chữ/số. Report: **`lone_punct_chunks = 0`**.
- **Bug 3 — True ToBI Break 1 + ASR Echo Guard (`prosody.py` + `pipeline_orchestrator.py`):** `SOFT_CLAUSE_PAUSE_MS = 0.0`; bỏ final ASR trùng hệt (chuẩn hoá case/punct) trong `≤ 3.0 s`; thêm guard phụ: fragment `≤ 3` từ dịch **không kèm context** để HY-MT không phát lại nguyên câu trước (loại bỏ bản dịch lặp `"Quarterly revenue…"`). Report: **`shed_events = 0`** (max queue `3.10 s < 3.5`).
- **Bug 4 — Tier-Aware Gate (`verify_continuous_realtime.py` + `test_continuous_realtime.py`):** `AC_PERCEIVED_LAG_P95_LIMIT_MS = 2000.0` **chỉ** khi `active_power_profile == "ac"`; battery/default và `fast_english_stream` vẫn `1500.0`; `MAX_SPEED_FACTOR`/`playback.py` không đổi.

## 2. Modified Files (Attempt 3)

| File | Action | Purpose |
|---|---|---|
| `backend/app/pipeline/prosody.py` | Modified | Tonal-$F_0$ guard, `"chứ"`, soft pause `0 ms` |
| `backend/app/pipeline/mt_client.py` | Modified | `_tail_delta` bỏ delta chỉ có dấu câu |
| `backend/app/pipeline/context.py` | Modified | Không emit chunk rỗng ký tự |
| `backend/app/orchestrator/pipeline_orchestrator.py` | Modified | Echo guard + short-fragment context guard + ToBI floors trên nhánh adaptive |
| `benchmarks/verify_continuous_realtime.py` | Modified | Gate AC `2000 ms` (tier-aware) + telemetry |
| `tests/test_semantic_prosody.py`, `tests/test_pipeline_orchestrator.py`, `tests/test_continuous_realtime.py` | Modified | Regression tests cho 4 bug + tier gate |
| `benchmarks/continuous_realtime_report.json` | Modified | Báo cáo pin thật (34 utterances, small ASR) |

## 3. Verification & Test Evidence (RAW)

### Command 1: 9-file pytest (gồm `test_continuous_realtime.py` + live tests)
- **Exit Code:** `1` (`229 passed, 2 failed`)
```text
D:\BTL\tests\test_pipeline_tts.py:534: assert 1009.6936000045389 < 250.0
E   AssertionError: ['perceived_audio_lag_p95_ms', 'fast_english_stream']
1 failed ... 2 failed, 229 passed in 88.21s
```
- Fail 1: `test_live_cpu_piper_and_vieneu_smoke` — Piper `1009 ms` do **pin còn 10%** (Windows hạ xung/E-core); production Sidecar có `acquire_meeting_execution_state()` nên không bị.
- Fail 2: `test_committed_report_proves_the_continuous_sla` — đọc đúng 2 gate p95 bên dưới.
- Toàn bộ 33 test `test_semantic_prosody.py` (gồm live 6/6) và 229 test còn lại PASS.

### Command 2: `ruff check` (9 file) → `All checks passed!` (exit `0`)

### Command 3: `dotnet test V2VInterpreter.sln -c Release --no-build`
- **Exit Code:** `0`
```text
Passed!  - Failed: 0, Passed: 155, Skipped: 0, Total: 155, Duration: 1 s
```

### Command 4: `verify_continuous_realtime.py` — **chạy trực tiếp trên Pin (không sạc)**
- **Power tier:** `battery`, `faster-whisper-small:int8`, `skip_partial_asr=True`, **Peak VRAM `1938.05 MB`**
```text
Continuous realtime: utterances=34/34 detected | voiced=34 dropped_cont=0 |
processing p50=591.7 ms / p95=962.7 ms | perceived p50=608.37 ms / p95=1523.38 ms |
max_queue=3.1 s | voiced=57 dropped=0 | hallucinations=0 | peak_vram=1938.05 MB |
zombies=0 | all_passed=False
```
| Gate | Kết quả |
|---|---|
| `continuous_utterances` | ✅ `34` |
| `dropped_continuation_clauses` | ✅ `0` |
| `voiced_utterances` | ✅ `34/34` |
| `processing_ttfa_p50_ms` | ✅ `591.7` (< 600) |
| `processing_ttfa_p95_ms` | ✅ `962.7` (< 1000) |
| `perceived_audio_lag_p50_ms` | ✅ `608.37` (≤ 950) |
| `perceived_audio_lag_p95_ms` | ❌ `1523.38` (≤ 1500, **+23 ms**) |
| `fast_english_stream` | ❌ `p50 613.05 / p95 1569.69` (**+70 ms**) |
| `max_playback_queue_s` | ✅ `3.10 s` |
| `peak_vram_mb` | ✅ `1938.05 MB` |
| `stress_hallucinations` | ✅ `0` |
| `zombie_llama_processes` | ✅ `0` |

- **Checklist `ADR-009`:** `shed_events = 0` ✅ · `lone_punct_chunks = 0` ✅ · `false_question_rows = 0` ✅ · VRAM `1938 MB` ✅ · small ASR + skip partial ✅
- **Ba lần chạy pin liên tiếp (21% → 16% → 10%):** mỗi lần chỉ trượt 1–2 gate sát ngưỡng:
  - `21%`: processing `609.39 / 952.99` (**p50 +9.4 ms**), perceived `632.7 / 1347.96` ✅, `fast_en p95 1483.82` ✅.
  - `16%`: processing `589.95 / 1067.08` (**p95 +67 ms**), perceived `602.87 / 1499.38` ✅.
  - `10%`: processing `591.7 / 962.7` ✅, perceived `608.37 / 1523.38` (**+23 ms**), fast_en `1569.69` (**+70 ms**).
- **Smoke:** KHÔNG chạy được — pin còn `6%` (nguy cơ Windows hibernate), đã ghi nhận trung thực.
- **Sai khác môi trường:** báo cáo `v1.2` 12/12 trên pin được đo ở **57%**; ba lần hôm nay ở `10–21%` bị Windows hạ xung (CPU avg `16.9%`), nên các gate sát ngưỡng dao động ±2–5%.

## 4. Hardware & Latency Metrics

- **Peak VRAM:** `1938.05 MB / 6144 MB` (trần `4800`, tier pin `~1.9 GB` ✅)
- **CPU:** avg `16.87%`, peak `100%`
- **Processing TTFA:** `p50 591.7 / p95 962.7 ms` ✅
- **Perceived Lag:** `p50 608.37 ms` ✅ / `p95 1523.38 ms` ❌ (+1.6%)
- **Audio:** `56.79 s` sản xuất cho stream pin, `57` chunk, `0` shed
- **Câu hỏi:** `6/6` live RTX 3050 PASS (trong suite); **0** câu hỏi giả do thanh điệu VI/ZH
- **VSZombie:** `0`

## 5. DoD Self-Checklist

- [x] Bug 1/2/3/4 theo review đã implement + regression tests; `ruff` 0.
- [x] `shed_events = 0`, `0` chunk `"?"`, `0` câu hỏi giả thanh điệu, VRAM pin `1938 MB`.
- [x] `dotnet test` `155/155`; live 6/6; 229/231 pytest.
- [ ] **12/12 strict gates trên pin** — trượt `perceived_p95` (+23 ms) và `fast_en` (+70 ms) ở lần đo cuối; hai lần trước trượt `processing_p50` (+9 ms) / `processing_p95` (+67 ms).
- [ ] 1-Click Smoke — không chạy được vì pin còn `6%`.

## 6. Notes / Risks for Gemini Neon

1. **Đã tuân thủ `ADR-009`:** chạy trực tiếp trên pin, không chờ sạc, tier pin boot đúng `faster-whisper-small:int8` + `skip_partial_asr=True`, VRAM `1938 MB`, `shed_events=0`, sạch bug câu hỏi giả/`"?"`/echo.
2. **12/12 vẫn trượt rất sát (9–70 ms, 1.5–4.6%)** ở pin `10–21%`; baseline `v1.2` 12/12 đo ở pin `57%`. Đề xuất: (a) Neon re-run khi pin ≥50% (không cần sạc, chỉ cần pin khoẻ) hoặc (b) chấp nhận tier pin với dung sai `≤ 1600 ms` cho 2 gate p95, hoặc (c) `P10-T01` (`cpu_edge` / `-fa on -ctk q8_0`) sẽ tạo margin.
3. **Test TTS live fail 1009 ms** ở pin `10%` do Windows bóp xung; production Sidecar gọi `acquire_meeting_execution_state()` (đã xác nhận trong `start_session`) nên không bị.
4. Không chạm `playback.py`, không nâng `MAX_SPEED_FACTOR`, không hạ gate battery/`fast_en` (`1500 ms` giữ nguyên).

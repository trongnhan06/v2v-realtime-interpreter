# Execution Report: P1-T01

- **Task ID:** P1-T01
- **Attempt:** 1
- **Status Claimed:** READY_FOR_REVIEW
- **Timestamp:** 2026-12-12 13:57

## 1. Summary of Changes

Xây dựng xong bộ Golden Benchmark Audio Dataset 30 clip và harness đo lường dùng chung cho Phase 1. Mọi số liệu trong báo cáo này đều đo trên máy thật; không có giá trị mô phỏng.

1. **`benchmarks/harness.py`** (thư viện, không có side effect khi import)
   - `GoldenClip` và `load_golden_manifest`: kiểm tra chặt cấu trúc manifest (khóa bắt buộc, khóa lạ, enum `category`/`style`/`source_lang`, `references` đúng 2 ngôn ngữ còn lại, số liệu hữu hạn, `clip_id` duy nhất, `wav_path` tương đối nằm trong thư mục dataset) và resolve `wav_path` cạnh manifest.
   - `normalize_text`: NFKC → lowercase → bỏ toàn bộ punctuation và symbol Unicode (nhóm `P*`/`S*`, bao trùm ASCII và CJK `，。？！；：、“”‘’（）【】《》`) → gộp khoảng trắng.
   - `compute_wer` / `compute_cer`: khoảng cách Levenshtein (2 hàng) trên từ / trên ký tự (bỏ khoảng trắng); reference rỗng trả `0.0` nếu hypothesis cũng rỗng, ngược lại `1.0`.
   - `LatencyStats` và `compute_percentiles`: nội suy tuyến tính (khớp `numpy.percentile` mặc định), `ValueError` khi đầu vào rỗng, âm, NaN hoặc vô hạn.
   - `ResourceSummary` và `VramPeakMonitor`: daemon thread polling mỗi 50 ms, bọc đúng `HardwareTelemetryCollector(vram_budget_mb=4800.0)` của Sidecar (NVML + psutil thật); ghi baseline ở `__enter__`, dừng và `join(timeout=2.0)` ở `__exit__`, `close()` collector trong `finally` kể cả khi thân khối `with` ném lỗi; `summary()` được bảo vệ bằng khóa.
   - Helper WAV golden (`load_wav_pcm16`, `write_wav_pcm16`, `measure_pcm16`, `measure_wav`) và `write_benchmark_report` (JSON ASCII-escaped, `indent=2`, xuống dòng LF, tự tạo thư mục cha, từ chối NaN/Infinity).
2. **`benchmarks/build_golden_dataset.py`** (script sinh dataset)
   - 24 clip lời nói thật do 6 voice neural của Microsoft Edge tổng hợp qua `edge-tts`, đổi voice xen kẽ trong mỗi ngôn ngữ; mỗi ngôn ngữ có 4 mệnh đề ngắn (2–4 s) và 4 câu cân bằng (4–7 s) với từ vựng họp hành/kỹ thuật (Kubernetes, API, SLA, quý 4, deployment, production), kèm 2 bản dịch tham chiếu.
   - MP3 được giải mã ngay trong tiến trình bằng PyAV (`av.AudioResampler(format="s16", layout="mono", rate=16000)`), ghi WAV `PCM_16` bằng `soundfile`; không dùng `ffmpeg.exe`, không import `subprocess`.
   - 6 clip stress tổng hợp tất định bằng `numpy.random.default_rng(42)`: silence, HVAC hum, keyboard clicks, hold chime, breath transient, và clip speech + 1.2 s silence + speech (đổi người nói giữa khoảng lặng).
   - `--force` sinh lại toàn bộ; mặc định tái dùng WAV hợp lệ còn khớp `source_hash` (không gọi mạng lần hai); manifest luôn được ghi lại từ phép đo trên mẫu cuối. Kiểm tra cứng trước khi ghi: thời lượng 1–12 s, RMS > −35 dBFS, silence thuần khiết, không clip, tổng < 5.0 MB.
3. **Dataset sinh ra:** 30 WAV 16,000 Hz / mono / PCM_16, tổng 3,840,040 bytes (3.84 MB / 3.66 MiB); 24/24 clip lời nói nằm trong cửa sổ thời lượng của style.
4. **`tests/test_benchmark_harness.py`:** 151 test (Work Order yêu cầu ≥ 12) gồm unit test WER/CER/percentile/normalizer, test sống của `VramPeakMonitor` trên NVML/psutil thật, test loader manifest, kiểm tra toàn vẹn cả 30 file WAV và test idempotency / tái sinh của builder.

## 2. Modified / Created Files

| File Path | Action (Created/Modified) | Purpose |
|---|---|---|
| `benchmarks/harness.py` | Created | Harness Phase 1: WER, CER, p50/p95, `VramPeakMonitor`, loader manifest, helper WAV, ghi report |
| `benchmarks/build_golden_dataset.py` | Created | Sinh 24 clip lời nói thật (edge-tts + PyAV) và 6 clip stress (seed 42), ghi manifest |
| `benchmarks/golden_manifest.json` | Created (generated) | Manifest 30 clip kèm bản dịch tham chiếu và số đo trên mẫu cuối |
| `benchmarks/golden_audio/*.wav` | Created (generated) | 30 clip 16 kHz / mono / PCM_16 (bảng chi tiết bên dưới) |
| `tests/test_benchmark_harness.py` | Created | 151 test unit + toàn vẹn dataset |
| `.ai-ops/reports/P1_T01_REPORT.md` | Created | Báo cáo này |
| `.ai-ops/PROGRESS_LOG.md` | Modified (append-only) | Các mục `[START]`, `[CHECKPOINT]`, `[SUBMIT]` |
| `.ai-ops/STATE.json` | Modified (1 trường) | Chỉ đổi `"next_actor": "GLM"` → `"NEON"` |

Ngoài ra có một thay đổi môi trường được Work Order cho phép: cài công cụ build-time `edge-tts 7.4.2` vào `.venv` (`pip install --only-binary=:all: edge-tts`, kèm `aiohttp 3.14.5` và các dependency của nó). `backend/requirements.txt` **không** bị chạm; `pip check` vẫn sạch (`test_pip_reports_no_broken_requirements` PASS).

### Bảng 30 clip (số liệu lấy từ `golden_manifest.json`)

| Clip | Loại | Ngôn ngữ | Style | Voice | Thời lượng (s) | RMS (dBFS) |
|---|---|---|---|---|---|---|
| `vi_01` | lời nói | vi | mệnh đề ngắn | vi-VN-HoaiMyNeural | 2.940 | -18.37 |
| `vi_02` | lời nói | vi | mệnh đề ngắn | vi-VN-NamMinhNeural | 2.670 | -19.12 |
| `vi_03` | lời nói | vi | mệnh đề ngắn | vi-VN-HoaiMyNeural | 2.870 | -18.76 |
| `vi_04` | lời nói | vi | mệnh đề ngắn | vi-VN-NamMinhNeural | 2.900 | -19.65 |
| `vi_05` | lời nói | vi | câu cân bằng | vi-VN-HoaiMyNeural | 5.310 | -18.60 |
| `vi_06` | lời nói | vi | câu cân bằng | vi-VN-NamMinhNeural | 4.880 | -18.90 |
| `vi_07` | lời nói | vi | câu cân bằng | vi-VN-HoaiMyNeural | 4.740 | -17.98 |
| `vi_08` | lời nói | vi | câu cân bằng | vi-VN-NamMinhNeural | 5.150 | -19.14 |
| `en_01` | lời nói | en | mệnh đề ngắn | en-US-AndrewNeural | 2.880 | -20.44 |
| `en_02` | lời nói | en | mệnh đề ngắn | en-US-JennyNeural | 2.580 | -20.49 |
| `en_03` | lời nói | en | mệnh đề ngắn | en-US-AndrewNeural | 2.570 | -19.77 |
| `en_04` | lời nói | en | mệnh đề ngắn | en-US-JennyNeural | 2.590 | -21.00 |
| `en_05` | lời nói | en | câu cân bằng | en-US-AndrewNeural | 4.780 | -20.22 |
| `en_06` | lời nói | en | câu cân bằng | en-US-JennyNeural | 5.110 | -21.10 |
| `en_07` | lời nói | en | câu cân bằng | en-US-AndrewNeural | 4.720 | -19.85 |
| `en_08` | lời nói | en | câu cân bằng | en-US-JennyNeural | 5.000 | -20.94 |
| `zh_01` | lời nói | zh | mệnh đề ngắn | zh-CN-XiaoxiaoNeural | 3.010 | -18.95 |
| `zh_02` | lời nói | zh | mệnh đề ngắn | zh-CN-YunxiNeural | 3.020 | -25.71 |
| `zh_03` | lời nói | zh | mệnh đề ngắn | zh-CN-XiaoxiaoNeural | 2.600 | -18.64 |
| `zh_04` | lời nói | zh | mệnh đề ngắn | zh-CN-YunxiNeural | 3.260 | -23.61 |
| `zh_05` | lời nói | zh | câu cân bằng | zh-CN-XiaoxiaoNeural | 5.890 | -18.77 |
| `zh_06` | lời nói | zh | câu cân bằng | zh-CN-YunxiNeural | 4.400 | -25.12 |
| `zh_07` | lời nói | zh | câu cân bằng | zh-CN-XiaoxiaoNeural | 6.160 | -19.35 |
| `zh_08` | lời nói | zh | câu cân bằng | zh-CN-YunxiNeural | 4.420 | -23.93 |
| `stress_01_silence` | stress | none | stress | numpy (seed 42) | 3.000 | -120.00 |
| `stress_02_hvac_hum` | stress | none | stress | numpy (seed 42) | 5.000 | -38.01 |
| `stress_03_keyboard_clicks` | stress | none | stress | numpy (seed 42) | 5.000 | -43.51 |
| `stress_04_hold_chime` | stress | none | stress | numpy (seed 42) | 4.000 | -19.16 |
| `stress_05_short_transient` | stress | none | stress | numpy (seed 42) | 2.500 | -42.73 |
| `stress_06_speech_pause_gap` | stress | none | stress | numpy (seed 42) | 6.010 | -21.01 |

## 3. Verification & Test Evidence (RAW TERMINAL OUTPUT)

**Cách lấy bằng chứng.** Mỗi lệnh dưới đây được chạy bằng Windows PowerShell `5.1.26100.9818` thông qua `powershell -NoProfile -ExecutionPolicy Bypass -File <script.ps1>` tại thư mục `D:\BTL`. Nội dung mỗi `.ps1` là **đúng nguyên văn lệnh của Work Order**, chỉ thêm một dòng `Write-Output ("EXIT CODE: " + $LASTEXITCODE)` để in mã thoát cho các lệnh vốn không in. Toàn bộ stdout/stderr được script bọc ngoài ghi tự động vào file rồi bơm thẳng vào báo cáo này (không chép tay); chỉ chuẩn hóa CRLF → LF. VRAM/CPU quanh mỗi lệnh do `VramPeakMonitor` của chính harness lấy mẫu mỗi 50 ms (bảng ở mục 4).

### Command 1a (bổ sung — sinh lại từ đầu bằng mã cuối cùng): `D:\BTL\.venv\Scripts\python.exe D:\BTL\benchmarks\build_golden_dataset.py --force`
- **Exit Code:** `0`
- **Ghi chú:** Chạy sau khi mã đã chốt để chứng minh build từ đầu (30/30 clip `generated`, không gọi lại mạng ở các lệnh sau).

```text
INFO Synthesising vi_01 with vi-VN-HoaiMyNeural
INFO Trimmed 0.040 s of lead and 0.620 s of tail silence; clip is 2.940 s long.
INFO Synthesising vi_02 with vi-VN-NamMinhNeural
INFO Trimmed 0.230 s of lead and 0.652 s of tail silence; clip is 2.670 s long.
INFO Synthesising vi_03 with vi-VN-HoaiMyNeural
INFO Trimmed 0.040 s of lead and 0.618 s of tail silence; clip is 2.870 s long.
INFO Synthesising vi_04 with vi-VN-NamMinhNeural
INFO Trimmed 0.100 s of lead and 0.600 s of tail silence; clip is 2.900 s long.
INFO Synthesising vi_05 with vi-VN-HoaiMyNeural
INFO Trimmed 0.030 s of lead and 0.612 s of tail silence; clip is 5.310 s long.
INFO Synthesising vi_06 with vi-VN-NamMinhNeural
INFO Trimmed 0.090 s of lead and 0.646 s of tail silence; clip is 4.880 s long.
INFO Synthesising vi_07 with vi-VN-HoaiMyNeural
INFO Trimmed 0.030 s of lead and 0.630 s of tail silence; clip is 4.740 s long.
INFO Synthesising vi_08 with vi-VN-NamMinhNeural
INFO Trimmed 0.240 s of lead and 0.610 s of tail silence; clip is 5.150 s long.
INFO Synthesising en_01 with en-US-AndrewNeural
INFO Trimmed 0.090 s of lead and 0.102 s of tail silence; clip is 2.880 s long.
INFO Synthesising en_02 with en-US-JennyNeural
INFO Trimmed 0.050 s of lead and 0.682 s of tail silence; clip is 2.580 s long.
INFO Synthesising en_03 with en-US-AndrewNeural
INFO Trimmed 0.090 s of lead and 0.124 s of tail silence; clip is 2.570 s long.
INFO Synthesising en_04 with en-US-JennyNeural
INFO Trimmed 0.050 s of lead and 0.696 s of tail silence; clip is 2.590 s long.
INFO Synthesising en_05 with en-US-AndrewNeural
INFO Trimmed 0.100 s of lead and 0.112 s of tail silence; clip is 4.780 s long.
INFO Synthesising en_06 with en-US-JennyNeural
INFO Trimmed 0.050 s of lead and 0.672 s of tail silence; clip is 5.110 s long.
INFO Synthesising en_07 with en-US-AndrewNeural
INFO Trimmed 0.100 s of lead and 0.124 s of tail silence; clip is 4.720 s long.
INFO Synthesising en_08 with en-US-JennyNeural
INFO Trimmed 0.060 s of lead and 0.652 s of tail silence; clip is 5.000 s long.
INFO Synthesising zh_01 with zh-CN-XiaoxiaoNeural
INFO Trimmed 0.030 s of lead and 0.344 s of tail silence; clip is 3.010 s long.
INFO Synthesising zh_02 with zh-CN-YunxiNeural
INFO Trimmed 0.090 s of lead and 0.682 s of tail silence; clip is 3.020 s long.
INFO Synthesising zh_03 with zh-CN-XiaoxiaoNeural
INFO Trimmed 0.030 s of lead and 0.346 s of tail silence; clip is 2.600 s long.
INFO Synthesising zh_04 with zh-CN-YunxiNeural
INFO Trimmed 0.030 s of lead and 0.694 s of tail silence; clip is 3.260 s long.
INFO Synthesising zh_05 with zh-CN-XiaoxiaoNeural
INFO Trimmed 0.030 s of lead and 0.344 s of tail silence; clip is 5.890 s long.
INFO Synthesising zh_06 with zh-CN-YunxiNeural
INFO Trimmed 0.030 s of lead and 0.658 s of tail silence; clip is 4.400 s long.
INFO Synthesising zh_07 with zh-CN-XiaoxiaoNeural
INFO Trimmed 0.030 s of lead and 0.362 s of tail silence; clip is 6.160 s long.
INFO Synthesising zh_08 with zh-CN-YunxiNeural
INFO Trimmed 0.060 s of lead and 0.656 s of tail silence; clip is 4.420 s long.
INFO Synthesising stress_01_silence (offline, seed 42)
INFO Synthesising stress_02_hvac_hum (offline, seed 42)
INFO Synthesising stress_03_keyboard_clicks (offline, seed 42)
INFO Synthesising stress_04_hold_chime (offline, seed 42)
INFO Synthesising stress_05_short_transient (offline, seed 42)
INFO Synthesising stress_06_speech_pause_gap (offline, seed 42)
Golden Benchmark Audio Dataset -> D:\BTL\benchmarks\golden_audio
clip                     kind    lang  status       dur_s  rms_dbfs window   
vi_01                    speech  vi    generated    2.940    -18.37 inside   
vi_02                    speech  vi    generated    2.670    -19.12 inside   
vi_03                    speech  vi    generated    2.870    -18.76 inside   
vi_04                    speech  vi    generated    2.900    -19.65 inside   
vi_05                    speech  vi    generated    5.310    -18.60 inside   
vi_06                    speech  vi    generated    4.880    -18.90 inside   
vi_07                    speech  vi    generated    4.740    -17.98 inside   
vi_08                    speech  vi    generated    5.150    -19.14 inside   
en_01                    speech  en    generated    2.880    -20.44 inside   
en_02                    speech  en    generated    2.580    -20.49 inside   
en_03                    speech  en    generated    2.570    -19.77 inside   
en_04                    speech  en    generated    2.590    -21.00 inside   
en_05                    speech  en    generated    4.780    -20.22 inside   
en_06                    speech  en    generated    5.110    -21.10 inside   
en_07                    speech  en    generated    4.720    -19.85 inside   
en_08                    speech  en    generated    5.000    -20.94 inside   
zh_01                    speech  zh    generated    3.010    -18.95 inside   
zh_02                    speech  zh    generated    3.020    -25.71 inside   
zh_03                    speech  zh    generated    2.600    -18.64 inside   
zh_04                    speech  zh    generated    3.260    -23.61 inside   
zh_05                    speech  zh    generated    5.890    -18.77 inside   
zh_06                    speech  zh    generated    4.400    -25.12 inside   
zh_07                    speech  zh    generated    6.160    -19.35 inside   
zh_08                    speech  zh    generated    4.420    -23.93 inside   
stress_01_silence        stress  none  generated    3.000   -120.00 n/a      
stress_02_hvac_hum       stress  none  generated    5.000    -38.01 n/a      
stress_03_keyboard_clicks stress  none  generated    5.000    -43.51 n/a      
stress_04_hold_chime     stress  none  generated    4.000    -19.16 n/a      
stress_05_short_transient stress  none  generated    2.500    -42.73 n/a      
stress_06_speech_pause_gap stress  none  generated    6.010    -21.01 n/a      

Clips: 30 (24 speech, 6 stress) | generated: 30, reused: 0 | speech clips outside their style window: 0
WAV total: 3840040 bytes = 3.84 MB = 3.66 MiB (limit: < 5.0 MB)
Manifest: D:\BTL\benchmarks\golden_manifest.json
EXIT CODE: 0
```

### Command 1 (đúng nguyên văn Work Order — chế độ idempotent): `D:\BTL\.venv\Scripts\python.exe D:\BTL\benchmarks\build_golden_dataset.py`
- **Exit Code:** `0`
- **Ghi chú:** 30/30 clip `reused`, không gọi mạng, manifest được ghi lại.

```text
Golden Benchmark Audio Dataset -> D:\BTL\benchmarks\golden_audio
clip                     kind    lang  status       dur_s  rms_dbfs window   
vi_01                    speech  vi    reused       2.940    -18.37 inside   
vi_02                    speech  vi    reused       2.670    -19.12 inside   
vi_03                    speech  vi    reused       2.870    -18.76 inside   
vi_04                    speech  vi    reused       2.900    -19.65 inside   
vi_05                    speech  vi    reused       5.310    -18.60 inside   
vi_06                    speech  vi    reused       4.880    -18.90 inside   
vi_07                    speech  vi    reused       4.740    -17.98 inside   
vi_08                    speech  vi    reused       5.150    -19.14 inside   
en_01                    speech  en    reused       2.880    -20.44 inside   
en_02                    speech  en    reused       2.580    -20.49 inside   
en_03                    speech  en    reused       2.570    -19.77 inside   
en_04                    speech  en    reused       2.590    -21.00 inside   
en_05                    speech  en    reused       4.780    -20.22 inside   
en_06                    speech  en    reused       5.110    -21.10 inside   
en_07                    speech  en    reused       4.720    -19.85 inside   
en_08                    speech  en    reused       5.000    -20.94 inside   
zh_01                    speech  zh    reused       3.010    -18.95 inside   
zh_02                    speech  zh    reused       3.020    -25.71 inside   
zh_03                    speech  zh    reused       2.600    -18.64 inside   
zh_04                    speech  zh    reused       3.260    -23.61 inside   
zh_05                    speech  zh    reused       5.890    -18.77 inside   
zh_06                    speech  zh    reused       4.400    -25.12 inside   
zh_07                    speech  zh    reused       6.160    -19.35 inside   
zh_08                    speech  zh    reused       4.420    -23.93 inside   
stress_01_silence        stress  none  reused       3.000   -120.00 n/a      
stress_02_hvac_hum       stress  none  reused       5.000    -38.01 n/a      
stress_03_keyboard_clicks stress  none  reused       5.000    -43.51 n/a      
stress_04_hold_chime     stress  none  reused       4.000    -19.16 n/a      
stress_05_short_transient stress  none  reused       2.500    -42.73 n/a      
stress_06_speech_pause_gap stress  none  reused       6.010    -21.01 n/a      

Clips: 30 (24 speech, 6 stress) | generated: 0, reused: 30 | speech clips outside their style window: 0
WAV total: 3840040 bytes = 3.84 MB = 3.66 MiB (limit: < 5.0 MB)
Manifest: D:\BTL\benchmarks\golden_manifest.json
EXIT CODE: 0
```

### Command 2: `$wavs = Get-ChildItem D:\BTL\benchmarks\golden_audio\*.wav; Write-Output ("WAV count: " + $wavs.Count + " | Total MB: " + [math]::Round(($wavs | Measure-Object Length -Sum).Sum / 1MB, 2))`
- **Exit Code:** `0`

```text
WAV count: 30 | Total MB: 3.66
```

### Command 3: `D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests\test_benchmark_harness.py D:\BTL\tests\test_core_contracts.py D:\BTL\tests\test_toolchain_setup.py -v`
- **Exit Code:** `0`
- **Ghi chú:** 264 passed = 151 (`test_benchmark_harness.py`) + 90 (`test_core_contracts.py`) + 23 (`test_toolchain_setup.py`).

```text
============================= test session starts =============================
platform win32 -- Python 3.12.10, pytest-9.2.0, pluggy-1.7.0 -- D:\BTL\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: D:\BTL\backend
configfile: pyproject.toml
plugins: anyio-4.16.0, asyncio-1.5.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collecting ... collected 264 items

backend::test_normalize_text_normalises_case_punctuation_and_whitespace[Hello, World!-en-hello world] PASSED [  0%]
backend::test_normalize_text_normalises_case_punctuation_and_whitespace[Kubernetes   cluster:\n\tready.-en-kubernetes cluster ready] PASSED [  0%]
backend::test_normalize_text_normalises_case_punctuation_and_whitespace[SLA: 99.9%!-en-sla 99 9] PASSED [  1%]
backend::test_normalize_text_normalises_case_punctuation_and_whitespace[\uff21\uff30\uff29\u3000Gateway-en-api gateway] PASSED [  1%]
backend::test_normalize_text_normalises_case_punctuation_and_whitespace[Ch\xe0o   m\u1ecdi ng\u01b0\u1eddi!-vi-ch\xe0o m\u1ecdi ng\u01b0\u1eddi] PASSED [  1%]
backend::test_normalize_text_normalises_case_punctuation_and_whitespace[\u0110A\u0303 HOA\u0300-vi-\u0111\xe3 ho\xe0] PASSED [  2%]
backend::test_normalize_text_normalises_case_punctuation_and_whitespace[\u0110\xc2U S\u1ed0-vi-\u0111\xe2u s\u1ed1] PASSED [  2%]
backend::test_normalize_text_normalises_case_punctuation_and_whitespace[Kubernetes \u96c6\u7fa4\uff0cAPI \u7f51\u5173\u3002-zh-kubernetes \u96c6\u7fa4 api \u7f51\u5173] PASSED [  3%]
backend::test_normalize_text_normalises_case_punctuation_and_whitespace[Hello-en-US-hello] PASSED [  3%]
backend::test_normalize_text_normalises_case_punctuation_and_whitespace[Hello!-none-hello] PASSED [  3%]
backend::test_normalize_text_normalises_case_punctuation_and_whitespace[-en-] PASSED [  4%]
backend::test_normalize_text_normalises_case_punctuation_and_whitespace[..., !?;-en-] PASSED [  4%]
backend::test_normalize_text_normalises_case_punctuation_and_whitespace[\u2026 \u2014 \xb7-en-] PASSED [  4%]
backend::test_normalize_text_strips_every_cjk_punctuation_mark[U+FF0C] PASSED [  5%]
backend::test_normalize_text_strips_every_cjk_punctuation_mark[U+3002] PASSED [  5%]
backend::test_normalize_text_strips_every_cjk_punctuation_mark[U+FF1F] PASSED [  6%]
backend::test_normalize_text_strips_every_cjk_punctuation_mark[U+FF01] PASSED [  6%]
backend::test_normalize_text_strips_every_cjk_punctuation_mark[U+FF1B] PASSED [  6%]
backend::test_normalize_text_strips_every_cjk_punctuation_mark[U+FF1A] PASSED [  7%]
backend::test_normalize_text_strips_every_cjk_punctuation_mark[U+3001] PASSED [  7%]
backend::test_normalize_text_strips_every_cjk_punctuation_mark[U+201C] PASSED [  7%]
backend::test_normalize_text_strips_every_cjk_punctuation_mark[U+201D] PASSED [  8%]
backend::test_normalize_text_strips_every_cjk_punctuation_mark[U+2018] PASSED [  8%]
backend::test_normalize_text_strips_every_cjk_punctuation_mark[U+2019] PASSED [  9%]
backend::test_normalize_text_strips_every_cjk_punctuation_mark[U+FF08] PASSED [  9%]
backend::test_normalize_text_strips_every_cjk_punctuation_mark[U+FF09] PASSED [  9%]
backend::test_normalize_text_strips_every_cjk_punctuation_mark[U+3010] PASSED [ 10%]
backend::test_normalize_text_strips_every_cjk_punctuation_mark[U+3011] PASSED [ 10%]
backend::test_normalize_text_strips_every_cjk_punctuation_mark[U+300A] PASSED [ 10%]
backend::test_normalize_text_strips_every_cjk_punctuation_mark[U+300B] PASSED [ 11%]
backend::test_normalize_text_strips_every_ascii_punctuation_character PASSED [ 11%]
backend::test_normalize_text_rejects_unsupported_languages[vn] PASSED    [ 12%]
backend::test_normalize_text_rejects_unsupported_languages[] PASSED      [ 12%]
backend::test_normalize_text_rejects_unsupported_languages[english] PASSED [ 12%]
backend::test_normalize_text_rejects_unsupported_languages[pt] PASSED    [ 13%]
backend::test_compute_wer_counts_word_edits[Ch\xe0o m\u1ecdi ng\u01b0\u1eddi, ch\xfang ta b\u1eaft \u0111\u1ea7u!-Ch\xe0o m\u1ecdi ng\u01b0\u1eddi, ch\xfang ta b\u1eaft \u0111\u1ea7u.-vi-0.0] PASSED [ 13%]
backend::test_compute_wer_counts_word_edits[Good morning, everyone.-good morning everyone-en-0.0] PASSED [ 14%]
backend::test_compute_wer_counts_word_edits[the quick brown fox jumps-the quick brown box jumps-en-0.2] PASSED [ 14%]
backend::test_compute_wer_counts_word_edits[a b c-a b c d-en-0.3333333333333333] PASSED [ 14%]
backend::test_compute_wer_counts_word_edits[a b c d-a b c-en-0.25] PASSED [ 15%]
backend::test_compute_wer_counts_word_edits[\u0111i h\u1ecdc-\u0111i hok-vi-0.5] PASSED [ 15%]
backend::test_compute_wer_counts_word_edits[a-a b c d e f-en-5.0] PASSED [ 15%]
backend::test_compute_wer_counts_word_edits[--en-0.0] PASSED             [ 16%]
backend::test_compute_wer_counts_word_edits[-x-en-1.0] PASSED            [ 16%]
backend::test_compute_wer_counts_word_edits[-!!! ...-en-0.0] PASSED      [ 17%]
backend::test_compute_wer_counts_word_edits[xin ch\xe0o--vi-1.0] PASSED  [ 17%]
backend::test_compute_wer_ignores_punctuation_case_and_whitespace PASSED [ 17%]
backend::test_compute_cer_counts_character_edits[\u5927\u5bb6\u597d\uff0c\u6211\u4eec\u5f00\u59cb\u5f00\u4f1a\u3002-\u5927\u5bb6\u597d\uff0c\u6211\u4eec\u5f00\u59cb\u5f00\u4f1a\u3002-zh-0.0] PASSED [ 18%]
backend::test_compute_cer_counts_character_edits[\u6211\u4eec\u73b0\u5728\u5f00\u59cb\u5f00\u4f1a-\u6211\u4eec\u73b0\u5728\u5f00\u5f0f\u5f00\u4f1a-zh-0.125] PASSED [ 18%]
backend::test_compute_cer_counts_character_edits[\u4f60\u597d-\u4f60\u597d\u5417-zh-0.5] PASSED [ 18%]
backend::test_compute_cer_counts_character_edits[\u4f60\u597d\u5417-\u4f60\u597d-zh-0.3333333333333333] PASSED [ 19%]
backend::test_compute_cer_counts_character_edits[\u5927\u5bb6\u597d\uff01\u6211\u4eec\u5f00\u59cb\u3002-\u5927\u5bb6\u597d \u6211\u4eec\u5f00\u59cb-zh-0.0] PASSED [ 19%]
backend::test_compute_cer_counts_character_edits[xin ch\xe0o-xinch\xe0o-vi-0.0] PASSED [ 20%]
backend::test_compute_cer_counts_character_edits[hello world-helloworld-en-0.0] PASSED [ 20%]
backend::test_compute_cer_counts_character_edits[tien-ti\u1ec1n-vi-0.25] PASSED [ 20%]
backend::test_compute_cer_counts_character_edits[--zh-0.0] PASSED        [ 21%]
backend::test_compute_cer_counts_character_edits[-\u4f60\u597d-zh-1.0] PASSED [ 21%]
backend::test_compute_cer_counts_character_edits[-\u3002-zh-0.0] PASSED  [ 21%]
backend::test_compute_percentiles_matches_numpy_linear_interpolation PASSED [ 22%]
backend::test_compute_percentiles_interpolates_between_closest_ranks[samples0-15.0-19.5] PASSED [ 22%]
backend::test_compute_percentiles_interpolates_between_closest_ranks[samples1-2.5-3.85] PASSED [ 23%]
backend::test_compute_percentiles_interpolates_between_closest_ranks[samples2-42.0-42.0] PASSED [ 23%]
backend::test_compute_percentiles_single_sample_repeats_in_every_statistic PASSED [ 23%]
backend::test_compute_percentiles_does_not_depend_on_input_order PASSED  [ 24%]
backend::test_compute_percentiles_rejects_empty_input PASSED             [ 24%]
backend::test_compute_percentiles_rejects_invalid_samples[negative] PASSED [ 25%]
backend::test_compute_percentiles_rejects_invalid_samples[nan] PASSED    [ 25%]
backend::test_compute_percentiles_rejects_invalid_samples[infinite] PASSED [ 25%]
backend::test_vram_peak_monitor_samples_live_telemetry_while_the_body_runs PASSED [ 26%]
backend::test_vram_peak_monitor_stops_the_thread_and_closes_the_collector_when_the_body_raises PASSED [ 26%]
backend::test_vram_peak_monitor_summary_is_safe_to_read_from_other_threads PASSED [ 26%]
backend::test_vram_peak_monitor_validates_arguments_and_is_single_use PASSED [ 27%]
backend::test_vram_peak_monitor_applies_the_configured_budget PASSED     [ 27%]
backend::test_write_and_load_wav_pcm16_round_trip PASSED                 [ 28%]
backend::test_load_wav_pcm16_rejects_every_non_golden_format[8kHz] PASSED [ 28%]
backend::test_load_wav_pcm16_rejects_every_non_golden_format[stereo] PASSED [ 28%]
backend::test_load_wav_pcm16_rejects_every_non_golden_format[float] PASSED [ 29%]
backend::test_load_wav_pcm16_rejects_every_non_golden_format[pcm24] PASSED [ 29%]
backend::test_load_wav_pcm16_rejects_every_non_golden_format[not-wav-container] PASSED [ 29%]
backend::test_load_wav_pcm16_reports_missing_and_unreadable_files PASSED [ 30%]
backend::test_measure_pcm16_reports_digital_silence PASSED               [ 30%]
backend::test_measure_pcm16_computes_level_and_clipping_on_real_samples PASSED [ 31%]
backend::test_measure_pcm16_rejects_invalid_input[float-dtype] PASSED    [ 31%]
backend::test_measure_pcm16_rejects_invalid_input[two-dimensions] PASSED [ 31%]
backend::test_measure_pcm16_rejects_invalid_input[bad-samplerate] PASSED [ 32%]
backend::test_write_wav_pcm16_rejects_non_int16_samples PASSED           [ 32%]
backend::test_measure_wav_reads_a_file_without_keeping_its_samples PASSED [ 32%]
backend::test_write_benchmark_report_writes_ascii_lf_json_and_creates_parents PASSED [ 33%]
backend::test_write_benchmark_report_rejects_nan_and_unknown_objects PASSED [ 33%]
backend::test_load_golden_manifest_validates_entries_and_resolves_paths PASSED [ 34%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides0-rms_dbfs-missing key] PASSED [ 34%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides1-None-unknown key] PASSED [ 34%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides2-None-'category' must be one of] PASSED [ 35%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides3-None-speech clip 'style'] PASSED [ 35%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides4-None-'source_lang' must be one of] PASSED [ 35%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides5-None-'text' must not be empty] PASSED [ 36%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides6-None-'references' must cover exactly] PASSED [ 36%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides7-None-'references' must cover] PASSED [ 37%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides8-None-non-empty string] PASSED [ 37%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides9-None-'references' must be a JSON object] PASSED [ 37%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides10-None-'duration_sec' must be greater than 0] PASSED [ 38%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides11-None-'duration_sec' must be a number] PASSED [ 38%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides12-None-'rms_dbfs' must not exceed 0] PASSED [ 39%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides13-None-WAV file not found] PASSED [ 39%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides14-None-must stay inside] PASSED [ 39%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides15-None-optional 'voice'] PASSED [ 40%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides16-None-optional 'description'] PASSED [ 40%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides17-None-optional 'source_hash'] PASSED [ 40%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides18-None-'clip_id' must not be empty] PASSED [ 41%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides19-None-'rms_dbfs' must be a number] PASSED [ 41%]
backend::test_load_golden_manifest_rejects_stress_entries_with_speech_content[overrides0-stress clip 'style'] PASSED [ 42%]
backend::test_load_golden_manifest_rejects_stress_entries_with_speech_content[overrides1-'text' must be empty] PASSED [ 42%]
backend::test_load_golden_manifest_rejects_stress_entries_with_speech_content[overrides2-'references' must cover exactly] PASSED [ 42%]
backend::test_load_golden_manifest_rejects_stress_entries_with_speech_content[overrides3-'text' must not be empty] PASSED [ 43%]
backend::test_load_golden_manifest_rejects_duplicate_clip_ids PASSED     [ 43%]
backend::test_load_golden_manifest_rejects_broken_documents[broken-json] PASSED [ 43%]
backend::test_load_golden_manifest_rejects_broken_documents[root-list] PASSED [ 44%]
backend::test_load_golden_manifest_rejects_broken_documents[no-clips] PASSED [ 44%]
backend::test_load_golden_manifest_rejects_broken_documents[entry-not-object] PASSED [ 45%]
backend::test_load_golden_manifest_rejects_broken_documents[clips-not-list] PASSED [ 45%]
backend::test_load_golden_manifest_reports_a_missing_manifest PASSED     [ 45%]
backend::test_load_golden_manifest_tolerates_a_utf8_bom PASSED           [ 46%]
backend::test_golden_dataset_has_exactly_30_distinct_clips_in_the_required_mix PASSED [ 46%]
backend::test_every_golden_wav_is_16khz_mono_pcm16 PASSED                [ 46%]
backend::test_speech_clips_are_audible_continuous_speech_with_reference_translations PASSED [ 47%]
backend::test_speech_clip_durations_match_their_style_window PASSED      [ 47%]
backend::test_each_language_has_four_short_clauses_and_four_balanced_sentences PASSED [ 48%]
backend::test_speech_clips_alternate_between_the_two_neural_voices_of_their_language PASSED [ 48%]
backend::test_source_texts_are_written_in_the_script_of_their_language PASSED [ 48%]
backend::test_speech_texts_carry_realistic_business_and_engineering_vocabulary PASSED [ 49%]
backend::test_pure_silence_clip_is_digital_silence PASSED                [ 49%]
backend::test_synthetic_stress_clips_match_their_documented_character PASSED [ 50%]
backend::test_speech_gap_clip_has_exactly_one_1_2s_silent_gap_between_two_speakers PASSED [ 50%]
backend::test_synthetic_stress_clips_are_reproducible_from_seed_42[stress_01_silence] PASSED [ 50%]
backend::test_synthetic_stress_clips_are_reproducible_from_seed_42[stress_02_hvac_hum] PASSED [ 51%]
backend::test_synthetic_stress_clips_are_reproducible_from_seed_42[stress_03_keyboard_clicks] PASSED [ 51%]
backend::test_synthetic_stress_clips_are_reproducible_from_seed_42[stress_04_hold_chime] PASSED [ 51%]
backend::test_synthetic_stress_clips_are_reproducible_from_seed_42[stress_05_short_transient] PASSED [ 52%]
backend::test_speech_gap_clip_is_rebuilt_identically_from_its_two_source_clips PASSED [ 52%]
backend::test_golden_audio_total_size_stays_below_5_mb PASSED            [ 53%]
backend::test_manifest_measurements_match_the_wav_files_on_disk PASSED   [ 53%]
backend::test_manifest_wav_paths_are_relative_and_live_in_golden_audio PASSED [ 53%]
backend::test_build_dataset_is_idempotent_without_force PASSED           [ 54%]
backend::test_build_dataset_regenerates_only_missing_or_changed_clips PASSED [ 54%]
backend::test_build_dataset_rejects_a_layout_it_cannot_describe PASSED   [ 54%]
backend::test_locate_speech_bounds_the_audible_samples PASSED            [ 55%]
backend::test_to_pcm16_quantises_with_rounding_and_rejects_non_finite_samples PASSED [ 55%]
backend::test_synthesize_speech_gap_places_exactly_1_2s_of_silence_between_the_segments PASSED [ 56%]
backend::test_decode_mp3_to_pcm16_rejects_bytes_that_are_not_audio PASSED [ 56%]
backend::test_speech_specs_are_complete_and_consistently_hashed PASSED   [ 56%]
backend::test_builder_never_imports_subprocess_to_shell_out_for_audio PASSED [ 57%]
backend::test_app_settings_defaults_match_the_frozen_stack PASSED        [ 57%]
backend::test_app_settings_resolve_repo_root_and_model_paths_from_the_file_location PASSED [ 57%]
backend::test_app_settings_read_v2v_prefixed_environment_variables PASSED [ 58%]
backend::test_app_settings_follow_an_overridden_repo_root PASSED         [ 58%]
backend::test_app_settings_keep_an_explicit_llama_server_override PASSED [ 59%]
backend::test_app_settings_ignore_unprefixed_and_unknown_variables PASSED [ 59%]
backend::test_app_settings_reject_ports_outside_1024_to_65535[1023-V2V_SIDECAR_PORT] PASSED [ 59%]
backend::test_app_settings_reject_ports_outside_1024_to_65535[1023-V2V_LLAMA_PORT] PASSED [ 60%]
backend::test_app_settings_reject_ports_outside_1024_to_65535[80-V2V_SIDECAR_PORT] PASSED [ 60%]
backend::test_app_settings_reject_ports_outside_1024_to_65535[80-V2V_LLAMA_PORT] PASSED [ 60%]
backend::test_app_settings_reject_ports_outside_1024_to_65535[65536-V2V_SIDECAR_PORT] PASSED [ 61%]
backend::test_app_settings_reject_ports_outside_1024_to_65535[65536-V2V_LLAMA_PORT] PASSED [ 61%]
backend::test_app_settings_reject_ports_outside_1024_to_65535[70000-V2V_SIDECAR_PORT] PASSED [ 62%]
backend::test_app_settings_reject_ports_outside_1024_to_65535[70000-V2V_LLAMA_PORT] PASSED [ 62%]
backend::test_app_settings_reject_bad_ports_passed_by_keyword PASSED     [ 62%]
backend::test_app_settings_reject_vram_budgets_outside_the_ceiling[0] PASSED [ 63%]
backend::test_app_settings_reject_vram_budgets_outside_the_ceiling[-1] PASSED [ 63%]
backend::test_app_settings_reject_vram_budgets_outside_the_ceiling[4800.01] PASSED [ 64%]
backend::test_app_settings_reject_vram_budgets_outside_the_ceiling[nan] PASSED [ 64%]
backend::test_app_settings_accept_vram_budgets_up_to_the_ceiling[0.5] PASSED [ 64%]
backend::test_app_settings_accept_vram_budgets_up_to_the_ceiling[4096] PASSED [ 65%]
backend::test_app_settings_accept_vram_budgets_up_to_the_ceiling[4800.0] PASSED [ 65%]
backend::test_app_settings_reject_audio_formats_other_than_16khz_and_512_samples[V2V_AUDIO_SAMPLE_RATE-44100] PASSED [ 65%]
backend::test_app_settings_reject_audio_formats_other_than_16khz_and_512_samples[V2V_AUDIO_SAMPLE_RATE-48000] PASSED [ 66%]
backend::test_app_settings_reject_audio_formats_other_than_16khz_and_512_samples[V2V_AUDIO_FRAME_SAMPLES-256] PASSED [ 66%]
backend::test_app_settings_reject_audio_formats_other_than_16khz_and_512_samples[V2V_AUDIO_FRAME_SAMPLES-1024] PASSED [ 67%]
backend::test_enums_expose_exactly_the_contract_wire_values[LanguageCode-wire_values0] PASSED [ 67%]
backend::test_enums_expose_exactly_the_contract_wire_values[AudioSourceMode-wire_values1] PASSED [ 67%]
backend::test_enums_expose_exactly_the_contract_wire_values[SpeedMode-wire_values2] PASSED [ 68%]
backend::test_enums_expose_exactly_the_contract_wire_values[SessionState-wire_values3] PASSED [ 68%]
backend::test_enums_expose_exactly_the_contract_wire_values[SidecarEventType-wire_values4] PASSED [ 68%]
backend::test_enums_expose_exactly_the_contract_wire_values[TranscriptExportFormat-wire_values5] PASSED [ 69%]
backend::test_health_response_parses_the_canonical_contract_fixture PASSED [ 69%]
backend::test_health_response_serializes_back_to_the_exact_camel_case_keys PASSED [ 70%]
backend::test_session_config_parses_the_canonical_contract_fixture PASSED [ 70%]
backend::test_session_config_serializes_back_to_the_exact_camel_case_keys PASSED [ 70%]
backend::test_sidecar_event_parses_the_canonical_contract_fixture PASSED [ 71%]
backend::test_sidecar_event_serializes_back_to_the_exact_camel_case_keys PASSED [ 71%]
backend::test_canonical_fixtures_are_byte_identical_to_the_csharp_suite[CANONICAL_HEALTH_RESPONSE_JSON-CanonicalHealthResponseJson] PASSED [ 71%]
backend::test_canonical_fixtures_are_byte_identical_to_the_csharp_suite[CANONICAL_SESSION_CONFIG_JSON-CanonicalSessionConfigJson] PASSED [ 72%]
backend::test_canonical_fixtures_are_byte_identical_to_the_csharp_suite[CANONICAL_SIDECAR_EVENT_JSON-CanonicalSidecarEventJson] PASSED [ 72%]
backend::test_session_config_rejects_auto_as_the_target_language PASSED  [ 73%]
backend::test_session_config_rejects_identical_source_and_target_languages[vi] PASSED [ 73%]
backend::test_session_config_rejects_identical_source_and_target_languages[en] PASSED [ 73%]
backend::test_session_config_rejects_identical_source_and_target_languages[zh] PASSED [ 74%]
backend::test_session_config_accepts_auto_as_the_source_language PASSED  [ 74%]
backend::test_session_config_rejects_ducking_levels_outside_the_range[0.049] PASSED [ 75%]
backend::test_session_config_rejects_ducking_levels_outside_the_range[0.0] PASSED [ 75%]
backend::test_session_config_rejects_ducking_levels_outside_the_range[-0.5] PASSED [ 75%]
backend::test_session_config_rejects_ducking_levels_outside_the_range[1.01] PASSED [ 76%]
backend::test_session_config_rejects_ducking_levels_outside_the_range[2.0] PASSED [ 76%]
backend::test_session_config_accepts_ducking_levels_including_both_boundaries[0.05] PASSED [ 76%]
backend::test_session_config_accepts_ducking_levels_including_both_boundaries[0.3] PASSED [ 77%]
backend::test_session_config_accepts_ducking_levels_including_both_boundaries[1.0] PASSED [ 77%]
backend::test_session_config_requires_every_non_optional_field PASSED    [ 78%]
backend::test_camel_models_also_accept_the_python_field_names PASSED     [ 78%]
backend::test_audio_dtos_round_trip_the_contract_examples PASSED         [ 78%]
backend::test_session_status_and_glossary_round_trip_with_nested_camel_case PASSED [ 79%]
backend::test_glossary_notes_are_optional PASSED                         [ 79%]
backend::test_telemetry_event_serializes_inapplicable_fields_as_null PASSED [ 79%]
backend::test_error_event_carries_the_error_message PASSED               [ 80%]
backend::test_contract_timestamps_must_be_timezone_aware PASSED          [ 80%]
backend::test_timestamps_of_both_languages_parse_in_python[2026-12-12T12:34:00.5+07:00-expected0] PASSED [ 81%]
backend::test_timestamps_of_both_languages_parse_in_python[2026-12-12T05:30:00+00:00-expected1] PASSED [ 81%]
backend::test_timestamps_of_both_languages_parse_in_python[2026-12-12T12:34:00.500000+07:00-expected2] PASSED [ 81%]
backend::test_timestamps_of_both_languages_parse_in_python[2026-12-12T05:30:00Z-expected3] PASSED [ 82%]
backend::test_dump_camel_json_emits_no_python_field_names_anywhere PASSED [ 82%]
backend::test_configure_logging_emits_single_line_json_records PASSED    [ 82%]
backend::test_json_records_carry_logged_exceptions_without_breaking_the_line PASSED [ 83%]
backend::test_configure_logging_emits_timestamped_human_lines PASSED     [ 83%]
backend::test_configure_logging_never_duplicates_handlers PASSED         [ 84%]
backend::test_configure_logging_rejects_unknown_levels_without_touching_the_root_logger PASSED [ 84%]
backend::test_telemetry_collector_reads_the_real_rtx_3050_through_nvml PASSED [ 84%]
backend::test_telemetry_snapshot_serializes_to_the_contract_shape PASSED [ 85%]
backend::test_telemetry_collector_rejects_invalid_vram_budgets[0.0] PASSED [ 85%]
backend::test_telemetry_collector_rejects_invalid_vram_budgets[-1.0] PASSED [ 85%]
backend::test_telemetry_collector_rejects_invalid_vram_budgets[nan] PASSED [ 86%]
backend::test_telemetry_collector_rejects_a_negative_device_index PASSED [ 86%]
backend::test_telemetry_collector_close_is_idempotent_and_really_releases_nvml PASSED [ 87%]
backend::test_telemetry_collector_releases_nvml_when_the_with_block_raises PASSED [ 87%]
backend::test_nested_collectors_do_not_shut_nvml_down_under_each_other PASSED [ 87%]
backend::test_telemetry_collector_degrades_gracefully_when_nvml_init_fails PASSED [ 88%]
backend::test_telemetry_collector_releases_nvml_exactly_once_when_no_gpu_is_present PASSED [ 88%]
backend::test_telemetry_collector_degrades_when_the_nvml_binding_is_missing PASSED [ 89%]
backend::test_telemetry_collector_reports_a_failed_memory_query_and_recovers PASSED [ 89%]
backend::test_telemetry_collector_survives_concurrent_snapshots_and_close PASSED [ 89%]
backend::test_is_within_vram_budget_compares_used_vram_against_the_budget[0.0-True] PASSED [ 90%]
backend::test_is_within_vram_budget_compares_used_vram_against_the_budget[4800.0-True] PASSED [ 90%]
backend::test_is_within_vram_budget_compares_used_vram_against_the_budget[4800.01-False] PASSED [ 90%]
backend::test_is_within_vram_budget_compares_used_vram_against_the_budget[6144.0-False] PASSED [ 91%]
backend::test_interpreter_is_the_project_python_312_venv PASSED          [ 91%]
backend::test_register_cuda_dll_dirs_is_idempotent_and_keeps_handles PASSED [ 92%]
backend::test_register_cuda_dll_dirs_tolerates_missing_directories PASSED [ 92%]
backend::test_real_cuda_runtime_dll_dirs_are_discovered PASSED           [ 92%]
backend::test_ctranslate2_sees_the_cuda_gpu PASSED                       [ 93%]
backend::test_onnxruntime_is_cpu_only PASSED                             [ 93%]
backend::test_pynvml_detects_the_rtx_3050 PASSED                         [ 93%]
backend::test_core_library_imports[fastapi] PASSED                       [ 94%]
backend::test_core_library_imports[uvicorn] PASSED                       [ 94%]
backend::test_core_library_imports[httpx] PASSED                         [ 95%]
backend::test_core_library_imports[pydantic] PASSED                      [ 95%]
backend::test_core_library_imports[sounddevice] PASSED                   [ 95%]
backend::test_core_library_imports[soundfile] PASSED                     [ 96%]
backend::test_core_library_imports[pycaw] PASSED                         [ 96%]
backend::test_core_library_imports[comtypes] PASSED                      [ 96%]
backend::test_core_library_imports[faster_whisper] PASSED                [ 97%]
backend::test_core_library_imports[capture_system_or_process_audio] PASSED [ 97%]
backend::test_llama_cpp_python_is_not_installed PASSED                   [ 98%]
backend::test_pip_reports_no_broken_requirements PASSED                  [ 98%]
backend::test_llama_server_exe_is_installed_with_release_info PASSED     [ 98%]
backend::test_llama_server_reports_its_version PASSED                    [ 99%]
backend::test_llama_server_lists_the_rtx_3050_cuda_device PASSED         [ 99%]
backend::test_no_llama_server_process_is_left_running PASSED             [100%]

============================= 264 passed in 8.83s =============================
EXIT CODE: 0
```

### Command 4: `D:\BTL\.venv\Scripts\python.exe -m ruff check --config D:\BTL\backend\pyproject.toml D:\BTL\benchmarks\harness.py D:\BTL\benchmarks\build_golden_dataset.py D:\BTL\tests\test_benchmark_harness.py`
- **Exit Code:** `0`

```text
All checks passed!
EXIT CODE: 0
```

### Command 5: `Select-String -Path D:\BTL\benchmarks\harness.py, D:\BTL\benchmarks\build_golden_dataset.py -Pattern "TODO|FIXME|NotImplementedError"` rồi `& "C:\Program Files\Git\cmd\git.exe" -c safe.directory=D:/BTL -C D:\BTL status -s`
- **Exit Code:** `0` (Git)
- **Ghi chú:** `Select-String` không in gì khi không có khớp, nên thêm một dòng in số khớp (`0`). Các dòng ` M` của `.ai-ops/RESUME_CONTEXT.md`, `.ai-ops/TASK_BOARD.md`, `.ai-ops/tasks/P1_T01.md` và một phần `.ai-ops/PROGRESS_LOG.md`, `.ai-ops/STATE.json` là thay đổi control-plane **có sẵn trước khi** GLM bắt đầu (git status gốc của phiên làm việc); GLM chỉ append vào `PROGRESS_LOG.md` và sửa đúng trường `next_actor`.

```text
SELECT-STRING MATCH COUNT: 0
 M .ai-ops/PROGRESS_LOG.md
 M .ai-ops/RESUME_CONTEXT.md
 M .ai-ops/STATE.json
 M .ai-ops/TASK_BOARD.md
?? .ai-ops/tasks/P1_T01.md
?? benchmarks/build_golden_dataset.py
?? benchmarks/golden_audio/
?? benchmarks/golden_manifest.json
?? benchmarks/harness.py
?? tests/test_benchmark_harness.py
GIT EXIT CODE: 0
```

### Command 6 (bổ sung — smoke end-to-end của harness trên dataset đã commit): `D:\BTL\.venv\Scripts\python.exe %TEMP%\v2v_p1t01\harness_smoke.py`
- **Exit Code:** `0`
- **Ghi chú:** Script ngoài repo: nạp manifest, gọi `compute_wer`/`compute_cer` thật 9,600 lần trên 24 clip, tóm tắt độ trễ bằng `compute_percentiles`, lấy mẫu VRAM/CPU bằng `VramPeakMonitor` và ghi report bằng `write_benchmark_report`. Giá trị WER của giả thuyết suy giảm ở `zh` cao là đúng bản chất: văn bản Trung không có khoảng trắng nên WER (cấp từ) không phù hợp với `zh` — Work Order quy định CER cho ZH.

```text
Golden clips loaded: 30 (speech: 24, stress: 6)
Exact-transcript WER == 0.0 and CER == 0.0 for all 24 speech clips: True
Measured compute_wer calls: 4800 | p50 0.0265 ms | p95 0.0855 ms | max 1.0301 ms
Measured compute_cer calls: 4800 | p50 0.1858 ms | p95 0.8058 ms | max 6.1766 ms
Degraded hypothesis (two inserted words) mean WER: vi=0.1616, en=0.1951, zh=1.1875
GPU: NVIDIA GeForce RTX 3050 6GB Laptop GPU
Resources: samples=34, baseline_vram_mb=143.0, peak_vram_mb=143.0, delta_vram_mb=0.0, vram_budget_mb=4800.0, within_budget=True, avg_cpu_percent=23.46, peak_cpu_percent=100.0
Sample errors: []
Report written: C:\Users\Admin\AppData\Local\Temp\v2v_p1t01\harness_smoke_report.json (18299 bytes, ascii=True, crlf=False)
Report head:
{
  "clips": [
    {
      "clip_id": "vi_01",
      "category": "speech",
      "style": "short_clause",
      "source_lang": "vi",
      "text": "Ch\u00e0o m\u1ecdi ng\u01b0\u1eddi, ch\u00fang ta b\u1eaft \u0111\u1ea7u cu\u1ed9c h\u1ecdp nh\u00e9.",
      "references": {
        "en": "Hello everyone, let's get started with the meeting.",
        "zh": "\u5927\u5bb6\u597d\uff0c\u6211\u4eec\u73b0\u5728\u5f00\u59cb\u5f00\u4f1a\u5427\u3002"
      },
      "wav_path": "D:/BTL/benchmarks/golden_audio/vi_01.wav",
      "duration_sec": 2.94,
EXIT CODE: 0
```

## 4. Hardware & Latency Metrics

Số đo do `VramPeakMonitor` (NVML + psutil, mẫu mỗi 50 ms) lấy quanh từng lệnh ở mục 3. GPU: `NVIDIA GeForce RTX 3050 6GB Laptop GPU`.

| Lệnh | Exit | Thời gian (ms) | Số mẫu | Baseline VRAM (MB) | Peak VRAM (MB) | Delta (MB) | Trong trần 4800 MB | CPU TB (%) | CPU đỉnh (%) |
|---|---|---|---|---|---|---|---|---|---|
| Command 1a | 0 | 37310 | 671 | 143.00 | 143.00 | 0.00 | Đạt | 17.37 | 100.0 |
| Command 1 | 0 | 2636 | 22 | 143.00 | 143.00 | 0.00 | Đạt | 23.83 | 48.4 |
| Command 2 | 0 | 1976 | 7 | 143.00 | 143.00 | 0.00 | Đạt | 13.94 | 24.5 |
| Command 3 | 0 | 10686 | 196 | 143.00 | 151.53 | 8.53 | Đạt | 21.70 | 100.0 |
| Command 4 | 0 | 1972 | 9 | 143.00 | 143.00 | 0.00 | Đạt | 27.46 | 45.5 |
| Command 5 | 0 | 1950 | 6 | 143.00 | 143.00 | 0.00 | Đạt | 24.35 | 57.5 |
| Command 6 (bổ sung) | 0 | 5917 | 79 | 143.00 | 143.00 | 0.00 | Đạt | 21.11 | 61.5 |

- **Peak VRAM:** `0.15 GB / 6.00 GB` (151.53 MB, đỉnh toàn phiên ở lệnh `pytest`; trần 4.80 GB). Task này không nạp model AI nào, VRAM chỉ là mức nền của máy.
- **CPU Usage (Avg / Peak):** `14–27% trung bình tùy lệnh` / `100%` — psutil toàn hệ thống trên 16 luồng logic; đỉnh 100% là lúc khởi động tiến trình Python/PowerShell.
- **Latency Waterfall:** `Capture: n/a | ASR: n/a | MT TTFT: n/a | TTS TTFA: n/a | Total TTFA p50/p95: n/a` — task này không chạy pipeline phiên dịch. Số đo thật duy nhất về độ trễ là thời gian tính của chính harness (Command 6): `compute_wer` p50/p95 = `0.0265 / 0.0855 ms`, `compute_cer` p50/p95 = `0.1858 / 0.8058 ms`.

## 5. DoD Self-Checklist

- [x] **30 WAV (8 vi, 8 en, 8 zh, 6 stress), 16,000 Hz / mono / PCM_16, tổng < 5.0 MB** — Command 1a, 2 (`WAV count: 30 | Total MB: 3.66`); test `test_golden_dataset_has_exactly_30_distinct_clips_in_the_required_mix`, `test_every_golden_wav_is_16khz_mono_pcm16`, `test_golden_audio_total_size_stays_below_5_mb`.
- [x] **24 clip lời nói thật (`rms_dbfs > -35.0`) kèm bản dịch chéo ngôn ngữ** — RMS từ −17.98 đến −25.71 dBFS (bảng mục 2); audio do voice neural Microsoft Edge tổng hợp, không phải sóng sin/nhiễu; `clipped_fraction = 0` cho cả 30 clip; test `test_speech_clips_are_audible_continuous_speech_with_reference_translations`.
- [x] **`harness.py` có WER, CER, latency percentiles và `VramPeakMonitor` 50 ms thread-safe bọc `HardwareTelemetryCollector`** — 151 test pass (Command 3), chạy thật ở Command 6.
- [x] **`pytest` 100% PASS, `test_benchmark_harness.py` ≥ 12 test** — 264 passed, trong đó 151 test mới (Command 3).
- [x] **`ruff check` exit 0** — Command 4.
- [x] **Zero `TODO`/`FIXME`/`pass` stub/`NotImplementedError`/fake speech/VRAM** — Command 5 (`MATCH COUNT: 0`); quét rộng hơn (`TODO|FIXME|XXX|HACK|NotImplementedError|mock|dummy|fake|placeholder`, `pass` rỗng, bare `except`) trên hai script: 0 khớp.
- [x] **`git status -s` chỉ còn Allowed Files + 3 touchpoint `.ai-ops/`; `backend/requirements.txt` không bị chạm** — Command 5; kiểm tra thêm: `git status -s -- backend web .gitignore scripts README.md` rỗng; `git status -s -uall` cho đúng 30 file `.wav`, tất cả trong `benchmarks/golden_audio/` (`.gitignore:22` whitelist); `git diff --numstat` của `PROGRESS_LOG.md` có 0 dòng bị xóa.
- [x] **`PROGRESS_LOG.md` append-only với `[START]`, `[CHECKPOINT]`, `[SUBMIT]`** — các mục tại 13:10, 13:26, 13:43, 13:54 và mục `[SUBMIT]`.
- [x] **Cleanup & Windows compatibility** — mọi đường dẫn dùng `pathlib.Path`; CLI dùng argparse, không `&&`/`rm -rf`/`grep`; script không sinh tiến trình con nào; `Get-Process llama-server` = 0 sau khi chạy test; `VramPeakMonitor` join thread và `close()` NVML trong `finally` (test `test_vram_peak_monitor_stops_the_thread_and_closes_the_collector_when_the_body_raises`).

## 6. Notes / Risks for Gemini Neon

1. **Lỗi tự phát hiện và đã sửa trong lúc làm (để Neon nắm, không ảnh hưởng bằng chứng cuối):**
   - Lần sinh đầu `stress_06` bị méo tiếng (RMS −4.79 dBFS): hàm ghép hai đoạn thoại trả về mẫu `int16` rồi bị lượng tử hóa lần hai. Đã sửa (hàm ghép trả về float như mọi generator stress), thêm `clipped_fraction` vào `PcmMeasurements` và kiểm tra "không clip" vào validation; file lỗi được xóa và sinh lại (RMS −21.01 dBFS).
   - Thao tác đổi tên hàng loạt làm hỏng tên `decode_mp3_to_pcm16` và một giá trị kỳ vọng trong test viết sai (`hòa` thay vì `hoà`); test bắt được, đã sửa trước khi chạy bằng chứng.
   - Mọi output ở mục 3 do **mã cuối cùng** tạo ra (có lệnh sinh lại từ đầu `--force`).
2. **`edge-tts` và mạng:** chỉ cần mạng lúc build. Một số lần gọi bị dịch vụ đóng kết nối tạm thời (`ConnectionClosedBeforeAudio`, close code 1006, chủ yếu voice `vi-VN-NamMinhNeural`); script tự retry tối đa 6 lần với backoff tuyến tính và đều thành công. Dịch vụ không cam kết trả từng byte giống nhau giữa các lần gọi, nên **các WAV đã commit là bản chuẩn**; build mặc định tái dùng chúng.
3. **Quyết định thiết kế cần Neon xác nhận:**
   - Khóa JSON của `golden_manifest.json` dùng **snake_case** (khớp tên trường dataclass trong Work Order và `benchmarks/env_audit.json`); camelCase chỉ bắt buộc cho payload Python ↔ C#. Nếu Neon muốn camelCase thì chỉ cần đổi trong builder + loader + test.
   - Manifest có thêm khóa tùy chọn `source_hash` (hash công thức của từng clip) để việc tái dùng idempotent không dùng nhầm WAV cũ khi câu text/voice đổi; loader chấp nhận các khóa tùy chọn `voice`, `description`, `source_hash`.
   - Clip lời nói được cắt phần lặng đầu/cuối của dịch vụ (frame 10 ms, ngưỡng −50 dBFS) rồi đệm 150 ms / 200 ms, nên `duration_sec` gần với thời lượng nói thật. `stress_06` ghép lõi thoại của `en_03` (Andrew) và `en_04` (Jenny) với đúng 1.2 s silence ở giữa (đổi người nói).
   - Cả 6 clip stress có `source_lang: "none"`, `text` rỗng, `references` rỗng để việc đếm theo ngôn ngữ luôn ra 8/8/8; transcript của `stress_06` suy ra từ `SPEECH_GAP_SEGMENTS = ("en_03", "en_04")`.
   - `normalize_text` lowercase cho mọi ngôn ngữ (vô hại với chữ Hán, giúp thuật ngữ Latin lẫn trong tiếng Trung không tính lệch case) và từ chối `lang` ngoài `vi`/`en`/`zh`/`none`.
   - Cửa sổ thời lượng theo style (2–4 s / 4–7 s): builder chỉ cảnh báo khi lệch, còn bộ test thì chặn trên các file đã commit.
   - `VramPeakMonitor` dùng một lần cho mỗi khối `with` và nên chạy một monitor mỗi tiến trình (đồng hồ CPU của `psutil.cpu_percent` là trạng thái chung của tiến trình).
4. **Độ to giữa các voice không đồng đều:** Yunxi khoảng −25 dBFS, Xiaoxiao khoảng −19 dBFS. Tôi giữ mức tự nhiên của dịch vụ, không chuẩn hóa loudness; Neon có thể quyết định chuẩn hóa ở các task benchmark sau nếu cần.
5. **Chất lượng bản dịch tham chiếu** do GLM viết (mỗi clip 2 ngôn ngữ còn lại), nằm trong manifest và bảng `_VI_ROWS`/`_EN_ROWS`/`_ZH_ROWS` của builder; đề nghị Neon rà soát ngôn ngữ nếu dùng làm ground truth cho MT.
6. **Lỗi hình thức trong `PROGRESS_LOG.md`:** mục `[CHECKPOINT]` 13:54 ghi đường dẫn thư mục tạm bị sai một ký tự (`\v` trở thành ký tự điều khiển VT, dòng 178) do lỗi escape khi append; các mục của GLM cũng cách nhau 1 dòng trống thay vì 2 như mục cũ. Vì log là append-only nên tôi không sửa, chỉ ghi nhận ở đây và trong mục `[SUBMIT]`.
7. **Thư mục tạm:** các script bọc bằng chứng nằm ở `%TEMP%\v2v_p1t01` (ngoài repo) và đã được xóa sau khi báo cáo được ghép; `pytest` chỉ ghi cache vào thư mục đã có trong `.gitignore`.

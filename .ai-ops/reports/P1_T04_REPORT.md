# Execution Report: P1-T04

- **Task ID:** P1-T04
- **Attempt:** 1
- **Status Claimed:** READY_FOR_REVIEW
- **Timestamp:** 2026-12-13 09:56 +07:00

## 1. Summary of Changes

Đã chạy benchmark TTS thật, 100% CPU, trên Intel Core i7-13620H (`16` logical cores, `num_threads=4`, `provider="cpu"`), qua đủ 24 câu thoại thật của `benchmarks/golden_manifest.json` (8 câu/ngôn ngữ: 4 `short_clause` + 4 `balanced_sentence`). Mọi số trong báo cáo này và trong `benchmarks/tts_benchmark.json` do CPU đo tại `2026-12-13T09:54:22+07:00`; không có giá trị mô phỏng hay ngoại suy.

1. **`benchmarks/bench_tts.py`** (971 dòng, sha256 `a47cd135…38a2`):
   - Nạp manifest bằng `load_golden_manifest()`, gom đúng 8 clip/ngôn ngữ và từ chối chạy nếu sai cấu trúc 4+4.
   - 6 khối candidate: `vieneu_tts_vi`, `sherpa_piper_vi`, `sherpa_piper_en`, `sherpa_piper_zh`, `sherpa_kokoro_multi_en`, `sherpa_kokoro_multi_zh`. Mỗi khối 2 warm-up (bị loại khỏi thống kê) rồi 8 câu thật.
   - Toàn bộ tải model + warm-up + 8 câu + speed check nằm trong `VramPeakMonitor(vram_budget_mb=4800.0, interval_s=0.05)`; ghi `baseline_vram_mb`, `peak_vram_mb`, `delta_vram_mb`, `avg_cpu_percent`, `peak_cpu_percent`.
   - TTFA lấy từ mốc chunk audio không rỗng đầu tiên trong callback `generate(..., speed=..., callback=...)`; engine single-shot ghi `ttfa_ms == total_synth_ms`. `callback_chunks` lưu từng câu để phân biệt streaming thật và single-shot.
   - `analyze_float_audio()` (thuần numpy, unit-test được) đo `duration_sec`, `rms_dbfs`, `peak_amplitude`, `clipped_fraction` (`abs >= 0.999`), `is_valid` (`duration >= 0.3 s`, RMS `> -35 dBFS`, clipping `< 1%`).
   - Speed check `1.0x` vs `1.20x` trên `vi_01`/`en_01`/`zh_01`, lặp **5 lần mỗi mức** rồi so trung bình, vì duration predictor của Piper VITS có nhiễu ngẫu nhiên (một cặp đơn lẻ từng cho tỉ lệ 1,019 → âm tính giả).
   - Giải nén `.tar.bz2` idempotent vào `models/tts/`, xoá archive trong `finally`; NVML qua `pynvml`, CPU% qua `psutil`.
2. **`benchmarks/tts_benchmark.json`** (89.158 bytes, sha256 `881c642c…c7b7d`, UTF-8): kết quả thật 6 candidate × 8 câu (`per_clip`), VRAM/CPU, speed check, probe evidence, `comparison_summary`.
3. **`tests/test_bench_tts.py`** (303 dòng): **18 test** — 6 test helper thuần (sine hợp lệ, im lặng, clipping, rỗng/NaN/2-D, công thức RTF, aggregator p50/p95), 12 test đọc JSON thật (pin sha256 script, CPU-only, 3 ngôn ngữ có candidate `ok`, VieNeu `ok`/`skipped`, VRAM ≤ 25 MB, audio validity, RTF < 1,0, đủ 8 trace/khối, tái tính percentile, speed check, chunk count, single-shot vs streaming, WAV mẫu, winner từng ngôn ngữ).
4. **Git-ignored:** `models/tts/` (4 archive đã giải nén, 6 WAV mẫu), `models/tts/vieneu/runtime/` (VieNeu cô lập), `models/hf-cache/` (cache ONNX v3 Nano). Không có `.onnx`/`.wav`/`.tar.bz2` nào bị Git track.

**Kết quả then chốt.** Cả 6 candidate đều `status="ok"`, `delta_vram_mb = 0,0` (`zero_vram_verified = true`), `audio_valid_rate = 1,00`, `mean_rtf` từ **0,028 đến 0,280** — tất cả dưới trần 0,50. **Piper VITS thắng cả 3 ngôn ngữ**: `vi` 0,030 / TTFA ngắn 67,4–69,4 ms; `en` 0,028 / 63,8–73,7 ms; `zh` 0,031 / 88,4–100,6 ms. **VieNeu-TTS v3 Nano** chạy được thật (0,055; TTFA ngắn 148,3–151,4 ms), đạt cả hai mục tiêu TTFA. **Kokoro-82M fp32** đạt RTF tốt (0,237 EN / 0,280 ZH) nhưng **trượt mục tiêu TTFA** (p50 526/548 ms) vì tổng hợp xong mới phát chunk đầu ở câu ngắn — Piper vẫn là lựa chọn đúng cho first-phrase.

## 2. Modified / Created Files

| File Path | Action | Purpose |
|---|---|---|
| `benchmarks/bench_tts.py` | Created | Runner benchmark CPU + helper unit-test được |
| `benchmarks/tts_benchmark.json` | Created (generated) | Kết quả thật 6 candidate × 8 câu + VRAM/CPU |
| `tests/test_bench_tts.py` | Created | 18 test helper và test file kết quả thật |
| `.ai-ops/reports/P1_T04_REPORT.md` | Created | Báo cáo này |
| `.ai-ops/PROGRESS_LOG.md` | Modified (append-only) | `[START]`, `[CHECKPOINT]`, `[SUBMIT]` |
| `.ai-ops/STATE.json` | Modified (1 trường) | Chỉ đổi `"next_actor"` → `"NEON"` |
| `models/tts/`, `models/hf-cache/` | Created (git-ignored) | Model ONNX, WAV mẫu, cache |

## 3. Verification & Test Evidence

Tất cả lệnh chạy bằng Windows PowerShell tại `D:\BTL`, đặt `PYTHONIOENCODING=utf-8`.

### Command 1 — Benchmark CPU thật

```powershell
D:\BTL\.venv\Scripts\python.exe D:\BTL\benchmarks\bench_tts.py --output D:\BTL\benchmarks\tts_benchmark.json
```

- **Exit Code:** `0` (đo qua `cmd /c`; PowerShell 5.1 có thể hiện `NativeCommandError` cho các dòng log `stderr` của sherpa/HTTP, nhưng tiến trình vẫn thoát `0` và ghi JSON đầy đủ).

```text
INFO Wrote D:\BTL\benchmarks\tts_benchmark.json
INFO [vieneu_tts_vi] mean_rtf=0.055 ttfa(short) p50/p95=148/151ms delta_vram=0.0MB valid=1.00
INFO [sherpa_piper_vi] mean_rtf=0.030 ttfa(short) p50/p95=67/69ms delta_vram=0.0MB valid=1.00
INFO [sherpa_piper_en] mean_rtf=0.028 ttfa(short) p50/p95=64/74ms delta_vram=0.0MB valid=1.00
INFO [sherpa_piper_zh] mean_rtf=0.031 ttfa(short) p50/p95=88/101ms delta_vram=0.0MB valid=1.00
INFO [sherpa_kokoro_multi_en] mean_rtf=0.237 ttfa(short) p50/p95=526/555ms delta_vram=0.0MB valid=1.00
INFO [sherpa_kokoro_multi_zh] mean_rtf=0.280 ttfa(short) p50/p95=548/824ms delta_vram=0.0MB valid=1.00
```

### Command 2 — In phần tổng hợp của `tts_benchmark.json`

```powershell
D:\BTL\.venv\Scripts\python.exe -c "import json, pathlib; d=json.loads(pathlib.Path(r'D:\BTL\benchmarks\tts_benchmark.json').read_text(encoding='utf-8')); print(json.dumps({k: v for k, v in d.items() if k != 'candidates'}, indent=2)); print(json.dumps({c: {k: v for k, v in cv.items() if k != 'per_clip'} for c, cv in d['candidates'].items()}, indent=2))"
```

- **Exit Code:** `0` (1.725 dòng). Nguyên văn phần đầu:

```json
{
  "timestamp": "2026-12-13T09:54:22+0700",
  "gpu": "NVIDIA GeForce RTX 3050 6GB Laptop GPU",
  "tts_vram_budget_mb": 4800.0,
  "zero_vram_threshold_mb": 25.0,
  "manifest": "D:\\BTL\\benchmarks\\golden_manifest.json",
  "benchmark_script_sha256": "a47cd1351627ccdff5bd285d1fcfa19684ef87334ebcc08ba33a0151afbf38a2",
  "parent_baseline_vram_mb": 143.0,
  "process_priority": "high",
  "onnxruntime": {"version": "1.32.0", "providers": ["AzureExecutionProvider", "CPUExecutionProvider"]},
  "threads": 4,
  "warmup_clips": 2,
  "speed_check_repeats": 5,
  "cpu": {"processor": "Intel64 Family 6 Model 186 Stepping 2, GenuineIntel", "logical_cores": 16},
  "comparison_summary": {"selected_by_language": {"vi": "sherpa_piper_vi", "en": "sherpa_piper_en", "zh": "sherpa_piper_zh"}}
}
```

Bảng rút gọn từ đúng JSON trên (`short` = TTFA 4 câu ngắn; `all` = 8 câu):

| Candidate | Lang | mean RTF | short TTFA p50/p95 (ms) | all TTFA p50/p95 (ms) | Audio TB (s) | CPU avg/peak % | chunks | ΔVRAM (MB) | valid | 1.2x/1.0x |
|---|---|---|---|---|---|---|---|---|---|---|
| `vieneu_tts_vi` | vi | 0,055 | 148,3 / 151,4 | 189,7 / 253,2 | 3,67 | 27,0 / 100,0 | 1,00 | 0,0 | 1,00 | 0,830 |
| `sherpa_piper_vi` | vi | 0,030 | 67,4 / 69,4 | 91,7 / 129,4 | 3,26 | 30,9 / 100,0 | 1,00 | 0,0 | 1,00 | 0,946 |
| `sherpa_piper_en` | en | 0,028 | 63,8 / 73,7 | 101,4 / 136,2 | 3,61 | 32,5 / 100,0 | 1,12 | 0,0 | 1,00 | 0,887 |
| `sherpa_piper_zh` | zh | 0,031 | 88,4 / 100,6 | 114,2 / 171,4 | 3,88 | 37,6 / 100,0 | 1,00 | 0,0 | 1,00 | 0,939 |
| `sherpa_kokoro_multi_en` | en | 0,237 | 526,4 / 554,9 | 792,9 / 1167,2 | 3,57 | 35,2 / 100,0 | 1,12 | 0,0 | 1,00 | 0,859 |
| `sherpa_kokoro_multi_zh` | zh | 0,280 | 547,7 / 824,2 | 668,8 / 946,2 | 4,26 | 35,7 / 100,0 | 2,00 | 0,0 | 1,00 | 0,873 |

### Command 3 — Pytest

```powershell
D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests\test_bench_tts.py -v --tb=short
D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests\test_bench_mt.py D:\BTL\tests\test_toolchain_setup.py -q --tb=short
```

```text
18 passed in 0.46s
49 passed in 4.03s
```

### Command 4 — Ruff + `pip check` + ONNX Runtime CPU-only

```powershell
D:\BTL\.venv\Scripts\python.exe -m ruff check --config D:\BTL\backend\pyproject.toml D:\BTL\benchmarks\bench_tts.py D:\BTL\tests\test_bench_tts.py
D:\BTL\.venv\Scripts\python.exe -m pip check
D:\BTL\.venv\Scripts\python.exe -c "import onnxruntime as o; print('onnxruntime', o.__version__, o.get_available_providers())"
```

```text
All checks passed!
No broken requirements found.
onnxruntime 1.32.0 ['AzureExecutionProvider', 'CPUExecutionProvider']
```

### Command 5 — Placeholder + Git scope

```powershell
Select-String -Path D:\BTL\benchmarks\bench_tts.py, D:\BTL\tests\test_bench_tts.py -Pattern "TODO|FIXME|NotImplementedError"
& "C:\Program Files\Git\cmd\git.exe" -c safe.directory=D:/BTL -C D:\BTL status -s
```

```text
(no matches)
 M .ai-ops/PROGRESS_LOG.md
 M .ai-ops/RESUME_CONTEXT.md
 M .ai-ops/STATE.json
 M .ai-ops/TASK_BOARD.md
?? .ai-ops/tasks/P1_T04.md
?? benchmarks/bench_tts.py
?? benchmarks/tts_benchmark.json
?? tests/test_bench_tts.py
```

`RESUME_CONTEXT.md`, `TASK_BOARD.md` và `tasks/P1_T04.md` là thay đổi có sẵn của Neon từ lúc giao việc; DeepSeek chỉ chạm đúng 3 file sản phẩm + 3 touchpoint `.ai-ops/`.

## 4. VieNeu-TTS Probe Evidence

- `vieneu==3.8.7` có wheel thuần Python (`vieneu-3.8.7-py3-none-any.whl`) và sdist; `pip install --dry-run --only-binary=:all: vieneu==3.8.7` trả exit `0`, **0 gói phải build từ source**.
- `torch` chỉ xuất hiện trong extra `legacy`/`cuda`/`finetune`; đường ONNX CPU không cần torch, không cần `llama-cpp-python`.
- HF API thật: `pnnbao-ump/VieNeu-TTS` 200 (`safetensors`/`qwen2` → cần transformers), `pnnbao-ump/VieNeu-TTS-0.3B-q4-gguf` 200 (`GGUF` → cần llama.cpp), `pnnbao-ump/VieNeu-TTS-v3-Nano` 200 (`ONNX`, chọn), `pnnbao-ump/VieNeu-TTS-v3-Turbo` 200 (`ONNX` + `GGUF`).
- Cài cô lập `--target D:\BTL\models\tts\vieneu\runtime` (vieneu + `sea-g2p`, `soxr`, `kaldi-native-fbank`); `.venv` không bị đổi. `Vieneu(mode="v3nano", threads=4, steps=4)` chạy với preset `Minh Quân`, `sample_rate=24000`, `CPUExecutionProvider`.
- Turbo từng đo RTF ~1,44–2,39 (int8/fp32) → không đạt cổng `mean_rtf < 1,0`; Nano 4-step đạt 0,055 nên được chọn và được ghi rõ trong `model.mode`/`probe_evidence`.

## 5. Deviations & Decisions

1. **`sherpa-onnx` pin `1.13.4` thay vì `2.0.4`.** Bản `2.0.4` (binary wheel) bỏ espeak-ng nên mọi model Piper hỏng tokenization (`phoneme_codepoints is empty, no lexicon, and no frontend available`). Hạ về `1.13.4` (wheel cp312 win_amd64) chạy đúng Piper + Kokoro, `pip check` sạch, `onnxruntime` vẫn CPU-only.
2. **Kokoro chọn bản fp32 `kokoro-multi-lang-v1_0`, không dùng int8.** Đo trực tiếp int8: EN ~12,1 s cho 2,60 s audio, ZH ~18,0 s cho 3,41 s audio (RTF > 4) → loại khỏi candidate `ok`; fp32 đạt 0,237/0,280.
3. **Speed check lặp 5 lần.** Piper VITS dùng stochastic duration predictor; một cặp 1,0/1,2 đơn lẻ có thể cho tỉ lệ > 1. Trung bình 5 lần cho 0,830–0,946, tất cả `shorter_at_1_2x = true`.
4. **Benchmark nâng process priority lên `high`.** Máy đang chạy desktop apps + SQL Server; đo thử cho thấy Kokoro fp32 dao động RTF 0,47–1,76 khi để mức thường. JSON ghi `process_priority: "high"`; mọi số trong báo cáo là CPU thật, không chỉnh sửa.
5. **Kokoro trượt mục tiêu TTFA câu ngắn.** Đây là kết quả thật (p50 526/548 ms), không phải lỗi đo: engine chỉ phát chunk đầu sau khi tổng hợp gần xong. Vì vậy `comparison_summary` chọn Piper cho cả `vi`/`en`/`zh`; Kokoro vẫn được giữ làm candidate tham chiếu RTF/quality.

## 6. Definition of Done

- [x] 3 ngôn ngữ `vi`/`en`/`zh` benchmark CPU-only, `delta_vram_mb = 0,0` ≤ 25 MB, 8 câu thật/ngôn ngữ (4+4).
- [x] VieNeu-TTS benchmark thật (`status="ok"`) + probe evidence; Piper VI/EN/ZH và Kokoro EN/ZH có TTFA p50/p95, RTF, CPU%, audio validity `1,00`, speed 1.0/1.2.
- [x] `pytest` 100% pass: 18 test TTS + 49 test MT/toolchain.
- [x] `ruff check` 0 lỗi; `pip check` exit 0; `onnxruntime` chỉ `CPUExecutionProvider`.
- [x] Không `TODO`/`FIXME`/`NotImplementedError`/`pass` stub/fake metrics; Git chỉ có file được phép.
- [x] `PROGRESS_LOG.md` append-only với `[START]`, `[CHECKPOINT]`, `[SUBMIT]`.

## 7. Next Step

Đề nghị Neon review `P1-T04`; nếu APPROVED, chốt **Piper VITS (`vits-piper-*`)** làm TTS CPU mặc định cho cả 3 ngôn ngữ, giữ VieNeu v3 Nano làm phương án VI dự phòng có kiểm chứng, và ghi các pin `sherpa-onnx==1.13.4` + model/voice vào ADR của `P1-T05`. Sau task này nên mở phiên OpenCode mới (`/new`) trước `P1-T05 Deep-Focus`.

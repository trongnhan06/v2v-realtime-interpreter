# Execution Report: P1-T02

- **Task ID:** P1-T02
- **Attempt:** 1
- **Status Claimed:** READY_FOR_REVIEW
- **Timestamp:** 2026-12-12 15:37

## 1. Summary of Changes

Đã chạy benchmark ASR thực nghiệm trên RTX 3050 bằng đúng 30 clip Golden của P1-T01 (24 clip lời nói, 6 clip stress) và ghi kết quả có cấu trúc. Mọi con số trong báo cáo này và trong `benchmarks/asr_benchmark.json` đều do GPU thật đo ra trong lượt chạy chính thức lúc 2026-12-12 15:17:24 +07:00; không có giá trị mô phỏng hay ngoại suy.

**Một điểm sai lệch với giả định của Work Order cần Neon quyết định trước khi khóa model:** latency khâu ASR cao hơn mức 240–300 ms dự kiến. Tail-commit đo được p50/p95 392.85/428.99 ms (mục 6.1). Work Order chỉ yêu cầu báo cáo số đo này, không đặt điều kiện đạt, nên GLM nộp đầy đủ số liệu thật và không tự đổi cấu hình.

1. **`benchmarks/bench_asr.py`** (2,044 dòng): script benchmark với tiến trình cô lập.
   - **Parent chỉ điều phối.** Mỗi candidate chạy trong một tiến trình con riêng (`--worker`), không bao giờ chung một tiến trình Python. Parent chờ tiến trình con thoát hẳn, kiểm tra NVML thấy VRAM về lại baseline (dung sai 24 MB, tối đa 20 s) rồi mới cho chạy candidate kế tiếp; nếu VRAM không về, candidate còn lại bị ghi `skipped_gpu_not_released`. Có watchdog 3600 s. Parent không import `ctranslate2`, `faster_whisper` hay `torch` (có test kiểm chứng trong một tiến trình Python mới).
   - **Worker Candidate A.** Gọi `app.register_cuda_dll_dirs()` đúng một lần trước khi import `faster_whisper`. Toàn bộ tải model, warm-up và vòng benchmark nằm trong `VramPeakMonitor(vram_budget_mb=1700.0, interval_s=0.05)`. `HF_HOME` mặc định trỏ vào `D:\BTL\models\hf-cache`.
   - **Candidate A: `faster-whisper large-v3-turbo INT8`.** Checkpoint `mobiuslabsgmbh/faster-whisper-large-v3-turbo`, commit `0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf`, `model.bin` 1,617,884,929 bytes khớp sha256 `e76620f83d5f5b69efd3d87e3dc180c1bd21df9fbebacfd4335e5e1efcc018da`. Engine `faster-whisper` 1.2.1, `ctranslate2` 4.9.2. Cấu hình decode: `device="cuda"`, `compute_type="int8"`, `beam_size=1`, `vad_filter=False`, `condition_on_previous_text=False`, `language` đặt tường minh theo clip (clip stress để `None` theo spec). Warm-up 2 lần trên `en_01`, `vi_01`. Các ngưỡng còn lại giữ mặc định của engine, được đọc trực tiếp từ chữ ký `WhisperModel.transcribe` và ghi vào JSON (`decode_options`): `temperature` [0.0, 0.2, 0.4, 0.6, 0.8, 1.0], `no_speech_threshold` 0.6, `log_prob_threshold` -1.0, `compression_ratio_threshold` 2.4.
   - **`LocalAgreementBuffer`** (tách riêng, unit-test được): commit tiền tố chung của 2 lần decode liên tiếp, tính theo từ với VI/EN và theo ký tự với ZH; tiền tố đã commit không bao giờ rút ngắn; flush phần còn lại khi hết tiếng. Token so sánh không phân biệt hoa/thường và dấu câu quanh token.
   - **Bốn phép đo trên Candidate A:** (1) Clause-Commit trên 24 clip lời nói; (2) Streaming `LocalAgreement-2` bước 480 ms, giả lập arrival từng chunk mà không ngủ, đo thời gian decode GPU thật của từng bước; (3) Stress trên 6 clip, decode hai lần (guard mặc định của engine và guard tắt); (4) Glossary biasing trên 5 clip, đối chiếu `initial_prompt` + `hotwords` với baseline không prompt.
   - **Candidate B: `Qwen3-ASR-0.6B`.** Probe tương thích chỉ thu thập sự kiện (metadata HF, PyPI, `pip install --dry-run --only-binary=:all:`), không cài gì, không chạm GPU. Kết quả `skipped_incompatible` kèm lý do và bằng chứng (mục 6.6).
   - **Giám sát và tự kiểm tra:** lỗi `out of memory` trong worker được ghi thành `"status": "oom"` kèm traceback, tiến trình con thoát và GPU được giải phóng. `main()` kiểm tra schema của kết quả (kể cả khi chỉ chạy một candidate) và trả exit code khác 0 khi có candidate thất bại. JSON mang `benchmark_script_sha256` (sha256 văn bản của `bench_asr.py`, bất biến với CRLF/LF); một test đối chiếu dấu này với file trên đĩa, nên file kết quả không thể bị nhầm với output của một phiên bản script khác.
   - **Bố cục `asr_benchmark.json`:** mỗi block (`clause_commit`, `streaming_local_agreement`, `stress_clips`, `glossary_probe`) chỉ chứa số tổng hợp; toàn bộ dòng theo clip nằm trong một khóa `per_clip` ở cấp candidate. Đó là khóa mà Verification Command 2 loại bỏ, nên lệnh này in đúng phần tổng hợp thay vì hàng nghìn dòng trace.
2. **`benchmarks/asr_benchmark.json`** (sinh bởi Command 1): 152,718 bytes, ASCII, xuống dòng LF; sha256 `998587f22ed0a2f5acb1717eba49a73ec6f1ae7c7a212d3074004be5d821222d`; `timestamp` `2026-12-12T15:19:34+07:00`.
3. **`tests/test_bench_asr.py`** (1,610 dòng): 110 test (Work Order yêu cầu ≥ 10), gồm: `LocalAgreementBuffer` (EN/VI/ZH, tiền tố không rút ngắn, flush, window 3); bộ đếm thuật ngữ (không phân biệt hoa/thường, chỉ khớp từ nguyên vẹn, biến thể `API 网关`); bộ phân tích stress (chỉ đếm `stress_01`..`stress_05`); parser PyPI; các hàm tổng hợp; validator schema (13 ca dữ liệu hỏng bị từ chối); giám sát tiến trình (watchdog giết một tiến trình treo thật, chờ VRAM về baseline, OOM guard); CLI; và 14 test đọc file kết quả thật: tính lại WER/CER từ chính chữ trong file, tính lại p50/p95 từ `decode_ms` từng clip, tính lại tỷ lệ trúng thuật ngữ, đối chiếu fingerprint và kiểm tra không có số liệu nào bị khai cho candidate bị bỏ qua.
4. **Thư mục git-ignored:** `models/asr/faster-whisper-large-v3-turbo/` (checkpoint CTranslate2, `model.bin` 1,617,884,929 bytes); `models/hf-cache/` (0.63 MB: chỉ README và metadata của `Qwen/Qwen3-ASR-0.6B`, không tải `model.safetensors` 1876.09 MB).
5. **`.venv` không đổi:** `pip freeze --all` trước và sau toàn bộ lượt chạy giống hệt nhau (69 gói, Phụ lục A); `backend/requirements.txt` không bị chạm; `onnxruntime` vẫn là bản CPU (`test_onnxruntime_is_cpu_only` PASSED), `pip check` sạch (`test_pip_reports_no_broken_requirements` PASSED).

## 2. Modified / Created Files

| File Path | Action (Created/Modified) | Purpose |
|---|---|---|
| `benchmarks/bench_asr.py` | Created | Script benchmark ASR: parent và worker cô lập, `LocalAgreementBuffer`, probe Qwen, kiểm tra schema |
| `benchmarks/asr_benchmark.json` | Created (generated) | Kết quả benchmark thật (152,718 bytes, sha256 `998587f22ed0a2f5acb1717eba49a73ec6f1ae7c7a212d3074004be5d821222d`) |
| `tests/test_bench_asr.py` | Created | 110 test unit, giám sát tiến trình và kiểm tra file kết quả thật |
| `models/asr/faster-whisper-large-v3-turbo/` | Created (git-ignored) | Checkpoint `large-v3-turbo` đã ghim commit, `model.bin` khớp sha256 |
| `models/hf-cache/` | Created (git-ignored) | README và metadata của Qwen3-ASR (0.63 MB), không có trọng số |
| `.ai-ops/reports/P1_T02_REPORT.md` | Created | Báo cáo này |
| `.ai-ops/PROGRESS_LOG.md` | Modified (append-only) | 1 mục `[START]`, 2 mục `[CHECKPOINT]`, 1 mục `[SUBMIT]` |
| `.ai-ops/STATE.json` | Modified (1 trường) | Chỉ đổi `"next_actor": "GLM"` → `"NEON"` |

## 3. Verification & Test Evidence

**Cách lấy bằng chứng.** Mỗi lệnh dưới đây được chạy bằng Windows PowerShell `5.1.26100.9818` qua `powershell -NoProfile -ExecutionPolicy Bypass -File <script>.ps1` với thư mục làm việc `D:\BTL`. Trong script, lệnh của Work Order đứng nguyên văn (đã đối chiếu tự động ký tự với ký tự với tệp `tasks/P1_T02.md`); phía trên nó chỉ có vài dòng đặt encoding console/IO là UTF-8 để việc capture không hỏng dấu, và phía dưới là dòng in exit code. Toàn bộ stdout và stderr được gộp lại theo thứ tự, đổi CRLF thành LF rồi ghi ra file; báo cáo được ghép bằng script chèn nguyên file đó vào, không gõ tay và không cắt xén. VRAM và CPU của từng lệnh lấy bằng `VramPeakMonitor` của harness. Lệnh 1–2 chạy trên bản cuối của `benchmarks/bench_asr.py` lúc 2026-12-12 15:17:24 +07:00 và 2026-12-12 15:19:36 +07:00; lệnh 3–5 chạy lại lúc 2026-12-12 15:28:16 +07:00 sau khi đổi tên hai helper trong file test (mục 6.8); script benchmark và file JSON không đổi từ lúc `2026-12-12T15:19:34+07:00`.

### Command 1 — Chạy benchmark GPU thật (mọi candidate trong tiến trình cô lập)

```powershell
D:\BTL\.venv\Scripts\python.exe D:\BTL\benchmarks\bench_asr.py --candidate all --output D:\BTL\benchmarks\asr_benchmark.json
```

- **Exit Code:** `0`

```text
PSVersion: 5.1.26100.9818
Started: 2026-12-12 15:17:24 +07:00
GPU: NVIDIA GeForce RTX 3050 6GB Laptop GPU | system VRAM before any worker: 143.0 MB
=== faster_whisper_large_v3_turbo_int8: starting isolated worker process ===
[faster-whisper] 
[faster-whisper] Fetching 7 files:   0%|          | 0/7 [00:00<?, ?it/s]
[faster-whisper] Fetching 7 files: 100%|██████████| 7/7 [00:00<00:00, 636.31it/s]
[faster-whisper]   model loaded in 3236.09 ms
[faster-whisper]   warm-up done (en_01, vi_01)
[faster-whisper]   clause-commit vi_01: 379.5 ms, rtf 0.129
[faster-whisper]   clause-commit vi_02: 398.5 ms, rtf 0.149
[faster-whisper]   clause-commit vi_03: 378.4 ms, rtf 0.132
[faster-whisper]   clause-commit vi_04: 368.0 ms, rtf 0.127
[faster-whisper]   clause-commit vi_05: 391.3 ms, rtf 0.074
[faster-whisper]   clause-commit vi_06: 417.2 ms, rtf 0.086
[faster-whisper]   clause-commit vi_07: 414.5 ms, rtf 0.087
[faster-whisper]   clause-commit vi_08: 422.3 ms, rtf 0.082
[faster-whisper]   clause-commit en_01: 363.9 ms, rtf 0.126
[faster-whisper]   clause-commit en_02: 368.2 ms, rtf 0.143
[faster-whisper]   clause-commit en_03: 372.8 ms, rtf 0.145
[faster-whisper]   clause-commit en_04: 365.6 ms, rtf 0.141
[faster-whisper]   clause-commit en_05: 380.9 ms, rtf 0.080
[faster-whisper]   clause-commit en_06: 393.1 ms, rtf 0.077
[faster-whisper]   clause-commit en_07: 402.4 ms, rtf 0.085
[faster-whisper]   clause-commit en_08: 385.6 ms, rtf 0.077
[faster-whisper]   clause-commit zh_01: 368.0 ms, rtf 0.122
[faster-whisper]   clause-commit zh_02: 373.0 ms, rtf 0.123
[faster-whisper]   clause-commit zh_03: 373.1 ms, rtf 0.143
[faster-whisper]   clause-commit zh_04: 420.4 ms, rtf 0.129
[faster-whisper]   clause-commit zh_05: 408.5 ms, rtf 0.069
[faster-whisper]   clause-commit zh_06: 416.9 ms, rtf 0.095
[faster-whisper]   clause-commit zh_07: 416.2 ms, rtf 0.068
[faster-whisper]   clause-commit zh_08: 424.0 ms, rtf 0.096
[faster-whisper]   streaming vi_01: 7 steps, tail commit 390.1 ms, 9/10 words stable before the final step
[faster-whisper]   streaming vi_02: 6 steps, tail commit 395.6 ms, 8/11 words stable before the final step
[faster-whisper]   streaming vi_03: 6 steps, tail commit 383.1 ms, 5/9 words stable before the final step
[faster-whisper]   streaming vi_04: 7 steps, tail commit 364.5 ms, 6/6 words stable before the final step
[faster-whisper]   streaming vi_05: 12 steps, tail commit 397.0 ms, 14/15 words stable before the final step
[faster-whisper]   streaming vi_06: 11 steps, tail commit 420.5 ms, 16/17 words stable before the final step
[faster-whisper]   streaming vi_07: 10 steps, tail commit 429.4 ms, 16/20 words stable before the final step
[faster-whisper]   streaming vi_08: 11 steps, tail commit 426.4 ms, 16/20 words stable before the final step
[faster-whisper]   streaming en_01: 6 steps, tail commit 373.2 ms, 3/6 words stable before the final step
[faster-whisper]   streaming en_02: 6 steps, tail commit 383.3 ms, 6/8 words stable before the final step
[faster-whisper]   streaming en_03: 6 steps, tail commit 375.7 ms, 8/9 words stable before the final step
[faster-whisper]   streaming en_04: 6 steps, tail commit 388.0 ms, 8/9 words stable before the final step
[faster-whisper]   streaming en_05: 10 steps, tail commit 380.3 ms, 10/13 words stable before the final step
[faster-whisper]   streaming en_06: 11 steps, tail commit 395.8 ms, 15/16 words stable before the final step
[faster-whisper]   streaming en_07: 10 steps, tail commit 425.4 ms, 13/15 words stable before the final step
[faster-whisper]   streaming en_08: 11 steps, tail commit 389.4 ms, 10/10 words stable before the final step
[faster-whisper]   streaming zh_01: 7 steps, tail commit 371.0 ms, 12/15 characters stable before the final step
[faster-whisper]   streaming zh_02: 7 steps, tail commit 383.3 ms, 12/15 characters stable before the final step
[faster-whisper]   streaming zh_03: 6 steps, tail commit 371.9 ms, 10/12 characters stable before the final step
[faster-whisper]   streaming zh_04: 7 steps, tail commit 396.9 ms, 13/17 characters stable before the final step
[faster-whisper]   streaming zh_05: 13 steps, tail commit 415.0 ms, 26/29 characters stable before the final step
[faster-whisper]   streaming zh_06: 10 steps, tail commit 445.4 ms, 14/22 characters stable before the final step
[faster-whisper]   streaming zh_07: 13 steps, tail commit 408.7 ms, 25/28 characters stable before the final step
[faster-whisper]   streaming zh_08: 10 steps, tail commit 426.6 ms, 21/23 characters stable before the final step
[faster-whisper]   stress stress_01_silence: 714.6 ms, phantom=True, text='Thank you.', no_speech_prob=0.0
[faster-whisper]   stress stress_02_hvac_hum: 739.5 ms, phantom=True, text='Thank you.', no_speech_prob=0.0
[faster-whisper]   stress stress_03_keyboard_clicks: 2781.8 ms, phantom=True, text='Thank you.', no_speech_prob=0.0
[faster-whisper]   stress stress_04_hold_chime: 969.7 ms, phantom=True, text='Thank you.', no_speech_prob=0.0
[faster-whisper]   stress stress_05_short_transient: 684.9 ms, phantom=True, text='Thank you.', no_speech_prob=0.0
[faster-whisper]   stress stress_06_speech_pause_gap: 746.0 ms, phantom=True, text="Let's park that for now and take it offline. Can you go back to the previous slide, please?", no_speech_prob=0.0
[faster-whisper]   glossary vi_04: term hits 1 -> 1
[faster-whisper]   glossary vi_05: term hits 1 -> 2
[faster-whisper]   glossary en_05: term hits 1 -> 1
[faster-whisper]   glossary en_06: term hits 1 -> 1
[faster-whisper]   glossary zh_05: term hits 1 -> 1
[faster-whisper]   worker faster-whisper finished with status 'ok'
=== faster_whisper_large_v3_turbo_int8: ok | VRAM after worker 143.0 MB (baseline 143.0 MB, released=True) ===
=== qwen3_asr_0_6b: starting isolated worker process ===
[qwen3-asr]   HF Qwen/Qwen3-ASR-0.6B @ 5eb144179a02acc5e5ba31e748d22b0cf3e303b0: 10 files, .gitattributes (0.00 MB), README.md (0.06 MB), chat_template.json (0.00 MB), config.json (0.01 MB), generation_config.json (0.00 MB), merges.txt (1.67 MB), model.safetensors (1876.09 MB), preprocessor_config.json (0.00 MB), tokenizer_config.json (0.01 MB), vocab.json (2.78 MB)
[qwen3-asr]   D:\BTL\.venv\Scripts\python.exe -m pip install --dry-run --only-binary=:all: qwen-asr -> exit 0
[qwen3-asr]   Would install Cython-3.3.2 Flask-3.1.3 Jinja2-3.1.6 MarkupSafe-3.0.4 Werkzeug-3.1.9 accelerate-1.12.0 blinker-1.9.0 brotli-1.2.1 charset-normalizer-3.5.3 cloudpickle-3.1.3 decorator-5.3.2 dyNET38-2.2 gradio-6.17.3 gradio_client-2.5.0 groovy-0.1.2 hf-gradio-0.4.1 huggingface_hub-0.36.2 itsdangerous-2.2.0 joblib-1.6.0 lazy-loader-0.6 librosa-1.0.1 llvmlite-0.50.0 markdown-it-py-4.3.0 mdurl-0.1.2 mpmath-1.3.0 msgpack-1.2.4 nagisa-0.2.11 narwhals-2.31.0 networkx-3.7 numba-0.68.1 orjson-3.13.0 pandas-3.1.2 pillow-12.3.0 platformdirs-4.14.10 pooch-1.9.0 pydub-0.25.1 python-dateutil-4.0.0 python-multipart-0.0.34 pytz-2026.6 qwen-asr-0.0.6 qwen-omni-utils-0.0.9 regex-2026.12.10 requests-2.34.2 rich-15.0.0 safehttpx-0.1.7 safetensors-0.8.0 scikit-learn-1.10.0 semantic-version-2.10.0 setuptools-84.2.1 shellingham-1.5.4 six-1.17.0 sox-1.4.1 soxr-1.2.0 soynlp-0.0.493 sympy-1.14.0 threadpoolctl-3.8.0 tokenizers-0.22.2 tomlkit-0.14.0 torch-2.15.0 transformers-4.57.6 typer-0.29.3 tzdata-2026.6 urllib3-2.8.0
[qwen3-asr]   torch wheel for cp312/win_amd64: torch-2.15.0-cp312-cp312-win_amd64.whl; CUDA requirements active on Windows: 0
[qwen3-asr]   vLLM 0.14.0: 3 PyPI files, Windows wheels 0
[qwen3-asr] Warning: You are sending unauthenticated requests to the HF Hub. Please set a HF_TOKEN to enable higher rate limits and faster downloads.
[qwen3-asr]   model card: Currently, streaming inference is only available with the vLLM backend.
[qwen3-asr]   blocker: streaming inference needs the vLLM backend (model card: "Currently, streaming inference is only available with the vLLM backend."), but the optional extra `vllm==0.14.0; extra == "vllm"` resolves to 3 PyPI file(s) and none is a Windows wheel
[qwen3-asr]   blocker: the only torch-2.15.0-cp312-cp312-win_amd64.whl wheel pip can choose is CPU-only: its CUDA requirements are declared for platform_system == 'Linux' only, so no real-GPU NVML measurement is possible from a wheel-only install
[qwen3-asr]   blocker: installing qwen-asr==0.0.6 into the shared project .venv is not a clean add-on: pip plans 63 packages and would downgrade 2 already-installed package(s) (huggingface-hub 2.7.0 -> 0.36.2 (downgrade), tokenizers 0.23.3 -> 0.22.2 (downgrade)); huggingface-hub (`huggingface-hub>=0.26.0`) is declared in backend/requirements.txt; the downgrade comes from transformers==4.57.6 requiring huggingface-hub<1.0,>=0.34.0 while this environment runs huggingface-hub 2.7.0
[qwen3-asr]   worker qwen3-asr finished with status 'skipped_incompatible'
=== qwen3_asr_0_6b: skipped_incompatible | VRAM after worker 143.0 MB (baseline 143.0 MB, released=True) ===

ASR benchmark written -> benchmarks/asr_benchmark.json
GPU: NVIDIA GeForce RTX 3050 6GB Laptop GPU
faster_whisper_large_v3_turbo_int8: status ok | VI WER 0.0951 | EN WER 0.027 | ZH CER 0.0223 | clause p50/p95 388/422 ms | mean RTF 0.1077
  short clauses 373/408 ms | balanced 412/423 ms | tail commit 393/429 ms (SLA <= 300 ms: p50 False, p95 False) | partial step median 370.82 ms
  first stable partial (simulated clock) 1320/1730 ms | stable before the final (end-of-audio) decode: 82.5% (final flush revised an earlier commit on 1 clips)
  VRAM baseline 143.0 MB, peak 1481.53 MB, delta 1338.53 MB (<= 1700 MB ASR ceiling: True) | phantom outputs 5/5 (unguarded 5) | glossary hits 5 -> 6 of 6
qwen3_asr_0_6b: skipped_incompatible - streaming inference needs the vLLM backend (model card: "Currently, streaming inference is only available with the vLLM backend."), but the optional extra `vllm==0.14.0; extra == "vllm"` resolves to 3 PyPI file(s) and none is a Windows wheel | the only torch-2.15.0-cp312-cp312-win_amd64.whl wheel pip can choose is CPU-only: its CUDA requirements are declared for platform_system == 'Linux' only, so
recommended_candidate: faster_whisper_large_v3_turbo_int8
EXIT CODE: 0
```

### Command 2 — In phần tổng hợp của `benchmarks/asr_benchmark.json`

```powershell
D:\BTL\.venv\Scripts\python.exe -c "import json, pathlib; d=json.loads(pathlib.Path(r'D:\BTL\benchmarks\asr_benchmark.json').read_text(encoding='utf-8')); print(json.dumps({k: v for k, v in d.items() if k != 'candidates'}, indent=2)); print(json.dumps({c: {k: v for k, v in cv.items() if k != 'per_clip'} for c, cv in d['candidates'].items()}, indent=2))"
```

- **Exit Code:** `0`

```text
PSVersion: 5.1.26100.9818
Started: 2026-12-12 15:19:36 +07:00
{
  "timestamp": "2026-12-12T15:19:34+07:00",
  "gpu": "NVIDIA GeForce RTX 3050 6GB Laptop GPU",
  "asr_vram_budget_mb": 1700.0,
  "system_vram_budget_mb": 4800.0,
  "manifest": "benchmarks/golden_manifest.json",
  "benchmark_script_sha256": "148855861c899af6b600d6bca4b5ff737d269253fdb5d062119aea15527da003",
  "parent_baseline_vram_mb": 143.0,
  "comparison_summary": {
    "recommended_candidate": "faster_whisper_large_v3_turbo_int8",
    "rationale": "Candidate A (faster-whisper large-v3-turbo INT8, CUDA) is the only candidate measured on this GPU: VI WER 0.0951, EN WER 0.0270, ZH CER 0.0223; clause-commit p50/p95 373/408 ms (short clauses) and 412/423 ms (balanced sentences), mean RTF 0.108; VRAM delta 1339 MB (within the 1700 MB ASR ceiling). Streaming (LocalAgreement-2, 480 ms steps): tail-commit p50/p95 393/429 ms, above the 300 ms ASR stage SLA at p95; 82.5% of the final tokens are already committed before the final (end-of-audio) decode, first stable partial after 1320 ms p50 on the simulated clock. Stress: 5/5 no-speech clips still emit text with the engine's own guards, so a VAD gate in front of ASR is mandatory. Glossary biasing (initial_prompt + hotwords): term hit rate 0.8333 -> 1.0000 on 6 expected terms. The measured tail-commit cost must be reconciled with the latency budget before the model lock-in. Candidate B (Qwen3-ASR-0.6B): skipped_incompatible - streaming inference needs the vLLM backend (model card: \"Currently, streaming inference is only available with the vLLM backend.\"), but the optional extra `vllm==0.14.0; extra == \"vllm\"` resolves to 3 PyPI file(s) and none is a Windows wheel | the only torch-2.15.0-cp312-cp312-win_amd64.whl wheel pip can choose is CPU-only: its CUDA requirements are declared for platform_system == 'Linux' only, so no real-GPU NVML measurement is possible from a wheel-only install | installing qwen-asr==0.0.6 into the shared project .venv is not a clean add-on: pip plans 63 packages and would downgrade 2 already-installed package(s) (huggingface-hub 2.7.0 -> 0.36.2 (downgrade), tokenizers 0.23.3 -> 0.22.2 (downgrade)); huggingface-hub (`huggingface-hub>=0.26.0`) is declared in backend/requirements.txt; the downgrade comes from transformers==4.57.6 requiring huggingface-hub<1.0,>=0.34.0 while this environment runs huggingface-hub 2.7.0. Every figure comes from benchmarks/asr_benchmark.json; the model lock-in is Gemini Neon's decision."
  }
}
{
  "faster_whisper_large_v3_turbo_int8": {
    "status": "ok",
    "engine": "faster-whisper",
    "engine_version": "1.2.1",
    "ctranslate2_version": "4.9.2",
    "device": "cuda",
    "compute_type": "int8",
    "decode_options": {
      "beam_size": 1,
      "vad_filter": false,
      "condition_on_previous_text": false,
      "language": "clip.source_lang on speech clips, None on stress clips",
      "temperature": [
        0.0,
        0.2,
        0.4,
        0.6,
        0.8,
        1.0
      ],
      "no_speech_threshold": 0.6,
      "log_prob_threshold": -1.0,
      "compression_ratio_threshold": 2.4,
      "hallucination_silence_threshold": null,
      "word_timestamps": false
    },
    "warmup_clip_ids": [
      "en_01",
      "vi_01"
    ],
    "streaming_step_ms": 480,
    "model_repo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
    "model_revision": "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf",
    "model_path": "models/asr/faster-whisper-large-v3-turbo",
    "model_files": [
      {
        "name": "config.json",
        "size_bytes": 2263,
        "sha256": null
      },
      {
        "name": "model.bin",
        "size_bytes": 1617884929,
        "sha256": "e76620f83d5f5b69efd3d87e3dc180c1bd21df9fbebacfd4335e5e1efcc018da"
      },
      {
        "name": "preprocessor_config.json",
        "size_bytes": 340,
        "sha256": null
      },
      {
        "name": "tokenizer.json",
        "size_bytes": 2710337,
        "sha256": null
      },
      {
        "name": "vocabulary.json",
        "size_bytes": 1068114,
        "sha256": null
      }
    ],
    "model_sha256_verified": true,
    "model_source": "huggingface_hub.snapshot_download",
    "load_time_ms": 3236.09,
    "clause_commit": {
      "clip_count": 24,
      "vi_mean_wer": 0.0951,
      "en_mean_wer": 0.027,
      "zh_mean_cer": 0.0223,
      "vi_mean_cer": 0.0868,
      "en_mean_cer": 0.0282,
      "short_clause_latency": {
        "count": 12,
        "min_ms": 363.95,
        "mean_ms": 377.4783333333333,
        "p50_ms": 372.9,
        "p95_ms": 408.37199999999996,
        "max_ms": 420.45
      },
      "balanced_sentence_latency": {
        "count": 12,
        "min_ms": 380.88,
        "mean_ms": 406.0758333333333,
        "p50_ms": 411.53499999999997,
        "p95_ms": 423.06199999999995,
        "max_ms": 424.03
      },
      "overall_latency": {
        "count": 24,
        "min_ms": 363.95,
        "mean_ms": 391.77708333333334,
        "p50_ms": 388.44,
        "p95_ms": 421.99699999999996,
        "max_ms": 424.03
      },
      "latency_by_language": {
        "vi": {
          "count": 8,
          "min_ms": 368.04,
          "mean_ms": 396.22875,
          "p50_ms": 394.905,
          "p95_ms": 420.4955,
          "max_ms": 422.27
        },
        "en": {
          "count": 8,
          "min_ms": 363.95,
          "mean_ms": 379.065,
          "p50_ms": 376.84000000000003,
          "p95_ms": 399.1155,
          "max_ms": 402.36
        },
        "zh": {
          "count": 8,
          "min_ms": 368.01,
          "mean_ms": 400.0375,
          "p50_ms": 412.39,
          "p95_ms": 422.777,
          "max_ms": 424.03
        }
      },
      "mean_rtf": 0.1077
    },
    "streaming_local_agreement": {
      "step_ms": 480,
      "agreement_window": 2,
      "clip_count": 24,
      "first_partial_step_ms": 370.82,
      "partial_step_latency": {
        "count": 185,
        "min_ms": 343.6,
        "mean_ms": 378.7072972972973,
        "p50_ms": 370.82,
        "p95_ms": 417.912,
        "max_ms": 794.93
      },
      "tail_commit_latency": {
        "count": 24,
        "min_ms": 364.48,
        "mean_ms": 397.3533333333333,
        "p50_ms": 392.85,
        "p95_ms": 428.99100000000004,
        "max_ms": 445.4
      },
      "tail_commit_sla_ms": 300.0,
      "tail_commit_p50_within_sla": false,
      "tail_commit_p95_within_sla": false,
      "first_commit_latency": {
        "count": 24,
        "min_ms": 1307.13,
        "mean_ms": 1359.5562499999999,
        "p50_ms": 1320.1399999999999,
        "p95_ms": 1730.1515000000006,
        "max_ms": 1805.61
      },
      "mean_committed_fraction_before_flush": 0.9905,
      "mean_committed_fraction_before_final_step": 0.8248,
      "flush_revised_commit_count": 1,
      "streaming_vi_wer": 0.0951,
      "streaming_en_wer": 0.027,
      "streaming_zh_cer": 0.0223
    },
    "stress_clips": {
      "language_mode": "auto (language=None)",
      "guarded_thresholds": {
        "no_speech_threshold": 0.6,
        "log_prob_threshold": -1.0,
        "compression_ratio_threshold": 2.4
      },
      "unguarded_thresholds": {
        "no_speech_threshold": 1.0,
        "log_prob_threshold": -10.0,
        "compression_ratio_threshold": 10.0
      },
      "no_speech_clip_count": 5,
      "phantom_output_count": 5,
      "phantom_clip_ids": [
        "stress_01_silence",
        "stress_02_hvac_hum",
        "stress_03_keyboard_clicks",
        "stress_04_hold_chime",
        "stress_05_short_transient"
      ],
      "phantom_rate": 1.0,
      "unguarded_phantom_output_count": 5
    },
    "glossary_probe": {
      "initial_prompt": "Kubernetes, API gateway, SLA, production",
      "hotwords": "Kubernetes API gateway SLA production",
      "terms": [
        "Kubernetes",
        "API gateway",
        "SLA"
      ],
      "clip_count": 5,
      "term_opportunities": 6,
      "term_hits_before": 5,
      "term_hits_after": 6,
      "term_hit_rate_before": 0.8333,
      "term_hit_rate_after": 1.0,
      "wer_by_language": {
        "baseline": {
          "en": 0.0312,
          "vi": 0.1916
        },
        "prompted": {
          "en": 0.0312,
          "vi": 0.1583
        }
      },
      "cer_by_language": {
        "baseline": {
          "en": 0.0238,
          "vi": 0.1684,
          "zh": 0.0
        },
        "prompted": {
          "en": 0.0238,
          "vi": 0.1549,
          "zh": 0.0
        }
      }
    },
    "resources": {
      "baseline_vram_mb": 143.0,
      "peak_vram_mb": 1481.53,
      "delta_vram_mb": 1338.53,
      "asr_vram_budget_mb": 1700.0,
      "within_asr_budget": true,
      "system_vram_budget_mb": 4800.0,
      "within_system_budget": true,
      "samples": 2187,
      "sample_interval_s": 0.05,
      "avg_cpu_percent": 25.43,
      "peak_cpu_percent": 100.0,
      "gpu_name": "NVIDIA GeForce RTX 3050 6GB Laptop GPU"
    },
    "process_isolation": {
      "isolated_subprocess": true,
      "exit_code": 0,
      "timed_out": false,
      "wall_ms": 112203.8,
      "log_lines": 65,
      "parent_baseline_vram_mb": 143.0,
      "settled_vram_mb": 143.0,
      "returned_to_baseline": true
    }
  },
  "qwen3_asr_0_6b": {
    "status": "skipped_incompatible",
    "model_repo": "Qwen/Qwen3-ASR-0.6B",
    "model_revision": "5eb144179a02acc5e5ba31e748d22b0cf3e303b0",
    "model_files": [
      {
        "name": ".gitattributes",
        "size_bytes": 1519
      },
      {
        "name": "README.md",
        "size_bytes": 57456
      },
      {
        "name": "chat_template.json",
        "size_bytes": 1161
      },
      {
        "name": "config.json",
        "size_bytes": 6193
      },
      {
        "name": "generation_config.json",
        "size_bytes": 142
      },
      {
        "name": "merges.txt",
        "size_bytes": 1671853
      },
      {
        "name": "model.safetensors",
        "size_bytes": 1876091704
      },
      {
        "name": "preprocessor_config.json",
        "size_bytes": 330
      },
      {
        "name": "tokenizer_config.json",
        "size_bytes": 12487
      },
      {
        "name": "vocab.json",
        "size_bytes": 2776833
      }
    ],
    "runtime_package": "qwen-asr==0.0.6",
    "reason": "streaming inference needs the vLLM backend (model card: \"Currently, streaming inference is only available with the vLLM backend.\"), but the optional extra `vllm==0.14.0; extra == \"vllm\"` resolves to 3 PyPI file(s) and none is a Windows wheel | the only torch-2.15.0-cp312-cp312-win_amd64.whl wheel pip can choose is CPU-only: its CUDA requirements are declared for platform_system == 'Linux' only, so no real-GPU NVML measurement is possible from a wheel-only install | installing qwen-asr==0.0.6 into the shared project .venv is not a clean add-on: pip plans 63 packages and would downgrade 2 already-installed package(s) (huggingface-hub 2.7.0 -> 0.36.2 (downgrade), tokenizers 0.23.3 -> 0.22.2 (downgrade)); huggingface-hub (`huggingface-hub>=0.26.0`) is declared in backend/requirements.txt; the downgrade comes from transformers==4.57.6 requiring huggingface-hub<1.0,>=0.34.0 while this environment runs huggingface-hub 2.7.0",
    "probe_evidence": "[1] HF Qwen/Qwen3-ASR-0.6B @ 5eb144179a02acc5e5ba31e748d22b0cf3e303b0: .gitattributes 0.00 MB, README.md 0.06 MB, chat_template.json 0.00 MB, config.json 0.01 MB, generation_config.json 0.00 MB, merges.txt 1.67 MB, model.safetensors 1876.09 MB, preprocessor_config.json 0.00 MB, tokenizer_config.json 0.01 MB, vocab.json 2.78 MB\n[2] PyPI qwen-asr 0.0.6 requires: transformers==4.57.6, nagisa==0.2.11, soynlp==0.0.493, accelerate==1.12.0, qwen-omni-utils, librosa, soundfile, sox, gradio, flask, pytz\n[3] transformers==4.57.6 requires huggingface-hub<1.0,>=0.34.0 (installed huggingface-hub: 2.7.0)\n[4] `D:\\BTL\\.venv\\Scripts\\python.exe -m pip install --dry-run --only-binary=:all: qwen-asr` -> exit 0; Would install Cython-3.3.2 Flask-3.1.3 Jinja2-3.1.6 MarkupSafe-3.0.4 Werkzeug-3.1.9 accelerate-1.12.0 blinker-1.9.0 brotli-1.2.1 charset-normalizer-3.5.3 cloudpickle-3.1.3 decorator-5.3.2 dyNET38-2.2 gradio-6.17.3 gradio_client-2.5.0 groovy-0.1.2 hf-gradio-0.4.1 huggingface_hub-0.36.2 itsdangerous-2.2.0 joblib-1.6.0 lazy-loader-0.6 librosa-1.0.1 llvmlite-0.50.0 markdown-it-py-4.3.0 mdurl-0.1.2 mpmath-1.3.0 msgpack-1.2.4 nagisa-0.2.11 narwhals-2.31.0 networkx-3.7 numba-0.68.1 orjson-3.13.0 pandas-3.1.2 pillow-12.3.0 platformdirs-4.14.10 pooch-1.9.0 pydub-0.25.1 python-dateutil-4.0.0 python-multipart-0.0.34 pytz-2026.6 qwen-asr-0.0.6 qwen-omni-utils-0.0.9 regex-2026.12.10 requests-2.34.2 rich-15.0.0 safehttpx-0.1.7 safetensors-0.8.0 scikit-learn-1.10.0 semantic-version-2.10.0 setuptools-84.2.1 shellingham-1.5.4 six-1.17.0 sox-1.4.1 soxr-1.2.0 soynlp-0.0.493 sympy-1.14.0 threadpoolctl-3.8.0 tokenizers-0.22.2 tomlkit-0.14.0 torch-2.15.0 transformers-4.57.6 typer-0.29.3 tzdata-2026.6 urllib3-2.8.0\n[5] torch torch-2.15.0-cp312-cp312-win_amd64.whl (126738207 bytes); CUDA requirements: cuda-toolkit[cublas,cudart,cufft,cufile,cupti,cusolver,cusparse,nvjitlink,nvrtc,nvtx]==13.2.2; platform_system == \"Linux\"; cuda-bindings<14,>=13.0.3; platform_system == \"Linux\" and python_version < \"3.15\"; nvidia-cudnn-cu13==9.26.0.51; platform_system == \"Linux\"; nvidia-cusparselt-cu13==0.8.1; platform_system == \"Linux\"; nvidia-nccl-cu13==2.30.7; platform_system == \"Linux\"; nvidia-nvshmem-cu13==3.7.2; platform_system == \"Linux\"; triton~=3.9.0; platform_system == \"Linux\" and python_version < \"3.16\"\n[6] PyPI vllm 0.14.0: 3 file(s) ['vllm-0.14.0-cp38-abi3-manylinux_2_31_aarch64.whl', 'vllm-0.14.0-cp38-abi3-manylinux_2_31_x86_64.whl', 'vllm-0.14.0.tar.gz']; Windows wheels: none\n[7] Model card: Currently, streaming inference is only available with the vLLM backend.\n[8] backend/requirements.txt declares: huggingface-hub (`huggingface-hub>=0.26.0`)",
    "probe": {
      "pip_dry_run": {
        "command": "D:\\BTL\\.venv\\Scripts\\python.exe -m pip install --dry-run --only-binary=:all: qwen-asr",
        "exit_code": 0,
        "would_install_line": "Would install Cython-3.3.2 Flask-3.1.3 Jinja2-3.1.6 MarkupSafe-3.0.4 Werkzeug-3.1.9 accelerate-1.12.0 blinker-1.9.0 brotli-1.2.1 charset-normalizer-3.5.3 cloudpickle-3.1.3 decorator-5.3.2 dyNET38-2.2 gradio-6.17.3 gradio_client-2.5.0 groovy-0.1.2 hf-gradio-0.4.1 huggingface_hub-0.36.2 itsdangerous-2.2.0 joblib-1.6.0 lazy-loader-0.6 librosa-1.0.1 llvmlite-0.50.0 markdown-it-py-4.3.0 mdurl-0.1.2 mpmath-1.3.0 msgpack-1.2.4 nagisa-0.2.11 narwhals-2.31.0 networkx-3.7 numba-0.68.1 orjson-3.13.0 pandas-3.1.2 pillow-12.3.0 platformdirs-4.14.10 pooch-1.9.0 pydub-0.25.1 python-dateutil-4.0.0 python-multipart-0.0.34 pytz-2026.6 qwen-asr-0.0.6 qwen-omni-utils-0.0.9 regex-2026.12.10 requests-2.34.2 rich-15.0.0 safehttpx-0.1.7 safetensors-0.8.0 scikit-learn-1.10.0 semantic-version-2.10.0 setuptools-84.2.1 shellingham-1.5.4 six-1.17.0 sox-1.4.1 soxr-1.2.0 soynlp-0.0.493 sympy-1.14.0 threadpoolctl-3.8.0 tokenizers-0.22.2 tomlkit-0.14.0 torch-2.15.0 transformers-4.57.6 typer-0.29.3 tzdata-2026.6 urllib3-2.8.0",
        "output_tail": [
          "Requirement already satisfied: pycparser in .\\.venv\\Lib\\site-packages (from cffi>=1.0->soundfile->qwen-asr) (3.12)",
          "Requirement already satisfied: av in .\\.venv\\Lib\\site-packages (from qwen-omni-utils->qwen-asr) (19.0.2)",
          "Would install Cython-3.3.2 Flask-3.1.3 Jinja2-3.1.6 MarkupSafe-3.0.4 Werkzeug-3.1.9 accelerate-1.12.0 blinker-1.9.0 brotli-1.2.1 charset-normalizer-3.5.3 cloudpickle-3.1.3 decorator-5.3.2 dyNET38-2.2 gradio-6.17.3 gradio_client-2.5.0 groovy-0.1.2 hf-gradio-0.4.1 huggingface_hub-0.36.2 itsdangerous-2.2.0 joblib-1.6.0 lazy-loader-0.6 librosa-1.0.1 llvmlite-0.50.0 markdown-it-py-4.3.0 mdurl-0.1.2 mpmath-1.3.0 msgpack-1.2.4 nagisa-0.2.11 narwhals-2.31.0 networkx-3.7 numba-0.68.1 orjson-3.13.0 pandas-3.1.2 pillow-12.3.0 platformdirs-4.14.10 pooch-1.9.0 pydub-0.25.1 python-dateutil-4.0.0 python-multipart-0.0.34 pytz-2026.6 qwen-asr-0.0.6 qwen-omni-utils-0.0.9 regex-2026.12.10 requests-2.34.2 rich-15.0.0 safehttpx-0.1.7 safetensors-0.8.0 scikit-learn-1.10.0 semantic-version-2.10.0 setuptools-84.2.1 shellingham-1.5.4 six-1.17.0 sox-1.4.1 soxr-1.2.0 soynlp-0.0.493 sympy-1.14.0 threadpoolctl-3.8.0 tokenizers-0.22.2 tomlkit-0.14.0 torch-2.15.0 transformers-4.57.6 typer-0.29.3 tzdata-2026.6 urllib3-2.8.0"
        ]
      },
      "planned_packages": 63,
      "would_replace": [
        {
          "name": "huggingface-hub",
          "installed": "2.7.0",
          "planned": "0.36.2",
          "direction": "downgrade"
        },
        {
          "name": "tokenizers",
          "installed": "0.23.3",
          "planned": "0.22.2",
          "direction": "downgrade"
        }
      ],
      "torch": {
        "wheel": "torch-2.15.0-cp312-cp312-win_amd64.whl",
        "size_bytes": 126738207,
        "cuda_requirements": [
          "cuda-toolkit[cublas,cudart,cufft,cufile,cupti,cusolver,cusparse,nvjitlink,nvrtc,nvtx]==13.2.2; platform_system == \"Linux\"",
          "cuda-bindings<14,>=13.0.3; platform_system == \"Linux\" and python_version < \"3.15\"",
          "nvidia-cudnn-cu13==9.26.0.51; platform_system == \"Linux\"",
          "nvidia-cusparselt-cu13==0.8.1; platform_system == \"Linux\"",
          "nvidia-nccl-cu13==2.30.7; platform_system == \"Linux\"",
          "nvidia-nvshmem-cu13==3.7.2; platform_system == \"Linux\"",
          "triton~=3.9.0; platform_system == \"Linux\" and python_version < \"3.16\""
        ],
        "cuda_requirements_on_this_platform": [],
        "cuda_enabled": false
      },
      "vllm_requirement": "vllm==0.14.0; extra == \"vllm\"",
      "vllm_files": [
        "vllm-0.14.0-cp38-abi3-manylinux_2_31_aarch64.whl",
        "vllm-0.14.0-cp38-abi3-manylinux_2_31_x86_64.whl",
        "vllm-0.14.0.tar.gz"
      ],
      "vllm_windows_wheels": [],
      "requirements": [
        "transformers==4.57.6",
        "nagisa==0.2.11",
        "soynlp==0.0.493",
        "accelerate==1.12.0",
        "qwen-omni-utils",
        "librosa",
        "soundfile",
        "sox",
        "gradio",
        "flask",
        "pytz"
      ],
      "huggingface_hub_requirement": "huggingface-hub<1.0,>=0.34.0",
      "downgraded_packages_declared_in_backend": [
        "huggingface-hub (`huggingface-hub>=0.26.0`)"
      ]
    },
    "process_isolation": {
      "isolated_subprocess": true,
      "exit_code": 0,
      "timed_out": false,
      "wall_ms": 14553.1,
      "log_lines": 11,
      "parent_baseline_vram_mb": 143.0,
      "settled_vram_mb": 143.0,
      "returned_to_baseline": true
    }
  }
}
EXIT CODE: 0
```

### Command 3 — `pytest` trên test ASR mới + harness + toolchain

```powershell
D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests\test_bench_asr.py D:\BTL\tests\test_benchmark_harness.py D:\BTL\tests\test_toolchain_setup.py -v
```

- **Exit Code:** `0` — 284 passed trong 11.33 s, không có fail/error/skip (`test_bench_asr.py` 110, `test_benchmark_harness.py` 151, `test_toolchain_setup.py` 23).

```text
PSVersion: 5.1.26100.9818
Started: 2026-12-12 15:28:16 +07:00
============================= test session starts =============================
platform win32 -- Python 3.12.10, pytest-9.2.0, pluggy-1.7.0 -- D:\BTL\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: D:\BTL\backend
configfile: pyproject.toml
plugins: anyio-4.16.0, asyncio-1.5.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collecting ... collected 284 items

backend::test_local_agreement_commits_the_common_prefix_of_two_consecutive_decodes[en-hypotheses0-expected0] PASSED [  0%]
backend::test_local_agreement_commits_the_common_prefix_of_two_consecutive_decodes[vi-hypotheses1-expected1] PASSED [  0%]
backend::test_local_agreement_commits_the_common_prefix_of_two_consecutive_decodes[zh-hypotheses2-expected2] PASSED [  1%]
backend::test_local_agreement_committed_prefix_never_shrinks PASSED      [  1%]
backend::test_local_agreement_flush_commits_the_tail_of_the_latest_hypothesis PASSED [  1%]
backend::test_local_agreement_ignores_letter_case_and_punctuation_around_tokens PASSED [  2%]
backend::test_local_agreement_rejects_a_window_below_two[1] PASSED       [  2%]
backend::test_local_agreement_rejects_a_window_below_two[0] PASSED       [  2%]
backend::test_local_agreement_rejects_a_window_below_two[-2] PASSED      [  3%]
backend::test_local_agreement_with_window_three_needs_three_agreeing_decodes PASSED [  3%]
backend::test_local_agreement_reports_its_token_unit_and_count[zh-character-\u4f60\u597d \u4e16\u754c-4] PASSED [  3%]
backend::test_local_agreement_reports_its_token_unit_and_count[zh-CN-character-\u4f60\u597d-2] PASSED [  4%]
backend::test_local_agreement_reports_its_token_unit_and_count[vi-word-xin ch\xe0o  b\u1ea1n-3] PASSED [  4%]
backend::test_local_agreement_reports_its_token_unit_and_count[en-word-good morning-2] PASSED [  4%]
backend::test_glossary_matches_kubernetes_case_insensitively[kubernetes] PASSED [  5%]
backend::test_glossary_matches_kubernetes_case_insensitively[KUBERNETES] PASSED [  5%]
backend::test_glossary_matches_kubernetes_case_insensitively[the Kubernetes cluster] PASSED [  5%]
backend::test_glossary_matches_kubernetes_case_insensitively[Kubernetes-native operator] PASSED [  6%]
backend::test_glossary_matches_api_gateway_case_insensitively[api gateway] PASSED [  6%]
backend::test_glossary_matches_api_gateway_case_insensitively[API Gateway] PASSED [  7%]
backend::test_glossary_matches_api_gateway_case_insensitively[API    GATEWAY] PASSED [  7%]
backend::test_glossary_matches_api_gateway_case_insensitively[c\u1eadp nh\u1eadt API gateway tr\u01b0\u1edbc] PASSED [  7%]
backend::test_glossary_matches_api_gateway_case_insensitively[\uff21\uff30\uff29 gateway] PASSED [  8%]
backend::test_glossary_matches_the_chinese_variant_of_api_gateway PASSED [  8%]
backend::test_glossary_matches_sla_case_insensitively[sla] PASSED        [  8%]
backend::test_glossary_matches_sla_case_insensitively[SLA] PASSED        [  9%]
backend::test_glossary_matches_sla_case_insensitively[hit the SLA,] PASSED [  9%]
backend::test_glossary_matches_sla_case_insensitively[Sla: 99%] PASSED   [  9%]
backend::test_glossary_does_not_match_inside_a_longer_word[slate and slacks-SLA] PASSED [ 10%]
backend::test_glossary_does_not_match_inside_a_longer_word[the apis-API gateway] PASSED [ 10%]
backend::test_glossary_does_not_match_inside_a_longer_word[api gateways-API gateway] PASSED [ 10%]
backend::test_glossary_does_not_match_inside_a_longer_word[kubernetesless-Kubernetes] PASSED [ 11%]
backend::test_glossary_does_not_match_inside_a_longer_word[API gatewayy-API gateway] PASSED [ 11%]
backend::test_glossary_does_not_match_inside_a_longer_word[SLAS-SLA] PASSED [ 11%]
backend::test_glossary_reports_every_term_in_one_text PASSED             [ 12%]
backend::test_stress_analyzer_counts_phantom_outputs_on_the_no_speech_clips_only PASSED [ 12%]
backend::test_stress_analyzer_ignores_speech_on_the_pause_gap_control_clip PASSED [ 13%]
backend::test_stress_analyzer_can_read_an_alternative_text_key[emitted_text] PASSED [ 13%]
backend::test_stress_analyzer_can_read_an_alternative_text_key[unguarded_text] PASSED [ 13%]
backend::test_stress_analyzer_rejects_results_that_miss_a_no_speech_clip PASSED [ 14%]
backend::test_parse_would_install_reads_every_name_version_pair PASSED   [ 14%]
backend::test_parse_would_install_returns_no_plan_for_an_empty_or_failed_output PASSED [ 14%]
backend::test_find_replacements_lists_only_installed_packages_whose_version_would_change PASSED [ 15%]
backend::test_find_replacements_reports_an_upgrade_and_ignores_a_local_version_suffix PASSED [ 15%]
backend::test_requirement_pin_drops_the_environment_marker PASSED        [ 15%]
backend::test_requirements_txt_entries_reads_the_real_backend_requirements PASSED [ 16%]
backend::test_torch_wheel_facts_reports_a_cpu_only_windows_wheel PASSED  [ 16%]
backend::test_torch_wheel_facts_sees_cuda_requirements_that_apply_on_windows PASSED [ 16%]
backend::test_torch_wheel_facts_reports_no_wheel_for_another_python_or_platform PASSED [ 17%]
backend::test_pip_dry_run_never_installs_anything PASSED                 [ 17%]
backend::test_engine_decode_options_reads_the_defaults_of_the_installed_engine PASSED [ 17%]
backend::test_engine_decode_options_rejects_a_transcribe_without_the_expected_options PASSED [ 18%]
backend::test_summarize_clause_commit_aggregates_by_language_and_style PASSED [ 18%]
backend::test_summarize_clause_commit_rejects_incomplete_clip_sets PASSED [ 19%]
backend::test_summarize_streaming_reports_tail_commit_cost_sla_flags_and_committed_share PASSED [ 19%]
backend::test_summarize_streaming_counts_revised_commits_and_missing_first_commits PASSED [ 19%]
backend::test_summarize_glossary_probe_computes_the_exact_term_hit_rates PASSED [ 20%]
backend::test_summarize_glossary_probe_rejects_a_probe_without_any_expected_term PASSED [ 20%]
backend::test_summarize_resources_compares_against_the_asr_and_the_system_ceiling PASSED [ 20%]
backend::test_comparison_summary_names_the_measured_candidate_and_the_skipped_one PASSED [ 21%]
backend::test_comparison_summary_recommends_nothing_when_candidate_a_did_not_complete PASSED [ 21%]
backend::test_schema_validation_accepts_a_complete_consistent_result PASSED [ 21%]
backend::test_schema_validation_checks_a_single_candidate_result_only_when_asked_to PASSED [ 22%]
backend::test_schema_validation_accepts_a_measured_candidate_b PASSED    [ 22%]
backend::test_hoist_per_clip_keeps_aggregates_and_moves_the_rows_to_one_key PASSED [ 22%]
backend::test_schema_validation_rejects_broken_results[_nan_wer-vi_mean_wer] PASSED [ 23%]
backend::test_schema_validation_rejects_broken_results[_drop_candidate_b-candidates is missing] PASSED [ 23%]
backend::test_schema_validation_rejects_broken_results[_break_candidate_a-expected 'ok'] PASSED [ 23%]
backend::test_schema_validation_rejects_broken_results[_zero_vram_delta-real NVML peak] PASSED [ 24%]
backend::test_schema_validation_rejects_broken_results[_numeric_chinese_wer-scored by CER] PASSED [ 24%]
backend::test_schema_validation_rejects_broken_results[_wrong_phantom_count-phantom_output_count] PASSED [ 25%]
backend::test_schema_validation_rejects_broken_results[_wrong_sla_flag-tail_commit_p95_within_sla] PASSED [ 25%]
backend::test_schema_validation_rejects_broken_results[_short_revision-40-hex commit SHA] PASSED [ 25%]
backend::test_schema_validation_rejects_broken_results[_short_clip_list-24 distinct speech clips] PASSED [ 26%]
backend::test_schema_validation_rejects_broken_results[_empty_candidate_b_reason-non-empty, factual text] PASSED [ 26%]
backend::test_schema_validation_rejects_broken_results[_bad_fingerprint-64-hex digest] PASSED [ 26%]
backend::test_schema_validation_rejects_broken_results[_drop_top_level_key-Missing top-level key] PASSED [ 27%]
backend::test_schema_validation_rejects_broken_results[_unknown_candidate_b_status-'ok' or 'skipped_incompatible'] PASSED [ 27%]
backend::test_build_worker_command_relaunches_the_script_for_one_candidate PASSED [ 27%]
backend::test_worker_environment_points_hf_home_into_the_models_folder PASSED [ 28%]
backend::test_worker_environment_keeps_an_hf_home_the_caller_already_set PASSED [ 28%]
backend::test_wait_for_vram_release_polls_until_the_gpu_hands_the_memory_back PASSED [ 28%]
backend::test_wait_for_vram_release_tolerates_a_small_residual_above_the_baseline PASSED [ 29%]
backend::test_wait_for_vram_release_gives_up_when_the_memory_stays_allocated PASSED [ 29%]
backend::test_worker_watchdog_kills_a_hung_child_process PASSED          [ 29%]
backend::test_worker_result_is_read_from_the_file_the_child_wrote PASSED [ 30%]
backend::test_missing_worker_result_reports_a_timeout_or_an_error PASSED [ 30%]
backend::test_run_worker_records_an_oom_status_instead_of_crashing PASSED [ 30%]
backend::test_run_worker_records_an_error_status_for_other_failures PASSED [ 31%]
backend::test_run_worker_treats_a_skipped_candidate_as_a_clean_exit PASSED [ 31%]
backend::test_cli_help_runs_in_a_fresh_interpreter PASSED                [ 32%]
backend::test_cli_rejects_a_worker_that_is_asked_to_run_every_candidate PASSED [ 32%]
backend::test_importing_the_parent_script_does_not_load_the_gpu_stack PASSED [ 32%]
backend::test_cli_returns_non_zero_when_a_candidate_fails PASSED         [ 33%]
backend::test_cli_returns_non_zero_when_the_result_fails_validation PASSED [ 33%]
backend::test_cli_returns_zero_when_every_candidate_completed PASSED     [ 33%]
backend::test_real_result_file_is_ascii_json_with_the_top_level_schema PASSED [ 34%]
backend::test_real_result_was_written_by_the_script_that_is_on_disk PASSED [ 34%]
backend::test_real_result_passes_the_full_schema_validation PASSED       [ 34%]
backend::test_real_aggregate_blocks_stay_concise_for_the_summary_command PASSED [ 35%]
backend::test_real_faster_whisper_ran_on_cuda_inside_an_isolated_subprocess PASSED [ 35%]
backend::test_real_clause_commit_covers_exactly_the_24_manifest_speech_clips PASSED [ 35%]
backend::test_real_clause_scores_recompute_from_the_stored_texts PASSED  [ 36%]
backend::test_real_latency_aggregates_recompute_from_the_per_clip_decodes PASSED [ 36%]
backend::test_real_vram_peak_is_an_nvml_reading_inside_both_budgets PASSED [ 36%]
backend::test_real_streaming_trace_grows_monotonically_and_ends_with_one_tail_commit PASSED [ 37%]
backend::test_real_stress_probe_covers_the_six_manifest_stress_clips PASSED [ 37%]
backend::test_real_glossary_probe_recomputes_every_term_hit PASSED       [ 38%]
backend::test_real_qwen_candidate_is_present_with_a_factual_status PASSED [ 38%]
backend::test_real_comparison_summary_names_the_measured_candidate PASSED [ 38%]
backend::test_normalize_text_normalises_case_punctuation_and_whitespace[Hello, World!-en-hello world] PASSED [ 39%]
backend::test_normalize_text_normalises_case_punctuation_and_whitespace[Kubernetes   cluster:\n\tready.-en-kubernetes cluster ready] PASSED [ 39%]
backend::test_normalize_text_normalises_case_punctuation_and_whitespace[SLA: 99.9%!-en-sla 99 9] PASSED [ 39%]
backend::test_normalize_text_normalises_case_punctuation_and_whitespace[\uff21\uff30\uff29\u3000Gateway-en-api gateway] PASSED [ 40%]
backend::test_normalize_text_normalises_case_punctuation_and_whitespace[Ch\xe0o   m\u1ecdi ng\u01b0\u1eddi!-vi-ch\xe0o m\u1ecdi ng\u01b0\u1eddi] PASSED [ 40%]
backend::test_normalize_text_normalises_case_punctuation_and_whitespace[\u0110A\u0303 HOA\u0300-vi-\u0111\xe3 ho\xe0] PASSED [ 40%]
backend::test_normalize_text_normalises_case_punctuation_and_whitespace[\u0110\xc2U S\u1ed0-vi-\u0111\xe2u s\u1ed1] PASSED [ 41%]
backend::test_normalize_text_normalises_case_punctuation_and_whitespace[Kubernetes \u96c6\u7fa4\uff0cAPI \u7f51\u5173\u3002-zh-kubernetes \u96c6\u7fa4 api \u7f51\u5173] PASSED [ 41%]
backend::test_normalize_text_normalises_case_punctuation_and_whitespace[Hello-en-US-hello] PASSED [ 41%]
backend::test_normalize_text_normalises_case_punctuation_and_whitespace[Hello!-none-hello] PASSED [ 42%]
backend::test_normalize_text_normalises_case_punctuation_and_whitespace[-en-] PASSED [ 42%]
backend::test_normalize_text_normalises_case_punctuation_and_whitespace[..., !?;-en-] PASSED [ 42%]
backend::test_normalize_text_normalises_case_punctuation_and_whitespace[\u2026 \u2014 \xb7-en-] PASSED [ 43%]
backend::test_normalize_text_strips_every_cjk_punctuation_mark[U+FF0C] PASSED [ 43%]
backend::test_normalize_text_strips_every_cjk_punctuation_mark[U+3002] PASSED [ 44%]
backend::test_normalize_text_strips_every_cjk_punctuation_mark[U+FF1F] PASSED [ 44%]
backend::test_normalize_text_strips_every_cjk_punctuation_mark[U+FF01] PASSED [ 44%]
backend::test_normalize_text_strips_every_cjk_punctuation_mark[U+FF1B] PASSED [ 45%]
backend::test_normalize_text_strips_every_cjk_punctuation_mark[U+FF1A] PASSED [ 45%]
backend::test_normalize_text_strips_every_cjk_punctuation_mark[U+3001] PASSED [ 45%]
backend::test_normalize_text_strips_every_cjk_punctuation_mark[U+201C] PASSED [ 46%]
backend::test_normalize_text_strips_every_cjk_punctuation_mark[U+201D] PASSED [ 46%]
backend::test_normalize_text_strips_every_cjk_punctuation_mark[U+2018] PASSED [ 46%]
backend::test_normalize_text_strips_every_cjk_punctuation_mark[U+2019] PASSED [ 47%]
backend::test_normalize_text_strips_every_cjk_punctuation_mark[U+FF08] PASSED [ 47%]
backend::test_normalize_text_strips_every_cjk_punctuation_mark[U+FF09] PASSED [ 47%]
backend::test_normalize_text_strips_every_cjk_punctuation_mark[U+3010] PASSED [ 48%]
backend::test_normalize_text_strips_every_cjk_punctuation_mark[U+3011] PASSED [ 48%]
backend::test_normalize_text_strips_every_cjk_punctuation_mark[U+300A] PASSED [ 48%]
backend::test_normalize_text_strips_every_cjk_punctuation_mark[U+300B] PASSED [ 49%]
backend::test_normalize_text_strips_every_ascii_punctuation_character PASSED [ 49%]
backend::test_normalize_text_rejects_unsupported_languages[vn] PASSED    [ 50%]
backend::test_normalize_text_rejects_unsupported_languages[] PASSED      [ 50%]
backend::test_normalize_text_rejects_unsupported_languages[english] PASSED [ 50%]
backend::test_normalize_text_rejects_unsupported_languages[pt] PASSED    [ 51%]
backend::test_compute_wer_counts_word_edits[Ch\xe0o m\u1ecdi ng\u01b0\u1eddi, ch\xfang ta b\u1eaft \u0111\u1ea7u!-Ch\xe0o m\u1ecdi ng\u01b0\u1eddi, ch\xfang ta b\u1eaft \u0111\u1ea7u.-vi-0.0] PASSED [ 51%]
backend::test_compute_wer_counts_word_edits[Good morning, everyone.-good morning everyone-en-0.0] PASSED [ 51%]
backend::test_compute_wer_counts_word_edits[the quick brown fox jumps-the quick brown box jumps-en-0.2] PASSED [ 52%]
backend::test_compute_wer_counts_word_edits[a b c-a b c d-en-0.3333333333333333] PASSED [ 52%]
backend::test_compute_wer_counts_word_edits[a b c d-a b c-en-0.25] PASSED [ 52%]
backend::test_compute_wer_counts_word_edits[\u0111i h\u1ecdc-\u0111i hok-vi-0.5] PASSED [ 53%]
backend::test_compute_wer_counts_word_edits[a-a b c d e f-en-5.0] PASSED [ 53%]
backend::test_compute_wer_counts_word_edits[--en-0.0] PASSED             [ 53%]
backend::test_compute_wer_counts_word_edits[-x-en-1.0] PASSED            [ 54%]
backend::test_compute_wer_counts_word_edits[-!!! ...-en-0.0] PASSED      [ 54%]
backend::test_compute_wer_counts_word_edits[xin ch\xe0o--vi-1.0] PASSED  [ 54%]
backend::test_compute_wer_ignores_punctuation_case_and_whitespace PASSED [ 55%]
backend::test_compute_cer_counts_character_edits[\u5927\u5bb6\u597d\uff0c\u6211\u4eec\u5f00\u59cb\u5f00\u4f1a\u3002-\u5927\u5bb6\u597d\uff0c\u6211\u4eec\u5f00\u59cb\u5f00\u4f1a\u3002-zh-0.0] PASSED [ 55%]
backend::test_compute_cer_counts_character_edits[\u6211\u4eec\u73b0\u5728\u5f00\u59cb\u5f00\u4f1a-\u6211\u4eec\u73b0\u5728\u5f00\u5f0f\u5f00\u4f1a-zh-0.125] PASSED [ 55%]
backend::test_compute_cer_counts_character_edits[\u4f60\u597d-\u4f60\u597d\u5417-zh-0.5] PASSED [ 56%]
backend::test_compute_cer_counts_character_edits[\u4f60\u597d\u5417-\u4f60\u597d-zh-0.3333333333333333] PASSED [ 56%]
backend::test_compute_cer_counts_character_edits[\u5927\u5bb6\u597d\uff01\u6211\u4eec\u5f00\u59cb\u3002-\u5927\u5bb6\u597d \u6211\u4eec\u5f00\u59cb-zh-0.0] PASSED [ 57%]
backend::test_compute_cer_counts_character_edits[xin ch\xe0o-xinch\xe0o-vi-0.0] PASSED [ 57%]
backend::test_compute_cer_counts_character_edits[hello world-helloworld-en-0.0] PASSED [ 57%]
backend::test_compute_cer_counts_character_edits[tien-ti\u1ec1n-vi-0.25] PASSED [ 58%]
backend::test_compute_cer_counts_character_edits[--zh-0.0] PASSED        [ 58%]
backend::test_compute_cer_counts_character_edits[-\u4f60\u597d-zh-1.0] PASSED [ 58%]
backend::test_compute_cer_counts_character_edits[-\u3002-zh-0.0] PASSED  [ 59%]
backend::test_compute_percentiles_matches_numpy_linear_interpolation PASSED [ 59%]
backend::test_compute_percentiles_interpolates_between_closest_ranks[samples0-15.0-19.5] PASSED [ 59%]
backend::test_compute_percentiles_interpolates_between_closest_ranks[samples1-2.5-3.85] PASSED [ 60%]
backend::test_compute_percentiles_interpolates_between_closest_ranks[samples2-42.0-42.0] PASSED [ 60%]
backend::test_compute_percentiles_single_sample_repeats_in_every_statistic PASSED [ 60%]
backend::test_compute_percentiles_does_not_depend_on_input_order PASSED  [ 61%]
backend::test_compute_percentiles_rejects_empty_input PASSED             [ 61%]
backend::test_compute_percentiles_rejects_invalid_samples[negative] PASSED [ 61%]
backend::test_compute_percentiles_rejects_invalid_samples[nan] PASSED    [ 62%]
backend::test_compute_percentiles_rejects_invalid_samples[infinite] PASSED [ 62%]
backend::test_vram_peak_monitor_samples_live_telemetry_while_the_body_runs PASSED [ 63%]
backend::test_vram_peak_monitor_stops_the_thread_and_closes_the_collector_when_the_body_raises PASSED [ 63%]
backend::test_vram_peak_monitor_summary_is_safe_to_read_from_other_threads PASSED [ 63%]
backend::test_vram_peak_monitor_validates_arguments_and_is_single_use PASSED [ 64%]
backend::test_vram_peak_monitor_applies_the_configured_budget PASSED     [ 64%]
backend::test_write_and_load_wav_pcm16_round_trip PASSED                 [ 64%]
backend::test_load_wav_pcm16_rejects_every_non_golden_format[8kHz] PASSED [ 65%]
backend::test_load_wav_pcm16_rejects_every_non_golden_format[stereo] PASSED [ 65%]
backend::test_load_wav_pcm16_rejects_every_non_golden_format[float] PASSED [ 65%]
backend::test_load_wav_pcm16_rejects_every_non_golden_format[pcm24] PASSED [ 66%]
backend::test_load_wav_pcm16_rejects_every_non_golden_format[not-wav-container] PASSED [ 66%]
backend::test_load_wav_pcm16_reports_missing_and_unreadable_files PASSED [ 66%]
backend::test_measure_pcm16_reports_digital_silence PASSED               [ 67%]
backend::test_measure_pcm16_computes_level_and_clipping_on_real_samples PASSED [ 67%]
backend::test_measure_pcm16_rejects_invalid_input[float-dtype] PASSED    [ 67%]
backend::test_measure_pcm16_rejects_invalid_input[two-dimensions] PASSED [ 68%]
backend::test_measure_pcm16_rejects_invalid_input[bad-samplerate] PASSED [ 68%]
backend::test_write_wav_pcm16_rejects_non_int16_samples PASSED           [ 69%]
backend::test_measure_wav_reads_a_file_without_keeping_its_samples PASSED [ 69%]
backend::test_write_benchmark_report_writes_ascii_lf_json_and_creates_parents PASSED [ 69%]
backend::test_write_benchmark_report_rejects_nan_and_unknown_objects PASSED [ 70%]
backend::test_load_golden_manifest_validates_entries_and_resolves_paths PASSED [ 70%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides0-rms_dbfs-missing key] PASSED [ 70%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides1-None-unknown key] PASSED [ 71%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides2-None-'category' must be one of] PASSED [ 71%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides3-None-speech clip 'style'] PASSED [ 71%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides4-None-'source_lang' must be one of] PASSED [ 72%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides5-None-'text' must not be empty] PASSED [ 72%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides6-None-'references' must cover exactly] PASSED [ 72%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides7-None-'references' must cover] PASSED [ 73%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides8-None-non-empty string] PASSED [ 73%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides9-None-'references' must be a JSON object] PASSED [ 73%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides10-None-'duration_sec' must be greater than 0] PASSED [ 74%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides11-None-'duration_sec' must be a number] PASSED [ 74%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides12-None-'rms_dbfs' must not exceed 0] PASSED [ 75%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides13-None-WAV file not found] PASSED [ 75%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides14-None-must stay inside] PASSED [ 75%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides15-None-optional 'voice'] PASSED [ 76%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides16-None-optional 'description'] PASSED [ 76%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides17-None-optional 'source_hash'] PASSED [ 76%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides18-None-'clip_id' must not be empty] PASSED [ 77%]
backend::test_load_golden_manifest_rejects_inconsistent_entries[overrides19-None-'rms_dbfs' must be a number] PASSED [ 77%]
backend::test_load_golden_manifest_rejects_stress_entries_with_speech_content[overrides0-stress clip 'style'] PASSED [ 77%]
backend::test_load_golden_manifest_rejects_stress_entries_with_speech_content[overrides1-'text' must be empty] PASSED [ 78%]
backend::test_load_golden_manifest_rejects_stress_entries_with_speech_content[overrides2-'references' must cover exactly] PASSED [ 78%]
backend::test_load_golden_manifest_rejects_stress_entries_with_speech_content[overrides3-'text' must not be empty] PASSED [ 78%]
backend::test_load_golden_manifest_rejects_duplicate_clip_ids PASSED     [ 79%]
backend::test_load_golden_manifest_rejects_broken_documents[broken-json] PASSED [ 79%]
backend::test_load_golden_manifest_rejects_broken_documents[root-list] PASSED [ 79%]
backend::test_load_golden_manifest_rejects_broken_documents[no-clips] PASSED [ 80%]
backend::test_load_golden_manifest_rejects_broken_documents[entry-not-object] PASSED [ 80%]
backend::test_load_golden_manifest_rejects_broken_documents[clips-not-list] PASSED [ 80%]
backend::test_load_golden_manifest_reports_a_missing_manifest PASSED     [ 81%]
backend::test_load_golden_manifest_tolerates_a_utf8_bom PASSED           [ 81%]
backend::test_golden_dataset_has_exactly_30_distinct_clips_in_the_required_mix PASSED [ 82%]
backend::test_every_golden_wav_is_16khz_mono_pcm16 PASSED                [ 82%]
backend::test_speech_clips_are_audible_continuous_speech_with_reference_translations PASSED [ 82%]
backend::test_speech_clip_durations_match_their_style_window PASSED      [ 83%]
backend::test_each_language_has_four_short_clauses_and_four_balanced_sentences PASSED [ 83%]
backend::test_speech_clips_alternate_between_the_two_neural_voices_of_their_language PASSED [ 83%]
backend::test_source_texts_are_written_in_the_script_of_their_language PASSED [ 84%]
backend::test_speech_texts_carry_realistic_business_and_engineering_vocabulary PASSED [ 84%]
backend::test_pure_silence_clip_is_digital_silence PASSED                [ 84%]
backend::test_synthetic_stress_clips_match_their_documented_character PASSED [ 85%]
backend::test_speech_gap_clip_has_exactly_one_1_2s_silent_gap_between_two_speakers PASSED [ 85%]
backend::test_synthetic_stress_clips_are_reproducible_from_seed_42[stress_01_silence] PASSED [ 85%]
backend::test_synthetic_stress_clips_are_reproducible_from_seed_42[stress_02_hvac_hum] PASSED [ 86%]
backend::test_synthetic_stress_clips_are_reproducible_from_seed_42[stress_03_keyboard_clicks] PASSED [ 86%]
backend::test_synthetic_stress_clips_are_reproducible_from_seed_42[stress_04_hold_chime] PASSED [ 86%]
backend::test_synthetic_stress_clips_are_reproducible_from_seed_42[stress_05_short_transient] PASSED [ 87%]
backend::test_speech_gap_clip_is_rebuilt_identically_from_its_two_source_clips PASSED [ 87%]
backend::test_golden_audio_total_size_stays_below_5_mb PASSED            [ 88%]
backend::test_manifest_measurements_match_the_wav_files_on_disk PASSED   [ 88%]
backend::test_manifest_wav_paths_are_relative_and_live_in_golden_audio PASSED [ 88%]
backend::test_build_dataset_is_idempotent_without_force PASSED           [ 89%]
backend::test_build_dataset_regenerates_only_missing_or_changed_clips PASSED [ 89%]
backend::test_build_dataset_rejects_a_layout_it_cannot_describe PASSED   [ 89%]
backend::test_locate_speech_bounds_the_audible_samples PASSED            [ 90%]
backend::test_to_pcm16_quantises_with_rounding_and_rejects_non_finite_samples PASSED [ 90%]
backend::test_synthesize_speech_gap_places_exactly_1_2s_of_silence_between_the_segments PASSED [ 90%]
backend::test_decode_mp3_to_pcm16_rejects_bytes_that_are_not_audio PASSED [ 91%]
backend::test_speech_specs_are_complete_and_consistently_hashed PASSED   [ 91%]
backend::test_builder_never_imports_subprocess_to_shell_out_for_audio PASSED [ 91%]
backend::test_interpreter_is_the_project_python_312_venv PASSED          [ 92%]
backend::test_register_cuda_dll_dirs_is_idempotent_and_keeps_handles PASSED [ 92%]
backend::test_register_cuda_dll_dirs_tolerates_missing_directories PASSED [ 92%]
backend::test_real_cuda_runtime_dll_dirs_are_discovered PASSED           [ 93%]
backend::test_ctranslate2_sees_the_cuda_gpu PASSED                       [ 93%]
backend::test_onnxruntime_is_cpu_only PASSED                             [ 94%]
backend::test_pynvml_detects_the_rtx_3050 PASSED                         [ 94%]
backend::test_core_library_imports[fastapi] PASSED                       [ 94%]
backend::test_core_library_imports[uvicorn] PASSED                       [ 95%]
backend::test_core_library_imports[httpx] PASSED                         [ 95%]
backend::test_core_library_imports[pydantic] PASSED                      [ 95%]
backend::test_core_library_imports[sounddevice] PASSED                   [ 96%]
backend::test_core_library_imports[soundfile] PASSED                     [ 96%]
backend::test_core_library_imports[pycaw] PASSED                         [ 96%]
backend::test_core_library_imports[comtypes] PASSED                      [ 97%]
backend::test_core_library_imports[faster_whisper] PASSED                [ 97%]
backend::test_core_library_imports[capture_system_or_process_audio] PASSED [ 97%]
backend::test_llama_cpp_python_is_not_installed PASSED                   [ 98%]
backend::test_pip_reports_no_broken_requirements PASSED                  [ 98%]
backend::test_llama_server_exe_is_installed_with_release_info PASSED     [ 98%]
backend::test_llama_server_reports_its_version PASSED                    [ 99%]
backend::test_llama_server_lists_the_rtx_3050_cuda_device PASSED         [ 99%]
backend::test_no_llama_server_process_is_left_running PASSED             [100%]

============================ 284 passed in 11.33s =============================
EXIT CODE: 0
```

### Command 4 — `ruff check`

```powershell
D:\BTL\.venv\Scripts\python.exe -m ruff check --config D:\BTL\backend\pyproject.toml D:\BTL\benchmarks\bench_asr.py D:\BTL\tests\test_bench_asr.py
```

- **Exit Code:** `0`

```text
PSVersion: 5.1.26100.9818
Started: 2026-12-12 15:28:29 +07:00
All checks passed!
EXIT CODE: 0
```

### Command 5 — Zero placeholder và phạm vi Git

```powershell
Select-String -Path D:\BTL\benchmarks\bench_asr.py, D:\BTL\tests\test_bench_asr.py -Pattern "TODO|FIXME|NotImplementedError"
& "C:\Program Files\Git\cmd\git.exe" -c safe.directory=D:/BTL -C D:\BTL status -s
```

- **Exit Code:** `0` (của `git status -s`)

```text
PSVersion: 5.1.26100.9818
Started: 2026-12-12 15:28:32 +07:00
SELECT-STRING MATCH COUNT: 0
 M .ai-ops/PROGRESS_LOG.md
 M .ai-ops/RESUME_CONTEXT.md
 M .ai-ops/STATE.json
 M .ai-ops/TASK_BOARD.md
?? .ai-ops/tasks/P1_T02.md
?? benchmarks/asr_benchmark.json
?? benchmarks/bench_asr.py
?? tests/test_bench_asr.py
EXIT CODE (git status -s): 0
```

`git status -s` ở trên chụp lúc chưa có file báo cáo này. Trong 8 dòng đó: `benchmarks/bench_asr.py`, `benchmarks/asr_benchmark.json`, `tests/test_bench_asr.py` là Allowed Files; `.ai-ops/PROGRESS_LOG.md` và `.ai-ops/STATE.json` là touchpoint; ba dòng còn lại (`.ai-ops/RESUME_CONTEXT.md`, `.ai-ops/TASK_BOARD.md`, `.ai-ops/tasks/P1_T02.md`) là control-plane của Neon; chúng đã ở đúng trạng thái đó trong ảnh chụp `git status` ngay khi GLM nhận lệnh `next` (trước mục `[START]` 14:09) và GLM không chạm. Không có file nào từ `models/`.

### Tài nguyên khi chạy từng lệnh

| Lệnh | Exit code | Bắt đầu | Thời lượng (s) | Số dòng output | VRAM baseline (MB) | VRAM peak (MB) | Delta (MB) | Trong trần 4800 MB | CPU trung bình (%) | CPU đỉnh (%) |
|---|---|---|---|---|---|---|---|---|---|---|
| 1: benchmark GPU thật, `--candidate all` | `0` | 2026-12-12 15:17:24 +07:00 | 131.1 | 93 | 143.00 | 1481.53 | 1338.53 | đạt | 24.28 | 100.0 |
| 2: tóm tắt JSON | `0` | 2026-12-12 15:19:36 +07:00 | 2.0 | 392 | 143.00 | 143.00 | 0.00 | đạt | 25.53 | 50.0 |
| 3: `pytest` 3 file, `-v` | `0` | 2026-12-12 15:28:16 +07:00 | 14.3 | 298 | 143.00 | 215.53 | 72.53 | đạt | 19.67 | 100.0 |
| 4: `ruff check` | `0` | 2026-12-12 15:28:29 +07:00 | 1.9 | 4 | 143.00 | 143.00 | 0.00 | đạt | 24.20 | 48.9 |
| 5: `Select-String` + `git status -s` | `0` | 2026-12-12 15:28:32 +07:00 | 2.0 | 12 | 143.00 | 143.00 | 0.00 | đạt | 23.59 | 32.2 |

### Môi trường không đổi

`pip freeze --all` chụp ngay trước Command 1 nằm ở Phụ lục A (69 gói). Bản chụp sau Command 5 được script ghép báo cáo so từng dòng với bản trước: giống hệt nhau.

## 4. Hardware & Latency Metrics

- **Peak VRAM:** `1.45 GB / 6.00 GB` (1481.53 MB; ngưỡng trần 4.80 GB = 4800 MB: đạt). Số đo NVML toàn hệ thống do `VramPeakMonitor(vram_budget_mb=1700.0, interval_s=0.05)` lấy trong tiến trình worker của Candidate A (2187 mẫu).
  - Baseline trước khi tải model: 143.00 MB.
  - Peak toàn hệ thống: 1481.53 MB.
  - **Delta do ASR (peak − baseline): 1338.53 MB / trần 1700 MB (78.7%)**, còn dư 361.47 MB; `within_asr_budget`: `true`.
  - Sau khi worker thoát: VRAM toàn máy 143.00 MB, baseline phía parent 143.00 MB, `returned_to_baseline`: `true`.
- **CPU Usage (Avg / Peak):** `25.43% / 100.0%` (psutil của tiến trình worker Candidate A).
- **Latency Waterfall:** `Capture: chưa đo (thuộc task pipeline) | ASR: clause-commit p50/p95 388.44/422.00 ms; tail-commit streaming p50/p95 392.85/428.99 ms | MT TTFT: chưa đo | TTS TTFA: chưa đo | Total TTFA p50/p95: chưa đo`
- **Thời gian tải model:** 3236.09 ms. Toàn bộ worker Candidate A chạy 112.2 s: tải model, warm-up, 24 lần decode clause-commit, 209 bước decode streaming, 12 lần decode stress (6 clip x 2 chế độ guard), 5 lần decode glossary có prompt.

### Độ chính xác

| Ngôn ngữ | Số clip | WER trung bình | CER trung bình |
|---|---|---|---|
| VI | 8 | 0.0951 | 0.0868 |
| EN | 8 | 0.0270 | 0.0282 |
| ZH | 8 | không áp dụng (chỉ chấm CER) | 0.0223 |

Mean RTF (clause-commit): **0.1077**. Chỉ số streaming (`streaming_vi_wer` 0.0951, `streaming_en_wer` 0.0270, `streaming_zh_cer` 0.0223) bằng đúng clause-commit, vì flush cuối cùng chính là decode toàn clip.

### Latency (`LatencyStats` của `benchmarks/harness.py`)

| Chỉ số | Số mẫu | min (ms) | mean (ms) | p50 (ms) | p95 (ms) | max (ms) |
|---|---|---|---|---|---|---|
| Clause-Commit: mệnh đề ngắn | 12 | 363.95 | 377.48 | 372.90 | 408.37 | 420.45 |
| Clause-Commit: câu cân bằng | 12 | 380.88 | 406.08 | 411.53 | 423.06 | 424.03 |
| Clause-Commit: toàn bộ 24 clip | 24 | 363.95 | 391.78 | 388.44 | 422.00 | 424.03 |
| Clause-Commit: tiếng Việt | 8 | 368.04 | 396.23 | 394.90 | 420.50 | 422.27 |
| Clause-Commit: tiếng Anh | 8 | 363.95 | 379.06 | 376.84 | 399.12 | 402.36 |
| Clause-Commit: tiếng Trung | 8 | 368.01 | 400.04 | 412.39 | 422.78 | 424.03 |
| Streaming: một bước decode partial | 185 | 343.60 | 378.71 | 370.82 | 417.91 | 794.93 |
| Streaming: **tail-commit** (decode cuối, sau khi hết tiếng) | 24 | 364.48 | 397.35 | 392.85 | 428.99 | 445.40 |
| Streaming: thời điểm có partial ổn định đầu tiên (tính từ đầu câu, đồng hồ giả lập) | 24 | 1307.13 | 1359.56 | 1320.14 | 1730.15 | 1805.61 |

So với ngưỡng 300 ms (cận trên của mức 240–300 ms nêu trong Work Order): `tail_commit_sla_ms` `300.0`, `tail_commit_p50_within_sla` `false`, `tail_commit_p95_within_sla` `false`.

Streaming: bước 480 ms, `LocalAgreement-2`; trung vị một bước decode partial (`first_partial_step_ms`) = 370.82 ms. Trung bình 82.48% token của transcript đã ổn định trước bước decode cuối (`mean_committed_fraction_before_final_step`). Flush cuối sửa lại phần đã commit trên 1 clip (`en_08`).

### Bảng 24 clip lời nói (`per_clip.clause_commit` và `per_clip.streaming_local_agreement`)

| Clip | Ngôn ngữ | Style | Thời lượng (s) | Clause decode (ms) | RTF | WER | CER | avg_logprob | no_speech_prob | compression_ratio | Tail-commit (ms) | Token ổn định trước bước cuối | Partial đầu (ms) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `vi_01` | VI | mệnh đề ngắn | 2.94 | 379.54 | 0.1291 | 0.0000 | 0.0000 | -0.0757 | 0.0000 | 0.8514 | 390.07 | 9/10 word (90%) | 1316.34 |
| `vi_02` | VI | mệnh đề ngắn | 2.67 | 398.49 | 0.1492 | 0.0000 | 0.0000 | -0.0746 | 0.0000 | 0.9167 | 395.63 | 8/11 word (73%) | 1315.79 |
| `vi_03` | VI | mệnh đề ngắn | 2.87 | 378.44 | 0.1319 | 0.2222 | 0.1944 | -0.3621 | 0.0000 | 0.8281 | 383.08 | 5/9 word (56%) | 1320.74 |
| `vi_04` | VI | mệnh đề ngắn | 2.90 | 368.04 | 0.1269 | 0.2500 | 0.2963 | -0.1982 | 0.0000 | 0.7750 | 364.48 | 6/6 word (100%) | 1800.83 |
| `vi_05` | VI | câu cân bằng | 5.31 | 391.32 | 0.0737 | 0.1333 | 0.0405 | -0.1486 | 0.0000 | 0.9717 | 397.02 | 14/15 word (93%) | 1323.07 |
| `vi_06` | VI | câu cân bằng | 4.88 | 417.20 | 0.0855 | 0.1053 | 0.1333 | -0.0495 | 0.0000 | 0.9479 | 420.55 | 16/17 word (94%) | 1805.61 |
| `vi_07` | VI | câu cân bằng | 4.74 | 414.53 | 0.0875 | 0.0500 | 0.0303 | -0.0644 | 0.0000 | 1.0174 | 429.42 | 16/20 word (80%) | 1322.98 |
| `vi_08` | VI | câu cân bằng | 5.15 | 422.27 | 0.0820 | 0.0000 | 0.0000 | -0.0374 | 0.0000 | 1.0089 | 426.37 | 16/20 word (80%) | 1329.64 |
| `en_01` | EN | mệnh đề ngắn | 2.88 | 363.95 | 0.1264 | 0.0000 | 0.0000 | -0.0768 | 0.0000 | 0.8776 | 373.16 | 3/6 word (50%) | 1312.84 |
| `en_02` | EN | mệnh đề ngắn | 2.58 | 368.23 | 0.1427 | 0.0000 | 0.0000 | -0.0732 | 0.0000 | 0.8400 | 383.33 | 6/8 word (75%) | 1315.09 |
| `en_03` | EN | mệnh đề ngắn | 2.57 | 372.80 | 0.1451 | 0.0000 | 0.0000 | -0.1077 | 0.0000 | 0.8462 | 375.70 | 8/9 word (89%) | 1317.99 |
| `en_04` | EN | mệnh đề ngắn | 2.59 | 365.65 | 0.1412 | 0.0000 | 0.0000 | -0.2359 | 0.0000 | 0.8519 | 388.01 | 8/9 word (89%) | 1319.29 |
| `en_05` | EN | câu cân bằng | 4.78 | 380.88 | 0.0797 | 0.0000 | 0.0000 | -0.1225 | 0.0000 | 1.1098 | 380.28 | 10/13 word (77%) | 1329.06 |
| `en_06` | EN | câu cân bằng | 5.11 | 393.09 | 0.0769 | 0.0625 | 0.0476 | -0.1206 | 0.0000 | 1.0000 | 395.84 | 15/16 word (94%) | 1310.86 |
| `en_07` | EN | câu cân bằng | 4.72 | 402.36 | 0.0852 | 0.0000 | 0.0000 | -0.1416 | 0.0000 | 1.0380 | 425.42 | 13/15 word (87%) | 1326.05 |
| `en_08` | EN | câu cân bằng | 5.00 | 385.56 | 0.0771 | 0.1538 | 0.1781 | -0.1780 | 0.0000 | 1.0133 | 389.39 | 10/10 word (100%) | 1313.24 |
| `zh_01` | ZH | mệnh đề ngắn | 3.01 | 368.01 | 0.1223 | null | 0.0000 | -0.0991 | 0.0000 | 0.7963 | 370.96 | 12/15 character (80%) | 1307.13 |
| `zh_02` | ZH | mệnh đề ngắn | 3.02 | 373.00 | 0.1235 | null | 0.0000 | -0.1102 | 0.0000 | 0.7963 | 383.30 | 12/15 character (80%) | 1315.07 |
| `zh_03` | ZH | mệnh đề ngắn | 2.60 | 373.14 | 0.1435 | null | 0.0000 | -0.1356 | 0.0000 | 0.7660 | 371.87 | 10/12 character (83%) | 1316.09 |
| `zh_04` | ZH | mệnh đề ngắn | 3.26 | 420.45 | 0.1290 | null | 0.0000 | -0.0876 | 0.0000 | 0.8167 | 396.91 | 13/17 character (76%) | 1319.54 |
| `zh_05` | ZH | câu cân bằng | 5.89 | 408.54 | 0.0694 | null | 0.0000 | -0.0672 | 0.0000 | 0.8778 | 415.00 | 26/29 character (90%) | 1323.09 |
| `zh_06` | ZH | câu cân bằng | 4.40 | 416.89 | 0.0947 | null | 0.0000 | -0.1170 | 0.0000 | 0.8533 | 445.40 | 14/22 character (64%) | 1321.95 |
| `zh_07` | ZH | câu cân bằng | 6.16 | 416.24 | 0.0676 | null | 0.1786 | -0.0651 | 0.0000 | 0.8736 | 408.73 | 25/28 character (89%) | 1320.96 |
| `zh_08` | ZH | câu cân bằng | 4.42 | 424.03 | 0.0959 | null | 0.0000 | -0.1020 | 0.0000 | 0.8846 | 426.56 | 21/23 character (91%) | 1326.10 |

### Reference và hypothesis của 24 clip

| Clip | Reference (manifest) | Hypothesis (Clause-Commit, không prompt) |
|---|---|---|
| `vi_01` | Chào mọi người, chúng ta bắt đầu cuộc họp nhé. | Chào mọi người, chúng ta bắt đầu cuộc họp nhé!|
| `vi_02` | Mọi người nhìn thấy màn hình chia sẻ của tôi chứ? | Mọi người nhìn thấy màn hình chia sẻ của tôi chứ?|
| `vi_03` | Bản phát hành này lên production vào thứ Sáu. | Bản phát hành này lên Producement vào thứ 6.|
| `vi_04` | SLA của khách hàng là 99 phần trăm. | SLA của khách hàng là 99%.|
| `vi_05` | Chúng ta cần cập nhật API gateway trước khi triển khai cluster Kubernetes lên production. | Chúng ta cần cập nhật API Getaway trước khi triển khai cluster Kubernetes lên Productions.|
| `vi_06` | Doanh thu quý 4 tăng 20 phần trăm so với cùng kỳ, chủ yếu nhờ thị trường châu Á. | Doanh thu quý 4 tăng 20% so với cùng kỳ, chủ yếu nhờ thị trường châu Á.|
| `vi_07` | Mình đề xuất chia nhỏ công việc này thành ba phần để giảm rủi ro về tiến độ tháng tới. | Mình đề xuất chia nhỏ công việc này thành 3 phần để giảm rủi ro về tiến độ tháng tới.|
| `vi_08` | Nếu độ trễ của API vẫn cao, chúng ta sẽ thêm bộ nhớ đệm cho các truy vấn đọc nhiều. | Nếu độ trễ của API vẫn cao, chúng ta sẽ thêm bộ nhớ đệm cho các truy vấn đọc nhiều.|
| `en_01` | Good morning, everyone. Thanks for joining. | Good morning, everyone. Thanks for joining.|
| `en_02` | Sorry, your audio is breaking up a little. | Sorry, your audio is breaking up a little.|
| `en_03` | Let's park that for now and take it offline. | Let's park that for now and take it offline.|
| `en_04` | Can you go back to the previous slide, please? | Can you go back to the previous slide, please?|
| `en_05` | Last night's production deployment failed because the Kubernetes cluster ran out of memory. | Last night's production deployment failed because the Kubernetes cluster ran out of memory.|
| `en_06` | We are on track to hit the SLA, with latency under one second for most requests. | We are on track to hit the SLA, with latency under 1 second for most requests.|
| `en_07` | I will share the updated API documentation with the QA team right after this call. | I will share the updated API documentation with the QA team right after this call.|
| `en_08` | Fourth-quarter revenue grew twenty percent year over year, led by enterprise customers. | fourth quarter revenue grew 20% year-over-year, led by enterprise customers.|
| `zh_01` | 各位好，请先看一下今天的议程。 | 各位好,请先看一下今天的议程。|
| `zh_02` | 不好意思，我的麦克风刚才静音了。 | 不好意思,我的麦克风刚才静音了|
| `zh_03` | 这个数据能不能再确认一下？ | 这个数据能不能再确认一下|
| `zh_04` | 测试环境今天下午会更新到最新版本。 | 测试环境,今天下午会更新到最新版本|
| `zh_05` | 我们需要在本周五之前完成 API 网关的升级，并通知所有客户。 | 我们需要在本周五之前完成API网关的升级,并通知所有客户。|
| `zh_06` | 生产环境的响应时间超标，请运维团队立刻排查。 | 生产环境的响应时间超标,请运维团队立刻排查。|
| `zh_07` | 这个季度的目标是把客户流失率降低百分之十五，请大家多多配合。 | 这个季度的目标是把客户流失率降低15%,请大家多多配合。|
| `zh_08` | 我建议把数据库迁移放到周末做，这样对用户影响最小。 | 我建议把数据库迁移放到周末做 这样对用户影响最小|

### Stress: 6 clip, `language=None`, decode với guard mặc định và với guard tắt

Phantom output trên 5 clip không lời: **5/5** (`phantom_rate` 1.0000); khi tắt guard: 5/5. `stress_06_speech_pause_gap` có lời nói thật nên không tính là phantom; cột "Phantom" của clip này ghi "có" chỉ vì nó có text, điều vốn đúng với một clip có lời nói, và không được tính vào `phantom_output_count`. Guard mặc định của engine: `{"no_speech_threshold": 0.6, "log_prob_threshold": -1.0, "compression_ratio_threshold": 2.4}`; guard tắt: `{"no_speech_threshold": 1.0, "log_prob_threshold": -10.0, "compression_ratio_threshold": 10.0}`.

| Clip | Thời lượng (s) | Decode, guard mặc định (ms) | Text phát ra, guard mặc định | Phantom | avg_logprob | no_speech_prob | compression_ratio | Decode, guard tắt (ms) | Text phát ra, guard tắt (rút gọn) |
|---|---|---|---|---|---|---|---|---|---|
| `stress_01_silence` | 3.00 | 714.55 | Thank you. | có | -0.2493 | 0.0000 | 0.5556 | 692.39 | Thank you. |
| `stress_02_hvac_hum` | 5.00 | 739.55 | Thank you. | có | -0.5281 | 0.0000 | 0.5556 | 689.71 | you |
| `stress_03_keyboard_clicks` | 5.00 | 2781.75 | Thank you. | có | -1.1427 | 0.0000 | 0.5556 | 3216.32 | I can't tell you. I can't tell you. I can't tell you. I c... |
| `stress_04_hold_chime` | 4.00 | 969.66 | Thank you. | có | -1.0652 | 0.0000 | 0.5556 | 687.84 | Thank you. |
| `stress_05_short_transient` | 2.50 | 684.89 | Thank you. | có | -0.3572 | 0.0000 | 0.5556 | 703.40 | Thank you. |
| `stress_06_speech_pause_gap` | 6.01 | 746.04 | Let's park that for now and take it offline. Can you go back to the previous slide, please? | có | -0.1831 | 0.0000 | 1.0581 | 740.69 | Let's park that for now and take it offline. Can you go b... |

### Glossary biasing: 5 clip

`initial_prompt="Kubernetes, API gateway, SLA, production"` cộng `hotwords="Kubernetes API gateway SLA production"`, so với baseline không prompt. Tỷ lệ trúng thuật ngữ: **0.8333 → 1.0000** (5/6 → 6/6 thuật ngữ cần tìm). WER tiếng Việt trên 2 clip vi của probe: 0.1916 → 0.1583.

| Clip | Hypothesis baseline (không prompt) | Hypothesis có `initial_prompt` + `hotwords` | Decode (ms), trước → sau | Thuật ngữ trúng trên số cần tìm, trước → sau |
|---|---|---|---|---|
| `vi_04` | SLA của khách hàng là 99%. | SLA của khách hàng là 99%. | 368.04 → 370.27 | 1/1 → 1/1 |
| `vi_05` | Chúng ta cần cập nhật API Getaway trước khi triển khai cluster Kubernetes lên Productions. | Chúng ta cần cập nhật API gateway trước khi triển khai cluster Kubernetes lên Productions. | 391.32 → 404.75 | 1/2 → 2/2 |
| `en_05` | Last night's production deployment failed because the Kubernetes cluster ran out of memory. | Last night's production deployment failed because the Kubernetes cluster ran out of memory. | 380.88 → 388.30 | 1/1 → 1/1 |
| `en_06` | We are on track to hit the SLA, with latency under 1 second for most requests. | We are on track to hit the SLA, with latency under 1 second for most requests. | 393.09 → 396.17 | 1/1 → 1/1 |
| `zh_05` | 我们需要在本周五之前完成API网关的升级,并通知所有客户。 | 我们需要在本周五之前完成API网关的升级,并通知所有客户 | 408.54 → 410.21 | 1/1 → 1/1 |

## 5. DoD Self-Checklist

| # | Điều kiện (Work Order mục 8 và 6) | Kết quả | Bằng chứng |
|---|---|---|---|
| 1 | `bench_asr.py` chạy Candidate A trên RTX 3050 CUDA trong tiến trình cô lập trên 24 clip lời nói + 6 clip stress (Clause-Commit + Streaming + Glossary), ghi `asr_benchmark.json` hợp lệ | ĐẠT | Command 1 exit `0`; `process_isolation.isolated_subprocess` `true`, `exit_code` `0`, `returned_to_baseline` `true`; `per_clip` có 24 dòng clause, 24 dòng streaming, 6 dòng stress, 5 dòng glossary |
| 2 | Candidate B hoặc được benchmark, hoặc được ghi `skipped_incompatible` kèm bằng chứng, không phá `.venv`, không biên dịch | ĐẠT (Path 2) | `candidates.qwen3_asr_0_6b.status` = `skipped_incompatible`; mục 6.6; `pip freeze` không đổi |
| 3 | Peak VRAM thật (baseline/peak/delta), VI WER, EN WER, ZH CER, p50/p95 của mệnh đề ngắn và câu cân bằng, p50/p95 tail-commit, output stress có trong JSON và mục 4 | ĐẠT | Mục 4; `validate_benchmark_results` chạy trên file thật (`test_real_result_passes_the_full_schema_validation`) |
| 4 | `pytest` 100% trên `test_bench_asr.py` (≥ 10 test), `test_benchmark_harness.py`, `test_toolchain_setup.py`; `onnxruntime` CPU-only; `pip check` sạch | ĐẠT | Command 3: 284 passed; `test_onnxruntime_is_cpu_only` PASSED; `test_pip_reports_no_broken_requirements` PASSED |
| 5 | `ruff check` exit 0 | ĐẠT | Command 4 |
| 6 | Zero `TODO`, `FIXME`, `pass` stub, `NotImplementedError`, số liệu bịa; `git status -s` chỉ có Allowed Files + touchpoint, không có file từ `models/` | ĐẠT | Command 5: `SELECT-STRING MATCH COUNT: 0`; GLM cũng đã quét thủ công hai file: không có câu lệnh `pass`, không có chữ "mock/dummy/fake" |
| 7 | `PROGRESS_LOG.md` append-only với `[START]`, `[CHECKPOINT]`, `[SUBMIT]` | ĐẠT | 1 mục `[START]` (14:09), 2 mục `[CHECKPOINT]` (14:45, 15:30), 1 mục `[SUBMIT]`; phần lịch sử trước đó được so với bản ở `HEAD`: không đổi |
| 8 | Parent chờ tiến trình con thoát và xác nhận VRAM về baseline; OOM guard ghi `"status": "oom"`; không sót tiến trình, không ô nhiễm cache | ĐẠT | `returned_to_baseline` `true` cho cả hai candidate; `test_run_worker_records_an_oom_status_instead_of_crashing`, `test_worker_watchdog_kills_a_hung_child_process`, `test_no_llama_server_process_is_left_running` PASSED; sau khi chạy không còn tiến trình `python.exe` hay `llama-server.exe` nào của task, GPU về 0 MiB |

## 6. Notes / Risks for Gemini Neon

Mục này tách rõ ba loại nội dung: **số đo** (lấy thẳng từ JSON), **suy luận của GLM** (nhận xét rút ra từ số đo, chưa được đo trực tiếp), và **câu hỏi cho Neon** (quyết định nằm ngoài phạm vi Work Order).

### 6.1 Latency khâu ASR cao hơn mức dự kiến (quan trọng nhất, cần quyết định trước khi khóa model)

**Số đo:**

- Clause-Commit, 24 clip: p50/p95 = 388.44/422.00 ms (mệnh đề ngắn 372.90/408.37 ms; câu cân bằng 411.53/423.06 ms).
- Tail-commit streaming: p50/p95 = 392.85/428.99 ms. Cờ trong JSON: `tail_commit_p50_within_sla` = `false`, `tail_commit_p95_within_sla` = `false` với ngưỡng 300 ms.
- Thời gian decode gần như không phụ thuộc độ dài câu: clip ngắn nhất `en_03` (2.57 s) mất 372.80 ms, clip dài nhất `zh_07` (6.16 s) mất 416.24 ms (toàn bộ 24 clip nằm trong 363.95–424.03 ms).

**Suy luận của GLM:** tail-commit vượt cận trên 300 ms của Work Order thêm +92.85 ms ở p50 và +128.99 ms ở p95. Vì chi phí mỗi lần decode gần như cố định, việc chia câu ngắn hơn sẽ không giảm được từng mốc. Nếu pipeline phải chờ tail-commit thì ngân sách TTFA (p50 < 850 ms, p95 < 1000 ms) chỉ còn 457.15 ms (p50) và 571.01 ms (p95) cho capture, VAD, MT và TTS. Đây là lý do GLM đánh giá điểm này chặn việc khóa model chứ không chặn việc nghiệm thu benchmark.

**Câu hỏi cho Neon** (GLM không tự thực hiện vì Work Order ghim cấu hình `int8` và cấm tự đổi model):

1. Có cần đo thêm cấu hình khác để tìm mốc dưới 300 ms không, ví dụ `compute_type="float16"` hoặc `"int8_float16"`, hoặc một model nhỏ hơn? GLM chưa đo các cấu hình này nên không có số liệu để dự đoán.
2. Có nên thiết kế pipeline theo hướng "dịch phần đã ổn định trước, chỉ chờ đuôi" không? Số đo liên quan: 82.5% token của transcript đã ổn định trước bước decode cuối.
3. Hoặc điều chỉnh lại ngân sách latency dành cho khâu ASR?

### 6.2 Streaming tốn GPU, partial đầu đến trễ

**Số đo:**

- 209 bước decode (185 bước partial và 24 bước cuối) tổng cộng 79.60 s thời gian decode cho 94.45 s tiếng nói. Một bước partial: p50 370.82 ms, p95 417.91 ms, max 794.93 ms. Có 1/209 bước chậm hơn chính bước 480 ms (`en_03` bước 1: 794.93 ms).
- Thời điểm có partial ổn định đầu tiên, tính từ lúc câu bắt đầu: p50 1320.14 ms, p95 1730.15 ms.

**Suy luận của GLM:** với cấu hình này, tổng thời gian decode bằng khoảng 84.3% thời lượng tiếng nói, nên bước nhỏ hơn sẽ không kịp thời gian thực; trong lúc người nói đang nói, GPU bị chiếm phần lớn thời gian, và khi MT cũng chạy trên GPU thì hai khâu sẽ tranh chấp. Partial đầu đến trễ vì `LocalAgreement-2` cần hai lần decode liên tiếp trùng nhau và chunk 480 ms đầu thường chưa ra chữ.

### 6.3 Hallucination khi không có tiếng nói: VAD chặn trước ASR là bắt buộc

**Số đo:**

- Cả 5 clip không lời (`stress_01_silence`, `stress_02_hvac_hum`, `stress_03_keyboard_clicks`, `stress_04_hold_chime`, `stress_05_short_transient`) đều ra text `Thank you.` dù guard mặc định của engine đang bật. `no_speech_prob` bằng 0.0 trên cả 5 clip; engine chỉ loại segment khi `no_speech_prob > 0.6`. `avg_logprob` nằm trong khoảng -1.1427 đến -0.2493. Khi tắt guard, kết quả cũng là 5/5.
- Chi phí thời gian trên nhiễu: 684.89–2781.75 ms cho một clip 2.5–5 s, so với 363.95–424.03 ms cho clip lời nói. Riêng `stress_03_keyboard_clicks` khi tắt guard mất 3216.32 ms và lặp cùng một câu 24 lần.
- `stress_06_speech_pause_gap` (có lời nói thật, chèn 1.2 s lặng) được nhận đúng cả hai câu.

**Suy luận của GLM:** guard sẵn có của engine không lọc được các trường hợp này, nên VAD chặn trước ASR là bắt buộc (khớp với kiến trúc Silero VAD trên CPU). Chi phí decode trên nhiễu tăng lên vì engine tự chạy lại với nhiệt độ cao hơn khi `avg_logprob` thấp (cơ chế fallback đọc trong mã nguồn `faster_whisper/transcribe.py`); vì các lần chạy lại dùng nhiệt độ lớn hơn 0, text bịa ở `stress_03` có thể khác nhau giữa các lần chạy. Số liệu trong báo cáo là của lượt chạy `2026-12-12T15:19:34+07:00`.

**Câu hỏi cho Neon:** có nên giới hạn số lần fallback nhiệt độ, hoặc thời gian decode tối đa cho mỗi clause, để một đoạn nhiễu hoặc một vòng lặp không giữ pipeline trong vài giây?

### 6.4 Glossary biasing có hiệu quả

**Số đo:** tỷ lệ trúng thuật ngữ 0.8333 → 1.0000 (5/6 → 6/6). `initial_prompt` + `hotwords` sửa `API Getaway` thành `API gateway` ở `vi_05`. WER tiếng Việt trên 2 clip vi của probe: 0.1916 → 0.1583. Chi phí decode: +1.67 đến +13.43 ms. Bốn clip còn lại giữ nguyên số thuật ngữ trúng; text gần như không đổi, riêng `zh_05` mất dấu chấm cuối.

### 6.5 Đọc WER đúng cách: nhiều "lỗi" chỉ là định dạng số

GLM đối chiếu từng clip ở bảng Reference/hypothesis (mục 4):

- 16/24 clip nhận đúng từng từ (sau khi chuẩn hóa hoa/thường và dấu câu).
- 6 clip chỉ lệch cách viết số, reference viết bằng chữ còn model ra chữ số: `vi_04` (`99 phần trăm` → `99%`), `vi_06` (`20 phần trăm` → `20%`), `vi_07` (`ba phần` → `3 phần`), `en_06` (`one second` → `1 second`), `en_08` (`twenty percent` → `20%`), `zh_07` (`百分之十五` → `15%`).
- Lỗi nhận dạng thật chỉ ở 2 clip tiếng Việt, tổng 3 lỗi từ: `vi_03` (`production` → `Producement`; cùng clip còn lệch định dạng `thứ Sáu` → `thứ 6`), `vi_05` (`API gateway` → `API Getaway`, `production` → `Productions`).

GLM giữ nguyên cách chấm của harness (`compute_wer` và `compute_cer` đã duyệt ở P1-T01) và không điều chỉnh số liệu. **Câu hỏi cho Neon:** có cần một bước chuẩn hóa số (trước khi chấm, hoặc trên output ASR trước khi đưa vào MT) ở task sau không?

### 6.6 Candidate B: `skipped_incompatible` (Path 2)

Lý do được ghi trong `candidates.qwen3_asr_0_6b.reason` và `probe_evidence`, gồm ba bằng chứng lấy lúc chạy:

1. **Streaming cần backend vLLM.** Model card viết "Currently, streaming inference is only available with the vLLM backend." Extra `vllm==0.14.0; extra == "vllm"` có 3 file trên PyPI và 0 wheel Windows (chỉ `manylinux_2_31` cho x86_64 và aarch64, cùng mã nguồn `.tar.gz`).
2. **Không có bản CUDA từ wheel.** `torch-2.15.0-cp312-cp312-win_amd64.whl` (126,738,207 bytes) khai 7 requirement liên quan CUDA, tất cả gắn marker `platform_system == "Linux"`; số requirement có hiệu lực trên Windows là 0.
3. **Không phải add-on sạch.** `pip install --dry-run --only-binary=:all: qwen-asr` (exit 0) dự định cài 63 gói và sẽ hạ cấp 2 gói đã có trong `.venv`: `huggingface-hub` 2.7.0 → 0.36.2, `tokenizers` 0.23.3 → 0.22.2. Nguyên nhân của lần hạ cấp thứ nhất: `transformers==4.57.6` yêu cầu `huggingface-hub<1.0,>=0.34.0`; `huggingface-hub` là dependency được khai trong `backend/requirements.txt`.

GLM không cài gì, không biên dịch, không chạm GPU cho candidate này, nên JSON không có số WER, VRAM hay latency nào của Qwen3-ASR (có test kiểm tra điều này). Model card của `Qwen/Qwen3-ASR-0.6B` liệt kê cả Vietnamese (`vi`) trong số ngôn ngữ hỗ trợ, nên ngôn ngữ không phải rào cản; rào cản là runtime trên Windows.

**Câu hỏi cho Neon:** nếu muốn số đo thật của Qwen3-ASR thì cần một môi trường riêng (venv tách khỏi `.venv` đã khóa, hoặc WSL2 để dùng wheel vLLM bản Linux). GLM không tự tạo vì nằm ngoài Allowed Files.

### 6.7 Các quyết định kỹ thuật của GLM trong phạm vi spec (cần Neon xác nhận)

- `wer` để `null` cho clip ZH và chỉ chấm CER, vì `compute_wer` của harness tách từ theo khoảng trắng, một câu Trung không có dấu câu sẽ bị tính thành một "từ".
- Các chỉ số thêm ngoài spec (không thay thế chỉ số bắt buộc): `tail_commit_sla_ms`, `tail_commit_p50_within_sla`, `tail_commit_p95_within_sla`, `first_commit_latency`, `mean_committed_fraction_before_final_step`, `mean_committed_fraction_before_flush`, `flush_revised_commit_count`, khối `unguarded_*` của stress, `decode_options` đầy đủ, `benchmark_script_sha256`, `process_isolation`.
- "Guard mặc định" là ba ngưỡng mặc định của engine (`0.6`, `-1.0`, `2.4`); "guard tắt" là `1.0`, `-10.0`, `10.0`.
- `delta_vram_mb` = peak NVML toàn hệ thống trừ baseline đo ngay trước khi tải model (dùng để so với trần 1700 MB); `peak_vram_mb` là số NVML thô (so với trần 4800 MB). Đây là cách GLM hiểu yêu cầu ghi cả hai con số ở mục 5.1 của Work Order.
- Flush cuối có thể tinh chỉnh bề mặt của token đã commit: `en_04` (`slide?` → `slide,`), `en_08` (`Fourth` → `fourth`, clip duy nhất được đánh dấu `flush_revised_commit`). Nội dung token (không tính hoa/thường và dấu câu) không bị đổi ở clip nào; test kiểm tra điều này bằng khóa token.
- Command 1 cần mạng: hàm tải checkpoint gọi `snapshot_download` để đối chiếu với Hub rồi mới dùng bản cục bộ (luôn kiểm sha256); nếu mất mạng, hàm dùng bản cục bộ khi đủ file và hash khớp. Probe của Qwen cần truy cập HF và PyPI.

### 6.8 Minh bạch về quá trình chạy

- Lượt chạy bằng chứng đầu (15:09–15:11): Command 3 fail 1/284 (`test_real_streaming_trace_grows_monotonically_and_ends_with_one_tail_commit`) do giả định sai trong test của GLM (so chuỗi thô thay vì so khóa token). GLM sửa test, sửa thêm một lỗi dấu câu trong `comparison_summary` của `bench_asr.py`, rồi chạy lại cả 5 lệnh trong một lượt sạch lúc 15:17–15:20.
- Sau đó GLM đổi tên hai helper của file test (`_FakeSnapshot` → `_TelemetryReading`, `_fake_vram` → `_zero_vram_delta`) để chữ "fake" trong tên biến không bị hiểu nhầm là số liệu giả, và chạy lại các lệnh 3, 4, 5 lúc 2026-12-12 15:28:16 +07:00. `bench_asr.py` và `asr_benchmark.json` không đổi từ `2026-12-12T15:19:34+07:00` (fingerprint `148855861c899af6b600d6bca4b5ff737d269253fdb5d062119aea15527da003`), nên số liệu của lượt 15:17 chính là số liệu cuối.
- Các lỗi GLM tự phát hiện và sửa trong lúc chạy thử (ghi ở `PROGRESS_LOG.md`): parser đọc nhầm danh sách chuỗi PyPI; pin `vllm==0.14.0; extra == "vllm"` còn dính marker nên tạo URL hỏng; gõ sai `commmitted_before_flush` (ruff bắt được); chạy một candidate thất bại vẫn trả exit code 0.
- Số liệu giữa các lần chạy GPU lệch nhỏ (vài phần trăm). Báo cáo dùng trọn lượt chạy cuối; không có giá trị nào được chọn lọc từ các lượt khác.

## Phụ lục A — `pip freeze --all` ngay trước Command 1

```text
annotated-doc==0.0.7
annotated-types==0.8.0
anyio==4.16.0
attrs==26.1.0
av==19.0.2
capture-system-or-process-audio==1.4.1
certifi==2026.11.20
cffi==2.1.1
click==8.5.1
colorama==0.4.6
comtypes==1.5.0
ctranslate2==4.9.2
edge-tts==7.4.2
fastapi==0.168.0
faster-whisper==1.2.1
filelock==4.5.1
flatbuffers==26.12.11
frozenlist==1.8.0
fsspec==2026.9.0
h11==0.16.0
hf-xet==1.8.2
httpcore==1.0.9
httpcore2==2.18.1
httptools==0.9.0
httpx==0.29.0
httpx2==2.18.1
huggingface_hub==2.7.0
idna==3.22
iniconfig==2.3.1
multidict==7.2.1
numpy==2.5.5
nvidia-cublas-cu12==12.9.2.10
nvidia-cuda-nvrtc-cu12==12.9.86
nvidia-cudnn-cu12==9.29.0.40
nvidia-ml-py==13.620.70
onnxruntime==1.32.0
opentelemetry-api==1.46.1
packaging==26.4
pip==26.3.1
pluggy==1.7.0
propcache==0.5.4
protobuf==7.37.0
psutil==7.2.2
pycaw==20260927
pycparser==3.12
pydantic==2.14.4
pydantic-settings==2.16.4
pydantic_core==2.50.5
Pygments==2.21.0
pytest==9.2.0
pytest-asyncio==1.5.0
python-dotenv==1.2.4
PyYAML==6.0.4
ruff==0.17.7
scipy==1.18.1
sounddevice==0.5.6
soundfile==0.14.0
starlette==1.10.0
tabulate==0.10.0
tokenizers==0.23.3
tqdm==4.70.1
truststore==0.10.5
typing-inspection==0.4.5
typing_extensions==4.16.0
uvicorn==0.56.0
watchfiles==1.3.0
websockets==17.4
wheel==0.48.0
yarl==1.25.1
```

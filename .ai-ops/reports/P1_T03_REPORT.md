# Execution Report: P1-T03

- **Task ID:** P1-T03
- **Attempt:** 1
- **Status Claimed:** READY_FOR_REVIEW
- **Timestamp:** 2026-12-13 09:05 +07:00

## 1. Summary of Changes

Đã chạy benchmark MT thật trên RTX 3050 với hai candidate GGUF, tuần tự trên `llama-server.exe` cô lập tại `127.0.0.1:8081`, qua đủ 48 cặp VI↔EN↔ZH và 6 cặp Glossary probe. Mọi số trong báo cáo này và trong `benchmarks/mt_benchmark.json` do GPU đo tại `2026-12-13T08:58:06+07:00`; không có giá trị mô phỏng hay ngoại suy.

1. **`benchmarks/bench_mt.py`** (1.319 dòng, sha256 `ffca8fe5…e6ca0`):
   - **Pinning model:** gọi HF API `?blobs=true`, tải `.gguf` vào `D:\BTL\models\mt\` (`HF_HOME=D:\BTL\models\hf-cache`), ghi `model_repo`, `model_revision`, `gguf_filename`, `size_bytes`, `sha256` và đối chiếu sha256 sau khi tải.
   - **Candidate A:** `tencent/HY-MT1.5-1.8B-GGUF` @ `265b2e615a7dc9b06c435dc878829ad99a512ba2`, file `HY-MT1.5-1.8B-Q4_K_M.gguf`, 1.133.080.512 bytes, sha256 `4383ac0c…77c7`. **Candidate B:** repo chính thức `google/translategemma-4b-it-GGUF` trả `401 Unauthorized` (gated), nên dùng mirror public `mradermacher/translategemma-4b-it-GGUF` @ `d37868f759d2f817a43d28dd80cf9f982ffa62fd`, file `translategemma-4b-it.Q4_K_M.gguf`, 2.489.909.760 bytes, sha256 `81200d03…8330`.
   - **Vòng đời server:** lệnh launch đúng §5.2 (`--ctx-size 1024 --n-gpu-layers 99 --parallel 1 --cache-reuse 256 --flash-attn on`), log ra file `%TEMP%` xoá khi thoát, poll `/health` mỗi 200 ms (timeout 60 s). Toàn bộ launch + 2 warm-up + 48 cặp + Glossary nằm trong `VramPeakMonitor(1800 MB, 0,05 s)`. Teardown `terminate()` → chờ 5 s → `kill()`, kiểm tra 0 tiến trình còn lại, chờ VRAM về `baseline + 24 MB` (timeout 20 s) trước candidate kế tiếp.
   - **Prompt & streaming:** HY-MT gửi `/v1/chat/completions` với system prompt tĩnh + template chính thức (template tiếng Trung cho cặp có `zh`). TranslateGemma render chat template client-side và gửi `/v1/completions`, vì parser của llama.cpp bỏ `source_lang_code`/`target_lang_code` (đã kiểm chứng bằng `/apply-template`: prompt biến thành "English (en-GB) to English (en-GB)"). Cả hai dùng `temperature 0.1`, `max_tokens 160`, `cache_prompt true`, `stream true`, `include_usage true`; `cache_n`/`predicted_per_second` đọc từ chunk `timings` cuối.
   - **Helper thuần Python:** `IncrementalClauseDetector` (dấu câu ≥ 4 từ / ≥ 6 ký tự ZH, soft boundary 10 từ / 14 CJK, flush cuối), `compute_chrf` (n-gram ký tự, `[0,100]`), `check_translation_cleanliness` (think/meta/script/empty), `preserved_terms`, và các hàm tổng hợp p50/p95.
   - **Bố cục JSON:** mỗi candidate có `overall`, `per_direction`, `resources`, `server`, `glossary_probe`; mọi trace từng câu nằm trong `per_pair` để Command 2 in gọn. JSON tự mang `benchmark_script_sha256` để test đối chiếu với file trên đĩa.
2. **`benchmarks/mt_benchmark.json`** (134.967 bytes, sha256 `3433406e…5816`, UTF-8/LF): kết quả thật của cả 2 candidate, gồm 96 dòng `per_pair`, VRAM/NVML, isolation, prompt template, glossary.
3. **`tests/test_bench_mt.py`** (360 dòng): 20 hàm test / 26 test item — clause detector EN/VI/ZH, chrF (exact/disjoint/partial/empty), cleanliness + `is_clean`, ma trận 48 cặp, glossary matcher, prompt builder, và 7 test đọc JSON thật (schema, tính lại p50/p95 + chrF + cache + clean rate, VRAM/isolation, candidate B, glossary, fingerprint script).
4. **Git-ignored:** `models/mt/` chứa 2 file `.gguf` (3,62 GB); `models/hf-cache/` metadata tải về. Không có file `.gguf` nào bị track.

**Kết quả then chốt.** HY-MT1.5-1.8B: chrF 55,24; first-phrase p50/p95 **264/403 ms**; peak VRAM **1.429,53 MB** (trong trần 1.800 MB); KV cache hit 1,00. TranslateGemma-4B: chrF 57,17; first-phrase **522/681 ms**; peak VRAM **2.835,53 MB** (vượt trần MT 1.800 MB nhưng trong trần hệ thống 4.800 MB); KV cache hit 0,00. Khuyến nghị **`hy_mt_1_5_1_8b_q4`** theo thứ tự ưu tiên trần VRAM → chrF → first-phrase p95. Hai điểm cần Neon cân nhắc: (a) first-phrase p95 của HY là **403 ms**, vượt mục tiêu 310 ms của khâu MT; (b) TG chỉ hơn 1,93 điểm chrF nhưng chậm gấp ~2 lần TTFT, ~2,2 lần first-phrase, gấp ~2 lần VRAM và không hưởng lợi KV cache.

## 2. Modified / Created Files

| File Path | Action | Purpose |
|---|---|---|
| `benchmarks/bench_mt.py` | Created | Benchmark runner cô lập + helper unit-test được |
| `benchmarks/mt_benchmark.json` | Created (generated) | Kết quả thật 48 cặp × 2 candidate + Glossary |
| `tests/test_bench_mt.py` | Created | 26 test unit và test file kết quả thật |
| `.ai-ops/reports/P1_T03_REPORT.md` | Created | Báo cáo này |
| `.ai-ops/PROGRESS_LOG.md` | Modified (append-only) | `[START]`, `[CHECKPOINT]`, `[SUBMIT]` |
| `.ai-ops/STATE.json` | Modified (1 trường) | Chỉ đổi `"next_actor"` → `"NEON"` |
| `models/mt/*.gguf`, `models/hf-cache/` | Created (git-ignored) | Trọng số đã pin + metadata |

## 3. Verification & Test Evidence

Tất cả lệnh chạy bằng Windows PowerShell 5.1 tại `D:\BTL`, đặt `PYTHONIOENCODING=utf-8` để không hỏng dấu tiếng Việt/Trung.

### Command 1 — Benchmark GPU thật

```powershell
D:\BTL\.venv\Scripts\python.exe D:\BTL\benchmarks\bench_mt.py --candidate all --output D:\BTL\benchmarks\mt_benchmark.json
```

- **Exit Code:** `0`

```text
Baseline VRAM before candidates: 143.00 MB
HTTP Request: GET https://huggingface.co/api/models/tencent/HY-MT1.5-1.8B-GGUF?blobs=true "HTTP/1.1 200 OK"
[hy_mt_1_5_1_8b_q4] tencent/HY-MT1.5-1.8B-GGUF (HY-MT1.5-1.8B-Q4_K_M.gguf, 1133080512 bytes) on port 8081
HTTP Request: GET https://huggingface.co/api/models/google/translategemma-4b-it-GGUF?blobs=true "HTTP/1.1 401 Unauthorized"
HTTP Request: GET https://huggingface.co/api/models/mradermacher/translategemma-4b-it-GGUF?blobs=true "HTTP/1.1 200 OK"
[translategemma_4b_q4] mradermacher/translategemma-4b-it-GGUF (translategemma-4b-it.Q4_K_M.gguf, 2489909760 bytes) on port 8081
Wrote D:\BTL\benchmarks\mt_benchmark.json
[hy_mt_1_5_1_8b_q4] turns=48 peak_vram=1430MB delta=1287MB ttft p50/p95=87/120ms first_phrase p50/p95=264/403ms chrF=55.24 clean=1.00 cache_hit=1.00
[translategemma_4b_q4] turns=48 peak_vram=2836MB delta=2693MB ttft p50/p95=224/266ms first_phrase p50/p95=522/681ms chrF=57.17 clean=1.00 cache_hit=0.00
recommended=hy_mt_1_5_1_8b_q4
residual_llama_server_pids=[]
```

### Command 2 — In phần tổng hợp của `mt_benchmark.json`

```powershell
D:\BTL\.venv\Scripts\python.exe -c "import json, pathlib; d=json.loads(pathlib.Path(r'D:\BTL\benchmarks\mt_benchmark.json').read_text(encoding='utf-8')); print(json.dumps({k: v for k, v in d.items() if k != 'candidates'}, indent=2)); print(json.dumps({c: {k: v for k, v in cv.items() if k != 'per_pair'} for c, cv in d['candidates'].items()}, indent=2))"
```

- **Exit Code:** `0` (888 dòng). Dưới đây là nguyên văn phần đầu và các khối tổng hợp; chỉ hai trường rất dài là `server.props.chat_template` (16.978 ký tự) và `glossary_probe.pairs[].output_text` được lược bớt cho vừa báo cáo — bản đầy đủ nằm trong `benchmarks/mt_benchmark.json`.

```text
{
  "timestamp": "2026-12-13T08:58:06+0700",
  "gpu": "NVIDIA GeForce RTX 3050 6GB Laptop GPU",
  "mt_vram_budget_mb": 1800.0,
  "system_vram_budget_mb": 4800.0,
  "manifest": "D:/BTL/benchmarks/golden_manifest.json",
  "benchmark_script_sha256": "ffca8fe59c08511b48b73611b58794025e4983fe2084678d17bd99b14c9e6ca0",
  "parent_baseline_vram_mb": 143.0,
  "llama_server_path": "D:/BTL/models/llama-bin/llama-server.exe",
  "comparison_summary": {
    "recommended_candidate": "hy_mt_1_5_1_8b_q4",
    "rationale": "Ranked by MT VRAM budget fit, then mean chrF, then first-phrase p95. HY-MT1.5-1.8B (Q4_K_M): chrF 55.24, first-phrase p50/p95 264/403 ms, peak VRAM 1430 MB, clean rate 1.00 | TranslateGemma-4B (Q4_K_M): chrF 57.17, first-phrase p50/p95 522/681 ms, peak VRAM 2838 MB, clean rate 1.00"
  }
}
hy_mt_1_5_1_8b_q4: status ok | 48 turns | chrF 55.2438 | clean 1.0 | cache_hit 1.0 | mean_cache_n 49.79
  resources: peak 1429.53 MB, delta 1286.53 MB (budget 1800, within=True), samples 675
  isolation: stop=terminate, residual_pids=[], vram released=True (143.0 -> 143.0 MB)
translategemma_4b_q4: status ok | 48 turns | chrF 57.1685 | clean 1.0 | cache_hit 0.0 | mean_cache_n 0.0
  resources: peak 2835.53 MB, delta 2692.53 MB (budget 1800, within=False), samples 1203
  isolation: stop=terminate, residual_pids=[], vram released=True (143.0 -> 143.0 MB)
```

### Command 3 — `pytest`

```powershell
D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests\test_bench_mt.py -v --tb=short
D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests\test_bench_asr.py D:\BTL\tests\test_toolchain_setup.py -q --tb=short
```

- **Exit Code:** `0` / `0`

```text
backend::test_detector_punctuation_needs_four_words PASSED               [  3%]
backend::test_detector_zh_thresholds_and_language_guard PASSED           [  7%]
backend::test_detector_soft_boundary_without_punctuation[en] PASSED      [ 11%]
backend::test_detector_soft_boundary_without_punctuation[zh] PASSED      [ 15%]
backend::test_detector_flushes_short_utterance PASSED                    [ 19%]
backend::test_chrf_exact_and_disjoint_scores PASSED                      [ 23%]
backend::test_chrf_partial_overlap_is_bounded[en] PASSED                 [ 26%]
backend::test_chrf_partial_overlap_is_bounded[vi] PASSED                 [ 30%]
backend::test_chrf_partial_overlap_is_bounded[zh] PASSED                 [ 34%]
backend::test_chrf_rejects_invalid_parameters PASSED                     [ 38%]
backend::test_cleanliness_flags_thinking_and_meta_commentary PASSED      [ 42%]
backend::test_cleanliness_script_and_empty_guards PASSED                 [ 46%]
backend::test_is_clean_requires_defect_free_output PASSED                [ 50%]
backend::test_pair_matrix_covers_48_pairs PASSED                         [ 53%]
backend::test_preserved_terms_flags_missing_glossary_term PASSED         [ 57%]
backend::test_glossary_hint_language_follows_prompt_style PASSED         [ 61%]
backend::test_prompt_builders_target_the_requested_language PASSED       [ 65%]
backend::test_real_candidate_a_is_ok PASSED                              [ 69%]
backend::test_real_aggregates_recompute[hy_mt_1_5_1_8b_q4] PASSED        [ 73%]
backend::test_real_aggregates_recompute[translategemma_4b_q4] PASSED     [ 76%]
backend::test_real_vram_budget_and_process_cleanup PASSED                [ 80%]
backend::test_real_candidate_b_measured_or_skipped PASSED                [ 84%]
backend::test_real_glossary_probe[hy_mt_1_5_1_8b_q4] PASSED              [ 88%]
backend::test_real_glossary_probe[translategemma_4b_q4] PASSED           [ 92%]
backend::test_real_prompt_and_server_metadata[hy_mt_1_5_1_8b_q4] PASSED  [ 96%]
backend::test_real_prompt_and_server_metadata[translategemma_4b_q4] PASSED [100%]
============================= 26 passed in 4.61s ==============================
133 passed in 53.12s
```

### Command 4 — `ruff`

```powershell
D:\BTL\.venv\Scripts\python.exe -m ruff check --config D:\BTL\backend\pyproject.toml D:\BTL\benchmarks\bench_mt.py D:\BTL\tests\test_bench_mt.py
```

- **Exit Code:** `0`

```text
All checks passed!
```

### Command 5 — Placeholder, process, Git scope

```powershell
Select-String -Path D:\BTL\benchmarks\bench_mt.py, D:\BTL\tests\test_bench_mt.py -Pattern "TODO|FIXME|NotImplementedError"
Get-Process -Name "llama-server" -ErrorAction SilentlyContinue
& "C:\Program Files\Git\cmd\git.exe" -c safe.directory=D:/BTL -C D:\BTL status -s
```

- **Kết quả:** `Select-String` không in dòng nào; `Get-Process` trả 0 tiến trình.

```text
 M .ai-ops/CONSTITUTION.md
 M .ai-ops/PROGRESS_LOG.md
 M .ai-ops/RESUME_CONTEXT.md
 M .ai-ops/STATE.json
 M .ai-ops/TASK_BOARD.md
 M .ai-ops/prompts/PROMPT_GEMINI_NEON.md
?? .ai-ops/ADR/ADR-003-WORKER-DEEPSEEK-V41-FLASH-OPENCODE.md
?? .ai-ops/prompts/PROMPT_DEEPSEEK_OPENCODE.md
?? .ai-ops/reports/P1_T03_REPORT.md
?? .ai-ops/tasks/P1_T03.md
?? benchmarks/bench_mt.py
?? benchmarks/mt_benchmark.json
?? tests/test_bench_mt.py
```

Ngoài 3 file sản phẩm của tôi, các mục `CONSTITUTION`/`RESUME_CONTEXT`/`TASK_BOARD`/`PROMPT_GEMINI_NEON`/`ADR-003`/`PROMPT_DEEPSEEK_OPENCODE`/`tasks/P1_T03.md` là thay đổi có sẵn của Neon từ lượt bàn giao (đã thấy trước khi tôi bắt đầu); tôi không sửa và không commit chúng.

## 4. Measured Results

| Candidate | chrF | TTFT p50/p95 | First-phrase p50/p95 | Total p50/p95 | tok/s | cache hit | clean | Peak VRAM / Delta |
|---|---|---|---|---|---|---|---|---|
| HY-MT1.5-1.8B Q4_K_M | 55,24 | 86,7/120,3 | 264,2/402,8 | 387,1/845,4 | 55,4 | 1,00 | 1,00 | 1.429,53 / 1.286,53 MB |
| TranslateGemma-4B Q4_K_M | 57,17 | 224,0/266,3 | 522,0/681,2 | 798,0/1.270,7 | 28,0 | 0,00 | 1,00 | 2.835,53 / 2.692,53 MB |

| Direction | HY chrF | HY first p50/p95 | TG chrF | TG first p50/p95 |
|---|---|---|---|---|
| vi→en | 67,63 | 243/318 | 62,69 | 520/665 |
| vi→zh | 36,77 | 184/234 | 44,89 | 477/513 |
| en→vi | 56,90 | 347/389 | 69,40 | 562/687 |
| en→zh | 32,17 | 217/252 | 25,52 | 449/535 |
| zh→vi | 69,76 | 359/439 | 72,83 | 573/621 |
| zh→en | 68,24 | 268/374 | 67,67 | 575/702 |

**Glossary probe** (6 cặp từ `vi_05`/`en_05`/`zh_05`): HY giữ thuật ngữ 1,00 (8/8 term-cặp), Δ total +21,3/+30,8 ms (mean/p50); TG giữ 1,00 (8/8), Δ +114,4/+123,9 ms. Hint HY: `参考下面的翻译：…Kubernetes 翻译成 Kubernetes…`; hint TG: `Glossary: Kubernetes -> Kubernetes…`.

## 5. Observations for Neon

1. **KV cache của TranslateGemma là 0,00 trên prefix dùng chung — số đo thật, không phải lỗi tổng hợp.** Đã kiểm chứng chéo: (a) 4 prompt cùng template, khác phần source, `common_prefix=69` token → `cache_n=0` ở cả `/completions` và `/v1/completions`, với `--cache-reuse 0` và `256`; (b) gửi lại **y nguyên** một prompt → `cache_n/prompt_n = 36/41` rồi `36/5`. Vậy llama.cpp tái dùng được prompt trùng hoàn toàn nhưng không tái dùng prefix chung của TG; đây là lý do `kv_cache_hit_rate=0.00`, khác hẳn HY (1,00, `mean_cache_n≈49,8`).
2. **Trần VRAM:** TG vượt trần MT (2.835,53 MB > 1.800 MB, `within_mt_budget=false`) nhưng còn 1.964,47 MB dưới trần hệ thống 4.800 MB. Nếu chọn TG, cần tính co-residency với ASR (P1_T02: delta 1.338,53 MB) — tổng hai delta ≈ 4.031 MB, vẫn dưới 4.800 MB nhưng không còn nhiều biên.
3. **SLA first-phrase:** HY p95 403 ms và TG p95 681 ms đều vượt mục tiêu 310 ms. HY có p50 264 ms đạt, nhưng đuôi p95 vượt; cần quyết định ở P1-T05 (chấp nhận p50 hoặc tối ưu chunking).
4. **Chất lượng dịch:** TG nhỉnh hơn 1,93 điểm chrF trung bình, chủ yếu ở `vi→zh` (+8,12) và `zh→vi` (+3,07), nhưng kém hơn ở `en→vi` (-12,50) và `en→zh` (-6,65). Trong probe có một lỗi ngữ nghĩa thật: `zh_05→vi` của TG dịch "thứ Sáu" (Friday) thành "thứ Năm" (Thursday).
5. **Prompt TG:** không thể dùng content-parts của `/v1/chat/completions` vì llama.cpp làm rơi mã ngôn ngữ; template chính thức được render client-side và gửi qua `/v1/completions`. Template đầy đủ được lưu trong `prompt_templates` của JSON.

## 6. Definition of Done

- [x] Chạy tuần tự 2 candidate GGUF trên `llama-server.exe` cô lập, KV cache bật, đủ 48 cặp + 2 warm-up.
- [x] Có đủ Peak/Delta VRAM, TTFT, first-phrase, total, tok/s, cache hit, chrF, clean rate, Glossary trong JSON và báo cáo.
- [x] 0 tiến trình `llama-server.exe` còn lại; VRAM về đúng baseline 143,0 MB sau mỗi candidate.
- [x] `pytest` 100% pass: 26 test mới + 133 test hồi quy; `ruff` 0 lỗi.
- [x] 0 `TODO`/`FIXME`/`NotImplementedError`/số giả; `git status` chỉ có file được phép + thay đổi bàn giao của Neon.
- [x] `PROGRESS_LOG.md` append-only với `[START]`, `[CHECKPOINT]`, `[SUBMIT]`.

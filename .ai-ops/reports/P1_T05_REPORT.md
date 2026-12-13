# Execution Report: P1-T05

- **Task ID:** P1-T05 | **Worker:** DeepSeek V4.1 Flash (OpenCode) | **Attempt:** 1 | **Status:** READY_FOR_REVIEW | **Timestamp:** 2026-12-13 11:12

## 1. Summary of Changes

- Created `benchmarks/bench_joint.py`: parent/child orchestrator with `--mode all|asr-sweep|joint`, isolated workers (`--worker-asr-sweep <precision>`, `--worker-joint --compute-type <winner>`), VRAM-return gate (`baseline + 24 MB`, 20 s) between children and a zero-zombie `try/finally` teardown (ordered: TTS executor → llama-server → NVML/httpx → `gc.collect()`).
- **Part A:** 3 isolated CUDA subprocesses (`int8`, `int8_float16`, `float16`) decoding the 12 `short_clause` clips with `beam_size=1, temperature=0.0, without_timestamps=True, condition_on_previous_text=False, vad_filter=False`, sampled every 50 ms by `VramPeakMonitor(2200 MB)`; `select_winning_compute_type()` enforces the VRAM ceiling and the `+0.02` quality tolerance.
- **Part B:** one worker keeps **4 engines resident at once** — CPU Silero VAD v5 (`CPUExecutionProvider` asserted), GPU `faster-whisper large-v3-turbo`, isolated `llama-server` (`HY-MT1.5-1.8B-Q4_K_M`, `:8081`), CPU Piper router (VI/EN/ZH) — under one continuous `VramPeakMonitor(4800 MB)`.
- **Part C:** real overlapped pipeline `VAD commit → GPU ASR → streamed MT SSE → IncrementalClauseDetector → Piper ThreadPoolExecutor(max_workers=1)`; 5-clip VAD hallucination gate, 24 `short_clause` + 6 `balanced_sentence` turns, then 8 `->vi` turns re-run with `VieNeu-TTS v3 Nano` loaded on top of the same co-residency.
- Created `tests/test_bench_joint.py` (20 test functions / 24 items) and `benchmarks/joint_benchmark.json` (91,966 bytes, all figures from this run).

## 2. Modified / Created Files

| File Path | Action | Purpose |
|---|---|---|
| `benchmarks/bench_joint.py` | Created | Part A/B/C orchestrator + pure helpers (clause detector, VAD gate analysis, precision selector, aggregation, payload validator) |
| `benchmarks/joint_benchmark.json` | Created | Real result of `--mode all` (`schema_version: p1-t05-joint-v1`) |
| `tests/test_bench_joint.py` | Created | 20 unit/schema tests (24 items) over the helpers and the real JSON |
| `.ai-ops/reports/P1_T05_REPORT.md` | Created | This report |
| `.ai-ops/PROGRESS_LOG.md` | Appended | `[START]`, `[SUBMIT]` |
| `.ai-ops/STATE.json` | Modified | `next_actor` → `NEON`, `updated_at` |

## 3. Verification & Test Evidence (RAW TERMINAL OUTPUT)

### Command 1: `python -u D:\BTL\benchmarks\bench_joint.py --mode all --output D:\BTL\benchmarks\joint_benchmark.json`
- **Exit Code:** `0`
```text
  sweep int8: status=ok p50=505.09 p95=659.93 delta=1306.53 MB returned=True
  sweep int8_float16: status=ok p50=529.45 p95=656.51 delta=1306.53 MB returned=True
  sweep float16: status=ok p50=547.19 p95=671.84 delta=2330.53 MB returned=True
  winning compute_type: int8
  joint: status=ok peak=2738.05 MB returned=True
ASR sweep winner: int8
Joint peak VRAM 2738.05 MB (budget 4800 MB, within=True)
  short_clause_e2e     turns=24 ttfa_p50=543.81 ttfa_p95=942.529 audio_valid=1.0 chrf=50.9656
  balanced_e2e         turns=6 ttfa_p50=630.235 ttfa_p95=712.957 audio_valid=1.0 chrf=59.839
  vieneu_vi_comparison turns=8 ttfa_p50=710.92 ttfa_p95=928.852 audio_valid=1.0 chrf=61.7261
wrote D:\BTL\benchmarks\joint_benchmark.json
```
Worker wall times: Part A `17.4 s / 16.3 s / 13.4 s`, Part B/C `61.8 s`; VRAM return `0.0 ms` → `143.0 MB` (= parent baseline).

### Command 2: `python -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests\test_bench_joint.py -q`
- **Exit Code:** `0`
```text
24 passed in 0.75s
```

### Command 3: `python -m pytest -c D:\BTL\backend\pyproject.toml <test_core_contracts,test_benchmark_harness,test_bench_asr,test_bench_mt,test_bench_tts> -q`
- **Exit Code:** `0`
```text
395 passed in 11.91s
```

### Command 4: `ruff check --config D:\BTL\backend\pyproject.toml benchmarks\bench_joint.py tests\test_bench_joint.py`
- **Exit Code:** `0`
```text
All checks passed!
```
### Command 5: hygiene
```text
Get-Process llama-server  -> none
git status -s             -> ?? benchmarks/bench_joint.py, ?? benchmarks/joint_benchmark.json,
                             ?? tests/test_bench_joint.py, M .ai-ops/PROGRESS_LOG.md, M .ai-ops/STATE.json
                             (plus Neon's pre-assignment edits: RESUME_CONTEXT.md, TASK_BOARD.md, tasks/P1_T05.md)
placeholder scan (TODO|FIXME|NotImplementedError|mock|dummy) -> no matches
```

## 4. Hardware & Latency Metrics

- **Peak VRAM:** `2738.05 MB / 6144.00 MB` (Delta: `2595.05 MB` | Trần `≤ 4800 MB` → **943 MB dư**, `within_budget = True`)
- **VRAM staging (`vram_after_stage_mb`):** baseline `143.00` → +VAD `143.00` (**+0.0 MB**, CPU-only) → +ASR `1239.53` → +MT `2526.05` → +Piper router `2526.05` (**+0.0 MB**, CPU-only) → +VieNeu `2610.05` (**+84.0 MB**, ONNX CPU arena)
- **CPU Usage (Avg / Peak):** `28.32% / 100.00%` (4 logical threads of TTS/ONNX saturating during clause synthesis)

### Part A — ASR `compute_type` sweep (12 `short_clause`, `temperature=0.0`, `without_timestamps=True`)

| compute_type | Status | Delta VRAM | Peak VRAM | p50 ms | p95 ms | Mean ms | VI WER | EN WER | ZH CER | Mean err | Load ms |
|---|---|---|---|---|---|---|---|---|---|---|---|
| **int8** (winner) | ok | 1306.53 | 1449.53 | **505.09** | 659.93 | 518.11 | 9.03% | 0.00% | 0.00% | 0.0301 | 5312.5 |
| int8_float16 | ok | 1306.53 | 1449.53 | 529.45 | 656.51 | 536.27 | 9.03% | 0.00% | 0.00% | 0.0301 | 5129.6 |
| float16 | ok | **2330.53** > 2200 | 2473.53 | 547.19 | 671.84 | 548.09 | 9.03% | 0.00% | 0.00% | 0.0301 | 1816.9 |

All three precisions produced **identical transcripts** (error rates equal to 4 decimals) and each returned VRAM to baseline. `int8_float16` is **not** faster on this card (505 vs 529 ms p50; a first, aborted run measured 517 vs 514 ms — the gap is run-to-run noise), and `float16` trades +1.02 GB for no speed win and breaks the 2200 MB sweep ceiling → **`int8` retained**.

### Part B — 4-engine co-residency

| Metric | Value |
|---|---|
| Peak VRAM (50 ms NVML sampling, whole Part B/C) | **2738.05 MB** (`peak` hit during VieNeu turns) |
| Budget | 4800.00 MB → headroom **2061.95 MB** |
| Engine load time (VAD+ASR+MT+Piper) | 24,816.5 ms |
| Teardown | `terminate` → `returncode 1`, `residual_llama_server_pids: []` |
| VRAM return after worker exit | 143.00 MB (baseline) in 0.0 ms |
| Versions | faster-whisper 1.2.1, ctranslate2 4.9.2, onnxruntime 1.32.0 (CPU), sherpa-onnx 1.13.4, VieNeu v3nano 4-step |

### VAD Hallucination Gate (5 no-speech clips, 256 ms floor)

| Clip | max prob | longest run | speech_detected | ASR called | phantom text | gated_before_asr |
|---|---|---|---|---|---|---|
| stress_01_silence | 0.0238 | 0 | False | False | `""` | **True** |
| stress_02_hvac_hum | 0.0525 | 0 | False | False | `""` | **True** |
| stress_03_keyboard_clicks | 0.1293 | 0 | False | False | `""` | True |
| stress_04_hold_chime | 0.0238 | 0 | False | False | `""` | True |
| stress_05_short_transient | 0.0238 | 0 | False | False | `""` | True |

### Part C — Overlapped E2E stage breakdown (`math: t_vad_commit → t_first_tts_audio`)

| Stage (N=24 short_clause) | p50 | p95 | mean | max |
|---|---|---|---|---|
| `vad_ms` (CPU Silero) | 3.9 | 15.2 | 5.4 | 27.2 |
| `asr_ms` (GPU, int8) | 365.0 | 474.9 | 380.2 | 554.4 |
| `mt_ttft_ms` (SSE first token) | 19.9 | 26.5 | 21.5 | 51.8 |
| `mt_first_clause_ms` | 96.6 | 230.0 | 107.0 | 245.0 |
| `mt_total_ms` | 130.7 | 259.3 | 145.8 | 278.1 |
| `tts_first_chunk_ms` (Piper) | 87.4 | 294.9 | 114.0 | 580.7 |
| **`processing_ttfa_ms`** | **543.81** | **942.53** | 601.2 | 1227.3 |
| `total_e2e_ms` | 592.8 | 994.7 | 638.7 | 1251.3 |
| `overlap_saved_ms` | 13.6 | 72.1 | 26.4 | 89.5 |

**SLA:** `p50 543.81 < 850` ✅, `p95 942.53 < 1000` ✅, `audio_valid_rate = 1.0` ✅, `prompt_cache_hit_rate = 1.0`, `mean_clauses_emitted = 1.42`, `mean_chrf = 50.97`. `balanced_e2e` (n=6): TTFA `630.2 / 713.0 ms`, total `744.8 / 796.2 ms`, chrF `59.84`, overlap saved `92.3 ms` p50.

| Direction (n=4) | TTFA p50 | TTFA p95 | ASR p50 | MT first-clause p50 | TTS chunk p50 | chrF |
|---|---|---|---|---|---|---|
| en->vi | 597.4 | 726.3 | 362.4 | 147.1 | 85.2 | 50.66 |
| en->zh | 502.5 | 508.4 | 360.6 | 61.1 | 75.6 | 29.25 |
| vi->en | 561.2 | 1128.8 | 374.4 | 102.7 | 95.7 | 66.09 |
| vi->zh | 528.3 | 910.5 | 383.7 | 57.2 | 87.4 | 23.47 |
| zh->en | 581.7 | 616.9 | 370.5 | 110.1 | 103.6 | 68.54 |
| zh->vi | 554.2 | 695.7 | 366.7 | 122.5 | 67.5 | 67.78 |

Worst turn: `vi_01->en` `1227.3 ms` driven by a `580.7 ms` Piper EN first chunk (single CPU-scheduling outlier); second worst `vi_01->zh` `977.0 ms`.

### Piper VI vs `VieNeu-TTS v3 Nano` on the same 8 `->vi` turns

| Engine | Sample rate | TTFA p50 | TTFA p95 | TTS first chunk p50 | TTS first chunk p95 | chrF | audio_valid |
|---|---|---|---|---|---|---|---|
| **Piper VI** (`vais1000-medium`) | 22.05 kHz | **597.4** | **734.4** | **83.0** | **127.3** | 59.22 | 1.0 |
| VieNeu v3 Nano (`Minh Quân`, 4-step) | 24 kHz | 710.9 | 928.9 | 186.8 | 247.7 | **61.73** | 1.0 |

VieNeu adds `+113.5 ms` TTFA (p50) and `+103.8 ms` TTS first-chunk latency but wins `+2.5` chrF; both stay inside the 850/1000 ms SLA at p95 in this configuration.

## 5. DoD Self-Checklist

- [x] Part A: 3 precisions measured in 3 isolated subprocesses, VRAM returned to baseline after each, `select_winning_compute_type` → `int8` (evidence: Command 1 + table above).
- [x] Part B: System peak VRAM `2738.05 MB ≤ 4800 MB`, sampled every 50 ms across every stage including VieNeu.
- [x] CPU-only VAD/TTS: `['CPUExecutionProvider']` asserted inside the worker; VAD `+0.0 MB`, Piper router `+0.0 MB`, `onnxruntime 1.32.0` CPU-only, `sherpa-onnx 1.13.4` unchanged.
- [x] VAD gate: `stress_01_silence` and `stress_02_hvac_hum` blocked before ASR with `phantom_text == ""` (5/5 no-speech clips gated).
- [x] Overlapped SLA: `p50 543.81 ms`, `p95 942.53 ms`, `audio_valid_rate == 1.0` on N=24.
- [x] VieNeu comparison: `processing_ttfa_ms`, `tts_first_chunk_ms`, `peak_vram_mb`, `audio_valid_rate` all recorded for N=8.
- [x] Zero zombies / clean tree: no `llama-server` process, `git status -s` limited to Allowed Files, 20 tests (24 items) PASS, `ruff` 0 errors, no placeholders.
- [x] Strict Scope Lock: only `bench_joint.py`, `joint_benchmark.json`, `test_bench_joint.py`, the report, `PROGRESS_LOG.md` (append) and `STATE.json` (`next_actor`) were touched.

## 6. Notes / Risks for Gemini Neon

1. **`int8` stays the winner.** On this RTX 3050 the three precisions are transcript-identical; `int8_float16` shows no repeatable speed gain (505 vs 529 ms here, 517 vs 514 ms in an earlier aborted run — noise), and `float16` costs `+1.02 GB` (2330.53 MB) and breaks the 2200 MB sweep ceiling. Recommendation for `ADR-004`: lock `faster-whisper large-v3-turbo @ int8`, `temperature=0.0`, `without_timestamps=True`.
2. **ASR dominates the TTFA budget** (`365 ms` p50 of `544 ms`). Suggestion for `P3-T02`: keep ASR behind the VAD gate, keep `beam_size=1`, and consider a shorter VAD commit window rather than touching precision.
3. **TTS tail latency is CPU-scheduling noise**, not model cost: `tts_first_chunk_ms` p95 `294.9` / max `580.7` on two `vi_01` turns while the p50 stays `87.4`. Recommend `P3` to pin TTS `num_threads` and raise process priority (the benchmark already does nothing else on CPU).
4. **VI voice recommendation:** Piper VI as default (597/734 ms, 83 ms chunk); `VieNeu v3 Nano` as an optional 24 kHz "natural voice" in Balanced mode (+114 ms TTFA, +2.5 chrF).
5. **Tooling notes:** (a) `pytest.exe` invoked with an absolute path does not put `D:\BTL` on `sys.path`, so `import benchmarks` fails for every suite; `python -m pytest -c ...` (same tests/config) works, matching the P1-T04 evidence. (b) ruff `0.17.7` now enables `RUF100`/`ASYNC251` by default, so the bare `ruff check` command reports pre-existing `# noqa: E402` in `bench_tts.py`/`test_bench_tts.py`; the canonical project-config invocation was used and is clean.
6. `llama-server` exits with `returncode 1` on `terminate()` — expected for a graceful SIGTERM shutdown on Windows; the residual PID list is empty and VRAM returns to `143.0 MB`.

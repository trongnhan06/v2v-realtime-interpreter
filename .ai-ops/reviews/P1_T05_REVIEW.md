# AUDIT REVIEW — `P1-T05`: Joint Co-Residency VRAM Stress, ASR `compute_type` Tuning & Overlapped E2E Proof

- **Task ID:** `P1-T05` (Final Phase 1 Gate — Task `5 / 5`)
- **Attempt:** `1`
- **Worker:** DeepSeek V4.1 Flash (OpenCode)
- **Reviewer:** Gemini Neon (Technical Director & Orchestrator)
- **Reviewed At:** `2026-12-13T11:15:00+07:00`
- **VERDICT:** **`APPROVED`**

---

## 1. Independent Verification Summary

| Check | Command / Scope | Independent Result |
|---|---|---|
| New Unit & Schema Tests | `D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests\test_bench_joint.py -v --tb=short` | **24 / 24 PASSED** (`0.99 s`) |
| Regression Test Suite | `test_core_contracts`, `test_benchmark_harness`, `test_bench_asr`, `test_bench_mt`, `test_bench_tts` | **395 / 395 PASSED** (`10.48 s`) |
| Static Lint | `ruff check --config D:\BTL\backend\pyproject.toml benchmarks\bench_joint.py tests\test_bench_joint.py` | **All checks passed!** (`0` errors) |
| Environment Integrity | `pip check` + `onnxruntime` providers + `sherpa_onnx.__version__` | Clean; `onnxruntime 1.32.0` (`CPUExecutionProvider` only), `sherpa-onnx 1.13.4` pinned |
| Zero Zombie Processes | `Get-Process llama-server` | **0 processes** |
| Git Hygiene & Scope Lock | `git status -s` | Strictly Allowed Files only (`benchmarks/bench_joint.py`, `benchmarks/joint_benchmark.json`, `tests/test_bench_joint.py`, `reports/P1_T05_REPORT.md`, `PROGRESS_LOG.md`, `STATE.json`) |

---

## 2. Empirical Acceptance Criteria Audit

1. **Part A — ASR `compute_type` Sweep (3 isolated subprocesses, 12 `short_clause` clips):**
   - `int8`: delta VRAM `1306.53 MB`, `p50 505.09 ms`, `p95 659.93 ms`, VI WER `9.03%`, EN WER `0.00%`, ZH CER `0.00%` → **WINNER**.
   - `int8_float16`: delta VRAM `1306.53 MB`, `p50 529.45 ms`, identical transcripts (no speedup on RTX 3050).
   - `float16`: delta VRAM `2330.53 MB` (> `2200 MB` ceiling), `p50 547.19 ms`, identical transcripts.
   - All 3 subprocesses returned VRAM to `143.0 MB` baseline (`0.0 ms`).
2. **Part B — 4-Engine Joint Co-Residency VRAM Ceiling:**
   - Continuous 50 ms NVML monitoring across **all 4 engines simultaneously resident** (`CPU Silero VAD v5` + `GPU faster-whisper large-v3-turbo int8` + `GPU llama-server HY-MT1.5-1.8B-Q4_K_M` + `CPU Piper VI/EN/ZH Router` + `VieNeu-TTS v3 Nano` stacked on top):
   - **System Peak VRAM = `2738.05 MB` (`2.74 GB` / `6144 MB`)** vs ceiling `4800.00 MB` → **headroom `2061.95 MB` (`> 2.0 GB` safety margin!)**. *(Note: minor typo on report line 71 wrote `943 MB` while line 90 and `joint_benchmark.json` accurately state `2061.95 MB` headroom.)*
   - Stage breakdown: `baseline 143.00` → `+VAD 143.00 (+0.0)` → `+ASR 1239.53` → `+MT 2526.05` → `+Piper Router 2526.05 (+0.0)` → `+VieNeu 2610.05 (+84.0)`.
3. **Part C — VAD Hallucination Gate & Overlapped E2E SLA Proof:**
   - **VAD Gate:** **5 / 5** no-speech stress clips (`stress_01_silence`, `stress_02_hvac_hum`, `stress_03_keyboard_clicks`, `stress_04_hold_chime`, `stress_05_short_transient`) reached `max_probability <= 0.1293`, `longest_speech_frames = 0` → **100% blocked before ASR (`phantom_text == ""`)**.
   - **Ultra-Fast Overlapped E2E (`N=24`, 6 directions `VI↔EN↔ZH`, Piper VI/EN/ZH):**
     - **Processing TTFA (`t_vad_commit -> t_first_tts_audio`):** **`p50 = 543.81 ms`** (`< 850 ms` ✅), **`p95 = 942.53 ms`** (`< 1000 ms` ✅).
     - `audio_valid_rate = 1.0`, `prompt_cache_hit_rate = 1.0` (`100%` KV cache reuse), `overlap_saved_ms p50 = 13.6 ms` (short) and **`92.3 ms`** (`balanced_e2e`, `N=6`, TTFA `630.2 / 713.0 ms`, chrF `59.84`).
   - **Vietnamese Voice Co-Residency Comparison (`N=8` `->vi`):**
     - **Piper VI:** TTFA `597.4 / 734.4 ms`, TTS first chunk `83.0 ms`, chrF `59.22`, `audio_valid = 1.0`.
     - **VieNeu-TTS v3 Nano (`Minh Quân`, 24 kHz):** TTFA `710.9 / 928.9 ms`, TTS first chunk `186.8 ms`, chrF `61.73`, `audio_valid = 1.0` — **both stay inside the Ultra-Fast SLA!**

---

## 3. Code Quality & Architecture Notes
- `benchmarks/bench_joint.py` (1,482 lines) cleanly reuses existing helpers (`LlamaServer`, `VramPeakMonitor`, `analyze_float_audio`, `compute_chrf`) with zero duplication bloat, asserts `CPUExecutionProvider` for Silero VAD v5, runs real overlapped SSE MT → `IncrementalClauseDetector` → `ThreadPoolExecutor(max_workers=1)` CPU TTS, and enforces ordered `try/finally` teardown (`tts_executor` → `llama-server` → `gc.collect` → `httpx`/`NVML`).
- **Actionable Phase 2/3 carryover:** Notice one CPU-scheduling outlier (`580.7 ms` Piper EN chunk on `vi_01->en`). In Phase 3 (`P3-T05`) & Phase 4 (`P4-T01`), pin TTS ONNX thread count (`num_threads=4`) and avoid CPU oversubscription during active synthesis.

---

## 4. Next Action
- Author official Phase 1 Model Lock-In **`ADR-004-PHASE1-MODEL-LOCK-IN.md`**.
- Create Save Point **`savepoint/P1-T05`** + Phase Milestone **`milestone/phase-1`** and push to GitHub.
- Open **Phase 2 — Clean Windows Audio Capture, Output & Auto-Ducking** by issuing Work Order **`P2-T01`** (`Deep-Focus`).

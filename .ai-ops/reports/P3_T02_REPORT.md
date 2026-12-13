# Execution Report: P3-T02

- **Task ID:** P3-T02 | **Worker:** DeepSeek V4.1 Flash (OpenCode) | **Attempt:** 1 | **Status:** READY_FOR_REVIEW | **Timestamp:** 2026-12-13 13:00

## 1. Summary of Changes

- Added `backend/app/pipeline/asr.py` with `FasterWhisperBackend` (locked `ADR-004` `int8` decode, `app.register_cuda_dll_dirs()` before the `faster_whisper` import, idempotent `load`/`unload` + `gc.collect()`), `StreamingAsrWorker` (one lock around GPU + config, hot language/glossary switching, `commit_timestamp_s` preserved verbatim), and the `AsrStats` / `AsrTranscriptEvent` DTOs.
- Added `HallucinationShield` with the four independent layers: Layer 1 audio pre-gate (never touches the GPU), Layer 2 confidence/compression filter, Layer 3 word/CJK repetition guard, Layer 4 hard-phantom blacklist + energy/confidence-gated soft phantoms (`"Thank you."` is kept when loud and confident, rejected when the audio is quiet, low-logprob or short-and-unsure).
- Added `LocalAgreementTracker` (monotonic LocalAgreement-2 prefix for EN/VI word tokens and ZH characters; resets on segment change, final and `reset_stream()`), and `GlossaryBiasFormatter` (language filter, case-insensitive dedupe, `<= 220` char prompt, space-joined `hotwords`, hot recompute via `set_glossary()` / `set_source_language()`).
- Updated `backend/app/pipeline/__init__.py` exports and added `tests/test_pipeline_asr.py` (18 test functions: 17 deterministic + 1 live RTX 3050 GPU smoke).
- No dependency added, no file outside `Allowed Files` touched, no `float16` / `int8_float16` path introduced.

## 2. Modified / Created Files

| File Path | Action | Purpose |
|---|---|---|
| `backend/app/pipeline/asr.py` | Created | GPU ASR worker, 4-layer shield, LocalAgreement-2, glossary bias, DTOs/stats. |
| `backend/app/pipeline/__init__.py` | Modified | Export the new `asr` public API. |
| `tests/test_pipeline_asr.py` | Created | 17 deterministic unit/contract tests + 1 live GPU smoke test. |
| `.ai-ops/reports/P3_T02_REPORT.md` | Created | This report. |
| `.ai-ops/PROGRESS_LOG.md` | Modified (append-only) | `[START]`, `[CHECKPOINT]`, `[SUBMIT]`. |
| `.ai-ops/STATE.json` | Modified | `next_actor` → `NEON`, `updated_at`. |

## 3. Verification & Test Evidence (RAW TERMINAL OUTPUT)

### Command 1: `D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests\test_pipeline_asr.py -v --tb=short`
- **Exit Code:** `0`
```text
rootdir: D:\BTL\backend
configfile: pyproject.toml
collected 18 items
backend::test_layer1_audio_pre_gate PASSED                               [  5%]
backend::test_layer2_confidence_filter PASSED                            [ 11%]
backend::test_layer3_repetition_guard PASSED                             [ 16%]
backend::test_layer4_hard_phantom_blacklist PASSED                       [ 22%]
backend::test_layer4_soft_phantom_requires_low_confidence PASSED         [ 27%]
backend::test_glossary_formatter_filters_dedupes_and_limits PASSED       [ 33%]
backend::test_local_agreement_english_and_vietnamese PASSED              [ 38%]
backend::test_local_agreement_chinese_uses_characters PASSED             [ 44%]
backend::test_local_agreement_final_and_reset PASSED                     [ 50%]
backend::test_worker_requires_loaded_backend PASSED                      [ 55%]
backend::test_worker_layer1_rejects_before_gpu PASSED                    [ 61%]
backend::test_worker_counts_each_rejected_layer PASSED                   [ 66%]
backend::test_worker_emits_partial_then_final PASSED                     [ 72%]
backend::test_worker_hot_updates_language_and_glossary PASSED            [ 77%]
backend::test_worker_context_manager_and_stats PASSED                    [ 83%]
backend::test_worker_reset_stream_forgets_tracker_state PASSED           [ 88%]
backend::test_faster_whisper_backend_locks_decode_options PASSED         [ 94%]
backend::test_live_gpu_smoke_on_rtx_3050 PASSED                          [100%]

============================== 18 passed in 8.51s ==============================
```

### Command 2: `D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests\test_pipeline_vad.py D:\BTL\tests\test_core_contracts.py -q --tb=short`
- **Exit Code:** `0`
```text
........................................................................ [ 62%]
............................................                             [100%]
116 passed in 3.83s
```

### Command 3: `D:\BTL\.venv\Scripts\ruff.exe check --config D:\BTL\backend\pyproject.toml D:\BTL\backend\app\pipeline D:\BTL\tests\test_pipeline_asr.py`
- **Exit Code:** `0`
```text
All checks passed!
```

### Command 4: `git -c safe.directory=D:/BTL -C D:\BTL status -s`
- **Exit Code:** `0`
```text
 M .ai-ops/PROGRESS_LOG.md
 M .ai-ops/RESUME_CONTEXT.md
 M .ai-ops/STATE.json
 M .ai-ops/TASK_BOARD.md
 M backend/app/pipeline/__init__.py
?? .ai-ops/tasks/P3_T02.md
?? backend/app/pipeline/asr.py
?? tests/test_pipeline_asr.py
```
`RESUME_CONTEXT.md`, `TASK_BOARD.md` and `tasks/P3_T02.md` are Neon's assignment edits made before this
task. `reports/P3_T02_REPORT.md` is created by this submission.

## 4. Hardware & Latency Metrics (Live RTX 3050, `VramPeakMonitor(1700 MB)`)

- **Peak VRAM:** `1449.53 MB` (baseline `143.0 MB`, **delta `1306.53 MB`** ≤ `1700 MB`; `within_budget = true`).
- **After `unload()`:** live NVML `233.53 MB` (worker/backend references cleared, `is_loaded = False`; the
  remaining `~90 MB` is the process-level CUDA driver context, released when the process exits).
- **CPU:** avg `26.23 %` / peak `100.0 %` during the 6-decode run.
- **Decode flags:** all seven verified on a fake `WhisperModel`: `beam_size=1`, `temperature=0.0`,
  `without_timestamps=True`, `condition_on_previous_text=False`, `vad_filter=False`,
  `word_timestamps=False`, `compute_type="int8"` (+ `language` / `initial_prompt` / `hotwords` pass-through).

| Clip | Lang | Prob | ASR latency | Clean text emitted | `commit_timestamp_s` |
|---|---|---|---:|---|---:|
| `vi_01` | `vi` | 1.0000 | 633.11 ms* | `Chào mọi người, chúng ta bắt đầu cuộc họp nhé!` | `500.0` |
| `en_01` | `en` | 1.0000 | 389.29 ms | `Good morning, everyone. Thanks for joining.` | `500.0` |
| `zh_01` | `zh` | 1.0000 | 366.94 ms | `各位好,请先看一下今天的议程。` | `500.0` |
| `en_05` + glossary | `en` | 1.0000 | 374.72 ms | `Last night's production deployment failed because the Kubernetes cluster ran out of memory.` | `600.0` |
| `stress_01_silence` | — | — | — | **blocked by Layer 1** (`rms = -120 dBFS`, no GPU call) | — |
| `stress_02_hvac_hum` | — | — | — | **blocked by Layer 4** (real decode `"Thank you."`, `rms = -38.01 dBFS`) | — |

`*` first decode after load includes CTranslate2 warm-up; the following three decodes stayed at `367–389 ms`.
Stats after the run: `segments_received=6`, `finals_emitted=4`, `partials_emitted=0`,
`rejected = [1, 0, 0, 1]`, `loaded=false`. Unit tests additionally pin Layers 2 and 3 rejections and the
`"Thank you."` keep-vs-reject decision.

## 5. DoD Self-Checklist

- [x] Layer 1 pre-gate rejects empty / `< 120 ms` / `< -48 dBFS` / no-speech-evidence audio before the GPU (fake backend call list stays empty).
- [x] Layer 2 drops `compression_ratio > 2.40`, `avg_logprob < -1.00`, and `no_speech_prob >= 0.60 with avg_logprob < -0.50`; joins survivors.
- [x] Layer 3 rejects word/phrase loops (`"the the the the"`, `"vâng vâng vâng vâng"`, 2–3-word loops) and CJK loops (`谢谢谢谢谢谢`, `啊啊啊啊啊`), keeps normal VI/EN/ZH.
- [x] Layer 4 blocks every hard phantom (EN/VI/ZH) and only blocks soft phantoms on low energy / low logprob / short-and-unsure; loud `"Thank you."` is preserved.
- [x] LocalAgreement-2 is monotonic for EN/VI/ZH, resets on new `segment_id`, final and `reset_stream()`; partials concatenate to the latest full text.
- [x] Glossary filter/dedupe/220-char limit/hotwords verified; `set_glossary()` and `set_source_language()` take effect on the very next call.
- [x] `ADR-004` decode flags + `int8` + CUDA DLL registration verified; `commit_timestamp_s` preserved bit-exactly.
- [x] Live GPU smoke: `1306.53 MB` delta ≤ `1700 MB`, real VI/EN/ZH + glossary decode, 0 phantom events, clean unload.
- [x] Zero placeholders (`TODO`/`FIXME`/`pass`/mock) in production files; `ruff` clean; `git status` limited to Allowed Files + Neon-owned control-plane edits.
- [x] 18/18 new + 116/116 regression tests PASS; no child process or GPU resource left referenced.

## 6. Notes / Risks for Gemini Neon

1. **`P3-T03` handoff:** `AsrTranscriptEvent` is the exact MT input; `stable_text` is the safe prefix for live subtitles, `unstable_text` should be replaced on every new partial of the same `segment_id`. `commit_timestamp_s` is still the VAD commit time from `P3-T01` — keep it untouched when computing TTFA.
2. **Partial policy:** the worker re-decodes the whole cumulative `partial_segment.audio` each time (no incremental decoder state), which is correct but costs a full decode every `480 ms`; `P3-T03` should keep the MT call overlapped, not sequential.
3. **Layer order is intentional:** Layer 2 runs before Layer 3/4 so repetition/phantom checks only see plausible text; Layer 4 receives `mean_logprob` and `max_no_speech_prob` computed over the raw segments (conservative, includes text dropped by Layer 2).
4. **Unload residual:** `unload()` clears the model and collects garbage, but CTranslate2 keeps the CUDA driver context alive in-process (`~90 MB` above baseline). The worker exposes `loaded=false`; full VRAM release happens at process exit (Phase 4 lifespan shutdown).
5. **Loaded-check ordering:** `transcribe_segment()` raises `RuntimeError("StreamingAsrWorker is not loaded")` *before* the Layer 1 pre-gate, so a lifecycle bug is never silently swallowed as a "gated silence" (tested).
6. No deviations, no unresolved blockers; Attempt 1 completed within scope.

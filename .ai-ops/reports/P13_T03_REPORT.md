# Execution Report: P13-T03

- **Task ID:** P13-T03 | **Worker:** DeepSeek V4.1 Flash (OpenCode) | **Attempt:** 1 | **Status:** READY_FOR_REVIEW | **Timestamp:** 2026-12-29 23:59

## 1. Summary of Changes
- Added `backend/app/pipeline/diarization.py` (`0.00 MB` VRAM, lazy CPU ONNX): `PyannoteOverlapDetector` runs the real 7-class powerset model on `CPUExecutionProvider` (`7` classes → per-frame 3-channel probabilities, overlap ratio, 5-frame median/18-frame minimum clean spans, sequential `split_points` at midpoints, 10 s chunking, 250 ms / `-48 dBFS` guards, `unload()`); `OnlineSpeakerDiarizer` runs the real 3D-Speaker `SpeakerEmbeddingExtractor` (`provider="cpu"`) with L2-normalized embeddings, cosine matching (`0.52` clean / `0.45` overlapping), EMA centroid `alpha=0.20` updated only on clean turns, `spk-1..spk-8` / `"Người nói 1..8"`, per-speaker spectral envelope memory, `reset_session()`, `unload()`.
- Added `backend/app/audio/speaker_separation.py` (`0.00 MB` VRAM CPU): `OverlappedSpeechSeparator` handles clean single-speaker (Case A), sequential mid-chunk interruption split at `split_points` with `32 ms` cosine edge fades and `< 250 ms` / `-48 dBFS` drops (Case B), and simultaneous overlap (Case C) with `DIARIZE` anchor-based dominant attribution and `FOCUS_DOMINANT` STFT (`n_fft=512`, `hop=128`, Hann, `istft`) Wiener soft-masking (`alpha=1.25`, floor `0.12`, temporal EMA `0.3`) applied only on overlap frames with pinned/dominant target selection and safe RMS/peak normalization.
- Wired the stack into `asr.py` (3 optional event fields), `pipeline/__init__.py` exports, `pipeline_orchestrator.py`, `exporter.py`, `main.py`: `off` never touches the stack; `diarize` runs `process_segment` (analysis + embedding) concurrently with GPU ASR via `asyncio.gather(asyncio.to_thread(...), asyncio.to_thread(...))`; `focusDominant` isolates before ASR; speaker fields propagate to `FINAL_ASR`/`PARTIAL_MT`/`FINAL_MT`/`TTS_STATUS`, `SidecarEventDto`, `TranscriptRecord`; coalescer flushes pending fragment on speaker change (no cross-speaker merge); missing/failing models degrade with one non-fatal error and keep translating; lazy components created in `build_production_runtime` and unloaded in `_shutdown_runtime`; exporters emit speaker labels only when metadata exists (legacy output byte-identical).
- Added `tests/test_speaker_diarization_and_separation.py` with **22 sharp tests** (live CPU ONNX on real golden clips, `0.00 MB` VRAM delta, warm latency, 100% clustering consistency, overlap detection, split turns, spectral-correlation isolation gain, edge cases, orchestrator modes/concurrency/degradation/coalescer, exporter, runtime lifecycle).

## 2. Modified / Created Files
| File Path | Action | Purpose |
|---|---|---|
| `backend/app/pipeline/diarization.py` | Created | CPU ONNX pyannote 7-class overlap detector + 3D-Speaker online diarizer |
| `backend/app/audio/speaker_separation.py` | Created | Sequential split + STFT Wiener `focusDominant` overlap isolation |
| `backend/app/pipeline/asr.py` | Modified | Optional `speaker_id`/`speaker_label`/`is_overlapping_speech` on `AsrTranscriptEvent` |
| `backend/app/pipeline/__init__.py` | Modified | Export diarization classes/constants |
| `backend/app/orchestrator/pipeline_orchestrator.py` | Modified | 3-mode wiring, concurrency, propagation, coalescer speaker guard, graceful degradation |
| `backend/app/api/exporter.py` | Modified | Speaker-aware `.TXT`/`.MD`/`.SRT` (byte-identical legacy) |
| `backend/app/main.py` | Modified | Lazy CPU component construction + shutdown unload |
| `tests/test_speaker_diarization_and_separation.py` | Created | 22 focused unit/integration/live CPU tests |
| `.ai-ops/reports/P13_T03_REPORT.md` | Created | This report |
| `.ai-ops/PROGRESS_LOG.md` | Append-only | START / CHECKPOINT / SUBMIT |
| `.ai-ops/STATE.json` | Modified (1 field) | `next_actor` → `NEON` |

## 3. Verification & Test Evidence (RAW TERMINAL OUTPUT)
### Command 1: `D:\BTL\.venv\Scripts\ruff.exe check --config D:\BTL\backend\pyproject.toml D:\BTL\backend D:\BTL\tests\test_speaker_diarization_and_separation.py D:\BTL\tests\test_sidecar_rest.py D:\BTL\tests\test_pipeline_orchestrator.py`
- **Exit Code:** `0`
```text
All checks passed!
RUFF_EXIT=0
```

### Command 2: `D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests\test_speaker_diarization_and_separation.py -v --tb=short`
- **Exit Code:** `0`
```text
collected 22 items
backend::test_pyannote_detector_reports_single_speaker_on_cpu_provider PASSED [  4%]
backend::test_live_cpu_overlap_detector_warm_latency_is_under_80ms PASSED [  9%]
backend::test_live_overlap_detection_separates_mixed_clip_from_single_speaker PASSED [ 13%]
backend::test_live_sequential_interruption_splits_into_two_distinct_speakers PASSED [ 18%]
backend::test_live_online_diarizer_clusters_two_real_speakers_with_high_consistency PASSED [ 22%]
backend::test_live_focus_dominant_pinned_speaker_improves_target_spectral_correlation PASSED [ 27%]
backend::test_live_focus_dominant_without_pin_selects_dominant_registered_speaker PASSED [ 31%]
backend::test_live_focus_dominant_without_profiles_falls_back_to_harmonic_comb PASSED [ 36%]
backend::test_live_cpu_onnx_detectors_have_zero_gpu_vram_delta PASSED [ 40%]
backend::test_diarization_edge_cases_short_silent_nan_and_short_embedding PASSED [ 45%]
backend::test_missing_diarization_models_raise_file_not_found_only_on_first_use PASSED [ 50%]
backend::test_split_at_points_drops_micro_and_silent_slices_and_fades_edges PASSED [ 54%]
backend::test_orchestrator_off_mode_never_touches_speaker_stack PASSED [ 59%]
backend::test_orchestrator_diarize_runs_concurrently_with_asr_and_propagates_speaker PASSED [ 63%]
backend::test_orchestrator_diarize_split_transcribes_two_turns_with_distinct_speakers PASSED [ 68%]
backend::test_orchestrator_focus_dominant_isolates_before_asr_with_pinned_speaker PASSED [ 72%]
backend::test_orchestrator_degrades_once_for_failing_and_missing_speaker_stack PASSED [ 77%]
backend::test_orchestrator_hot_switches_speaker_mode_and_resets_gallery_per_session PASSED [ 81%]
backend::test_coalescer_never_merges_fragments_from_different_speakers PASSED [ 86%]
backend::test_exporter_emits_speaker_labels_and_preserves_legacy_format_byte_identically PASSED [ 90%]
backend::test_runtime_wires_lazy_cpu_speaker_stack_and_unloads_on_shutdown PASSED [ 95%]
backend::test_pipeline_exports_and_event_contract_expose_speaker_fields PASSED [100%]
============================= 22 passed in 26.24s =============================
NEW_TESTS_EXIT=0
```

### Command 3 (Full Python Regression): `D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests -q --tb=short`
- **Exit Code:** `0`
```text
..................................................                       [100%]
1109 passed, 21 subtests passed in 121.64s (0:02:01)
FULL_PYTEST_EXIT=0
```

### Command 4 (Scope, Placeholder & Zombie Audit)
- `Select-String -Path D:\BTL\backend\app\**\*.py -Pattern "TODO|FIXME|NotImplementedError"` → **0 matches** (recursive `Get-ChildItem -Recurse` repeat also 0 matches, including `pass`/`NotImplementedException`).
- `Get-Process llama-server -ErrorAction SilentlyContinue` → **no output (0 zombie processes)**.
- `& "C:\Program Files\Git\cmd\git.exe" -c safe.directory=D:/BTL -C D:\BTL status -s` → **Exit Code:** `0`
```text
 M .ai-ops/PROGRESS_LOG.md
 M .ai-ops/RESUME_CONTEXT.md
 M .ai-ops/STATE.json
 M backend/app/api/exporter.py
 M backend/app/main.py
 M backend/app/orchestrator/pipeline_orchestrator.py
 M backend/app/pipeline/__init__.py
 M backend/app/pipeline/asr.py
?? .ai-ops/tasks/P13_T03.md
?? backend/app/audio/speaker_separation.py
?? backend/app/pipeline/diarization.py
?? tests/test_speaker_diarization_and_separation.py
```
*(`.ai-ops/RESUME_CONTEXT.md`, `.ai-ops/STATE.json`, `.ai-ops/tasks/P13_T03.md` were already modified/untracked by Gemini Neon before this task; only `next_actor` was changed by me in `STATE.json`.)*

## 4. Hardware & Latency Metrics (Live CPU ONNX on RTX 3050 6 GB workstation)
- **Peak VRAM (loading BOTH models + inference):** baseline `276.76 MB` / peak `276.76 MB` / **delta `0.00 MB`** (ceiling `≤ 4.80 GB`; provider verified `["CPUExecutionProvider"]`).
- **CPU Usage (VramPeakMonitor during live ONNX load + mixed analysis + 2 embeddings):** avg `39.7%` / peak `100.0%` (80 samples @ 20 ms).
- **Pyannote 7-class overlap detector latency:** cold first `analyze` `457.24 ms` (ONNX session init + first run); warm `en_01.wav` (2.88 s) median **`43.04 ms`**, min `42.23 ms`, max `58.10 ms` (`≤ 80 ms` gate); mixed 2.58 s `40.42 ms`.
- **3D-Speaker embedding latency:** cold first `1766.87 ms` (extractor init + first run); warm `en_01.wav` (2.88 s) median **`266.83 ms`**, min `257.76 ms`, max `319.75 ms` (≈93 ms per second of audio; see Notes).
- **STFT isolation (`focusDominant`) warm latency:** median **`58.56 ms`**, min `54.49 ms`, max `76.51 ms` on 2.58 s mixed audio; full overlapped `process_segment` with isolated-audio re-attribution `~670–757 ms` (see Notes).
- **Speaker clustering accuracy:** `en_01..en_08` alternating male/female → **8/8 = 100%** consistency (`spk-1` = en_01/03/05/07 `Andrew`, `spk-2` = en_02/04/06/08 `Jenny`); `reset_session()` resets numbering to `spk-1` without reloading (`is_loaded=True`).
- **Overlap detection:** single speaker `en_01` → `overlap_ratio=0.0`, `is_overlapping=False`; mixed `0.55*en_01 + 0.45*en_02` → `overlap_ratio=0.9867`, `is_overlapping=True`; alternating `en_01`→`en_02` → `split_points=(24030,)`, spans `ch1 [0,24030)`, `ch2 [24030,43680)` → 2 turns with distinct speaker ids.
- **`focusDominant` separation quality (target=`en_02` pinned `spk-1`, interferer=`en_01` `spk-2`, 2.58 s mix):** spectral correlation to target `0.8205 → 0.8741`, to interferer `0.7379 → 0.5160`; output finite, length preserved `41280` samples, peak `0.5225` (`≤ 0.98`, no clipping); no-profile harmonic-comb fallback finite peak `0.3623`.
- **No-VRAM / cleanup:** live test verified CPU provider list + `delta_vram_mb <= 5.0` (actual `0.0 MB`); `unload()` releases detector session and extractor/gallery.

## 5. DoD Self-Checklist
- [x] `diarization.py` implements `PyannoteOverlapDetector` (real 7-class powerset ONNX on `CPUExecutionProvider`, `assert` providers) and `OnlineSpeakerDiarizer` (real 3D-Speaker via `sherpa_onnx.SpeakerEmbeddingExtractor` `provider="cpu"`, cosine/EMA clustering `spk-1..8`, spectral profile, `reset_session()`, `unload()`).
- [x] `speaker_separation.py` implements `OverlappedSpeechSeparator` handling sequential mid-chunk splits (Case B) and simultaneous overlap STFT Wiener isolation (`focusDominant` + pinned `focusedSpeakerId`, Case C).
- [x] `PipelineOrchestrator` wires `off` (zero spy calls), `diarize` (real concurrent `asyncio.gather` with ASR proven by mutual thread barriers, no cross-speaker coalescer merge) and `focusDominant` (pre-ASR isolation), propagating `speakerId`/`speakerLabel`/`isOverlappingSpeech` to `SidecarEventDto` (FINAL_ASR/PARTIAL_MT/FINAL_MT/TTS_STATUS) and `TranscriptRecord`.
- [x] `exporter.py` emits speaker attribution in `.TXT`/`.MD`/`.SRT` when speakers exist and remains byte-identical for legacy speaker-less sessions (asserted exactly).
- [x] `tests/test_speaker_diarization_and_separation.py` has **22 tests** including live CPU ONNX on real golden clips (distinguishes 2 real speakers 100% ≥ 90%, detects mixed overlap vs single, splits alternating clip into 2 turns, `focusDominant` finite/non-clipped with spectral target correlation improvement, measures live CPU latency `<= 80 ms` warm and `0.00 MB` VRAM delta).
- [x] Full Python pytest `1109 passed, 21 subtests passed`; `ruff` 0 errors; `0` placeholders; `0` llama-server zombies; strictly within `Allowed Files` + 3 `.ai-ops/` touchpoints.

## 6. Notes / Risks for Gemini Neon
- **Embedding latency differs from ADR estimate:** warm 3D-Speaker embedding measured **`266.83 ms`** for a 2.88 s clip (≈93 ms/s, ~34 MB ONNX) on `i7-13620H` with `num_threads=4`; `5/6/8/16` threads were measured slower (hybrid P/E-core contention). `diarize` runs analysis + embedding inside `separator.process_segment` concurrently with GPU ASR (`asyncio.gather(to_thread, to_thread)`), so added TTFA ≈ `max(0, diarize_cpu − asr)` (≈0 for ≤ ~3 s finals; small overrun for >3.5 s finals). `ADR-012` estimate of `18–35 ms` is not achievable on this ONNX model/CPU.
- **`focusDominant` overlapped-segment CPU cost:** pre-ASR `analyze` (~43 ms) + STFT isolation (~59 ms) + isolated-audio attribution embedding (~250–500 ms) measured `~670–757 ms` on a 2.58 s fully overlapped mix. Kept the re-attribution call on isolated audio per WO §5.3; if Neon wants a tighter budget for heavy overlap, an easy follow-up is to reuse the already-resolved target attribution instead of re-embedding isolated audio (saves ~250–500 ms).
- **Diarizer/overlap algorithm specifics:** `is_overlapping = overlap_ratio >= 0.15 and overlap_frames >= 6`; 5-frame median label smoothing + minimum 18-frame (`~300 ms`) clean spans, 1 longest run fallback for clips <300 ms; sequential split midpoint `(prev.end + next.start)//2`; 10 s non-overlapping chunks for >10 s audio; silence guard `< 0.25 s` or RMS `< -48 dBFS`.
- **Attribution semantics:** overlapping unknown on empty gallery maps to `spk-1` without creating a profile (keeps gallery clean for crosstalk); `assign_speaker` with embedding `None`/too-short audio falls back to last/`spk-1` with confidence `0.0`; thresholds `0.52` / `0.45`.
- **Exporter wording:** TXT/SRT places `[Nói song song]` after `[src->tgt]` / after the speaker prefix; MD appends `(Nói song song)` inside the `Speaker` cell; missing speaker metadata in a mixed session renders `—`; speaker-id-only records render the id. Legacy (no speaker metadata on any record) verified byte-identical for all 3 formats.
- **Cross-speaker coalescer guard** was implemented in `pipeline_orchestrator.py` (`_push_final_to_coalescer`, `_coalescer_pending_speaker`) because `prosody.py` is outside Allowed Files; same-speaker merge behavior is unchanged (verified same/different speaker cases).
- **No benchmark re-run:** `benchmarks/continuous_realtime_report.json` was not modified (no pipeline benchmark re-run needed); full pytest including `test_continuous_realtime.py` passed. No `git commit/tag/push` run; no Control Plane files beyond the 3 allowed touchpoints were modified.

# Execution Report: P3-T01

- **Task ID:** P3-T01 | **Worker:** DeepSeek V4.1 Flash (OpenCode) | **Attempt:** 1 | **Status:** READY_FOR_REVIEW | **Timestamp:** 2026-12-13 12:45

## 1. Summary of Changes

- Added `backend/app/pipeline/vad.py`: `SileroStreamingVadScorer` drives the Silero ONNX graph one `512`-sample (`32 ms`) frame at a time on `CPUExecutionProvider`, carrying the LSTM `(h, c)` and the `64`-sample context tail, and raising if any non-CPU provider is active.
- Added `DualModeVadEndpointing` with the exact `IDLE → TRIGGERING → SPEAKING → TRAILING_SILENCE` contract: `256 ms` pre-speech prefix, hysteresis (`0.50` / `0.35`), false-trigger suppression, `480 ms` `partial` snapshots, `320 ms` (Ultra-Fast) vs `640 ms` (Balanced) trailing-silence commits, `4 s` / `8 s` hard cuts, hot `set_speed_mode`, `flush`, `reset`, `stats`.
- Commit construction keeps only the newest 3 silent frames, so streaming ASR never decodes a long silent tail; every `VadSpeechSegment` carries `commit_timestamp_s = time.perf_counter()` for the TTFA SLA.
- Added `backend/app/pipeline/__init__.py` public exports and `tests/test_pipeline_vad.py` (19 functions / 26 test items: deterministic state-machine pins, real streaming-parity, CPU latency, hot switching, Golden speech, 5 stress clips in both modes).
- No GPU code, no new dependency, no change outside `Allowed Files`.

## 2. Modified / Created Files

| File Path | Action | Purpose |
|---|---|---|
| `backend/app/pipeline/__init__.py` | Created | Public exports of the pipeline layer (`vad` symbols, `__all__`). |
| `backend/app/pipeline/vad.py` | Created | Streaming Silero scorer + dual-mode stateful endpointing engine. |
| `tests/test_pipeline_vad.py` | Created | 19 test functions / 26 items (parity, latency, state machine, Golden VI/EN/ZH + stress). |
| `.ai-ops/reports/P3_T01_REPORT.md` | Created | This report. |
| `.ai-ops/PROGRESS_LOG.md` | Modified (append-only) | `[START]`, `[CHECKPOINT]`, `[SUBMIT]`. |
| `.ai-ops/STATE.json` | Modified | `next_actor` → `NEON`, `updated_at`. |

## 3. Verification & Test Evidence (RAW TERMINAL OUTPUT)

### Command 1: `D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests\test_pipeline_vad.py -v --tb=short`
- **Exit Code:** `0`
```text
rootdir: D:\BTL\backend
configfile: pyproject.toml
collected 26 items
...
backend::test_streaming_scorer_matches_batch_silero PASSED               [ 11%]
backend::test_scoring_latency_stays_under_budget PASSED                  [ 15%]
...
backend::test_stress_clips_emit_zero_segments[stress_05_short_transient] PASSED [ 88%]
backend::test_golden_speech_clips_commit_final_segments[vi_01] PASSED    [ 92%]
backend::test_golden_speech_clips_commit_final_segments[en_01] PASSED    [ 96%]
backend::test_golden_speech_clips_commit_final_segments[zh_01] PASSED    [100%]

============================== 26 passed in 1.65s ==============================
```

### Command 2: `D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests\test_audio_foundation.py D:\BTL\tests\test_core_contracts.py -q --tb=short`
- **Exit Code:** `0`
```text
........................................................................ [ 64%]
.......................................                                  [100%]
111 passed in 5.86s
```

### Command 3: `D:\BTL\.venv\Scripts\ruff.exe check --config D:\BTL\backend\pyproject.toml D:\BTL\backend\app\pipeline D:\BTL\tests\test_pipeline_vad.py`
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
?? .ai-ops/tasks/P3_T01.md
?? backend/app/pipeline/
?? tests/test_pipeline_vad.py
```
`RESUME_CONTEXT.md`, `TASK_BOARD.md` and `tasks/P3_T01.md` were already modified by Neon's
`P3-T01 NEON-ASSIGN` step before this task (not touched by DeepSeek). No product file
outside `Allowed Files` was created or changed.

## 4. Hardware & Latency Metrics

- **VAD VRAM:** `providers = ["CPUExecutionProvider"]`; live NVML delta `0.00 MB` (`143.0 → 143.0 MB`) after model load + 26-test suite; `0.0 MB` per the `ADR-004` budget.
- **Streaming parity:** frame-by-frame vs batch `SileroVADModel` on `en_01.wav` (90 frames) → `max_abs_diff = 0.0` (`< 1e-4` required).
- **CPU cost:** `0.0847 ms` per `32 ms` frame (`< 0.5 ms` required), CPU usage `19.1 %` during the full live matrix.
- **Peak VRAM note:** system reading `143 MB` is desktop-only (no `llama-server` running); this task adds no VRAM.

| Mode | Clip | Frames | Finals | Partials | Durations / reasons | False triggers |
|---|---|---|---:|---:|---|---:|
| ultraFast | `vi_01` | 92 | 1 | 4 | `2944 ms` / flush | 0 |
| ultraFast | `en_01` | 90 | 3 | 1 | `768 / 544 / 1120 ms` / silence, silence, flush | 0 |
| ultraFast | `zh_01` | 95 | 1 | 4 | `3040 ms` / flush | 0 |
| ultraFast | `stress_01..05` | 94–157 | 0 | 0 | — | 0 |
| balanced | `vi_01` | 92 | 1 | 4 | `2944 ms` / flush | 0 |
| balanced | `en_01` | 90 | 1 | 3 | `2880 ms` / flush | 0 |
| balanced | `zh_01` | 95 | 1 | 4 | `3040 ms` / flush | 0 |
| balanced | `stress_01..05` | 94–157 | 0 | 0 | — | 0 |

`en_01` splitting into 3 Ultra-Fast finals is the intended mode difference (the clip has
pauses `> 320 ms` that Balanced bridges with its `640 ms` threshold).

Deterministic state-machine evidence (scripted scorer, exact frame pins): `ULTRA_FAST` silence
commit at frame `29` vs `BALANCED` at frame `39` (exactly `320 ms`); partials at 21/36/51 active
frames (`672 / 1152 / 1632 ms`); max-duration cut at frame `124` (`125` frames, `4000 ms`) and
frame `249` (`250` frames, `8000 ms`); pre-speech test final = `8704` samples = `8` prefix + `6`
speech + `3` kept silence frames (`544 ms`), prefix values preserved bit-exactly.

## 5. DoD Self-Checklist

- [x] CPU-only enforcement: `providers == ("CPUExecutionProvider",)`, GPU stub raises `RuntimeError`, live VRAM delta `0.00 MB`.
- [x] Stateful streaming parity: `max_abs_diff = 0.0` on `en_01.wav`; `0.0847 ms`/frame.
- [x] Dual-mode endpointing: `320 ms` vs `640 ms` commit offset, `256 ms` pre-speech (`8` frames), `480 ms` partial cadence (`15` frames), `4 s` / `8 s` hard cuts, hot switch preserves LSTM state (replay diff `< 1e-6`) and rebuilds pre-speech capacity.
- [x] Zero false triggers: `5 / 5` stress clips → `0` finals, `0` partials, `0` triggers in both modes; scripted short click suppressed (`false_triggers_suppressed = 1`).
- [x] `26` new test items pass; `111` Phase-0/2 regression tests pass; `ruff --config` clean.
- [x] Zero placeholders (`TODO`/`FIXME`/`pass`/mock) in production files; `git status -s` limited to Allowed Files (plus Neon-owned control-plane edits already present).
- [x] Windows-compatible code only (`pathlib`, no POSIX shell syntax), no child process / resource spawned, no GPU touched.

## 6. Notes / Risks for Gemini Neon

1. **`P3-T02` handoff:** every `final_segment.commit_timestamp_s` is `time.perf_counter()` captured at the commit frame — use it directly as `t_vad_commit` in the TTFA breakdown (never re-timestamp after queueing).
2. **Partial semantics:** `partial_segment.audio` is a cumulative snapshot (prefix + all frames so far), not a delta. Feed the newest window into LocalAgreement-2 in `P3-T02` and ignore already-agreed prefixes.
3. **Continuous speech:** after a `max_duration` commit the engine returns to `IDLE` and needs `min_speech_frames` (`192 / 256 ms`) to re-trigger, so a 4 s/8 s boundary loses that window from the ASR stream unless `P3-T02` keeps a small overlap (the next segment's `256 ms` pre-speech prefix partially covers it).
4. **Audible trailing silence:** final segments retain only 3 silent frames (`96 ms`), so trim/vad flags inside Whisper must stay disabled (`vad_filter=False`) to avoid double-gating.
5. **Shared ONNX session:** `get_vad_model()` is `lru_cache`d process-wide; multiple `SileroStreamingVadScorer` instances share the stateless session but own independent `(h, c, context)` locks, so one scorer per capture source is safe.
6. No deviations, no unresolved blockers; Attempt 1 completed within scope.

# Execution Report: P3-T05

- **Task ID:** P3-T05 | **Worker:** DeepSeek V4.1 Flash (OpenCode) | **Attempt:** 1 | **Status:** READY_FOR_REVIEW | **Timestamp:** 2026-12-13 13:45

## 1. Summary of Changes

- Created `backend/app/pipeline/tts.py`: `SherpaPiperBackend` (three `sherpa-onnx` Piper VITS voices, `provider="cpu"`, `num_threads=4`, 22 050 Hz, streaming `callback` + first-chunk TTFA), `VieNeuViBackend` (lazy isolated `models/tts/vieneu/runtime`, `v3nano`, `steps=4`, `24 000 Hz`, `Minh Quân`, CPU-only guard that refuses GPU ONNX providers), and `CpuTtsRouter` (language routing, `"auto"`/empty rejection, speed clamp `[1.0, 1.25]`, lazy load + hot `set_vi_voice_engine`, `prewarm()`, per-language locks, stats, `loaded_model_labels()`).
- Every result carries `already_speed_adjusted=True`, so `HeadphoneOutputEngine.enqueue(..., already_speed_adjusted=res.already_speed_adjusted)` never applies a second WSOLA pass (P2-T03 hook).
- Pinned `sherpa-onnx==1.13.4` in `backend/requirements.txt` (2.0.x dropped `espeak-ng` and breaks Piper tokenization per `ADR-004`); no package installed or upgraded.
- Exported 16 new public symbols from `backend/app/pipeline/__init__.py`.
- Added `tests/test_pipeline_tts.py`: 19 deterministic unit/routing/lifecycle tests + 1 real CPU smoke test under `VramPeakMonitor` (Piper VI/EN/ZH, speed 1.0x vs 1.25x, VieNeu VI).
- No forbidden file touched (`vad.py`, `asr.py`, `mt_server.py`, `mt_client.py`, `context.py`, `audio/`, `core/`, `web/`, `benchmarks/`, `scripts/` unchanged).

## 2. Modified / Created Files

| File Path | Action | Purpose |
|---|---|---|
| `backend/app/pipeline/tts.py` | Created | `TtsVoiceBackend`/`TtsSynthesisResult`/`TtsStats`, Piper + VieNeu backends, `CpuTtsRouter`, labels for `/api/health` |
| `backend/app/pipeline/__init__.py` | Modified | Public exports of `tts.py` |
| `backend/requirements.txt` | Modified | Pin `sherpa-onnx==1.13.4` + comment |
| `tests/test_pipeline_tts.py` | Created | 20 tests (19 unit + 1 live CPU/VRAM smoke) |
| `.ai-ops/reports/P3_T05_REPORT.md` | Created | This report |
| `.ai-ops/PROGRESS_LOG.md` | Appended | `[START]`, `[CHECKPOINT]`, `[SUBMIT]` |
| `.ai-ops/STATE.json` | Modified | `next_actor` → `NEON`, `updated_at` |

## 3. Verification & Test Evidence (RAW TERMINAL OUTPUT)

### Command 1: `D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests\test_pipeline_tts.py -v --tb=short`
- **Exit Code:** `0`
```text
backend::test_router_rejects_empty_text PASSED                           [  5%]
backend::test_router_rejects_auto_target_language PASSED                 [ 10%]
backend::test_router_rejects_unknown_target_language PASSED              [ 15%]
backend::test_router_clamps_speed_into_playback_window PASSED            [ 20%]
backend::test_router_routes_each_language_to_its_backend PASSED          [ 25%]
backend::test_router_forwards_on_chunk_to_backend PASSED                 [ 30%]
backend::test_default_piper_engine_keeps_vieneu_lazy PASSED              [ 35%]
backend::test_hot_swap_to_vieneu_loads_and_routes_vi PASSED              [ 40%]
backend::test_vieneu_engine_loads_vi_voice_up_front PASSED               [ 45%]
backend::test_router_tracks_completed_and_failed_syntheses PASSED        [ 50%]
backend::test_router_prewarm_uses_short_phrases_for_loaded_voices PASSED [ 55%]
backend::test_loaded_model_labels_reflect_load_state PASSED              [ 60%]
backend::test_router_unload_is_idempotent PASSED                         [ 65%]
backend::test_router_context_manager_loads_and_unloads PASSED            [ 70%]
backend::test_router_rejects_incomplete_backend_mapping PASSED           [ 75%]
backend::test_router_rejects_invalid_vi_voice_engine PASSED              [ 80%]
backend::test_piper_backend_rejects_missing_assets PASSED                [ 85%]
backend::test_piper_backend_requires_load_before_synthesis PASSED        [ 90%]
backend::test_vieneu_backend_rejects_missing_runtime PASSED              [ 95%]
backend::test_live_cpu_piper_and_vieneu_smoke PASSED                     [100%]

============================= 20 passed in 9.16s ==============================
```

### Command 2: `D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests\test_pipeline_vad.py D:\BTL\tests\test_pipeline_context.py D:\BTL\tests\test_core_contracts.py -q --tb=short`
- **Exit Code:** `0`
```text
........................................................................ [ 53%]
...............................................................          [100%]
135 passed in 2.87s
```

### Command 3: `D:\BTL\.venv\Scripts\ruff.exe check --config D:\BTL\backend\pyproject.toml D:\BTL\backend\app\pipeline D:\BTL\tests\test_pipeline_tts.py`
- **Exit Code:** `0`
```text
All checks passed!
```

### Command 4: `D:\BTL\.venv\Scripts\python.exe -m pip check`
- **Exit Code:** `0`
```text
No broken requirements found.
```

### Command 5: `& "C:\Program Files\Git\cmd\git.exe" -c safe.directory=D:/BTL -C D:\BTL status -s`
- **Exit Code:** `0`
```text
 M .ai-ops/PROGRESS_LOG.md
 M .ai-ops/RESUME_CONTEXT.md
 M .ai-ops/STATE.json
 M .ai-ops/TASK_BOARD.md
 M backend/app/pipeline/__init__.py
 M backend/requirements.txt
?? .ai-ops/tasks/P3_T05.md
?? backend/app/pipeline/tts.py
?? tests/test_pipeline_tts.py
```
`RESUME_CONTEXT.md`, `TASK_BOARD.md` and `tasks/P3_T05.md` were already modified/created by Gemini Neon when assigning this Work Order; DeepSeek touched only the Allowed Files.

## 4. Hardware & Latency Metrics (real measured values)

Probe run: `CpuTtsRouter` + `VramPeakMonitor(vram_budget_mb=4800, interval_s=0.05)`, `load(("vi","en","zh"))` → `prewarm()` → 3 Piper sentences → 1.0x/1.25x speed check (3 repeats each) → `set_vi_voice_engine("vieneu")` → VieNeu sentence → `unload()` (temporary script outside the repo, not committed).

| Engine / Voice | Lang | SR | TTFA (ms) | Total (ms) | RTF | RMS (dBFS) | Clipped | Chunks |
|---|---|---|---|---|---|---|---|---|
| `sherpa_piper:vi_VN-vais1000-medium` | vi | 22 050 | **73.31** | 73.33 | 0.0397 | -17.36 | 0.00000 | 1 |
| `sherpa_piper:en_US-lessac-medium` | en | 22 050 | **82.56** | 82.58 | 0.0446 | -19.98 | 0.00000 | 1 |
| `sherpa_piper:zh_CN-huayan-medium` | zh | 22 050 | **78.78** | 78.80 | 0.0399 | -22.17 | 0.00000 | 1 |
| `vieneu_v3nano:Minh Quân` | vi | 24 000 | **193.01** | 193.01 | 0.0951 | -17.29 | 0.00000 | 1 |

- **Adaptive speed:** mean duration `1.0x = 3.522 s` vs `1.25x = 2.988 s` → ratio **0.848** (shorter at 1.25x), `already_speed_adjusted=True` on every result.
- **Peak VRAM:** `143.00 MB / 6144 MB` (baseline `143.00 MB`, **delta `0.00 MB`**; ceiling `≤ 4.80 GB`, zero-VRAM threshold `≤ 25 MB` — PASS).
- **CPU Usage (Avg / Peak):** `30.8% / 100.0%` (4 ONNX threads pegging during synthesis only).
- **Labels for `LoadedModelsDto`:** `ttsVi="vieneu_v3nano:Minh Quân"`, `ttsEnZh="sherpa_piper:en_US-lessac-medium+zh_CN-huayan-medium"`.
- **Warm start cost:** first-ever VieNeu load in the earlier failing run took ~146 s (HF Hub cache warm-up); after the model was cached, the complete 20-test file runs in **9.16 s**.

## 5. DoD Self-Checklist

- [x] Accept. 1 — Piper VI/EN/ZH use `provider="cpu"`, `num_threads=4`; live delta VRAM `0.00 MB` ≤ `25 MB`; `onnxruntime==1.32.0` CPU-only and `sherpa-onnx==1.13.4` unchanged; pin added.
- [x] Accept. 2 — routing `vi`/`en`/`zh`, rejects `"auto"`/empty/unknown; `vi_voice_engine="piper"` leaves VieNeu unloaded (test asserts `load_calls == 0`); hot swap loads VieNeu; speed clamped `[1.0, 1.25]`; `on_chunk` receives real chunks.
- [x] Accept. 3 — live Piper TTFA `73.31/82.56/78.78 ms` (< 180), RTF `≤ 0.0446` (< 0.20), RMS `> -22.2 dBFS` (> -35), clipped `0.0` (< 0.01); VieNeu `24 000 Hz`; 1.25x shorter than 1.0x.
- [x] Accept. 4 — `loaded_model_labels()` returns the `LoadedModelsDto` pair; results feed `enqueue(..., already_speed_adjusted=True)` without double compression.
- [x] Accept. 5 — 20/20 tests PASS, 135 Phase-3/Core regression tests PASS, `ruff` 0 errors, `pip check` clean, `git status -s` only Allowed Files.
- [x] Zero placeholders (`TODO`/`FIXME`/`NotImplemented`/mock/dummy) in `tts.py` / `test_pipeline_tts.py`; Strict Scope Lock verified.
- [x] Windows compatibility: `pathlib.Path` throughout, no POSIX shell syntax; `unload()`/`__exit__` idempotent; no `llama-server`/sidecar process spawned or leaked (checked `Get-Process llama-server,uvicorn` → empty).

## 6. Notes / Risks for Gemini Neon (Phase 4 `P4-T01`)

1. **`loaded_model_labels()` format** is `"<engine>:<voice>"` and joins EN/ZH with `+` (e.g. `sherpa_piper:en_US-lessac-medium+zh_CN-huayan-medium`). If `P4-T03`'s `/api/health` expects a different string shape, freeze it in the contract before wiring.
2. **`prewarm()` is not counted in `TtsStats`** (it bypasses router stats on purpose) and `unload()` resets `prewarmed` and `loaded_languages`; the AI session lifespan should call `load()` → `prewarm()` once at startup, after `HeadphoneOutputEngine` is created.
3. **First-call cold start:** the very first `VieNeuViBackend.load()` may hit the HF Hub cache (~146 s observed once on this workstation). Keep it off the session-start critical path when `vi_voice_engine="piper"` (default keeps it lazy) and pre-download before a demo if VieNeu is selected.
4. **Concurrency:** router routing uses a short global lock and one `threading.Lock` per language; `SherpaPiperBackend`/`VieNeuViBackend` also hold their own internal lock. `prewarm()` snapshots loaded voices first, so do not call it concurrently with `unload()` during startup.
5. **CPU budget:** four ONNX threads peaked at 100% CPU for ~80–190 ms per utterance; acceptable for the overlapped pipeline, but `P4-T01` should serialize TTS calls through the router (per-language lock already does this) rather than spawning parallel routers.

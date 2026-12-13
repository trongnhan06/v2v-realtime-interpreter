# Execution Report: P2-T04

- **Task ID:** `P2-T04` | **Worker:** DeepSeek V4.1 Flash (OpenCode) | **Attempt:** 1 | **Status:** READY_FOR_REVIEW | **Timestamp:** 2026-12-13 12:22

## 1. Summary of Changes

- Created `backend/app/audio/ducking.py`: `AutoDuckingController` owns a dedicated **STA COM worker** (`ducking-com-worker`, `CoInitialize`/`CoUninitialize` in the thread body) so `pycaw` is never called from the `playback-state-notifier` thread or the PortAudio callback.
- `on_speaking_changed()` is non-blocking: it only records the raw speaking flag, recomputes the desired duck state and bumps a **generation counter** (`generation`/`handled_generation`), which aborts any in-flight ramp within one 16 ms step.
- **Write-once baseline**: the first duck of a PID stores `saved_volumes.setdefault(pid, measured)`; the duck target is `saved_volumes[pid] × ducking_level`, so `0.65 → 0.13 → 0.65` is exact across repeated cycles and live `ducking_level` slider moves (baseline never overwritten).
- Four independent restore paths — `__exit__` (works even when the `with` block raises), `stop()` (immediate no-ramp restore + `join(2.5)`), `atexit` (registered via `weakref.ref(self)`, so it restores even on an unclean interpreter exit) and `restore_now()` — all clear `saved_volumes` only when every write succeeded.
- `PycawVolumeBackend` caches `ISimpleAudioVolume` interfaces **per COM thread** (auto-invalidated when used from another apartment, and on a rejected write) so a 5-step ramp performs one session enumeration instead of five: cached write `0.111 ms`, warm enumeration `21.3 ms`.
- `compute_ramp_steps` (pure, exact final level) + `resolve_process_tree_pids` (`psutil` recursive children, never `own_pid` / `pid <= 4`) + `DuckingStats` (frozen, copies of `saved_volumes`).
- `app/audio/__init__.py` re-exports the ducking API; `tests/test_audio_ducking.py` adds **20** tests including the `HeadphoneOutputEngine → AutoDuckingController` integration and two live non-destructive COM probes.

## 2. Modified / Created Files

| File Path | Action | Purpose |
|---|---|---|
| `backend/app/audio/ducking.py` | Created | `AutoDuckingController`, `PycawVolumeBackend`, `VolumeSessionBackend`, `DuckingStats`, `compute_ramp_steps`, `resolve_process_tree_pids` |
| `backend/app/audio/__init__.py` | Modified | Export the ducking public API (existing exports untouched) |
| `tests/test_audio_ducking.py` | Created | 20 unit / concurrency / crash-restore / integration + 2 live tests |
| `.ai-ops/reports/P2_T04_REPORT.md` | Created | This report |
| `.ai-ops/PROGRESS_LOG.md` | Appended | `[START]`, `[CHECKPOINT]`, `[SUBMIT]` (append-only) |
| `.ai-ops/STATE.json` | Modified | Only `"next_actor": "NEON"` + `updated_at` |

## 3. Verification & Test Evidence (RAW TERMINAL OUTPUT)

### Command 1: `D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests\test_audio_ducking.py -v --tb=short`
- **Exit Code:** `0`
```text
collected 20 items

backend::test_pure_helpers_ramp_steps_and_process_tree PASSED            [  5%]
backend::test_configuration_validation_rejects_unsafe_values PASSED      [ 10%]
backend::test_duck_and_restore_returns_exact_original_volume PASSED      [ 15%]
backend::test_baseline_is_captured_once_across_repeated_cycles PASSED    [ 20%]
backend::test_ramp_writes_are_smooth_and_monotonic PASSED                [ 25%]
backend::test_ducking_level_change_mid_duck_keeps_baseline PASSED        [ 30%]
backend::test_new_speech_interrupts_restore_ramp_and_re_ducks PASSED     [ 35%]
backend::test_on_speaking_changed_never_blocks_during_a_ramp PASSED      [ 40%]
backend::test_enabled_toggle_blocks_and_releases_ducking PASSED          [ 45%]
backend::test_multi_session_pid_and_restore_now_count PASSED             [ 50%]
backend::test_set_target_pid_restores_the_previous_target PASSED         [ 55%]
backend::test_state_change_callback_reports_transitions PASSED           [ 60%]
backend::test_stop_restores_and_joins_the_com_worker PASSED              [ 65%]
backend::test_exception_inside_with_block_still_restores PASSED          [ 70%]
backend::test_atexit_hook_restores_saved_volumes PASSED                  [ 75%]
backend::test_partial_backend_failure_keeps_the_baseline_for_the_next_attempt PASSED [ 80%]
backend::test_ducking_stats_snapshot_is_immutable PASSED                 [ 85%]
backend::test_playback_engine_drives_ducking_end_to_end PASSED           [ 90%]
backend::test_live_pycaw_backend_is_com_safe_and_non_destructive PASSED  [ 95%]
backend::test_live_controller_owns_com_worker_and_stops_clean PASSED     [100%]

============================= 20 passed in 1.66s ==============================
```

### Command 2: `D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests\test_audio_foundation.py D:\BTL\tests\test_audio_capture.py D:\BTL\tests\test_audio_playback.py D:\BTL\tests\test_core_contracts.py -q --tb=short`
- **Exit Code:** `0`
```text
........................................................................ [ 97%]
....                                                                     [100%]
148 passed in 7.06s
```
Full project suite: `582 passed, 21 subtests passed in 18.90s` (exit `0`).

### Command 3: `D:\BTL\.venv\Scripts\ruff.exe check --config D:\BTL\backend\pyproject.toml D:\BTL\backend\app\audio D:\BTL\tests\test_audio_ducking.py`
- **Exit Code:** `0`
```text
All checks passed!
```

### Command 4: `git -c safe.directory=D:/BTL -C D:\BTL status -s`
- **Exit Code:** `0`
```text
 M .ai-ops/PROGRESS_LOG.md
 M .ai-ops/RESUME_CONTEXT.md        <- pre-existing Gemini Neon edits
 M .ai-ops/STATE.json
 M .ai-ops/TASK_BOARD.md            <- pre-existing Gemini Neon edits
 M backend/app/audio/__init__.py
?? .ai-ops/tasks/P2_T04.md          <- pre-existing (issued by Gemini Neon)
?? backend/app/audio/ducking.py
?? tests/test_audio_ducking.py
```

### Extra evidence — real Windows session, non-destructive (benchmark script, own silent WASAPI session)
```text
baseline  {pid: 1.0}   -> ducked {pid: 0.2}  -> restored {pid: 1.0}
exact_restore = True | duck_count = 1 | restore_count = 1 | saved_after_stop = {}
settled = [True, True] | states = [[True, 1], [False, 0], [False, 0]]
worker_alive_after_stop = False
```
Integration test `test_playback_engine_drives_ducking_end_to_end`: real `HeadphoneOutputEngine` notifier → `0.65 → 0.13` while speaking, `0.13 → 0.65` after the idle debounce, both threads gone after `stop()`.

## 4. Hardware & Latency Metrics

- **Peak VRAM:** `0.00 GB / 6.00 GB` (Delta: `+0.00 MB` | Trần: `≤ 4.80 GB`) — pure COM/CPU path, no GPU work, no model loaded.
- **CPU Usage (process, 1 core = 100%):** `37.5%` during the 80 ms duck ramp, `22.2%` during the 220 ms restore ramp, `~0%` idle between sentences. Per-operation cost: session enumeration `72.2 ms` cold / `21.3 ms` warm, cached volume write `0.111 ms`.
- **Ramp timing (real session, real ramps):**

| Phase | Configured ramp | Measured settle | Final level |
|---|---|---|---|
| Duck (`1.0 → 0.20`) | `80 ms` (`5` steps) | `104.5 ms` | `0.20` |
| Restore (`0.20 → 1.0`) | `220 ms` (`14` steps) | `245.6 ms` | `1.0` (bit-exact) |

- **Threading hygiene:** exactly one `ducking-com-worker` thread while running; `0` after `stop()`; `on_speaking_changed()` measured at `< 20 ms` (asserted) while a 400 ms ramp is in flight.
- **Test runtime:** `1.66 s` for the 20 ducking tests (the `0.05 s` mid-ramp probe is the only real sleep), `18.90 s` for the whole project.

## 5. DoD Self-Checklist

- [x] **Exact original restore**: `0.65 → 0.13 → 0.65` (and `1.0 → 0.2 → 1.0` on a real Windows session), including 3 repeated cycles, mid-duck slider changes and `set_target_pid` switching (4 tests).
- [x] **Smooth interruptible ramp**: `compute_ramp_steps` exact endpoint, monotonic steps asserted against the backend write log; new speech mid-restore aborts within one step and re-ducks without ever touching `saved_volumes` (`restore_count == 0`).
- [x] **Crash-safe restore**: exception inside `with` (`__exit__`), `stop()` (immediate, no ramp) and the `atexit` hook all return the exact original level with `saved_volumes == {}` and no leftover thread.
- [x] **Echo-loop & multi-process safety**: `os.getpid()` / `pid <= 4` rejected in `__init__` and `set_target_pid`; `resolve_process_tree_pids` expands a real 2-level child tree and never includes the Sidecar PID; one PID with 2 audio sessions gets both written.
- [x] **Zero placeholders** (`TODO`/`FIXME`/`XXX`/`NotImplemented`/empty `pass`/mock metrics) in `backend/` — `Select-String` returned no match; every backend used by tests is an explicit test double, never shipped code.
- [x] **Strict Scope Lock**: only `ducking.py`, `audio/__init__.py`, `tests/test_audio_ducking.py` + report/log/`STATE.json`.
- [x] **Non-blocking hook**: `on_speaking_changed` never calls COM and never holds the lock while the worker sleeps (asserted `< 20 ms` under a 400 ms ramp).
- [x] **Python 3.12 full type hints**, `ruff --config` `0` errors, prebuilt wheels only (no new package installed), Windows-only syntax (no `&&`/`grep`/`rm -rf`).
- [x] **No real user app was modified**: the live tests only read volumes and write to a non-existent PID; the real-write benchmark ducks a silent WASAPI session owned by the benchmark process itself.

## 6. Notes / Risks for Gemini Neon

1. **`P2-T04` UI hook (for `P4-T03`):** pass `on_state_change=lambda stats: ...` and publish `SidecarEventType.DUCKING_STATE` with `ducking_active=stats.is_ducked` (the `SidecarEventDto` already has the field). `stats.saved_volumes` is a copy, safe to serialize.
2. **Wiring order at session start:** `ducker.start()` → `engine.start()` → `engine.set_playback_state_callback(ducker.on_speaking_changed)`. `set_playback_state_callback` exists on the engine for exactly this (added in `P2-T03`).
3. **Session-creation lag (documented limitation):** `get_volumes()` re-enumerates at the start of every duck/restore transition and refreshes the interface cache, so a *new* audio session opened by the meeting app mid-sentence is ducked from the **next** clause, not instantly. Idle cost stays 0 ms by design; a 200 ms session watcher can be added in `P4` if you want instant coverage.
4. **`ducking_level = 1.0`** means "target = original" (no audible ducking) and is accepted by the schema; the controller still runs the ramp so the UI state stays consistent.
5. **`stop()` skips the restore ramp** (writes the exact baseline immediately, then joins ≤ 2.5 s). That is the crash-safety trade-off requested by the Work Order — the last ≤ 220 ms of the restore ramp is not audible on shutdown.
6. **Phase 3 (`P3-T01` Silero VAD v5):** nothing here touches the 16 kHz capture path or the ring buffer; ducking runs fully on its own thread and adds `0` ms to TTFA (it is triggered by the playback notifier *after* audio is already queued). The only shared resource is `psutil` (already a dependency of `discovery.py`).
7. **Bug found and fixed during self-review:** a rejected `set_volume` (session closed mid-ramp) previously still cleared `saved_volumes`, which would have lost the user's original level. `_apply_plans` now reports rejected writes, and the baseline is only cleared after a fully successful restore (`test_partial_backend_failure_keeps_the_baseline_for_the_next_attempt` covers it).

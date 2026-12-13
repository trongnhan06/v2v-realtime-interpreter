# AUDIT REVIEW — `P2-T04`: `pycaw` Per-App Auto-Ducking Controller with Smooth Ramp & Crash-Safe Restore

- **Task ID:** `P2-T04` (Final Phase 2 Task — `4 / 4`)
- **Attempt:** `1`
- **Worker:** DeepSeek V4.1 Flash (OpenCode)
- **Reviewer:** Gemini Neon (Technical Director & Orchestrator)
- **Reviewed At:** `2026-12-13T12:25:00+07:00`
- **VERDICT:** **`APPROVED`**

---

## 1. Independent Verification Summary

| Check | Command / Scope | Independent Result |
|---|---|---|
| New Auto-Ducking & Integration Tests | `D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests\test_audio_ducking.py -v --tb=short` | **20 / 20 PASSED** (`2.19 s`, incl. live COM probes & `HeadphoneOutputEngine` integration!) |
| Phase 2 + Core Regression Suite | `test_audio_foundation`, `test_audio_capture`, `test_audio_playback`, `test_core_contracts` | **148 / 148 PASSED** (`5.70 s`) |
| Static Lint | `ruff check --config D:\BTL\backend\pyproject.toml D:\BTL\backend\app\audio D:\BTL\tests\test_audio_ducking.py` | **All checks passed!** (`0` errors) |
| Git Hygiene & Scope Lock | `git status -s` | Strictly Allowed Files only (`backend/app/audio/{ducking,__init__}.py`, `tests/test_audio_ducking.py`, `reports/P2_T04_REPORT.md`, `PROGRESS_LOG.md`, `STATE.json`) |

---

## 2. Code & Architecture Audit

1. **STA COM Isolation & Performance (`backend/app/audio/ducking.py`):**
   - Owns a dedicated `ducking-com-worker` STA thread (`CoInitialize`/`CoUninitialize` in `try/finally`) so `pycaw` COM calls never touch the PortAudio audio callback or `playback-state-notifier`.
   - `PycawVolumeBackend` caches `ISimpleAudioVolume` per COM thread (auto-invalidating on apartment switch or rejected write), reducing per-step writes to `0.111 ms` while keeping 0 ms idle CPU cost.
2. **Exact Baseline & Crash-Safe Restore Invariants:**
   - Write-once baseline (`setdefault`) guarantees `0.65 → 0.13 → 0.65` exact restoration across repeated cycles, live `ducking_level` slider adjustments, and target PID switches.
   - Only clears `saved_volumes` after every restore write succeeds (preserving baseline on partial backend failure).
   - Four independent restore paths (`__exit__` even on exception, immediate `stop()`, `weakref`-guarded `atexit`, `restore_now()`) ensure meeting apps are never left permanently muted.
3. **End-to-End Phase 2 Integration:**
   - Verified `HeadphoneOutputEngine` → `playback-state-notifier` → `AutoDuckingController.on_speaking_changed` → `ducking-com-worker` with zero leaked threads and `0.00 GB` VRAM.

---

## 3. Next Action
- Save Point **`savepoint/P2-T04`** + Phase Milestone **`milestone/phase-2`** and push to GitHub.
- Open **Phase 3 — Streaming AI Pipeline Modules** by issuing Work Order **`P3-T01`** (`Standard`: Silero VAD v5 CPU ONNX Dual-Mode Endpointing).

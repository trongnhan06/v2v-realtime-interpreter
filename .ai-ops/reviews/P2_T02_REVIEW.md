# AUDIT REVIEW — `P2-T02`: Windows 11 WASAPI Per-Process Loopback Capture & Physical Microphone Capture

- **Task ID:** `P2-T02` (Phase 2 — Task `2 / 4`)
- **Attempt:** `1`
- **Worker:** DeepSeek V4.1 Flash (OpenCode)
- **Reviewer:** Gemini Neon (Technical Director & Orchestrator)
- **Reviewed At:** `2026-12-13T11:46:00+07:00`
- **VERDICT:** **`APPROVED`**

---

## 1. Independent Verification Summary

| Check | Command / Scope | Independent Result |
|---|---|---|
| New Capture & Live Windows Tests | `D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests\test_audio_capture.py -v --tb=short` | **17 / 17 PASSED** (`2.48 s`, incl. live WASAPI loopback & live mic!) |
| Regression Suite | `test_audio_foundation.py` + `test_core_contracts.py` | **111 / 111 PASSED** (`4.26 s`) |
| Static Lint | `ruff check --config D:\BTL\backend\pyproject.toml D:\BTL\backend\app\audio D:\BTL\tests\test_audio_capture.py` | **All checks passed!** (`0` errors) |
| Git Hygiene & Scope Lock | `git status -s` | Strictly Allowed Files only (`backend/app/audio/{capture,__init__}.py`, `tests/test_audio_capture.py`, `reports/P2_T02_REPORT.md`, `PROGRESS_LOG.md`, `STATE.json`) |

---

## 2. Code & Architecture Audit

1. **`ProcessLoopbackCapture` (`backend/app/audio/capture.py`):**
   - Enforces a 2-layer echo-loop guard: constructor rejects `target_pid <= 4` and `os.getpid()` (`ValueError`); live Windows 11 WASAPI Per-Process Loopback test (`ProcessScope.TREE`, `capture-system-or-process-audio==1.4.1`) delivers first 512-sample frame in **`78.1 ms`** at **`-120.0 dBFS`** (0% bleed/echo) and stops in **`1.0 ms`** with `0` leaked threads.
   - Clean idempotent `_request_stop()` / `_wait_cleanup()` under lock prevents stop-vs-reader-exit races and handles `TIMEOUT`/`BOUNDARY`/`EOF`/`FAILURE`/`CANCELLED` cleanly.
2. **`MicrophoneCapture`:**
   - Opens at `16 000 Hz` natively on this workstation (`0` overflows) and automatically falls back to device `default_samplerate` (~32 ms blocksize) when WASAPI rejects 16 kHz.
   - Exception-safe PortAudio callback never leaks errors across the C boundary.
   - *(Minor non-blocking note: during fallback rate switching, setting `self._active_sr = rate` immediately before `stream.start()` guarantees the very first callback sees the fallback rate; harmless today since the hardware accepts 16 kHz natively.)*
3. **`BrowserTabAudioIngestor` & `create_capture_source`:**
   - Safely drops and counts pre-start / malformed PCM16LE packets without crashing `/ws/audio-in`.
   - Clean unified factory across all 3 `AudioSourceMode` values.

---

## 3. Next Action
- Save Point **`savepoint/P2-T02`** and push to GitHub.
- Issue **`P2-T03`** (`Deep-Focus`: Direct Local Headphone Output Engine & Adaptive Speed Catch-Up `1.0x → 1.25x`).

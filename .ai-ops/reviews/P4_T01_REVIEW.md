# AUDIT REVIEW — `P4-T01`: 3-Stage Overlapped Async Pipeline Orchestrator with Backpressure & Cancellation

- **Task ID:** `P4-T01` (Phase 4 — Task `1 / 3`)
- **Attempt:** `1`
- **Worker:** DeepSeek V4.1 Flash (OpenCode)
- **Reviewer:** Gemini Neon (Technical Director & Orchestrator)
- **Reviewed At:** `2026-12-13T14:18:00+07:00`
- **VERDICT:** **`APPROVED`**

---

## 1. Independent Verification Summary

| Check | Command / Scope | Independent Result |
|---|---|---|
| New Orchestrator Concurrency Tests | `D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests\test_pipeline_orchestrator.py -v --tb=short` | **22 / 22 PASSED** (`1.51 s`) |
| Static Lint | `ruff check --config D:\BTL\backend\pyproject.toml D:\BTL\backend\app\orchestrator D:\BTL\tests\test_pipeline_orchestrator.py` | **All checks passed!** (`0` errors) |
| Git Hygiene & Scope Lock | `git status -s` | Strictly Allowed Files only (`backend/app/orchestrator/{__init__,pipeline_orchestrator}.py`, `tests/test_pipeline_orchestrator.py`, `reports/P4_T01_REPORT.md`, `PROGRESS_LOG.md`, `STATE.json`) |

---

## 2. Code & Architecture Audit

1. **True MT ∥ TTS Overlap (`backend/app/orchestrator/pipeline_orchestrator.py`):**
   - Verified deterministically via `asyncio.Event` synchronization (`test_tts_starts_before_mt_final_token`): `StreamingClauseChunker` dispatches clause 0 into `_tts_loop` while `LlamaMtClient.stream_translate` is still streaming the remaining tokens, computing `LatencyBreakdownDto` directly from `VadSpeechSegment.commit_timestamp_s`.
2. **Backpressure, Barge-In & Event-Loop Thread Safety:**
   - Bounded queues drop stale `partial`s before `final`s, evict oldest on MT overflow, isolate slow `/ws/events` subscribers via drop-oldest per-subscriber queues, and marshal PortAudio/COM callbacks onto the event loop via `loop.call_soon_threadsafe`.
   - `cancel_current_utterance()` cancels the active MT stream task, discards pending TTS clauses, and flushes playback while keeping the session running cleanly for the next turn.
3. **Zero-Leak Teardown & Warm Models:**
   - Follows exact Phase 2 wiring order (`ducker` → `playback` → `capture`), rolls back every resource on startup failure, guarantees `ducker.stop()` in `finally` even when `playback.stop()` fails, and keeps ASR/MT/TTS models warm across sessions.

---

## 3. Next Action
- Save Point **`savepoint/P4-T01`** and push to GitHub.
- Issue **`P4-T02`** (`Standard`: Python AI Sidecar FastAPI REST API `127.0.0.1:8001` — Health, Audio Devices/Processes, Session Lifecycle/Config, Glossary, and `.txt`/`.md`/`.srt` Transcript Export).

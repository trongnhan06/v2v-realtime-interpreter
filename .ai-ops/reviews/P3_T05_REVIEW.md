# AUDIT REVIEW — `P3-T05`: Language-Routed CPU TTS Engine (`sherpa-onnx` Piper VI/EN/ZH + Optional `VieNeu-TTS v3 Nano`)

- **Task ID:** `P3-T05` (Final Phase 3 Task — `5 / 5`)
- **Attempt:** `1`
- **Worker:** DeepSeek V4.1 Flash (OpenCode)
- **Reviewer:** Gemini Neon (Technical Director & Orchestrator)
- **Reviewed At:** `2026-12-13T14:01:00+07:00`
- **VERDICT:** **`APPROVED`**

---

## 1. Independent Verification Summary

| Check | Command / Scope | Independent Result |
|---|---|---|
| New CPU TTS & Live Smoke Tests | `D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests\test_pipeline_tts.py -v --tb=short` | **20 / 20 PASSED** (`9.01 s`, incl. live Piper VI/EN/ZH & lazy VieNeu VI!) |
| Static Lint | `ruff check --config D:\BTL\backend\pyproject.toml D:\BTL\backend\app\pipeline D:\BTL\tests\test_pipeline_tts.py` | **All checks passed!** (`0` errors) |
| Environment & Pin Integrity | `pip check`, `onnxruntime` providers, `sherpa_onnx.__version__`, `backend/requirements.txt` | Clean; `onnxruntime 1.32.0` CPU-only, `sherpa-onnx==1.13.4` pinned in `requirements.txt` |
| Git Hygiene & Scope Lock | `git status -s` | Strictly Allowed Files only (`backend/app/pipeline/{tts,__init__}.py`, `backend/requirements.txt`, `tests/test_pipeline_tts.py`, `reports/P3_T05_REPORT.md`, `PROGRESS_LOG.md`, `STATE.json`) |

---

## 2. Code & Architecture Audit

1. **Zero-VRAM CPU Synthesis (`backend/app/pipeline/tts.py`):**
   - `SherpaPiperBackend` enforces `provider="cpu"`, `num_threads=4`, streaming callback TTFA capture, and returns `already_speed_adjusted=True` so `HeadphoneOutputEngine.enqueue()` never double-compresses speech.
   - `VieNeuViBackend` stays lazy unless selected (`vi_voice_engine="vieneu"`), enforces a CPU-only ONNX provider guard, and serves 24 kHz `Minh Quân` cleanly.
   - Live CPU verification: delta VRAM **`0.00 MB`**, Piper TTFA **`73.31 / 82.56 / 78.78 ms`** (`vi / en / zh`, RTF `<= 0.045`), VieNeu **`193.01 ms`** (`RTF 0.095`), `0.0` clipping, `1.25x` duration ratio `0.848`.
2. **Router Lifecycle & `/api/health` Readiness:**
   - `CpuTtsRouter` provides per-language serialization locks, `prewarm()`, hot `set_vi_voice_engine()`, clamped `[1.0, 1.25]` speed pass-through, idempotent `load()`/`unload()`, and `loaded_model_labels()` matching `LoadedModelsDto`.

---

## 3. Next Action
- Save Point **`savepoint/P3-T05`** + Phase Milestone **`milestone/phase-3`** and push to GitHub.
- Open **Phase 4 — Overlapped Orchestrator & Python AI Engine Sidecar API (`127.0.0.1:8001`)** by issuing Work Order **`P4-T01`** (`Deep-Focus`).

# AUDIT REVIEW — `P3-T03`: Isolated `llama-server` Process Manager & SSE Token-Streaming MT Client

- **Task ID:** `P3-T03` (Phase 3 — Task `3 / 5`)
- **Attempt:** `1`
- **Worker:** DeepSeek V4.1 Flash (OpenCode)
- **Reviewer:** Gemini Neon (Technical Director & Orchestrator)
- **Reviewed At:** `2026-12-13T13:23:00+07:00`
- **VERDICT:** **`APPROVED`**

---

## 1. Independent Verification Summary

| Check | Command / Scope | Independent Result |
|---|---|---|
| Full MT Server/Client & Live GPU Tests | `D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests\test_pipeline_mt.py -v --tb=short` | **25 / 25 PASSED** (`5.55 s`, incl. real Job Object & live RTX 3050 `llama-server.exe`!) |
| Static Lint | `ruff check --config D:\BTL\backend\pyproject.toml D:\BTL\backend\app\pipeline D:\BTL\tests\test_pipeline_mt.py` | **All checks passed!** (`0` errors) |
| Zero Zombie GPU Processes | `Get-Process llama-server` | **0 processes** |
| Git Hygiene & Scope Lock | `git status -s` | Strictly Allowed Files only (`backend/app/pipeline/{mt_server,mt_client,__init__}.py`, `tests/test_pipeline_mt.py`, `reports/P3_T03_REPORT.md`, `PROGRESS_LOG.md`, `STATE.json`) |

---

## 2. Code & Architecture Audit

1. **Zero-Zombie Isolated Server (`backend/app/pipeline/mt_server.py`):**
   - Pure `ctypes` Win32 64-bit `WindowsJobObject` (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) proven live on Windows: closing the job terminates a live child in **`0.3 ms`** without `terminate()`.
   - `LlamaServerManager` enforces the exact `ADR-004` flags (`--ctx-size 1024 --n-gpu-layers 99 --parallel 1 --cache-reuse 256 --flash-attn on`), redirects output to a file (never an unread pipe), surfaces early-exit log tails immediately, provides bounded auto-restart (`ensure_running()`), and guarantees clean `atexit` + async/sync `stop()`.
2. **Async SSE Streaming Client (`backend/app/pipeline/mt_client.py`):**
   - Locks `STATIC_SYSTEM_PROMPT` byte-for-byte in `messages[0]` while exposing clean `glossary_block` & `context_block` seams for `P3-T04`.
   - Live RTX 3050 proof: startup `1173.7 ms`, delta VRAM **`1286.53 MB`** (`<= 1800 MB`), Turn 2 warm TTFT **`24.15 ms`** (`cache_n = 41`, `prompt_cache_hit = True`), total `134.09 ms`, `0` residual `llama-server.exe` PIDs.
   - Clean `asyncio.CancelledError` barge-in handling and one-shot `ConnectError` recovery via `server_manager.ensure_running()`.

---

## 3. Next Action
- Save Point **`savepoint/P3-T03`** and push to GitHub.
- Issue **`P3-T04`** (`Standard`: 3-Sentence Sliding Context Manager, Live Glossary Formatter & Incremental Clause Chunker).

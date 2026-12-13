# Execution Report: P3-T03

- **Task ID:** P3-T03 | **Worker:** DeepSeek V4.1 Flash (OpenCode) | **Attempt:** 1 | **Status:** READY_FOR_REVIEW | **Timestamp:** 2026-12-13 13:17

## 1. Summary of Changes

- Added `mt_server.py`: pure-`ctypes` `WindowsJobObject` (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`, idempotent `close()`, never crashes on refused nested-job assignment) and `LlamaServerManager` (exact `ADR-004` command, file-backed log, `/health` polling with early-exit log tail, bounded `ensure_running()` restart, idempotent async/sync `stop`, `atexit` weakref hook, `status()`).
- Added `mt_client.py`: `STATIC_SYSTEM_PROMPT` KV anchor, `build_mt_messages()` (HY-MT1.5 EN/ZH instructions + glossary/context hooks for `P3-T04`), and `LlamaMtClient` async SSE streaming with per-token `MtTokenEvent`, `timings.cache_n` → `prompt_cache_hit`, one-shot `ConnectError` reconnect via `ensure_running()`, and cancellation counting for barge-in.
- Exported 13 new public symbols from `backend/app/pipeline/__init__.py`.
- Added `tests/test_pipeline_mt.py`: 22 test functions (25 collected cases) = 24 deterministic cases + 2 live tests (real `WindowsJobObject` child-kill proof; real RTX 3050 `llama-server.exe` smoke).
- Fixed no existing module: `vad.py`, `asr.py`, `core/`, `web/`, `benchmarks/`, `scripts/` untouched.

## 2. Modified / Created Files

| File Path | Action | Purpose |
|---|---|---|
| `backend/app/pipeline/mt_server.py` | Created | `WindowsJobObject`, `LlamaServerConfig`/`Status`/`Error`, `LlamaServerManager` |
| `backend/app/pipeline/mt_client.py` | Created | `STATIC_SYSTEM_PROMPT`, `build_mt_messages`, `LlamaMtClient` SSE streaming |
| `backend/app/pipeline/__init__.py` | Modified | Public exports for the two MT modules |
| `tests/test_pipeline_mt.py` | Created | 22 focused tests + 2 live proofs |
| `.ai-ops/reports/P3_T03_REPORT.md` | Created | This report |
| `.ai-ops/PROGRESS_LOG.md` | Appended | `[START]`, `[CHECKPOINT]`, `[SUBMIT]` |
| `.ai-ops/STATE.json` | Modified | `next_actor` → `NEON`, `updated_at` |

## 3. Verification & Test Evidence (RAW TERMINAL OUTPUT)

### Command 1: `D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests\test_pipeline_mt.py -v --tb=short`
- **Exit Code:** `0`
```text
backend::test_build_messages_static_system_prompt_and_english_instruction PASSED [  4%]
backend::test_build_messages_uses_chinese_instruction_for_zh PASSED      [  8%]
backend::test_build_messages_injects_glossary_and_three_sentence_context PASSED [ 12%]
backend::test_build_messages_rejects_invalid_input PASSED                [ 16%]
backend::test_server_config_validates_bounds[port-80] PASSED             [ 20%]
backend::test_server_config_validates_bounds[port-70000] PASSED          [ 24%]
backend::test_server_config_validates_bounds[ctx_size-128] PASSED        [ 28%]
backend::test_server_config_validates_bounds[max_restarts--1] PASSED     [ 32%]
backend::test_build_command_matches_adr_004 PASSED                       [ 36%]
backend::test_start_requires_existing_binary_and_model PASSED            [ 40%]
backend::test_start_reports_early_exit_with_log_tail PASSED              [ 44%]
backend::test_start_times_out_when_health_never_ready PASSED             [ 48%]
backend::test_start_stop_lifecycle_status_and_idempotency PASSED         [ 52%]
backend::test_ensure_running_restarts_then_stops_at_quota PASSED         [ 56%]
backend::test_stop_kills_process_after_grace_timeout PASSED              [ 60%]
backend::test_windows_job_object_kills_child_on_close PASSED             [ 64%]
backend::test_stream_translate_parses_tokens_and_cache_timings PASSED    [ 68%]
backend::test_stream_request_payload_matches_contract PASSED             [ 72%]
backend::test_stream_without_timings_reports_cache_miss PASSED           [ 76%]
backend::test_stream_retries_once_after_connect_error PASSED             [ 80%]
backend::test_stream_raises_without_server_manager_on_connect_error PASSED [ 84%]
backend::test_stream_http_error_increments_failed_counter PASSED         [ 88%]
backend::test_stream_cancellation_increments_cancelled_counter PASSED    [ 92%]
backend::test_translate_returns_result_and_close_releases_owned_client PASSED [ 96%]
backend::test_live_llama_server_smoke_on_rtx_3050 PASSED                 [100%]

============================= 25 passed in 4.64s ==============================
```

### Command 2: `D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests\test_pipeline_vad.py D:\BTL\tests\test_core_contracts.py -q --tb=short`
- **Exit Code:** `0`
```text
........................................................................ [ 62%]
............................................                             [100%]
116 passed in 3.00s
```

### Command 3: `D:\BTL\.venv\Scripts\ruff.exe check --config D:\BTL\backend\pyproject.toml D:\BTL\backend\app\pipeline D:\BTL\tests\test_pipeline_mt.py`
- **Exit Code:** `0`
```text
All checks passed!
ruff exit=0
```

### Command 4: `Get-Process llama-server -ErrorAction SilentlyContinue`
- **Exit Code:** `0` (no output = no process)
```text
NO_LLAMA_SERVER_PROCESS
```

### Command 5: `git.exe -c safe.directory=D:/BTL -C D:\BTL status -s`
- **Exit Code:** `0`
```text
 M .ai-ops/PROGRESS_LOG.md
 M .ai-ops/RESUME_CONTEXT.md
 M .ai-ops/STATE.json
 M .ai-ops/TASK_BOARD.md
 M backend/app/pipeline/__init__.py
?? .ai-ops/tasks/P3_T03.md
?? backend/app/pipeline/mt_client.py
?? backend/app/pipeline/mt_server.py
?? tests/test_pipeline_mt.py
```
`RESUME_CONTEXT.md`, `TASK_BOARD.md`, `tasks/P3_T03.md` and the assign fields of `STATE.json` were already uncommitted from Neon's `P3-T03` issuance; this worker only appended `PROGRESS_LOG.md`, wrote the two product modules, extended `__init__.py`, added the test file, and changed `next_actor`/`updated_at`.

### Live probe (real `llama-server.exe` b13171 + `HY-MT1.5-1.8B-Q4_K_M.gguf`, `VramPeakMonitor(1800 MB)`)
```json
{"startup_ms": 1173.7, "status": {"running": true, "ready": true, "pid": 33132,
 "jobAssigned": true, "baseUrl": "http://127.0.0.1:8081"},
 "turns": [
  {"dir": "en->vi", "text": "Chào mừng mọi người. Cảm ơn các bạn đã tham gia.", "ttft_ms": 231.67, "total_ms": 411.73, "tokens": 19, "cache_n": 0, "hit": false},
  {"dir": "vi->en", "text": "Hello everyone. Let’s get started with this meeting.", "ttft_ms": 24.15, "total_ms": 134.09, "tokens": 12, "cache_n": 41, "hit": true}],
 "vram": {"baseline_mb": 143.0, "peak_mb": 1429.53, "delta_mb": 1286.53, "cpu_avg": 26.8, "cpu_peak": 81.0},
 "residual_pids": []}
```

### Windows Job Object zero-zombie proof (child `python -c "time.sleep(30)"`, no `terminate()`)
```text
assign=True exit=0 kill_after_close_ms=0.3
```

## 4. Hardware & Latency Metrics

- **Peak VRAM:** `1429.53 MB / 6144 MB` (Delta: `1286.53 MB` | MT cap: `≤ 1800 MB`, system ceiling `≤ 4.80 GB`) ✅
- **CPU Usage (Avg / Peak):** `26.8% / 81.0%` (startup burst; streaming steady-state low)
- **Latency / Quality:** startup `1173.7 ms`; TTFT `231.67 ms` cold → `24.15 ms` warm (2nd turn, `cache_n = 41`, `prompt_cache_hit = True`); total `411.73 / 134.09 ms`; `19 / 12` tokens; real EN→VI and VI→EN translations non-empty.
- **Job Object kill latency:** `0.3 ms` after `close()` (child reaped by the OS, `terminate()` never called).

## 5. DoD Self-Checklist

- [x] Acceptance 1 — Real Windows test proves job-close kills a live child without `terminate()` (`0.3 ms`, test `test_windows_job_object_kills_child_on_close`).
- [x] Acceptance 2 — `build_command()` exact `ADR-004` vector; missing binary/model → `LlamaServerError`; early exit reports 2000-char log tail immediately; health timeout raises; `ensure_running()` restarts exactly `max_restarts` then raises; `stop()` idempotent (covered by 6 lifecycle tests).
- [x] Acceptance 3 — SSE parsing/`timings.cache_n`, `ConnectError` single retry through `ensure_running()`, cancellation counter, HTTP-500 → `MtTranslationError` (8 mock-transport tests).
- [x] Acceptance 4 — Live RTX 3050 stream smoke: 2 real sentences, `prompt_cache_hit=True` on turn 2, delta VRAM `1286.53 MB ≤ 1600 MB`, `0` residual `llama-server.exe`.
- [x] Acceptance 5 — 22 test functions / 25 cases PASS; regression 116/116 PASS; `ruff` 0 errors; `Get-Process llama-server` empty; `git status -s` only allowed files.
- [x] Zero placeholders (`TODO`/`FIXME`/empty `pass`/`NotImplementedError`/mock data) in `backend/app/pipeline/mt_*.py`.
- [x] Strict Scope Lock: no edits to `vad.py`, `asr.py`, `audio/`, `core/`, `web/`, `benchmarks/`, `scripts/`; no new packages; no git commit/tag/push.
- [x] Windows/PowerShell hygiene: `pathlib.Path`, `CREATE_NO_WINDOW`, no `subprocess.PIPE`, Job Object + `atexit` cleanup, temp logs released.
- [x] Full type hints; frozen slots dataclasses; `LanguageCode | str` accepted with `"auto"` rejected.

## 6. Notes / Risks for Gemini Neon

- `cache_n = 41` on turn 2 proves cross-turn prefix reuse even when the user instruction differs (static system prompt is the shared prefix). First turn is cold by definition (`cache_n = 0`, TTFT `231.67 ms`); warm TTFT `24.15 ms` matches the `ADR-004` `19.9 ms` reference.
- `status().ready` is a synchronous snapshot: `True` means the child is alive and no lifecycle error is recorded. Authoritative liveness stays `await is_healthy()` (`GET /health`, 2.0 s timeout).
- `LlamaServerManager.close()` releases only the internally created health client; an injected `httpx.AsyncClient` stays owned by the caller (mirrors `LlamaMtClient`).
- `ensure_running()` counts only restarts, not the initial start; quota exhaustion raises without another spawn. `stop()` deliberately preserves `restart_count`.
- For `P3-T04`: use `build_mt_messages(context_block=..., glossary_block=...)` as the only prompt composition seam; keep `messages[0]` byte-identical, cap context to the last 3 sentences, and stream `MtTokenEvent.delta` into the clause chunker for first-audio TTFA. Chunker tuning note from `P1-T05` (6–7 words VI/EN, 10 chars ZH) still applies.

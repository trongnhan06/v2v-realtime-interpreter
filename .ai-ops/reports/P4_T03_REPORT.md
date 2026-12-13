# Execution Report: P4-T03

- **Task ID:** P4-T03 | **Worker:** DeepSeek V4.1 Flash (OpenCode) | **Attempt:** 1 | **Status:** READY_FOR_REVIEW | **Timestamp:** 2026-12-13 15:02

## 1. Summary of Changes

- Added `backend/app/api/websockets.py`: `create_ws_router()` with `WS /ws/events` (immediate `telemetry` frame, orchestrator event forwarding, periodic telemetry every `telemetry_interval_s`, one send lock per connection, multi-client fan-out, guaranteed `unsubscribe_events()` on every exit path) and `WS /ws/audio-in` (binary PCM16 chunks → `orchestrator.ingest_browser_pcm16()`, text keepalives ignored, clean disconnect).
- Exported `create_ws_router` + `DEFAULT_TELEMETRY_INTERVAL_S` from `backend/app/api/__init__.py`.
- Added `backend/app/main.py`: `allowed_cors_origins()` (strict localhost only, never `"*"`), `build_production_runtime()` (constructs real services **without** loading models or spawning processes), `create_app()` (REST + WS routers, CORS middleware, lifespan preload/shutdown), module-level `app = create_app()`.
- Lifespan: startup preloads ASR → TTS (`load` + `prewarm`) → `llama-server.start()`; every step degrades with a log on failure. Shutdown always runs `stop_session → mt_client.close → llama_server.close → asr.unload → tts.unload → telemetry.close`, each step isolated so one failure never skips the rest.
- Added `tests/test_sidecar_ws_and_app.py`: 21 sharp tests (WS hubs over ASGI, CORS preflight/simple requests, lifespan ordering/failure isolation, import-safety subprocess probe).

## 2. Modified / Created Files

| File Path | Action | Purpose |
|---|---|---|
| `backend/app/api/websockets.py` | Created | `/ws/events` + `/ws/audio-in` hubs |
| `backend/app/api/__init__.py` | Modified | Export `create_ws_router`, `DEFAULT_TELEMETRY_INTERVAL_S` |
| `backend/app/main.py` | Created | App factory, CORS, lifespan, import-safe `app` |
| `tests/test_sidecar_ws_and_app.py` | Created | 21 WS / CORS / lifespan / import-safety tests |
| `.ai-ops/reports/P4_T03_REPORT.md` | Created | This report |
| `.ai-ops/PROGRESS_LOG.md` | Modified (append-only) | `[START]` / `[CHECKPOINT]` / `[SUBMIT]` |
| `.ai-ops/STATE.json` | Modified | `next_actor` → `NEON`, `updated_at` |

## 3. Verification & Test Evidence (RAW TERMINAL OUTPUT)

### Command 1: `D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests\test_sidecar_ws_and_app.py -v --tb=short`
- **Exit Code:** `0`
```text
backend::test_allowed_cors_origins_dedupes_and_strips_trailing_slash PASSED [  4%]
backend::test_allowed_cors_origins_never_allow_wildcard PASSED           [  9%]
backend::test_application_mounts_rest_and_websocket_hubs PASSED          [ 14%]
backend::test_create_app_rejects_non_positive_telemetry_interval PASSED  [ 19%]
backend::test_cors_preflight_allows_both_local_origins[http://localhost:5000] PASSED [ 23%]
backend::test_cors_preflight_allows_both_local_origins[http://127.0.0.1:5000] PASSED [ 28%]
backend::test_cors_preflight_rejects_unknown_origin PASSED               [ 33%]
backend::test_simple_request_from_trusted_origin_is_allowed PASSED       [ 38%]
backend::test_lifespan_startup_preloads_models_in_order PASSED           [ 42%]
backend::test_lifespan_shutdown_without_preload_releases_everything PASSED [ 47%]
backend::test_lifespan_isolates_a_failing_shutdown_step PASSED           [ 52%]
backend::test_lifespan_degrades_when_asr_load_fails PASSED               [ 57%]
backend::test_lifespan_continues_when_tts_prewarm_fails PASSED           [ 61%]
backend::test_ws_events_sends_initial_camel_case_telemetry PASSED        [ 66%]
backend::test_ws_events_forwards_orchestrator_events PASSED              [ 71%]
backend::test_ws_events_streams_periodic_telemetry_with_increasing_sequence PASSED [ 76%]
backend::test_ws_events_unsubscribes_queue_on_disconnect PASSED          [ 80%]
backend::test_ws_events_supports_multiple_clients PASSED                 [ 85%]
backend::test_ws_audio_in_ingests_binary_pcm16_chunks PASSED             [ 90%]
backend::test_ws_audio_in_ignores_text_keepalive_without_dropping_audio PASSED [ 95%]
backend::test_import_app_main_is_side_effect_free PASSED                 [100%]

============================= 21 passed in 5.73s ==============================
```

### Command 2: `... -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests\test_sidecar_rest.py D:\BTL\tests\test_pipeline_orchestrator.py D:\BTL\tests\test_core_contracts.py -q --tb=short`
- **Exit Code:** `0`
```text
........................................................................ [ 53%]
..............................................................           [100%]
134 passed in 3.04s
```

### Command 3: `D:\BTL\.venv\Scripts\ruff.exe check --config D:\BTL\backend\pyproject.toml D:\BTL\backend\app\api D:\BTL\backend\app\main.py D:\BTL\tests\test_sidecar_ws_and_app.py`
- **Exit Code:** `0`
```text
All checks passed!
```

### Command 4: `Get-Process llama-server -ErrorAction SilentlyContinue`
- **Exit Code:** `0` (no output = no process)
```text
llama_processes=0
```

### Command 5: `git -c safe.directory=D:/BTL -C D:\BTL status -s`
- **Exit Code:** `0`
```text
 M .ai-ops/PROGRESS_LOG.md
 M .ai-ops/RESUME_CONTEXT.md
 M .ai-ops/STATE.json
 M .ai-ops/TASK_BOARD.md
 M backend/app/api/__init__.py
?? .ai-ops/tasks/P4_T03.md
?? backend/app/api/websockets.py
?? backend/app/main.py
?? tests/test_sidecar_ws_and_app.py
```
(Only the 4 allowed product files changed; `.ai-ops/*` are Neon's control-plane files + this report/log.)

### Command 6: Import-safe probe (`python -c "import app.main ..."` from `D:\BTL\backend`)
- **Exit Code:** `0`
```json
{"importMs": 1639.9, "vramBeforeMb": 143.0, "vramAfterMb": 143.0, "vramDeltaMb": 0.0,
 "ownPidInComputeApps": false, "llamaRunning": false,
 "gpuName": "NVIDIA GeForce RTX 3050 6GB Laptop GPU", "vramUsedMb": 143.0,
 "cpuPercent": 9.7, "ramUsedGb": 11.68}
```

### Command 7 (full regression, one process): `... -m pytest -c ... D:\BTL\tests -q --tb=line`
- **Exit Code:** `0`
```text
755 passed, 21 subtests passed in 35.11s
```

## 4. Hardware & Latency Metrics (Bắt buộc với task AI / âm thanh / pipeline)

- **Peak VRAM:** `0.00 GB` delta from `import app.main` (`143.00 MB` total GPU idle, unchanged) | Trần: `≤ 4.80 GB`.
- **Own process in NVML compute apps:** `false` → import allocates no CUDA context; `llama-server` running: `false`.
- **Import cold time:** `1639.9 ms` (FastAPI + pipeline modules + bundled Silero VAD ONNX on CPU, 0 MB VRAM).
- **CPU / RAM (snapshot after import):** `9.7%` / `11.68 GB` used.
- **Test timing:** 21 new tests `5.73 s`; 134 regression `3.04 s`; full suite `35.11 s`.
- **End-to-end TTFA:** N/A this task (no inference / model load); baseline `p50 543.81 / p95 942.53 ms` unchanged.

## 5. DoD Self-Checklist

- [x] Import-safe `app.main`: exit 0, `vramDeltaMb 0.0`, own PID absent from NVML compute processes, `llamaRunning false`, `asrLoaded false`, TTS labels `null` (Command 6).
- [x] `WS /ws/events`: initial `telemetry` frame (`sequence 1`, `eventType "telemetry"`, camelCase `vramUsedMb`), forwarded `finalMt` event (`sequence 42`, `translatedText` intact), periodic telemetry `1→2→3`, two concurrent clients, `unsubscribe_events()` after disconnect (tests 14–18).
- [x] `WS /ws/audio-in`: two `1024-byte` PCM chunks ingested in order, text keepalives ignored while audio keeps flowing, disconnect leaves no task behind (tests 19–20).
- [x] Strict localhost CORS: preflight + simple GET from `http://localhost:5000` and `http://127.0.0.1:5000` allowed; `https://evil.example` gets no `Access-Control-Allow-Origin`; wildcard config never emitted (tests 1, 2, 5–8).
- [x] Lifespan: startup order `asr.load → tts.load → tts.prewarm → llama.start`; shutdown order `stop_session → mt_client.close → llama.close → asr.unload → tts.unload → telemetry.close`; a failing shutdown step does not skip the rest; ASR/TTS failures degrade but still start (tests 9–13).
- [x] Zero placeholders (`TODO`/`FIXME`/`pass`/mock) in `backend/app/api/websockets.py`, `backend/app/main.py`, `backend/app/api/__init__.py` (grep clean); only the 4 allowed product files touched.
- [x] Windows hygiene: no `&&`/`grep`/`rm`; zero `llama-server` processes after verification; telemetry closed in lifespan.

## 6. Notes / Risks for Gemini Neon

- **NVML at import (by design):** module-level `app = create_app()` constructs `HardwareTelemetryCollector`, so importing `app.main` performs `nvmlInit` (0 MB VRAM, no compute context). The test module releases that import-time collector during collection so `test_core_contracts`' "NVML released after close" assertions stay isolated; the real server keeps NVML for its lifetime.
- **Graceful cancellation on `/ws/events`:** server shutdown / ASGI test teardown raises `CancelledError`; the endpoint logs at debug and still unsubscribes. Real browser disconnects arrive as a `websocket.disconnect` message instead.
- **Sequence semantics:** telemetry frames use a per-connection counter `1..n`; orchestrator events keep the orchestrator's global sequence. The contract only defines the envelope, not global uniqueness.
- **Timing flake observed once:** a full-suite run under CPU contention failed `test_pipeline_tts::test_live_cpu_piper_and_vieneu_smoke` and `test_pipeline_vad::test_scoring_latency_stays_under_budget`; both pass in isolation (`46 passed`) and the final full-suite run is green (`755 passed`). Pre-existing timing sensitivity, not caused by P4-T03.
- **No live model boot performed:** a real `uvicorn` startup would load Whisper/llama and briefly consume GPU; the startup/shutdown contract is covered deterministically by recording fakes.
- **Phase 5 handoff (`P5-T01`):** Blazor app at `http://localhost:5000` should consume `ws://127.0.0.1:8001/ws/events` (camelCase JSON envelope) and push `AudioWorklet` frames as binary `1024-byte` PCM16LE to `ws://127.0.0.1:8001/ws/audio-in`; CORS already trusts both `localhost:5000` and `127.0.0.1:5000`.

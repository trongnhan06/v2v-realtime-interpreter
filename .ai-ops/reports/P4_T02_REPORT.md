# Execution Report: P4-T02

- **Task ID:** `P4-T02` | **Worker:** DeepSeek V4.1 Flash (OpenCode) | **Attempt:** 1 | **Status:** READY_FOR_REVIEW | **Timestamp:** 2026-12-13 14:25
- **Scope:** `backend/app/api/{__init__,exporter,runtime,routes}.py` + `tests/test_sidecar_rest.py` (no `main.py`, no WebSocket, no CORS — reserved for `P4-T03`).

## 1. Summary of Changes
- Added `app.api.exporter`: `ExportPayload`, `format_srt_timestamp()` (millisecond-truth rounding, zero-clamped) and `export_transcript()` rendering UTF-8 `.txt`, `.md` and `.srt` from the orchestrator's `TranscriptRecord` history, with session-anchored timestamps, Markdown table escaping, SRT cue minimum `500 ms` and sanitized download filenames.
- Added `app.api.runtime.SidecarRuntime`: the long-lived dependency container (`AppSettings`, `HardwareTelemetryCollector`, `AudioDiscoveryService`, `PipelineOrchestrator`, optional llama/ASR/TTS handles) plus `build_health_response()` that reads live telemetry off-loop, probes `llama-server` health defensively and reports `ok` / `degraded` from the real session state.
- Added `app.api.routes.create_rest_router(runtime)`: exactly 11 frozen endpoints, every JSON body serialized through `dump_camel_json()` (byte-for-byte the P0-T03 contract), blocking Windows audio probes offloaded with `asyncio.to_thread`.
- Session error mapping: start `RuntimeError("already active")` → `409`, `ValueError` → `400`, audio/runtime failure (`AudioCaptureError` etc.) → `500`; patch config `ValueError` → `400`, `RuntimeError("No active session")` → `409`; Pydantic schema/enum failures → `422`.
- `GET /api/transcript/export` selects `txt` by default via `Query(alias="format")`, joins history + session status, and returns UTF-8 bytes with the exact `Content-Type` / `Content-Disposition` download headers.

## 2. Modified / Created Files
| File Path | Action | Purpose |
|---|---|---|
| `backend/app/api/__init__.py` | Created | Public exports of the REST layer |
| `backend/app/api/exporter.py` | Created | `ExportPayload`, `format_srt_timestamp`, `export_transcript` (TXT/MD/SRT) |
| `backend/app/api/runtime.py` | Created | `SidecarRuntime` container + `build_health_response` |
| `backend/app/api/routes.py` | Created | `create_rest_router(runtime)` with the 11 REST endpoints |
| `tests/test_sidecar_rest.py` | Created | 22 REST contract / export tests |
| `.ai-ops/reports/P4_T02_REPORT.md` | Created | This report |
| `.ai-ops/PROGRESS_LOG.md` | Appended | `[START]`, `[CHECKPOINT]`, `[SUBMIT]` only |
| `.ai-ops/STATE.json` | Modified | `"next_actor": "NEON"` + `updated_at` only |

## 3. Verification & Test Evidence (RAW TERMINAL OUTPUT)

### Command 1: `python -m pytest -c backend/pyproject.toml tests/test_sidecar_rest.py -v --tb=short`
- **Exit Code:** `0`
```text
platform win32 -- Python 3.12.10, pytest-9.2.0, pluggy-1.7.0 -- D:\BTL\.venv\Scripts\python.exe
rootdir: D:\BTL\backend
configfile: pyproject.toml
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function
collected 22 items

backend::test_route_inventory_matches_frozen_contract PASSED             [  4%]
backend::test_health_returns_live_camel_case_payload PASSED              [  9%]
backend::test_health_reports_degraded_state_and_unhealthy_llama PASSED   [ 13%]
backend::test_audio_devices_are_camel_case PASSED                        [ 18%]
backend::test_audio_processes_are_camel_case PASSED                      [ 22%]
backend::test_session_status_idle_contract PASSED                        [ 27%]
backend::test_session_start_runs_and_double_start_conflicts PASSED       [ 31%]
backend::test_session_start_maps_value_error_400_and_audio_error_500 PASSED [ 36%]
backend::test_session_start_rejects_invalid_schema PASSED                [ 40%]
backend::test_session_config_hot_update PASSED                           [ 45%]
backend::test_session_config_rejects_source_mode_change PASSED           [ 50%]
backend::test_session_config_conflicts_when_idle PASSED                  [ 54%]
backend::test_session_cancel_and_stop_are_idempotent PASSED              [ 59%]
backend::test_glossary_round_trip_is_camel_case PASSED                   [ 63%]
backend::test_glossary_rejects_invalid_payload PASSED                    [ 68%]
backend::test_export_txt_download PASSED                                 [ 72%]
backend::test_export_md_escapes_table_pipes PASSED                       [ 77%]
backend::test_export_srt_timestamps_and_minimum_cue PASSED               [ 81%]
backend::test_export_empty_history_all_formats PASSED                    [ 86%]
backend::test_export_rejects_unknown_format PASSED                       [ 90%]
backend::test_format_srt_timestamp_clamps_and_rounds PASSED              [ 95%]
backend::test_export_filename_is_sanitized PASSED                        [100%]

============================= 22 passed in 1.77s ==============================
```

### Command 2: `python -m pytest -c backend/pyproject.toml tests/test_pipeline_orchestrator.py tests/test_core_contracts.py -q --tb=short`
- **Exit Code:** `0`
```text
........................................................................ [ 64%]
........................................                                 [100%]
112 passed in 4.10s
```

### Command 3: `ruff check --config backend/pyproject.toml backend/app/api tests/test_sidecar_rest.py`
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
?? .ai-ops/reports/P4_T02_REPORT.md
?? .ai-ops/tasks/P4_T02.md
?? backend/app/api/
?? tests/test_sidecar_rest.py
```
*(The `RESUME_CONTEXT.md` / `TASK_BOARD.md` / `tasks/P4_T02.md` entries are Gemini Neon's pre-existing control-plane changes; DeepSeek touched only the eight Allowed Files above.)*

### 11-route inventory (asserted exactly, `test_route_inventory_matches_frozen_contract`)
| Method | Path | Verified behaviour |
|---|---|---|
| `GET` | `/api/health` | `status`, `sidecarVersion`, `sessionState`, `llamaServerReady`, `loadedModels.{asr,mt,ttsVi,ttsEnZh}`, live `telemetry` |
| `GET` | `/api/audio/devices` | `inputs[]` / `outputs[]` with `hostApi`, `defaultSampleRate`, `isDefault` |
| `GET` | `/api/audio/processes` | `processes[]` with `displayName`, `isAudioActive` |
| `GET` | `/api/session/status` | `state`, `sessionId`, `config`, `startedAt`, `errorMessage` |
| `POST` | `/api/session/start` | `200 running`, double start `409`, `ValueError` `400`, `AudioCaptureError` `500`, bad schema `422` |
| `POST` | `/api/session/stop` | `200 idle`, idempotent |
| `PATCH` | `/api/session/config` | hot `200`, `sourceMode` change `400`, idle `409` |
| `POST` | `/api/session/cancel` | `200`, idempotent, calls `cancel_current_utterance()` |
| `GET` | `/api/glossary` | `{"entries": [...]}` |
| `PUT` | `/api/glossary` | round-trip camelCase entries, invalid payload `422` |
| `GET` | `/api/transcript/export?format=txt\|md\|srt` | default `txt`, UTF-8 body + `Content-Disposition`, unknown format `422` |

### `camelCase` parity evidence
- `test_health_returns_live_camel_case_payload` asserts `sidecarVersion`, `llamaServerReady`, `loadedModels.ttsVi`, `loadedModels.ttsEnZh`, `telemetry.vramBudgetMb`.
- `test_audio_devices_are_camel_case` / `test_audio_processes_are_camel_case` assert the full dicts (`hostApi`, `defaultSampleRate`, `isDefault`, `displayName`, `isAudioActive`).
- `test_glossary_round_trip_is_camel_case` asserts `sourceTerm` / `targetTerm` / `notes`.
- Every test payload passes `_assert_camel_case_keys()`, a recursive scan that fails on **any** key containing `_` (zero `snake_case` leaks).

### Export evidence
- TXT: header + `[00:00:02] [en->vi] Hello team.` / `  => Xin chào cả nhóm.` (default `format` equals explicit `txt`).
- MD: `# Bilingual Meeting Transcript`, session metadata, table row `| 1 | 00:00:02 | en->vi | Left \| right | Trái \| phải |` (pipes escaped).
- SRT: exact body `1 / 00:00:02,000 --> 00:00:03,000 / translation / source` and second short cue clamped to `00:00:04,500` (>= 500 ms).
- Empty history: TXT/MD still return a clean header, SRT returns an empty body, filename falls back to `transcript-session.srt`.
- `format_srt_timestamp`: `-3.5 → 00:00:00,000`, `59.9996 → 00:01:00,000`, `3661.25 → 01:01:01,250`.

## 4. Hardware & Latency Metrics
- **Peak VRAM:** `0.00 GB` delta (`nvidia-smi --query-gpu=memory.used` = `0 MiB` before **and** after the suite; the REST tests use fakes for orchestrator/telemetry/discovery, so no model or audio device is opened).
- **Wall time:** 22 REST tests in `1.77 s` (~`80 ms`/test); regression 112 tests in `4.10 s`. Blocking probes are offloaded with `asyncio.to_thread`, so endpoint latency never includes `sounddevice` / `pycaw` enumeration on the event loop.
- **Latency contract:** unchanged production baseline (`ADR-004` `p50 543.81 / p95 942.53 ms`); this task adds no inference work.

## 5. DoD Self-Checklist
- [x] All 11 endpoints present and exercised through `FastAPI()` + `httpx.AsyncClient(ASGITransport)` (criterion 1).
- [x] 100% `camelCase` raw-JSON parity, recursive `_`-key scan on every payload (criterion 2).
- [x] Lifecycle mapping: start 200/409/400/500/422, patch hot 200/400/409, cancel/stop idempotent, glossary 422 (criterion 3).
- [x] TXT/MD/SRT UTF-8 with empty-history safety, SRT numbering/timestamps/500 ms cues, exact headers/filenames (criterion 4).
- [x] 22 sharp tests PASS, regression PASS, `ruff --config` 0 errors, `git status -s` only Allowed Files (criterion 5).
- [x] Zero placeholders (`TODO`/`FIXME`/`mock`/`NotImplementedError` scan → `0`), no `main.py`/CORS/WebSocket, no new packages.
- [x] Windows-safe: pure `pathlib`-free blob rendering, `datetime` arithmetic on UTC-aware values, no POSIX shell.

## 6. Notes / Risks for Gemini Neon (`P4-T03` WebSocket + lifespan)
1. **Mount order in `main.py`:** build one `SidecarRuntime` in the lifespan, then `app.include_router(create_rest_router(runtime))`; add CORS with `runtime.settings.web_origin` (plus `http://127.0.0.1:5000` per contract).
2. **Health probe cost:** `build_health_response()` calls the live NVML/psutil snapshot and the `llama-server` probe on every request; if the Blazor poll interval is tight, `P4-T03` may cache it for ~1 s.
3. **Export filenames** are ASCII-sanitized (`transcript-<safe-session-id>.<ext>`); a non-ASCII session id falls back to `transcript-session.<ext>`.
4. **Contract gap for events:** `SidecarEventDto` still has no `sessionState` field (noted in `P4_T01_REPORT.md`); extend the frozen contract before wiring `/ws/events`.
5. **`snake_case` inputs:** `SessionConfigDto`/`GlossaryPayload` accept both aliases (`populate_by_name=True`); C# must keep sending `camelCase`, which the response side now guarantees.

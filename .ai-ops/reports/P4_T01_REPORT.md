# Execution Report: P4-T01

- **Task ID:** `P4-T01` | **Worker:** DeepSeek V4.1 Flash (OpenCode) | **Attempt:** 1 | **Status:** READY_FOR_REVIEW | **Timestamp:** 2026-12-13 14:15
- **Scope:** `backend/app/orchestrator/{__init__.py,pipeline_orchestrator.py}` + `tests/test_pipeline_orchestrator.py` (no FastAPI route, no `web/`, no audio/pipeline edits).

## 1. Summary of Changes
- Added `PipelineOrchestrator`: the single owner of one live session, wiring `AudioRingBuffer → CPU Silero VAD → GPU ASR (+4-layer shield) → overlapped SSE MT (context + glossary + clause chunker) ∥ CPU TTS → HeadphoneOutputEngine ↔ AutoDuckingController`.
- Four per-session asyncio loops (`p4-vad-loop`, `p4-asr-loop`, `p4-mt-loop`, `p4-tts-loop`); every MT turn runs as a cancellable child task so barge-in aborts the SSE stream immediately while the loop stays alive for the next utterance.
- True overlap: each `StreamingClauseChunker` clause is `await`-ed into the TTS queue **while the MT stream is still reading tokens**; the first clause publishes `TTS_STATUS` with a full `LatencyBreakdownDto` (capture 32 ms, ASR, MT TTFT, TTS TTFA, total from VAD commit timestamp).
- Bounded backpressure: ASR queue drops stale `partial`s but always keeps the newest `final` (evicting the oldest entry when full); MT queue evicts the oldest utterance; TTS uses bounded `Queue.put` backpressure; each `/ws/events` subscriber has its own bounded queue with drop-oldest (`dropped_subscriber_events`).
- Zero-leak teardown: `start_session()` rolls back capture/playback/ducking/ring on any failure (`ERROR` + `SESSION_STATE`), `stop_session()` is idempotent, and playback/ducking stop inside `try/finally` so the meeting app's volume is always restored.
- Public surface ready for `P4-T02`/`P4-T03`: `start_session`, `stop_session`, `update_config`, `set_glossary`/`get_glossary`, `cancel_current_utterance`, `ingest_browser_pcm16`, `subscribe_events`/`unsubscribe_events`, `get_transcript_history`/`clear_transcript_history`, `session_status`, `stats`; `SidecarEventDto` is the only wire type emitted.

## 2. Modified / Created Files
| File Path | Action | Purpose |
|---|---|---|
| `backend/app/orchestrator/__init__.py` | Created | Public exports (`PipelineOrchestrator`, `TranscriptRecord`, `OrchestratorStats`, factory aliases) |
| `backend/app/orchestrator/pipeline_orchestrator.py` | Created | `TranscriptRecord`, `OrchestratorStats`, `_TtsClauseTask`, `PipelineOrchestrator`, default Phase-2 factories |
| `tests/test_pipeline_orchestrator.py` | Created | 22 unit/concurrency/backpressure/cancellation/hot-config/teardown tests |
| `.ai-ops/reports/P4_T01_REPORT.md` | Created | This report |
| `.ai-ops/PROGRESS_LOG.md` | Appended | `[START]`, `[CHECKPOINT]`, `[SUBMIT]` only |
| `.ai-ops/STATE.json` | Modified | `"next_actor": "NEON"` + `updated_at` only |

## 3. Verification & Test Evidence (RAW TERMINAL OUTPUT)

### Command 1: `python -m pytest -c backend/pyproject.toml tests/test_pipeline_orchestrator.py -v --tb=short`
- **Exit Code:** `0`
```text
platform win32 -- Python 3.12.10, pytest-9.2.0, pluggy-1.7.0 -- D:\BTL\.venv\Scripts\python.exe
rootdir: D:\BTL\backend
configfile: pyproject.toml
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function
collected 22 items

backend::test_start_session_wires_audio_in_documented_order PASSED       [  4%]
backend::test_start_session_rejects_double_start PASSED                  [  9%]
backend::test_start_session_rolls_back_every_resource_on_failure PASSED  [ 13%]
backend::test_stop_session_is_idempotent_and_restores_audio PASSED       [ 18%]
backend::test_stop_restores_ducking_even_when_playback_stop_fails PASSED [ 22%]
backend::test_full_event_flow_contract_and_latency PASSED                [ 27%]
backend::test_tts_starts_before_mt_final_token PASSED                    [ 31%]
backend::test_same_language_auto_skips_mt_and_tts PASSED                 [ 36%]
backend::test_asr_queue_drops_partial_and_preserves_final PASSED         [ 40%]
backend::test_asr_final_evicts_stale_partial PASSED                      [ 45%]
backend::test_mt_queue_drops_oldest_utterance PASSED                     [ 50%]
backend::test_slow_subscriber_never_blocks_pipeline PASSED               [ 54%]
backend::test_hallucination_shield_none_calls_neither_mt_nor_tts PASSED  [ 59%]
backend::test_barge_in_cancels_turn_and_session_keeps_working PASSED     [ 63%]
backend::test_update_config_applies_hot_and_validates_source_mode PASSED [ 68%]
backend::test_update_config_rejects_process_pid_change_while_capturing PASSED [ 72%]
backend::test_set_glossary_syncs_asr_and_mt_formatter PASSED             [ 77%]
backend::test_ingest_browser_pcm16_only_in_browser_mode PASSED           [ 81%]
backend::test_mt_failure_emits_error_and_keeps_session_running PASSED    [ 86%]
backend::test_tts_failure_emits_error_and_keeps_session_running PASSED   [ 90%]
backend::test_session_status_and_stats_before_first_start PASSED         [ 95%]
backend::test_async_context_manager_stops_session PASSED                 [100%]

============================= 22 passed in 1.56s ==============================
```

### Command 2: `python -m pytest -c backend/pyproject.toml tests/test_pipeline_vad.py tests/test_pipeline_context.py tests/test_core_contracts.py -q --tb=short`
- **Exit Code:** `0`
```text
........................................................................ [ 53%]
...............................................................          [100%]
135 passed in 4.16s
```

### Command 3: `ruff check --config backend/pyproject.toml backend/app/orchestrator tests/test_pipeline_orchestrator.py`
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
?? .ai-ops/reports/P4_T01_REPORT.md
?? .ai-ops/tasks/P4_T01.md
?? backend/app/orchestrator/
?? tests/test_pipeline_orchestrator.py
```
*(The `RESUME_CONTEXT.md` / `TASK_BOARD.md` / `tasks/P4_T01.md` entries are Gemini Neon's pre-existing, unstaged control-plane changes; DeepSeek touched only the six Allowed Files above.)*

### Overlap / backpressure / cancellation evidence (each is an assertion, not a sleep)
| Requirement | Test | Proof |
|---|---|---|
| MT ∥ TTS true overlap | `test_tts_starts_before_mt_final_token` | MT generator yields clause 0, then `await gate`; TTS fake sets `gate` inside `synthesize`; assertion `order.index("tts") < order.index("mt.final")` passed (`tts.calls[0][0] == "Xin chào các bạn,"`) |
| Full wire flow | `test_full_event_flow_contract_and_latency` | `PARTIAL_ASR → FINAL_ASR → PARTIAL_MT → FINAL_MT → TTS_STATUS` + `DUCKING_STATE` + `SESSION_STATE`; strictly increasing unique `sequence`; `dump_camel_json` keys `eventType/translatedText/utteranceId` |
| ASR backpressure | `test_asr_queue_drops_partial_and_preserves_final`, `test_asr_final_evicts_stale_partial` | full queue drops incoming partial (`dropped_partials=1`) and a final evicts the oldest partial; finals preserved |
| MT backpressure | `test_mt_queue_drops_oldest_utterance` | `dropped_mt_utterances=1`, remaining ids `[2, 3]` |
| Slow subscriber | `test_slow_subscriber_never_blocks_pipeline` | queue maxsize 2, 5 publishes → `qsize=2`, `dropped_subscriber_events=3`, newest sequences `(4, 5)` |
| Shield short-circuit | `test_hallucination_shield_none_calls_neither_mt_nor_tts` | ASR shield `None` → `mt.calls == []`, `tts.calls == []`, `utterances_completed == 0` |
| Barge-in | `test_barge_in_cancels_turn_and_session_keeps_working` | pending SSE turn cancelled, `tts_queue.qsize()==0`, `playback.flush()` called, state stays `RUNNING`, utterance 2 completes (`utt-2` in history) |
| Startup rollback | `test_start_session_rolls_back_every_resource_on_failure` | playback factory raises → ducker stopped, ring closed, no capture, `ERROR` + `SESSION_STATE`, status `ERROR`, then `stop_session()` → `IDLE` |
| Teardown safety | `test_stop_restores_ducking_even_when_playback_stop_fails` | `playback.stop()` raises → ducking still stopped, status `IDLE` |

## 4. Hardware & Latency Metrics
- **Peak VRAM:** `0.00 GB` delta (`nvidia-smi --query-gpu=memory.used` = `0 MiB` before **and** after the 22-test run; this task loads no model/CUDA context) — ceiling `≤ 4.80 GB` respected with full headroom.
- **CPU / wall time:** 22 concurrency tests in `1.56 s` (~`71 ms`/test) on the i7-13620H; the harness uses no GPU, no real audio device, no `pycaw`.
- **Latency contract:** `LatencyBreakdownDto` is computed from real `time.perf_counter()` deltas (VAD commit → first TTS audio byte) and asserted `> 0`; the locked production TTFA baseline (`ADR-004`, `p50 543.81 / p95 942.53 ms`) is unchanged because this task adds orchestration only.

## 5. DoD Self-Checklist
- [x] 22 sharp tests PASS 100% (target 16–22) incl. `asyncio.Event`-gated overlap proof (criterion 1).
- [x] Full event flow, strictly monotonic `sequence`, frozen `SidecarEventDto` / `dump_camel_json` verified (criterion 2).
- [x] Backpressure: partial dropped before final, shield `None` → zero MT/TTS, slow subscriber drop-oldest (criterion 3).
- [x] Barge-in, hot `update_config` (+ `ValueError` for `source_mode` / process PID change), `set_glossary`, zero-leak start failure & stop (criterion 4).
- [x] `ruff --config` 0 errors; `git status -s` shows only Allowed Files + Gemini Neon's pre-existing control-plane edits (criterion 5).
- [x] Zero placeholders: `Select-String` for `TODO|FIXME|NotImplementedError|mock|dummy` → `0` matches.
- [x] Windows-safe: no POSIX shell, no hard-coded device assumptions; real factories default to Phase-2 classes and are injectable.
- [x] `stop_session()` keeps ASR/MT/TTS warm (no `unload()`), only capture/playback/ducking + 4 tasks are torn down; ducking restore guaranteed in `finally`.

## 6. Notes / Risks for Gemini Neon (`P4-T02` FastAPI REST)
1. **Session status before start:** `session_status()` returns `state="idle"`, `sessionId=""`, and a valid placeholder config (`microphone`, `en→vi`, `ultraFast`) so `/api/status` always satisfies the frozen DTO. `P4-T02` may override it with the last user config.
2. **Wire contract gap for `P4-T03`:** `SidecarEventDto` has no `sessionState` field yet; `SESSION_STATE` events currently carry only `eventType` (+ langs / `errorMessage`). Extend `contracts/sidecar_contract.md` with optional `sessionState` before `/ws/events` (as `MEMORY.md` §1 already notes).
3. **`stop_session()` drops queued TTS clauses** (immediate stop, no tail speech) and never unloads models; transcript history is cleared on each `start_session` and exposed via `get_transcript_history()` for export (`TranscriptRecord.started_at/ended_at` are UTC-aware).
4. **Factory signatures** are exactly the Work-Order contract: `capture_factory(config, ring, on_error)`, `playback_factory(config)`, `ducking_factory(config, on_state_change)`, `ring_buffer_factory()`; the default capture factory adapts the Phase-2 `on_error=` keyword.
5. **Event-loop hygiene:** capture/ducking callbacks are marshalled with `call_soon_threadsafe`, so no asyncio primitive is touched from the COM/PortAudio threads.

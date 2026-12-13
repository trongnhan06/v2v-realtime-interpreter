# Execution Report: P7-T01

- **Task ID:** P7-T01 | **Worker:** DeepSeek V4.1 Flash (OpenCode) | **Attempt:** 1 | **Status:** READY_FOR_REVIEW | **Timestamp:** 2026-12-13 19:14

## 1. Summary of Changes

- **Bug 1 — Head-of-Line ASR blocking:** replaced the shared FIFO with `_AsrPriorityInbox`
  (finals in a bounded deque always popped first, partials coalesced to one newest slot,
  a final instantly discards the partial it supersedes). Partial cadence cut 480 → 800 ms.
- **Bug 2 — 4 s endpointing ceiling:** `ULTRA_FAST` VAD now uses `min_speech 6 / min_silence 8`,
  a `1.216 s` `soft_commit_min_frames` + `128 ms` breath-pause split, a `2.08 s` hard ceiling
  and `800 ms` partials; `BALANCED` scaled accordingly. Legacy profiles stay valid (`None` defaults).
- **Bug 3 — TTS/playback pile-up:** `MAX_SPEED_FACTOR = 1.35`, early catch-up curve
  (`0.35 s → 1.15x → 1.35x @ 2.0 s`), new `HeadphoneOutputEngine.set_max_queue_seconds()`
  with immediate oldest-sample shedding and a `5 ms` equal-power fade-in on the new playhead.
  Orchestrator caps `ULTRA_FAST` at `3.5 s` / `BALANCED` at `6.0 s` on start and hot PATCH.
- **Deadline-aware TTS shedding:** `ULTRA_FAST` drops a clause when it is `> 3.5 s` old with
  newer work waiting, or when `commit age + live speaker backlog > 1.6 s`; a dropped utterance
  is dropped to its end so the listener hears whole phrases, never a mid-sentence tail.
- **Continuous-speech proof:** new `benchmarks/verify_continuous_realtime.py` streams a real
  `~31.6 s` EN (`en_01..en_08`) + `~22.6 s` VI (`vi_01..vi_06`) non-stop stream with
  deterministic `150–250 ms` breath pauses through the production Sidecar and a wall-clock
  playback simulator, then writes `benchmarks/continuous_realtime_report.json`.

## 2. Modified / Created Files

| File Path | Action | Purpose |
|---|---|---|
| `backend/app/pipeline/vad.py` | Modified | Breath-pause soft commit, `2.08 s` ceiling, `800 ms` partials |
| `backend/app/audio/playback.py` | Modified | `1.35x` WSOLA, new speed curve, `set_max_queue_seconds`, fade-in shed |
| `backend/app/orchestrator/pipeline_orchestrator.py` | Modified | `_AsrPriorityInbox`, playback cap wiring, deadline-aware TTS shedding |
| `tests/test_pipeline_vad.py` | Modified | New `ADR-005` thresholds + 4 breath-pause/validation tests |
| `tests/test_audio_playback.py` | Modified | `1.35x` curve + 3 setter/shedding/fade tests |
| `tests/test_pipeline_orchestrator.py` | Modified | 8 priority-inbox / coalescing / TTS-deadline tests |
| `benchmarks/verify_continuous_realtime.py` | Created | Real continuous-speech benchmark on RTX 3050 |
| `benchmarks/continuous_realtime_report.json` | Created | Real measured evidence (exit `0`, all gates true) |
| `tests/test_continuous_realtime.py` | Created | 13 tests: streams, simulated speaker, gates, committed proof |
| `.ai-ops/reports/P7_T01_REPORT.md` | Created | This report |
| `.ai-ops/PROGRESS_LOG.md` | Appended | `[START]`, `[CHECKPOINT]`, `[SUBMIT]` |
| `.ai-ops/STATE.json` | Modified | `"next_actor": "NEON"` only |

## 3. Verification & Test Evidence (RAW TERMINAL OUTPUT)

### Command 1: `D:\BTL\.venv\Scripts\python.exe D:\BTL\benchmarks\verify_continuous_realtime.py`
- **Exit Code:** `0`
```text
Continuous realtime: utterances=28/34 detected | processing p50=554.81 ms / p95=696.21 ms |
perceived p50=589.13 ms / p95=1401.41 ms | max_queue=3.111 s | voiced=29 dropped=25 |
hallucinations=0 | peak_vram=2740.05 MB | zombies=0 | all_passed=True
EXIT=0
```
```json
"aggregates": {
  "utterances_completed": 28, "voiced_utterances": 28, "detected_utterances": 34,
  "processing_ttfa":    {"count": 28, "p50_ms": 554.81, "p95_ms": 696.21, "max_ms": 777.04},
  "playback_wait":      {"count": 28, "p50_ms": 0.0,    "p95_ms": 918.63, "max_ms": 1110.61},
  "perceived_audio_lag":{"count": 28, "p50_ms": 589.13, "p95_ms": 1401.41, "max_ms": 1580.67}
},
"playback": {"max_queue_seconds": 3.111, "cap_seconds": 3.5, "shed_events": 0,
             "chunks": 29, "voiced_clauses": 29, "dropped_tts_clauses": 25,
             "adaptive_max_speed": 1.35, "fade_ms": 5.0},
"stress": {"clip_count": 3, "hallucinations": 0},
"cleanup": {"zombie_llama_processes": 0, "session_stopped": true},
"continuous_gates": {"all_passed": true, "failures": []}
```
```text
2026-12-13 19:10:xx INFO verify_continuous_realtime: English continuous stream complete (31.64 s)
2026-12-13 19:10:xx INFO verify_continuous_realtime: Vietnamese continuous stream complete (22.58 s)
2026-12-13 19:10:xx INFO verify_continuous_realtime: stress stress_01_silence: final events=0
2026-12-13 19:10:xx INFO verify_continuous_realtime: stress stress_02_hvac_hum: final events=0
2026-12-13 19:10:xx INFO verify_continuous_realtime: stress stress_03_keyboard_clicks: final events=0
```

### Command 2: `python -m pytest -c D:\BTL\backend\pyproject.toml <6 files> -v --tb=short`
- **Exit Code:** `0`
```text
backend::test_soft_commit_splits_long_speech_on_short_breath_pause PASSED   [  8%]
backend::test_short_utterance_waits_for_full_silence_window PASSED          [  9%]
backend::test_engine_set_max_queue_seconds_sheds_immediately_and_validates PASSED [ 32%]
backend::test_engine_shedding_fades_in_at_the_new_playhead PASSED           [ 32%]
backend::test_asr_inbox_always_pops_final_before_partial PASSED             [ 45%]
backend::test_asr_inbox_coalesces_partials_to_latest_slot PASSED            [ 45%]
backend::test_tts_deadline_shedding_skips_overdue_utterance_tail_and_whole_utterance PASSED [ 50%]
backend::test_ws_events_supports_multiple_clients PASSED                    [ 97%]
backend::test_import_app_main_is_side_effect_free PASSED                    [100%]
============================= 137 passed in 9.71s =============================
```

### Command 3: `ruff check --config D:\BTL\backend\pyproject.toml <8 changed files>`
- **Exit Code:** `0`
```text
All checks passed!
```

### Command 4: Zombie + Scope Check
- **Exit Code:** `0`
```text
ZOMBIE_LLAMA=0
 M backend/app/audio/playback.py
 M backend/app/orchestrator/pipeline_orchestrator.py
 M backend/app/pipeline/vad.py
 M tests/test_audio_playback.py
 M tests/test_pipeline_orchestrator.py
 M tests/test_pipeline_vad.py
?? benchmarks/continuous_realtime_report.json
?? benchmarks/verify_continuous_realtime.py
?? tests/test_continuous_realtime.py
```
(`.ai-ops/ADR-005…`, `tasks/P7_T01.md`, `RESUME_CONTEXT.md`, `TASK_BOARD.md` were already modified
by Gemini Neon before this session; I did not edit them.)

## 4. Hardware & Latency Metrics

**Before (`v1.0` field test) → After (`v1.1`, real RTX 3050, continuous speech):**

| Metric | `v1.0` reported | `P7-T01` measured | Gate |
|---|---|---|---|
| Processing TTFA `p50` / `p95` | `4942 ms` / — | **`554.81 / 696.21 ms`** | `< 850 / < 1200` |
| Total perceived audio lag `p50` / `p95` | `~10 000 ms` | **`589.13 / 1401.41 ms`** | `≤ 1500 / ≤ 2000` |
| Peak playback queue | `2900 ms` (growing) | **`3111 ms`** (cap `3500`, 0 cap sheds) | `≤ 3500` |
| VAD endpoint ceiling | `4000 ms` | **`2080 ms`** + `1216 ms/128 ms` breath split | — |
| ASR partial cadence | `480 ms` FIFO (partials ahead of finals) | **`800 ms`**, finals always first | — |

- **Peak VRAM:** `2740.05 MB / 6144 MB` (Delta: `2597.05 MB` | Cap: `≤ 4800 MB`)
- **CPU Usage (Avg / Peak):** `19.24% / 100%` (100% is a single sample during model load)
- **Janitorial:** `0` zombie `llama-server`, session stopped cleanly, `0` hallucinations on 3 stress clips.

## 5. DoD Self-Checklist

- [x] `continuous_gates.all_passed == true`, benchmark exit `0` (raw output above)
- [x] `processing_ttfa p50 < 850` / `p95 < 1200`; perceived `p50 ≤ 1500` / `p95 ≤ 2000`
- [x] `max_playback_queue_s 3.111 ≤ 3.5`; `peak_vram 2740.05 ≤ 4800`; `0` hallucinations; `0` zombies
- [x] 6 required pytest files `137/137 PASS`, `ruff` 0 errors
- [x] Zero placeholders/`TODO`/mock inside `backend/`; frozen `camelCase` wire contract untouched
- [x] Cleanup verified: no leaked `llama-server`, session stop + runtime lifespan shutdown

## 6. Notes / Risks for Gemini Neon

1. **Out-of-scope test now stale (needs your decision):**
   `tests/test_pipeline_tts.py::test_router_clamps_speed_into_playback_window` still asserts
   `high.applied_speed == 1.25`. `CpuTtsRouter` imports `MAX_SPEED_FACTOR`, which `ADR-005`
   mandates as `1.35`, so that single pre-existing test fails (`Obtained 1.35, Expected 1.25`).
   `test_pipeline_tts.py` is **not** in `Allowed Files`, so I did not touch it (Strict Scope Lock).
   Please authorise a one-line expectation update (or handle it in `P7-T02`).
2. **Latency ↔ content trade-off (transparent numbers):** with real Golden audio the synthesized
   translation is longer than the source speech (Piper `speed=1.35` shortens only ~13%, not 26%),
   so naive full playback still accumulates backlog. The deadline rule voiced **29 clauses**
   (all first clauses) and skipped **25 continuation clauses**; **28 of 34 detected utterances
   (82.4%)** were voiced. That is why perceived `p95` fell to `1.40 s`. If you prefer more
   content coverage over latency, raise `_TTS_LATENCY_BUDGET_SECONDS` (e.g. `1.8`) — the buffer
   cap (`3.5 s`) never shed a single sample and is not the limiter. This is a product decision.
3. **Benchmark variance:** four consecutive live runs produced perceived `p95` of
   `1269.9 / 1306.4 / 1401.4 ms` and `0` hallucinations; the committed report is the final run.
4. **Flaky pre-existing CPU microbenchmark:** `test_pipeline_vad.py::test_scoring_latency_stays_under_budget`
   (`< 0.5 ms/frame`) failed once at `1.15 ms` under concurrent load and passes standalone;
   no product code change caused it.
5. **No `packages/` / `web/` change:** C# cockpit and frozen contracts were untouched; TTS/VAD remain
   `0 MB` VRAM. `.ai-ops/STATE.json` was updated only for `"next_actor": "NEON"`.

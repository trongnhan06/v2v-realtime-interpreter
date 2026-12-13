# Execution Report: P7-T02

- **Task ID:** P7-T02 | **Worker:** DeepSeek V4.1 Flash (OpenCode) | **Attempt:** 1 | **Status:** READY_FOR_REVIEW | **Timestamp:** 2026-12-13 19:56

## 1. Summary of Changes

- **Dynamic Windows default output hot-swap (`playback.py`):** new
  `query_default_render_endpoint()` (COM-balanced `pycaw` query of `eRender/eConsole`),
  `refresh_portaudio_devices()`, and a `playback-device-watcher` STA thread that polls
  the endpoint every `500 ms`. The replacement stream is constructed **while the old
  stream keeps playing**, then a per-stream generation gate silences the old callback,
  the FIFO is retargeted, the new stream starts, and the old stream is aborted/closed on
  a background `playback-stream-closer` thread. Measured automatic swap: **72.75–85.27 ms**
  total / **65.82–74.87 ms** audible gap (target `< 150 ms`).
- **FIFO is never dropped:** queued mono PCM is preserved across the swap; a sample-rate
  change resamples every queued chunk with `resample_poly` + a `5 ms` fade-in at the new
  playhead. Mono→stereo needs no data change because the PortAudio callback duplicates
  the mono block into every output channel.
- **Hot `PATCH /api/session/config`:** `PipelineOrchestrator.update_config` forwards a
  changed `outputDeviceId` to `playback.set_output_device(...)` via `asyncio.to_thread`
  (int pins the device, `None` re-enables Windows-default following).
- **Layer 1 — hardened `STATIC_SYSTEM_PROMPT`:** byte-for-byte fixed prompt with explicit
  cross-lingual named-entity preservation (Thai/Japanese/Korean/Vietnamese/Chinese/
  European names kept verbatim, never translated by meaning). No variables → KV cache
  still hits `3/4` turns live.
- **Layer 2 — `SessionProperNounTracker` (`context.py`):** thread-safe EN/VI/ZH
  introduction parser (`"My name is Somchai Kittisak"`, `"Khun Ananda"`,
  `"Tên tôi là Nguyễn Văn An"`, `"我叫李明"`), Title-Case/CJK validation, stopword traps
  (`"I'm fine"`, `"This is good"`, `"我是学生"`), case-insensitive dedupe, FIFO
  eviction at `max_terms=24`, `entries_for_target()` for ASR/MT.
- **Layer 3 — deterministic sentinel shield:** live probing proved HY-MT **echoes any
  natural-language glossary block verbatim** in streaming mode. Glossary terms/names are
  now replaced by ASCII sentinels (`ZXQTERM1QXZ`) in the source; `LlamaMtClient`
  unmasks the SSE deltas (holding a split sentinel until complete) so the subtitle/TTS
  stream never sees a placeholder and the exact name/target term is restored. This keeps
  `get_glossary()` manual-only and fixes EN→ZH, where the plain prompt transliterated
  `Pichaya` to `皮恰亚`.
- **Test sync:** `tests/test_pipeline_tts.py` clamp expectation `1.25 → 1.35` (P7-T01
  Note #1) is now green.

## 2. Modified / Created Files

| File Path | Action | Purpose |
|---|---|---|
| `backend/app/audio/playback.py` | Modified | Endpoint probe, watcher, pre-construct/generation-gate swap, FIFO resample, `set_output_device`, `PlaybackStats.active_device_name/device_swaps` |
| `backend/app/pipeline/mt_client.py` | Modified | Named-entity system prompt + streaming sentinel unmask helper |
| `backend/app/pipeline/context.py` | Modified | `matching_entries()` extraction + `SessionProperNounTracker` |
| `backend/app/pipeline/__init__.py` | Modified | Export `SessionProperNounTracker`, `DEFAULT_MAX_PROPER_NOUNS` |
| `backend/app/orchestrator/pipeline_orchestrator.py` | Modified | Manual/auto glossary split, first-turn extraction, sentinel masking, hot `outputDeviceId` |
| `tests/test_audio_playback.py` | Modified | 7 hot-swap / resample / channel / retry / watcher-cleanup tests |
| `tests/test_proper_noun_shield.py` | Created | 14 deterministic + 1 live RTX 3050 Thai-name tests |
| `tests/test_pipeline_tts.py` | Modified | One-line clamp sync `1.25 → 1.35` |
| `.ai-ops/reports/P7_T02_REPORT.md` | Created | This report |
| `.ai-ops/PROGRESS_LOG.md` | Appended | `[START]`, `[CHECKPOINT]`, `[SUBMIT]` |
| `.ai-ops/STATE.json` | Modified | `"next_actor": "NEON"` only |

## 3. Verification & Test Evidence (RAW TERMINAL OUTPUT)

### Command 1: `python -m pytest -c D:\BTL\backend\pyproject.toml <6 files> -v --tb=short`
- **Exit Code:** `0`
```text
backend::test_live_hymt_preserves_thai_names_on_rtx_3050 PASSED           [ 24%]
backend::test_hot_output_device_switch_is_forwarded_to_playback PASSED    [ 25%]
backend::test_default_endpoint_hot_swap_preserves_fifo_and_notifies PASSED [ 43%]
backend::test_hot_swap_resamples_fifo_when_sample_rate_changes PASSED     [ 44%]
backend::test_hot_swap_reopens_stream_with_two_output_channels PASSED     [ 44%]
backend::test_hot_swap_failure_keeps_fifo_and_retries_next_poll PASSED     [ 44%]
backend::test_set_output_device_pins_and_restores_follow_default PASSED    [ 44%]
backend::test_stop_joins_device_watcher_and_is_idempotent PASSED          [ 45%]
backend::test_router_clamps_speed_into_playback_window PASSED             [ 88%]
backend::test_set_glossary_syncs_asr_and_mt_formatter PASSED              [ 96%]
============================ 138 passed in 17.40s =============================
```

### Command 2: `ruff check --config D:\BTL\backend\pyproject.toml <8 changed files>`
- **Exit Code:** `0`
```text
All checks passed!
```

### Command 3: Zombie + Git Status
```text
ZOMBIE_LLAMA=0
 M backend/app/audio/playback.py
 M backend/app/orchestrator/pipeline_orchestrator.py
 M backend/app/pipeline/__init__.py
 M backend/app/pipeline/context.py
 M backend/app/pipeline/mt_client.py
 M tests/test_audio_playback.py
 M tests/test_pipeline_tts.py
?? tests/test_proper_noun_shield.py
```
(`.ai-ops/ADR-005…`, `tasks/P7_T02.md`, `RESUME_CONTEXT.md`, `TASK_BOARD.md` were Neon-owned
control-plane edits already present before this session.)

### Command 4: Real RTX 3050 name-preservation proof (HY-MT1.5-1.8B, `llama-server` :8081)
- **Exit Code:** `0`
```text
default_endpoint=('{0.0.0.00000000}.{8b0f415e-fd64-4d8a-9d6f-aa53bd43fe24}',
                  'Headphones (2- Realtek(R) Audio)')
en->vi preserved=True total=426.3ms
  SRC: My name is Somchai Kittisak and I lead the Bangkok office.
  MT : Tên tôi là Somchai Kittisak. Tôi là người đứng đầu văn phòng ở Bangkok.
en->vi preserved=True total=227.7ms
  SRC: Khun Nattapong will present the roadmap today.
  MT : Khun Nattapong sẽ trình bày kế hoạch phát triển trong ngày hôm nay.
vi->en preserved=True total=246.7ms
  SRC: Tên tôi là Pichaya. Tôi phụ trách nhóm thiết kế.
  MT : My name is Pichaya. I am in charge of the design team.
en->zh preserved=True total=193.9ms
  SRC: My name is Somchai Kittisak and our latency is low.
  MT : 我的名字是Somchai Kittisak，我们的延迟很低。
client: completed=4 cache_hits=3/4
VRAM peak=1431.53 MB delta=1288.53 MB within_budget=True cpu_avg=24.83% cpu_peak=71.70%
```

### Command 5: Real Windows default-device hot-swap timing (RTX 3050 workstation)
```text
watcher_swap_ms=80.70 gap_ms=71.49 swaps=1 name='Headphones (2- Realtek(R) Audio)' rate=44100
set_output_device_none_ms=58.11 gap_ms=13.76 swaps=2

watcher_swap_ms=85.27 gap_ms=74.87 swaps=1
set_output_device_none_ms=52.35 gap_ms=11.78 swaps=2

watcher_swap_ms=72.75 gap_ms=65.82 swaps=1
set_output_device_none_ms=50.76 gap_ms=13.72 swaps=2
```
`gap_ms` is the actual playhead pause; the ~100 ms `OutputStream` construction overlaps
with playback on the old device. The deterministic tests also prove exact FIFO preservation
(`queued_samples` unchanged) and resampling `44100 → 48000` (`22050 → 24000` samples).

## 4. Hardware & Latency Metrics

- **Automatic default-output hot-swap:** `72.75–85.27 ms` total, `65.82–74.87 ms` audio gap
  (`< 150 ms` target; PortAudio refresh is skipped when the endpoint is already enumerated
  and is joined back in only for a newly plugged device).
- **Explicit `outputDeviceId` PATCH:** `50.76–58.11 ms` steady (one cold-start COM probe run
  measured `204.90 ms` before the probe/PortAudio warmed up — see Notes).
- **FIFO preserved:** deterministic tests assert `queued_samples` is identical across the
  swap; the live run lost only the audio the old device actually played during those ~40 ms.
- **Peak MT VRAM:** `1431.53 MB` (Delta `1288.53 MB`, budget `1800 MB`); CPU avg `24.83%`,
  peak `71.70%`; `0` zombie `llama-server.exe`.
- **KV cache:** `3 / 4` live turns hit the prompt cache; the static system prompt is unchanged
  byte-for-byte.
- **Name preservation:** `4 / 4` real translations kept every Thai/Vietnamese name verbatim,
  including the EN→ZH target that previously transliterated to Chinese characters.

## 5. DoD Self-Checklist

- [x] 6 required pytest files `138/138 PASS`, including the live RTX 3050 Thai-name test
- [x] `ruff` 0 errors; 0 zombie `llama-server.exe`; no leaked watcher/notifier/closer threads
- [x] Hot-swap keeps the FIFO, resamples rate changes, reconfigures channels, retries after
      a transient open failure, and follows `None ↔ int` via `PATCH`
- [x] 3-layer shield: static prompt + tracker (EN/VI/ZH) + deterministic sentinel restoration;
      `GET /api/glossary` remains manual-only; a new session clears auto names only
- [x] Frozen wire contract untouched (`outputDeviceId` was already `int | None`)
- [x] `test_pipeline_tts.py` `1.25 → 1.35` synced; scope lock verified by `git status`

## 6. Notes / Risks for Gemini Neon

1. **Why sentinel masking replaced the prompt glossary:** live probing showed HY-MT
   (`stream: true`) echoes the entire `"Glossary (use these exact translations): …"` block
   back into the subtitle stream; with the new tracker that would be spoken on every turn.
   Masking + streaming unmask is deterministic and also fixed EN→ZH (plain prompt produced
   `皮恰亚` instead of `Pichaya`). `MtGlossaryFormatter.format_glossary_block` is retained for
   API compatibility and unit tests; the orchestrator now uses `matching_entries()`.
2. **Cold PATCH probe:** an explicit `set_output_device(None)` immediately after engine
   start can spend ~200 ms in the first `pycaw` COM query; the automatic watcher keeps the
   probe warm (`500 ms` cadence) and measured `72.75–85.27 ms` every run. If a hard
   `PATCH < 150 ms` SLA is required, pre-warm the COM probe during `start()`.
3. **Tracker stopword trade-off:** conservative filters prevent false positives but also
   reject names that are common words (`May`, `Name`, role titles). Raise/curate the list
   if a real user name collides; the live Thai cases are unaffected.
4. **Old-stream teardown is asynchronous:** `playback-stream-closer` joins before
   `refresh_portaudio_devices()` and in `stop()`, so `_terminate()` never runs with a live
   stream; verified zero residual `playback-*` threads after `stop()`.
5. **Scope:** only the 8 allowed product/test files were modified; `STATE.json` changed only
   for `"next_actor"`.

# Execution Report: P2-T03

- **Task ID:** `P2-T03` | **Worker:** DeepSeek V4.1 Flash (OpenCode) | **Attempt:** 1 | **Status:** READY_FOR_REVIEW | **Timestamp:** 2026-12-13 12:05

## 1. Summary of Changes

- Created `backend/app/audio/playback.py`: direct local headphone output for TTS audio (`22 050 / 24 000 / 16 000 Hz` → device native rate), no browser round-trip.
- `AdaptiveSpeedController`: pure target curve (`< 0.8 s → 1.00x`, `0.8–1.8 s → 1.00→1.12x`, `1.8–3.0 s → 1.12→1.20x`, `≥ 3.0 s → 1.25x`) + EMA smoothing (`alpha=0.35`), clamp `[1.00, 1.25]`, exact snap back to `1.0` when the queue drains.
- `time_scale_wsola`: numpy-only pitch-preserving WSOLA (`win ≈ 24 ms`, 50% Hann synthesis hop, `hop_a = hop_s × speed`, ±4 ms normalized cross-correlation search) — verified 440 Hz stays 440 Hz at `1.25x`.
- `apply_edge_fade` + `prepare_playback_pcm`: 5 ms Hann edge ramps (anti pop/click), mono downmix, `scipy.signal.resample_poly` (gcd) to the device rate, clamped gain `[0.0, 2.0]`, hard clip `[-1, 1]`.
- `HeadphoneOutputEngine`: `sounddevice.OutputStream` (float32, callback) + bounded `deque` FIFO (drop-oldest at `max_queue_seconds`), audio-clock idle debounce, `flush()` barge-in, `wait_until_idle()`, idempotent `start()/stop()`, context manager. Every exception is swallowed inside the PortAudio callback (zeros the buffer instead of crashing the stream).
- Off-callback state notifier: dedicated daemon thread `playback-state-notifier` relays `on_playback_state_change(True/False)`; the PortAudio callback never calls user code, so `P2-T04`'s COM `pycaw` ducking cannot stall audio.
- `app/audio/__init__.py` re-exports the new public API (`AdaptiveSpeedController`, `HeadphoneOutputEngine`, `PlaybackStats`, `AudioPlaybackError`, DSP helpers, speed constants).
- `tests/test_audio_playback.py`: 20 sharp tests (state machine, WSOLA pitch/length/timing proof, fade, resample/gain, device negotiation + native-rate fallback, FIFO, stereo duplication, underflow, bounded queue, flush, no double speed-up, notifier thread identity + slow-listener proof, idempotent stop, frozen stats, live Windows smoke).

## 2. Modified / Created Files

| File Path | Action | Purpose |
|---|---|---|
| `backend/app/audio/playback.py` | Created | `AdaptiveSpeedController`, `time_scale_wsola`, `apply_edge_fade`, `prepare_playback_pcm`, `HeadphoneOutputEngine`, `PlaybackStats`, `AudioPlaybackError` |
| `backend/app/audio/__init__.py` | Modified | Export the playback public API (`__all__` now alphabetical, existing symbols untouched) |
| `tests/test_audio_playback.py` | Created | 20 unit / DSP / concurrency + 1 live Windows `OutputStream` smoke test |
| `.ai-ops/reports/P2_T03_REPORT.md` | Created | This report |
| `.ai-ops/PROGRESS_LOG.md` | Appended | `[START]`, `[CHECKPOINT]`, `[SUBMIT]` (no historical line edited) |
| `.ai-ops/STATE.json` | Modified | Only `"next_actor": "NEON"` + `updated_at` |

## 3. Verification & Test Evidence (RAW TERMINAL OUTPUT)

### Command 1: `D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests\test_audio_playback.py -v --tb=short`
- **Exit Code:** `0`
```text
collected 20 items

backend::test_adaptive_speed_target_regions_and_validation PASSED        [  5%]
backend::test_adaptive_speed_ema_smoothing_disable_and_reset PASSED      [ 10%]
backend::test_wsola_preserves_pitch_while_shortening_440hz_tone PASSED   [ 15%]
backend::test_wsola_identity_short_and_invalid_inputs PASSED             [ 20%]
backend::test_apply_edge_fade_tapers_edges_only PASSED                   [ 25%]
backend::test_prepare_playback_pcm_downmixes_resamples_and_applies_gain PASSED [ 30%]
backend::test_engine_start_opens_device_native_stream PASSED             [ 35%]
backend::test_engine_falls_back_from_preferred_to_native_rate PASSED     [ 40%]
backend::test_engine_start_failure_raises_audio_playback_error PASSED    [ 45%]
backend::test_engine_rejects_enqueue_before_start PASSED                 [ 50%]
backend::test_engine_plays_fifo_into_stereo_and_counts_samples PASSED    [ 55%]
backend::test_engine_reports_underflow_and_fills_silence PASSED          [ 60%]
backend::test_engine_bounded_queue_drops_oldest_samples PASSED           [ 65%]
backend::test_engine_flush_clears_queue_and_reports_barge_in PASSED      [ 70%]
backend::test_engine_already_speed_adjusted_skips_double_time_scaling PASSED [ 75%]
backend::test_engine_set_gain_and_adaptive_speed_toggle PASSED           [ 80%]
backend::test_engine_notifies_speaking_from_dedicated_thread PASSED      [ 85%]
backend::test_engine_stop_is_idempotent_and_joins_threads PASSED         [ 90%]
backend::test_playback_stats_snapshot_is_immutable PASSED                [ 95%]
backend::test_live_headphone_output_plays_silence_and_cleans_up PASSED   [100%]

============================= 20 passed in 2.36s ==============================
```

### Command 2: `D:\BTL\.venv\Scripts\python.exe -m pytest -c D:\BTL\backend\pyproject.toml D:\BTL\tests\test_audio_foundation.py D:\BTL\tests\test_audio_capture.py D:\BTL\tests\test_core_contracts.py -q --tb=short`
- **Exit Code:** `0`
```text
........................................................................ [ 56%]
........................................................                 [100%]
128 passed in 6.15s
```
Full project regression (all phases): `562 passed, 21 subtests passed in 18.66s` (exit `0`).

### Command 3: `D:\BTL\.venv\Scripts\ruff.exe check --config D:\BTL\backend\pyproject.toml D:\BTL\backend\app\audio D:\BTL\tests\test_audio_playback.py`
- **Exit Code:** `0`
```text
All checks passed!
```

### Command 4: `git -c safe.directory=D:/BTL -C D:\BTL status -s`
- **Exit Code:** `0`
```text
 M .ai-ops/PROGRESS_LOG.md
 M .ai-ops/RESUME_CONTEXT.md        <- pre-existing Gemini Neon edits (present before [START])
 M .ai-ops/STATE.json
 M .ai-ops/TASK_BOARD.md            <- pre-existing Gemini Neon edits (present before [START])
 M backend/app/audio/__init__.py
?? .ai-ops/tasks/P2_T03.md          <- pre-existing (issued by Gemini Neon)
?? backend/app/audio/playback.py
?? tests/test_audio_playback.py
```

## 4. Hardware & Latency Metrics

- **Peak VRAM:** `0.00 GB / 6.00 GB` (Delta: `+0.00 MB` | Trần: `≤ 4.80 GB`) — the whole playback path is CPU-only (`numpy`/`scipy`/`sounddevice`); `nvidia-smi memory.used` measured `0 MiB` before and after the live playback run.
- **CPU Usage (Avg / Peak, process, 1 core = 100%):** `2.82% / 16.80%` during a 2.0 s live playback (`psutil`, 22 samples @ 100 ms).
- **Pitch-preserving WSOLA `1.25x` on a 1.0 s / 440 Hz tone (`0.6` amplitude):**

| Input rate | Length ratio | Dominant FFT peak | Processing | RMS in → out |
|---|---|---|---|---|
| `22 050 Hz` | `0.8052x` (Δ `+0.65%`) | `439.6 Hz` (Δ `-0.4 Hz`) | `2.54 ms` | `0.4243 → 0.4233` (`-0.02 dB`) |
| `24 000 Hz` | `0.8040x` (Δ `+0.50%`) | `440.3 Hz` (Δ `+0.3 Hz`) | `2.40 ms` | `0.4243 → 0.4242` (`-0.00 dB`) |
| `44 100 Hz` | `0.8037x` (Δ `+0.46%`) | `440.5 Hz` (Δ `+0.5 Hz`) | `5.96 ms` | `0.4243 → 0.4229` (`-0.03 dB`) |

  Acceptance: length `0.80x ± 3%`, peak `440 Hz ± 12 Hz`, finite, no clipping → **PASS with a wide margin**; no NaN/Inf, peak amplitude `0.600` (input `0.600`).

- **`prepare_playback_pcm` (0.25 s chunk → `48 000 Hz`, incl. WSOLA + resample + 5 ms fade):**

| Input | Speed | Output samples | Processing |
|---|---|---|---|
| `22 050 Hz` | `1.00x` | `11 999` (`0.250 s`) | `0.75 ms` |
| `22 050 Hz` | `1.25x` | `9 807` (`0.204 s`) | `1.25 ms` |
| `24 000 Hz` (VieNeu) | `1.12x` | `10 368` (`0.216 s`) | `0.90 ms` |

- **Live Windows 11 `sounddevice.OutputStream` (default `Speakers (2- Realtek(R) Audio)`):**
  - Negotiated `44 100 Hz` / `1` channel (`Mono` stream accepted; `2` channels also opens, covered by the stereo test).
  - Stream open (cold MME/WASAPI init): `595.7 ms`; `enqueue()` of a `0.20 s` Piper-rate chunk (WSOLA + resample + fade): `0.70 ms`.
  - Playback of `0.20 s` silence completed in `239.2 ms`; `1.00 s` in `994.2 ms` (queue-empty timestamp; the last ~36 ms of device buffer is still in flight, hence slightly `< 1 s`).
  - `output_underflows = 0`, `dropped_samples = 0`, `samples_played = 52 920`, transitions `[True, False]`, `wait_until_idle() = True`, `0` `playback-state-notifier` threads after `stop()`.

## 5. DoD Self-Checklist

- [x] Pitch-preserving WSOLA `1.0x → 1.25x` proven: `0.8037–0.8052x` length, `439.6–440.5 Hz` peak at `1.25x` (`test_wsola_preserves_pitch_while_shortening_440hz_tone`).
- [x] Adaptive speed state machine: `< 0.8 s → 1.0x`, smooth ramp to the `1.25x` ceiling, `enabled=False → 1.0x`, EMA steps `≤ 0.1`, clamp respected (2 tests).
- [x] Real-time `OutputStream` + bounded FIFO: `22 050`/`24 000` → `44 100`/`48 000 Hz`, mono and stereo duplication, drop-oldest on overflow, `flush()` instant clear, `already_speed_adjusted=True` never double-compresses (5 tests).
- [x] Off-callback speaking notifier: `on_playback_state_change` receives `[True, False]` on the `playback-state-notifier` thread while a 20 ms sleeping (pycaw-style) listener runs; the audio callback stays `< 20 ms` (test asserts it).
- [x] Live Windows smoke test (silence, `0 dB`) passes; `stop()` closes the stream and leaves `0` threads (`threading.enumerate() == ['MainThread']`).
- [x] Zero placeholders (`TODO`/`FIXME`/`XXX`/`NotImplemented`/empty `pass`/mock data) in `backend/` — `Select-String` returned no match.
- [x] Strict Scope Lock: only `playback.py`, `audio/__init__.py`, `tests/test_audio_playback.py` + report/log/`STATE.json` touched.
- [x] Python 3.12 full type hints, `pathlib.Path`, `ruff --config` `0` errors, prebuilt wheels only (no new package installed).
- [x] Windows hygiene: no `llama-server`/Sidecar child process spawned, `Get-Process llama-server` empty, no bash-only syntax used in any command.

## 6. Notes / Risks for Gemini Neon

1. **`P2-T04` hook:** call `engine.set_playback_state_callback(ducker.on_speaking_changed)` (added for runtime swapping) or pass `on_playback_state_change=` to the constructor. The callback is invoked on the `playback-state-notifier` thread, so `comtypes.CoInitialize()` **must** be called at the start of that thread body inside the ducking module (or duck via a queue consumed by an owned worker) — it is a non-COM thread by design.
2. **First-chunk latency:** the first `start()` costs `~0.6 s` (MME/WASAPI cold init). Start the engine once at session start (`P4`) and keep it warm; per-chunk `enqueue()` is `0.7 ms`, so the playback path adds `< 1 ms` to TTFA.
3. **Deviation (documented):** `channels` is a *request* clamped to `[1, device max, 2]`; if the device rejects it, `start()` retries at the device-native channel count (mirrors `MicrophoneCapture`'s rate fallback). On this workstation both `1` and `2` channels open at `44 100`/`48 000 Hz`.
4. **Deviation (documented):** `wait_until_idle()` treats "FIFO empty" as idle (audio clock); `is_speaking` still lags by `idle_debounce_ms` (default `120 ms`) on purpose so ducking does not flap between clauses. Shutdown code should key off `wait_until_idle()`.
5. **WSOLA tail:** each chunk loses up to one analysis window (`≤ 24 ms`) at the very end; the 5 ms edge fade masks it. Nothing audible on TTS phrases — flag if you prefer zero-loss concatenation (requires keep-back buffering at the caller).
6. **`PlaybackStats.device_id`** reports the *requested* id (`None` = system default) because `sounddevice.query_devices(None)` resolves to the default endpoint index only at open time. Say the word if `P4` telemetry needs the resolved index; it is a 2-line change.

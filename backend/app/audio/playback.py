"""Direct local headphone playback of TTS audio with adaptive speed catch-up.

The Sidecar synthesises speech at ``22 050 Hz`` (Piper VI/EN/ZH) or ``24 000 Hz``
(VieNeu-TTS) and must emit it through the local speakers/headphones immediately:
streaming it to the browser would add 150-300 ms of buffering and break the
sub-second TTFA ceiling.

This module solves the three real-time problems of that output path:

* :class:`HeadphoneOutputEngine` — a low-latency ``sounddevice.OutputStream``
  writing a bounded FIFO on the device's native sample rate and channel count,
  with pop/click suppression at clause edges.
* :class:`AdaptiveSpeedController` + :func:`time_scale_wsola` — pitch-preserving
  catch-up inside ``1.00x -> 1.35x`` when TTS playback falls behind the speaker,
  plus :meth:`HeadphoneOutputEngine.recommended_tts_speed` so the TTS engine can
  synthesise directly at the required tempo instead.
* A dedicated ``playback-state-notifier`` thread relaying ``True``/``False``
  speaking transitions to :mod:`app.audio.ducking` (``P2-T04``): COM-heavy
  ``pycaw`` volume calls therefore never run inside the PortAudio C callback.
"""

from __future__ import annotations

import logging
import math
import queue
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final, Self

import numpy as np
from scipy.signal import resample_poly

_LOGGER = logging.getLogger(__name__)

MIN_SPEED_FACTOR: Final[float] = 1.0
MAX_SPEED_FACTOR: Final[float] = 1.35
DEFAULT_FADE_MS: Final[float] = 5.0
DEFAULT_MAX_QUEUE_SECONDS: Final[float] = 12.0
DEFAULT_IDLE_DEBOUNCE_MS: Final[float] = 120.0
MIN_MAX_QUEUE_SECONDS: Final[float] = 0.5

_WSOLA_WINDOW_SECONDS: Final[float] = 0.024
_WSOLA_MIN_WINDOW: Final[int] = 64
_WSOLA_SEARCH_SECONDS: Final[float] = 0.004
_WSOLA_MIN_SEARCH: Final[int] = 16
_WSOLA_MIN_DURATION_SECONDS: Final[float] = 0.040
_SPEED_EPSILON: Final[float] = 1e-3
_RESAMPLE_SPEED_THRESHOLD: Final[float] = 0.01
_MAX_GAIN: Final[float] = 2.0
_DEFAULT_FALLBACK_RATE_HZ: Final[int] = 48000
_MAX_OUTPUT_CHANNELS: Final[int] = 2
_NOTIFIER_JOIN_TIMEOUT_S: Final[float] = 2.0
_NOTIFIER_POLL_SECONDS: Final[float] = 0.05
_NORM_FLOOR: Final[float] = 1e-6


class AudioPlaybackError(RuntimeError):
    """Raised when the headphone output stream cannot be opened or driven."""


@dataclass(frozen=True, slots=True)
class PlaybackStats:
    """Snapshot of one headphone output engine's health and throughput counters."""

    running: bool
    is_speaking: bool
    device_id: int | None
    sample_rate_hz: int
    channels: int
    queued_samples: int
    queued_seconds: float
    current_speed: float
    chunks_enqueued: int
    chunks_played: int
    samples_played: int
    dropped_samples: int
    output_underflows: int
    last_error: str | None


def _validate_mono(samples: np.ndarray, *, name: str) -> np.ndarray:
    """Return ``samples`` as a 1-D finite ``float32`` array (copy-free if possible)."""
    array = np.asarray(samples, dtype=np.float32)
    if array.ndim != 1:
        raise ValueError(f"{name} must be a 1-D array, got {array.ndim}-D")
    if array.size and not np.all(np.isfinite(array)):
        raise ValueError(f"{name} must contain only finite samples")
    return array


class AdaptiveSpeedController:
    """Map the pending playback backlog onto a smoothed ``1.00x -> 1.35x`` tempo.

    The controller is a pure state machine: :meth:`compute_target_speed` is
    side-effect free, :meth:`update` applies exponential smoothing so the tempo
    never jumps audibly between two TTS chunks. The catch-up starts as soon as
    ``350 ms`` of audio is queued (``ADR-005``), so a continuous speaker can never
    let the FIFO grow towards the old ``2.9 s`` backlog.
    """

    def __init__(
        self,
        *,
        enabled: bool = True,
        min_speed: float = MIN_SPEED_FACTOR,
        max_speed: float = MAX_SPEED_FACTOR,
        smoothing_alpha: float = 0.35,
    ) -> None:
        if not (MIN_SPEED_FACTOR <= min_speed <= max_speed <= MAX_SPEED_FACTOR):
            raise ValueError(
                "speeds must satisfy "
                f"{MIN_SPEED_FACTOR} <= min_speed <= max_speed <= {MAX_SPEED_FACTOR}, "
                f"got min={min_speed}, max={max_speed}"
            )
        if not 0.0 < smoothing_alpha <= 1.0:
            raise ValueError(f"smoothing_alpha must be in (0.0, 1.0], got {smoothing_alpha}")

        self._lock = threading.Lock()
        self._enabled = enabled
        self._min_speed = float(min_speed)
        self._max_speed = float(max_speed)
        self._alpha = float(smoothing_alpha)
        self._current_speed = float(min_speed)

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    @property
    def current_speed(self) -> float:
        with self._lock:
            return self._current_speed

    def compute_target_speed(self, queued_seconds: float) -> float:
        """Return the tempo the backlog asks for, without mutating the state.

        The ``ADR-005`` curve reacts at ``350 ms`` instead of ``800 ms``:

        * ``< 0.35 s`` -> ``1.00x``
        * ``0.35 s .. 1.0 s`` -> linear ``1.00x -> 1.15x``
        * ``1.0 s .. 2.0 s`` -> linear ``1.15x -> 1.28x``
        * ``>= 2.0 s`` -> ``max_speed`` (``1.35x``)
        """
        with self._lock:
            enabled = self._enabled
            min_speed = self._min_speed
            max_speed = self._max_speed
        if not enabled or queued_seconds < 0.35:
            return min_speed
        if queued_seconds < 1.0:
            target = 1.00 + 0.15 * (queued_seconds - 0.35) / 0.65
        elif queued_seconds < 2.0:
            target = 1.15 + 0.13 * (queued_seconds - 1.0)
        else:
            target = max_speed
        return float(min(max(target, min_speed), max_speed))

    def update(self, queued_seconds: float) -> float:
        """Advance the EMA towards the backlog target and return the new tempo."""
        target = self.compute_target_speed(queued_seconds)
        with self._lock:
            if not self._enabled:
                self._current_speed = self._min_speed
                return self._current_speed
            next_speed = self._current_speed + self._alpha * (target - self._current_speed)
            next_speed = float(min(max(next_speed, self._min_speed), self._max_speed))
            if target == self._min_speed and abs(next_speed - MIN_SPEED_FACTOR) < 0.005:
                next_speed = self._min_speed
            self._current_speed = next_speed
            return self._current_speed

    def set_enabled(self, enabled: bool) -> None:
        with self._lock:
            self._enabled = bool(enabled)
            if not self._enabled:
                self._current_speed = self._min_speed

    def reset(self) -> None:
        with self._lock:
            self._current_speed = self._min_speed


def apply_edge_fade(
    samples: np.ndarray,
    sample_rate_hz: int,
    fade_ms: float = DEFAULT_FADE_MS,
) -> np.ndarray:
    """Fade a mono clause in and out to kill pops/clicks between TTS chunks."""
    array = _validate_mono(samples, name="samples").copy()
    if sample_rate_hz <= 0:
        raise ValueError(f"sample_rate_hz must be positive, got {sample_rate_hz}")
    if fade_ms < 0.0:
        raise ValueError(f"fade_ms must be >= 0, got {fade_ms}")
    if array.size < 2:
        return array

    fade_samples = min(round(sample_rate_hz * fade_ms / 1000.0), array.size // 2)
    if fade_samples <= 0:
        return array

    ramp = 0.5 - 0.5 * np.cos(np.linspace(0.0, math.pi, fade_samples, dtype=np.float32))
    array[:fade_samples] *= ramp
    array[-fade_samples:] *= ramp[::-1]
    return array


def time_scale_wsola(
    samples: np.ndarray,
    sample_rate_hz: int,
    speed: float,
) -> np.ndarray:
    """Change tempo without changing pitch using numpy-only WSOLA.

    Analysis windows advance by ``hop_s * speed`` while synthesis advances by
    ``hop_s``, so ``speed=1.25`` shortens the audio to ~80% of its duration while
    the fundamental frequency stays untouched (unlike a naive resample, which
    would also raise the pitch by 25%).
    """
    array = _validate_mono(samples, name="samples")
    if sample_rate_hz <= 0:
        raise ValueError(f"sample_rate_hz must be positive, got {sample_rate_hz}")
    if not 0.5 <= speed <= 2.0:
        raise ValueError(f"speed must be in [0.5, 2.0], got {speed}")
    if array.size == 0:
        return array.copy()

    win = max(_WSOLA_MIN_WINDOW, round(sample_rate_hz * _WSOLA_WINDOW_SECONDS))
    win += win % 2
    min_duration = round(sample_rate_hz * _WSOLA_MIN_DURATION_SECONDS)
    if abs(speed - 1.0) < _SPEED_EPSILON or array.size < min_duration or array.size < win:
        return array.copy()

    total = int(array.size)
    hop_s = win // 2
    hop_a = max(1, round(hop_s * speed))
    tolerance = max(_WSOLA_MIN_SEARCH, round(sample_rate_hz * _WSOLA_SEARCH_SECONDS))
    window = np.hanning(win).astype(np.float64)
    signal = array.astype(np.float64)

    out = np.zeros(total + win + hop_s, dtype=np.float64)
    norm = np.zeros_like(out)

    reference: np.ndarray | None = None
    reference_energy = 0.0
    ideal = 0
    out_pos = 0
    frames = 0

    while ideal + win <= total:
        if reference is None:
            best = ideal
        else:
            low = max(0, ideal - tolerance)
            high = min(total - win, ideal + tolerance)
            if high <= low:
                best = low
            else:
                segment = signal[low : high + win]
                correlation = np.correlate(segment, reference, mode="valid")
                energy = np.convolve(segment * segment, np.ones(hop_s), mode="valid")
                denominator = np.sqrt(np.maximum(energy * reference_energy, 1e-12))
                best = low + int(np.argmax(correlation / denominator))

        best = max(0, min(best, total - win))
        out[out_pos : out_pos + win] += signal[best : best + win] * window
        norm[out_pos : out_pos + win] += window

        follow = best + hop_s
        if follow + hop_s <= total:
            reference = signal[follow : follow + hop_s]
            reference_energy = float(np.dot(reference, reference)) + 1e-12
        else:
            reference = None
            reference_energy = 0.0

        ideal += hop_a
        out_pos += hop_s
        frames += 1

    valid = out_pos + hop_s if frames else 0
    if valid <= 0:
        return array.copy()

    scaled = out[:valid] / np.maximum(norm[:valid], _NORM_FLOOR)
    return np.ascontiguousarray(np.clip(scaled, -1.0, 1.0), dtype=np.float32)


def prepare_playback_pcm(
    samples: np.ndarray,
    *,
    input_sample_rate: int,
    output_sample_rate: int,
    speed: float = 1.0,
    gain: float = 1.0,
    fade_ms: float = DEFAULT_FADE_MS,
) -> np.ndarray:
    """Mono, tempo-adjusted, device-rate ``float32`` audio ready for playback."""
    if input_sample_rate <= 0:
        raise ValueError(f"input_sample_rate must be positive, got {input_sample_rate}")
    if output_sample_rate <= 0:
        raise ValueError(f"output_sample_rate must be positive, got {output_sample_rate}")
    if not 0.0 <= gain <= _MAX_GAIN:
        raise ValueError(f"gain must be in [0.0, {_MAX_GAIN}], got {gain}")

    array = np.asarray(samples, dtype=np.float32)
    if array.ndim == 2:
        mono = array.mean(axis=1, dtype=np.float32)
    elif array.ndim == 1:
        mono = array
    else:
        raise ValueError(f"samples must be 1-D or 2-D, got {array.ndim}-D")
    if mono.size and not np.all(np.isfinite(mono)):
        raise ValueError("samples must contain only finite values")

    if abs(speed - 1.0) >= _RESAMPLE_SPEED_THRESHOLD:
        mono = time_scale_wsola(mono, input_sample_rate, speed)

    if input_sample_rate != output_sample_rate and mono.size:
        divisor = math.gcd(int(input_sample_rate), int(output_sample_rate))
        up = int(output_sample_rate) // divisor
        down = int(input_sample_rate) // divisor
        mono = resample_poly(mono.astype(np.float64), up, down).astype(np.float32)

    apply_gain = float(gain)
    if apply_gain != 1.0:
        mono = mono * apply_gain

    mono = apply_edge_fade(mono, output_sample_rate, fade_ms)
    return np.ascontiguousarray(np.clip(mono, -1.0, 1.0), dtype=np.float32)


class HeadphoneOutputEngine:
    """Low-latency ``sounddevice.OutputStream`` player fed by a bounded FIFO.

    Playback state transitions are dispatched from a dedicated daemon thread so
    :mod:`app.audio.ducking` can call COM APIs safely from
    ``on_playback_state_change`` without ever touching the audio callback.
    """

    def __init__(
        self,
        *,
        device_id: int | None = None,
        preferred_sample_rate: int | None = None,
        channels: int = 1,
        blocksize: int | None = None,
        adaptive_speed_enabled: bool = True,
        max_queue_seconds: float = DEFAULT_MAX_QUEUE_SECONDS,
        idle_debounce_ms: float = DEFAULT_IDLE_DEBOUNCE_MS,
        gain: float = 1.0,
        on_playback_state_change: Callable[[bool], None] | None = None,
        on_error: Callable[[str], None] | None = None,
        device_info_fn: Callable[[int | None], Mapping[str, Any]] | None = None,
        stream_factory: Callable[..., Any] | None = None,
    ) -> None:
        if preferred_sample_rate is not None and preferred_sample_rate <= 0:
            raise ValueError(
                f"preferred_sample_rate must be positive, got {preferred_sample_rate}"
            )
        if channels < 1:
            raise ValueError(f"channels must be >= 1, got {channels}")
        if blocksize is not None and blocksize < 1:
            raise ValueError(f"blocksize must be >= 1, got {blocksize}")
        if max_queue_seconds <= 0.0:
            raise ValueError(f"max_queue_seconds must be > 0, got {max_queue_seconds}")
        if idle_debounce_ms < 0.0:
            raise ValueError(f"idle_debounce_ms must be >= 0, got {idle_debounce_ms}")
        if not 0.0 <= gain <= _MAX_GAIN:
            raise ValueError(f"gain must be in [0.0, {_MAX_GAIN}], got {gain}")

        self._device_id = device_id
        self._preferred_sample_rate = preferred_sample_rate
        self._requested_channels = channels
        self._blocksize = blocksize
        self._max_queue_seconds = float(max_queue_seconds)
        self._idle_debounce_ms = float(idle_debounce_ms)
        self._gain = float(gain)
        self._on_playback_state_change = on_playback_state_change
        self._on_error = on_error
        self._device_info_fn = device_info_fn or self._default_device_info
        self._stream_factory = stream_factory or self._default_stream_factory
        self._speed_controller = AdaptiveSpeedController(enabled=adaptive_speed_enabled)

        self._lock = threading.Lock()
        self._fifo: deque[np.ndarray] = deque()
        self._fifo_offset = 0
        self._queued_samples = 0
        self._silent_samples = 0
        self._chunks_enqueued = 0
        self._chunks_played = 0
        self._samples_played = 0
        self._dropped_samples = 0
        self._output_underflows = 0
        self._last_error: str | None = None
        self._is_speaking = False

        self._stream: Any | None = None
        self._running = False
        self._active_sr = preferred_sample_rate or _DEFAULT_FALLBACK_RATE_HZ
        self._active_channels = 1
        self._debounce_samples = 1

        self._notifier_events: queue.Queue[bool | None] = queue.Queue()
        self._notifier_stop = threading.Event()
        self._notifier_thread: threading.Thread | None = None

    # ----------------------------------------------------------- lifecycle

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._running

    @property
    def is_speaking(self) -> bool:
        with self._lock:
            return self._is_speaking

    @property
    def active_sample_rate(self) -> int:
        with self._lock:
            return self._active_sr

    def start(self) -> None:
        """Open the output stream and the state-notifier thread (idempotent)."""
        with self._lock:
            if self._running:
                return

        info = self._device_info()
        native_rate = self._positive_int(info.get("default_samplerate"), _DEFAULT_FALLBACK_RATE_HZ)
        device_channels = self._positive_int(info.get("max_output_channels"), 1)
        out_channels = max(1, min(self._requested_channels, device_channels, _MAX_OUTPUT_CHANNELS))

        attempts: list[tuple[int, int]] = []
        preferred = self._preferred_sample_rate or native_rate
        for candidate in (
            (preferred, out_channels),
            (native_rate, out_channels),
            (native_rate, max(1, min(device_channels, _MAX_OUTPUT_CHANNELS))),
        ):
            if candidate not in attempts:
                attempts.append(candidate)

        stream: Any | None = None
        last_error: Exception | None = None
        for rate, channel_count in attempts:
            try:
                stream = self._open_stream(rate, channel_count)
            except Exception as exc:  # try the next device-native combination
                last_error = exc
                continue
            break

        if stream is None:
            message = f"Cannot open headphone output stream: {last_error}"
            self._record_error(message)
            raise AudioPlaybackError(message) from last_error

        with self._lock:
            self._stream = stream
            self._running = True
            self._silent_samples = 0

        self._notifier_stop.clear()
        notifier = threading.Thread(
            target=self._notifier_loop,
            name="playback-state-notifier",
            daemon=True,
        )
        self._notifier_thread = notifier
        notifier.start()

    def stop(self) -> None:
        """Flush, close the stream and join the notifier thread (idempotent)."""
        with self._lock:
            stream = self._stream
            self._stream = None
            self._running = False
            speaking = self._is_speaking
            self._is_speaking = False
            self._fifo.clear()
            self._fifo_offset = 0
            self._queued_samples = 0
            self._silent_samples = 0

        if speaking:
            self._notifier_events.put(False)

        errors: list[str] = []
        if stream is not None:
            try:
                stream.stop()
            except Exception as exc:
                errors.append(f"Headphone stop failed: {exc}")
            try:
                stream.close()
            except Exception as exc:
                errors.append(f"Headphone close failed: {exc}")

        self._notifier_stop.set()
        self._notifier_events.put(None)
        notifier = self._notifier_thread
        if notifier is not None and notifier is not threading.current_thread():
            notifier.join(timeout=_NOTIFIER_JOIN_TIMEOUT_S)
        self._notifier_thread = None
        self._speed_controller.reset()

        for message in errors:
            self._record_error(message)

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> bool:
        self.stop()
        return False

    # -------------------------------------------------------------- feeding

    def enqueue(
        self,
        samples: np.ndarray,
        *,
        sample_rate_hz: int,
        already_speed_adjusted: bool = False,
    ) -> float:
        """Append one TTS chunk and return the tempo applied to it.

        ``already_speed_adjusted=True`` skips WSOLA entirely: the TTS engine
        already synthesised this chunk at :meth:`recommended_tts_speed`, so
        time-scaling it again would double-compress speech.
        """
        if sample_rate_hz <= 0:
            raise ValueError(f"sample_rate_hz must be positive, got {sample_rate_hz}")
        with self._lock:
            if not self._running:
                raise AudioPlaybackError("HeadphoneOutputEngine is not started")
            output_rate = self._active_sr

        applied_speed = self._speed_controller.update(self.queued_seconds())
        pcm = prepare_playback_pcm(
            samples,
            input_sample_rate=sample_rate_hz,
            output_sample_rate=output_rate,
            speed=1.0 if already_speed_adjusted else applied_speed,
            gain=self._gain,
        )
        if pcm.size == 0:
            return applied_speed

        became_speaking = False
        with self._lock:
            if not self._running:
                raise AudioPlaybackError("HeadphoneOutputEngine is not started")
            pcm = self._trim_to_capacity_locked(pcm)
            if pcm.size:
                self._fifo.append(pcm)
                self._queued_samples += int(pcm.size)
                self._chunks_enqueued += 1
                if not self._is_speaking:
                    self._is_speaking = True
                    became_speaking = True
                self._silent_samples = 0

        if became_speaking:
            self._notifier_events.put(True)
        return applied_speed

    def recommended_tts_speed(self) -> float:
        """Tempo the TTS engine should synthesise the next chunk with."""
        return self._speed_controller.update(self.queued_seconds())

    def set_adaptive_speed(self, enabled: bool) -> None:
        self._speed_controller.set_enabled(enabled)

    def set_gain(self, gain: float) -> None:
        if not 0.0 <= gain <= _MAX_GAIN:
            raise ValueError(f"gain must be in [0.0, {_MAX_GAIN}], got {gain}")
        with self._lock:
            self._gain = float(gain)

    def set_max_queue_seconds(self, seconds: float) -> None:
        """Retune the FIFO ceiling and shed the oldest audio immediately if needed.

        ``ULTRA_FAST`` sessions keep the queue at ``3.5 s`` and ``BALANCED`` at
        ``6.0 s`` (``ADR-005``). Whenever shedding removes samples, a ``5 ms``
        fade-in is applied at the new playhead so the listener never hears a
        click/pop where the stale audio was cut.
        """
        if seconds < MIN_MAX_QUEUE_SECONDS:
            raise ValueError(
                f"max_queue_seconds must be >= {MIN_MAX_QUEUE_SECONDS}, got {seconds}"
            )
        with self._lock:
            self._max_queue_seconds = float(seconds)
            max_samples = max(1, round(self._max_queue_seconds * self._active_sr))
            overflow = self._queued_samples - max_samples
            if overflow <= 0:
                return
            dropped = self._shed_oldest_locked(overflow)
            if dropped > 0 and self._queued_samples > 0:
                self._apply_head_fade_in_locked()

    def set_playback_state_callback(
        self, callback: Callable[[bool], None] | None
    ) -> None:
        """Attach/replace the ``is_speaking`` listener (used by ``P2-T04``)."""
        with self._lock:
            self._on_playback_state_change = callback

    def queued_seconds(self) -> float:
        """Pending playback time in seconds, measured at the device rate."""
        with self._lock:
            if self._queued_samples <= 0:
                return 0.0
            return self._queued_samples / float(self._active_sr)

    def stats(self) -> PlaybackStats:
        with self._lock:
            queued = self._queued_samples
            return PlaybackStats(
                running=self._running,
                is_speaking=self._is_speaking,
                device_id=self._device_id,
                sample_rate_hz=self._active_sr,
                channels=self._active_channels,
                queued_samples=queued,
                queued_seconds=queued / float(self._active_sr) if queued else 0.0,
                current_speed=self._speed_controller.current_speed,
                chunks_enqueued=self._chunks_enqueued,
                chunks_played=self._chunks_played,
                samples_played=self._samples_played,
                dropped_samples=self._dropped_samples,
                output_underflows=self._output_underflows,
                last_error=self._last_error,
            )

    def flush(self) -> int:
        """Drop everything still queued (barge-in) and return the samples removed."""
        became_idle = False
        with self._lock:
            dropped = self._queued_samples
            self._fifo.clear()
            self._fifo_offset = 0
            self._queued_samples = 0
            self._silent_samples = 0
            if self._is_speaking:
                self._is_speaking = False
                became_idle = True
        if became_idle:
            self._notifier_events.put(False)
        return dropped

    def wait_until_idle(self, timeout_s: float = 5.0) -> bool:
        """Block until the FIFO drains; ``True`` when nothing is left to play.

        Idleness is measured on the audio clock, not on the debounced
        ``is_speaking`` flag, so shutdown never waits for the idle window.
        """
        if timeout_s < 0.0:
            raise ValueError(f"timeout_s must be >= 0, got {timeout_s}")
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            with self._lock:
                if self._queued_samples <= 0:
                    return True
            time.sleep(0.002)
        with self._lock:
            return self._queued_samples <= 0

    # ------------------------------------------------- PortAudio C callback

    def _audio_callback(
        self,
        outdata: np.ndarray,
        frames: int,
        time_info: Any,
        status: Any,
    ) -> None:
        """PortAudio callback: FIFO drain only — never blocking work."""
        try:
            if status is not None and getattr(status, "output_underflow", False):
                with self._lock:
                    self._output_underflows += 1

            block = np.zeros(int(frames), dtype=np.float32)
            started = False
            stopped = False
            with self._lock:
                copied = self._drain_locked(block)
                if copied > 0:
                    self._silent_samples = 0
                elif self._is_speaking:
                    self._silent_samples += int(frames)
                    if self._silent_samples >= self._debounce_samples:
                        self._is_speaking = False
                        stopped = True
                if not self._is_speaking and self._queued_samples > 0:
                    self._is_speaking = True
                    started = True

            if started:
                self._notifier_events.put(True)
            if stopped:
                self._notifier_events.put(False)

            target = np.asarray(outdata)
            if target.ndim == 1:
                target[:] = block
            else:
                target[:] = block[:, None]
        except Exception as exc:  # never let an exception escape into PortAudio
            with self._lock:
                self._last_error = f"Headphone callback failed: {exc}"
            _LOGGER.warning("Headphone callback failed: %s", exc)
            try:
                np.asarray(outdata)[...] = 0.0
            except Exception as zero_exc:
                _LOGGER.debug("Zeroing output buffer failed: %s", zero_exc)

    def _drain_locked(self, destination: np.ndarray) -> int:
        """Copy up to ``len(destination)`` queued samples into ``destination``."""
        frames = int(destination.shape[0])
        filled = 0
        while filled < frames and self._fifo:
            chunk = self._fifo[0]
            available = int(chunk.shape[0]) - self._fifo_offset
            take = min(available, frames - filled)
            destination[filled : filled + take] = chunk[
                self._fifo_offset : self._fifo_offset + take
            ]
            self._fifo_offset += take
            filled += take
            self._samples_played += take
            self._queued_samples -= take
            if self._fifo_offset >= int(chunk.shape[0]):
                self._fifo.popleft()
                self._fifo_offset = 0
                self._chunks_played += 1
        if self._queued_samples < 0:
            self._queued_samples = 0
        return filled

    # --------------------------------------------------------- notifier leg

    def _notifier_loop(self) -> None:
        """Relay speaking transitions outside the PortAudio callback thread."""
        while not self._notifier_stop.is_set():
            try:
                speaking = self._notifier_events.get(timeout=_NOTIFIER_POLL_SECONDS)
            except queue.Empty:
                continue
            if speaking is None:
                break
            with self._lock:
                callback = self._on_playback_state_change
            if callback is None:
                continue
            try:
                callback(speaking)
            except Exception as exc:
                _LOGGER.debug("on_playback_state_change callback failed: %s", exc)

    # -------------------------------------------------------------- helpers

    def _trim_to_capacity_locked(self, pcm: np.ndarray) -> np.ndarray:
        """Drop the oldest queued samples so the FIFO never exceeds its ceiling.

        When anything is shed, a ``5 ms`` fade-in lands on the new playhead (the
        oldest remaining sample, or the head of the incoming chunk when the FIFO
        drained completely) so the cut never produces a click/pop.
        """
        max_samples = max(1, round(self._max_queue_seconds * self._active_sr))
        chunk = pcm
        overflow = self._queued_samples + int(chunk.size) - max_samples
        dropped = self._shed_oldest_locked(overflow) if overflow > 0 else 0

        if chunk.size > max_samples:
            cut = int(chunk.size) - max_samples
            self._dropped_samples += cut
            dropped += cut
            chunk = np.ascontiguousarray(chunk[cut:], dtype=np.float32)

        if dropped > 0:
            if self._queued_samples > 0:
                self._apply_head_fade_in_locked()
            elif chunk.size:
                self._fade_in_locked(chunk, start=0)

        if self._queued_samples < 0:
            self._queued_samples = 0
        return chunk

    def _shed_oldest_locked(self, overflow: int) -> int:
        """Drop ``overflow`` of the oldest queued samples; return how many were removed."""
        dropped = 0
        while overflow > 0 and self._fifo:
            oldest = self._fifo[0]
            available = int(oldest.shape[0]) - self._fifo_offset
            if available <= overflow:
                self._fifo.popleft()
                self._fifo_offset = 0
                self._queued_samples -= available
                self._dropped_samples += available
                dropped += available
                overflow -= available
            else:
                self._fifo_offset += overflow
                self._queued_samples -= overflow
                self._dropped_samples += overflow
                dropped += overflow
                overflow = 0
        if self._queued_samples < 0:
            self._queued_samples = 0
        return dropped

    def _apply_head_fade_in_locked(self) -> None:
        """Apply the ``5 ms`` equal-power fade-in across the FIFO from the playhead."""
        remaining = max(0, round(self._active_sr * DEFAULT_FADE_MS / 1000.0))
        if remaining <= 0 or not self._fifo:
            return
        for index, chunk in enumerate(self._fifo):
            start = self._fifo_offset if index == 0 else 0
            available = int(chunk.shape[0]) - start
            if available <= 0:
                continue
            count = min(available, remaining)
            self._fade_in_locked(chunk, start=start, count=count)
            remaining -= count
            if remaining <= 0:
                break

    def _fade_in_locked(self, samples: np.ndarray, *, start: int, count: int | None = None) -> None:
        """Fade the first ``count`` samples of ``samples`` in place from ``start``."""
        fade_samples = max(0, round(self._active_sr * DEFAULT_FADE_MS / 1000.0))
        available = int(samples.shape[0]) - start
        if fade_samples <= 0 or available <= 0:
            return
        take = min(available, fade_samples) if count is None else min(available, count)
        if take <= 0:
            return
        ramp = np.sin(
            0.5
            * np.pi
            * (np.arange(take, dtype=np.float32) + 0.5)
            / float(fade_samples)
        )
        samples[start : start + take] *= ramp

    def _open_stream(self, sample_rate: int, channels: int) -> Any:
        stream = self._stream_factory(
            device=self._device_id,
            samplerate=sample_rate,
            channels=channels,
            dtype="float32",
            blocksize=self._blocksize,
            callback=self._audio_callback,
        )
        # The PortAudio callback may fire the instant ``start()`` runs, so the
        # negotiated format must already be published.
        with self._lock:
            self._active_sr = sample_rate
            self._active_channels = channels
            self._debounce_samples = max(
                1, round(sample_rate * self._idle_debounce_ms / 1000.0)
            )
        try:
            stream.start()
        except Exception:
            try:
                stream.close()
            except Exception as close_exc:
                _LOGGER.debug("Headphone stream close after failed start: %s", close_exc)
            raise
        return stream

    def _device_info(self) -> Mapping[str, Any]:
        try:
            info = self._device_info_fn(self._device_id)
        except Exception as exc:
            self._record_error(f"Headphone device query failed: {exc}")
            return {}
        return info or {}

    def _record_error(self, message: str) -> None:
        with self._lock:
            self._last_error = message
        _LOGGER.warning("%s", message)
        if self._on_error is None:
            return
        try:
            self._on_error(message)
        except Exception as exc:
            _LOGGER.debug("on_error callback failed: %s", exc)

    @staticmethod
    def _positive_int(value: Any, fallback: int) -> int:
        try:
            parsed = int(round(float(value)))
        except (TypeError, ValueError):
            return fallback
        return parsed if parsed > 0 else fallback

    @staticmethod
    def _default_device_info(device_id: int | None) -> Mapping[str, Any]:
        import sounddevice

        return dict(sounddevice.query_devices(device_id, kind="output"))

    @staticmethod
    def _default_stream_factory(**kwargs: Any) -> Any:
        import sounddevice

        return sounddevice.OutputStream(**kwargs)

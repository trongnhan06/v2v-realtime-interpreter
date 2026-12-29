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
  catch-up inside ``1.00x -> 1.55x`` when TTS playback falls behind the speaker
  (queue depth) or the source speaker talks fast (measured WPM), plus
  :meth:`HeadphoneOutputEngine.recommended_tts_speed` so the TTS engine can
  synthesise directly at the required tempo instead.
* A dedicated ``playback-state-notifier`` thread relaying ``True``/``False``
  speaking transitions to :mod:`app.audio.ducking` (``P2-T04``): COM-heavy
  ``pycaw`` volume calls therefore never run inside the PortAudio C callback.
"""

from __future__ import annotations

import contextlib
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
MIN_TTS_SPEED_FACTOR: Final[float] = 0.80
MAX_SPEED_FACTOR: Final[float] = 1.55
DEFAULT_FADE_MS: Final[float] = 5.0
DEFAULT_MAX_QUEUE_SECONDS: Final[float] = 12.0
DEFAULT_IDLE_DEBOUNCE_MS: Final[float] = 120.0
MIN_MAX_QUEUE_SECONDS: Final[float] = 0.5
DEFAULT_DEVICE_POLL_SECONDS: Final[float] = 0.5
_DEVICE_WATCHER_JOIN_TIMEOUT_S: Final[float] = 2.0

_WSOLA_WINDOW_SECONDS: Final[float] = 0.024
_WSOLA_MIN_WINDOW: Final[int] = 64
_WSOLA_SEARCH_SECONDS: Final[float] = 0.004
_WSOLA_MIN_SEARCH: Final[int] = 16
_WSOLA_MIN_DURATION_SECONDS: Final[float] = 0.040
_SPEED_EPSILON: Final[float] = 1e-3
_UPSWING_ALPHA_MULTIPLIER: Final[float] = 1.5
_RESAMPLE_SPEED_THRESHOLD: Final[float] = 0.01
_MAX_GAIN: Final[float] = 2.0
_DEFAULT_FALLBACK_RATE_HZ: Final[int] = 48000
_MAX_OUTPUT_CHANNELS: Final[int] = 2
_NOTIFIER_JOIN_TIMEOUT_S: Final[float] = 2.0
_NOTIFIER_POLL_SECONDS: Final[float] = 0.05
_NORM_FLOOR: Final[float] = 1e-6


class AudioPlaybackError(RuntimeError):
    """Raised when the headphone output stream cannot be opened or driven."""


DefaultEndpoint = tuple[str, str]


def query_default_render_endpoint() -> DefaultEndpoint | None:
    """Return ``(endpoint_guid, friendly_name)`` of the Windows default speaker.

    The query runs with a balanced ``CoInitialize``/``CoUninitialize`` pair, so it
    is safe both inside the dedicated watcher STA thread and from a plain test
    thread. A missing endpoint or any COM error returns ``None`` instead of
    raising: losing the default device must never crash a live session.
    """
    comtypes_module: Any | None = None
    initialized = False
    try:
        import comtypes

        comtypes_module = comtypes
        comtypes.CoInitialize()
        initialized = True
        from pycaw.pycaw import AudioUtilities

        device = AudioUtilities.GetSpeakers()
        endpoint_id = getattr(device, "id", None)
        if not endpoint_id:
            getter = getattr(device, "GetId", None)
            endpoint_id = getter() if callable(getter) else None
        friendly_name = getattr(device, "FriendlyName", None)
        if not endpoint_id:
            return None
        return (str(endpoint_id), str(friendly_name or endpoint_id))
    except Exception as exc:  # COM / pycaw / no default endpoint
        _LOGGER.debug("Default render endpoint query failed: %s", exc)
        return None
    finally:
        if initialized and comtypes_module is not None:
            with contextlib.suppress(Exception):
                comtypes_module.CoUninitialize()


def refresh_portaudio_devices() -> None:
    """Re-enumerate PortAudio devices after Windows changed the default endpoint.

    ``sounddevice`` only walks the device table at initialisation, so a headset
    plugged in after startup is invisible until ``_terminate()``/``_initialize()``
    run again. The caller must already have closed the previous stream.
    """
    import sounddevice

    terminate = getattr(sounddevice, "_terminate", None)
    initialize = getattr(sounddevice, "_initialize", None)
    if callable(terminate):
        terminate()
    if callable(initialize):
        initialize()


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
    active_device_name: str = ""
    device_swaps: int = 0


def _validate_mono(samples: np.ndarray, *, name: str) -> np.ndarray:
    """Return ``samples`` as a 1-D finite ``float32`` array (copy-free if possible)."""
    array = np.asarray(samples, dtype=np.float32)
    if array.ndim != 1:
        raise ValueError(f"{name} must be a 1-D array, got {array.ndim}-D")
    if array.size and not np.all(np.isfinite(array)):
        raise ValueError(f"{name} must contain only finite samples")
    return array


class AdaptiveSpeedController:
    """Map queue backlog **and** source speaking rate onto a ``1.00x -> 1.55x`` tempo.

    Two independent signals drive the same controller (``ADR-006``):

    * **Queue depth** -- the speaker is behind, so the next chunk must be shorter.
    * **Source speaking rate** -- the meeting speaker is fast, so the interpreter
      starts faster *before* a backlog can build.

    :meth:`compute_target_speed` is side-effect free; :meth:`update` applies
    exponential smoothing (with a faster upswing) so the tempo never jumps
    audibly between two TTS chunks.
    """

    def __init__(
        self,
        *,
        enabled: bool = True,
        min_speed: float = MIN_SPEED_FACTOR,
        max_speed: float = MAX_SPEED_FACTOR,
        smoothing_alpha: float = 0.40,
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

    def compute_target_speed(
        self, queued_seconds: float, *, source_rate_factor: float = 1.0
    ) -> float:
        """Return the tempo asked for by backlog + speaking rate, without mutating state.

        The ``ADR-006`` queue curve:

        * ``< 0.25 s`` -> ``1.00x``
        * ``0.25 s .. 0.80 s`` -> linear ``1.00x -> 1.22x``
        * ``0.80 s .. 1.50 s`` -> linear ``1.22x -> 1.40x``
        * ``>= 1.50 s`` -> ``max_speed`` (``1.55x``)

        The returned target is ``max(queue_target, source_rate_factor)`` so a
        220+ WPM English speaker raises the floor immediately, even with an
        empty queue.
        """
        factor = float(source_rate_factor)
        if not math.isfinite(factor):
            raise ValueError(f"source_rate_factor must be finite, got {source_rate_factor!r}")
        factor = float(min(max(factor, MIN_SPEED_FACTOR), MAX_SPEED_FACTOR))
        with self._lock:
            enabled = self._enabled
            min_speed = self._min_speed
            max_speed = self._max_speed
        if not enabled:
            return min_speed
        if queued_seconds < 0.25:
            queue_target = 1.00
        elif queued_seconds < 0.80:
            queue_target = 1.00 + 0.22 * (queued_seconds - 0.25) / 0.55
        elif queued_seconds < 1.50:
            queue_target = 1.22 + 0.18 * (queued_seconds - 0.80) / 0.70
        else:
            queue_target = max_speed
        target = max(queue_target, factor)
        return float(min(max(target, min_speed), max_speed))

    def update(self, queued_seconds: float, *, source_rate_factor: float = 1.0) -> float:
        """Advance the EMA towards the target and return the new tempo.

        Upswings use ``alpha * 1.5`` (capped at ``1.0``): when the speaker speeds
        up or the backlog grows, the listener must catch up immediately; downswings
        keep the plain ``alpha`` so the voice relaxes smoothly.
        """
        target = self.compute_target_speed(
            queued_seconds, source_rate_factor=source_rate_factor
        )
        with self._lock:
            if not self._enabled:
                self._current_speed = self._min_speed
                return self._current_speed
            alpha = self._alpha
            if target > self._current_speed:
                alpha = min(1.0, alpha * _UPSWING_ALPHA_MULTIPLIER)
            next_speed = self._current_speed + alpha * (target - self._current_speed)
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

    max_frames = ((total - win) // hop_a) + 1
    out_capacity = max(total + win + hop_s, max_frames * hop_s + win)
    out = np.zeros(out_capacity, dtype=np.float64)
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
        fixed_speed: float = 1.0,
        playout_prebuffer_seconds: float = 0.0,
        playout_prebuffer_max_wait_seconds: float | None = None,
        max_queue_seconds: float = DEFAULT_MAX_QUEUE_SECONDS,
        idle_debounce_ms: float = DEFAULT_IDLE_DEBOUNCE_MS,
        gain: float = 1.0,
        on_playback_state_change: Callable[[bool], None] | None = None,
        on_error: Callable[[str], None] | None = None,
        device_info_fn: Callable[[int | None], Mapping[str, Any]] | None = None,
        stream_factory: Callable[..., Any] | None = None,
        follow_system_default: bool | None = None,
        default_endpoint_poll_s: float = DEFAULT_DEVICE_POLL_SECONDS,
        default_endpoint_probe: Callable[[], DefaultEndpoint | None] | None = None,
        portaudio_refresher: Callable[[], None] | None = None,
        on_device_changed: Callable[[str], None] | None = None,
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
        if default_endpoint_poll_s <= 0.0:
            raise ValueError(
                f"default_endpoint_poll_s must be positive, got {default_endpoint_poll_s}"
            )
        fixed_speed_value = float(fixed_speed)
        if not math.isfinite(fixed_speed_value) or not (
            MIN_TTS_SPEED_FACTOR <= fixed_speed_value <= MAX_SPEED_FACTOR
        ):
            raise ValueError(
                f"fixed_speed must be in [{MIN_TTS_SPEED_FACTOR}, {MAX_SPEED_FACTOR}], "
                f"got {fixed_speed!r}"
            )
        prebuffer_s = float(playout_prebuffer_seconds)
        if not math.isfinite(prebuffer_s) or prebuffer_s < 0.0:
            raise ValueError(
                f"playout_prebuffer_seconds must be >= 0, got {playout_prebuffer_seconds!r}"
            )
        prebuffer_max_wait_s = (
            prebuffer_s
            if playout_prebuffer_max_wait_seconds is None
            else float(playout_prebuffer_max_wait_seconds)
        )
        if not math.isfinite(prebuffer_max_wait_s) or prebuffer_max_wait_s < 0.0:
            raise ValueError(
                "playout_prebuffer_max_wait_seconds must be >= 0, "
                f"got {playout_prebuffer_max_wait_seconds!r}"
            )

        follow_default = device_id is None if follow_system_default is None else bool(
            follow_system_default
        )
        if follow_default and device_id is not None:
            raise ValueError("follow_system_default cannot be True with an explicit device_id")

        self._device_id = device_id
        self._follow_system_default = follow_default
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
        self._fixed_speed = fixed_speed_value
        self._playout_prebuffer_seconds = prebuffer_s
        self._playout_prebuffer_max_wait_seconds = prebuffer_max_wait_s
        self._prebuffering = False
        self._prebuffer_waited_samples = 0
        self._source_rate_factor = MIN_SPEED_FACTOR
        self._default_endpoint_poll_s = float(default_endpoint_poll_s)
        self._default_endpoint_probe = (
            query_default_render_endpoint
            if default_endpoint_probe is None
            else default_endpoint_probe
        )
        self._probe_is_injected = default_endpoint_probe is not None
        self._portaudio_refresher = (
            refresh_portaudio_devices if portaudio_refresher is None else portaudio_refresher
        )
        self._on_device_changed = on_device_changed

        self._lock = threading.Lock()
        self._device_lock = threading.RLock()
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
        self._active_device_name = ""
        self._device_swaps = 0
        self._endpoint_id: str | None = None
        self._last_swap_gap_ms = 0.0
        self._stream_generation = 0

        self._stream: Any | None = None
        self._running = False
        self._active_sr = preferred_sample_rate or _DEFAULT_FALLBACK_RATE_HZ
        self._active_channels = 1
        self._debounce_samples = 1

        self._notifier_events: queue.Queue[bool | None] = queue.Queue()
        self._notifier_stop = threading.Event()
        self._notifier_thread: threading.Thread | None = None

        self._watcher_stop = threading.Event()
        self._watcher_thread: threading.Thread | None = None
        self._pending_closes: list[threading.Thread] = []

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

    @property
    def follows_system_default(self) -> bool:
        with self._lock:
            return self._follow_system_default

    @property
    def active_device_name(self) -> str:
        with self._lock:
            return self._active_device_name

    @property
    def last_swap_gap_ms(self) -> float:
        """Blocking audio gap of the most recent hot swap, in milliseconds."""
        with self._lock:
            return self._last_swap_gap_ms

    @property
    def source_rate_factor(self) -> float:
        """Speaking-rate floor currently requested by the ASR stage."""
        with self._lock:
            return self._source_rate_factor

    @property
    def fixed_speed(self) -> float:
        """Locked TTS speed used whenever adaptive speed is disabled."""
        with self._lock:
            return self._fixed_speed

    def set_fixed_speed(self, speed: float) -> None:
        """Set the locked playback/TTS speed used when adaptive speed is disabled."""
        value = float(speed)
        if not math.isfinite(value) or not (
            MIN_TTS_SPEED_FACTOR <= value <= MAX_SPEED_FACTOR
        ):
            raise ValueError(
                f"fixed_speed must be in [{MIN_TTS_SPEED_FACTOR}, {MAX_SPEED_FACTOR}], "
                f"got {speed!r}"
            )
        with self._lock:
            self._fixed_speed = value

    def set_playout_prebuffer_seconds(
        self,
        seconds: float,
        *,
        max_wait_seconds: float | None = None,
    ) -> None:
        """Configure optional initial jitter-buffer hold before starting drain from idle."""
        value = float(seconds)
        if not math.isfinite(value) or value < 0.0:
            raise ValueError(
                f"playout_prebuffer_seconds must be >= 0, got {seconds!r}"
            )
        max_wait = value if max_wait_seconds is None else float(max_wait_seconds)
        if not math.isfinite(max_wait) or max_wait < 0.0:
            raise ValueError(
                f"max_wait_seconds must be >= 0, got {max_wait_seconds!r}"
            )
        with self._lock:
            self._playout_prebuffer_seconds = value
            self._playout_prebuffer_max_wait_seconds = max_wait
            if value <= 0.0:
                self._prebuffering = False
                self._prebuffer_waited_samples = 0

    def set_source_rate_factor(self, factor: float) -> None:
        """Raise the tempo floor for fast source speech (``1.00x -> 1.55x``).

        The value comes from the ASR stage's WPM estimate (``ADR-006``); the
        controller's EMA still smooths the jump across chunks. Invalid values are
        rejected, and out-of-range values are clamped instead of raising.
        """
        value = float(factor)
        if not math.isfinite(value):
            raise ValueError(f"source_rate_factor must be finite, got {factor!r}")
        clamped = float(min(max(value, MIN_SPEED_FACTOR), MAX_SPEED_FACTOR))
        with self._lock:
            self._source_rate_factor = clamped

    def start(self) -> None:
        """Open the output stream and the state-notifier thread (idempotent)."""
        with self._lock:
            if self._running:
                return

        info = self._device_info()
        attempts = self._attempt_formats(info)
        gate = [1]

        stream: Any | None = None
        last_error: Exception | None = None
        for rate, channel_count in attempts:
            try:
                stream = self._open_stream(rate, channel_count, gate=gate)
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
            self._stream_generation = 1

        self._notifier_stop.clear()
        notifier = threading.Thread(
            target=self._notifier_loop,
            name="playback-state-notifier",
            daemon=True,
        )
        self._notifier_thread = notifier
        notifier.start()

        if self._follow_system_default:
            initial = self._safe_probe()
            if initial is not None:
                with self._lock:
                    self._endpoint_id = initial[0]
                    self._active_device_name = initial[1]
            self._start_device_watcher()

    def stop(self) -> None:
        """Flush, close the stream and join the watcher/notifier threads (idempotent)."""
        self._stop_device_watcher()
        self._join_pending_closes()
        with self._device_lock:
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
                self._prebuffering = False
                self._prebuffer_waited_samples = 0
                self._stream_generation += 1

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
            self._source_rate_factor = MIN_SPEED_FACTOR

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
        with self._device_lock:
            with self._lock:
                if not self._running:
                    raise AudioPlaybackError("HeadphoneOutputEngine is not started")
                output_rate = self._active_sr

            if self._speed_controller.enabled:
                applied_speed = self._speed_controller.update(
                    self.queued_seconds(), source_rate_factor=self._source_rate_factor
                )
            else:
                with self._lock:
                    applied_speed = self._fixed_speed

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
                was_empty = self._queued_samples == 0
                pcm = self._trim_to_capacity_locked(pcm)
                if pcm.size:
                    self._fifo.append(pcm)
                    self._queued_samples += int(pcm.size)
                    self._chunks_enqueued += 1
                    prebuffer_samples = round(
                        self._playout_prebuffer_seconds * self._active_sr
                    )
                    if (
                        prebuffer_samples > 0
                        and not self._is_speaking
                        and (was_empty or self._prebuffering)
                        and self._queued_samples < prebuffer_samples
                    ):
                        if not self._prebuffering:
                            self._prebuffering = True
                            self._prebuffer_waited_samples = 0
                    else:
                        self._prebuffering = False
                        self._prebuffer_waited_samples = 0
                        if not self._is_speaking:
                            self._is_speaking = True
                            became_speaking = True
                    self._silent_samples = 0

        if became_speaking:
            self._notifier_events.put(True)
        return applied_speed

    def recommended_tts_speed(self) -> float:
        """Tempo the TTS engine should synthesise the next chunk with."""
        if not self._speed_controller.enabled:
            with self._lock:
                return self._fixed_speed
        return self._speed_controller.update(
            self.queued_seconds(), source_rate_factor=self._source_rate_factor
        )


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

    def set_output_device(self, device_id: int | None) -> None:
        """Switch the speaker now, or follow the Windows default when ``None``.

        ``None`` enables the default-endpoint watcher (hot-swaps on headset /
        Bluetooth changes while keeping the FIFO). An integer pins that PortAudio
        device and disables the watcher. A failed switch never raises for a
        device problem: the FIFO is preserved, the error is recorded, and the
        watcher retries on its next poll.
        """
        if device_id is not None and (
            isinstance(device_id, bool) or not isinstance(device_id, int) or device_id < 0
        ):
            raise ValueError(f"device_id must be None or a non-negative integer, got {device_id!r}")
        new_follow = device_id is None
        swap_ok = True
        with self._device_lock:
            with self._lock:
                running = self._running
                previous_id = self._device_id
                previous_follow = self._follow_system_default
                previous_name = self._active_device_name
            if running:
                name = self._friendly_name_for(device_id)
                swap_ok = self._perform_hot_swap(
                    target_device_id=device_id,
                    friendly_name=name,
                    refresh_portaudio=new_follow,
                )
                if not swap_ok and not new_follow:
                    # Pinned device refused to open: restore the previous route so
                    # the session keeps playing instead of going silent.
                    with self._lock:
                        self._device_id = previous_id
                        self._follow_system_default = previous_follow
                    self._perform_hot_swap(
                        target_device_id=previous_id,
                        friendly_name=previous_name,
                        refresh_portaudio=False,
                    )
                    return
            else:
                with self._lock:
                    self._device_id = device_id

        with self._lock:
            self._follow_system_default = new_follow
            if not new_follow:
                self._endpoint_id = None

        if new_follow:
            if running and swap_ok:
                initial = self._safe_probe()
                if initial is not None:
                    with self._lock:
                        self._endpoint_id = initial[0]
                        self._active_device_name = initial[1]
            if running:
                self._start_device_watcher()
        else:
            self._stop_device_watcher()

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
                current_speed=(
                    self._speed_controller.current_speed
                    if self._speed_controller.enabled
                    else self._fixed_speed
                ),
                chunks_enqueued=self._chunks_enqueued,
                chunks_played=self._chunks_played,
                samples_played=self._samples_played,
                dropped_samples=self._dropped_samples,
                output_underflows=self._output_underflows,
                last_error=self._last_error,
                active_device_name=self._active_device_name,
                device_swaps=self._device_swaps,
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
            self._prebuffering = False
            self._prebuffer_waited_samples = 0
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
        gate: list[int] | None = None,
    ) -> None:
        """PortAudio callback: FIFO drain only — never blocking work.

        ``gate`` is the per-stream generation token. After a hot swap the old
        stream's gate is stale, so its callback outputs silence and never touches
        the FIFO while the replacement stream drains it.
        """
        try:
            if status is not None and getattr(status, "output_underflow", False):
                with self._lock:
                    self._output_underflows += 1

            block = np.zeros(int(frames), dtype=np.float32)
            started = False
            stopped = False
            with self._lock:
                active = gate is None or gate[0] == self._stream_generation
                copied = 0
                if active and self._prebuffering:
                    prebuffer_samples = round(
                        self._playout_prebuffer_seconds * self._active_sr
                    )
                    max_wait_samples = round(
                        self._playout_prebuffer_max_wait_seconds * self._active_sr
                    )
                    if (
                        self._queued_samples >= prebuffer_samples
                        or self._prebuffer_waited_samples >= max_wait_samples
                    ):
                        self._prebuffering = False
                        self._prebuffer_waited_samples = 0
                    else:
                        self._prebuffer_waited_samples += int(frames)
                if active and not self._prebuffering:
                    copied = self._drain_locked(block)
                if active:
                    if copied > 0:
                        self._silent_samples = 0
                        if not self._is_speaking:
                            self._is_speaking = True
                            started = True
                    elif self._is_speaking:
                        self._silent_samples += int(frames)
                        if self._silent_samples >= self._debounce_samples:
                            self._is_speaking = False
                            stopped = True
                    if (
                        not self._is_speaking
                        and not self._prebuffering
                        and self._queued_samples > 0
                    ):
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

    def _make_callback(self, gate: list[int]) -> Callable[..., None]:
        def callback(outdata: Any, frames: int, time_info: Any, status: Any) -> None:
            self._audio_callback(outdata, frames, time_info, status, gate)

        return callback

    def _open_stream(self, sample_rate: int, channels: int, *, gate: list[int]) -> Any:
        stream = self._stream_factory(
            device=self._device_id,
            samplerate=sample_rate,
            channels=channels,
            dtype="float32",
            blocksize=self._blocksize,
            latency="low",
            callback=self._make_callback(gate),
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

    # ------------------------------------------- dynamic default device hot-swap

    def _device_watcher_loop(self) -> None:
        """Poll the Windows default endpoint and hot-swap without losing audio."""
        com_ready = False
        if not self._probe_is_injected:
            try:
                import comtypes

                comtypes.CoInitialize()
                com_ready = True
            except Exception as exc:  # COM unavailable: keep probing with a plain call
                _LOGGER.debug("Device watcher COM init failed: %s", exc)
        try:
            initial = self._safe_probe()
            if initial is not None:
                with self._lock:
                    if self._endpoint_id is None:
                        self._endpoint_id = initial[0]
                        self._active_device_name = initial[1]
            while not self._watcher_stop.wait(self._default_endpoint_poll_s):
                with self._lock:
                    wanted = self._running and self._follow_system_default
                if not wanted:
                    continue
                endpoint = self._safe_probe()
                if endpoint is None:
                    continue
                endpoint_id, friendly_name = endpoint
                with self._lock:
                    current = self._endpoint_id
                if endpoint_id == current:
                    continue
                self._hot_swap_default(endpoint_id, friendly_name)
        finally:
            if com_ready:
                with contextlib.suppress(Exception):
                    import comtypes

                    comtypes.CoUninitialize()

    def _hot_swap_default(self, endpoint_id: str, friendly_name: str) -> None:
        """Swap to the new Windows default; retry on the next poll when it fails."""
        with self._device_lock:
            with self._lock:
                if not (self._running and self._follow_system_default):
                    return
            swapped = self._perform_hot_swap(
                target_device_id=None,
                friendly_name=friendly_name,
                refresh_portaudio=True,
            )
            if swapped:
                with self._lock:
                    self._endpoint_id = endpoint_id
                    self._active_device_name = friendly_name

    def _perform_hot_swap(
        self,
        *,
        target_device_id: int | None,
        friendly_name: str,
        refresh_portaudio: bool,
    ) -> bool:
        """Reopen the output stream while preserving every unplayed FIFO sample.

        The caller must hold ``_device_lock``. When the new device is already
        enumerated by PortAudio the replacement stream is constructed *while the
        old one keeps playing*; the old stream is then aborted and the new one
        starts, so the audible gap excludes the ~100 ms device-open cost. A newly
        plugged endpoint that PortAudio cannot see yet falls back to the
        close-then-refresh-then-open path. Any failure restores the previous FIFO
        byte-for-byte so the next watcher poll can retry without losing speech.
        """
        with self._lock:
            if not self._running:
                return False
            old_device_id = self._device_id
            old_sr = self._active_sr
            old_channels = self._active_channels

        open_device_id = target_device_id
        info_device_id = target_device_id
        if refresh_portaudio and target_device_id is None and not self._probe_is_injected:
            resolved = self._find_output_device_by_name(friendly_name)
            if resolved is not None:
                open_device_id = resolved
                info_device_id = resolved
                refresh_portaudio = False
        info = self._device_info_for(info_device_id)

        prepared: tuple[Any, int, int] | None = None
        if not refresh_portaudio:
            prepared = self._prepare_stream(open_device_id, info)

        if prepared is None:
            return self._hot_swap_close_first(
                target_device_id=target_device_id,
                friendly_name=friendly_name,
                info_device_id=info_device_id,
                refresh_portaudio=refresh_portaudio,
                old_device_id=old_device_id,
                old_sr=old_sr,
                old_channels=old_channels,
            )

        stream, rate, channels, gate = prepared
        gap_started = time.perf_counter()
        new_generation = self._stream_generation + 1
        with self._lock:
            old_stream = self._stream
            self._stream = None
            old_fifo = list(self._fifo)
            old_offset = self._fifo_offset
            old_queued = self._queued_samples
            self._stream_generation = new_generation
            self._active_sr = rate
            self._active_channels = channels
            self._debounce_samples = max(
                1, round(rate * self._idle_debounce_ms / 1000.0)
            )
            self._retarget_fifo_locked(old_fifo, old_offset, old_sr, rate)
            gate[0] = new_generation
        try:
            stream.start()
        except Exception as exc:
            with contextlib.suppress(Exception):
                stream.close()
            with self._lock:
                self._stream_generation = new_generation - 1
                self._active_sr = old_sr
                self._active_channels = old_channels
                self._debounce_samples = max(
                    1, round(old_sr * self._idle_debounce_ms / 1000.0)
                )
                self._device_id = old_device_id
                self._restore_fifo_locked(old_fifo, old_offset, old_queued)
                self._stream = old_stream
            self._record_error(f"Output hot-swap to {friendly_name!r} failed: {exc}")
            return False

        self._dispose_stream(old_stream, defer_close=True)
        self._last_swap_gap_ms = (time.perf_counter() - gap_started) * 1000.0
        self._finish_hot_swap(stream, target_device_id, friendly_name, rate, channels)
        return True

    def _hot_swap_close_first(
        self,
        *,
        target_device_id: int | None,
        friendly_name: str,
        info_device_id: int | None,
        refresh_portaudio: bool,
        old_device_id: int | None,
        old_sr: int,
        old_channels: int,
    ) -> bool:
        """Fallback: close the old stream before refreshing/opening the new one."""
        gap_started = time.perf_counter()
        new_generation = self._stream_generation + 1
        with self._lock:
            old_stream = self._stream
            self._stream = None
            old_fifo = list(self._fifo)
            old_offset = self._fifo_offset
            old_queued = self._queued_samples
            self._stream_generation = new_generation
        self._dispose_stream(old_stream)
        if refresh_portaudio:
            self._join_pending_closes()
            try:
                self._portaudio_refresher()
            except Exception as exc:
                self._record_error(f"PortAudio device refresh failed: {exc}")

        info = self._device_info_for(info_device_id)
        last_error: Exception | None = None
        for rate, channels in self._attempt_formats(info):
            stream: Any | None = None
            gate = [0]
            try:
                stream = self._stream_factory(
                    device=target_device_id,
                    samplerate=rate,
                    channels=channels,
                    dtype="float32",
                    blocksize=self._blocksize,
                    latency="low",
                    callback=self._make_callback(gate),
                )
                with self._lock:
                    self._active_sr = rate
                    self._active_channels = channels
                    self._debounce_samples = max(
                        1, round(rate * self._idle_debounce_ms / 1000.0)
                    )
                    self._retarget_fifo_locked(old_fifo, old_offset, old_sr, rate)
                    gate[0] = new_generation
                stream.start()
            except Exception as exc:
                last_error = exc
                if stream is not None:
                    with contextlib.suppress(Exception):
                        stream.close()
                with self._lock:
                    self._active_sr = old_sr
                    self._active_channels = old_channels
                    self._debounce_samples = max(
                        1, round(old_sr * self._idle_debounce_ms / 1000.0)
                    )
                    self._restore_fifo_locked(old_fifo, old_offset, old_queued)
                continue

            self._last_swap_gap_ms = (time.perf_counter() - gap_started) * 1000.0
            self._finish_hot_swap(stream, target_device_id, friendly_name, rate, channels)
            return True

        with self._lock:
            self._active_sr = old_sr
            self._active_channels = old_channels
            self._debounce_samples = max(
                1, round(old_sr * self._idle_debounce_ms / 1000.0)
            )
            self._device_id = old_device_id
            self._restore_fifo_locked(old_fifo, old_offset, old_queued)
        self._record_error(f"Output hot-swap to {friendly_name!r} failed: {last_error}")
        return False

    def _prepare_stream(
        self, device_id: int | None, info: Mapping[str, Any]
    ) -> tuple[Any, int, int, list[int]] | None:
        """Construct (but do not start) the replacement stream while audio plays."""
        for rate, channels in self._attempt_formats(info):
            gate = [0]
            try:
                stream = self._stream_factory(
                    device=device_id,
                    samplerate=rate,
                    channels=channels,
                    dtype="float32",
                    blocksize=self._blocksize,
                    latency="low",
                    callback=self._make_callback(gate),
                )
            except Exception as exc:
                _LOGGER.debug("Replacement stream at %d Hz failed: %s", rate, exc)
                continue
            return (stream, rate, channels, gate)
        return None

    def _finish_hot_swap(
        self,
        stream: Any,
        target_device_id: int | None,
        friendly_name: str,
        rate: int,
        channels: int,
    ) -> None:
        with self._lock:
            self._stream = stream
            self._device_id = target_device_id
            self._active_device_name = friendly_name
            self._device_swaps += 1
            self._last_error = None
        self._notify_device_changed(friendly_name)
        _LOGGER.info(
            "Headphone output hot-swapped to %r (%d Hz, %d ch)",
            friendly_name,
            rate,
            channels,
        )

    def _dispose_stream(self, stream: Any | None, *, defer_close: bool = False) -> None:
        if stream is None:
            return
        aborter = getattr(stream, "abort", None)
        if callable(aborter):
            with contextlib.suppress(Exception):
                aborter()
        else:
            with contextlib.suppress(Exception):
                stream.stop()
        if not defer_close:
            with contextlib.suppress(Exception):
                stream.close()
            return
        closer = threading.Thread(
            target=self._close_stream_safely,
            args=(stream,),
            name="playback-stream-closer",
            daemon=True,
        )
        with self._lock:
            self._pending_closes = [t for t in self._pending_closes if t.is_alive()]
            self._pending_closes.append(closer)
        closer.start()

    @staticmethod
    def _close_stream_safely(stream: Any) -> None:
        with contextlib.suppress(Exception):
            stream.close()

    def _join_pending_closes(self) -> None:
        with self._lock:
            pending = list(self._pending_closes)
            self._pending_closes.clear()
        for thread in pending:
            if thread is not threading.current_thread():
                thread.join(timeout=_DEVICE_WATCHER_JOIN_TIMEOUT_S)

    def _retarget_fifo_locked(
        self,
        old_fifo: list[np.ndarray],
        old_offset: int,
        old_sr: int,
        new_sr: int,
    ) -> None:
        """Resample queued mono PCM to ``new_sr`` and reset the playhead.

        The FIFO stores mono blocks; the PortAudio callback duplicates them into
        the device channel count, so a 1 -> 2 channel change needs no data
        conversion, only a new stream format.
        """
        chunks: list[np.ndarray] = []
        if old_fifo:
            first = old_fifo[0]
            remaining = first[old_offset:] if old_offset else first
            if remaining.size:
                chunks.append(remaining)
            chunks.extend(chunk for chunk in old_fifo[1:] if chunk.size)
        if old_sr != new_sr and chunks:
            divisor = math.gcd(int(old_sr), int(new_sr))
            up = int(new_sr) // divisor
            down = int(old_sr) // divisor
            chunks = [
                np.ascontiguousarray(
                    resample_poly(chunk.astype(np.float64), up, down).astype(np.float32)
                )
                for chunk in chunks
            ]
        self._fifo = deque(chunks)
        self._fifo_offset = 0
        self._queued_samples = sum(int(chunk.size) for chunk in chunks)
        self._silent_samples = 0
        if old_sr != new_sr and self._queued_samples > 0:
            self._apply_head_fade_in_locked()

    def _restore_fifo_locked(
        self,
        old_fifo: list[np.ndarray],
        old_offset: int,
        old_queued: int,
    ) -> None:
        """Restore the pre-swap FIFO references byte-for-byte after a failure."""
        self._fifo = deque(old_fifo)
        self._fifo_offset = old_offset
        self._queued_samples = old_queued
        self._silent_samples = 0

    def _attempt_formats(self, info: Mapping[str, Any]) -> list[tuple[int, int]]:
        """Device-native ``(sample_rate, channels)`` candidates, best first."""
        native_rate = self._positive_int(
            info.get("default_samplerate"), _DEFAULT_FALLBACK_RATE_HZ
        )
        device_channels = self._positive_int(info.get("max_output_channels"), 1)
        out_channels = max(
            1, min(self._requested_channels, device_channels, _MAX_OUTPUT_CHANNELS)
        )
        preferred = self._preferred_sample_rate or native_rate
        attempts: list[tuple[int, int]] = []
        for candidate in (
            (preferred, out_channels),
            (native_rate, out_channels),
            (native_rate, max(1, min(device_channels, _MAX_OUTPUT_CHANNELS))),
        ):
            if candidate not in attempts:
                attempts.append(candidate)
        return attempts

    def _device_info_for(self, device_id: int | None) -> Mapping[str, Any]:
        try:
            info = self._device_info_fn(device_id)
        except Exception as exc:
            self._record_error(f"Headphone device query failed: {exc}")
            return {}
        return info or {}

    @staticmethod
    def _find_output_device_by_name(friendly_name: str) -> int | None:
        """Resolve a Windows friendly name to a PortAudio index already enumerated."""
        target = friendly_name.strip().casefold()
        if not target:
            return None
        try:
            import sounddevice

            for index, info in enumerate(sounddevice.query_devices()):
                if int(info.get("max_output_channels", 0)) <= 0:
                    continue
                if str(info.get("name", "")).strip().casefold() == target:
                    return index
        except Exception as exc:  # PortAudio not ready: fall back to a refresh
            _LOGGER.debug("PortAudio device lookup failed: %s", exc)
        return None

    def _friendly_name_for(self, device_id: int | None) -> str:
        if device_id is None:
            endpoint = self._safe_probe()
            if endpoint is not None:
                return endpoint[1]
            return "Windows default output"
        info = self._device_info_for(device_id)
        name = info.get("name")
        return str(name) if name else f"device {device_id}"

    def _safe_probe(self) -> DefaultEndpoint | None:
        try:
            result = self._default_endpoint_probe()
        except Exception as exc:
            _LOGGER.debug("Default endpoint probe failed: %s", exc)
            return None
        if not result:
            return None
        endpoint_id, friendly_name = result
        if not endpoint_id:
            return None
        return (str(endpoint_id), str(friendly_name or endpoint_id))

    def _start_device_watcher(self) -> None:
        with self._lock:
            if not (self._running and self._follow_system_default):
                return
            existing = self._watcher_thread
            if existing is not None and existing.is_alive():
                return
            self._watcher_stop.clear()
            watcher = threading.Thread(
                target=self._device_watcher_loop,
                name="playback-device-watcher",
                daemon=True,
            )
            self._watcher_thread = watcher
        watcher.start()

    def _stop_device_watcher(self) -> None:
        with self._lock:
            watcher = self._watcher_thread
            self._watcher_thread = None
            self._watcher_stop.set()
        if watcher is not None and watcher is not threading.current_thread():
            watcher.join(timeout=_DEVICE_WATCHER_JOIN_TIMEOUT_S)

    def _notify_device_changed(self, friendly_name: str) -> None:
        callback = self._on_device_changed
        if callback is None:
            return
        try:
            callback(friendly_name)
        except Exception as exc:
            _LOGGER.debug("on_device_changed callback failed: %s", exc)

    def _device_info(self) -> Mapping[str, Any]:
        return self._device_info_for(self._device_id)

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

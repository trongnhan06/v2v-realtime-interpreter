"""Thread-safe 16 kHz / 32 ms audio ring buffer plus PCM and resampling helpers.

The capture side of the Sidecar (WASAPI loopback, microphone or browser tab)
pushes raw device audio into :class:`AudioRingBuffer`; the VAD / ASR side pulls
contiguous ``512``-sample (``32 ms``) frames out of it. The buffer has a fixed,
pre-allocated footprint, never blocks the producer and keeps a rolling
pre-speech history for Silero VAD v5.

All conversions funnel onto the frozen pipeline format: mono ``float32`` at
``16 000 Hz`` in ``[-1.0, 1.0]``.
"""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass
from typing import Final

import numpy as np
from scipy.signal import resample_poly

TARGET_SAMPLE_RATE_HZ: Final[int] = 16_000
FRAME_SAMPLES: Final[int] = 512
MIN_CAPACITY_FRAMES: Final[int] = 16
SILENCE_DBFS: Final[float] = -120.0
DEFAULT_PRE_SPEECH_MS: Final[int] = 256

_PCM16_FULL_SCALE: Final[float] = 32768.0
_PCM16_MAX_VALUE: Final[float] = 32767.0
_SILENCE_RMS: Final[float] = 1e-6


def pcm16_bytes_to_float32(data: bytes | bytearray | memoryview) -> np.ndarray:
    """Decode little-endian ``int16`` PCM bytes into a 1-D ``float32`` array in ``[-1, 1)``.

    An odd number of bytes cannot be valid PCM16 and raises :class:`ValueError`;
    empty input yields an empty array so callers can push silence safely.
    """
    view = memoryview(data)
    if view.ndim != 1 or view.format != "B":
        view = memoryview(view.tobytes())
    if view.nbytes % 2 != 0:
        raise ValueError(f"PCM16 payload must have an even byte length, got {view.nbytes}")
    if view.nbytes == 0:
        return np.empty(0, dtype=np.float32)
    return np.frombuffer(view, dtype="<i2").astype(np.float32) / _PCM16_FULL_SCALE


def float32_to_pcm16_bytes(samples: np.ndarray) -> bytes:
    """Encode 1-D finite ``float32`` samples in ``[-1, 1]`` as clipped PCM16LE bytes.

    Non-finite values (``NaN`` / ``inf``) are a producer bug and raise
    :class:`ValueError` instead of being silently written to the wire.
    """
    array = np.asarray(samples, dtype=np.float32)
    if array.ndim != 1:
        raise ValueError(f"expected a 1-D sample array, got shape {array.shape}")
    if array.size and not np.all(np.isfinite(array)):
        raise ValueError("samples contain NaN or infinite values")
    scaled = np.clip(array, -1.0, 1.0) * _PCM16_FULL_SCALE
    clipped = np.clip(scaled, -_PCM16_FULL_SCALE, _PCM16_MAX_VALUE)
    return clipped.astype("<i2").tobytes()


def compute_rms_dbfs(samples: np.ndarray) -> float:
    """Return the RMS level of ``samples`` in dBFS (``-120.0`` for silence)."""
    array = np.asarray(samples, dtype=np.float64)
    if array.size == 0:
        return SILENCE_DBFS
    rms = float(np.sqrt(np.mean(np.square(array))))
    if not math.isfinite(rms) or rms <= _SILENCE_RMS:
        return SILENCE_DBFS
    return min(20.0 * math.log10(rms), 0.0)


def normalize_to_mono_16k(
    samples: np.ndarray,
    *,
    input_sample_rate: int,
    input_channels: int = 1,
) -> np.ndarray:
    """Downmix ``samples`` to mono and resample them to 16 kHz.

    Accepts 1-D mono arrays, 1-D interleaved arrays when ``input_channels > 1``
    and 2-D ``(frames, input_channels)`` arrays. Multi-channel audio is averaged
    (never summed) to avoid clipping; ``int16`` input is scaled by ``1 / 32768``.
    Resampling uses polyphase anti-aliasing, so non-16 kHz device rates fold
    cleanly onto the frozen pipeline rate.
    """
    if input_sample_rate <= 0:
        raise ValueError(f"input_sample_rate must be positive, got {input_sample_rate}")
    if input_channels < 1:
        raise ValueError(f"input_channels must be >= 1, got {input_channels}")

    array = np.asarray(samples)
    if array.size == 0:
        return np.empty(0, dtype=np.float32)
    if array.dtype == np.int16:
        array = array.astype(np.float32) / _PCM16_FULL_SCALE
    else:
        array = array.astype(np.float32, copy=False)
    if not np.all(np.isfinite(array)):
        raise ValueError("samples contain NaN or infinite values")

    if array.ndim == 1:
        if input_channels == 1:
            mono = array
        else:
            if array.size % input_channels != 0:
                raise ValueError(
                    f"interleaved input of {array.size} samples is not divisible "
                    f"by {input_channels} channels"
                )
            mono = array.reshape(-1, input_channels).mean(axis=1, dtype=np.float64)
    elif array.ndim == 2:
        if array.shape[1] != input_channels:
            raise ValueError(
                f"expected {input_channels} channels, got shape {array.shape}"
            )
        mono = array.mean(axis=1, dtype=np.float64)
    else:
        raise ValueError(f"expected a 1-D or 2-D sample array, got {array.ndim}-D")

    output = np.asarray(mono, dtype=np.float32)
    if input_sample_rate != TARGET_SAMPLE_RATE_HZ:
        divisor = math.gcd(TARGET_SAMPLE_RATE_HZ, input_sample_rate)
        up = TARGET_SAMPLE_RATE_HZ // divisor
        down = input_sample_rate // divisor
        output = resample_poly(output, up, down).astype(np.float32)

    return np.ascontiguousarray(np.clip(output, -1.0, 1.0), dtype=np.float32)


@dataclass(frozen=True, slots=True)
class AudioFrame:
    """One immutable ``32 ms`` frame handed to the consumer.

    ``samples`` is an independent copy, so a consumer may keep the frame while
    the producer keeps writing into the ring.
    """

    samples: np.ndarray
    sequence: int
    timestamp_s: float
    rms_dbfs: float


@dataclass(frozen=True, slots=True)
class RingBufferStats:
    """Point-in-time snapshot of a :class:`AudioRingBuffer`."""

    buffered_samples: int
    buffered_ms: float
    capacity_samples: int
    total_samples_written: int
    total_frames_emitted: int
    dropped_samples: int
    overflow_events: int
    closed: bool


class AudioRingBuffer:
    """Bounded, fixed-memory, multi-producer/multi-consumer audio ring buffer.

    The producer never waits: when the buffer is full the oldest unread samples
    are overwritten and accounted in :meth:`stats`. Readers block on an
    internal :class:`threading.Condition` until a full frame is available, the
    buffer closes or their timeout elapses.
    """

    def __init__(
        self,
        capacity_seconds: float = 30.0,
        *,
        frame_samples: int = FRAME_SAMPLES,
        sample_rate_hz: int = TARGET_SAMPLE_RATE_HZ,
    ) -> None:
        if not math.isfinite(capacity_seconds) or capacity_seconds <= 0.0:
            raise ValueError(f"capacity_seconds must be positive, got {capacity_seconds}")
        if frame_samples != FRAME_SAMPLES:
            raise ValueError(f"frame_samples must be exactly {FRAME_SAMPLES}, got {frame_samples}")
        if sample_rate_hz != TARGET_SAMPLE_RATE_HZ:
            raise ValueError(
                f"sample_rate_hz must be exactly {TARGET_SAMPLE_RATE_HZ}, got {sample_rate_hz}"
            )
        capacity_samples = int(round(capacity_seconds * sample_rate_hz))
        if capacity_samples < frame_samples * MIN_CAPACITY_FRAMES:
            raise ValueError(
                f"capacity of {capacity_samples} samples is below the minimum of "
                f"{frame_samples * MIN_CAPACITY_FRAMES} samples"
            )

        self._capacity = capacity_samples
        self._frame_samples = frame_samples
        self._sample_rate = sample_rate_hz
        self._ring = np.zeros(capacity_samples, dtype=np.float32)
        self._write_pos = 0
        self._read_pos = 0
        self._unread = 0
        self._total_written = 0
        self._frames_emitted = 0
        self._dropped_samples = 0
        self._overflow_events = 0
        self._closed = False
        self._cond = threading.Condition(threading.Lock())

    @property
    def capacity_samples(self) -> int:
        """Number of samples the ring can hold."""
        return self._capacity

    @property
    def frame_samples(self) -> int:
        """Samples per emitted frame (always ``512``)."""
        return self._frame_samples

    @property
    def sample_rate_hz(self) -> int:
        """Sample rate of the ring (always ``16 000``)."""
        return self._sample_rate

    @property
    def closed(self) -> bool:
        """Whether :meth:`close` has been called."""
        return self._closed

    def push_float32(
        self,
        samples: np.ndarray,
        *,
        input_sample_rate: int = TARGET_SAMPLE_RATE_HZ,
        input_channels: int = 1,
    ) -> int:
        """Normalize and append ``samples``; return how many 16 kHz samples were stored.

        Normalization runs outside the lock so the producer only holds it for a
        vectorized ``memcpy``. A closed buffer accepts nothing and returns ``0``.
        """
        if self._closed:
            return 0
        chunk = normalize_to_mono_16k(
            samples,
            input_sample_rate=input_sample_rate,
            input_channels=input_channels,
        )
        count = int(chunk.size)
        if count == 0:
            return 0

        with self._cond:
            if self._closed:
                return 0
            if count > self._capacity:
                self._dropped_samples += count - self._capacity
                self._overflow_events += 1
                chunk = chunk[-self._capacity :]
                count = self._capacity

            self._write_chunk(chunk)
            self._unread += count
            self._total_written += count
            if self._unread > self._capacity:
                overflow = self._unread - self._capacity
                self._dropped_samples += overflow
                self._overflow_events += 1
                self._unread = self._capacity
            self._read_pos = (self._write_pos - self._unread) % self._capacity
            if self._unread >= self._frame_samples:
                self._cond.notify_all()
            return count

    def push_pcm16_bytes(
        self,
        data: bytes | bytearray | memoryview,
        *,
        input_sample_rate: int = TARGET_SAMPLE_RATE_HZ,
        input_channels: int = 1,
    ) -> int:
        """Decode PCM16LE ``data`` and append it like :meth:`push_float32`."""
        if self._closed:
            return 0
        return self.push_float32(
            pcm16_bytes_to_float32(data),
            input_sample_rate=input_sample_rate,
            input_channels=input_channels,
        )

    def read_frame(self, timeout_s: float | None = 0.1) -> AudioFrame | None:
        """Pop the next ``512``-sample frame, or ``None`` on timeout / closure.

        ``timeout_s=None`` blocks until a frame is available or the buffer
        closes, so a reader thread always wakes up on shutdown.
        """
        deadline = None if timeout_s is None else time.monotonic() + max(timeout_s, 0.0)
        with self._cond:
            while self._unread < self._frame_samples and not self._closed:
                if deadline is None:
                    self._cond.wait()
                    continue
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    break
                self._cond.wait(remaining)
            if self._unread < self._frame_samples:
                return None

            samples = self._copy_segment(self._read_pos, self._frame_samples)
            self._read_pos = (self._read_pos + self._frame_samples) % self._capacity
            self._unread -= self._frame_samples
            self._frames_emitted += 1
            sequence = self._frames_emitted - 1

        return AudioFrame(
            samples=samples,
            sequence=sequence,
            timestamp_s=time.monotonic(),
            rms_dbfs=compute_rms_dbfs(samples),
        )

    def try_read_frame(self) -> AudioFrame | None:
        """Non-blocking :meth:`read_frame`."""
        return self.read_frame(timeout_s=0.0)

    def read_pre_speech(self, duration_ms: int = DEFAULT_PRE_SPEECH_MS) -> np.ndarray:
        """Return the newest ``duration_ms`` of audio without consuming any frame.

        The result is capped by the buffer capacity and by what has actually
        been written since the last :meth:`clear`.
        """
        if duration_ms <= 0:
            raise ValueError(f"duration_ms must be positive, got {duration_ms}")
        requested = round(duration_ms * self._sample_rate / 1000)
        with self._cond:
            want = min(requested, self._total_written, self._capacity)
            if want <= 0:
                return np.empty(0, dtype=np.float32)
            start = (self._write_pos - want) % self._capacity
            return self._copy_segment(start, want)

    def clear(self) -> None:
        """Drop all buffered audio and restart the write cursor.

        Cumulative counters (``total_samples_written``, ``total_frames_emitted``,
        ``dropped_samples``, ``overflow_events``) are intentionally preserved so
        long-running telemetry keeps the history of the session.
        """
        with self._cond:
            self._write_pos = 0
            self._read_pos = 0
            self._unread = 0
            self._total_written = 0

    def close(self) -> None:
        """Close the buffer and wake every blocked reader; idempotent."""
        with self._cond:
            if self._closed:
                return
            self._closed = True
            self._cond.notify_all()

    def stats(self) -> RingBufferStats:
        """Return a consistent snapshot taken under the buffer lock."""
        with self._cond:
            return RingBufferStats(
                buffered_samples=self._unread,
                buffered_ms=self._unread * 1000.0 / self._sample_rate,
                capacity_samples=self._capacity,
                total_samples_written=self._total_written,
                total_frames_emitted=self._frames_emitted,
                dropped_samples=self._dropped_samples,
                overflow_events=self._overflow_events,
                closed=self._closed,
            )

    def _write_chunk(self, chunk: np.ndarray) -> None:
        count = int(chunk.size)
        first = min(count, self._capacity - self._write_pos)
        self._ring[self._write_pos : self._write_pos + first] = chunk[:first]
        if count > first:
            self._ring[: count - first] = chunk[first:]
        self._write_pos = (self._write_pos + count) % self._capacity

    def _copy_segment(self, start: int, count: int) -> np.ndarray:
        result = np.empty(count, dtype=np.float32)
        first = min(count, self._capacity - start)
        result[:first] = self._ring[start : start + first]
        if count > first:
            result[first:] = self._ring[: count - first]
        return result

"""Real-time CPU active noise suppression for physical microphones (``0 MB`` VRAM).

Physical microphones in meeting rooms pick up stationary background noise
(air-conditioning hum, laptop fan, projector whine, 50/60 Hz mains rumble)
before Silero VAD v5 ever scores the frame. This module provides a pure
NumPy/SciPy streaming denoiser operating directly on the frozen ``16 kHz`` /
``512``-sample (``32 ms``) pipeline frames:

1. Stateful 2nd-order Butterworth high-pass filter at ``85 Hz`` (removes DC
   offset, AC mains hum and desk rumble without affecting vocal fundamentals).
2. Continuous 50% overlap-add Hann-windowed STFT (COLA exact reconstruction)
   with minimum-controlled recursive noise-floor estimation and temporally
   smoothed Wiener gain (fast speech-onset attack, smooth decay, ``-18 dB``
   floor to prevent musical-noise artifacts).

Runs strictly on CPU in ``< 0.5 ms`` per ``32 ms`` frame (``0 MB`` VRAM) and is
bypassed completely for clean digital sources (WASAPI loopback, browser tab).
"""

from __future__ import annotations

import math
import threading
from typing import Final

import numpy as np
from scipy.signal import butter, sosfilt, sosfilt_zi

from app.audio.ring_buffer import FRAME_SAMPLES, TARGET_SAMPLE_RATE_HZ

DEFAULT_HIGHPASS_HZ: Final[float] = 85.0
DEFAULT_GAIN_FLOOR: Final[float] = 0.12
DEFAULT_OVERSUBTRACTION: Final[float] = 1.4
_HOP_SAMPLES: Final[int] = FRAME_SAMPLES // 2
_NOISE_TRACK_ALPHA: Final[float] = 0.08
_NOISE_DECAY_ALPHA: Final[float] = 0.25
_NOISE_UPDATE_RATIO: Final[float] = 2.2
_GAIN_ATTACK_ALPHA: Final[float] = 0.70
_GAIN_RELEASE_ALPHA: Final[float] = 0.35
_EPSILON: Final[float] = 1e-10
_INIT_CALIBRATION_HOPS: Final[int] = 4


class StreamingMicNoiseSuppressor:
    """Stateful, thread-safe CPU denoiser for ``16 kHz`` / ``512``-sample frames."""

    def __init__(
        self,
        *,
        sample_rate_hz: int = TARGET_SAMPLE_RATE_HZ,
        frame_samples: int = FRAME_SAMPLES,
        highpass_hz: float = DEFAULT_HIGHPASS_HZ,
        gain_floor: float = DEFAULT_GAIN_FLOOR,
        oversubtraction: float = DEFAULT_OVERSUBTRACTION,
    ) -> None:
        if sample_rate_hz != TARGET_SAMPLE_RATE_HZ:
            raise ValueError(
                f"sample_rate_hz must be {TARGET_SAMPLE_RATE_HZ}, got {sample_rate_hz!r}"
            )
        if frame_samples != FRAME_SAMPLES:
            raise ValueError(
                f"frame_samples must be {FRAME_SAMPLES}, got {frame_samples!r}"
            )
        if not 10.0 <= highpass_hz < sample_rate_hz / 2.0:
            raise ValueError(f"highpass_hz out of range: {highpass_hz!r}")
        if not 0.01 <= gain_floor <= 1.0:
            raise ValueError(f"gain_floor must be in [0.01, 1.0], got {gain_floor!r}")
        if not 0.0 <= oversubtraction <= 5.0:
            raise ValueError(
                f"oversubtraction must be in [0.0, 5.0], got {oversubtraction!r}"
            )

        self._sample_rate_hz = int(sample_rate_hz)
        self._frame_samples = int(frame_samples)
        self._gain_floor = float(gain_floor)
        self._oversubtraction = float(oversubtraction)

        self._sos = butter(
            2,
            highpass_hz / (0.5 * self._sample_rate_hz),
            btype="highpass",
            output="sos",
        )
        self._base_zi = sosfilt_zi(self._sos) * 0.0
        # Periodic Hann window satisfies exact 50% overlap-add (COLA = 1.0).
        self._window = np.hanning(self._frame_samples + 1)[:-1].astype(np.float64)
        self._bins = self._frame_samples // 2 + 1
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        """Reset filter state and noise-floor estimate for a fresh session."""
        with self._lock:
            self._zi = self._base_zi.copy()
            self._prev_half = np.zeros(_HOP_SAMPLES, dtype=np.float64)
            self._ola_tail = np.zeros(_HOP_SAMPLES, dtype=np.float64)
            self._noise_psd: np.ndarray | None = None
            self._prev_gain = np.ones(self._bins, dtype=np.float64)
            self._hops_seen = 0

    def process_frame(self, samples: np.ndarray) -> np.ndarray:
        """Denoise one ``512``-sample ``float32`` frame and return a clean copy."""
        array = np.asarray(samples, dtype=np.float64).reshape(-1)
        if array.size != self._frame_samples:
            raise ValueError(
                f"Expected {self._frame_samples} samples, got {array.size}"
            )
        if not np.all(np.isfinite(array)):
            raise ValueError("Audio frame contains NaN or infinite samples")

        with self._lock:
            filtered, self._zi = sosfilt(self._sos, array, zi=self._zi)
            hop1 = np.concatenate((self._prev_half, filtered[:_HOP_SAMPLES]))
            hop2 = filtered

            out_first = self._process_hop_locked(hop1)
            out_second = self._process_hop_locked(hop2)
            self._prev_half = filtered[_HOP_SAMPLES:].copy()

            combined = np.concatenate((out_first, out_second))
        return np.ascontiguousarray(np.clip(combined, -1.0, 1.0), dtype=np.float32)

    def _process_hop_locked(self, window_samples: np.ndarray) -> np.ndarray:
        """Run one 512-pt Hann STFT Wiener step and return the next 256-sample hop."""
        windowed = window_samples * self._window
        spectrum = np.fft.rfft(windowed)
        power = (spectrum.real * spectrum.real) + (spectrum.imag * spectrum.imag)
        self._hops_seen += 1

        if self._noise_psd is None:
            self._noise_psd = np.maximum(power.copy(), _EPSILON)
        elif self._hops_seen <= _INIT_CALIBRATION_HOPS:
            self._noise_psd = 0.65 * self._noise_psd + 0.35 * power
        else:
            below_floor = power < self._noise_psd
            stationary = power <= (_NOISE_UPDATE_RATIO * self._noise_psd)
            updated = self._noise_psd.copy()
            updated = np.where(
                below_floor,
                (1.0 - _NOISE_DECAY_ALPHA) * updated + _NOISE_DECAY_ALPHA * power,
                np.where(
                    stationary,
                    (1.0 - _NOISE_TRACK_ALPHA) * updated + _NOISE_TRACK_ALPHA * power,
                    updated,
                ),
            )
            self._noise_psd = np.maximum(updated, _EPSILON)

        gamma = power / np.maximum(self._noise_psd, _EPSILON)
        raw_gain = np.maximum(
            self._gain_floor,
            (gamma - self._oversubtraction) / np.maximum(gamma, _EPSILON),
        )
        rising = raw_gain > self._prev_gain
        alpha = np.where(rising, _GAIN_ATTACK_ALPHA, _GAIN_RELEASE_ALPHA)
        gain = (1.0 - alpha) * self._prev_gain + alpha * raw_gain
        self._prev_gain = gain

        reconstructed = np.fft.irfft(spectrum * gain, n=self._frame_samples)
        output_hop = self._ola_tail + reconstructed[:_HOP_SAMPLES]
        self._ola_tail = reconstructed[_HOP_SAMPLES:].copy()
        if not math.isfinite(float(np.max(np.abs(output_hop)))):
            return np.zeros(_HOP_SAMPLES, dtype=np.float64)
        return output_hop


__all__ = [
    "DEFAULT_GAIN_FLOOR",
    "DEFAULT_HIGHPASS_HZ",
    "DEFAULT_OVERSUBTRACTION",
    "StreamingMicNoiseSuppressor",
]

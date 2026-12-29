"""CPU-only overlapped speaker separation for the streaming pipeline (``0.00 MB`` VRAM).

:class:`OverlappedSpeechSeparator` turns one VAD segment into clean
single-speaker turns using the CPU analysis from
:mod:`app.pipeline.diarization`:

* **Case A -- clean single speaker:** one turn, original audio untouched.
* **Case B -- sequential interruption:** slices at the detected speaker-change
  ``split_points`` with ``32 ms`` cosine fade edges and attributes each slice.
* **Case C -- simultaneous overlap:** in ``diarize`` mode keeps the segment
  intact and attributes the dominant speaker; in ``focusDominant`` mode runs a
  pure NumPy/SciPy STFT Wiener soft-mask anchored by each speaker's spectral
  envelope, applied **only** on overlap frames, to isolate the dominant or
  pinned ``focusedSpeakerId`` voice before Whisper ASR.

All heavy math is NumPy/SciPy on CPU; pathological inputs (empty, NaN/Inf,
too-short, silent) degrade to finite audio without raising.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import Final

import numpy as np
from scipy.signal import istft, stft

from app.core.schemas import SpeakerSeparationMode
from app.pipeline.diarization import (
    DIARIZATION_SAMPLE_RATE_HZ,
    FRAME_SHIFT_SAMPLES,
    OnlineSpeakerDiarizer,
    OverlapAnalysis,
    PyannoteOverlapDetector,
    normalize_profile,
    rms_dbfs,
    sanitize_mono_audio,
)

_LOGGER: Final[logging.Logger] = logging.getLogger(__name__)

_N_FFT: Final[int] = 512
_HOP: Final[int] = 128
_NO_OVERLAP: Final[int] = _N_FFT - _HOP
_STFT_BINS: Final[int] = _N_FFT // 2 + 1
_MASK_ALPHA: Final[float] = 1.25
_MASK_FLOOR: Final[float] = 0.12
_MASK_CEIL: Final[float] = 1.0
_TEMPORAL_EMA: Final[float] = 0.3
_EDGE_FADE_MS: Final[float] = 32.0
_MIN_SLICE_S: Final[float] = 0.25
_MIN_SLICE_RMS_DBFS: Final[float] = -48.0
_MIN_ANCHOR_S: Final[float] = 0.30
_MIN_CHANNEL_ANCHOR_S: Final[float] = 0.15
_MAX_PEAK: Final[float] = 0.98
_TARGET_RMS_CEIL: Final[float] = 0.25


@dataclass(frozen=True, slots=True)
class SeparatedSpeechTurn:
    """One attributed (and optionally separated) turn emitted by the separator."""

    audio: np.ndarray
    sample_rate_hz: int
    speaker_id: str
    speaker_label: str
    is_overlapping_speech: bool
    overlap_ratio: float
    separation_applied: bool


def _apply_edge_fade(
    samples: np.ndarray, sample_rate_hz: int, fade_ms: float = _EDGE_FADE_MS
) -> np.ndarray:
    """Apply a cosine fade-in/out on both edges so slice boundaries never click."""
    out = samples.astype(np.float32).copy()
    if out.size == 0:
        return out
    fade = min(int(sample_rate_hz * fade_ms / 1000.0), out.size // 2)
    if fade <= 0:
        return out
    ramp = 0.5 * (1.0 - np.cos(np.pi * np.linspace(0.0, 1.0, fade, endpoint=False)))
    ramp = ramp.astype(np.float32)
    out[:fade] *= ramp
    out[-fade:] *= ramp[::-1]
    return out


def _split_at_points(
    samples: np.ndarray,
    sample_rate_hz: int,
    split_points: tuple[int, ...],
) -> list[np.ndarray]:
    """Slice ``samples`` at ``split_points`` and drop micro/silent slices."""
    total = samples.size
    boundaries = sorted({int(point) for point in split_points if 0 < int(point) < total})
    edges = [0, *boundaries, total]
    min_samples = int(sample_rate_hz * _MIN_SLICE_S)
    slices: list[np.ndarray] = []
    for start, end in zip(edges, edges[1:], strict=False):
        if end <= start:
            continue
        piece = samples[start:end]
        if piece.size < min_samples or rms_dbfs(piece) < _MIN_SLICE_RMS_DBFS:
            continue
        slices.append(_apply_edge_fade(piece, sample_rate_hz))
    return slices


def _frame_to_stft_indices(analysis: OverlapAnalysis, stft_frames: int) -> np.ndarray | None:
    probs = analysis.frame_speaker_probs
    if probs is None or probs.ndim != 2 or probs.shape[0] == 0:
        return None
    frame_count = probs.shape[0]
    indices = (np.arange(stft_frames, dtype=np.int64) * _HOP) // FRAME_SHIFT_SAMPLES
    return np.minimum(frame_count - 1, np.maximum(0, indices))


def _stft_overlap_mask(analysis: OverlapAnalysis, stft_frames: int) -> np.ndarray | None:
    """Map pyannote overlap frames onto STFT frame indices."""
    indices = _frame_to_stft_indices(analysis, stft_frames)
    probs = analysis.frame_speaker_probs
    if indices is None or probs is None:
        return None
    py_overlap = (probs >= 0.5).sum(axis=1) >= 2
    if not py_overlap.any():
        return None
    return py_overlap[indices]


def _stft_clean_mask(analysis: OverlapAnalysis, stft_frames: int) -> np.ndarray:
    """Map pyannote clean (single active speaker) frames onto STFT frame indices."""
    indices = _frame_to_stft_indices(analysis, stft_frames)
    probs = analysis.frame_speaker_probs
    if indices is None or probs is None:
        return np.zeros(stft_frames, dtype=bool)
    py_clean = (probs >= 0.5).sum(axis=1) == 1
    if not py_clean.any():
        return np.zeros(stft_frames, dtype=bool)
    return py_clean[indices]


def _extract_anchor_audio(
    samples: np.ndarray,
    analysis: OverlapAnalysis,
    *,
    channel: int | None = None,
) -> np.ndarray:
    """Concatenate the sample blocks belonging to clean single-speaker frames."""
    probs = analysis.frame_speaker_probs
    if probs is None or probs.ndim != 2 or probs.shape[0] == 0:
        return np.zeros(0, dtype=np.float32)
    mask = (probs >= 0.5).sum(axis=1) == 1
    if channel is not None:
        mask &= np.argmax(probs, axis=1) == channel
    blocks: list[np.ndarray] = []
    total = int(samples.size)
    for frame in np.flatnonzero(mask).tolist():
        start = frame * FRAME_SHIFT_SAMPLES
        if start >= total:
            break
        end = min(total, start + FRAME_SHIFT_SAMPLES)
        if end > start:
            blocks.append(samples[start:end])
    if not blocks:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(blocks).astype(np.float32)


def _cosine_score(left: np.ndarray, right: np.ndarray) -> float:
    left_norm = float(np.linalg.norm(left))
    right_norm = float(np.linalg.norm(right))
    if left_norm <= 1e-12 or right_norm <= 1e-12:
        return 0.0
    return float(np.dot(left, right)) / (left_norm * right_norm)


class OverlappedSpeechSeparator:
    """Attribute or isolate speakers from one VAD segment on CPU only."""

    def __init__(self, *, sample_rate_hz: int = DIARIZATION_SAMPLE_RATE_HZ) -> None:
        if int(sample_rate_hz) <= 0:
            raise ValueError(f"sample_rate_hz must be positive, got {sample_rate_hz!r}")
        self._sample_rate_hz = int(sample_rate_hz)

    @property
    def sample_rate_hz(self) -> int:
        return self._sample_rate_hz

    def process_segment(
        self,
        audio: np.ndarray,
        sample_rate_hz: int = DIARIZATION_SAMPLE_RATE_HZ,
        *,
        mode: SpeakerSeparationMode,
        diarizer: OnlineSpeakerDiarizer,
        overlap_detector: PyannoteOverlapDetector,
        focused_speaker_id: str | None = None,
    ) -> list[SeparatedSpeechTurn]:
        """Return one or more attributed (and possibly isolated) turns."""
        samples = sanitize_mono_audio(audio, sample_rate_hz)
        if samples.size == 0:
            return []
        resolved_mode = (
            SpeakerSeparationMode(mode) if mode is not None else SpeakerSeparationMode.OFF
        )
        analysis = overlap_detector.analyze(samples, DIARIZATION_SAMPLE_RATE_HZ)
        if analysis.is_overlapping:
            if resolved_mode is SpeakerSeparationMode.FOCUS_DOMINANT:
                return [
                    self._handle_overlap_focus(
                        samples, diarizer, analysis, focused_speaker_id
                    )
                ]
            return [self._handle_overlap_diarize(samples, diarizer, analysis)]
        if analysis.split_points:
            turns = self._split_case(samples, diarizer, analysis)
            if turns:
                return turns
        attribution = diarizer.assign_speaker(
            samples,
            sample_rate_hz=DIARIZATION_SAMPLE_RATE_HZ,
            is_overlapping=False,
            overlap_ratio=analysis.overlap_ratio,
        )
        return [
            SeparatedSpeechTurn(
                audio=samples.copy(),
                sample_rate_hz=DIARIZATION_SAMPLE_RATE_HZ,
                speaker_id=attribution.speaker_id,
                speaker_label=attribution.speaker_label,
                is_overlapping_speech=False,
                overlap_ratio=analysis.overlap_ratio,
                separation_applied=False,
            )
        ]

    def _split_case(
        self,
        samples: np.ndarray,
        diarizer: OnlineSpeakerDiarizer,
        analysis: OverlapAnalysis,
    ) -> list[SeparatedSpeechTurn]:
        slices = _split_at_points(samples, DIARIZATION_SAMPLE_RATE_HZ, analysis.split_points)
        if not slices:
            return []
        turns: list[SeparatedSpeechTurn] = []
        for piece in slices:
            attribution = diarizer.assign_speaker(
                piece,
                sample_rate_hz=DIARIZATION_SAMPLE_RATE_HZ,
                is_overlapping=False,
                overlap_ratio=analysis.overlap_ratio,
            )
            turns.append(
                SeparatedSpeechTurn(
                    audio=piece,
                    sample_rate_hz=DIARIZATION_SAMPLE_RATE_HZ,
                    speaker_id=attribution.speaker_id,
                    speaker_label=attribution.speaker_label,
                    is_overlapping_speech=False,
                    overlap_ratio=analysis.overlap_ratio,
                    separation_applied=False,
                )
            )
        return turns

    def _handle_overlap_diarize(
        self,
        samples: np.ndarray,
        diarizer: OnlineSpeakerDiarizer,
        analysis: OverlapAnalysis,
    ) -> SeparatedSpeechTurn:
        anchor = _extract_anchor_audio(samples, analysis)
        min_anchor = int(_MIN_ANCHOR_S * DIARIZATION_SAMPLE_RATE_HZ)
        probe = anchor if anchor.size >= min_anchor else samples
        attribution = diarizer.assign_speaker(
            probe,
            sample_rate_hz=DIARIZATION_SAMPLE_RATE_HZ,
            is_overlapping=True,
            overlap_ratio=analysis.overlap_ratio,
        )
        return SeparatedSpeechTurn(
            audio=samples.copy(),
            sample_rate_hz=DIARIZATION_SAMPLE_RATE_HZ,
            speaker_id=attribution.speaker_id,
            speaker_label=attribution.speaker_label,
            is_overlapping_speech=True,
            overlap_ratio=analysis.overlap_ratio,
            separation_applied=False,
        )

    def _resolve_target_speaker(
        self,
        samples: np.ndarray,
        diarizer: OnlineSpeakerDiarizer,
        analysis: OverlapAnalysis,
        focused_speaker_id: str | None,
    ) -> tuple[str, float]:
        if focused_speaker_id and diarizer.has_speaker(focused_speaker_id):
            return focused_speaker_id, 1.0
        probs = analysis.frame_speaker_probs
        dominant_probe: np.ndarray | None = None
        best_energy = -1.0
        min_channel = int(_MIN_CHANNEL_ANCHOR_S * DIARIZATION_SAMPLE_RATE_HZ)
        if probs is not None and probs.ndim == 2 and probs.shape[1] > 0:
            for channel in range(probs.shape[1]):
                anchor = _extract_anchor_audio(samples, analysis, channel=channel)
                if anchor.size < min_channel:
                    continue
                energy = float(np.mean(np.square(anchor.astype(np.float64))))
                if math.isfinite(energy) and energy > best_energy:
                    best_energy = energy
                    dominant_probe = anchor
        min_anchor = int(_MIN_ANCHOR_S * DIARIZATION_SAMPLE_RATE_HZ)
        probe = (
            dominant_probe
            if dominant_probe is not None and dominant_probe.size >= min_anchor
            else samples
        )
        attribution = diarizer.assign_speaker(
            probe,
            sample_rate_hz=DIARIZATION_SAMPLE_RATE_HZ,
            is_overlapping=True,
            overlap_ratio=analysis.overlap_ratio,
        )
        confidence = attribution.confidence
        if attribution.confidence <= 0.0 and diarizer.has_speaker(attribution.speaker_id):
            confidence = 0.5
        return attribution.speaker_id, float(confidence)

    def _handle_overlap_focus(
        self,
        samples: np.ndarray,
        diarizer: OnlineSpeakerDiarizer,
        analysis: OverlapAnalysis,
        focused_speaker_id: str | None,
    ) -> SeparatedSpeechTurn:
        target_id, _confidence = self._resolve_target_speaker(
            samples, diarizer, analysis, focused_speaker_id
        )
        isolated = self.isolate_target_speaker(
            samples,
            DIARIZATION_SAMPLE_RATE_HZ,
            target_speaker_id=target_id,
            analysis=analysis,
            diarizer=diarizer,
        )
        attribution = diarizer.assign_speaker(
            isolated,
            sample_rate_hz=DIARIZATION_SAMPLE_RATE_HZ,
            is_overlapping=True,
            overlap_ratio=analysis.overlap_ratio,
        )
        if focused_speaker_id and diarizer.has_speaker(focused_speaker_id):
            speaker_id = focused_speaker_id
        elif diarizer.has_speaker(attribution.speaker_id):
            speaker_id = attribution.speaker_id
        else:
            speaker_id = target_id
        return SeparatedSpeechTurn(
            audio=isolated,
            sample_rate_hz=DIARIZATION_SAMPLE_RATE_HZ,
            speaker_id=speaker_id,
            speaker_label=diarizer.speaker_label(speaker_id),
            is_overlapping_speech=True,
            overlap_ratio=analysis.overlap_ratio,
            separation_applied=True,
        )

    def isolate_target_speaker(
        self,
        audio: np.ndarray,
        sample_rate_hz: int = DIARIZATION_SAMPLE_RATE_HZ,
        *,
        target_speaker_id: str,
        analysis: OverlapAnalysis,
        diarizer: OnlineSpeakerDiarizer,
    ) -> np.ndarray:
        """Isolate ``target_speaker_id`` on overlap frames via STFT Wiener masking."""
        samples = sanitize_mono_audio(audio, sample_rate_hz)
        total = int(samples.size)
        if total < _N_FFT:
            return samples.copy()
        try:
            _, _, spectrum = stft(
                samples,
                fs=DIARIZATION_SAMPLE_RATE_HZ,
                window="hann",
                nperseg=_N_FFT,
                noverlap=_NO_OVERLAP,
                boundary="zeros",
                padded=True,
            )
            if spectrum.ndim != 2 or spectrum.shape[1] == 0:
                return samples.copy()
            bins, frames = spectrum.shape
            magnitude = np.abs(spectrum)
            mean_mag = np.maximum(magnitude.mean(axis=1).astype(np.float64), 1e-12)
            profile = diarizer.get_spectral_profile(target_speaker_id)
            if profile is not None and profile.size != bins:
                profile = np.interp(
                    np.linspace(0.0, 1.0, bins),
                    np.linspace(0.0, 1.0, profile.size),
                    np.nan_to_num(profile, nan=0.0, posinf=0.0, neginf=0.0),
                ).astype(np.float32)
            clean_mask = _stft_clean_mask(analysis, frames)
            clean_mean: np.ndarray | None = None
            if bool(clean_mask.any()):
                clean_mean = normalize_profile(magnitude[:, clean_mask].mean(axis=1))
            if profile is not None:
                profile_norm = normalize_profile(profile)
                if clean_mean is not None:
                    target_env = normalize_profile(0.65 * profile_norm + 0.35 * clean_mean)
                else:
                    target_env = profile_norm
            elif clean_mean is not None:
                target_env = clean_mean
            else:
                smoothed = np.convolve(mean_mag, np.array([0.25, 0.5, 0.25]), mode="same")
                threshold = float(np.percentile(smoothed[3:], 70.0)) if bins > 4 else 0.0
                comb = (smoothed >= max(threshold, 1e-12)).astype(np.float64)
                comb = np.clip(
                    np.convolve(comb, np.array([0.25, 0.5, 0.25]), mode="same"), 0.0, 1.0
                )
                target_env = normalize_profile(mean_mag * (0.15 + 0.85 * comb))

            other_profiles: list[np.ndarray] = []
            for speaker_id, speaker_profile in diarizer.profiles.items():
                if speaker_id == target_speaker_id:
                    continue
                candidate = np.asarray(speaker_profile.spectral_profile, dtype=np.float32)
                if candidate.size != bins:
                    candidate = np.interp(
                        np.linspace(0.0, 1.0, bins),
                        np.linspace(0.0, 1.0, candidate.size),
                        np.nan_to_num(candidate, nan=0.0, posinf=0.0, neginf=0.0),
                    ).astype(np.float32)
                other_profiles.append(normalize_profile(candidate))
            if other_profiles:
                strongest = max(other_profiles, key=lambda item: _cosine_score(item, mean_mag))
                interferer_env = normalize_profile(strongest)
            else:
                target_shape = target_env.astype(np.float64) / max(
                    float(np.max(target_env)), 1e-12
                )
                residual = mean_mag * (1.0 - np.clip(target_shape, 0.0, 1.0)) + 0.05 * mean_mag
                interferer_env = normalize_profile(residual)

            if _cosine_score(target_env, interferer_env) > 0.999:
                residual = mean_mag * (1.0 - np.clip(
                    target_env.astype(np.float64) / max(float(np.max(target_env)), 1e-12),
                    0.0,
                    1.0,
                )) + 0.05 * mean_mag
                interferer_env = normalize_profile(residual)

            target_power = np.square(target_env.astype(np.float64))
            interferer_power = np.square(interferer_env.astype(np.float64))
            raw_mask = np.clip(
                target_power / (target_power + _MASK_ALPHA * interferer_power + 1e-12),
                _MASK_FLOOR,
                _MASK_CEIL,
            )
            smoothed_mask = np.empty((bins, frames), dtype=np.float64)
            smoothed_mask[:, 0] = raw_mask
            for frame in range(1, frames):
                smoothed_mask[:, frame] = (
                    (1.0 - _TEMPORAL_EMA) * smoothed_mask[:, frame - 1]
                    + _TEMPORAL_EMA * raw_mask
                )
            overlap_mask = _stft_overlap_mask(analysis, frames)
            if overlap_mask is None or not bool(overlap_mask.any()):
                overlap_mask = np.ones(frames, dtype=bool)
            gain = np.where(overlap_mask[None, :], smoothed_mask, 1.0)
            _, reconstructed = istft(
                spectrum * gain,
                fs=DIARIZATION_SAMPLE_RATE_HZ,
                window="hann",
                nperseg=_N_FFT,
                noverlap=_NO_OVERLAP,
                boundary=True,
            )
            if reconstructed.size < total:
                reconstructed = np.pad(reconstructed, (0, total - reconstructed.size))
            output = reconstructed[:total]
            output = np.nan_to_num(
                output, nan=0.0, posinf=0.0, neginf=0.0
            ).astype(np.float32)
        except Exception:
            _LOGGER.exception("CPU target-speaker isolation failed; keeping original audio")
            return samples.copy()

        original_rms = float(np.sqrt(np.mean(np.square(samples.astype(np.float64)))))
        current_rms = float(np.sqrt(np.mean(np.square(output.astype(np.float64)))))
        target_rms = min(max(original_rms, 1e-4), _TARGET_RMS_CEIL)
        if math.isfinite(current_rms) and current_rms > 1e-8:
            output = output * (target_rms / current_rms)
        peak = float(np.max(np.abs(output))) if output.size else 0.0
        if math.isfinite(peak) and peak > _MAX_PEAK:
            output = output * (_MAX_PEAK / peak)
        return np.clip(output, -1.0, 1.0).astype(np.float32)


__all__ = [
    "SeparatedSpeechTurn",
    "OverlappedSpeechSeparator",
]

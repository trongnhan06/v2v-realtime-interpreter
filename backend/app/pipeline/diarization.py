"""100% CPU multi-speaker diarization and overlap detection (``0.00 MB`` GPU VRAM).

Two local ONNX models shipped by ``scripts/setup_world_models.ps1`` power this
module on ``CPUExecutionProvider`` only:

1. :class:`PyannoteOverlapDetector` runs ``pyannote-segmentation-3-0`` and
   decodes its 7-class powerset output (silence, three local speakers, three
   pairwise overlaps). It reports simultaneous overlap regions, contiguous
   single-speaker spans and clean ``split_points`` between sequential speakers
   inside one VAD segment.
2. :class:`OnlineSpeakerDiarizer` embeds each segment with
   ``3dspeaker_eres2net_base`` via ``sherpa_onnx.SpeakerEmbeddingExtractor``
   and clusters online with cosine similarity against EMA centroids
   (``spk-1`` .. ``spk-8``, labels ``"Người nói 1"`` .. ``"Người nói 8"``),
   while remembering one spectral envelope per speaker for the CPU
   overlap separator.

Both classes are lazy: no model or ONNX session is created on construction or
import, keeping Sidecar startup fast and ``0.00 MB`` of GPU VRAM for legacy
sessions that never enable ``diarize`` / ``focusDominant``.
"""

from __future__ import annotations

import gc
import logging
import math
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import numpy as np
from scipy.signal import resample_poly, stft

from app.core.power import detect_p_core_count

_LOGGER: Final[logging.Logger] = logging.getLogger(__name__)

_REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[3]
DEFAULT_DIARIZATION_MODELS_DIR: Final[Path] = _REPO_ROOT / "models" / "diarization"
SEGMENTATION_MODEL_SUBPATH: Final[Path] = (
    Path("diarization") / "sherpa-onnx-pyannote-segmentation-3-0" / "model.onnx"
)
EMBEDDING_MODEL_SUBPATH: Final[Path] = (
    Path("diarization") / "3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx"
)
DEFAULT_SEGMENTATION_MODEL_PATH: Final[Path] = _REPO_ROOT / "models" / SEGMENTATION_MODEL_SUBPATH
DEFAULT_EMBEDDING_MODEL_PATH: Final[Path] = _REPO_ROOT / "models" / EMBEDDING_MODEL_SUBPATH

DIARIZATION_SAMPLE_RATE_HZ: Final[int] = 16_000
#: 16.875 ms receptive-field shift of ``pyannote-segmentation-3.0``.
FRAME_SHIFT_SAMPLES: Final[int] = 270
SEGMENTATION_WINDOW_SAMPLES: Final[int] = 160_000  # 10 s model window
_MIN_PAD_SAMPLES: Final[int] = 4_096  # 256 ms (>= ONNX floor of ~250 ms)
_MIN_CLIP_SAMPLES: Final[int] = 4_000  # 250 ms
_SILENCE_RMS_DBFS: Final[float] = -48.0
_OVERLAP_RATIO_THRESHOLD: Final[float] = 0.15
_OVERLAP_MIN_FRAMES: Final[int] = 6
_SMOOTH_WINDOW_FRAMES: Final[int] = 5
_MIN_CLEAN_SPAN_FRAMES: Final[int] = 18  # ~300 ms minimum turn duration
_RUN_MERGE_GAP_FRAMES: Final[int] = 2
_NUM_LOCAL_SPEAKERS: Final[int] = 3
_SPEAKER_ACTIVE_CLASSES: Final[tuple[tuple[int, ...], ...]] = (
    (1, 4, 5),  # local channel 0
    (2, 4, 6),  # local channel 1
    (3, 5, 6),  # local channel 2
)
_SPECTRAL_N_FFT: Final[int] = 512
_SPECTRAL_HOP: Final[int] = 128

#: Online clustering defaults (``ADR-012`` §2.3).
DEFAULT_MAX_SPEAKERS: Final[int] = 8
CLEAN_MATCH_THRESHOLD: Final[float] = 0.52
OVERLAP_MATCH_THRESHOLD: Final[float] = 0.45
CENTROID_EMA_ALPHA: Final[float] = 0.20
_SPECTRAL_PROFILE_EMA_BETA: Final[float] = 0.25
_MIN_EMBEDDING_SAMPLES: Final[int] = 4_000  # 0.25 s hard floor
_MIN_EMBEDDING_READY_SAMPLES: Final[int] = 4_800  # 0.30 s -> pad shorter clips up to this


def _cpu_thread_budget() -> int:
    """Physical P-core aware thread budget capped at 4 for CPU ONNX models."""
    try:
        cores = detect_p_core_count()
    except Exception:  # pragma: no cover - defensive on non-Windows hosts
        cores = os.cpu_count() or 4
    return max(1, min(4, int(cores or 1)))


def rms_dbfs(samples: np.ndarray) -> float:
    """Root-mean-square level in dBFS, clamped to ``-120.0`` for digital silence."""
    if samples.size == 0:
        return -120.0
    mean_square = float(np.mean(np.square(samples.astype(np.float64))))
    if not math.isfinite(mean_square) or mean_square <= 1e-12:
        return -120.0
    return max(-120.0, 20.0 * math.log10(math.sqrt(mean_square)))


def sanitize_mono_audio(
    audio: np.ndarray | list[float],
    sample_rate_hz: int = DIARIZATION_SAMPLE_RATE_HZ,
    *,
    target_sample_rate_hz: int = DIARIZATION_SAMPLE_RATE_HZ,
) -> np.ndarray:
    """Return a finite, contiguous, mono ``float32`` buffer at the target rate."""
    array = np.asarray(audio, dtype=np.float32)
    if array.ndim == 0:
        array = array.reshape(1)
    if array.ndim > 1:
        axis = 1 if array.shape[0] >= array.shape[1] else 0
        array = array.mean(axis=axis)
    array = np.nan_to_num(array.reshape(-1), nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)
    rate = int(sample_rate_hz)
    if rate <= 0:
        raise ValueError(f"sample_rate_hz must be positive, got {sample_rate_hz!r}")
    if rate != target_sample_rate_hz and array.size > 1:
        divisor = math.gcd(int(target_sample_rate_hz), rate)
        up = int(target_sample_rate_hz) // divisor
        down = rate // divisor
        resampled = resample_poly(array.astype(np.float64), up, down)
        array = np.nan_to_num(resampled, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)
    return np.ascontiguousarray(array, dtype=np.float32)


def normalize_profile(vector: np.ndarray) -> np.ndarray:
    """Normalize a spectral envelope to sum to ``1.0`` with a positive floor."""
    array = np.nan_to_num(
        np.asarray(vector, dtype=np.float64).reshape(-1), nan=0.0, posinf=0.0, neginf=0.0
    )
    array = np.maximum(array, 0.0)
    total = float(array.sum())
    if not math.isfinite(total) or total <= 1e-12:
        array = np.ones_like(array, dtype=np.float64)
        total = float(array.sum())
    return (array / total).astype(np.float32)


def compute_spectral_envelope(
    audio: np.ndarray,
    sample_rate_hz: int = DIARIZATION_SAMPLE_RATE_HZ,
    *,
    n_fft: int = _SPECTRAL_N_FFT,
    hop: int = _SPECTRAL_HOP,
) -> np.ndarray:
    """Mean log-friendly magnitude envelope over the 257 STFT bins (sum-normalized)."""
    samples = sanitize_mono_audio(audio, sample_rate_hz)
    if samples.size == 0:
        return normalize_profile(np.ones(n_fft // 2 + 1, dtype=np.float32))
    if samples.size < n_fft:
        samples = np.pad(samples, (0, n_fft - samples.size))
    _, _, spectrum = stft(
        samples,
        fs=DIARIZATION_SAMPLE_RATE_HZ,
        window="hann",
        nperseg=n_fft,
        noverlap=n_fft - hop,
        boundary="zeros",
        padded=True,
    )
    magnitude = np.abs(spectrum)
    if magnitude.ndim != 2 or magnitude.shape[1] == 0:
        return normalize_profile(np.ones(n_fft // 2 + 1, dtype=np.float32))
    return normalize_profile(magnitude.mean(axis=1))


def blend_spectral_envelopes(
    previous: np.ndarray | None,
    current: np.ndarray,
    *,
    beta: float = _SPECTRAL_PROFILE_EMA_BETA,
) -> np.ndarray:
    """EMA-blend two sum-normalized spectral envelopes."""
    current_norm = normalize_profile(current)
    if previous is None or previous.shape != current_norm.shape:
        return current_norm
    blend = (1.0 - beta) * normalize_profile(previous) + beta * current_norm
    return normalize_profile(blend)


@dataclass(frozen=True, slots=True)
class LocalSpeakerSpan:
    """One contiguous span in sample coordinates (``local_channel=-1`` for overlap)."""

    local_channel: int
    start_sample: int
    end_sample: int
    is_overlap: bool


@dataclass(frozen=True, slots=True)
class OverlapAnalysis:
    """Decoded frame-level pyannote result for one VAD segment."""

    has_multiple_speakers: bool
    is_overlapping: bool
    overlap_ratio: float
    spans: tuple[LocalSpeakerSpan, ...]
    split_points: tuple[int, ...]
    frame_speaker_probs: np.ndarray | None


@dataclass(frozen=True, slots=True)
class SpeakerAttribution:
    """Online diarizer output attached to one transcribed turn."""

    speaker_id: str
    speaker_label: str
    confidence: float
    is_overlapping_speech: bool
    overlap_ratio: float


@dataclass(slots=True)
class _SpeakerProfile:
    """Per-speaker EMA centroid, turn count and envelope used for separation."""

    speaker_id: str
    label: str
    centroid: np.ndarray
    spectral_profile: np.ndarray
    turn_count: int = 1


def _median_labels(labels: np.ndarray, window: int) -> np.ndarray:
    """Odd-window median filter for the ``-1/0/1/2`` per-frame channel labels."""
    if labels.size == 0 or window <= 1:
        return labels.copy()
    half = window // 2
    padded = np.pad(labels, (half, half), mode="edge")
    stacked = np.stack([padded[index : index + labels.size] for index in range(window)], axis=0)
    return np.median(stacked, axis=0).astype(np.int32)


def _runs_from_labels(labels: np.ndarray, *, merge_gap: int) -> list[tuple[int, int, int]]:
    """Return ``(channel, start_frame, end_frame_exclusive)`` runs of non-negative labels."""
    runs: list[list[int]] = []
    for frame, label in enumerate(labels.tolist()):
        if label < 0:
            continue
        if runs and runs[-1][0] == label and frame - runs[-1][2] <= merge_gap:
            runs[-1][2] = frame + 1
        else:
            runs.append([label, frame, frame + 1])
    return [(int(run[0]), int(run[1]), int(run[2])) for run in runs]


def _bool_runs(mask: np.ndarray, *, merge_gap: int = 0) -> list[tuple[int, int]]:
    """Return ``(start_frame, end_frame_exclusive)`` runs where ``mask`` is true."""
    runs: list[list[int]] = []
    for frame, value in enumerate(mask.tolist()):
        if not value:
            continue
        if runs and frame - runs[-1][1] <= merge_gap:
            runs[-1][1] = frame + 1
        else:
            runs.append([frame, frame + 1])
    return [(int(run[0]), int(run[1])) for run in runs]


class PyannoteOverlapDetector:
    """Lazy CPU ONNX speaker-change and simultaneous-overlap detector."""

    def __init__(
        self,
        model_path: Path | str | None = None,
        *,
        num_threads: int | None = None,
    ) -> None:
        self._model_path = (
            Path(model_path) if model_path is not None else DEFAULT_SEGMENTATION_MODEL_PATH
        )
        self._num_threads = (
            _cpu_thread_budget() if num_threads is None else max(1, int(num_threads))
        )
        self._session: Any | None = None
        self._lock = threading.RLock()

    @property
    def model_path(self) -> Path:
        return self._model_path

    @property
    def is_loaded(self) -> bool:
        with self._lock:
            return self._session is not None

    def _ensure_session(self) -> Any:
        with self._lock:
            if self._session is not None:
                return self._session
            if not self._model_path.is_file():
                raise FileNotFoundError(
                    f"Pyannote segmentation model not found: {self._model_path}"
                )
            import onnxruntime as ort

            options = ort.SessionOptions()
            options.intra_op_num_threads = self._num_threads
            options.inter_op_num_threads = 1
            options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            session = ort.InferenceSession(
                str(self._model_path),
                sess_options=options,
                providers=["CPUExecutionProvider"],
            )
            providers = list(session.get_providers())
            if providers != ["CPUExecutionProvider"]:
                raise RuntimeError(
                    f"Pyannote detector must run on CPU only, got providers={providers!r}"
                )
            self._session = session
            return session

    def _infer(
        self, session: Any, samples: np.ndarray
    ) -> tuple[np.ndarray, np.ndarray]:
        """Run the ONNX model (chunked at 10 s) and return ``(log_probs, sample_positions)``."""
        total = int(samples.size)
        log_chunks: list[np.ndarray] = []
        position_chunks: list[np.ndarray] = []
        starts = range(0, total, SEGMENTATION_WINDOW_SAMPLES)
        for start in starts:
            chunk = samples[start : start + SEGMENTATION_WINDOW_SAMPLES]
            if chunk.size < _MIN_PAD_SAMPLES:
                chunk = np.pad(chunk, (0, _MIN_PAD_SAMPLES - chunk.size))
            tensor = np.ascontiguousarray(chunk, dtype=np.float32).reshape(1, 1, -1)
            output = session.run(None, {"x": tensor})[0]
            frames = np.asarray(output[0], dtype=np.float32)
            if frames.ndim != 2 or frames.shape[0] == 0:
                continue
            frame_indices = np.arange(frames.shape[0], dtype=np.int64)
            positions = np.minimum(start + frame_indices * FRAME_SHIFT_SAMPLES, total)
            log_chunks.append(frames)
            position_chunks.append(positions)
        if not log_chunks:
            return np.zeros((0, 7), dtype=np.float32), np.zeros((0,), dtype=np.int64)
        return np.concatenate(log_chunks, axis=0), np.concatenate(position_chunks, axis=0)

    def analyze(
        self,
        audio: np.ndarray,
        sample_rate_hz: int = DIARIZATION_SAMPLE_RATE_HZ,
    ) -> OverlapAnalysis:
        """Decode per-frame overlap regions, clean spans and sequential split points."""
        samples = sanitize_mono_audio(audio, sample_rate_hz)
        total = int(samples.size)
        if total < _MIN_CLIP_SAMPLES or rms_dbfs(samples) < _SILENCE_RMS_DBFS:
            return OverlapAnalysis(False, False, 0.0, (), (), None)

        session = self._ensure_session()
        log_probs, positions = self._infer(session, samples)
        frame_count = int(log_probs.shape[0])
        if frame_count == 0:
            return OverlapAnalysis(False, False, 0.0, (), (), None)

        shifted = log_probs - np.max(log_probs, axis=1, keepdims=True)
        probs = np.exp(shifted)
        row_sums = np.maximum(probs.sum(axis=1, keepdims=True), 1e-12)
        probs = (probs / row_sums).astype(np.float32)
        pred = np.argmax(log_probs, axis=1)

        frame_speaker_probs = np.zeros((frame_count, _NUM_LOCAL_SPEAKERS), dtype=np.float32)
        for channel, classes in enumerate(_SPEAKER_ACTIVE_CLASSES):
            frame_speaker_probs[:, channel] = probs[:, list(classes)].sum(axis=1)

        active_mask = pred != 0
        overlap_mask = pred >= 4
        active_frames = int(active_mask.sum())
        overlap_frames = int(overlap_mask.sum())
        overlap_ratio = float(overlap_frames) / max(active_frames, 1)
        is_overlapping = (
            overlap_ratio >= _OVERLAP_RATIO_THRESHOLD and overlap_frames >= _OVERLAP_MIN_FRAMES
        )

        labels = np.full(frame_count, -1, dtype=np.int32)
        single_mask = (pred >= 1) & (pred <= 3)
        labels[single_mask] = pred[single_mask] - 1
        smoothed = _median_labels(labels, _SMOOTH_WINDOW_FRAMES)
        clean_runs = _runs_from_labels(smoothed, merge_gap=_RUN_MERGE_GAP_FRAMES)
        if _MIN_CLEAN_SPAN_FRAMES > 0:
            long_runs = [
                run for run in clean_runs if (run[2] - run[1]) >= _MIN_CLEAN_SPAN_FRAMES
            ]
            if long_runs:
                clean_runs = long_runs
            elif clean_runs:
                best = max(clean_runs, key=lambda run: (run[2] - run[1], -run[1]))
                clean_runs = [best]

        def _frame_start(frame: int) -> int:
            return int(positions[min(max(frame, 0), frame_count - 1)])

        def _frame_end(frame: int) -> int:
            if frame >= frame_count:
                return total
            return int(positions[max(frame, 0)])

        clean_spans: list[LocalSpeakerSpan] = []
        for channel, start_frame, end_frame in sorted(clean_runs, key=lambda item: item[1]):
            start_sample = min(_frame_start(start_frame), total)
            end_sample = max(min(_frame_end(end_frame), total), start_sample)
            if end_sample > start_sample:
                clean_spans.append(
                    LocalSpeakerSpan(channel, start_sample, end_sample, is_overlap=False)
                )

        overlap_spans: list[LocalSpeakerSpan] = []
        for start_frame, end_frame in _bool_runs(overlap_mask, merge_gap=_RUN_MERGE_GAP_FRAMES):
            start_sample = min(_frame_start(start_frame), total)
            end_sample = max(min(_frame_end(end_frame), total), start_sample)
            if end_sample > start_sample:
                overlap_spans.append(LocalSpeakerSpan(-1, start_sample, end_sample, True))

        split_points: list[int] = []
        for previous, following in zip(clean_spans, clean_spans[1:], strict=False):
            if previous.local_channel == following.local_channel:
                continue
            midpoint = (previous.end_sample + following.start_sample) // 2
            midpoint = max(1, min(total - 1, midpoint))
            if not split_points or split_points[-1] != midpoint:
                split_points.append(midpoint)

        all_spans = tuple(
            sorted(
                [*clean_spans, *overlap_spans],
                key=lambda span: (span.start_sample, span.end_sample, span.is_overlap),
            )
        )
        distinct_channels = {span.local_channel for span in clean_spans}
        has_multiple_speakers = bool(is_overlapping or len(distinct_channels) >= 2)
        return OverlapAnalysis(
            has_multiple_speakers=has_multiple_speakers,
            is_overlapping=bool(is_overlapping),
            overlap_ratio=float(overlap_ratio),
            spans=all_spans,
            split_points=tuple(split_points),
            frame_speaker_probs=frame_speaker_probs,
        )

    def unload(self) -> None:
        """Release the ONNX session and collect garbage."""
        with self._lock:
            self._session = None
            gc.collect()


class OnlineSpeakerDiarizer:
    """Lazy CPU 3D-Speaker embedding extractor with online cosine/EMA clustering."""

    def __init__(
        self,
        model_path: Path | str | None = None,
        *,
        max_speakers: int = DEFAULT_MAX_SPEAKERS,
        num_threads: int | None = None,
    ) -> None:
        if not 1 <= int(max_speakers) <= DEFAULT_MAX_SPEAKERS:
            raise ValueError(
                f"max_speakers must be in [1, {DEFAULT_MAX_SPEAKERS}], got {max_speakers!r}"
            )
        self._model_path = (
            Path(model_path) if model_path is not None else DEFAULT_EMBEDDING_MODEL_PATH
        )
        self._max_speakers = int(max_speakers)
        self._num_threads = (
            _cpu_thread_budget() if num_threads is None else max(1, int(num_threads))
        )
        self._extractor: Any | None = None
        self._profiles: dict[str, _SpeakerProfile] = {}
        self._last_speaker_id: str | None = None
        self._lock = threading.RLock()

    @property
    def model_path(self) -> Path:
        return self._model_path

    @property
    def is_loaded(self) -> bool:
        with self._lock:
            return self._extractor is not None

    @property
    def profiles(self) -> dict[str, _SpeakerProfile]:
        """Shallow copy of the current session speaker gallery."""
        with self._lock:
            return dict(self._profiles)

    @property
    def speaker_count(self) -> int:
        with self._lock:
            return len(self._profiles)

    def has_speaker(self, speaker_id: str | None) -> bool:
        if not speaker_id:
            return False
        with self._lock:
            return speaker_id in self._profiles

    def speaker_label(self, speaker_id: str) -> str:
        """Human label for a known speaker id (or a sensible default)."""
        with self._lock:
            profile = self._profiles.get(speaker_id)
            if profile is not None:
                return profile.label
        if speaker_id.startswith("spk-"):
            suffix = speaker_id.removeprefix("spk-")
            if suffix.isdigit():
                return f"Người nói {int(suffix)}"
        return speaker_id or "Người nói 1"

    def get_spectral_profile(self, speaker_id: str | None) -> np.ndarray | None:
        """Copy of the remembered spectral envelope for ``speaker_id`` (or ``None``)."""
        if not speaker_id:
            return None
        with self._lock:
            profile = self._profiles.get(speaker_id)
            if profile is None:
                return None
            return profile.spectral_profile.copy()

    def _ensure_extractor(self) -> Any:
        with self._lock:
            if self._extractor is not None:
                return self._extractor
            if not self._model_path.is_file():
                raise FileNotFoundError(
                    f"3D-Speaker embedding model not found: {self._model_path}"
                )
            import sherpa_onnx

            config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                model=str(self._model_path),
                num_threads=self._num_threads,
                debug=0,
                provider="cpu",
            )
            if not config.validate():
                raise ValueError(f"Invalid SpeakerEmbeddingExtractorConfig: {config}")
            self._extractor = sherpa_onnx.SpeakerEmbeddingExtractor(config)
            return self._extractor

    def extract_embedding(
        self,
        audio: np.ndarray,
        sample_rate_hz: int = DIARIZATION_SAMPLE_RATE_HZ,
    ) -> np.ndarray | None:
        """Return an L2-normalized 512-D embedding, or ``None`` for unusable audio."""
        with self._lock:
            samples = sanitize_mono_audio(audio, sample_rate_hz)
            if samples.size < _MIN_EMBEDDING_SAMPLES:
                return None
            if samples.size < _MIN_EMBEDDING_READY_SAMPLES:
                samples = np.pad(
                    samples, (0, _MIN_EMBEDDING_READY_SAMPLES - samples.size)
                )
            try:
                extractor = self._ensure_extractor()
                stream = extractor.create_stream()
                stream.accept_waveform(DIARIZATION_SAMPLE_RATE_HZ, samples.tolist())
                stream.input_finished()
                if not extractor.is_ready(stream):
                    return None
                embedding = np.asarray(extractor.compute(stream), dtype=np.float32).reshape(-1)
            except FileNotFoundError:
                raise
            except Exception:
                _LOGGER.exception("Speaker embedding extraction failed")
                return None
            if embedding.size == 0 or not np.all(np.isfinite(embedding)):
                return None
            norm = float(np.linalg.norm(embedding))
            if not math.isfinite(norm) or norm <= 1e-8:
                return None
            return (embedding / norm).astype(np.float32)

    def _embedding_similarity(self, embedding: np.ndarray) -> tuple[str | None, float]:
        best_id: str | None = None
        best_similarity = -1.0
        for speaker_id, profile in self._profiles.items():
            similarity = float(np.dot(profile.centroid, embedding))
            if not math.isfinite(similarity):
                continue
            if similarity > best_similarity:
                best_id = speaker_id
                best_similarity = similarity
        return best_id, max(best_similarity, 0.0)

    def _update_profile(
        self, profile: _SpeakerProfile, embedding: np.ndarray, samples: np.ndarray
    ) -> None:
        updated = (1.0 - CENTROID_EMA_ALPHA) * profile.centroid + CENTROID_EMA_ALPHA * embedding
        norm = float(np.linalg.norm(updated))
        if math.isfinite(norm) and norm > 1e-8:
            profile.centroid = (updated / norm).astype(np.float32)
        envelope = compute_spectral_envelope(samples, DIARIZATION_SAMPLE_RATE_HZ)
        profile.spectral_profile = blend_spectral_envelopes(profile.spectral_profile, envelope)

    def assign_speaker(
        self,
        audio: np.ndarray,
        *,
        sample_rate_hz: int = DIARIZATION_SAMPLE_RATE_HZ,
        is_overlapping: bool = False,
        overlap_ratio: float = 0.0,
    ) -> SpeakerAttribution:
        """Cluster one turn online and return its stable session attribution."""
        raw_ratio = float(overlap_ratio) if overlap_ratio is not None else 0.0
        ratio = min(1.0, max(0.0, raw_ratio)) if math.isfinite(raw_ratio) else 0.0
        overlapping = bool(is_overlapping)
        with self._lock:
            samples = sanitize_mono_audio(audio, sample_rate_hz)
            embedding = self.extract_embedding(samples, DIARIZATION_SAMPLE_RATE_HZ)
            if embedding is None:
                fallback_id = self._last_speaker_id
                if fallback_id is None and self._profiles:
                    fallback_id = next(iter(self._profiles))
                if fallback_id is not None and fallback_id in self._profiles:
                    profile = self._profiles[fallback_id]
                    profile.turn_count += 1
                    self._last_speaker_id = fallback_id
                    return SpeakerAttribution(
                        fallback_id, profile.label, 0.0, overlapping, ratio
                    )
                return SpeakerAttribution("spk-1", "Người nói 1", 0.0, overlapping, ratio)

            best_id, best_similarity = self._embedding_similarity(embedding)
            threshold = OVERLAP_MATCH_THRESHOLD if overlapping else CLEAN_MATCH_THRESHOLD
            if best_id is not None and best_similarity >= threshold:
                profile = self._profiles[best_id]
                if not overlapping:
                    self._update_profile(profile, embedding, samples)
                profile.turn_count += 1
                self._last_speaker_id = best_id
                return SpeakerAttribution(
                    best_id,
                    profile.label,
                    float(min(1.0, max(0.0, best_similarity))),
                    overlapping,
                    ratio,
                )

            if len(self._profiles) < self._max_speakers and not overlapping:
                new_index = len(self._profiles) + 1
                new_id = f"spk-{new_index}"
                label = f"Người nói {new_index}"
                envelope = compute_spectral_envelope(samples, DIARIZATION_SAMPLE_RATE_HZ)
                self._profiles[new_id] = _SpeakerProfile(
                    speaker_id=new_id,
                    label=label,
                    centroid=embedding.copy(),
                    spectral_profile=envelope,
                    turn_count=1,
                )
                self._last_speaker_id = new_id
                return SpeakerAttribution(new_id, label, 1.0, False, ratio)

            mapped_id = best_id or "spk-1"
            profile = self._profiles.get(mapped_id)
            if profile is None:
                return SpeakerAttribution("spk-1", "Người nói 1", 0.0, overlapping, ratio)
            profile.turn_count += 1
            self._last_speaker_id = mapped_id
            return SpeakerAttribution(
                mapped_id,
                profile.label,
                float(min(1.0, max(0.0, best_similarity))) if best_id else 0.0,
                overlapping,
                ratio,
            )

    def reset_session(self) -> None:
        """Clear the speaker gallery without unloading the ONNX extractor."""
        with self._lock:
            self._profiles.clear()
            self._last_speaker_id = None

    def unload(self) -> None:
        """Release the extractor and the gallery, then collect garbage."""
        with self._lock:
            self._extractor = None
            self._profiles.clear()
            self._last_speaker_id = None
        gc.collect()


__all__ = [
    "CENTROID_EMA_ALPHA",
    "CLEAN_MATCH_THRESHOLD",
    "DEFAULT_DIARIZATION_MODELS_DIR",
    "DEFAULT_EMBEDDING_MODEL_PATH",
    "DEFAULT_MAX_SPEAKERS",
    "DEFAULT_SEGMENTATION_MODEL_PATH",
    "DIARIZATION_SAMPLE_RATE_HZ",
    "EMBEDDING_MODEL_SUBPATH",
    "FRAME_SHIFT_SAMPLES",
    "OVERLAP_MATCH_THRESHOLD",
    "SEGMENTATION_MODEL_SUBPATH",
    "LocalSpeakerSpan",
    "OnlineSpeakerDiarizer",
    "OverlapAnalysis",
    "PyannoteOverlapDetector",
    "SpeakerAttribution",
    "blend_spectral_envelopes",
    "compute_spectral_envelope",
    "normalize_profile",
    "rms_dbfs",
    "sanitize_mono_audio",
]

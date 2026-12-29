"""Silero VAD v5 streaming scorer and dual-mode (Ultra-Fast / Balanced) endpointing.

The Sidecar needs to know precisely where an utterance starts and ends *before*
ASR runs: gating Whisper behind a CPU VAD removes the phantom-text failure mode
and is the first stage of the sub-second TTFA budget. This module owns that
gate and nothing else.

* :class:`SileroStreamingVadScorer` drives the Silero ONNX graph frame by frame
  (``512`` samples = ``32 ms`` at ``16 kHz``) on ``CPUExecutionProvider``, keeping
  the LSTM ``(h, c)`` and the ``64``-sample context tail across calls. Scoring
  the same clip frame-by-frame therefore reproduces the offline batch
  ``SileroVADModel`` output exactly.
* :class:`DualModeVadEndpointing` turns those per-frame probabilities into
  speech segments with hysteresis, a ``256 ms`` pre-speech prefix, hot speed
  switching, periodic ``partial`` snapshots for streaming ASR, and a hard
  ``max_duration`` cut for speakers who never pause.

All audio in and out is mono ``float32`` at ``16 000 Hz``; no GPU memory is
touched.
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final, Literal, Protocol

import numpy as np
from faster_whisper.vad import SileroVADModel, get_vad_model

from app.audio.ring_buffer import (
    FRAME_SAMPLES,
    TARGET_SAMPLE_RATE_HZ,
    AudioFrame,
    compute_rms_dbfs,
)
from app.core.schemas import SpeedMode

VAD_FRAME_SAMPLES: Final[int] = FRAME_SAMPLES
VAD_CONTEXT_SAMPLES: Final[int] = 64
PRE_SPEECH_FRAMES: Final[int] = 8
_TAIL_SILENCE_FRAMES_KEPT: Final[int] = 3
_HIDDEN_STATE_SHAPE: Final[tuple[int, int, int]] = (1, 1, 128)
_FRAME_MS: Final[float] = VAD_FRAME_SAMPLES * 1000.0 / TARGET_SAMPLE_RATE_HZ

VadState = Literal["idle", "triggering", "speaking", "trailing_silence"]
CommitReason = Literal["partial", "silence", "max_duration", "flush"]

_CPU_PROVIDER_ONLY: Final[str] = "Silero VAD must run on CPUExecutionProvider only"


@dataclass(frozen=True, slots=True)
class VadModeProfile:
    """Endpointing thresholds of one :class:`SpeedMode`.

    ``speech_threshold`` opens an utterance, ``neg_threshold`` closes it
    (hysteresis), and the frame counts are exact multiples of the ``32 ms``
    frame so every budget is expressed in the same unit as the audio.

    ``soft_commit_min_frames`` / ``soft_commit_silence_frames`` implement the
    ``ADR-005`` micro-phrase breath-pause split: once an utterance is already
    ``soft_commit_min_frames`` long, a very short pause of
    ``soft_commit_silence_frames`` frames commits the clause immediately instead
    of waiting for the full ``min_silence_frames`` ceiling. Both or neither must
    be set, keeping every legacy profile 100% backwards compatible.
    """

    mode: SpeedMode
    min_speech_frames: int
    min_silence_frames: int
    max_speech_frames: int
    speech_threshold: float = 0.50
    neg_threshold: float = 0.35
    pre_speech_frames: int = PRE_SPEECH_FRAMES
    partial_interval_frames: int = 15
    soft_commit_min_frames: int | None = None
    soft_commit_silence_frames: int | None = None
    #: ``ADR-012`` Pillar 2: wait up to this many frames past ``max_speech_frames``
    #: for an inter-word acoustic valley instead of slicing mid-syllable.
    valley_search_frames: int = 6
    #: ``ADR-012`` Pillar 2: ``96 ms`` (3 frames) acoustic seam carry-over into
    #: the next utterance after a forced ``max_duration`` cut.
    max_duration_overlap_frames: int = 3

    def __post_init__(self) -> None:
        if not 0.0 <= self.neg_threshold <= self.speech_threshold <= 1.0:
            raise ValueError(
                "thresholds must satisfy 0.0 <= neg_threshold <= speech_threshold <= 1.0, "
                f"got {self.neg_threshold!r} / {self.speech_threshold!r}"
            )
        for name in (
            "min_speech_frames",
            "min_silence_frames",
            "max_speech_frames",
            "pre_speech_frames",
            "partial_interval_frames",
        ):
            value = getattr(self, name)
            if not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer, got {value!r}")
        if self.max_speech_frames < self.min_speech_frames:
            raise ValueError("max_speech_frames must be >= min_speech_frames")
        if (self.soft_commit_min_frames is None) != (
            self.soft_commit_silence_frames is None
        ):
            raise ValueError(
                "soft_commit_min_frames and soft_commit_silence_frames must be set together"
            )
        if self.soft_commit_min_frames is not None:
            for name in ("soft_commit_min_frames", "soft_commit_silence_frames"):
                value = getattr(self, name)
                if not isinstance(value, int) or isinstance(value, bool) or value < 1:
                    raise ValueError(f"{name} must be a positive integer, got {value!r}")
            if self.soft_commit_silence_frames > self.min_silence_frames:  # type: ignore[operator]
                raise ValueError("soft_commit_silence_frames must be <= min_silence_frames")
            if self.soft_commit_min_frames > self.max_speech_frames:
                raise ValueError("soft_commit_min_frames must be <= max_speech_frames")
        for name in ("valley_search_frames", "max_duration_overlap_frames"):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer, got {value!r}")


VAD_PROFILES: Final[dict[SpeedMode, VadModeProfile]] = {
    SpeedMode.ULTRA_FAST: VadModeProfile(
        mode=SpeedMode.ULTRA_FAST,
        min_speech_frames=6,  # 192 ms
        min_silence_frames=8,  # 256 ms
        max_speech_frames=65,  # 2 080 ms hard ceiling
        partial_interval_frames=25,  # 800 ms
        soft_commit_min_frames=38,  # 1 216 ms of speech before a breath split
        soft_commit_silence_frames=4,  # 128 ms breath pause commits the clause
    ),
    SpeedMode.BALANCED: VadModeProfile(
        mode=SpeedMode.BALANCED,
        min_speech_frames=8,  # 256 ms
        min_silence_frames=16,  # 512 ms
        max_speech_frames=150,  # 4 800 ms hard ceiling
        partial_interval_frames=25,  # 800 ms
        soft_commit_min_frames=85,  # 2 720 ms of speech before a breath split
        soft_commit_silence_frames=6,  # 192 ms breath pause commits the clause
    ),
    SpeedMode.STABLE_2_3S: VadModeProfile(
        mode=SpeedMode.STABLE_2_3S,
        min_speech_frames=8,  # 256 ms
        min_silence_frames=22,  # 704 ms — avoids chopping slow speakers mid-pause
        max_speech_frames=125,  # 4 000 ms hard ceiling for continuous fast speakers
        partial_interval_frames=25,  # 800 ms
        soft_commit_min_frames=75,  # 2 400 ms of speech before a breath split
        soft_commit_silence_frames=8,  # 256 ms breath pause commits the clause cleanly
    ),
}


@dataclass(frozen=True, slots=True)
class VadSpeechSegment:
    """One utterance snapshot (``partial``) or commit (``final``) handed to ASR."""

    segment_id: int
    audio: np.ndarray
    sample_rate_hz: int
    is_final: bool
    commit_reason: CommitReason
    duration_ms: float
    speech_frames: int
    mean_speech_prob: float
    max_speech_prob: float
    rms_dbfs: float
    commit_timestamp_s: float


@dataclass(frozen=True, slots=True)
class VadFrameDecision:
    """Result of feeding one ``32 ms`` frame to :class:`DualModeVadEndpointing`."""

    speech_prob: float
    is_speech: bool
    state: VadState
    partial_segment: VadSpeechSegment | None = None
    final_segment: VadSpeechSegment | None = None


@dataclass(frozen=True, slots=True)
class VadStats:
    """Point-in-time snapshot of the endpointing engine's counters."""

    mode: SpeedMode
    state: VadState
    frames_processed: int
    speech_frames_total: int
    partials_emitted: int
    finals_emitted: int
    false_triggers_suppressed: int
    last_prob: float


class VadFrameScorer(Protocol):
    """Per-frame speech-probability scorer (stateful between calls)."""

    def score_frame(self, samples: np.ndarray) -> float:
        """Return the speech probability of one ``512``-sample frame."""
        ...

    def reset(self) -> None:
        """Drop all internal streaming state."""
        ...


def _validate_frame(samples: np.ndarray) -> np.ndarray:
    """Return an owned contiguous ``float32`` copy of exactly one VAD frame."""
    array = np.array(samples, dtype=np.float32, copy=True)
    if array.ndim != 1 or array.size != VAD_FRAME_SAMPLES:
        raise ValueError(
            f"a VAD frame must be 1-D with {VAD_FRAME_SAMPLES} samples, "
            f"got shape {array.shape}"
        )
    if not np.all(np.isfinite(array)):
        raise ValueError("VAD frame contains NaN or infinite samples")
    return array


class SileroStreamingVadScorer:
    """Stateful Silero VAD scorer: one ``512``-sample frame in, one probability out.

    The model is loaded once (``faster_whisper.vad.get_vad_model``) and asserted
    to run on ``CPUExecutionProvider`` only, so the VAD never allocates VRAM. The
    LSTM ``(h, c)`` state and the ``64``-sample context tail are carried between
    frames exactly like the offline batch pass, which makes the streaming output
    numerically identical to ``SileroVADModel.__call__``.
    """

    def __init__(self, model: SileroVADModel | None = None) -> None:
        self._model = get_vad_model() if model is None else model
        if list(self._model.session.get_providers()) != ["CPUExecutionProvider"]:
            raise RuntimeError(_CPU_PROVIDER_ONLY)
        self._lock = threading.Lock()
        self._h = np.zeros(_HIDDEN_STATE_SHAPE, dtype=np.float32)
        self._c = np.zeros(_HIDDEN_STATE_SHAPE, dtype=np.float32)
        self._context = np.zeros((1, VAD_CONTEXT_SAMPLES), dtype=np.float32)

    @property
    def providers(self) -> tuple[str, ...]:
        """ONNX Runtime execution providers currently used by this scorer."""
        return tuple(self._model.session.get_providers())

    def score_frame(self, samples: np.ndarray) -> float:
        """Score one ``512``-sample ``float32`` frame and advance the streaming state."""
        frame = _validate_frame(samples)
        with self._lock:
            window = np.concatenate((self._context, frame.reshape(1, VAD_FRAME_SAMPLES)), axis=1)
            output, hidden, cell = self._model.session.run(
                None, {"input": window, "h": self._h, "c": self._c}
            )
            self._h = np.ascontiguousarray(hidden, dtype=np.float32)
            self._c = np.ascontiguousarray(cell, dtype=np.float32)
            self._context = frame[-VAD_CONTEXT_SAMPLES:].reshape(1, VAD_CONTEXT_SAMPLES).copy()
            probability = float(np.asarray(output).reshape(-1)[0])
        if not math.isfinite(probability):
            raise RuntimeError("Silero VAD returned a non-finite speech probability")
        return min(max(probability, 0.0), 1.0)

    def reset(self) -> None:
        """Zero the LSTM state and the context tail, as if the stream just started."""
        with self._lock:
            self._h = np.zeros(_HIDDEN_STATE_SHAPE, dtype=np.float32)
            self._c = np.zeros(_HIDDEN_STATE_SHAPE, dtype=np.float32)
            self._context = np.zeros((1, VAD_CONTEXT_SAMPLES), dtype=np.float32)


@dataclass(slots=True)
class _UtteranceBuffer:
    """Mutable per-utterance bookkeeping kept together for a single lock scope."""

    segment_id: int = 0
    prefix_frames: list[np.ndarray] = field(default_factory=list)
    frames: list[np.ndarray] = field(default_factory=list)
    probs: list[float] = field(default_factory=list)
    silence_run: int = 0
    frames_since_partial: int = 0


class DualModeVadEndpointing:
    """Stateful VAD endpointing with hot ``ULTRA_FAST`` / ``BALANCED`` switching.

    ``IDLE`` collects a ``256 ms`` pre-speech ring while waiting for speech. A
    trigger enters ``TRIGGERING`` and only becomes a real utterance once
    ``min_speech_frames`` consecutive frames stay above ``neg_threshold``;
    short clicks fall back to ``IDLE`` and increment
    ``false_triggers_suppressed``. ``SPEAKING`` buffers audio and emits a
    ``partial`` snapshot every ``partial_interval_frames`` (``800 ms`` on both
    ``ADR-005`` profiles). ``TRAILING_SILENCE`` commits the utterance after
    ``min_silence_frames`` of quiet, keeping only the newest three silent frames
    so ASR never decodes a long silent tail; once the utterance is longer than
    ``soft_commit_min_frames`` a ``soft_commit_silence_frames`` breath pause
    commits the micro-phrase immediately. ``max_speech_frames`` is a hard cut for
    speakers who never pause at all.
    """

    def __init__(
        self,
        *,
        mode: SpeedMode = SpeedMode.ULTRA_FAST,
        scorer: VadFrameScorer | None = None,
        profiles: Mapping[SpeedMode, VadModeProfile] | None = None,
    ) -> None:
        self._profiles: dict[SpeedMode, VadModeProfile] = dict(
            VAD_PROFILES if profiles is None else profiles
        )
        self._mode = SpeedMode(mode)
        if self._mode not in self._profiles:
            raise ValueError(f"no VAD profile configured for speed mode {self._mode!r}")
        self._profile = self._profiles[self._mode]
        self._scorer: VadFrameScorer = (
            SileroStreamingVadScorer() if scorer is None else scorer
        )
        self._lock = threading.RLock()
        self._state: VadState = "idle"
        self._pre_speech: deque[np.ndarray] = deque(maxlen=self._profile.pre_speech_frames)
        self._candidate_frames: list[np.ndarray] = []
        self._candidate_probs: list[float] = []
        self._trigger_run = 0
        self._next_segment_id = 0
        self._utterance = _UtteranceBuffer()
        self._frames_processed = 0
        self._speech_frames_total = 0
        self._partials_emitted = 0
        self._finals_emitted = 0
        self._false_triggers_suppressed = 0
        self._last_prob = 0.0

    @property
    def mode(self) -> SpeedMode:
        """Active speed mode."""
        with self._lock:
            return self._mode

    @property
    def state(self) -> VadState:
        """Active endpointing state."""
        with self._lock:
            return self._state

    @property
    def profile(self) -> VadModeProfile:
        """Thresholds of the active speed mode."""
        with self._lock:
            return self._profile

    def process_frame(self, frame: AudioFrame | np.ndarray) -> VadFrameDecision:
        """Score one ``32 ms`` frame and advance the endpointing state machine."""
        samples = _validate_frame(frame.samples if isinstance(frame, AudioFrame) else frame)
        with self._lock:
            profile = self._profile
            probability = self._scorer.score_frame(samples)
            self._frames_processed += 1
            self._last_prob = probability
            is_speech = probability >= profile.speech_threshold
            if is_speech:
                self._speech_frames_total += 1

            partial: VadSpeechSegment | None = None
            final: VadSpeechSegment | None = None

            if self._state == "idle":
                self._handle_idle(samples, probability, profile)
            elif self._state == "triggering":
                self._handle_triggering(samples, probability, profile)
            else:
                partial, final = self._handle_active(samples, probability, profile)

            return VadFrameDecision(
                speech_prob=probability,
                is_speech=is_speech,
                state=self._state,
                partial_segment=partial,
                final_segment=final,
            )

    def set_speed_mode(self, mode: SpeedMode) -> None:
        """Switch speed mode in place, preserving LSTM state and buffered audio."""
        target = SpeedMode(mode)
        with self._lock:
            if target not in self._profiles:
                raise ValueError(f"no VAD profile configured for speed mode {target!r}")
            profile = self._profiles[target]
            self._mode = target
            self._profile = profile
            if self._pre_speech.maxlen != profile.pre_speech_frames:
                self._pre_speech = deque(self._pre_speech, maxlen=profile.pre_speech_frames)

    def flush(self) -> VadSpeechSegment | None:
        """Commit the in-flight utterance as a ``flush`` final, or return ``None``."""
        with self._lock:
            if self._state not in ("speaking", "trailing_silence"):
                self._reset_utterance()
                return None
            segment = self._build_segment(
                is_final=True,
                commit_reason="flush",
                frame_count=len(self._utterance.frames),
                probs=self._utterance.probs,
            )
            self._finals_emitted += 1
            self._reset_utterance()
            return segment

    def reset(self) -> None:
        """Reset the state machine, all counters and the underlying scorer."""
        with self._lock:
            self._reset_utterance()
            self._clear_unconfirmed()
            self._next_segment_id = 0
            self._frames_processed = 0
            self._speech_frames_total = 0
            self._partials_emitted = 0
            self._finals_emitted = 0
            self._false_triggers_suppressed = 0
            self._last_prob = 0.0
            self._scorer.reset()

    def stats(self) -> VadStats:
        """Return a consistent snapshot of the engine counters."""
        with self._lock:
            return VadStats(
                mode=self._mode,
                state=self._state,
                frames_processed=self._frames_processed,
                speech_frames_total=self._speech_frames_total,
                partials_emitted=self._partials_emitted,
                finals_emitted=self._finals_emitted,
                false_triggers_suppressed=self._false_triggers_suppressed,
                last_prob=self._last_prob,
            )

    def _handle_idle(
        self, samples: np.ndarray, probability: float, profile: VadModeProfile
    ) -> None:
        if probability >= profile.speech_threshold:
            self._utterance.prefix_frames = list(self._pre_speech)
            self._candidate_frames = [samples]
            self._candidate_probs = [probability]
            self._trigger_run = 1
            self._state = "triggering"
        else:
            self._pre_speech.append(samples)

    def _handle_triggering(
        self, samples: np.ndarray, probability: float, profile: VadModeProfile
    ) -> None:
        if probability < profile.neg_threshold:
            self._false_triggers_suppressed += 1
            self._pre_speech.extend(self._candidate_frames)
            self._candidate_frames = []
            self._candidate_probs = []
            self._trigger_run = 0
            self._state = "idle"
            return

        self._candidate_frames.append(samples)
        self._candidate_probs.append(probability)
        self._trigger_run += 1
        if self._trigger_run < profile.min_speech_frames:
            return

        self._utterance = _UtteranceBuffer(
            segment_id=self._next_segment_id + 1,
            prefix_frames=self._utterance.prefix_frames,
            frames=self._candidate_frames,
            probs=self._candidate_probs,
        )
        self._next_segment_id += 1
        self._candidate_frames = []
        self._candidate_probs = []
        self._trigger_run = 0
        self._state = "speaking"

    def _handle_active(
        self, samples: np.ndarray, probability: float, profile: VadModeProfile
    ) -> tuple[VadSpeechSegment | None, VadSpeechSegment | None]:
        utterance = self._utterance
        utterance.frames.append(samples)
        utterance.probs.append(probability)
        if probability >= profile.neg_threshold:
            utterance.silence_run = 0
            self._state = "speaking"
        else:
            utterance.silence_run += 1
            self._state = "trailing_silence"

        frame_count = len(utterance.frames)
        if (
            self._state == "trailing_silence"
            and profile.soft_commit_min_frames is not None
            and profile.soft_commit_silence_frames is not None
            and frame_count >= profile.soft_commit_min_frames
            and utterance.silence_run >= profile.soft_commit_silence_frames
        ):
            keep = max(0, utterance.silence_run - _TAIL_SILENCE_FRAMES_KEPT)
            final = self._build_segment(
                is_final=True,
                commit_reason="silence",
                frame_count=frame_count - keep,
                probs=utterance.probs,
            )
            self._finals_emitted += 1
            self._reset_utterance()
            return None, final

        trailing_done = self._state == "trailing_silence" and (
            utterance.silence_run >= profile.min_silence_frames
        )
        if trailing_done:
            keep = max(0, utterance.silence_run - _TAIL_SILENCE_FRAMES_KEPT)
            commit_frames = frame_count - keep
            final = self._build_segment(
                is_final=True,
                commit_reason="silence",
                frame_count=commit_frames,
                probs=utterance.probs,
            )
            self._finals_emitted += 1
            self._reset_utterance()
            return None, final

        if frame_count >= profile.max_speech_frames:
            grace_limit = profile.max_speech_frames + profile.valley_search_frames
            # Check whether the current frame is already an inter-word acoustic dip
            window_start = max(0, frame_count - max(profile.valley_search_frames, 1))
            window_frames = utterance.frames[window_start:frame_count]
            window_rms = [
                float(np.sqrt(np.mean(frame.astype(np.float64) ** 2)))
                for frame in window_frames
            ]
            median_rms = float(np.median(window_rms)) if window_rms else 0.0
            curr_rms = window_rms[-1] if window_rms else 0.0
            at_valley = (
                profile.valley_search_frames == 0
                or probability < profile.speech_threshold
                or (median_rms > 1e-6 and curr_rms <= 0.40 * median_rms)
            )
            if not at_valley and frame_count < grace_limit:
                # Hold briefly (up to 192 ms) waiting for an inter-word dip
                # instead of slicing mid-syllable.
                return None, None

            # Pick the lowest-score valley frame in [search_lo .. frame_count]
            search_lo = max(
                profile.min_speech_frames,
                profile.max_speech_frames - profile.valley_search_frames,
            )
            best_cut = frame_count
            if search_lo < frame_count:
                cand_frames = utterance.frames[search_lo:frame_count]
                cand_probs = utterance.probs[search_lo:frame_count]
                cand_rms = [
                    float(np.sqrt(np.mean(frame.astype(np.float64) ** 2)))
                    for frame in cand_frames
                ]
                max_rms = max(cand_rms) if cand_rms else 1.0
                best_score = math.inf
                for offset, (p_val, r_val) in enumerate(
                    zip(cand_probs, cand_rms, strict=True)
                ):
                    norm_r = (r_val / max_rms) if max_rms > 1e-9 else 0.0
                    score = 0.60 * p_val + 0.40 * norm_r
                    if score < best_score:
                        best_score = score
                        best_cut = search_lo + offset + 1

            # Preserve seam continuity: carry trailing frames + up to
            # ``max_duration_overlap_frames`` into ``_pre_speech`` so the boundary
            # word is decoded cleanly in the next segment.
            overlap_start = max(0, best_cut - profile.max_duration_overlap_frames)
            carry_frames = list(utterance.frames[overlap_start:])
            final = self._build_segment(
                is_final=True,
                commit_reason="max_duration",
                frame_count=best_cut,
                probs=utterance.probs,
            )
            self._finals_emitted += 1
            self._reset_utterance()
            if carry_frames:
                self._pre_speech.extend(carry_frames[-profile.pre_speech_frames :])
            return None, final

        if self._state != "speaking":
            return None, None

        utterance.frames_since_partial += 1
        if utterance.frames_since_partial < profile.partial_interval_frames:
            return None, None

        partial = self._build_segment(
            is_final=False,
            commit_reason="partial",
            frame_count=frame_count,
            probs=utterance.probs,
        )
        self._partials_emitted += 1
        utterance.frames_since_partial = 0
        return partial, None

    def _build_segment(
        self,
        *,
        is_final: bool,
        commit_reason: CommitReason,
        frame_count: int,
        probs: Sequence[float],
    ) -> VadSpeechSegment:
        utterance = self._utterance
        frames = utterance.frames[:frame_count]
        chunks = [*utterance.prefix_frames, *frames] if frames else list(utterance.prefix_frames)
        audio = np.ascontiguousarray(np.concatenate(chunks), dtype=np.float32)
        used_probs = list(probs[:frame_count])
        mean_probability = math.fsum(used_probs) / len(used_probs) if used_probs else 0.0
        max_probability = max(used_probs) if used_probs else 0.0
        return VadSpeechSegment(
            segment_id=utterance.segment_id,
            audio=audio,
            sample_rate_hz=TARGET_SAMPLE_RATE_HZ,
            is_final=is_final,
            commit_reason=commit_reason,
            duration_ms=audio.size * 1000.0 / TARGET_SAMPLE_RATE_HZ,
            speech_frames=len(frames),
            mean_speech_prob=mean_probability,
            max_speech_prob=max_probability,
            rms_dbfs=compute_rms_dbfs(audio),
            commit_timestamp_s=time.perf_counter(),
        )

    def _reset_utterance(self) -> None:
        self._state = "idle"
        self._utterance = _UtteranceBuffer()
        self._pre_speech.clear()

    def _clear_unconfirmed(self) -> None:
        self._candidate_frames = []
        self._candidate_probs = []
        self._trigger_run = 0


__all__ = [
    "PRE_SPEECH_FRAMES",
    "VAD_CONTEXT_SAMPLES",
    "VAD_FRAME_SAMPLES",
    "VAD_PROFILES",
    "CommitReason",
    "DualModeVadEndpointing",
    "SileroStreamingVadScorer",
    "VadFrameDecision",
    "VadFrameScorer",
    "VadModeProfile",
    "VadSpeechSegment",
    "VadState",
    "VadStats",
]

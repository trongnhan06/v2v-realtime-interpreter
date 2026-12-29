"""Unit, streaming-parity and Golden-WAV tests for the Phase 3 VAD layer (P3-T01).

The Silero ONNX graph is not simulated: :class:`SileroStreamingVadScorer` is
checked frame-by-frame against the offline batch ``SileroVADModel`` on a real
Golden clip, then both speed modes are exercised on the real VI/EN/ZH speech
clips and on all five no-speech stress clips. The deterministic state-machine
tests use a scripted scorer so commit timing, pre-speech framing and silence
trimming are asserted to the exact frame.

Run with the project interpreter:

    D:\\BTL\\.venv\\Scripts\\python.exe -m pytest -c D:\\BTL\\backend\\pyproject.toml
        D:\\BTL\\tests\\test_pipeline_vad.py -v
"""

from __future__ import annotations

import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import cast

import numpy as np
import pytest
from faster_whisper.vad import get_vad_model

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.audio.ring_buffer import TARGET_SAMPLE_RATE_HZ, AudioFrame  # noqa: E402
from app.core.schemas import SpeedMode  # noqa: E402
from app.pipeline.vad import (  # noqa: E402
    PRE_SPEECH_FRAMES,
    VAD_CONTEXT_SAMPLES,
    VAD_FRAME_SAMPLES,
    VAD_PROFILES,
    DualModeVadEndpointing,
    SileroStreamingVadScorer,
    VadModeProfile,
    VadSpeechSegment,
)

from benchmarks.harness import load_wav_pcm16  # noqa: E402

GOLDEN_DIR = REPO_ROOT / "benchmarks" / "golden_audio"
SPEECH_CLIPS = ("vi_01", "en_01", "zh_01")
STRESS_CLIPS = (
    "stress_01_silence",
    "stress_02_hvac_hum",
    "stress_03_keyboard_clicks",
    "stress_04_hold_chime",
    "stress_05_short_transient",
)
_INT16_SCALE = 32768.0


class ScriptedScorer:
    """Deterministic per-frame scorer used to pin exact endpointing frames."""

    def __init__(self, probabilities: list[float]) -> None:
        self._probabilities = list(probabilities)
        self._index = 0
        self.reset_calls = 0

    def score_frame(self, samples: np.ndarray) -> float:
        probability = self._probabilities[self._index] if self._index < len(
            self._probabilities
        ) else 0.0
        self._index += 1
        return float(probability)

    def reset(self) -> None:
        self.reset_calls += 1
        self._index = 0


class _CudaSessionStub:
    def get_providers(self) -> list[str]:
        return ["CUDAExecutionProvider"]


class _CudaModelStub:
    session = _CudaSessionStub()


def _load_clip(name: str) -> np.ndarray:
    """Return one Golden clip as mono ``float32`` at 16 kHz."""
    samples, rate = load_wav_pcm16(GOLDEN_DIR / f"{name}.wav")
    assert rate == TARGET_SAMPLE_RATE_HZ
    return samples.astype(np.float32) / _INT16_SCALE


def _pad_frames(audio: np.ndarray) -> np.ndarray:
    """Zero-pad ``audio`` to a whole number of 512-sample frames."""
    remainder = (-audio.size) % VAD_FRAME_SAMPLES
    return np.pad(audio.astype(np.float32), (0, remainder))


def _feed(
    endpointing: DualModeVadEndpointing,
    probabilities: list[float],
    *,
    values: list[float] | None = None,
) -> list[VadSpeechSegment | None]:
    """Push scripted probabilities through ``endpointing``; return final segments."""
    finals: list[VadSpeechSegment | None] = []
    for index, probability in enumerate(probabilities):
        value = 0.5 if probability >= 0.5 else 0.0
        if values is not None:
            value = values[index]
        decision = endpointing.process_frame(
            np.full(VAD_FRAME_SAMPLES, value, dtype=np.float32)
        )
        finals.append(decision.final_segment)
    return finals


def _feed_audio(
    endpointing: DualModeVadEndpointing, audio: np.ndarray
) -> list[VadSpeechSegment]:
    finals: list[VadSpeechSegment] = []
    for start in range(0, audio.size, VAD_FRAME_SAMPLES):
        decision = endpointing.process_frame(audio[start : start + VAD_FRAME_SAMPLES])
        if decision.final_segment is not None:
            finals.append(decision.final_segment)
    flushed = endpointing.flush()
    if flushed is not None:
        finals.append(flushed)
    return finals


@pytest.fixture()
def silero_scorer() -> SileroStreamingVadScorer:
    return SileroStreamingVadScorer()


def test_vad_profiles_and_constants_lock_the_budget() -> None:
    assert (VAD_FRAME_SAMPLES, VAD_CONTEXT_SAMPLES, PRE_SPEECH_FRAMES) == (512, 64, 8)
    ultra = VAD_PROFILES[SpeedMode.ULTRA_FAST]
    balanced = VAD_PROFILES[SpeedMode.BALANCED]
    assert (ultra.min_speech_frames, ultra.min_silence_frames, ultra.max_speech_frames) == (
        6,
        8,
        65,
    )
    assert (
        balanced.min_speech_frames,
        balanced.min_silence_frames,
        balanced.max_speech_frames,
    ) == (8, 16, 150)
    assert (ultra.soft_commit_min_frames, ultra.soft_commit_silence_frames) == (38, 4)
    assert (balanced.soft_commit_min_frames, balanced.soft_commit_silence_frames) == (85, 6)
    for profile in (ultra, balanced):
        assert profile.pre_speech_frames == 8
        assert profile.partial_interval_frames == 25
        assert (profile.speech_threshold, profile.neg_threshold) == (0.50, 0.35)
    assert ultra.max_speech_frames * 32 == 2_080
    assert balanced.max_speech_frames * 32 == 4_800
    assert ultra.soft_commit_min_frames * 32 == 1_216
    assert ultra.soft_commit_silence_frames * 32 == 128
    with pytest.raises(ValueError):
        DualModeVadEndpointing(mode="turbo", scorer=ScriptedScorer([]))  # type: ignore[arg-type]


def test_soft_commit_profile_validation() -> None:
    base = {
        "mode": SpeedMode.ULTRA_FAST,
        "min_speech_frames": 6,
        "min_silence_frames": 8,
        "max_speech_frames": 65,
    }
    with pytest.raises(ValueError, match="set together"):
        VadModeProfile(**base, soft_commit_min_frames=38)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="set together"):
        VadModeProfile(**base, soft_commit_silence_frames=4)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="soft_commit_silence_frames"):
        VadModeProfile(**base, soft_commit_min_frames=38, soft_commit_silence_frames=9)
    with pytest.raises(ValueError, match="soft_commit_min_frames"):
        VadModeProfile(**base, soft_commit_min_frames=66, soft_commit_silence_frames=4)
    with pytest.raises(ValueError, match="positive integer"):
        VadModeProfile(**base, soft_commit_min_frames=0, soft_commit_silence_frames=4)


def test_scorer_enforces_cpu_execution_provider() -> None:
    scorer = SileroStreamingVadScorer()
    assert scorer.providers == ("CPUExecutionProvider",)
    assert list(get_vad_model().session.get_providers()) == ["CPUExecutionProvider"]
    with pytest.raises(RuntimeError, match="CPUExecutionProvider only"):
        SileroStreamingVadScorer(model=cast("object", _CudaModelStub()))  # type: ignore[arg-type]


def test_streaming_scorer_matches_batch_silero(silero_scorer: SileroStreamingVadScorer) -> None:
    audio = _pad_frames(_load_clip("en_01"))
    batch = np.asarray(get_vad_model()(audio), dtype=np.float32).reshape(-1)
    streaming = np.array(
        [
            silero_scorer.score_frame(audio[start : start + VAD_FRAME_SAMPLES])
            for start in range(0, audio.size, VAD_FRAME_SAMPLES)
        ],
        dtype=np.float32,
    )
    assert streaming.shape == batch.shape
    assert float(np.max(np.abs(streaming - batch))) < 1e-4


def test_scoring_latency_stays_under_budget(silero_scorer: SileroStreamingVadScorer) -> None:
    audio = _pad_frames(_load_clip("en_01"))
    frames = [audio[start : start + VAD_FRAME_SAMPLES] for start in range(0, audio.size, 512)]
    for frame in frames[:10]:
        silero_scorer.score_frame(frame)
    started = time.perf_counter()
    for frame in frames[10:]:
        silero_scorer.score_frame(frame)
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    per_frame_ms = elapsed_ms / len(frames[10:])
    assert per_frame_ms < 0.5


def test_scorer_and_engine_reject_invalid_frames(silero_scorer: SileroStreamingVadScorer) -> None:
    with pytest.raises(ValueError):
        silero_scorer.score_frame(np.zeros(511, dtype=np.float32))
    with pytest.raises(ValueError):
        silero_scorer.score_frame(np.zeros((2, VAD_FRAME_SAMPLES), dtype=np.float32))
    with pytest.raises(ValueError):
        silero_scorer.score_frame(np.full(VAD_FRAME_SAMPLES, np.nan, dtype=np.float32))
    engine = DualModeVadEndpointing(scorer=ScriptedScorer([]))
    with pytest.raises(ValueError):
        engine.process_frame(np.zeros(511, dtype=np.float32))
    with pytest.raises(ValueError):
        engine.process_frame(np.full(VAD_FRAME_SAMPLES, np.inf, dtype=np.float32))


def test_scorer_reset_replays_identical_probabilities(
    silero_scorer: SileroStreamingVadScorer,
) -> None:
    audio = _pad_frames(_load_clip("en_01"))
    frames = [audio[start : start + VAD_FRAME_SAMPLES] for start in range(0, 12 * 512, 512)]
    first = np.array([silero_scorer.score_frame(frame) for frame in frames])
    silero_scorer.reset()
    second = np.array([silero_scorer.score_frame(frame) for frame in frames])
    assert np.array_equal(first, second)


def test_audio_frame_input_matches_plain_array() -> None:
    probabilities = [0.0] * 4 + [0.9] * 10 + [0.0] * 10
    frame_values = [0.25] * len(probabilities)
    from_array = DualModeVadEndpointing(scorer=ScriptedScorer(probabilities))
    from_audio_frame = DualModeVadEndpointing(scorer=ScriptedScorer(probabilities))
    array_states = []
    frame_states = []
    for index, probability in enumerate(probabilities):
        samples = np.full(VAD_FRAME_SAMPLES, frame_values[index], dtype=np.float32)
        decision = from_array.process_frame(samples)
        array_states.append((decision.speech_prob, decision.state, probability))
        audio_frame = AudioFrame(samples=samples, sequence=index, timestamp_s=0.0, rms_dbfs=-12.0)
        decision = from_audio_frame.process_frame(audio_frame)
        frame_states.append((decision.speech_prob, decision.state, probability))
    assert array_states == frame_states


def test_pre_speech_prefix_is_preserved() -> None:
    probabilities = [0.0] * 8 + [0.9] * 6 + [0.0] * 10
    values = [-0.25] * 8 + [0.5] * 6 + [0.0] * 10
    engine = DualModeVadEndpointing(scorer=ScriptedScorer(probabilities))
    finals = [segment for segment in _feed(engine, probabilities, values=values) if segment]
    assert len(finals) == 1
    segment = finals[0]
    assert segment.commit_reason == "silence"
    assert segment.segment_id == 1
    assert segment.audio.size == (8 + 6 + 3) * VAD_FRAME_SAMPLES
    assert segment.duration_ms == 544.0
    assert np.allclose(segment.audio[: 8 * VAD_FRAME_SAMPLES], -0.25)
    assert segment.speech_frames == 9


def test_partial_segments_emitted_every_800ms() -> None:
    probabilities = [0.9] * 59
    engine = DualModeVadEndpointing(scorer=ScriptedScorer(probabilities))
    decisions = [
        engine.process_frame(np.full(VAD_FRAME_SAMPLES, 0.5, dtype=np.float32))
        for _ in probabilities
    ]
    partials = [d.partial_segment for d in decisions if d.partial_segment is not None]
    assert len(partials) == 2
    assert [d.duration_ms for d in partials] == [992.0, 1792.0]
    assert {p.segment_id for p in partials} == {1}
    assert all(p.is_final is False and p.commit_reason == "partial" for p in partials)
    assert engine.stats().partials_emitted == 2
    assert engine.stats().finals_emitted == 0


def test_soft_commit_splits_long_speech_on_short_breath_pause() -> None:
    probabilities = [0.9] * 50 + [0.0] * 4 + [0.9] * 10
    engine = DualModeVadEndpointing(scorer=ScriptedScorer(probabilities))
    decisions = [
        engine.process_frame(np.full(VAD_FRAME_SAMPLES, 0.5, dtype=np.float32))
        for _ in probabilities
    ]
    finals = [
        (index, decision.final_segment)
        for index, decision in enumerate(decisions)
        if decision.final_segment is not None
    ]
    assert len(finals) == 1
    index, segment = finals[0]
    assert segment is not None
    # 50 speech frames + the 4th silence frame crosses the 128 ms breath-pause gate.
    assert index == 53
    assert segment.commit_reason == "silence"
    assert segment.speech_frames == 53  # 50 speech + 3 kept silent frames
    assert segment.audio.size == 53 * VAD_FRAME_SAMPLES
    assert segment.duration_ms == 53 * 32.0
    assert engine.stats().finals_emitted == 1


def test_short_utterance_waits_for_full_silence_window() -> None:
    probabilities = [0.9] * 20 + [0.0] * 8
    engine = DualModeVadEndpointing(scorer=ScriptedScorer(probabilities))
    decisions = [
        engine.process_frame(np.full(VAD_FRAME_SAMPLES, 0.5, dtype=np.float32))
        for _ in probabilities
    ]
    finals = [
        (index, decision.final_segment)
        for index, decision in enumerate(decisions)
        if decision.final_segment is not None
    ]
    assert len(finals) == 1
    index, segment = finals[0]
    assert segment is not None
    assert index == 27  # below the 1 216 ms soft-commit floor: full 256 ms window
    assert segment.commit_reason == "silence"
    assert segment.speech_frames == 23


def test_custom_soft_commit_threshold_is_honoured() -> None:
    profiles = {
        SpeedMode.ULTRA_FAST: replace(
            VAD_PROFILES[SpeedMode.ULTRA_FAST],
            soft_commit_min_frames=8,
            soft_commit_silence_frames=1,
        )
    }
    probabilities = [0.9] * 10 + [0.0] * 1
    engine = DualModeVadEndpointing(
        mode=SpeedMode.ULTRA_FAST,
        scorer=ScriptedScorer(probabilities),
        profiles=profiles,
    )
    finals = [segment for segment in _feed(engine, probabilities) if segment]
    assert len(finals) == 1
    assert finals[0].commit_reason == "silence"
    assert engine.state == "idle"


def test_ultra_fast_commits_faster_than_balanced() -> None:
    probabilities = [0.9] * 20 + [0.0] * 40
    commit_frames = {}
    for mode in (SpeedMode.ULTRA_FAST, SpeedMode.BALANCED):
        engine = DualModeVadEndpointing(mode=mode, scorer=ScriptedScorer(probabilities))
        finals = _feed(engine, probabilities)
        commit_frames[mode] = next(i for i, segment in enumerate(finals) if segment)
    difference = commit_frames[SpeedMode.BALANCED] - commit_frames[SpeedMode.ULTRA_FAST]
    assert commit_frames[SpeedMode.ULTRA_FAST] == 27
    assert commit_frames[SpeedMode.BALANCED] == 35
    assert difference == 8  # exactly 256 ms of extra trailing silence


def test_silence_commit_trims_trailing_silence_to_three_frames() -> None:
    probabilities = [0.9] * 20 + [0.0] * 40
    engine = DualModeVadEndpointing(scorer=ScriptedScorer(probabilities))
    finals = [segment for segment in _feed(engine, probabilities) if segment]
    segment = finals[0]
    assert segment.commit_reason == "silence"
    assert segment.speech_frames == 23  # 20 speech + 3 kept silent frames
    assert segment.audio.size == 23 * VAD_FRAME_SAMPLES
    assert np.all(segment.audio[-3 * VAD_FRAME_SAMPLES :] == 0.0)
    assert segment.audio.size - 3 * VAD_FRAME_SAMPLES == 20 * VAD_FRAME_SAMPLES


def test_max_duration_hard_cut_per_mode() -> None:
    expectations = {
        SpeedMode.ULTRA_FAST: (65, 2_080.0),
        SpeedMode.BALANCED: (150, 4_800.0),
    }
    for mode, (frame_limit, duration_ms) in expectations.items():
        # Legacy hard-cut profile: valley_search_frames=0 and overlap=0 match
        # the pre-ADR-012 byte-for-byte behavior on a flat synthetic tone.
        legacy_profile = replace(
            VAD_PROFILES[mode],
            valley_search_frames=0,
            max_duration_overlap_frames=0,
        )
        profiles = {**VAD_PROFILES, mode: legacy_profile}
        probabilities = [0.9] * frame_limit
        engine = DualModeVadEndpointing(
            mode=mode, scorer=ScriptedScorer(probabilities), profiles=profiles
        )
        finals = _feed(engine, probabilities)
        commit_index = next(i for i, segment in enumerate(finals) if segment)
        segment = cast(VadSpeechSegment, finals[commit_index])
        assert commit_index == frame_limit - 1
        assert segment.commit_reason == "max_duration"
        assert segment.speech_frames == frame_limit
        assert segment.duration_ms == duration_ms
        assert engine.state == "idle"


def test_false_trigger_is_suppressed() -> None:
    probabilities = [0.9] * 3 + [0.0] * 5
    engine = DualModeVadEndpointing(scorer=ScriptedScorer(probabilities))
    finals = _feed(engine, probabilities)
    assert all(segment is None for segment in finals)
    stats = engine.stats()
    assert stats.false_triggers_suppressed == 1
    assert stats.finals_emitted == 0
    assert stats.partials_emitted == 0
    assert stats.state == "idle"


def test_flush_commits_inflight_utterance() -> None:
    probabilities = [0.9] * 10
    engine = DualModeVadEndpointing(scorer=ScriptedScorer(probabilities))
    _feed(engine, probabilities)
    segment = engine.flush()
    assert segment is not None
    assert segment.is_final is True
    assert segment.commit_reason == "flush"
    assert segment.speech_frames == 10
    assert segment.audio.size == 10 * VAD_FRAME_SAMPLES
    assert engine.flush() is None
    assert engine.stats().finals_emitted == 1
    assert engine.state == "idle"


def test_flush_from_triggering_returns_none() -> None:
    engine = DualModeVadEndpointing(scorer=ScriptedScorer([0.9] * 3))
    _feed(engine, [0.9] * 3)
    assert engine.state == "triggering"
    assert engine.flush() is None
    assert engine.state == "idle"
    assert engine.stats().finals_emitted == 0


def test_reset_clears_state_counters_and_scorer() -> None:
    scorer = ScriptedScorer([0.9] * 30)
    engine = DualModeVadEndpointing(scorer=scorer)
    _feed(engine, [0.9] * 30)
    assert engine.stats().frames_processed == 30
    engine.reset()
    stats = engine.stats()
    assert stats.frames_processed == 0
    assert stats.speech_frames_total == 0
    assert stats.finals_emitted == 0
    assert stats.partials_emitted == 0
    assert stats.state == "idle"
    assert scorer.reset_calls == 1


def test_hot_switch_preserves_lstm_state(silero_scorer: SileroStreamingVadScorer) -> None:
    audio = _pad_frames(_load_clip("en_01"))
    engine = DualModeVadEndpointing(mode=SpeedMode.ULTRA_FAST, scorer=silero_scorer)
    split = 20
    observed: list[float] = []
    for start in range(0, split * VAD_FRAME_SAMPLES, VAD_FRAME_SAMPLES):
        observed.append(engine.process_frame(audio[start : start + VAD_FRAME_SAMPLES]).speech_prob)
    engine.set_speed_mode(SpeedMode.BALANCED)
    assert engine.mode is SpeedMode.BALANCED
    for start in range(split * VAD_FRAME_SAMPLES, audio.size, VAD_FRAME_SAMPLES):
        observed.append(engine.process_frame(audio[start : start + VAD_FRAME_SAMPLES]).speech_prob)
    replay = SileroStreamingVadScorer()
    expected = [
        replay.score_frame(audio[start : start + VAD_FRAME_SAMPLES])
        for start in range(0, audio.size, VAD_FRAME_SAMPLES)
    ]
    assert len(observed) == len(expected)
    assert float(np.max(np.abs(np.array(observed) - np.array(expected)))) < 1e-6
    assert engine.stats().frames_processed == len(expected)


def test_hot_switch_rebuilds_pre_speech_capacity() -> None:
    custom_profiles: dict[SpeedMode, VadModeProfile] = {
        SpeedMode.ULTRA_FAST: replace(VAD_PROFILES[SpeedMode.ULTRA_FAST], pre_speech_frames=8),
        SpeedMode.BALANCED: replace(VAD_PROFILES[SpeedMode.BALANCED], pre_speech_frames=2),
    }
    probabilities = [0.0] * 8 + [0.9] * 8
    engine = DualModeVadEndpointing(
        mode=SpeedMode.ULTRA_FAST,
        scorer=ScriptedScorer(probabilities),
        profiles=custom_profiles,
    )
    _feed(engine, [0.0] * 8)
    engine.set_speed_mode(SpeedMode.BALANCED)
    _feed(engine, [0.9] * 8)
    segment = engine.flush()
    assert segment is not None
    assert segment.speech_frames == 8
    assert segment.audio.size == (2 + 8) * VAD_FRAME_SAMPLES


@pytest.mark.parametrize("clip", STRESS_CLIPS)
def test_stress_clips_emit_zero_segments(clip: str) -> None:
    audio = _pad_frames(_load_clip(clip))
    for mode in (SpeedMode.ULTRA_FAST, SpeedMode.BALANCED):
        engine = DualModeVadEndpointing(mode=mode, scorer=SileroStreamingVadScorer())
        finals = _feed_audio(engine, audio)
        stats = engine.stats()
        assert finals == []
        assert stats.finals_emitted == 0
        assert stats.partials_emitted == 0
        assert stats.false_triggers_suppressed == 0
        assert stats.speech_frames_total == 0
        assert stats.frames_processed == audio.size // VAD_FRAME_SAMPLES
        assert stats.state == "idle"


@pytest.mark.parametrize("clip", SPEECH_CLIPS)
def test_golden_speech_clips_commit_final_segments(clip: str) -> None:
    audio = _pad_frames(_load_clip(clip))
    for mode in (SpeedMode.ULTRA_FAST, SpeedMode.BALANCED):
        engine = DualModeVadEndpointing(mode=mode, scorer=SileroStreamingVadScorer())
        finals = _feed_audio(engine, audio)
        assert finals, f"{clip} produced no final segment in {mode}"
        previous_id = 0
        for segment in finals:
            assert segment.is_final is True
            assert segment.commit_reason in ("silence", "max_duration", "flush")
            assert segment.sample_rate_hz == TARGET_SAMPLE_RATE_HZ
            assert segment.speech_frames > 0
            assert segment.duration_ms > 200.0
            assert segment.max_speech_prob >= 0.6
            assert segment.segment_id > previous_id
            assert segment.audio.dtype == np.float32
            assert segment.audio.flags["C_CONTIGUOUS"]
            assert bool(np.all(np.isfinite(segment.audio)))
            assert -120.0 <= segment.rms_dbfs <= 0.0
            previous_id = segment.segment_id


def test_stable_2_3s_profile_widens_silence_without_changing_legacy_profiles() -> None:
    ultra = VAD_PROFILES[SpeedMode.ULTRA_FAST]
    balanced = VAD_PROFILES[SpeedMode.BALANCED]
    stable = VAD_PROFILES[SpeedMode.STABLE_2_3S]

    assert ultra.min_silence_frames == 8
    assert ultra.max_speech_frames == 65
    assert balanced.min_silence_frames == 16
    assert balanced.max_speech_frames == 150

    assert stable.min_speech_frames == 8
    assert stable.min_silence_frames == 22
    assert stable.soft_commit_min_frames == 75
    assert stable.soft_commit_silence_frames == 8
    assert stable.max_speech_frames == 125

    # A 15-frame pause (480 ms) does NOT prematurely commit a short slow-speaker utterance.
    probs = [0.9] * 10 + [0.1] * 15 + [0.9] * 5 + [0.1] * 22
    engine = DualModeVadEndpointing(mode=SpeedMode.STABLE_2_3S, scorer=ScriptedScorer(probs))
    finals = [seg for seg in _feed(engine, probs) if seg is not None]
    assert len(finals) == 1
    assert finals[0].commit_reason == "silence"
